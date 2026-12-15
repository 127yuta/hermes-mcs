"""Regression gate for extract_bench reports: precision/recall floors and allowed drops.

Evaluation only: nothing here is imported by the periodic jobs, and nothing
here calls a model or opens a connection. `extract_bench.py report
--thresholds FILE` reads a thresholds file and lists every metric that falls
below it; without the flag the report is unchanged.

Thresholds file (kept under evaluation/, one per frozen corpus):

  {"version": 1, "corpus_sha256": "<sha256 of the corpus file>",
   "minimums": {"overall": {"precision": 0.9, "recall": 0.8},
                "meds": {"recall": 0.9}},
   "max_drop": {"precision": 0.02, "recall": 0.02},
   "maximums": {"false_assertion": 0}}

`minimums` apply to the last report given. `max_drop` compares the last
report with the first (the baseline) for "overall" and every field the
baseline measured, so it needs two reports. "overall" is the micro-average
of tp/fp/fn over the item fields: names without "." (patient_context.<category>
and event_records.<type> repeat their parent's counts) and without the med_
prefix (med_<attribute> checks an attribute of an already matched med).
Values are compared as the report prints them, rounded to 3 decimals. A
metric whose denominator is 0, or a field the report does not carry, is
unmeasured and fails: an unmeasured metric is never read as a pass.
`maximums.false_assertion` caps the last report's violated forbid labels
(false_assertion.total), which precision does not see; a report that did not
count them fails as unmeasured.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

OVERALL = "overall"
METRICS = ("precision", "recall")
_TOP_KEYS = frozenset({"version", "note", "corpus", "corpus_sha256", "minimums", "max_drop",
                       "maximums"})
_MAXIMUM_KEYS = frozenset({"false_assertion"})
_SHA256 = re.compile(r"[0-9a-f]{64}")
# a tolerance for float subtraction only; the values themselves are rounded
_EPS = 1e-9


def _ratio(value) -> bool:
    return (type(value) in (int, float) and not isinstance(value, bool)
            and math.isfinite(value) and 0 <= value <= 1)


def _metric_map(section) -> bool:
    return (isinstance(section, dict) and section
            and set(section) <= set(METRICS) and all(map(_ratio, section.values())))


def load(path: str) -> dict:
    """Read and strictly validate a thresholds file; errors are identifier reasons."""
    try:
        thresholds = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        raise ValueError("thresholds_unreadable") from None
    if not isinstance(thresholds, dict) or not set(thresholds) <= _TOP_KEYS:
        raise ValueError("thresholds_shape_invalid")
    if type(thresholds.get("version")) is not int:
        raise ValueError("thresholds_version_invalid")
    sha = thresholds.get("corpus_sha256")
    if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
        raise ValueError("thresholds_corpus_sha256_invalid")
    minimums = thresholds.get("minimums", {})
    if not isinstance(minimums, dict) or not all(
            isinstance(field, str) and field and _metric_map(metrics)
            for field, metrics in minimums.items()):
        raise ValueError("thresholds_minimums_invalid")
    if "max_drop" in thresholds and not _metric_map(thresholds["max_drop"]):
        raise ValueError("thresholds_max_drop_invalid")
    maximums = thresholds.get("maximums", {})
    if not isinstance(maximums, dict) or not set(maximums) <= _MAXIMUM_KEYS or not all(
            type(cap) is int and cap >= 0 for cap in maximums.values()):
        raise ValueError("thresholds_maximums_invalid")
    if not minimums and not maximums and "max_drop" not in thresholds:
        raise ValueError("thresholds_empty")
    return thresholds


def overall(fields: dict) -> dict:
    """Micro-average tp/fp/fn over the item fields (no subdivisions, no med_ attributes)."""
    total = {"tp": 0, "fp": 0, "fn": 0}
    for name, counts in fields.items():
        if "." in name or name.startswith("med_"):
            continue
        for key in total:
            total[key] += counts[key]
    return total


def _value(counts, metric: str) -> float | None:
    """The metric as the report prints it, or None when it was not measured."""
    if not isinstance(counts, dict):
        return None
    other = "fp" if metric == "precision" else "fn"
    denominator = counts["tp"] + counts[other]
    return round(counts["tp"] / denominator, 3) if denominator else None


def _counts(report: dict, field: str):
    return overall(report["fields"]) if field == OVERALL else report["fields"].get(field)


def check(thresholds: dict, baseline: dict, candidate: dict) -> list[str]:
    """Every threshold the candidate report misses, one readable line each."""
    failures = []
    for field, metrics in sorted(thresholds.get("minimums", {}).items()):
        counts = _counts(candidate, field)
        for metric, floor in sorted(metrics.items()):
            got = _value(counts, metric)
            if got is None:
                failures.append(f"{field} {metric}: 未測定（下限 {floor:.3f}）")
            elif got < floor - _EPS:
                failures.append(f"{field} {metric}: {got:.3f} < 下限 {floor:.3f}")
    if "false_assertion" in thresholds.get("maximums", {}):
        cap = thresholds["maximums"]["false_assertion"]
        counted = candidate.get("false_assertion")
        total = counted.get("total") if isinstance(counted, dict) else None
        if type(total) is not int:
            failures.append(f"false_assertion: 未集計（上限 {cap}）")
        elif total > cap:
            failures.append(f"false_assertion: {total} > 上限 {cap}")
    allowed = thresholds.get("max_drop")
    if allowed:
        for field in [OVERALL, *sorted(baseline["fields"])]:
            base_counts, counts = _counts(baseline, field), _counts(candidate, field)
            for metric, drop in sorted(allowed.items()):
                base = _value(base_counts, metric)
                if base is None:
                    continue  # nothing measured to fall from
                got = _value(counts, metric)
                if got is None:
                    failures.append(f"{field} {metric}: 未測定（基準 {base:.3f}）")
                elif base - got > drop + _EPS:
                    failures.append(f"{field} {metric}: {base:.3f} -> {got:.3f}"
                                    f"（低下 {base - got:.3f} > 許容 {drop:.3f}）")
    return failures
