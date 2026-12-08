from html import escape

import httpx

from src.database.config import get_brevo_config
from src.database.db import validate_parent_email


BREVO_TRANSACTIONAL_EMAIL_URL = "https://api.brevo.com/v3/smtp/email"


def build_parent_attendance_email(
    *,
    parent_email,
    parent_name,
    student_name,
    usn,
    subject_name,
    total_classes,
    attended_classes,
    missed_classes,
    attendance_percentage,
    required_percentage,
):
    recipient = validate_parent_email(parent_email)
    greeting_name = escape(parent_name or "Parent/Guardian")
    student = escape(student_name or "Student")
    student_usn = escape(usn or "Not provided")
    subject = escape(subject_name or "Subject")
    plain_student_name = " ".join(str(student_name or "Student").split())
    plain_subject_name = " ".join(str(subject_name or "Subject").split())
    subject_line = (
        f"Attendance Shortage Alert - {plain_student_name} - "
        f"{plain_subject_name}"
    )
    fields = (
        ("Student Name", student),
        ("USN", student_usn),
        ("Subject", subject),
        ("Total Classes Conducted", str(total_classes)),
        ("Classes Attended", str(attended_classes)),
        ("Classes Missed", str(missed_classes)),
        ("Current Attendance", f"{attendance_percentage:.1f}%"),
        ("Required Attendance", f"{required_percentage:.1f}%"),
    )
    rows = "".join(
        "<tr>"
        f'<th style="padding:8px;text-align:left;border-bottom:1px solid #e5e7eb">{label}</th>'
        f'<td style="padding:8px;border-bottom:1px solid #e5e7eb">{value}</td>'
        "</tr>"
        for label, value in fields
    )
    html_content = f"""\
<!doctype html>
<html>
  <body style="margin:0;padding:24px;background:#f3f4f6;font-family:Arial,sans-serif;color:#172033">
    <main style="max-width:640px;margin:auto;padding:24px;background:#ffffff;border-radius:12px">
      <h2 style="margin-top:0;color:#173b70">Attendance Shortage Alert</h2>
      <p>Dear {greeting_name},</p>
      <p>Your ward's attendance in the following subject is below the required percentage.</p>
      <table style="width:100%;border-collapse:collapse">{rows}</table>
      <p><strong>Attendance Status:</strong> Shortage of Attendance</p>
      <p>Please discuss this matter with your ward and encourage regular attendance.
         For further information, contact the respective subject mentor.</p>
      <p>Regards,<br>SmartAttend - Attendance Management System<br>
         Department of Computer Science and Engineering</p>
    </main>
  </body>
</html>"""
    text_content = (
        f"Dear {parent_name or 'Parent/Guardian'},\n\n"
        "Your ward's attendance is below the required percentage.\n\n"
        f"Student Name: {student_name or 'Student'}\n"
        f"USN: {usn or 'Not provided'}\n"
        f"Subject: {subject_name or 'Subject'}\n"
        f"Total Classes Conducted: {total_classes}\n"
        f"Classes Attended: {attended_classes}\n"
        f"Classes Missed: {missed_classes}\n"
        f"Current Attendance: {attendance_percentage:.1f}%\n"
        f"Required Attendance: {required_percentage:.1f}%\n"
        "Attendance Status: Shortage of Attendance\n\n"
        "Please encourage regular attendance. For further information, contact "
        "the respective subject mentor.\n\n"
        "Regards,\nSmartAttend - Attendance Management System\n"
        "Department of Computer Science and Engineering"
    )
    return {
        "recipient": recipient,
        "subject": subject_line,
        "html": html_content,
        "text": text_content,
    }


def send_parent_attendance_email(**details):
    config = get_brevo_config()
    if not config["api_key"]:
        return {"success": False, "message": "BREVO_API_KEY is not configured."}
    if not config["sender_email"] or not config["sender_name"]:
        return {
            "success": False,
            "message": "SENDER_EMAIL and SENDER_NAME must be configured.",
        }

    try:
        email = build_parent_attendance_email(**details)
    except ValueError as error:
        return {"success": False, "message": str(error)}

    payload = {
        "sender": {
            "name": config["sender_name"],
            "email": config["sender_email"],
        },
        "to": [{"email": email["recipient"]}],
        "subject": email["subject"],
        "htmlContent": email["html"],
        "textContent": email["text"],
    }
    try:
        response = httpx.post(
            BREVO_TRANSACTIONAL_EMAIL_URL,
            headers={
                "api-key": config["api_key"],
                "accept": "application/json",
                "content-type": "application/json",
            },
            json=payload,
            timeout=20,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        return {
            "success": False,
            "message": f"Brevo rejected the email (HTTP {error.response.status_code}).",
        }
    except httpx.RequestError:
        return {
            "success": False,
            "message": "Could not connect to Brevo. Check the network and API settings.",
        }

    try:
        message_id = response.json().get("messageId")
    except ValueError:
        message_id = None
    return {
        "success": True,
        "message": "Brevo accepted the email for delivery.",
        "message_id": message_id,
    }
