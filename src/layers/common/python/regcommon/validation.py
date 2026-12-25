"""Structural validation of a registration request (pure logic, no AWS).

What makes a request valid (see README, assumption A1):
* registrationId: "REG-" followed by 1-40 letters, digits or dashes
* studentId:      "STU-" followed by digits
* semester:       "YYYY-FALL" | "YYYY-SPRING" | "YYYY-SUMMER"
* courses:        1..MAX_COURSES items, each with non-empty courseId and sectionId
* the same courseId may not appear twice in one request
* optional testOptions must be an object
"""
import re

MAX_COURSES = 8

REG_ID_RE = re.compile(r"^REG-[A-Za-z0-9-]{1,40}$")
STUDENT_ID_RE = re.compile(r"^STU-\d{1,10}$")
SEMESTER_RE = re.compile(r"^\d{4}-(FALL|SPRING|SUMMER)$")
COURSE_ID_RE = re.compile(r"^[A-Z]{2,5}\d{3,4}$")
SECTION_ID_RE = re.compile(r"^\d{2}$")


def validate_request(req) -> list:
    """Return a list of error strings. An empty list means the request is valid."""
    errors = []
    if not isinstance(req, dict):
        return ["Request body must be a JSON object"]

    reg_id = req.get("registrationId")
    if not isinstance(reg_id, str) or not REG_ID_RE.match(reg_id):
        errors.append("registrationId is missing or malformed (expected REG-xxxx)")

    student_id = req.get("studentId")
    if not isinstance(student_id, str) or not STUDENT_ID_RE.match(student_id):
        errors.append("studentId is missing or malformed (expected STU-<digits>)")

    semester = req.get("semester")
    if not isinstance(semester, str) or not SEMESTER_RE.match(semester):
        errors.append("semester is missing or malformed (expected YYYY-FALL|SPRING|SUMMER)")

    courses = req.get("courses")
    if not isinstance(courses, list) or not courses:
        errors.append("courses must be a non-empty list")
    else:
        if len(courses) > MAX_COURSES:
            errors.append(f"a request may contain at most {MAX_COURSES} courses")
        seen = set()
        for i, c in enumerate(courses):
            if not isinstance(c, dict):
                errors.append(f"courses[{i}] must be an object")
                continue
            cid, sid = c.get("courseId"), c.get("sectionId")
            if not isinstance(cid, str) or not COURSE_ID_RE.match(cid):
                errors.append(f"courses[{i}].courseId is missing or malformed")
            if not isinstance(sid, str) or not SECTION_ID_RE.match(sid):
                errors.append(f"courses[{i}].sectionId is missing or malformed (expected two digits)")
            if isinstance(cid, str):
                if cid in seen:
                    errors.append(f"course {cid} appears more than once in the request")
                seen.add(cid)

    opts = req.get("testOptions")
    if opts is not None and not isinstance(opts, dict):
        errors.append("testOptions must be an object when present")

    return errors


def normalise_request(req: dict, fallback_id: str) -> dict:
    """Return a request with every field the state machine references.

    Step Functions JSONPath fails on missing paths, so invalid requests still
    get a placeholder registrationId, studentId, semester, courses and
    testOptions.
    """
    req = req if isinstance(req, dict) else {}
    courses = req.get("courses") if isinstance(req.get("courses"), list) else []
    reg_id = req.get("registrationId")
    return {
        "registrationId": reg_id if isinstance(reg_id, str) and REG_ID_RE.match(reg_id) else fallback_id,
        "studentId": req.get("studentId") if isinstance(req.get("studentId"), str) else "UNKNOWN",
        "semester": req.get("semester") if isinstance(req.get("semester"), str) else "UNKNOWN",
        "courses": [
            {"courseId": str(c.get("courseId", "")), "sectionId": str(c.get("sectionId", ""))}
            for c in courses
            if isinstance(c, dict)
        ],
        "testOptions": req.get("testOptions") if isinstance(req.get("testOptions"), dict) else {},
    }
