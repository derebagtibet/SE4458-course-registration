"""LoadRequest: read the uploaded registration JSON from S3 and validate its structure.

Input  (from the state machine): {bucket, key, retryCount}
Output: {request, validation: {valid, errors}, source: {bucket, key, etag}}

Structural problems (bad JSON, missing fields) are *business* rejections, so
they are returned as valid=false instead of raised. Only S3/infrastructure
problems raise errors.
"""
import hashlib
import json
from urllib.parse import unquote_plus

import boto3

from regcommon import faults
from regcommon.db import log
from regcommon.errors import PermanentServiceError, tagged, wrap_client_error
from regcommon.validation import normalise_request, validate_request

STEP = "LOAD_REQUEST"
MAX_BYTES = 200 * 1024  # stays well below the 256 KB Step Functions payload limit
s3 = boto3.client("s3")


def handler(event, _context):
    bucket = event["bucket"]
    key = unquote_plus(event["key"])
    fallback_id = "REG-INVALID-" + hashlib.sha1(f"{bucket}/{key}".encode()).hexdigest()[:12]

    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
    except Exception as err:
        code = getattr(err, "response", {}).get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "404"):
            raise PermanentServiceError(tagged(STEP, f"Object s3://{bucket}/{key} not found")) from err
        raise wrap_client_error(STEP, err) from err

    source = {"bucket": bucket, "key": key, "etag": obj.get("ETag", "").strip('"')}
    if obj.get("ContentLength", 0) > MAX_BYTES:
        return _invalid(fallback_id, source, [f"file is larger than {MAX_BYTES} bytes"])

    try:
        body = json.loads(obj["Body"].read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        return _invalid(fallback_id, source, [f"file is not valid JSON: {err}"])

    request = normalise_request(body, fallback_id)
    faults.maybe_fail(STEP, request["testOptions"], event.get("retryCount"))

    errors = validate_request(body)
    log("request_loaded", registrationId=request["registrationId"], key=key, valid=not errors, errors=errors)
    return {"request": request, "validation": {"valid": not errors, "errors": errors}, "source": source}


def _invalid(fallback_id, source, errors):
    log("request_invalid", key=source["key"], errors=errors)
    return {
        "request": normalise_request({}, fallback_id),
        "validation": {"valid": False, "errors": errors},
        "source": source,
    }
