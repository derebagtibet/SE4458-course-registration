from regcommon.reporting import registration_stats, section_occupancy


def test_stats_and_window():
    rows = [
        {"status": "APPROVED", "processedAt": "2026-12-20T10:01:00.000Z"},
        {"status": "PARTIALLY_APPROVED", "processedAt": "2026-12-20T09:00:00.000Z", "duplicateCount": 2},
        {"status": "REJECTED", "processedAt": "2026-12-20T10:02:00.000Z"},
        {"status": "FAILED", "receivedAt": "2026-12-20T10:03:00.000Z"},
    ]
    s = registration_stats(rows, "2026-12-20T10:00:00Z")
    assert s["semesterToDate"]["totalProcessed"] == 3
    assert s["semesterToDate"]["duplicateRequestsIgnored"] == 2
    assert s["currentPeriod"]["totalProcessed"] == 2
    assert s["currentPeriod"]["failed"] == 1


def test_empty_period():
    s = registration_stats([], "2026-12-20T10:00:00Z")
    assert s["currentPeriod"]["totalProcessed"] == 0


def test_occupancy():
    r = section_occupancy([{"courseId": "SE4471", "sectionId": "01", "maxCapacity": 2, "enrolledCount": 2},
                           {"courseId": "SE1101", "sectionId": "01", "maxCapacity": 60, "enrolledCount": 21}])
    assert r["fullSections"] == ["SE4471-01"]
    assert r["sections"][0]["occupancyPercent"] == 35.0
