"""Regression tests for v1.5.2 rollup non-finite timestamp handling."""
import rollup_builder


def test_rollup_builder_rejects_non_finite_timestamps():
    assert rollup_builder.materialized_time_fresh({"generated_at": 1.0, "valid_until": float("inf")}) is False
    assert rollup_builder.materialized_time_fresh({"generated_at": float("nan"), "valid_until": 1e12}) is False
    assert rollup_builder._cancelled_visit_dates("1/10中止", reference_ts=float("nan")) == {(1, 10)}
    assert rollup_builder._cancelled_visit_dates("1/10中止", reference_ts=float("inf")) == {(1, 10)}
    assert rollup_builder._cancelled_visit_dates("1/10中止", reference_ts=10**400) == {(1, 10)}


def test_request_expiry_cannot_outlive_its_next_jst_day(monkeypatch):
    now = 1_760_000_000
    monkeypatch.setattr(rollup_builder.rollup_source_pages.time, "time", lambda: now)
    day = rollup_builder.request_valid_until(now, ())
    assert rollup_builder.materialized_time_fresh({"generated_at": now, "valid_until": day})
    for expiry in (10**400, 1e35, day + 1, now):
        assert not rollup_builder.materialized_time_fresh({"generated_at": now, "valid_until": expiry})
    assert not rollup_builder.materialized_time_fresh({"generated_at": 10**400, "valid_until": day})
