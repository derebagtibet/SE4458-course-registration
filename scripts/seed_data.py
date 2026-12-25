#!/usr/bin/env python3
"""Load the fictional seed data in data/seed/ into the DynamoDB tables.

Table names are read from the CloudFormation stack outputs.

    python scripts/seed_data.py --stack-name course-registration
    python scripts/seed_data.py --stack-name course-registration --reset   # empty all tables first

Use --reset before recording the demo so every test starts from the same data.
"""
import argparse
import json
import os
from decimal import Decimal

import boto3

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SEED = os.path.join(ROOT, "data", "seed")

# output name -> (seed file or None, key attributes)
TABLES = {
    "StudentsTableName": ("students.json", ["studentId"]),
    "CoursesTableName": ("courses.json", ["courseId"]),
    "CourseSectionsTableName": ("course_sections.json", ["courseId", "sectionKey"]),
    "AcademicHistoryTableName": ("academic_history.json", ["studentId", "courseId"]),
    "EnrollmentsTableName": ("enrollments.json", ["studentTerm", "courseId"]),
    "StudentTermsTableName": ("student_terms.json", ["studentId", "semester"]),
    "RegistrationsTableName": (None, ["registrationId"]),
    "RegistrationItemsTableName": (None, ["registrationId", "itemKey"]),
}


def stack_outputs(stack_name, region):
    cfn = boto3.client("cloudformation", region_name=region)
    stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def empty_table(table, keys):
    deleted = 0
    kwargs = {"ProjectionExpression": ", ".join(f"#k{i}" for i in range(len(keys))),
              "ExpressionAttributeNames": {f"#k{i}": k for i, k in enumerate(keys)}}
    with table.batch_writer() as bw:
        while True:
            resp = table.scan(**kwargs)
            for item in resp["Items"]:
                bw.delete_item(Key={k: item[k] for k in keys})
                deleted += 1
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return deleted


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack-name", required=True)
    ap.add_argument("--region", default=os.environ.get("AWS_REGION"))
    ap.add_argument("--reset", action="store_true", help="delete all items from every table first")
    args = ap.parse_args()

    outputs = stack_outputs(args.stack_name, args.region)
    ddb = boto3.resource("dynamodb", region_name=args.region)

    for output_key, (seed_file, keys) in TABLES.items():
        table = ddb.Table(outputs[output_key])
        if args.reset:
            print(f"{table.name}: deleted {empty_table(table, keys)} items")
        if not seed_file:
            continue
        with open(os.path.join(SEED, seed_file)) as f:
            items = json.load(f, parse_float=Decimal)
        with table.batch_writer() as bw:
            for item in items:
                bw.put_item(Item=item)
        print(f"{table.name}: loaded {len(items)} items from {seed_file}")

    print("\nSeed complete. Upload test files with:")
    print(f"  aws s3 cp tests/registrations/T01_valid_registration.json s3://{outputs['RegistrationBucketName']}/incoming/")


if __name__ == "__main__":
    main()
