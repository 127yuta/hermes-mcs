"""合成のAPI計測。段階の重複、欠測のゼロ扱い、推論の起動を防ぐ。"""
from collections import Counter
from contextlib import redirect_stdout
import csv
import importlib.util
from io import StringIO
from itertools import product
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def harness():
    spec = importlib.util.spec_from_file_location("benchmark_pharmacy_previsit",
                                                 ROOT / "scripts/development/benchmark_pharmacy_previsit.py")
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", sys.path.copy()):
        spec.loader.exec_module(module)
    return module


def test_sixth_residual_needs_a_count_then_a_continuation(tmp_path):
    bench = harness()
    path = tmp_path / "synthetic.db"
    patient = bench.seed(path, 1)
    bench.add_residuals(path, patient, 0, 6)
    with patch.object(bench, "TRIALS", 1):
        results = list(bench.measure(path, 1, bench.residuals, patient, 6, "first-five", residual_items=6))
    output = StringIO()
    with redirect_stdout(output):
        bench.output_csv(results, "synthetic", "first-five", "single-worker")
    rows = list(csv.DictReader(StringIO(output.getvalue())))
    assert len(rows) == 6
    for mode in ("first", "repeat"):
        stages = {r["scope"]: r for r in rows if r["connection"] == mode}
        assert {name: r["requests"] for name, r in stages.items()} == {"initial": "1", "total": "2", "all": "3"}
        sizes = [int(stages[s]["json_bytes_min"]) for s in ("initial", "total", "all")]
        assert 0 < sizes[0] < sizes[1] < sizes[2]
        assert all(r["inference_starts"] == "0" and r["trials"] == "1" for r in stages.values())


def test_legacy_rows_and_absent_views_are_not_timed_as_zero():
    with (ROOT / "evaluation/previsit_baseline.csv").open(encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    legacy = [r for r in rows if not r["measured_on_jst"]]
    assert Counter(r["base"] for r in legacy) == {"f932e58e3": 42, "d0040ab55": 42, "0a281dc54": 42}
    assert all(not r["inference_starts"] for r in legacy)
    comparison = [r for r in rows if r["measured_on_jst"] == "2026-12-28"]
    # The first two versions returned the entire sheet even when asked for the prescription diff.
    views = {"f932e58e3": ("absent", "full-sheet"), "c75ecbc7c": ("offset", "full-sheet"),
             "7bac1994e": ("first-five", "diff-only"), "91a05ec12": ("first-five", "diff-only")}
    assert Counter(r["base"] for r in comparison) == dict.fromkeys(views, 126)
    missing = [r for r in comparison if r["residual_view"] == "absent"]
    metrics = ("selects", "rows", "json_bytes_min", "json_bytes_max", "requests", "inference_starts",
               "median_ms", "p90_ms", "p95_ms")
    assert len(missing) == 72 and all(r["outcome"] == "not-available" and r["trials"] == "0" and
                                      not any(r[k] for k in metrics) for r in missing)
    # The initial and total residual stages are cumulative and already included in all.
    counts = Counter()
    for row in comparison:
        view = views[row["base"]][0] if row["read_request"] == "residuals" else ""
        assert row["residual_view"] == view
        if view == "absent":
            continue
        assert row["outcome"] == "measured" and row["trials"] == "20" and row["inference_starts"] == "0"
        assert 0 < float(row["median_ms"]) <= float(row["p90_ms"]) <= float(row["p95_ms"])
        assert 0 < int(row["json_bytes_min"]) <= int(row["json_bytes_max"])
        assert min(int(row[k]) for k in ("selects", "rows", "requests")) > 0
        if row["scope"] not in ("initial", "total"):
            counts[row["base"]] += int(row["trials"]) * int(row["requests"])
    assert counts == {"f932e58e3": 1200, "c75ecbc7c": 1920, "7bac1994e": 2400, "91a05ec12": 2400}

    scenarios = {("previsit-sheet", "full-sheet", ""), ("visit-report-materials", "two-recipients", ""),
                 ("schedule", "two-days-month-boundary", "")}
    scenarios.update((request, "single", "") for request in
                     ("visit-report-materials", "schedule", "care-plans", "patient", "expected-next"))
    scenarios.update(product(("residuals",), ("initial", "total", "all"), ("1", "5", "6", "106")))
    for base, (_, scope) in views.items():
        requests = scenarios | {("prescription_diff", scope, "")}
        expected = set(product(("1", "100", "1000"), ("first", "repeat"), requests))
        observed = {(r["prescriptions"], r["connection"], (r["read_request"], r["scope"], r["residual_items"]))
                    for r in comparison if r["base"] == base}
        assert observed == expected, base
