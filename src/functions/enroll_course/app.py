"""EnrollCourse: atomically enrol one approved course.

A single DynamoDB TransactWriteItems call does three things, all or nothing:

  1. Put Enrollments item          if it does not exist yet   (no duplicate enrolment)
  2. Update CourseSections         enrolledCount + 1 if enrolledCount < maxCapacity
  3. Update StudentTerms           registeredCredits + credits if the result <= maxCredits

Because the checks are conditions on the write itself, they still hold when
many executions run at the same time: two students racing for the last seat
cannot both get it, and two requests from one student cannot together exceed
the credit limit. A rejected course never changes the capacity.

Idempotency: if step 1 fails because the enrolment already exists *and* it
was written by this registrationId, an earlier attempt of this same task
already committed the transaction (e.g. a Lambda timeout after the commit).
That is reported as ENROLLED, so retries never double-count.
"""
import os

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from regcommon import faults
from regcommon.db import client, log, now_iso, to_dynamo
from regcommon.errors import TransientServiceError, tagged, wrap_client_error
from regcommon.rules import ALREADY_ENROLLED, CREDIT_LIMIT_EXCEEDED, SECTION_FULL

STEP = "ENROLL_COURSE"
_ser, _de = TypeSerializer(), TypeDeserializer()


def _m(d):
    return {k: _ser.serialize(v) for k, v in to_dynamo(d).items()}


def handler(event, _context):
    faults.maybe_fail(STEP, event.get("testOptions"), event.get("retryCount"))
    c = event["course"]
    reg_id, sid, semester = c["registrationId"], c["studentId"], c["semester"]
    credits, max_credits = int(c["credits"]), int(c["maxCredits"])
    base = {"courseId": c["courseId"], "sectionId": c["sectionId"], "credits": credits}

    if credits > max_credits:
        return _rejected(base, CREDIT_LIMIT_EXCEEDED, "Course credits exceed the student's limit")

    enrollment = {
        "studentTerm": f"{sid}#{semester}",
        "courseId": c["courseId"],
        "sectionId": c["sectionId"],
        "studentId": sid,
        "semester": semester,
        "registrationId": reg_id,
        "credits": credits,
        "schedule": c.get("schedule", []),
        "enrolledAt": now_iso(),
    }

    items = [
        {"Put": {
            "TableName": os.environ["ENROLLMENTS_TABLE"],
            "Item": _m(enrollment),
            "ConditionExpression": "attribute_not_exists(studentTerm)",
            "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
        }},
        {"Update": {
            "TableName": os.environ["SECTIONS_TABLE"],
            "Key": _m({"courseId": c["courseId"], "sectionKey": f"{semester}#{c['sectionId']}"}),
            "UpdateExpression": "SET enrolledCount = enrolledCount + :one, lastEnrolledAt = :now",
            "ConditionExpression": "attribute_exists(courseId) AND enrolledCount < maxCapacity",
            "ExpressionAttributeValues": _m({":one": 1, ":now": enrollment["enrolledAt"]}),
        }},
        {"Update": {
            "TableName": os.environ["STUDENT_TERMS_TABLE"],
            "Key": _m({"studentId": sid, "semester": semester}),
            "UpdateExpression": "SET registeredCredits = if_not_exists(registeredCredits, :zero) + :c, "
                                "updatedAt = :now ADD enrolledCourseCount :one",
            "ConditionExpression": "attribute_not_exists(registeredCredits) OR registeredCredits <= :limit",
            "ExpressionAttributeValues": _m({":zero": 0, ":c": credits, ":one": 1,
                                             ":limit": max_credits - credits, ":now": enrollment["enrolledAt"]}),
        }},
    ]

    try:
        client().transact_write_items(TransactItems=items)
    except ClientError as err:
        if err.response["Error"]["Code"] != "TransactionCanceledException":
            raise wrap_client_error(STEP, err) from err
        return _handle_cancel(err, base, reg_id)

    log("course_enrolled", registrationId=reg_id, studentId=sid, **base)
    return {**base, "status": "ENROLLED", "reason": None, "detail": "Enrolled"}


def _handle_cancel(err, base, reg_id):
    reasons = err.response.get("CancellationReasons", [])
    codes = [r.get("Code", "None") for r in reasons]

    if any(code in ("TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded") for code in codes):
        raise TransientServiceError(tagged(STEP, f"Transaction cancelled, will retry: {codes}"))

    if codes and codes[0] == "ConditionalCheckFailed":
        old = reasons[0].get("Item") or {}
        old_reg = _de.deserialize(old["registrationId"]) if "registrationId" in old else None
        if old_reg == reg_id:
            log("enrollment_already_committed", registrationId=reg_id, **base)
            return {**base, "status": "ENROLLED", "reason": None, "detail": "Already committed by this registration (idempotent retry)"}
        old_sec = _de.deserialize(old["sectionId"]) if "sectionId" in old else "?"
        return _rejected(base, ALREADY_ENROLLED, f"Already enrolled in section {old_sec} by {old_reg}")

    if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
        return _rejected(base, SECTION_FULL, "Section became full before the enrolment was committed")

    if len(codes) > 2 and codes[2] == "ConditionalCheckFailed":
        return _rejected(base, CREDIT_LIMIT_EXCEEDED, "Credit limit reached by enrolments committed in the meantime")

    raise TransientServiceError(tagged(STEP, f"Transaction cancelled for an unknown reason: {codes}"))


def _rejected(base, reason, detail):
    log("course_enrollment_rejected", reason=reason, detail=detail, **base)
    return {**base, "status": "REJECTED", "reason": reason, "detail": detail}
