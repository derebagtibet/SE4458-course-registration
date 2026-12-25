"""EvaluateCourse: runs once per requested course inside the Map state.

Checks, for a single course (README assumptions A3-A6):
  course exists -> section offered this semester -> not already completed ->
  not already enrolled -> prerequisites PASSED -> section has free seats.

Timetable and credit-limit checks need to look at all courses together, so
they are done afterwards by PlanEnrollment.
"""
from regcommon import faults
from regcommon.db import get_item, log
from regcommon.rules import evaluate_single_course

STEP = "EVALUATE_COURSE"


def handler(event, _context):
    faults.maybe_fail(STEP, event.get("testOptions"), event.get("retryCount"))
    req = event["course"]
    semester = event["semester"]

    course = get_item("COURSES_TABLE", {"courseId": req["courseId"]}, STEP)
    section = None
    if course:
        section = get_item(
            "SECTIONS_TABLE",
            {"courseId": req["courseId"], "sectionKey": f"{semester}#{req['sectionId']}"},
            STEP,
        )

    result = evaluate_single_course(req, course, section, event.get("context") or {})
    result["index"] = int(event.get("index", 0))
    log("course_evaluated", studentId=event["studentId"], courseId=req["courseId"],
        sectionId=req["sectionId"], eligible=result["eligible"], reason=result["reason"])
    return result
