#!/usr/bin/env python3
"""Run the mandatory test scenarios against the deployed stack.

For every file in tests/registrations (in name order) it:
  1. uploads the file to s3://<RegistrationBucket>/incoming/<run-id>/<file>
     (EventBridge starts the workflow automatically - nothing is started by hand),
  2. waits until the Registrations item reaches a final status,
  3. compares status / per-course results with tests/expected_results.json,
  4. writes tests/TEST_RESULTS_<timestamp>.md with expected and actual results.

    python scripts/seed_data.py --stack-name course-registration --reset
    python scripts/run_tests.py --stack-name course-registration

T13 (scheduled report) is checked at the end by looking for a report in the
reports bucket that is newer than the start of the run (wait up to 6 minutes).
"""
import argparse
import json
import os
import time
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REG_DIR = os.path.join(ROOT, "tests", "registrations")
FINAL = {"APPROVED", "PARTIALLY_APPROVED", "REJECTED", "FAILED"}


def outputs(cfn, stack):
    s = cfn.describe_stacks(StackName=stack)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in s["Outputs"]}


def wait_for(reg_table, reg_id, previous=None, timeout=120):
    """Wait for a final status. For duplicates, wait for duplicateCount to change."""
    end = time.time() + timeout
    while time.time() < end:
        item = reg_table.get_item(Key={"registrationId": reg_id}, ConsistentRead=True).get("Item")
        if item and item.get("status") in FINAL:
            if previous is None or int(item.get("duplicateCount", 0)) > previous:
                # wait for the notification step to settle as well
                if item.get("notificationStatus") in ("SENT", "FAILED") or item["status"] == "FAILED":
                    return item
        time.sleep(3)
    return item


def item_results(items_table, reg_id):
    resp = items_table.query(KeyConditionExpression=Key("registrationId").eq(reg_id))
    return {i["courseId"]: (i["registrationStatus"] if i["registrationStatus"] == "ENROLLED" else i.get("rejectionReason"))
            for i in resp["Items"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack-name", required=True)
    ap.add_argument("--region", default=os.environ.get("AWS_REGION"))
    ap.add_argument("--skip-report", action="store_true")
    args = ap.parse_args()

    out = outputs(boto3.client("cloudformation", region_name=args.region), args.stack_name)
    s3 = boto3.client("s3", region_name=args.region)
    ddb = boto3.resource("dynamodb", region_name=args.region)
    reg_table = ddb.Table(out["RegistrationsTableName"])
    items_table = ddb.Table(out["RegistrationItemsTableName"])
    sections = ddb.Table(out["CourseSectionsTableName"])
    expected = json.load(open(os.path.join(ROOT, "tests", "expected_results.json")))

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    started = datetime.now(timezone.utc)
    rows = []

    for fname in sorted(f for f in expected if not f.startswith("_")):
        exp = expected[fname]
        reg_id = exp["registrationId"]
        before = reg_table.get_item(Key={"registrationId": reg_id}).get("Item")
        prev_dup = int(before.get("duplicateCount", 0)) if before else None

        key = f"incoming/{run_id}/{fname}"
        s3.upload_file(os.path.join(REG_DIR, fname), out["RegistrationBucketName"], key)
        print(f"uploaded {key}")
        item = wait_for(reg_table, reg_id, prev_dup if fname.startswith("T11b") else None)

        actual_status = item.get("status") if item else "TIMEOUT"
        actual_items = item_results(items_table, reg_id) if item else {}
        ok = actual_status == exp["status"]
        if not fname.startswith("T11b"):
            for cid, e in exp.get("items", {}).items():
                ok &= actual_items.get(cid) == e
        if "notificationStatus" in exp:
            ok &= item.get("notificationStatus") == exp["notificationStatus"]
        if "duplicateCount" in exp:
            ok &= int(item.get("duplicateCount", 0)) >= exp["duplicateCount"]

        rows.append((exp["test"], fname, exp, actual_status, actual_items, item, ok))
        print(f"  {exp['test']:4} {fname:45} expected={exp['status']:18} actual={actual_status:18} {'PASS' if ok else 'FAIL'}")

    sec = sections.get_item(Key={"courseId": "SE3355", "sectionKey": "2026-FALL#02"})["Item"]
    capacity_line = f"SE3355-02 after T12: {sec['enrolledCount']}/{sec['maxCapacity']}"
    print(capacity_line)

    report_line = "T13 skipped"
    if not args.skip_report:
        print("waiting for the scheduled report (up to 6 minutes)...")
        deadline = time.time() + 360
        report_line = "T13 FAIL: no new report found"
        while time.time() < deadline:
            resp = s3.list_objects_v2(Bucket=out["ReportsBucketName"], Prefix="reports/2026-FALL/")
            newer = [o for o in resp.get("Contents", []) if o["LastModified"] > started and o["Key"].endswith(".json")
                     and not o["Key"].endswith("latest.json")]
            if newer:
                report_line = f"T13 PASS: s3://{out['ReportsBucketName']}/{newer[-1]['Key']}"
                break
            time.sleep(15)
        print(report_line)

    path = os.path.join(ROOT, "tests", f"TEST_RESULTS_{run_id}.md")
    with open(path, "w") as f:
        f.write(f"# Test run {run_id}\n\nStack: `{args.stack_name}`\n\n")
        f.write("| Test | Input file | Expected | Actual status | Actual per-course result | Result |\n|---|---|---|---|---|---|\n")
        for test, fname, exp, st, items, item, ok in rows:
            exp_txt = exp["status"] + ("; " + ", ".join(f"{k}={v}" for k, v in exp.get("items", {}).items()) if exp.get("items") else "")
            extra = ""
            if item and item.get("notificationStatus"):
                extra += f" notification={item['notificationStatus']}"
            if item and item.get("duplicateCount"):
                extra += f" duplicateCount={item['duplicateCount']}"
            f.write(f"| {test} | `{fname}` | {exp_txt} | {st}{extra} | "
                    f"{', '.join(f'{k}={v}' for k, v in items.items())} | {'PASS' if ok else 'FAIL'} |\n")
        f.write(f"\n{capacity_line}\n\n{report_line}\n")
    print(f"\nresults written to {path}")


if __name__ == "__main__":
    main()
