"""LoadStudentContext: academic history and current enrolments for the student.

Runs in parallel with the eligibility and tuition checks. The result is shared
with every course evaluation in the Map state, so each course does not have
to read the history again.

Output:
  passedCourses:       course ids with completion status PASSED
  existingEnrollments: [{courseId, sectionId, credits, schedule}] in this semester
  registeredCredits:   credits already registered this semester
"""
from boto3.dynamodb.conditions import Key

from regcommon import faults
from regcommon.db import get_item, log, query_all

STEP = "LOAD_STUDENT_CONTEXT"


def handler(event, _context):
    faults.maybe_fail(STEP, event.get("testOptions"), event.get("retryCount"))
    sid, semester = event["studentId"], event["semester"]

    history = query_all("HISTORY_TABLE", STEP, KeyConditionExpression=Key("studentId").eq(sid))
    passed = sorted({h["courseId"] for h in history if h.get("completionStatus") == "PASSED"})

    enrolments = query_all(
        "ENROLLMENTS_TABLE", STEP,
        KeyConditionExpression=Key("studentTerm").eq(f"{sid}#{semester}"),
    )
    existing = [
        {"courseId": e["courseId"], "sectionId": e["sectionId"],
         "credits": int(e.get("credits", 0)), "schedule": e.get("schedule", [])}
        for e in enrolments
    ]

    term = get_item("STUDENT_TERMS_TABLE", {"studentId": sid, "semester": semester}, STEP) or {}
    registered = int(term.get("registeredCredits", sum(e["credits"] for e in existing)))

    log("student_context_loaded", studentId=sid, passed=len(passed), enrolled=len(existing), credits=registered)
    return {"passedCourses": passed, "existingEnrollments": existing, "registeredCredits": registered}
