# Serverless University Course Registration System

**SE 4458 – Software for Large Scale Systems · Assignment 3 (Workflows)**
**Student:** Tibet Derebağ · **Student ID:** 23070006024 · **Demo video:** [youtube.com/watch?v=m1Cr9QMWJHc](https://www.youtube.com/watch?v=m1Cr9QMWJHc)

An event-driven, serverless course registration system on AWS. A student's registration request is uploaded to Amazon S3 as a JSON file; Amazon EventBridge starts an AWS Step Functions workflow that validates the request, checks the student and every requested course in parallel / with a Map state, enrols the approved courses atomically in Amazon DynamoDB and sends a (simulated) notification. A second workflow, started every 5 minutes by Amazon EventBridge Scheduler, writes a registration and occupancy report to S3.

All student, course and financial data in this repository is fictional.

---

## Contents

1. [Application overview](#1-application-overview)
2. [System architecture](#2-system-architecture)
3. [Workflows](#3-workflows)
4. [Lambda functions](#4-lambda-functions)
5. [Database design and selection](#5-database-design-and-selection)
6. [Business assumptions and design decisions](#6-business-assumptions-and-design-decisions)
7. [Deployment and configuration](#7-deployment-and-configuration)
8. [Test scenarios and results](#8-test-scenarios-and-results)
9. [Monitoring and failure handling](#9-monitoring-and-failure-handling)
10. [Architecture and scalability questions](#10-architecture-and-scalability-questions)
11. [Known limitations](#11-known-limitations)
12. [Repository layout](#12-repository-layout)

---

## 1. Application overview

| Requirement | How it is met |
|---|---|
| Event-driven start | `incoming/*.json` upload → S3 "Object Created" event → EventBridge rule → registration state machine |
| Validation, eligibility, tuition | `LoadRequest` (structure), `StudentChecks` Parallel state (eligibility, tuition, student context) |
| Prerequisites, capacity | `EvaluateCourses` Map state – one `EvaluateCourse` per requested course |
| Timetable conflicts, credit limit | `PlanEnrollment` (needs all courses together) and the conditional write in `EnrollCourse` |
| Approve / reject, update enrolment | `EnrollCourses` Map state – one DynamoDB transaction per course |
| Duplicates | `ClaimRegistration` (same `registrationId`) and the conditional enrolment write (same course) |
| Persist result | `FinalizeRegistration` → `Registrations` + `RegistrationItems` tables |
| Notification | `SendNotification` (simulated; failure is caught and recorded) |
| Retry / failure handling | `Retry` on `TransientServiceError` and Lambda service errors; `Catch` → `HandleFailure` → `Fail` |
| Scheduled report | EventBridge Scheduler `rate(5 minutes)` → reporting state machine → `reports/<semester>/*.json` and `.csv` in S3 |
| Infrastructure as code | `template.yaml` (AWS SAM) creates every resource |

**Technology:** Python 3.12 (arm64) Lambda functions, AWS Step Functions **Standard** workflows, DynamoDB on-demand tables, AWS SAM for deployment.

## 2. System architecture

![Architecture diagram](docs/architecture.png)

(Editable source: [`docs/architecture.svg`](docs/architecture.svg))

**Flow of a registration**

1. A registration file is uploaded to `s3://<RegistrationBucket>/incoming/…/<name>.json`. The bucket has *EventBridge notifications* enabled, so S3 publishes an `Object Created` event to the default event bus.
2. The EventBridge rule ([`infrastructure/eventbridge-rule.json`](infrastructure/eventbridge-rule.json)) matches only `Object Created` events from the registration bucket with key `incoming/*.json` and size > 0, and starts the registration state machine with the event as input. Undeliverable events go to an SQS dead-letter queue.
3. The state machine orchestrates 11 Lambda functions and one direct DynamoDB integration. All data (students, courses, sections, history, enrolments) is read from DynamoDB; results are written to DynamoDB.
4. EventBridge Scheduler ([`infrastructure/eventbridge-scheduler.json`](infrastructure/eventbridge-scheduler.json)) starts the reporting state machine every 5 minutes. It reads DynamoDB and writes the report to a **separate** reports bucket.
5. Both state machines log every state transition to CloudWatch Logs (level `ALL`) and send traces to X-Ray. A CloudWatch alarm fires on `ExecutionsFailed` of the registration workflow.

**No recursive executions:** the registration workflow never writes to the registration bucket, reports go to a different bucket, and the rule matches only one bucket, one event type, one prefix and one suffix.

## 3. Workflows

### 3.1 Course registration workflow — [`statemachines/registration-workflow.asl.json`](statemachines/registration-workflow.asl.json)

```
LoadRequest (Task)
 └─ ClaimRegistration (Task, idempotency)
     └─ IsDuplicateRequest? (Choice) ──duplicate──► DuplicateRequestIgnored (Succeed)
         └─ IsRequestValid? (Choice) ──invalid──► FinalizeRegistration
             └─ StudentChecks (Parallel)
                 ├─ CheckStudentEligibility (Task)
                 ├─ CheckTuition (Task)
                 └─ LoadStudentContext (Task)
                 └─ AreStudentChecksPassed? (Choice) ──failed──► FinalizeRegistration
                     └─ EvaluateCourses (Map → EvaluateCourse per course, MaxConcurrency 10)
                         └─ PlanEnrollment (Task: timetable + credit limit)
                             └─ HasCoursesToEnroll? (Choice) ──none──► FinalizeRegistration
                                 └─ EnrollCourses (Map → EnrollCourse, MaxConcurrency 1)
                                     └─ FinalizeRegistration (Task)
                                         └─ SendNotification (Task)
                                             ├─ ok ──► RegistrationCompleted (Succeed)
                                             └─ Catch ─► RecordNotificationFailure (DynamoDB updateItem)
                                                          └─► RegistrationCompletedNotificationFailed (Succeed)
Any Catch ─► HandleFailure (Task) ─► RegistrationFailed (Fail)
```

| Requirement | State(s) |
|---|---|
| Task states invoking Lambda | 11 `arn:aws:states:::lambda:invoke` tasks |
| Choice | `IsDuplicateRequest`, `IsRequestValid`, `AreStudentChecksPassed`, `HasCoursesToEnroll` |
| Parallel | `StudentChecks` (3 branches) |
| Map | `EvaluateCourses` and `EnrollCourses` |
| Retry | every Task: `TransientServiceError`, `Lambda.ServiceException`, `Lambda.AWSLambdaException`, `Lambda.SdkClientException`, `Lambda.TooManyRequestsException`; exponential backoff (×2) with full jitter |
| Catch | every Task/Parallel/Map → `HandleFailure`; `SendNotification` → `RecordNotificationFailure` |
| Termination | `RegistrationCompleted`, `RegistrationCompletedNotificationFailed`, `DuplicateRequestIgnored` (Succeed); `RegistrationFailed` (Fail, with `ErrorPath`/`CausePath`) |

**Data passed between states.** The state document grows as the workflow runs, so `FinalizeRegistration` sees everything:

```jsonc
{
  "request":    { "registrationId", "studentId", "semester", "courses": [...], "testOptions": {} },
  "validation": { "valid": true, "errors": [] },
  "source":     { "bucket", "key", "etag" },
  "claim":      { "duplicate": false, "receivedAt": "..." },
  "studentChecks": {
    "eligibility": { "passed", "reason", "detail", "student": { "maxCredits", "name", "email" } },
    "tuition":     { "passed", "reason", "detail" },
    "context":     { "passedCourses": [...], "existingEnrollments": [...], "registeredCredits": 3 }
  },
  "courseEvaluations": [ { "courseId", "sectionId", "eligible", "reason", "credits", "schedule", "index" } ],
  "plan":       { "toEnroll": [...], "rejected": [...], "plannedCredits": 9 },
  "enrollmentResults": [ { "courseId", "sectionId", "status": "ENROLLED|REJECTED", "reason" } ],
  "result":     { "outcome": "APPROVED|PARTIALLY_APPROVED|REJECTED", "items": [...], "reasons": [...] }
}
```

`ResultSelector`/`ResultPath`/`OutputPath` keep only the Lambda `Payload`, so Step Functions metadata does not fill up the 256 KB state limit.

**Why this order (dependencies).**
* `LoadRequest` → `ClaimRegistration`: the registrationId must be known before the duplicate check.
* The duplicate check comes **before** any business check so a re-delivered event changes nothing.
* Eligibility, tuition and context loading only *read* the student's own data and do not depend on each other → **Parallel**.
* Course evaluations depend on the context (passed courses, current enrolments) but not on each other → **Map** after the Parallel state.
* Timetable conflicts and the credit limit depend on *all* evaluated courses together → a single `PlanEnrollment` task after the Map.
* Enrolment writes come last and are the only step that changes shared data; `FinalizeRegistration` must follow them, and the notification must follow finalisation (so a notification failure can never repeat a registration).

### 3.2 Scheduled reporting workflow — [`statemachines/reporting-workflow.asl.json`](statemachines/reporting-workflow.asl.json)

```
PrepareReportInput (Pass)
 └─ CollectReportData (Parallel)
     ├─ ReportRegistrationStats (Task – Query on Registrations.SemesterIndex)
     └─ ReportSectionOccupancy  (Task – Scan CourseSections for the semester)
     └─ PublishReport (Task – JSON + CSV + latest.json in the reports bucket)
         └─ ReportGenerated (Succeed)         Catch ─► ReportFailed (Fail)
```

Scheduler input: `{"semester": "2026-FALL", "windowMinutes": 5, "scheduledTime": "<aws.scheduler.scheduled-time>"}`.

The report contains: total processed requests, fully approved, partially approved, rejected (plus failed, in progress and ignored duplicates), and per section the enrolled students, remaining capacity and occupancy percentage, the list of full sections, the generation timestamp and the reporting window. Report format example: [`docs/sample-report.json`](docs/sample-report.json) (produced by the offline simulation, so its counts differ slightly from the AWS run; the numbers of the real scheduled report are in [`tests/TEST_RESULTS.md`](tests/TEST_RESULTS.md), row T13). Reporting period and semester assumptions: A14 and A15 in section 6.

### 3.3 Standard vs Express

Both workflows are **Standard** (see question 1 in section 10 for the full reasoning): exactly-once execution of the enrolment steps, full visual execution history for monitoring and the demo, and executions that may wait on retries. Volume during registration is in the tens of thousands per day, which Standard handles at a low cost.

## 4. Lambda functions

All functions are in `src/functions/<name>/app.py`; shared code is the `regcommon` Lambda layer (`src/layers/common/python/regcommon`). Business rules are pure Python in `regcommon/rules.py` and `regcommon/validation.py` so they are unit-tested without AWS.

| # | Function | Responsibility | Reads | Writes |
|---|---|---|---|---|
| 1 | `load_request` | Read the S3 object, parse JSON, validate structure, normalise | S3 | – |
| 2 | `claim_registration` | Idempotency guard (conditional put); detects duplicates | – | Registrations |
| 3 | `check_student_eligibility` | Student exists, `ACTIVE`, semester open | Students | – |
| 4 | `check_tuition` | No outstanding tuition | Students | – |
| 5 | `load_student_context` | Passed courses, current enrolments, registered credits | AcademicHistory, Enrollments, StudentTerms | – |
| 6 | `evaluate_course` | Per-course: exists, section offered, not completed, not enrolled, prerequisites, capacity | Courses, CourseSections | – |
| 7 | `plan_enrollment` | Cross-course: timetable conflicts and credit limit | – (input only) | – |
| 8 | `enroll_course` | `TransactWriteItems`: enrolment + section capacity + student credits | – | Enrollments, CourseSections, StudentTerms |
| 9 | `finalize_registration` | Final status and per-course items | – | Registrations, RegistrationItems |
| 10 | `send_notification` | Simulated e-mail (CloudWatch log + record on the registration) | – | Registrations |
| 11 | `handle_failure` | Record `FAILED`, failing step and error | – | Registrations |
| 12 | `report_registration_stats` | Counts by status for the semester and the current window | Registrations (GSI) | – |
| 13 | `report_section_occupancy` | Enrolled / remaining / occupancy per section | CourseSections | – |
| 14 | `publish_report` | Assemble the report, store JSON + CSV | – | S3 reports bucket |

Each function has its own least-privilege IAM role (SAM policy templates in `template.yaml`).

**Error contract.** Functions raise `TransientServiceError` for throttling, timeouts and transaction conflicts (retried) and `PermanentServiceError` for problems that retrying cannot fix (not retried, caught). Every message starts with the step name, e.g. `[CHECK_TUITION] …`, so `HandleFailure` and CloudWatch show which operation failed. *Business* rejections (ineligible student, full section…) are not errors: they are returned as data and routed by Choice states.

## 5. Database design and selection

**Amazon DynamoDB, on-demand capacity** (see question 2 in section 10 for the reasoning).

| Table | Partition key | Sort key | Main attributes | Assignment entity |
|---|---|---|---|---|
| `Students` | `studentId` | – | name, email, `eligibilityStatus`, `tuitionStatus`, `outstandingBalance`, `maxCredits` | Students |
| `Courses` | `courseId` | – | courseName, `credits`, `prerequisites` (list of courseId) | Courses, Course Prerequisites |
| `CourseSections` | `courseId` | `sectionKey` = `<semester>#<sectionId>` | sectionId, semester, `maxCapacity`, `enrolledCount`, `schedule` [{day,start,end,room}], instructor | Course Sections |
| `AcademicHistory` | `studentId` | `courseId` | `completionStatus` (PASSED/FAILED/IN_PROGRESS/WITHDRAWN), grade, semester | Academic History |
| `Enrollments` | `studentTerm` = `<studentId>#<semester>` | `courseId` | sectionId, registrationId, credits, schedule, enrolledAt | (enrolment information) |
| `StudentTerms` | `studentId` | `semester` | `registeredCredits`, `enrolledCourseCount` | (credit total) |
| `Registrations` | `registrationId` | – | studentId, semester, `status`, receivedAt, processedAt, counts, `rejectionReasons`, `notificationStatus`, `duplicateCount`, `failure` · **GSI `SemesterIndex`** (semester, receivedAt) | Registration Requests |
| `RegistrationItems` | `registrationId` | `itemKey` = `<courseId>#<sectionId>` | courseId, sectionId, `registrationStatus`, `rejectionReason`, detail | Registration Items |

Data model reference: [`infrastructure/dynamodb-tables.json`](infrastructure/dynamodb-tables.json). Seed data: [`data/seed/`](data/seed) loaded by [`scripts/seed_data.py`](scripts/seed_data.py).

**Access patterns → keys.** Every registration step is a `GetItem` or a `Query` on a partition key; nothing in the registration path scans a table. Prerequisites are a list on the course item because they are always read together with the course and change rarely. The `Enrollments` key (`student#semester`, `courseId`) makes "one section per course per semester" a structural rule and gives all of a student's current enrolments in one Query (needed for timetable checks).

**Stored vs calculated capacity and credits (assignment §5.5).** `enrolledCount` and `registeredCredits` are **stored** counters, updated in the same DynamoDB transaction as the enrolment. Reasons: (1) the capacity and credit-limit checks must be *conditions on a write* to be safe under concurrency, and DynamoDB conditions can only test attributes of the item being written — a calculated `COUNT` cannot be used as a condition; (2) the report reads one item per section instead of counting enrolments. The transaction keeps the counters consistent with the `Enrollments` table (all three writes happen or none).

## 6. Business assumptions and design decisions

The assignment leaves several rules open. Each item below gives the five parts the assignment asks for: **Scenario** (the ambiguity) · **Decision** · **Reason** · **Implementation** (where it is in the code, and which test shows it) · **Limitations**. Rejection codes are the values stored in `RegistrationItems.rejectionReason`.

**A1 — What is a valid registration request?**
* *Scenario:* the file may be malformed, incomplete or ambiguous.
* *Decision:* valid if it is JSON, `registrationId` matches `REG-…`, `studentId` matches `STU-<digits>`, `semester` matches `YYYY-FALL|SPRING|SUMMER`, `courses` has 1–8 items each with `courseId` and two-digit `sectionId`, and no course appears twice. Invalid requests are **rejected and recorded** (status `REJECTED`, reason `INVALID_REQUEST`, each validation error listed), not dropped.
* *Reason:* the university needs an audit trail of every submission; a course listed twice is ambiguous (which section?).
* *Implementation:* `regcommon/validation.py`, `load_request`, Choice `IsRequestValid`. A file whose `registrationId` is unusable is stored under `REG-INVALID-<hash of S3 key>`. Test T2c.
* *Limitations:* the 8-course cap is an assumption; extra fields are ignored.

**A2 — When is a student eligible?**
* *Scenario:* the assignment says to reject "inactive or ineligible" students and students with outstanding tuition, but it does not define "ineligible", say which semester may be requested, or say whether a small balance blocks registration.
* *Decision:* the student must exist (`STUDENT_NOT_FOUND`), have `eligibilityStatus = ACTIVE` (`INACTIVE`, `SUSPENDED` and `GRADUATED` give `STUDENT_NOT_ELIGIBLE`) and request the semester that is currently open, the `ActiveSemester` parameter `2026-FALL` (`SEMESTER_NOT_OPEN`). Tuition is a separate check: `tuitionStatus` must be `PAID` or `SCHOLARSHIP` and `outstandingBalance` must be 0 (`OUTSTANDING_TUITION`). Failing any of these rejects the **whole** request.
* *Reason:* these rules are about the student, not about one course, so they apply to every requested course (the business rules say "reject the registration request"). Two separate checks show exactly which rule failed, and they can run at the same time.
* *Implementation:* `check_student_eligibility` and `check_tuition` in the `StudentChecks` Parallel state. The Choice state `AreStudentChecksPassed` sends a failed student straight to `FinalizeRegistration`, so no course is evaluated and no capacity is touched; `rules.build_final_items` gives every course the same reason. Tests T2a, T2b, T3.
* *Limitations:* registration periods (start and end dates) are not modelled and only one semester is open at a time (L1). Any balance above 0 blocks registration, however small; payment plans are not modelled.

**A3 — What counts as completing a prerequisite?**
* *Scenario:* the academic history can hold several outcomes for a course (passed, failed, withdrawn, still in progress) and a grade. The assignment does not say which of them satisfies a prerequisite.
* *Decision:* only `completionStatus = PASSED` counts; `FAILED`, `WITHDRAWN` and `IN_PROGRESS` do not. Grades are stored for information only. A course with a missing prerequisite is rejected (`PREREQUISITE_NOT_SATISFIED`); the other courses continue (A4).
* *Reason:* the history stores the official pass/fail result and no minimum grade was given. Accepting `IN_PROGRESS` would let a student take a course before it is known whether the prerequisite was passed.
* *Implementation:* `load_student_context` reads the student's `AcademicHistory` once and returns the `PASSED` course ids; `evaluate_course` compares them with `Courses.prerequisites` using `rules.missing_prerequisites`. Test T4 (STU-104 failed SE2226).
* *Limitations:* no co-requisites, no minimum grade, no provisional approval for a prerequisite taken this semester, and no "A or B" prerequisite rules: every listed prerequisite must be passed.

**A4 — Single operation or course by course? (partial approval)**
* *Scenario:* the assignment asks whether a request is one all-or-nothing operation or whether each course can be approved or rejected on its own.
* *Decision:* **course by course.** Request-level problems (A1, A2) reject everything; course-level problems (A3, A5–A8) reject only the affected course. Final status: `APPROVED` (all courses enrolled), `PARTIALLY_APPROVED` (some), `REJECTED` (none).
* *Reason:* the business rules say "reject the *affected* course" for prerequisites and capacity. Blocking a whole timetable because one section is full would make students re-submit and add load at peak time.
* *Implementation:* `rules.build_final_items` and `rules.overall_outcome`; one `RegistrationItems` row per requested course with its own `registrationStatus` and `rejectionReason`. Tests T4–T8.
* *Limitations:* a student cannot ask for "all or nothing"; this could be added as a request flag. Each course is committed in its own transaction, so a permanent failure in the middle of `EnrollCourses` can leave some courses enrolled (A13).

**A5 — Can a completed course be taken again? Can two sections be taken?**
* *Scenario:* the assignment asks both questions but does not answer them.
* *Decision:* a course already `PASSED` is rejected (`ALREADY_COMPLETED`); a `FAILED` or withdrawn course may be taken again. A student can hold only one section of a course per semester: a course the student is already enrolled in is rejected (`ALREADY_ENROLLED`), and a file that lists the same course twice is invalid (A1).
* *Reason:* repeating a passed course uses a seat and credits for no academic benefit, while retaking a failed course is normal. Two sections of one course have the same content and would count its credits twice.
* *Implementation:* `rules.evaluate_single_course` (passed courses and current enrolments come from `load_student_context`) and `validation.validate_request`. The `Enrollments` key (`<studentId>#<semester>`, `courseId`) also enforces "one section per course" at write time: the conditional put in `enroll_course` fails for a second section. Tests T6 (`ALREADY_COMPLETED`) and T11c (`ALREADY_ENROLLED`).
* *Limitations:* a student cannot switch section with a new request, because there is no drop workflow (L8). The number of retakes is not limited.

**A6 — What happens if only some requested courses are available?**
* *Scenario:* a request can name a course that does not exist, a section that is not offered this semester, or a full section.
* *Decision:* unknown course → `COURSE_NOT_FOUND`; section not offered this semester → `SECTION_NOT_FOUND`; full section → `SECTION_FULL`. The other courses continue (A4). There is no automatic switch to another section and no waiting list.
* *Reason:* choosing another section would change the student's timetable without consent, and a waiting list is a separate process with its own rules.
* *Implementation:* `evaluate_course` reads `Courses` and `CourseSections` for each course inside the `EvaluateCourses` Map state; `rules.evaluate_single_course` returns the reason. Tests T5 (`SECTION_FULL`) and T6 (`COURSE_NOT_FOUND`, `SECTION_NOT_FOUND`).
* *Limitations:* no waiting list and no suggested alternative section (L2).

**A7 — What if two courses have conflicting timetables?**
* *Scenario:* a requested course can clash with a course the student already has, or with another course in the same request. The assignment says to prevent conflicts but not which course to keep.
* *Decision:* two sections conflict when they share a day and their `[start, end)` intervals overlap, so back-to-back classes (one ends 10:50, the next starts 10:50) do not conflict. A requested course that clashes with an **existing** enrolment is rejected. Inside one request, the course **listed first wins** and a later clashing course is rejected (`TIMETABLE_CONFLICT`).
* *Reason:* an enrolment that was already approved must not be removed by a new request. Request order is the simplest way for a student to show priority, and it makes the result predictable.
* *Implementation:* `rules.slots_overlap` and `rules.plan_enrollment` in the `PlanEnrollment` task, which runs after the Map state because it needs all courses together. Timetables come from `CourseSections.schedule` and `Enrollments.schedule`. Test T7.
* *Limitations:* the planner does not search for the best combination (it never drops an earlier course to fit two later ones). Timetable conflicts between two *concurrent* requests of the same student are not checked at write time (L3, Q5).

**A8 — Which courses are kept if the request exceeds the credit limit?**
* *Scenario:* the assignment says to prevent registration beyond the limit, but not which courses to keep when a request is too large.
* *Decision:* credits already registered this semester count towards `Students.maxCredits`. Courses are accepted in request order while the total stays ≤ `maxCredits`; a course that would exceed the limit is rejected (`CREDIT_LIMIT_EXCEEDED`) and **later, smaller courses are still tried**.
* *Reason:* it respects the student's priority order (as in A7) and does not waste credits that are still free.
* *Implementation:* `rules.plan_enrollment` selects the courses; the `StudentTerms` condition `registeredCredits <= maxCredits - credits` in the `enroll_course` transaction enforces the limit, also when two requests of the same student run at the same time (Q5). Test T8 (limit 9, 12 credits requested).
* *Limitations:* the selection follows request order; it does not maximise the number of credits. There is no "overload" approval to raise a student's limit.

**A9 — When is course capacity updated?**
* *Scenario:* a seat could be reserved when the course is evaluated, when the whole request is approved, or capacity could be calculated by counting enrolments.
* *Decision:* capacity changes only when a course is actually enrolled, in the same transaction as the enrolment and the student's credit total. `EvaluateCourse` only *reads* capacity to reject early; the authoritative check is the condition `enrolledCount < maxCapacity` on the write. Rejected courses and rejected requests never touch capacity. (Stored vs calculated counters: see §5.)
* *Reason:* the assignment says rejected registrations must not consume capacity. Reserving a seat earlier would need a release step for every rejection and every failure.
* *Implementation:* `enroll_course` (`TransactWriteItems`: put `Enrollments`, update `CourseSections.enrolledCount`, update `StudentTerms.registeredCredits`, all or nothing). Tests T5 (capacity unchanged) and T12 (34/35 → 35/35).
* *Limitations:* a course can pass `EvaluateCourse` and still be rejected `SECTION_FULL` at write time if another student took the last seat in between (A12). Capacity is never released, because there is no drop workflow (L8).

**A10 — How are duplicate registration requests identified?**
* *Scenario:* the same file can be uploaded twice, S3 and EventBridge can deliver one event more than once, or a student can send a new request that contains a course they already have.
* *Decision:* two levels. (1) Same `registrationId` = same request: the second execution ends in `DuplicateRequestIgnored`, nothing changes, and `duplicateCount` is incremented for auditing. (2) A different `registrationId` with a course the student is already enrolled in: that course is rejected `ALREADY_ENROLLED`.
* *Reason:* `registrationId` is the business key of a request, so it is the natural idempotency key. Checking it before any business step means a repeated event can never enrol a student or deduct capacity twice.
* *Implementation:* `claim_registration` (conditional put `attribute_not_exists(registrationId) OR status = FAILED`) runs before every business check, followed by Choice `IsDuplicateRequest`. At course level: `rules.evaluate_single_course` and the conditional enrolment put in `enroll_course`. Tests T11a, T11b, T11c.
* *Re-submitting a FAILED request:* a request that ended `FAILED` may be uploaded again with the same id, and it is then processed again from the start. Nothing is enrolled, deducted or counted twice. However, courses that were committed before the failure are now found as existing enrolments, so the new result reports them as `REJECTED` / `ALREADY_ENROLLED`: the final status can look worse than what the student actually holds, and the `Enrollments` table is the source of truth. Re-claiming also replaces the earlier `failure` record on the registration item (the failure stays in CloudWatch Logs). Within one execution, `enroll_course` is idempotent: if a Lambda retry runs after the transaction was committed, it finds its own enrolment and reports `ENROLLED`.
* *Limitations:* if two different files reuse one `registrationId` with different content, the second is ignored as a duplicate. The reporting gap after re-submitting a `FAILED` request is described above (L4).

**A11 — What if the registration is completed but the notification fails?**
* *Scenario:* the enrolments are already saved when sending the notification fails. Treating this as a workflow failure, or retrying the whole workflow, would repeat completed work.
* *Decision:* the registration stays as it is. `SendNotification` is retried twice; if it still fails, the Catch block sets `notificationStatus = FAILED` and the execution **succeeds** (`RegistrationCompletedNotificationFailed`).
* *Reason:* the notification is a side effect; repeating enrolments because a message failed would be wrong.
* *Implementation:* `FinalizeRegistration` runs before `SendNotification`; the `RecordNotificationFailure` state (direct DynamoDB `updateItem` integration, no Lambda) records the failure. Test T10b.
* *Limitations:* failed notifications are not re-sent automatically (L5); a scheduled job could query `notificationStatus = FAILED` and re-send.

**A12 — What if several students try to take the last seat at the same time?**
* *Scenario:* several executions read the same free seat in `EvaluateCourse` and all try to enrol.
* *Decision:* the first transaction to commit wins; the others get `SECTION_FULL` even though `EvaluateCourse` saw a free seat.
* *Reason:* "first to commit" needs no locks and can never let capacity go above the maximum.
* *Implementation:* the conditional update `enrolledCount < maxCapacity` in the enrolment transaction; DynamoDB applies writes to one item one after the other. A `TransactionConflict` is raised as `TransientServiceError` and retried with jitter (Q5).
* *Limitations:* "first" means first to commit, not first to upload. Many students racing for one popular section cause retries and higher latency (Q4). The race itself was not load-tested (large-scale testing was not required); T5 and T12 show both sides of the capacity condition.

**A13 — Temporary vs permanent failures.**
* *Scenario:* the assignment says to retry temporary failures and to handle permanent failures "appropriately", but it does not say which errors are which or what to do with courses that are already enrolled.
* *Decision:* throttling, DynamoDB internal errors, transaction conflicts and Lambda service errors are temporary: they are retried up to 3 times with a 2 s backoff ×2 and full jitter (`EnrollCourse`: up to 4 times from 1 s, because transaction conflicts are expected there). Missing objects, malformed data and unexpected errors are permanent: they are not retried, the request is marked `FAILED` with the failing step and the execution ends in `Fail`. A temporary error that still fails after the last retry is handled in the same way. Courses enrolled before a permanent failure stay enrolled and are listed in `failure.enrolledBeforeFailure`.
* *Reason:* retrying a permanent error only delays the failure. Automatically undoing committed enrolments (saga compensation) was judged riskier than keeping them visible, and re-submission is safe (A10).
* *Implementation:* `Retry` and `Catch` on every Task in `statemachines/registration-workflow.asl.json`; error classes in `regcommon/errors.py`; `handle_failure`; the `RegistrationFailed` Fail state; a CloudWatch alarm on `ExecutionsFailed`. Tests T9 (two temporary failures, then success) and T10 (permanent failure).
* *Test support:* `testOptions.simulateFailure` (`step`, `TRANSIENT|PERMANENT`, `failTimes`) injects failures. It only works when the `FaultInjectionEnabled` parameter is `true` and must be off in production. The transient simulation uses `$$.State.RetryCount`, so it fails exactly `failTimes` times and then succeeds.
* *Limitations:* no automatic compensation and no automatic re-drive of failed requests (L4); an operator has to look at `Registrations` items with `status = FAILED`.

**A14 — Which reporting period and semester does the scheduled report cover?**
* *Scenario:* the assignment leaves open which semester the report covers, which time period its counts refer to, and what counts as a "processed" request.
* *Decision:* the report is for the semester given in the scheduler input (the open semester, `ActiveSemester`). Registration counts are given twice: **semester to date**, and for the **current window** (the `ReportWindowMinutes`, 5 by default, before the scheduled time). Section occupancy is a snapshot at generation time. A request counts as *processed* once it reached a business decision (`APPROVED`, `PARTIALLY_APPROVED` or `REJECTED`); `FAILED`, still-`PROCESSING` requests and ignored duplicates are reported in separate fields.
* *Reason:* the registrar needs cumulative numbers during the registration period, and the window shows the current load. A technical failure is not a business decision, so it is not mixed into the approval and rejection counts.
* *Implementation:* scheduler input `{"semester", "windowMinutes", "scheduledTime"}` in `template.yaml`; `report_registration_stats` queries the `SemesterIndex` GSI of `Registrations`; `regcommon/reporting.py` counts by status and by `processedAt >= windowStart`; `report_section_occupancy` reads `CourseSections`. Test T13.
* *Limitations:* one semester per report. The window has no upper bound, so a request processed between the scheduled time and the actual run is counted in this window and again in the next one (semester-to-date counts are not affected). A request with an invalid semester (T2c) appears in no semester's report. In production the schedule would be hourly (`rate(1 hour)`, `ReportWindowMinutes=60`) or daily.

**A15 — What if no requests were processed during the reporting period?**
* *Scenario:* the scheduler runs every 5 minutes, also when nobody has registered.
* *Decision:* a report is still produced. The current-window counts are 0 and the report carries `"note": "No registration requests were processed during this reporting period."`; semester-to-date counts and occupancy are still included.
* *Reason:* a missing report would look like a failed scheduler. A report with zeros shows that the job ran and that the numbers are current.
* *Implementation:* `publish_report.build_report` adds the `note` when `currentPeriod.totalProcessed == 0`; unit test `test_empty_period`.
* *Limitations:* every run writes a new JSON and CSV object (and overwrites `latest.json`), so S3 collects many small files; there is no lifecycle rule that deletes old reports.

**A16 — Other decisions.**

| Topic | Decision | Reason | Implementation | Limitation |
|---|---|---|---|---|
| Time | UTC ISO-8601 timestamps | string order = time order; no time-zone mix-ups | `regcommon/db.now_iso` | shown in UTC, not local time |
| Course order | the request order (`index`) is kept through the Map state | A7 and A8 use it as the student's priority | Map `ItemSelector` adds `$$.Map.Item.Index`; `plan_enrollment` sorts by it | none known |
| Timetable | weekly slots `{day, start, end, room}` | lectures repeat every week | `CourseSections.schedule` | no one-off sessions or exam dates |
| Notification | simulated: CloudWatch log line + `notificationStatus` / `notificationMessage` on the registration | allowed by the assignment | `send_notification` | no real e-mail or SMS |

## 7. Deployment and configuration

### Prerequisites
* AWS account and AWS CLI v2 configured (`aws configure`) — **never commit credentials**.
* AWS SAM CLI, Python 3.12, `pip install -r requirements-dev.txt` (boto3, pytest).

### Deploy
```bash
sam build
sam deploy --guided            # stack name course-registration; the demo stack runs in eu-north-1 (Stockholm)
#   ActiveSemester=2026-FALL  FaultInjectionEnabled=true  ReportScheduleExpression="rate(5 minutes)"
```
SAM creates: 2 S3 buckets, 8 DynamoDB tables, 14 Lambda functions + layer, 2 state machines, the EventBridge rule, the EventBridge Scheduler schedule, an SQS DLQ, CloudWatch log groups and an alarm.

### Load the data and run a request
```bash
python scripts/seed_data.py --stack-name course-registration            # add --reset to start clean
BUCKET=$(aws cloudformation describe-stacks --stack-name course-registration \
  --query "Stacks[0].Outputs[?OutputKey=='RegistrationBucketName'].OutputValue" --output text)
aws s3 cp tests/registrations/T01_valid_registration.json s3://$BUCKET/incoming/
```
Open Step Functions → `course-registration-registration-workflow` → the new execution.

### Run all test scenarios
```bash
python scripts/seed_data.py --stack-name course-registration --reset
python scripts/run_tests.py  --stack-name course-registration     # writes tests/TEST_RESULTS_<time>.md
```

### Offline tests (no AWS)
```bash
python -m pytest tests/unit       # business rules + full workflow simulation on the seed data
```

### Parameters

| Parameter | Default | Purpose |
|---|---|---|
| `ActiveSemester` | `2026-FALL` | Semester open for registration and reported |
| `FaultInjectionEnabled` | `true` | Allows `testOptions.simulateFailure` (set `false` in production) |
| `ReportScheduleExpression` | `rate(5 minutes)` | Scheduler expression |
| `ReportWindowMinutes` | `5` | Length of the "current period" in the report |
| `ReportScheduleState` | `ENABLED` | Set `DISABLED` after the demo |

### Clean-up (avoid charges)
```bash
sam deploy --parameter-overrides ReportScheduleState=DISABLED     # stop the scheduler, or:
aws s3 rm s3://$BUCKET --recursive && aws s3 rm s3://<ReportsBucket> --recursive
sam delete --stack-name course-registration
```

## 8. Test scenarios and results

Inputs: [`tests/registrations/`](tests/registrations) · Expected results (machine-readable): [`tests/expected_results.json`](tests/expected_results.json) · Results table: [`tests/TEST_RESULTS.md`](tests/TEST_RESULTS.md).

Seed data is designed so each test exercises one rule (student notes are in `data/seed/students.json`).

| Test | Input | Expected result |
|---|---|---|
| T1 | `T01_valid_registration.json` (STU-101: SE4458-01, SE4402-01, SE4478-01) | `APPROVED`, 3 courses enrolled, 9 credits |
| T2 | `T02a_inactive_student.json` / `T02b_unknown_student.json` / `T02c_invalid_request.json` | `REJECTED` – `STUDENT_NOT_ELIGIBLE` / `STUDENT_NOT_FOUND` / `INVALID_REQUEST` |
| T3 | `T03_outstanding_tuition.json` (STU-103) | `REJECTED` – `OUTSTANDING_TUITION` |
| T4 | `T04_prerequisite_not_satisfied.json` (STU-104 failed SE2226) | `PARTIALLY_APPROVED`: SE2232 enrolled, SE3355 `PREREQUISITE_NOT_SATISFIED` |
| T5 | `T05_section_full.json` (SE4471-01 is 2/2) | `PARTIALLY_APPROVED`: SE4471 `SECTION_FULL`, SE1101 enrolled |
| T6 | `T06_multiple_courses.json` (6 courses) | Each evaluated: 2 enrolled, `ALREADY_COMPLETED`, `PREREQUISITE_NOT_SATISFIED`, `COURSE_NOT_FOUND`, `SECTION_NOT_FOUND` |
| T7 | `T07_timetable_conflict.json` (STU-107 already has SE3354-01) | SE4458-01 conflicts with existing enrolment, MATH2201-01 conflicts with SE4478-01 in the same request → both rejected; SE4478, SE4402 enrolled |
| T8 | `T08_credit_limit_exceeded.json` (limit 9, requests 12) | First 9 credits enrolled, SE4402 `CREDIT_LIMIT_EXCEEDED` |
| T9 | `T09_temporary_failure_retry.json` (CheckTuition fails twice) | Retried twice, then `APPROVED`; execution Succeeded |
| T10 | `T10_permanent_failure.json` (EvaluateCourse permanent error) | Not retried, `HandleFailure`, status `FAILED`, execution Failed; `T10b_notification_failure.json`: `APPROVED`, `notificationStatus=FAILED`, execution Succeeded |
| T11 | `T11a` → `T11b` (same `registrationId` again) → `T11c` (new id, same course) | T11a `APPROVED`; T11b `DuplicateRequestIgnored`, no capacity change; T11c `REJECTED` `ALREADY_ENROLLED` |
| T12 | `T12_successful_registration_capacity.json` (SE3355-02 at 34/35) | `APPROVED`; section becomes 35/35 and appears in `fullCapacitySections` |
| T13 | EventBridge Scheduler, no manual action | New `reports/2026-FALL/<timestamp>.json` within 5 minutes |

The offline simulation (`tests/unit/test_workflow_simulation.py`) runs all files against the seed data and checks these expectations plus two invariants (capacity grows exactly by the number of enrolments; no student exceeds the credit limit). **Actual results on AWS** are recorded in [`tests/TEST_RESULTS.md`](tests/TEST_RESULTS.md): on 21 December 2026 all 13 mandatory scenarios (18 input files including variants) passed on the deployed `course-registration` stack in `eu-north-1`. Each row gives the actual status and per-course result, and links to its Step Functions execution (the links open only inside the AWS account, so the results are also written out in the table). The demo video shows these executions.

## 9. Monitoring and failure handling

* **Step Functions console:** graph view shows the path taken, Parallel branches, every Map iteration and every retry (`TaskFailed` → `TaskScheduled` events in the history). A failed execution highlights the failed state in red.
* **CloudWatch Logs:** `/aws/vendedlogs/states/<stack>-registration-workflow` (all state transitions with input/output) and `/aws/lambda/<function>` (structured JSON lines such as `{"event": "course_enrollment_rejected", "reason": "SECTION_FULL", …}`).
* **Logs Insights example:**
  ```
  fields @timestamp, event, registrationId, reason, failedStep, message
  | filter event in ["registration_failed", "course_enrollment_rejected", "duplicate_registration_ignored"]
  | sort @timestamp desc
  ```
* **Database:** `Registrations.failure = {failedStep, errorType, message, enrolledBeforeFailure}` for failed requests; `notificationStatus` for notifications.
* **Metrics/alarm:** `AWS/States ExecutionsFailed` alarm; X-Ray service map across Step Functions and Lambda.

## 10. Architecture and scalability questions

### Q1. Why Standard instead of Express workflows?
* **Reliability:** Standard workflows run each execution *exactly once*; Express is *at-least-once* (asynchronous). The registration workflow changes capacity and credits; although our writes are idempotent, exactly-once removes a whole class of double-processing questions, and the duplicate guard stays a second line of defence.
* **Duration:** a registration takes a few seconds, but with retries and backoff (up to ~15 s per step) it can run longer; Standard allows up to one year, Express five minutes. Neither limit is a problem here, so duration is not decisive.
* **Monitoring:** Standard keeps the full, visual execution history for 90 days without extra configuration — required to show which operation failed and how it was handled. Express history only exists in CloudWatch Logs.
* **Cost and volume:** Standard is billed per state transition (≈$0.025 per 1,000 at the time of writing). One 3-course registration is about 25 transitions, so 50,000 requests ≈ 1.25 M transitions ≈ $31 for the whole peak. Express would be cheaper per request and supports higher start rates; for very high volume (hundreds of thousands per hour) the per-course part could be moved to an Express child workflow while keeping the Standard parent.
* **Reporting:** runs once every 5 minutes; cost is negligible and the history is useful → Standard.

### Q2. Why DynamoDB instead of RDS? How does it handle many concurrent Lambda invocations?
* **Connection model:** Lambda functions scale to hundreds of concurrent instances. DynamoDB is accessed over HTTPS with IAM, with no connection pool; RDS would need RDS Proxy to avoid exhausting connections.
* **Access patterns are key-based:** every registration step is a GetItem/Query/conditional write by key, which is what DynamoDB does with single-digit-millisecond latency at any scale.
* **Atomic conditional writes:** `TransactWriteItems` with conditions gives the "check and update capacity + credits + enrolment" atomically, without locks.
* **Scaling:** on-demand mode adjusts throughput automatically, and the load is spread across partition keys (students, sections, registrations). The limit to watch is a **hot item**: one popular section item receives all of its capacity updates (a single partition supports about 1,000 write units per second). A section with 40 seats only has 40 successful writes; the rest fail their condition quickly. Transaction conflicts are retried with jitter.
* **Trade-off:** reporting queries are less flexible than SQL. We added the `SemesterIndex` GSI for registrations and keep section counters on the section items so the report needs no joins. For complex ad-hoc analytics we would export to S3/Athena.

### Q3. Which operations run in parallel and which sequentially?

| Operation | Runs | Depends on |
|---|---|---|
| Load + validate file | sequential, first | S3 event |
| Duplicate check (claim) | sequential | registrationId from the file |
| Eligibility ‖ Tuition ‖ Load student context | **parallel** | only studentId; read-only, independent |
| Evaluate each course | **parallel (Map)** | student context (passed courses, current enrolments); courses are independent |
| Timetable + credit planning | sequential | results of *all* course evaluations |
| Enrol each course | **sequential (Map, MaxConcurrency 1)** | the plan; all courses of one student update the same `StudentTerms` item, so parallel writes would only conflict and retry |
| Finalize | sequential | all enrolment results |
| Notify | sequential, last | final result (must not cause re-processing) |
| Report: registration stats ‖ section occupancy | **parallel** | different tables, independent |
| Publish report | sequential | both report branches |

### Q4. What if 50,000 requests arrive in ten minutes?
That is ~83 new executions per second, each with ~12 Lambda invocations and ~20 DynamoDB operations (~1,000 Lambda invocations/s and ~1,700 DynamoDB requests/s).

**Potential bottlenecks in the current design**
1. **Step Functions `StartExecution` rate** — Standard workflows have a per-account token-bucket start rate (a few hundred per second sustained by default, region-dependent). EventBridge retries throttled targets (our rule: up to 1 hour) and then sends the event to the DLQ, so requests are not lost, but bursts are delayed and the DLQ needs re-driving.
2. **State transition rate** — ~83 × 25 ≈ 2,000 transitions/s is close to default Standard quotas; may need a quota increase.
3. **Lambda concurrency** — default regional limit is shared by all functions; ~400–600 concurrent executions are needed at this rate. If the limit is reached, invocations are throttled (retried by our Retry blocks, adding latency).
4. **Hot DynamoDB items** — popular sections (e.g. SE4458-01) get many conditional updates at the same moment: many `TransactionConflict`/condition failures and retries. Correctness is kept, but latency rises.
5. **No back-pressure** — every upload immediately starts an execution; the system cannot smooth the peak.

**How Amazon SQS improves it**
* Put an **SQS queue** between EventBridge and Step Functions (S3 → EventBridge → SQS → small "starter" Lambda with a batch size and **reserved concurrency**, or EventBridge Pipes → Step Functions). The queue absorbs the 10-minute spike and executions start at a controlled rate within Step Functions, Lambda and DynamoDB limits. Nothing is lost: messages stay in the queue (up to 14 days), failures go to a DLQ with a redrive policy.
* Use an **SQS FIFO queue with `MessageGroupId = studentId`**: requests of different students are processed in parallel, but requests of the *same* student are processed one at a time. This removes the cross-request race described in Q5 (timetable/credits) and makes duplicate detection (`MessageDeduplicationId = registrationId`) happen even before the workflow.
* Optionally move per-course processing into an Express child workflow and keep the Standard parent for audit.

### Q5. Data consistency and reliability
**Two students, last seat.** Both executions may see `enrolledCount = 39 / 40` in `EvaluateCourse`. Both then call `EnrollCourse`, whose transaction contains `UPDATE CourseSections SET enrolledCount = enrolledCount + 1 IF enrolledCount < maxCapacity`. DynamoDB applies the two transactions one after the other on that item: the first succeeds (40/40), the second fails its condition and is cancelled as a whole — no enrolment row and no credits are written — and the course is reported `SECTION_FULL` ("became full before the enrolment was committed"). If they collide exactly, DynamoDB returns `TransactionConflict`; we raise `TransientServiceError`, the Retry block retries with jitter and the retry then sees the real state. Test T12 + T5 show both sides; capacity can never go above the maximum.

**One student, two requests that together exceed the credit limit.** Each request on its own passes `PlanEnrollment` (each saw, say, 12 of 21 credits). The enrolment transaction also updates `StudentTerms` with `registeredCredits <= maxCredits - courseCredits`. Whichever request commits later gets its over-limit courses rejected with `CREDIT_LIMIT_EXCEEDED`, so the total never exceeds the limit. Duplicate courses across the two requests are stopped by the conditional enrolment put (`ALREADY_ENROLLED`).

**Remaining gap and fix.** Timetable conflicts between two *simultaneous* requests of the same student are checked at planning time only, so in a rare race both could be enrolled in clashing sections (limitation L3). Fixes: the SQS FIFO per-student ordering from Q4, or an optimistic `version` attribute on `StudentTerms` checked in the transaction (plan with version *v*, commit only if still *v*, otherwise re-plan).

## 11. Known limitations

* **L1** Registration periods (dates) and multiple open semesters are not modelled (`ActiveSemester` parameter).
* **L2** No waiting lists, no automatic alternative sections, no "all-or-nothing" option.
* **L3** Timetable conflicts across two *concurrent* requests from the same student are not enforced at write time (credits and capacity are). See Q5.
* **L4** A permanent failure after some courses were enrolled leaves those enrolments in place (recorded in `failure.enrolledBeforeFailure`); there is no automatic compensation. Re-submitting the same `registrationId` is safe (no double enrolment, capacity or credits), but the courses committed before the failure are then reported as `ALREADY_ENROLLED` in the new result, so its final status can understate what the student holds (A10).
* **L5** Notifications are simulated and failed notifications are not re-sent automatically.
* **L6** `ReportSectionOccupancy` scans the sections table filtered by semester; fine for hundreds of sections, a GSI on `semester` would be needed for very large catalogues.
* **L7** The fault-injection hook must be disabled (`FaultInjectionEnabled=false`) outside testing.
* **L8** No drop/withdraw workflow; capacity only increases through this system.
* **L9** No authentication of who uploaded a file; in production uploads would come through an authenticated API (e.g. API Gateway + Cognito) that writes the file.

## 12. Repository layout

```
template.yaml                      AWS SAM template (all resources)
statemachines/                     ASL definitions (registration, reporting)
infrastructure/                    EventBridge rule, Scheduler config, DynamoDB data model (reference JSON)
src/functions/<name>/app.py        14 Lambda functions
src/layers/common/python/regcommon shared layer: validation, rules, reporting, db, errors, faults
data/seed/                         fictional students, courses, sections, history, enrolments
scripts/seed_data.py               load / reset DynamoDB data
scripts/run_tests.py               upload test files, compare with expected results, write results
tests/registrations/               test input files (T01–T12)
tests/expected_results.json        expected outcome per file
tests/unit/                        pytest: rules, reporting, offline workflow simulation
tests/TEST_RESULTS.md              expected vs actual results
docs/architecture.svg|png          architecture diagram
docs/sample-report.json            example generated report
```
