"""ClaimRegistration: idempotency guard for duplicate registration requests.

A request is identified by its registrationId. The first execution creates the
Registrations item with status PROCESSING using a conditional write. Any later
execution for the same registrationId (the same file uploaded again, or a
duplicate S3/EventBridge delivery) is reported as a duplicate and the workflow
stops without touching enrolments or capacity.

Exception: a registration whose previous attempt ended in FAILED may be
re-claimed, so a request that hit a permanent service failure can be
re-submitted after the problem is fixed.
"""
from botocore.exceptions import ClientError

from regcommon.db import log, now_iso, table
from regcommon.errors import wrap_client_error

STEP = "CLAIM_REGISTRATION"


def handler(event, _context):
    req, source = event["request"], event["source"]
    reg_id = req["registrationId"]
    now = now_iso()
    tbl = table("REGISTRATIONS_TABLE")

    item = {
        "registrationId": reg_id,
        "studentId": req["studentId"],
        "semester": req["semester"],
        "status": "PROCESSING",
        "receivedAt": now,
        "requestedCourses": req["courses"],
        "sourceKey": f"s3://{source['bucket']}/{source['key']}",
        "sourceEtag": source.get("etag", ""),
        "executionArn": event.get("executionArn", ""),
        "attempt": 1,
    }

    try:
        tbl.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(registrationId) OR #s = :failed",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":failed": "FAILED"},
        )
        log("registration_claimed", registrationId=reg_id, executionArn=item["executionArn"])
        return {"duplicate": False, "receivedAt": now}
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise wrap_client_error(STEP, err) from err

    # Duplicate: record that it happened, but change nothing else.
    try:
        resp = tbl.update_item(
            Key={"registrationId": reg_id},
            UpdateExpression="ADD duplicateCount :one SET lastDuplicateAt = :now, lastDuplicateSource = :src",
            ExpressionAttributeValues={":one": 1, ":now": now, ":src": item["sourceKey"]},
            ReturnValues="ALL_NEW",
        )
    except ClientError as err:
        raise wrap_client_error(STEP, err) from err

    previous = resp["Attributes"].get("status")
    log("duplicate_registration_ignored", registrationId=reg_id, previousStatus=previous)
    return {"duplicate": True, "previousStatus": previous, "receivedAt": now}
