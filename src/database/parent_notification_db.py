from datetime import datetime, timezone

from src.database.config import supabase
from src.database.db import validate_parent_email


DEFAULT_PARENT_ATTENDANCE_THRESHOLD = 75.0
ATTENDANCE_LOG_PAGE_SIZE = 1000


def validate_parent_attendance_threshold(threshold):
    try:
        threshold = float(threshold)
    except (TypeError, ValueError) as error:
        raise ValueError("Attendance threshold must be a number from 0 to 100.") from error
    if not 0 <= threshold <= 100:
        raise ValueError("Attendance threshold must be between 0 and 100.")
    return threshold


def _attendance_record_order(row, position):
    timestamp = row.get("timestamp")
    if timestamp:
        try:
            parsed_timestamp = datetime.fromisoformat(
                str(timestamp).replace("Z", "+00:00")
            )
            if parsed_timestamp.tzinfo is None:
                parsed_timestamp = parsed_timestamp.replace(tzinfo=timezone.utc)
            return (1, parsed_timestamp.timestamp(), str(row.get("id") or ""))
        except ValueError:
            pass
    try:
        return (0, int(row.get("id")), position)
    except (TypeError, ValueError):
        return (0, position, position)


def calculate_subject_attendance(attendance_logs):
    classes = {}
    for position, row in enumerate(attendance_logs):
        present = row.get("is_present")
        if isinstance(present, bool):
            present = bool(present)
        elif isinstance(present, int) and present in (0, 1):
            present = bool(present)
        else:
            continue

        session_id = row.get("class_session_id")
        timestamp = row.get("timestamp")
        if session_id is not None:
            class_key = ("session", str(session_id))
        elif timestamp:
            class_key = ("timestamp", str(timestamp))
        else:
            continue

        order = _attendance_record_order(row, position)
        previous = classes.get(class_key)
        if previous is None or order >= previous[0]:
            classes[class_key] = (order, present)

    total_classes = len(classes)
    attended_classes = sum(present for _, present in classes.values())
    attendance_percentage = (
        (100.0 * attended_classes / total_classes) if total_classes else 0.0
    )
    return {
        "total_classes": total_classes,
        "attended_classes": attended_classes,
        "missed_classes": total_classes - attended_classes,
        "attendance_percentage": attendance_percentage,
    }


def _get_active_mentee_ids(mentor_id):
    rows = (
        supabase.table("mentor_mentees")
        .select("student_id, mentors!inner(is_active)")
        .eq("mentor_id", mentor_id)
        .eq("is_active", True)
        .eq("status", "accepted")
        .eq("mentors.is_active", True)
        .execute()
        .data
        or []
    )
    return list(dict.fromkeys(row["student_id"] for row in rows if row.get("student_id")))


def get_parent_attendance_threshold(mentor_id):
    rows = (
        supabase.table("mentors")
        .select("id,parent_attendance_threshold,is_active")
        .eq("id", mentor_id)
        .eq("is_active", True)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not rows:
        raise PermissionError("An active mentor account is required.")
    threshold = rows[0].get("parent_attendance_threshold")
    return validate_parent_attendance_threshold(
        threshold if threshold is not None else DEFAULT_PARENT_ATTENDANCE_THRESHOLD
    )


def update_parent_attendance_threshold(mentor_id, threshold):
    threshold = validate_parent_attendance_threshold(threshold)
    rows = (
        supabase.table("mentors")
        .update({"parent_attendance_threshold": threshold})
        .eq("id", mentor_id)
        .eq("is_active", True)
        .select("id,parent_attendance_threshold")
        .execute()
        .data
        or []
    )
    if not rows:
        raise PermissionError("An active mentor account is required.")
    return float(rows[0]["parent_attendance_threshold"])


def get_parent_attendance_shortages(mentor_id, threshold):
    threshold = validate_parent_attendance_threshold(threshold)
    student_ids = _get_active_mentee_ids(mentor_id)
    if not student_ids:
        return []

    enrollments = (
        supabase.table("subject_students")
        .select("student_id,subject_id,subjects(name,subject_code)")
        .in_("student_id", student_ids)
        .execute()
        .data
        or []
    )
    enrolled_pairs = {}
    for enrollment in enrollments:
        student_id = enrollment.get("student_id")
        subject_id = enrollment.get("subject_id")
        subject = enrollment.get("subjects") or {}
        if student_id is None or subject_id is None or not subject:
            continue
        enrolled_pairs[(student_id, subject_id)] = subject
    if not enrolled_pairs:
        return []

    student_rows = (
        supabase.table("students")
        .select("student_id,name,usn,parent_name,parent_email")
        .in_("student_id", student_ids)
        .execute()
        .data
        or []
    )
    students = {row["student_id"]: row for row in student_rows}
    subject_ids = list(dict.fromkeys(subject_id for _, subject_id in enrolled_pairs))
    attendance_rows = []
    offset = 0
    while True:
        page = (
            supabase.table("attendance_logs")
            .select("id,class_session_id,student_id,subject_id,is_present,timestamp")
            .in_("student_id", student_ids)
            .in_("subject_id", subject_ids)
            .order("id")
            .range(offset, offset + ATTENDANCE_LOG_PAGE_SIZE - 1)
            .execute()
            .data
            or []
        )
        attendance_rows.extend(page)
        if len(page) < ATTENDANCE_LOG_PAGE_SIZE:
            break
        offset += ATTENDANCE_LOG_PAGE_SIZE

    attendance_by_pair = {}
    for row in attendance_rows:
        attendance_by_pair.setdefault(
            (row.get("student_id"), row.get("subject_id")),
            [],
        ).append(row)

    shortages = []
    for (student_id, subject_id), subject in enrolled_pairs.items():
        metrics = calculate_subject_attendance(
            attendance_by_pair.get((student_id, subject_id), [])
        )
        if (
            metrics["total_classes"] == 0
            or metrics["attendance_percentage"] >= threshold
        ):
            continue
        student = students.get(student_id, {})
        shortages.append({
            "student_id": student_id,
            "student_name": student.get("name") or "Student",
            "usn": student.get("usn") or "",
            "subject_id": subject_id,
            "subject_name": subject.get("name") or subject.get("subject_code") or "Subject",
            "subject_code": subject.get("subject_code") or "",
            "parent_name": student.get("parent_name") or "",
            "parent_email": student.get("parent_email") or "",
            "required_percentage": threshold,
            **metrics,
        })
    shortages.sort(
        key=lambda row: (
            row["attendance_percentage"],
            row["student_name"].casefold(),
            row["subject_name"].casefold(),
        )
    )
    return shortages


def get_parent_notification_history(mentor_id, limit=500):
    get_parent_attendance_threshold(mentor_id)
    return (
        supabase.table("parent_attendance_notifications")
        .select(
            "*, students!inner(name,usn), subjects!inner(name,subject_code)"
        )
        .eq("sent_by_mentor", mentor_id)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
        .data
        or []
    )


def _reserve_notification(mentor_id, shortage):
    response = supabase.rpc(
        "reserve_parent_attendance_notification",
        {
            "p_mentor_id": mentor_id,
            "p_student_id": shortage["student_id"],
            "p_subject_id": shortage["subject_id"],
            "p_parent_email": validate_parent_email(shortage["parent_email"]),
            "p_attendance_percentage": shortage["attendance_percentage"],
            "p_required_percentage": shortage["required_percentage"],
            "p_total_classes": shortage["total_classes"],
            "p_attended_classes": shortage["attended_classes"],
            "p_missed_classes": shortage["missed_classes"],
        },
    ).execute()
    rows = response.data or []
    reservation = rows[0] if isinstance(rows, list) and rows else response.data
    if not reservation or reservation.get("duplicate"):
        return None
    return reservation.get("notification_id")


def send_parent_attendance_notification(
    mentor_id,
    student_id,
    subject_id,
    threshold,
):
    shortages = get_parent_attendance_shortages(mentor_id, threshold)
    shortage = next(
        (
            row for row in shortages
            if row["student_id"] == student_id and row["subject_id"] == subject_id
        ),
        None,
    )
    if not shortage:
        return {
            "student_id": student_id,
            "subject_id": subject_id,
            "notification_status": "failed",
            "message": "The student is not assigned to you or the latest attendance is no longer below the threshold.",
        }
    if not shortage["parent_email"]:
        return {
            "student_id": student_id,
            "subject_id": subject_id,
            "notification_status": "failed",
            "message": "Add a valid parent/guardian email to the student profile before sending.",
        }
    if not shortage["usn"]:
        return {
            "student_id": student_id,
            "subject_id": subject_id,
            "notification_status": "failed",
            "message": "The student must add a USN before a parent notification can be sent.",
        }

    notification_id = _reserve_notification(mentor_id, shortage)
    if notification_id is None:
        return {
            "student_id": student_id,
            "subject_id": subject_id,
            "notification_status": "pending",
            "message": "A notification for this student and subject is already in progress. Try again shortly.",
        }

    from src.services.email_service import send_parent_attendance_email

    result = send_parent_attendance_email(
        parent_email=shortage["parent_email"],
        parent_name=shortage["parent_name"],
        student_name=shortage["student_name"],
        usn=shortage["usn"],
        subject_name=shortage["subject_name"],
        total_classes=shortage["total_classes"],
        attended_classes=shortage["attended_classes"],
        missed_classes=shortage["missed_classes"],
        attendance_percentage=shortage["attendance_percentage"],
        required_percentage=shortage["required_percentage"],
    )
    status = "sent" if result["success"] else "failed"
    update = {
        "notification_status": status,
        "delivery_status": "unknown",
        "error_message": None if result["success"] else result["message"],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if result["success"]:
        update["brevo_message_id"] = result.get("message_id")
    supabase.table("parent_attendance_notifications").update(update).eq(
        "notification_id",
        notification_id,
    ).execute()
    return {
        "student_id": student_id,
        "subject_id": subject_id,
        "notification_id": notification_id,
        "notification_status": status,
        "message": result["message"],
    }


def send_parent_attendance_notifications(
    mentor_id,
    selections,
    threshold,
):
    results = []
    for student_id, subject_id in selections:
        try:
            result = send_parent_attendance_notification(
                mentor_id,
                student_id,
                subject_id,
                threshold,
            )
        except Exception as error:
            result = {
                "student_id": student_id,
                "subject_id": subject_id,
                "notification_status": "failed",
                "message": f"Could not process notification: {error}",
            }
        results.append(result)
    return results
