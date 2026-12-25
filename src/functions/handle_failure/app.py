"""HandleFailure: called by the Catch blocks when a step fails permanently
(or a temporary failure is still failing after all retries).

* Marks the Registrations item as FAILED with the failing step, error type and
  message, so it is visible in the database and in the report.
* Courses that were already enrolled before the failure stay enrolled; they
  are listed in failureContext so an operator can see them. Because the
  registration is FAILED it may be re-submitted, and EnrollCourse is
  idempotent, so re-processing does not double-enrol.

The execution then ends in the RegistrationFailed Fail state, so it shows as
Failed in the Step Functions console and in CloudWatch metrics.
"""
import json
import re

from regcommon.db import log, now_iso, table, to_dynamo
from regcommon.errors import wrap_client_error

STEP = "HANDLE_FAILURE"


def parse_error(error: dict) -> dict:
    err_name = (error or {}).get("Error", "Unknown")
    cause_raw = (error or {}).get("Cause", "")
    message = cause_raw
    try:
        cause = json.loads(cause_raw)
        message = cause.get("errorMessage", cause_raw)
        err_name = cause.get("errorType", err_name)
    except (TypeError, json.JSONDecodeError):
        pass
    m = re.match(r"^\[([A-Z_]+)\]", message or "")
    return {"errorType": err_name, "message": (message or "")[:1000], "failedStep": m.group(1) if m else "UNKNOWN"}


def handler(event, _context):
    state = event["state"]
    req = state.get("request") or {}
    info = parse_error(state.get("error"))
    reg_id = req.get("registrationId")
    enrolled = [r["courseId"] for r in state.get("enrollmentResults") or [] if r.get("status") == "ENROLLED"]

    log("registration_failed", registrationId=reg_id, **info, enrolledBeforeFailure=enrolled)

    if reg_id:
        try:
            table("REGISTRATIONS_TABLE").update_item(
                Key={"registrationId": reg_id},
                UpdateExpression="SET #s = :s, failedAt = :t, failure = :f, studentId = if_not_exists(studentId, :sid), "
                                 "semester = if_not_exists(semester, :sem), receivedAt = if_not_exists(receivedAt, :t)",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=to_dynamo({
                    ":s": "FAILED", ":t": now_iso(),
                    ":f": {**info, "enrolledBeforeFailure": enrolled},
                    ":sid": req.get("studentId", "UNKNOWN"), ":sem": req.get("semester", "UNKNOWN"),
                }),
            )
        except Exception as err:
            raise wrap_client_error(STEP, err) from err

    return {**info, "registrationId": reg_id}
