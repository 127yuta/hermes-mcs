"""Regression tests for v1.5.2 rollup non-finite timestamp handling."""
import rollup_builder


def test_rollup_builder_rejects_non_finite_timestamps():
    assert rollup_builder.materialized_time_fresh({"generated_at": 1.0, "valid_until": float("inf")}) is False
    assert rollup_builder.materialized_time_fresh({"generated_at": float("nan"), "valid_until": 1e12}) is False
    assert rollup_builder._cancelled_visit_dates("1/10中止", reference_ts=float("nan")) == {(1, 10)}
    assert rollup_builder._cancelled_visit_dates("1/10中止", reference_ts=float("inf")) == {(1, 10)}
