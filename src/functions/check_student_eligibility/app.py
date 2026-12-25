"""CheckStudentEligibility: is the student allowed to register this semester?

Eligible means (README assumption A2):
* the student exists in the Students table,
* eligibilityStatus is ACTIVE (not INACTIVE, SUSPENDED or GRADUATED),
* the requested semester is the semester currently open for registration
  (ACTIVE_SEMESTER environment variable).

Returns {check, passed, reason, detail, student} where `student` carries the
data later steps need (maxCredits, name).
"""
import os

from regcommon import faults
from regcommon.db import get_item, log

STEP = "CHECK_ELIGIBILITY"


def handler(event, _context):
    faults.maybe_fail(STEP, event.get("testOptions"), event.get("retryCount"))
    sid, semester = event["studentId"], event["semester"]
    student = get_item("STUDENTS_TABLE", {"studentId": sid}, STEP)

    result = {"check": "ELIGIBILITY", "passed": True, "reason": None, "detail": "Student is eligible", "student": None}

    if not student:
        result.update(passed=False, reason="STUDENT_NOT_FOUND", detail=f"Student {sid} does not exist")
    else:
        result["student"] = {
            "studentId": sid,
            "name": student.get("name"),
            "email": student.get("email"),
            "maxCredits": int(student.get("maxCredits", 0)),
        }
        status = student.get("eligibilityStatus")
        active_semester = os.environ.get("ACTIVE_SEMESTER")
        if status != "ACTIVE":
            result.update(passed=False, reason="STUDENT_NOT_ELIGIBLE",
                          detail=f"Student status is {status}")
        elif active_semester and semester != active_semester:
            result.update(passed=False, reason="SEMESTER_NOT_OPEN",
                          detail=f"Registration is open only for {active_semester}")

    log("eligibility_checked", studentId=sid, passed=result["passed"], reason=result["reason"])
    return result
