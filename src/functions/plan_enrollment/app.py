"""PlanEnrollment: resolve timetable conflicts and the credit limit across courses.

Input:  {evaluations, context, maxCredits, registrationId, studentId, semester}
Output: {toEnroll: [...], rejected: [...], plannedCredits}

Each toEnroll item carries everything EnrollCourse needs, so the enrolment
Map does not have to read any more data.
"""
from regcommon import faults
from regcommon.db import log
from regcommon.rules import plan_enrollment

STEP = "PLAN_ENROLLMENT"


def handler(event, _context):
    faults.maybe_fail(STEP, event.get("testOptions"), event.get("retryCount"))
    ctx = event.get("context") or {}
    max_credits = int(event.get("maxCredits") or 0)

    plan = plan_enrollment(
        event.get("evaluations") or [],
        ctx.get("existingEnrollments", []),
        ctx.get("registeredCredits", 0),
        max_credits,
    )

    common = {
        "registrationId": event["registrationId"],
        "studentId": event["studentId"],
        "semester": event["semester"],
        "maxCredits": max_credits,
    }
    plan["toEnroll"] = [{**common, **c} for c in plan["toEnroll"]]

    log("enrollment_planned", registrationId=event["registrationId"],
        toEnroll=[c["courseId"] for c in plan["toEnroll"]],
        rejected={c["courseId"]: c["reason"] for c in plan["rejected"]},
        plannedCredits=plan["plannedCredits"])
    return plan
