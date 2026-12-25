"""Custom exception types.

The class name becomes the `Error` value seen by AWS Step Functions, so the
state machine can decide what to retry:

* TransientServiceError  -> retried with exponential backoff (Retry block)
* PermanentServiceError  -> NOT retried, caught by the Catch block
"""


class TransientServiceError(Exception):
    """A temporary failure (throttling, timeouts, transaction conflicts)."""


class PermanentServiceError(Exception):
    """A failure that will not go away by retrying (bad data, missing config)."""


def tagged(step: str, message: str) -> str:
    """Prefix an error message with the workflow step, e.g. "[CHECK_TUITION] ..."."""
    return f"[{step}] {message}"


# DynamoDB / AWS error codes that are safe to retry.
TRANSIENT_AWS_CODES = {
    "ProvisionedThroughputExceededException",
    "ThrottlingException",
    "RequestLimitExceeded",
    "InternalServerError",
    "ServiceUnavailable",
    "TransactionConflictException",
    "TransactionInProgressException",
    "SlowDown",
}


def wrap_client_error(step: str, err: Exception) -> Exception:
    """Convert a botocore ClientError into Transient/PermanentServiceError."""
    code = getattr(err, "response", {}).get("Error", {}).get("Code", "")
    if code in TRANSIENT_AWS_CODES:
        return TransientServiceError(tagged(step, f"{code}: {err}"))
    return PermanentServiceError(tagged(step, f"{code or type(err).__name__}: {err}"))
