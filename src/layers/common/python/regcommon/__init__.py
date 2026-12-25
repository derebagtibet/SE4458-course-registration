"""Shared helpers for the Serverless University Course Registration System.

This package is deployed as a Lambda layer and imported by every function.
Pure business logic (validation, timetable, planning) lives in modules that
do not import boto3, so it can be unit-tested without AWS.
"""
