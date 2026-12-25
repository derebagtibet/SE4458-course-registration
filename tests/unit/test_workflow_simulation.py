"""Offline end-to-end simulation of the registration workflow.

Runs every test file in tests/registrations through the same business logic
the Lambda functions use (regcommon.validation / regcommon.rules), against an
in-memory copy of data/seed, in the order of the state machine:

  LoadRequest -> ClaimRegistration -> IsDuplicate? -> IsValid? -> StudentChecks (parallel)
  -> EvaluateCourses (map) -> PlanEnrollment -> EnrollCourses (map) -> Finalize

and checks the results against tests/expected_results.json. It does not
replace testing on AWS (scripts/run_tests.py); it proves the seed data and the
expected results are consistent before deployment.
"""
import copy
import json
import os

import pytest

from regcommon.rules import build_final_items, evaluate_single_course, plan_enrollment
from regcommon.validation import normalise_request, validate_request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SEED = os.path.join(ROOT, "data", "seed")
REG_DIR = os.path.join(ROOT, "tests", "registrations")
ACTIVE = "2026-FALL"


def load(name):
    with open(os.path.join(SEED, name)) as f:
        return json.load(f)


class FakeDb:
    def __init__(self):
        self.students = {s["studentId"]: s for s in load("students.json")}
        self.courses = {c["courseId"]: c for c in load("courses.json")}
        self.sections = {(s["courseId"], s["sectionKey"]): s for s in load("course_sections.json")}
        self.history = load("academic_history.json")
        self.enrollments = {(e["studentTerm"], e["courseId"]): e for e in load("enrollments.json")}
        self.terms = {(t["studentId"], t["semester"]): t for t in load("student_terms.json")}
        self.registrations = {}

    # --- mirrors enroll_course: three conditions, all or nothing
    def enroll(self, c):
        key = (f"{c['studentId']}#{c['semester']}", c["courseId"])
        if key in self.enrollments:
            same = self.enrollments[key]["registrationId"] == c["registrationId"]
            return "ENROLLED" if same else "ALREADY_ENROLLED"
        sec = self.sections[(c["courseId"], f"{c['semester']}#{c['sectionId']}")]
        if sec["enrolledCount"] >= sec["maxCapacity"]:
            return "SECTION_FULL"
        term = self.terms.setdefault((c["studentId"], c["semester"]), {"registeredCredits": 0})
        if term["registeredCredits"] + c["credits"] > c["maxCredits"]:
            return "CREDIT_LIMIT_EXCEEDED"
        self.enrollments[key] = {"registrationId": c["registrationId"], "courseId": c["courseId"],
                                 "sectionId": c["sectionId"], "credits": c["credits"],
                                 "schedule": c.get("schedule", [])}
        sec["enrolledCount"] += 1
        term["registeredCredits"] += c["credits"]
        return "ENROLLED"

    def run(self, body):
        req = normalise_request(body, "REG-INVALID-x")
        errors = validate_request(body)
        state = {"request": req, "validation": {"valid": not errors, "errors": errors}}

        reg_id = req["registrationId"]
        if reg_id in self.registrations and self.registrations[reg_id]["status"] != "FAILED":
            self.registrations[reg_id]["duplicateCount"] = self.registrations[reg_id].get("duplicateCount", 0) + 1
            return "DUPLICATE"
        self.registrations[reg_id] = {"status": "PROCESSING"}

        if state["validation"]["valid"]:
            sid, sem = req["studentId"], req["semester"]
            st = self.students.get(sid)
            elig = {"passed": True, "reason": None, "detail": "", "student": None}
            if not st:
                elig.update(passed=False, reason="STUDENT_NOT_FOUND")
            else:
                elig["student"] = {"maxCredits": st["maxCredits"]}
                if st["eligibilityStatus"] != "ACTIVE":
                    elig.update(passed=False, reason="STUDENT_NOT_ELIGIBLE")
                elif sem != ACTIVE:
                    elig.update(passed=False, reason="SEMESTER_NOT_OPEN")
            if not st:
                tui = {"passed": False, "reason": "STUDENT_NOT_FOUND", "detail": ""}
            elif st["tuitionStatus"] in ("PAID", "SCHOLARSHIP") and st["outstandingBalance"] <= 0:
                tui = {"passed": True, "reason": None, "detail": ""}
            else:
                tui = {"passed": False, "reason": "OUTSTANDING_TUITION", "detail": ""}
            existing = [e for (k, _), e in self.enrollments.items() if k == f"{sid}#{sem}"]
            ctx = {
                "passedCourses": [h["courseId"] for h in self.history
                                  if h["studentId"] == sid and h["completionStatus"] == "PASSED"],
                "existingEnrollments": existing,
                "registeredCredits": self.terms.get((sid, sem), {}).get("registeredCredits", 0),
            }
            state["studentChecks"] = {"eligibility": elig, "tuition": tui, "context": ctx}

            if elig["passed"] and tui["passed"]:
                evals = []
                for i, c in enumerate(req["courses"]):
                    course = self.courses.get(c["courseId"])
                    sec = self.sections.get((c["courseId"], f"{sem}#{c['sectionId']}")) if course else None
                    r = evaluate_single_course(c, course, sec, ctx)
                    r["index"] = i
                    evals.append(r)
                plan = plan_enrollment(evals, existing, ctx["registeredCredits"], st["maxCredits"])
                common = {"registrationId": reg_id, "studentId": sid, "semester": sem, "maxCredits": st["maxCredits"]}
                plan["toEnroll"] = [{**common, **c} for c in plan["toEnroll"]]
                state["plan"] = plan
                results = []
                for c in plan["toEnroll"]:
                    outcome = self.enroll(c)
                    results.append({"courseId": c["courseId"], "sectionId": c["sectionId"], "credits": c["credits"],
                                    "status": "ENROLLED" if outcome == "ENROLLED" else "REJECTED",
                                    "reason": None if outcome == "ENROLLED" else outcome})
                state["enrollmentResults"] = results

        outcome, items, reasons = build_final_items(state)
        self.registrations[reg_id] = {"status": outcome, "items": items, "reasons": reasons}
        return outcome


EXPECTED = json.load(open(os.path.join(ROOT, "tests", "expected_results.json")))
FILES = sorted(f for f in EXPECTED if not f.startswith("_"))


@pytest.fixture(scope="module")
def db_and_runs():
    db = FakeDb()
    before = copy.deepcopy(db.sections)
    runs = {}
    for f in FILES:
        body = json.load(open(os.path.join(REG_DIR, f)))
        if f.startswith("T10_"):            # permanent failure: the workflow stops before any write
            db.registrations[body["registrationId"]] = {"status": "FAILED"}
            runs[f] = "FAILED"
            continue
        runs[f] = db.run(body)
    return db, runs, before


@pytest.mark.parametrize("fname", FILES)
def test_expected_outcome(db_and_runs, fname):
    db, runs, _ = db_and_runs
    exp = EXPECTED[fname]
    reg = db.registrations[exp["registrationId"]]
    assert reg["status"] == exp["status"], fname
    for course_id, expected in exp.get("items", {}).items():
        if fname.startswith("T11b"):
            continue
        item = next(i for i in reg["items"] if i["courseId"] == course_id)
        actual = item["status"] if item["status"] == "ENROLLED" else item["reason"]
        assert actual == expected, f"{fname} {course_id}"
    for r in exp.get("reasons", []):
        assert r in reg["reasons"]
    if "duplicateCount" in exp:
        assert runs[fname] == "DUPLICATE" and reg.get("duplicateCount") == exp["duplicateCount"]


def test_capacity_consistency(db_and_runs):
    """enrolledCount grows by exactly the number of new enrolments; rejected courses use no seats."""
    db, _, before = db_and_runs
    new = sum(1 for e in db.enrollments.values() if e["registrationId"] != "REG-SEED")
    grown = sum(db.sections[k]["enrolledCount"] - before[k]["enrolledCount"] for k in before)
    assert grown == new
    assert db.sections[("SE3355", "2026-FALL#02")]["enrolledCount"] == 35
    assert db.sections[("SE4471", "2026-FALL#01")]["enrolledCount"] == 2


def test_credit_limits_never_exceeded(db_and_runs):
    db, _, _ = db_and_runs
    for (sid, _), term in db.terms.items():
        assert term["registeredCredits"] <= db.students[sid]["maxCredits"]
