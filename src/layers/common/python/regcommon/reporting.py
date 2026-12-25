"""Report calculations (pure logic, no AWS)."""

FINAL_STATUSES = ("APPROVED", "PARTIALLY_APPROVED", "REJECTED")


def registration_stats(registrations: list, window_start: str | None = None) -> dict:
    """Count registrations by final status, for the semester and for the window.

    Timestamps are ISO-8601 UTC strings, so string comparison orders them.
    """
    def count(rows):
        c = {s: 0 for s in FINAL_STATUSES}
        failed = in_progress = duplicates = 0
        for r in rows:
            st = r.get("status")
            if st in c:
                c[st] += 1
            elif st == "FAILED":
                failed += 1
            elif st == "PROCESSING":
                in_progress += 1
            duplicates += int(r.get("duplicateCount", 0) or 0)
        return {
            "totalProcessed": sum(c.values()),
            "fullyApproved": c["APPROVED"],
            "partiallyApproved": c["PARTIALLY_APPROVED"],
            "rejected": c["REJECTED"],
            "failed": failed,
            "inProgress": in_progress,
            "duplicateRequestsIgnored": duplicates,
        }

    in_window = [
        r for r in registrations
        if window_start and (r.get("processedAt") or r.get("receivedAt") or "") >= window_start
    ]
    return {"semesterToDate": count(registrations), "currentPeriod": count(in_window)}


def section_occupancy(sections: list) -> dict:
    rows = []
    for s in sections:
        cap = int(s.get("maxCapacity", 0))
        enrolled = int(s.get("enrolledCount", 0))
        rows.append({
            "courseId": s["courseId"],
            "sectionId": s["sectionId"],
            "courseName": s.get("courseName", s["courseId"]),
            "enrolledStudents": enrolled,
            "maxCapacity": cap,
            "remainingCapacity": max(cap - enrolled, 0),
            "occupancyPercent": round(enrolled * 100.0 / cap, 1) if cap else 0.0,
        })
    rows.sort(key=lambda r: (r["courseId"], r["sectionId"]))
    full = [f"{r['courseId']}-{r['sectionId']}" for r in rows if r["maxCapacity"] and r["remainingCapacity"] == 0]
    return {"sections": rows, "fullSections": full}
