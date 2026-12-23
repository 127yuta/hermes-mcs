"""Regression tests for v1.5.2 signal detector non-finite timestamp guards."""
import mcs_signals


def test_due_detectors_treats_non_finite_or_out_of_range_last_as_due():
    first = mcs_signals.DETECTORS[0][0]
    now = 1_760_000_000
    for bad in (float("nan"), float("inf"), float("-inf"), -1, 1e15, 10**400, 500_000_000_000, now + 1):
        due = mcs_signals._due_detectors({"ran_at": {first: bad}}, now)
        assert first in due
    assert first not in mcs_signals._due_detectors({"ran_at": {first: now}}, now)
