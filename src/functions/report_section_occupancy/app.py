"""ReportSectionOccupancy: enrolled students, remaining capacity and occupancy
per course section for the selected semester.

enrolledCount is maintained atomically by EnrollCourse, so the report reads
it directly instead of counting enrolments (see README section 5 and assumption A9).
"""
from boto3.dynamodb.conditions import Attr

from regcommon.db import log, scan_all
from regcommon.reporting import section_occupancy

STEP = "REPORT_SECTION_OCCUPANCY"


def handler(event, _context):
    semester = event["semester"]
    sections = scan_all("SECTIONS_TABLE", STEP, FilterExpression=Attr("semester").eq(semester))
    result = section_occupancy(sections)
    log("section_occupancy_collected", semester=semester, sections=len(result["sections"]),
        fullSections=result["fullSections"])
    return result
