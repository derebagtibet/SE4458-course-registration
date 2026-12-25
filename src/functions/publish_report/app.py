"""PublishReport: assemble the summary and store it in the reports S3 bucket.

Writes three objects:
  reports/<semester>/<timestamp>.json   full report
  reports/<semester>/<timestamp>.csv    per-section occupancy table
  reports/<semester>/latest.json        copy of the newest report

The reports bucket is different from the registration bucket and the
EventBridge rule only matches the registration bucket, so storing a report can
never start the registration workflow (no recursive executions).
"""
import csv
import io
import json
import os

import boto3

from regcommon.db import log, now_iso
from regcommon.errors import wrap_client_error

STEP = "PUBLISH_REPORT"
s3 = boto3.client("s3")


def build_report(event: dict, generated_at: str) -> dict:
    stats, occ = event["registrationStats"], event["sectionOccupancy"]
    period = stats["currentPeriod"]
    report = {
        "reportType": "COURSE_REGISTRATION_SUMMARY",
        "semester": event["semester"],
        "reportGeneratedAt": generated_at,
        "reportingPeriod": {
            "description": "Registration counts are given for the semester to date and for the "
                           "current scheduler window; occupancy is a point-in-time snapshot.",
            "windowStart": stats.get("windowStart"),
            "windowEnd": stats.get("windowEnd"),
        },
        "registrations": {
            "totalProcessedRequests": stats["semesterToDate"]["totalProcessed"],
            "fullyApprovedRequests": stats["semesterToDate"]["fullyApproved"],
            "partiallyApprovedRequests": stats["semesterToDate"]["partiallyApproved"],
            "rejectedRequests": stats["semesterToDate"]["rejected"],
            "failedRequests": stats["semesterToDate"]["failed"],
            "inProgressRequests": stats["semesterToDate"]["inProgress"],
            "duplicateRequestsIgnored": stats["semesterToDate"]["duplicateRequestsIgnored"],
        },
        "currentPeriod": period,
        "sections": occ["sections"],
        "fullCapacitySections": occ["fullSections"],
    }
    if period["totalProcessed"] == 0:
        report["note"] = "No registration requests were processed during this reporting period."
    return report


def handler(event, _context):
    generated_at = now_iso()
    report = build_report(event, generated_at)
    bucket = os.environ["REPORTS_BUCKET"]
    stamp = generated_at.replace(":", "-")
    prefix = f"reports/{event['semester']}"

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["courseId", "sectionId", "courseName", "enrolledStudents",
                                             "maxCapacity", "remainingCapacity", "occupancyPercent"])
    writer.writeheader()
    writer.writerows(report["sections"])

    body = json.dumps(report, indent=2)
    try:
        s3.put_object(Bucket=bucket, Key=f"{prefix}/{stamp}.json", Body=body, ContentType="application/json")
        s3.put_object(Bucket=bucket, Key=f"{prefix}/{stamp}.csv", Body=buf.getvalue(), ContentType="text/csv")
        s3.put_object(Bucket=bucket, Key=f"{prefix}/latest.json", Body=body, ContentType="application/json")
    except Exception as err:
        raise wrap_client_error(STEP, err) from err

    log("report_published", bucket=bucket, key=f"{prefix}/{stamp}.json",
        totalProcessed=report["registrations"]["totalProcessedRequests"])
    return {"bucket": bucket, "key": f"{prefix}/{stamp}.json", "generatedAt": generated_at,
            "totalProcessedRequests": report["registrations"]["totalProcessedRequests"]}
