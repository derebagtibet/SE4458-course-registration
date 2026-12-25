from regcommon.rules import (evaluate_single_course, overall_outcome, plan_enrollment,
                             schedules_conflict, slots_overlap)
from regcommon.validation import normalise_request, validate_request


def slot(day, s, e):
    return {"day": day, "start": s, "end": e}


def test_overlap_same_day():
    assert slots_overlap(slot("MON", "09:00", "10:50"), slot("MON", "10:00", "11:00"))


def test_back_to_back_is_not_a_conflict():
    assert not slots_overlap(slot("MON", "09:00", "10:50"), slot("MON", "10:50", "12:00"))


def test_different_days_do_not_conflict():
    assert not schedules_conflict([slot("MON", "09:00", "12:00")], [slot("TUE", "09:00", "12:00")])


def test_valid_request():
    assert validate_request({"registrationId": "REG-1001", "studentId": "STU-101", "semester": "2026-FALL",
                             "courses": [{"courseId": "SE4458", "sectionId": "01"}]}) == []


def test_invalid_request_reports_every_problem():
    errs = validate_request({"registrationId": "X", "studentId": "101", "semester": "FALL",
                             "courses": [{"courseId": "SE4458"}, {"courseId": "SE4458", "sectionId": "01"}]})
    assert len(errs) == 5


def test_normalise_gives_placeholders():
    n = normalise_request("not an object", "REG-INVALID-1")
    assert n["registrationId"] == "REG-INVALID-1" and n["courses"] == [] and n["testOptions"] == {}


def test_failed_course_does_not_satisfy_prerequisite():
    course = {"courseId": "SE3355", "credits": 3, "prerequisites": ["SE2226"]}
    section = {"maxCapacity": 10, "enrolledCount": 0, "schedule": []}
    r = evaluate_single_course({"courseId": "SE3355", "sectionId": "01"}, course, section,
                               {"passedCourses": ["SE1101"], "existingEnrollments": []})
    assert r["reason"] == "PREREQUISITE_NOT_SATISFIED"


def test_full_section():
    course = {"courseId": "SE4471", "credits": 3, "prerequisites": []}
    section = {"maxCapacity": 2, "enrolledCount": 2, "schedule": []}
    r = evaluate_single_course({"courseId": "SE4471", "sectionId": "01"}, course, section, {})
    assert r["reason"] == "SECTION_FULL"


def ev(i, cid, credits, sch):
    return {"index": i, "courseId": cid, "sectionId": "01", "credits": credits, "schedule": sch, "eligible": True}


def test_first_listed_course_wins_conflict():
    plan = plan_enrollment([ev(0, "A", 3, [slot("TUE", "13:00", "15:50")]),
                            ev(1, "B", 3, [slot("TUE", "14:00", "15:00")])], [], 0, 21)
    assert [c["courseId"] for c in plan["toEnroll"]] == ["A"]
    assert plan["rejected"][0]["reason"] == "TIMETABLE_CONFLICT"


def test_credit_limit_skips_and_continues():
    plan = plan_enrollment([ev(0, "A", 4, []), ev(1, "B", 4, []), ev(2, "C", 1, [])], [], 0, 9)
    assert [c["courseId"] for c in plan["toEnroll"]] == ["A", "B", "C"]
    plan = plan_enrollment([ev(0, "A", 4, []), ev(1, "B", 4, []), ev(2, "C", 3, []), ev(3, "D", 1, [])], [], 0, 9)
    assert [c["courseId"] for c in plan["toEnroll"]] == ["A", "B", "D"]


def test_existing_credits_count():
    plan = plan_enrollment([ev(0, "A", 3, [])], [], 18, 20)
    assert plan["rejected"][0]["reason"] == "CREDIT_LIMIT_EXCEEDED"


def test_outcomes():
    assert overall_outcome([{"status": "ENROLLED"}]) == "APPROVED"
    assert overall_outcome([{"status": "ENROLLED"}, {"status": "REJECTED"}]) == "PARTIALLY_APPROVED"
    assert overall_outcome([{"status": "REJECTED"}]) == "REJECTED"
    assert overall_outcome([]) == "REJECTED"
