"""Regression tests for v1.5.2 date boundary and non-finite timestamp handling."""
import clinical_dates
import rollup_builder


def test_absolute_date_requires_non_digit_boundary():
    assert clinical_dates.absolute_date("2026-01-12") == "2026-01-12"
    assert clinical_dates.absolute_date("2026-01-123") is None
    assert clinical_dates.absolute_date("2026/1/2日") == "2026-01-02"


def test_rollup_builder_rejects_non_finite_timestamps():
    assert rollup_builder.materialized_time_fresh({"generated_at": 1.0, "valid_until": float("inf")}) is False
    assert rollup_builder.materialized_time_fresh({"generated_at": float("nan"), "valid_until": 1e12}) is False
    assert rollup_builder._cancelled_visit_dates("1/10中止", reference_ts=float("nan")) == {(1, 10)}
    assert rollup_builder._cancelled_visit_dates("1/10中止", reference_ts=float("inf")) == {(1, 10)}
