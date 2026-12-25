"""Course-level business rules (pure logic, no AWS).

Used by evaluate_course (per course) and plan_enrollment (across courses).
"""

DAY_ORDER = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}

# Rejection reason codes, stored in RegistrationItems.rejectionReason
COURSE_NOT_FOUND = "COURSE_NOT_FOUND"
SECTION_NOT_FOUND = "SECTION_NOT_FOUND"
ALREADY_COMPLETED = "ALREADY_COMPLETED"
ALREADY_ENROLLED = "ALREADY_ENROLLED"
PREREQUISITE_NOT_SATISFIED = "PREREQUISITE_NOT_SATISFIED"
SECTION_FULL = "SECTION_FULL"
TIMETABLE_CONFLICT = "TIMETABLE_CONFLICT"
CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def slots_overlap(a: dict, b: dict) -> bool:
    """Two weekly slots overlap if they share a day and their intervals intersect.

    Intervals are half-open [start, end): a class ending 10:50 does not clash
    with one starting 10:50.
    """
    if a["day"] != b["day"]:
        return False
    return _minutes(a["start"]) < _minutes(b["end"]) and _minutes(b["start"]) < _minutes(a["end"])


def schedules_conflict(s1: list, s2: list) -> bool:
    return any(slots_overlap(x, y) for x in s1 or [] for y in s2 or [])


def missing_prerequisites(prerequisites: list, passed_courses: list) -> list:
    """Return prerequisite course ids that the student has not PASSED."""
    passed = set(passed_courses or [])
    return [p for p in prerequisites or [] if p not in passed]


def evaluate_single_course(course_req: dict, course: dict | None, section: dict | None, context: dict) -> dict:
    """Evaluate one requested course against the catalogue and the student's history.

    `context` comes from load_student_context:
        passedCourses: [courseId]
        existingEnrollments: [{courseId, sectionId, credits, schedule}]
    Capacity here is a *read-time* check; the authoritative check is the
    conditional write in enroll_course.
    """
    cid, sid = course_req["courseId"], course_req["sectionId"]
    base = {"courseId": cid, "sectionId": sid}

    if not course:
        return {**base, "eligible": False, "reason": COURSE_NOT_FOUND,
                "detail": f"Course {cid} does not exist"}
    base["credits"] = int(course.get("credits", 0))
    base["courseName"] = course.get("courseName", cid)

    if not section:
        return {**base, "eligible": False, "reason": SECTION_NOT_FOUND,
                "detail": f"Section {sid} of {cid} is not offered in this semester"}
    base["schedule"] = section.get("schedule", [])

    if cid in set(context.get("passedCourses", [])):
        return {**base, "eligible": False, "reason": ALREADY_COMPLETED,
                "detail": f"{cid} has already been completed successfully"}

    for e in context.get("existingEnrollments", []):
        if e["courseId"] == cid:
            return {**base, "eligible": False, "reason": ALREADY_ENROLLED,
                    "detail": f"Already enrolled in {cid} section {e['sectionId']} this semester"}

    missing = missing_prerequisites(course.get("prerequisites", []), context.get("passedCourses", []))
    if missing:
        return {**base, "eligible": False, "reason": PREREQUISITE_NOT_SATISFIED,
                "detail": f"Missing prerequisite(s): {', '.join(missing)}"}

    if int(section.get("enrolledCount", 0)) >= int(section.get("maxCapacity", 0)):
        return {**base, "eligible": False, "reason": SECTION_FULL,
                "detail": f"{cid}-{sid} is full ({section.get('enrolledCount')}/{section.get('maxCapacity')})"}

    return {**base, "eligible": True, "reason": None, "detail": "Eligible"}


def plan_enrollment(evaluations: list, existing_enrollments: list, registered_credits: int, max_credits: int) -> dict:
    """Decide which eligible courses to enrol, in request order.

    Rules (README assumptions A7, A8):
    1. A course that clashes with an existing enrolment is rejected.
    2. Inside the request, the course listed first wins; a later course that
       clashes with an already-accepted one is rejected.
    3. Courses are accepted in request order while total credits stay within
       the limit; a course that would exceed it is rejected and the planner
       keeps checking later (possibly smaller) courses.
    """
    to_enroll, rejected = [], []
    accepted_schedules = [e.get("schedule", []) for e in existing_enrollments or []]
    accepted_names = [f"{e['courseId']}-{e['sectionId']}" for e in existing_enrollments or []]
    credits = int(registered_credits or 0)

    for ev in sorted(evaluations, key=lambda e: e.get("index", 0)):
        if not ev.get("eligible"):
            rejected.append(ev)
            continue

        clash = next(
            (name for name, sch in zip(accepted_names, accepted_schedules)
             if schedules_conflict(ev.get("schedule", []), sch)),
            None,
        )
        if clash:
            rejected.append({**ev, "eligible": False, "reason": TIMETABLE_CONFLICT,
                             "detail": f"Timetable conflicts with {clash}"})
            continue

        if credits + int(ev.get("credits", 0)) > int(max_credits):
            rejected.append({**ev, "eligible": False, "reason": CREDIT_LIMIT_EXCEEDED,
                             "detail": f"Adding {ev.get('credits')} credits would give {credits + int(ev.get('credits', 0))}"
                                       f" > limit {max_credits}"})
            continue

        credits += int(ev.get("credits", 0))
        accepted_schedules.append(ev.get("schedule", []))
        accepted_names.append(f"{ev['courseId']}-{ev['sectionId']}")
        to_enroll.append(ev)

    return {"toEnroll": to_enroll, "rejected": rejected, "plannedCredits": credits}


def overall_outcome(items: list) -> str:
    """APPROVED if every course enrolled, REJECTED if none, else PARTIALLY_APPROVED."""
    if not items:
        return "REJECTED"
    ok = sum(1 for i in items if i.get("status") == "ENROLLED")
    if ok == len(items):
        return "APPROVED"
    if ok == 0:
        return "REJECTED"
    return "PARTIALLY_APPROVED"


def build_final_items(state: dict) -> tuple:
    """Turn the workflow state into (outcome, items, reasons).

    Request-level rejections (invalid request, ineligible student, unpaid
    tuition) reject every requested course with the same reason. Otherwise
    each course keeps its own result (partial approval, assumption A4).
    """
    req = state["request"]
    validation = state.get("validation") or {"valid": True}

    def reject_all(reason, detail):
        items = [{"courseId": c["courseId"], "sectionId": c["sectionId"], "status": "REJECTED",
                  "reason": reason, "detail": detail} for c in req.get("courses", [])]
        return "REJECTED", items

    if not validation.get("valid", True):
        errs = validation.get("errors", [])
        outcome, items = reject_all("INVALID_REQUEST", "; ".join(errs))
        return outcome, items, ["INVALID_REQUEST"] + errs

    checks = state.get("studentChecks") or {}
    failed = [c for c in (checks.get("eligibility"), checks.get("tuition")) if c and not c.get("passed")]
    if failed:
        reasons = []
        for c in failed:
            if c["reason"] not in reasons:
                reasons.append(c["reason"])
        outcome, items = reject_all(reasons[0], "; ".join(c["detail"] for c in failed))
        return outcome, items, reasons

    plan = state.get("plan") or {}
    items = [
        {"courseId": r["courseId"], "sectionId": r["sectionId"], "status": "REJECTED",
         "reason": r.get("reason"), "detail": r.get("detail"), "credits": r.get("credits")}
        for r in plan.get("rejected", [])
    ]
    items += [
        {"courseId": r["courseId"], "sectionId": r["sectionId"], "status": r["status"],
         "reason": r.get("reason"), "detail": r.get("detail"), "credits": r.get("credits")}
        for r in state.get("enrollmentResults") or []
    ]
    order = {(c["courseId"], c["sectionId"]): i for i, c in enumerate(req.get("courses", []))}
    items.sort(key=lambda i: order.get((i["courseId"], i["sectionId"]), 999))
    reasons = sorted({i["reason"] for i in items if i.get("reason")})
    return overall_outcome(items), items, reasons
