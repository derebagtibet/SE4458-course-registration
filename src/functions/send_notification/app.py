"""SendNotification: simulated student notification.

No real e-mail/SMS provider is used (allowed by the assignment). The message
is written to CloudWatch Logs and stored on the Registrations item
(notificationStatus = SENT, notificationMessage, notifiedAt).

If this task keeps failing, the state machine's Catch block marks
notificationStatus = FAILED and the execution still succeeds: the registration
was already persisted by FinalizeRegistration and is never repeated.
"""
from regcommon import faults
from regcommon.db import log, now_iso, table
from regcommon.errors import wrap_client_error

STEP = "NOTIFY"


def build_message(result: dict, name: str | None) -> str:
    lines = [f"Dear {name or result['studentId']},",
             f"Your registration {result['registrationId']} for {result['semester']} is {result['outcome']}."]
    for i in result.get("items", []):
        mark = "ENROLLED" if i["status"] == "ENROLLED" else f"REJECTED ({i.get('reason')})"
        lines.append(f"  - {i['courseId']}-{i['sectionId']}: {mark}")
    lines.append(f"Approved credits: {result.get('approvedCredits', 0)}")
    return "\n".join(lines)


def handler(event, _context):
    faults.maybe_fail(STEP, event.get("testOptions"), event.get("retryCount"))
    result = event["result"]
    student = event.get("student") or {}
    message = build_message(result, student.get("name"))
    now = now_iso()

    try:
        table("REGISTRATIONS_TABLE").update_item(
            Key={"registrationId": result["registrationId"]},
            UpdateExpression="SET notificationStatus = :s, notificationMessage = :m, notifiedAt = :t",
            ExpressionAttributeValues={":s": "SENT", ":m": message, ":t": now},
        )
    except Exception as err:
        raise wrap_client_error(STEP, err) from err

    log("notification_sent", registrationId=result["registrationId"],
        channel="SIMULATED_EMAIL", to=student.get("email"), message=message)
    return {"notificationStatus": "SENT", "notifiedAt": now}
