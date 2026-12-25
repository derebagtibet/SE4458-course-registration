"""DynamoDB access helpers shared by the Lambda functions."""
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal

import boto3

from .errors import wrap_client_error

LOG = logging.getLogger()
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_dynamodb = boto3.resource("dynamodb")
_client = boto3.client("dynamodb")


def table(env_name: str):
    """Return a Table resource whose name is in the given environment variable."""
    return _dynamodb.Table(os.environ[env_name])


def client():
    return _client


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


def plain(obj):
    """Convert DynamoDB Decimals into int/float so results are JSON-serialisable."""
    if isinstance(obj, list):
        return [plain(x) for x in obj]
    if isinstance(obj, dict):
        return {k: plain(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    return obj


def to_dynamo(obj):
    """Convert floats to Decimal before writing to DynamoDB."""
    return json.loads(json.dumps(obj), parse_float=Decimal)


def get_item(env_name: str, key: dict, step: str):
    try:
        return plain(table(env_name).get_item(Key=key, ConsistentRead=True).get("Item"))
    except Exception as err:  # botocore ClientError and network errors
        raise wrap_client_error(step, err) from err


def query_all(env_name: str, step: str, **kwargs) -> list:
    items, tbl = [], table(env_name)
    try:
        while True:
            resp = tbl.query(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                return plain(items)
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    except Exception as err:
        raise wrap_client_error(step, err) from err


def scan_all(env_name: str, step: str, **kwargs) -> list:
    items, tbl = [], table(env_name)
    try:
        while True:
            resp = tbl.scan(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                return plain(items)
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    except Exception as err:
        raise wrap_client_error(step, err) from err


def log(event_name: str, **fields) -> None:
    """Structured JSON log line, easy to search in CloudWatch Logs Insights."""
    LOG.info(json.dumps({"event": event_name, **fields}, default=str))
