import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from src.database.parent_notification_db import (
    DEFAULT_PARENT_ATTENDANCE_THRESHOLD,
    _reserve_notification,
    calculate_subject_attendance,
    get_parent_attendance_shortages,
    send_parent_attendance_notification,
    validate_parent_attendance_threshold,
)
from src.database.db import (
    create_student,
    normalize_usn,
    update_student_contact_info,
    validate_parent_email,
)
from src.services.email_service import build_parent_attendance_email


class SubjectAttendanceTests(unittest.TestCase):
    def test_deduplicates_sessions_and_uses_latest_valid_legacy_record(self):
        metrics = calculate_subject_attendance([
            {
                "id": 1,
                "class_session_id": 10,
                "timestamp": "2025-01-01T10:00:00Z",
                "is_present": True,
            },
            {
                "id": 2,
                "class_session_id": 10,
                "timestamp": "2025-01-01T10:00:00Z",
                "is_present": False,
            },
            {
                "id": 3,
                "class_session_id": 11,
                "timestamp": "2025-01-02T10:00:00Z",
                "is_present": True,
            },
            {
                "id": 4,
                "class_session_id": None,
                "timestamp": "2025-01-03T10:00:00Z",
                "is_present": False,
            },
            {
                "id": 5,
                "class_session_id": None,
                "timestamp": "2025-01-03T10:00:00Z",
                "is_present": True,
            },
            {
                "id": 100,
                "class_session_id": 12,
                "timestamp": "2025-01-04T10:00:00Z",
                "is_present": True,
            },
            {
                "id": 99,
                "class_session_id": 12,
                "timestamp": "2025-01-05T10:00:00Z",
                "is_present": False,
            },
            {"id": 6, "class_session_id": None, "is_present": True},
        ])

        self.assertEqual(metrics["total_classes"], 4)
        self.assertEqual(metrics["attended_classes"], 2)
        self.assertEqual(metrics["missed_classes"], 2)
        self.assertEqual(metrics["attendance_percentage"], 50.0)

    def test_threshold_uses_default_and_rejects_out_of_range_values(self):
        self.assertEqual(DEFAULT_PARENT_ATTENDANCE_THRESHOLD, 75.0)
        self.assertEqual(validate_parent_attendance_threshold(72), 72.0)
        self.assertEqual(normalize_usn(" 1ab23cs004 "), "1AB23CS004")
        self.assertEqual(
            validate_parent_email(" Guardian@Example.com "),
            "guardian@example.com",
        )
        with self.assertRaises(ValueError):
            validate_parent_attendance_threshold(100.1)
        with self.assertRaises(ValueError):
            validate_parent_attendance_threshold("not a number")
        with self.assertRaises(ValueError):
            normalize_usn("invalid usn")
        with self.assertRaises(ValueError):
            validate_parent_email("not-an-email")

    @patch("src.database.parent_notification_db._get_active_mentee_ids", return_value=[4])
    @patch("src.database.parent_notification_db.supabase")
    def test_shortages_are_grouped_by_enrolled_student_and_subject(
        self,
        supabase,
        _active_mentees,
    ):
        enrollment_query = Mock()
        enrollment_query.in_.return_value = enrollment_query
        enrollment_query.execute.return_value = SimpleNamespace(data=[
            {
                "student_id": 4,
                "subject_id": 8,
                "subjects": {"name": "Mathematics", "subject_code": "MATH"},
            },
            {
                "student_id": 4,
                "subject_id": 9,
                "subjects": {"name": "Physics", "subject_code": "PHY"},
            },
        ])
        enrollment_table = Mock()
        enrollment_table.select.return_value = enrollment_query

        student_query = Mock()
        student_query.in_.return_value = student_query
        student_query.execute.return_value = SimpleNamespace(data=[{
            "student_id": 4,
            "name": "A Student",
            "usn": "1AB23CS004",
            "parent_name": "Guardian",
            "parent_email": "guardian@example.com",
        }])
        student_table = Mock()
        student_table.select.return_value = student_query

        attendance_query = Mock()
        attendance_query.in_.return_value = attendance_query
        attendance_query.order.return_value = attendance_query
        attendance_query.range.return_value = attendance_query
        attendance_query.execute.return_value = SimpleNamespace(data=[
            {
                "id": 1,
                "class_session_id": 100,
                "student_id": 4,
                "subject_id": 8,
                "is_present": True,
                "timestamp": "2025-01-01T10:00:00Z",
            },
            {
                "id": 2,
                "class_session_id": 101,
                "student_id": 4,
                "subject_id": 8,
                "is_present": False,
                "timestamp": "2025-01-02T10:00:00Z",
            },
            {
                "id": 3,
                "class_session_id": 102,
                "student_id": 4,
                "subject_id": 9,
                "is_present": True,
                "timestamp": "2025-01-03T10:00:00Z",
            },
        ])
        attendance_table = Mock()
        attendance_table.select.return_value = attendance_query
        supabase.table.side_effect = [
            enrollment_table,
            student_table,
            attendance_table,
        ]

        shortages = get_parent_attendance_shortages(2, 75)

        self.assertEqual(len(shortages), 1)
        self.assertEqual(shortages[0]["student_id"], 4)
        self.assertEqual(shortages[0]["subject_id"], 8)
        self.assertEqual(shortages[0]["attendance_percentage"], 50.0)
        self.assertEqual(shortages[0]["parent_email"], "guardian@example.com")
        _active_mentees.assert_called_once_with(2)
        self.assertEqual(attendance_query.in_.call_args_list[1].args, (
            "subject_id",
            [8, 9],
        ))


class ParentNotificationTests(unittest.TestCase):
    def test_low_attendance_view_shows_threshold_and_per_student_email_button(self):
        shortage = {
            "student_id": 4,
            "student_name": "A Student",
            "usn": "1AB23CS004",
            "subject_id": 8,
            "subject_name": "Mathematics",
            "subject_code": "MATH",
            "parent_name": "Guardian",
            "parent_email": "guardian@example.com",
            "required_percentage": 75.0,
            "total_classes": 10,
            "attended_classes": 6,
            "missed_classes": 4,
            "attendance_percentage": 60.0,
        }

        with patch(
            "src.database.parent_notification_db.get_parent_attendance_threshold",
            return_value=75.0,
        ), patch(
            "src.database.parent_notification_db.get_parent_attendance_shortages",
            return_value=[shortage],
        ), patch(
            "src.database.parent_notification_db.get_parent_notification_history",
            return_value=[],
        ):
            app = AppTest.from_string(
                "from src.screens.mentor_screen import _render_low_attendance_alerts\n"
                "_render_low_attendance_alerts({'id': 2})"
            ).run()

        self.assertEqual(app.exception, [])
        self.assertEqual(app.number_input[0].label, "Required attendance threshold")
        self.assertIn("Send email to parent", [button.label for button in app.button])

    def test_low_overall_attendance_without_subject_records_explains_disabled_email(self):
        mentee = {
            "student_id": 4,
            "name": "A Student",
            "_held": 0,
            "_percentage": 0.0,
        }

        with patch(
            "src.database.parent_notification_db.get_parent_attendance_threshold",
            return_value=75.0,
        ), patch(
            "src.database.parent_notification_db.get_parent_attendance_shortages",
            return_value=[],
        ), patch(
            "src.database.parent_notification_db.get_parent_notification_history",
            return_value=[],
        ):
            app = AppTest.from_string(
                "from src.screens.mentor_screen import _render_low_attendance_alerts\n"
                f"_render_low_attendance_alerts({{'id': 2}}, {repr([mentee])})"
            ).run()

        self.assertEqual(app.exception, [])
        send_button = next(
            button for button in app.button
            if button.label == "Send email to parent"
        )
        self.assertTrue(send_button.disabled)
        self.assertTrue(any(
            "No attendance has been recorded" in item.value
            for item in app.warning
        ))

    @patch("src.database.db.supabase")
    def test_create_student_saves_normalized_usn_and_parent_email(self, supabase):
        insert = supabase.table.return_value.insert.return_value
        insert.execute.return_value = SimpleNamespace(data=[{
            "student_id": 12,
            "usn": "1AB23CS004",
            "parent_email": "guardian@example.com",
        }])

        result = create_student(
            "A Student",
            "1ab23cs004",
            "Guardian@Example.com",
        )

        self.assertEqual(result[0]["student_id"], 12)
        payload = supabase.table.return_value.insert.call_args.args[0]
        self.assertEqual(payload["usn"], "1AB23CS004")
        self.assertEqual(payload["parent_email"], "guardian@example.com")

    @patch("src.database.db.supabase")
    def test_student_can_update_contact_details(self, supabase):
        query = supabase.table.return_value.update.return_value
        query.eq.return_value.select.return_value.execute.return_value = (
            SimpleNamespace(data=[{
                "student_id": 12,
                "usn": "1AB23CS004",
                "parent_email": "guardian@example.com",
            }])
        )

        result = update_student_contact_info(
            12,
            "1ab23cs004",
            "Guardian@Example.com",
        )

        self.assertEqual(result["usn"], "1AB23CS004")
        self.assertEqual(result["parent_email"], "guardian@example.com")
        supabase.table.return_value.update.assert_called_once_with({
            "usn": "1AB23CS004",
            "parent_email": "guardian@example.com",
        })

    def test_email_content_escapes_untrusted_names_and_normalizes_recipient(self):
        email = build_parent_attendance_email(
            parent_email=" Guardian@Example.com ",
            parent_name="<Guardian>",
            student_name="<Student>",
            usn="1AB23CS004",
            subject_name="<Math>",
            total_classes=10,
            attended_classes=6,
            missed_classes=4,
            attendance_percentage=60,
            required_percentage=75,
        )

        self.assertEqual(email["recipient"], "guardian@example.com")
        self.assertIn("&lt;Guardian&gt;", email["html"])
        self.assertIn("&lt;Student&gt;", email["html"])
        self.assertIn("Current Attendance", email["html"])
        self.assertIn("Current Attendance: 60.0%", email["text"])
        self.assertNotIn("<Student>", email["html"])

    @patch("src.database.parent_notification_db._reserve_notification", return_value=None)
    @patch("src.database.parent_notification_db.get_parent_attendance_shortages")
    @patch("src.services.email_service.send_parent_attendance_email")
    def test_in_progress_notification_blocks_a_concurrent_email(
        self,
        send_email,
        get_shortages,
        _reserve,
    ):
        get_shortages.return_value = [{
            "student_id": 4,
            "student_name": "A Student",
            "usn": "1AB23CS004",
            "subject_id": 8,
            "subject_name": "Mathematics",
            "subject_code": "MATH",
            "parent_name": "Guardian",
            "parent_email": "guardian@example.com",
            "required_percentage": 75.0,
            "total_classes": 10,
            "attended_classes": 6,
            "missed_classes": 4,
            "attendance_percentage": 60.0,
        }]

        result = send_parent_attendance_notification(2, 4, 8, 75)

        self.assertEqual(result["notification_status"], "pending")
        self.assertIn("already in progress", result["message"])
        send_email.assert_not_called()
        _reserve.assert_called_once_with(2, get_shortages.return_value[0])

    @patch("src.database.parent_notification_db.supabase")
    @patch(
        "src.database.parent_notification_db._reserve_notification",
        side_effect=[19, 20],
    )
    @patch("src.database.parent_notification_db.get_parent_attendance_shortages")
    @patch(
        "src.services.email_service.send_parent_attendance_email",
        return_value={
            "success": True,
            "message": "Brevo accepted the email for delivery.",
            "message_id": "brevo-19",
        },
    )
    def test_repeat_click_sends_again_and_records_each_acceptance(
        self,
        send_email,
        get_shortages,
        _reserve,
        supabase,
    ):
        get_shortages.return_value = [{
            "student_id": 4,
            "student_name": "A Student",
            "usn": "1AB23CS004",
            "subject_id": 8,
            "subject_name": "Mathematics",
            "subject_code": "MATH",
            "parent_name": "Guardian",
            "parent_email": "guardian@example.com",
            "required_percentage": 75.0,
            "total_classes": 10,
            "attended_classes": 6,
            "missed_classes": 4,
            "attendance_percentage": 60.0,
        }]

        first_result = send_parent_attendance_notification(2, 4, 8, 75)
        second_result = send_parent_attendance_notification(2, 4, 8, 75)

        self.assertEqual(first_result["notification_status"], "sent")
        self.assertEqual(first_result["notification_id"], 19)
        self.assertEqual(second_result["notification_status"], "sent")
        self.assertEqual(second_result["notification_id"], 20)
        self.assertEqual(send_email.call_count, 2)
        self.assertEqual(_reserve.call_count, 2)
        updates = [
            call.args[0]
            for call in supabase.table.return_value.update.call_args_list
        ]
        self.assertEqual([update["notification_status"] for update in updates], [
            "sent",
            "sent",
        ])
        self.assertEqual(
            [update["brevo_message_id"] for update in updates],
            ["brevo-19", "brevo-19"],
        )
        self.assertTrue(all(
            update["delivery_status"] == "unknown"
            for update in updates
        ))

    @patch("src.database.parent_notification_db._reserve_notification")
    @patch("src.database.parent_notification_db.get_parent_attendance_shortages")
    def test_unassigned_or_no_longer_short_student_is_not_emailed(
        self,
        get_shortages,
        reserve,
    ):
        get_shortages.return_value = []

        result = send_parent_attendance_notification(2, 4, 8, 75)

        self.assertEqual(result["notification_status"], "failed")
        self.assertIn("not assigned", result["message"])
        reserve.assert_not_called()

    @patch("src.database.parent_notification_db.supabase")
    def test_reservation_has_no_sent_notification_cooldown(self, supabase):
        supabase.rpc.return_value.execute.return_value = SimpleNamespace(data=[{
            "notification_id": 17,
            "duplicate": False,
        }])
        shortage = {
            "student_id": 4,
            "subject_id": 8,
            "parent_email": "guardian@example.com",
            "attendance_percentage": 60.0,
            "required_percentage": 75.0,
            "total_classes": 10,
            "attended_classes": 6,
            "missed_classes": 4,
        }

        notification_id = _reserve_notification(
            2,
            shortage,
        )

        self.assertEqual(notification_id, 17)
        arguments = supabase.rpc.call_args.args[1]
        self.assertNotIn("p_cooldown_days", arguments)
        self.assertEqual(arguments["p_parent_email"], "guardian@example.com")


if __name__ == "__main__":
    unittest.main()
