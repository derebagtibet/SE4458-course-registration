import pytest

from regcommon import faults
from regcommon.errors import PermanentServiceError, TransientServiceError

OPTS_T = {"simulateFailure": {"step": "CHECK_TUITION", "type": "TRANSIENT", "failTimes": 2}}
OPTS_P = {"simulateFailure": {"step": "EVALUATE_COURSE", "type": "PERMANENT"}}


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("FAULT_INJECTION_ENABLED", raising=False)
    faults.maybe_fail("CHECK_TUITION", OPTS_T, 0)


def test_transient_fails_then_recovers(monkeypatch):
    monkeypatch.setenv("FAULT_INJECTION_ENABLED", "true")
    for attempt in (0, 1):
        with pytest.raises(TransientServiceError):
            faults.maybe_fail("CHECK_TUITION", OPTS_T, attempt)
    faults.maybe_fail("CHECK_TUITION", OPTS_T, 2)
    faults.maybe_fail("CHECK_ELIGIBILITY", OPTS_T, 0)   # other steps unaffected


def test_permanent_always_fails(monkeypatch):
    monkeypatch.setenv("FAULT_INJECTION_ENABLED", "true")
    with pytest.raises(PermanentServiceError, match=r"^\[EVALUATE_COURSE\]"):
        faults.maybe_fail("EVALUATE_COURSE", OPTS_P, 5)
