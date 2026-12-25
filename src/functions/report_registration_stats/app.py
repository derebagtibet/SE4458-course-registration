"""ReportRegistrationStats: registration counts for the reporting workflow.

Reads the Registrations table through the SemesterIndex GSI
(partition key semester, sort key receivedAt), so only the selected semester
is read instead of scanning the whole table.

The "current period" is the scheduler window: (scheduledTime - windowMinutes,
scheduledTime]. EventBridge Scheduler passes scheduledTime in the input.

Output: {semesterToDate: {...}, currentPeriod: {...}, windowStart, windowEnd}
"""
from datetime import datetime, timedelta, timezone

from boto3.dynamodb.conditions import Key

from regcommon.db import log, query_all
from regcommon.reporting import registration_stats

STEP = "REPORT_REGISTRATION_STATS"


def handler(event, _context):
    semester = event["semester"]
    rows = query_all(
        "REGISTRATIONS_TABLE", STEP,
        IndexName="SemesterIndex",
        KeyConditionExpression=Key("semester").eq(semester),
        ProjectionExpression="registrationId, #s, processedAt, receivedAt, duplicateCount",
        ExpressionAttributeNames={"#s": "status"},
    )
    window_end, window_start = compute_window(event.get("scheduledTime"), event.get("windowMinutes", 5))
    stats = registration_stats(rows, window_start)
    stats.update(windowStart=window_start, windowEnd=window_end)
    log("registration_stats_collected", semester=semester, rows=len(rows), **stats["semesterToDate"])
    return stats


def compute_window(scheduled_time, window_minutes):
    """Return (end, start) as ISO strings; falls back to 'now' for manual runs."""
    try:
        end = datetime.strptime(scheduled_time, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=int(window_minutes or 5))
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return end.strftime(fmt), start.strftime(fmt)
