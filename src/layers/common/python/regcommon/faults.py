"""Fault injection used by the mandatory test scenarios T9 and T10.

A registration file may contain:

    "testOptions": {
        "simulateFailure": {"step": "CHECK_TUITION", "type": "TRANSIENT", "failTimes": 2}
    }

* TRANSIENT: the Lambda raises TransientServiceError while the Step Functions
  retry counter ($$.State.RetryCount, passed in as `retryCount`) is below
  `failTimes`. The Retry block retries and the workflow recovers.
* PERMANENT: the Lambda raises PermanentServiceError on every attempt. It is
  not retried; the Catch block routes the execution to HandleFailure.

Fault injection only works when the function's environment variable
FAULT_INJECTION_ENABLED is "true". It must be disabled in production.
"""
import os

from .errors import PermanentServiceError, TransientServiceError, tagged

VALID_STEPS = {
    "LOAD_REQUEST",
    "CHECK_ELIGIBILITY",
    "CHECK_TUITION",
    "LOAD_STUDENT_CONTEXT",
    "EVALUATE_COURSE",
    "PLAN_ENROLLMENT",
    "ENROLL_COURSE",
    "FINALIZE",
    "NOTIFY",
}


def enabled() -> bool:
    return os.environ.get("FAULT_INJECTION_ENABLED", "false").lower() == "true"


def maybe_fail(step: str, test_options, retry_count) -> None:
    """Raise a simulated error if the request asks for one at this step."""
    if not enabled() or not isinstance(test_options, dict):
        return
    spec = test_options.get("simulateFailure")
    if not isinstance(spec, dict) or spec.get("step") != step:
        return

    kind = str(spec.get("type", "TRANSIENT")).upper()
    try:
        attempt = int(retry_count or 0)
    except (TypeError, ValueError):
        attempt = 0

    if kind == "PERMANENT":
        raise PermanentServiceError(tagged(step, "Simulated permanent service failure"))

    fail_times = int(spec.get("failTimes", 2))
    if attempt < fail_times:
        raise TransientServiceError(
            tagged(step, f"Simulated temporary service failure (attempt {attempt + 1} of {fail_times} failing)")
        )
