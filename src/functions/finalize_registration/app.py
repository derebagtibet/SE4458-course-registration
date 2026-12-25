"""FinalizeRegistration: persist the result of the registration.

Every path of the workflow that reaches a business decision ends here:
invalid request, ineligible student / unpaid tuition, or the per-course
results. It writes one RegistrationItems row per requested course and updates
the Registrations row with the final status:

  APPROVED | PARTIALLY_APPROVED | REJECTED

All writes are plain puts/updates keyed by registrationId, so a retry of this
task produces the same data (idempotent).

Finalisation happens *before* the notification, so a notification failure can
never cause the registration to be processed again.
"""
from regcommon import faults
from regcommon.db import log, now_iso, table, to_dynamo
from regcommon.errors import wrap_client_error
from regcommon.rules import build_final_items

STEP = "FINALIZE"


def handler(event, _context):
    state = event["state"]
    req = state["request"]
    faults.maybe_fail(STEP, req.get("testOptions"), event.get("retryCount"))

    outcome, items, reasons = build_final_items(state)
    reg_id, now = req["registrationId"], now_iso()
    approved = [i for i in items if i["status"] == "ENROLLED"]
    approved_credits = sum(int(i.get("credits") or 0) for i in approved)

    try:
        with table("REGISTRATION_ITEMS_TABLE").batch_writer(overwrite_by_pkeys=["registrationId", "itemKey"]) as bw:
            for i in items:
                bw.put_item(Item=to_dynamo({
                    "registrationId": reg_id,
                    "itemKey": f"{i['courseId']}#{i['sectionId']}",
                    "courseId": i["courseId"],
                    "sectionId": i["sectionId"],
                    "studentId": req["studentId"],
                    "semester": req["semester"],
                    "registrationStatus": i["status"],
                    "rejectionReason": i.get("reason"),
                    "detail": i.get("detail"),
                    "credits": i.get("credits"),
                    "processedAt": now,
                }))

        table("REGISTRATIONS_TABLE").update_item(
            Key={"registrationId": reg_id},
            UpdateExpression=(
                "SET #s = :s, processedAt = :now, approvedCourseCount = :a, rejectedCourseCount = :r, "
                "approvedCredits = :ac, rejectionReasons = :reasons, notificationStatus = :pending"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=to_dynamo({
                ":s": outcome, ":now": now, ":a": len(approved), ":r": len(items) - len(approved),
                ":ac": approved_credits, ":reasons": reasons, ":pending": "PENDING",
            }),
        )
    except Exception as err:
        raise wrap_client_error(STEP, err) from err

    log("registration_finalized", registrationId=reg_id, outcome=outcome,
        approved=[i["courseId"] for i in approved], reasons=reasons)
    return {
        "registrationId": reg_id,
        "studentId": req["studentId"],
        "semester": req["semester"],
        "outcome": outcome,
        "approvedCredits": approved_credits,
        "items": items,
        "reasons": reasons,
        "processedAt": now,
        "student": ((state.get("studentChecks") or {}).get("eligibility") or {}).get("student"),
    }
