"""CheckTuition: does the student have outstanding tuition payments?

Runs in parallel with CheckStudentEligibility. A student passes when
tuitionStatus is PAID (or SCHOLARSHIP) and outstandingBalance is 0.
"""
from regcommon import faults
from regcommon.db import get_item, log

STEP = "CHECK_TUITION"
CLEARED = {"PAID", "SCHOLARSHIP"}


def handler(event, _context):
    faults.maybe_fail(STEP, event.get("testOptions"), event.get("retryCount"))
    sid = event["studentId"]
    student = get_item("STUDENTS_TABLE", {"studentId": sid}, STEP)

    if not student:
        result = {"check": "TUITION", "passed": False, "reason": "STUDENT_NOT_FOUND",
                  "detail": f"Student {sid} does not exist"}
    else:
        status = student.get("tuitionStatus")
        balance = float(student.get("outstandingBalance", 0) or 0)
        if status in CLEARED and balance <= 0:
            result = {"check": "TUITION", "passed": True, "reason": None, "detail": "No outstanding tuition"}
        else:
            result = {"check": "TUITION", "passed": False, "reason": "OUTSTANDING_TUITION",
                      "detail": f"Tuition status {status}, outstanding balance {balance:.2f}"}

    log("tuition_checked", studentId=sid, passed=result["passed"], reason=result["reason"])
    return result
