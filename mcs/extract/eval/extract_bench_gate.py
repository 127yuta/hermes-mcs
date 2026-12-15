"""Regression gate for extract_bench reports: precision/recall floors and allowed drops.

Evaluation only: nothing here is imported by the periodic jobs, and nothing
here calls a model or opens a connection. `extract_bench.py report
--thresholds FILE` reads a thresholds file and lists every metric that falls
below it; without the flag the report is unchanged.

Thresholds file (kept under evaluation/, one per frozen corpus and scope):

  {"version": 1, "corpus_sha256": "<sha256 of the corpus file>",
   "scored_fields": null,
   "minimums": {"overall": {"precision": 0.9, "recall": 0.8},
                "meds": {"recall": 0.9}},
   "max_drop": {"precision": 0.02, "recall": 0.02},
   "min_support": 5,
   "maximums": {"false_assertion": 0}}

`scored_fields` is the scope the thresholds were set for, as a report states
it: null for a `run` report (every field), or the `score` report's list (e.g.
["patient_context"] for stored rule outputs). Every compared report must carry
exactly this scope, so a narrower report never passes a gate set for all fields.

`minimums` apply to the last report given. `max_drop` compares the last
report with the first (the baseline) for "overall" and every field the
baseline measured, so it needs two reports; `min_support` (default 1) leaves
out of that comparison, and lists, a metric whose baseline denominator
(tp+fp for precision, tp+fn for recall) is smaller. A field named in
`minimums` is always judged, whatever its denominator.

"overall" is the micro-average of tp/fp/fn over the item fields only. Left out:
names with "." (patient_context.<category>, event_records.<type> repeat their
parent's counts), med_<attribute> (an attribute of an already matched med),
urgency and reply (one per case: a wrong value is an FP and an FN at once),
and allergies (the assertion layer re-scores facts the patient_context
mention layer already counts). Gate those by name.

Values are compared rounded to 3 decimals, as the report's `fields` store
them. A metric whose denominator is 0, or a field the report does not carry,
is unmeasured and fails: an unmeasured metric is never read as a pass.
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
VERSIONS = (1,)
_TOP_KEYS = frozenset({"version", "note", "corpus", "corpus_sha256", "scored_fields",
                       "minimums", "max_drop", "min_support", "maximums"})
_MAXIMUM_KEYS = frozenset({"false_assertion"})
_NOT_ITEMS = frozenset({"urgency", "reply", "allergies"})
_SHA256 = re.compile(r"[0-9a-f]{64}")
# a tolerance for float subtraction only; the values themselves are rounded
_EPS = 1e-9


def _ratio(value) -> bool:
    return (type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1)


def _metric_map(section) -> bool:
    return (isinstance(section, dict) and section
            and set(section) <= set(METRICS) and all(map(_ratio, section.values())))


def _scope_valid(scope) -> bool:
    return scope is None or (isinstance(scope, list) and scope and all(
        isinstance(name, str) and name and "." not in name for name in scope))


def load(path: str) -> dict:
    """Read and strictly validate a thresholds file; errors are identifier reasons."""
    try:
        thresholds = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        raise ValueError("thresholds_unreadable") from None
    if not isinstance(thresholds, dict) or not set(thresholds) <= _TOP_KEYS:
        raise ValueError("thresholds_shape_invalid")
    if type(thresholds.get("version")) is not int or thresholds["version"] not in VERSIONS:
        raise ValueError("thresholds_version_invalid")
    sha = thresholds.get("corpus_sha256")
    if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
        raise ValueError("thresholds_corpus_sha256_invalid")
    if "scored_fields" not in thresholds or not _scope_valid(thresholds["scored_fields"]):
        raise ValueError("thresholds_scored_fields_invalid")
    minimums = thresholds.get("minimums", {})
    if not isinstance(minimums, dict) or not all(
            isinstance(field, str) and field and _metric_map(metrics)
            for field, metrics in minimums.items()):
        raise ValueError("thresholds_minimums_invalid")
    if "max_drop" in thresholds and not _metric_map(thresholds["max_drop"]):
        raise ValueError("thresholds_max_drop_invalid")
    support = thresholds.get("min_support", 1)
    if type(support) is not int or support < 1 or (
            "min_support" in thresholds and "max_drop" not in thresholds):
        raise ValueError("thresholds_min_support_invalid")
    maximums = thresholds.get("maximums", {})
    if not isinstance(maximums, dict) or not set(maximums) <= _MAXIMUM_KEYS or not all(
            type(cap) is int and cap >= 0 for cap in maximums.values()):
        raise ValueError("thresholds_maximums_invalid")
    if not minimums and not maximums and "max_drop" not in thresholds:
        raise ValueError("thresholds_empty")
    return thresholds


def report_valid(report) -> bool:
    """A report `report` can print and gate: tag, errors and integer field counts."""
    if not isinstance(report, dict) or not isinstance(report.get("tag"), str) \
            or not isinstance(report.get("errors"), list) \
            or not isinstance(report.get("fields"), dict):
        return False
    for counts in report["fields"].values():
        if not isinstance(counts, dict) or any(
                type(counts.get(key)) is not int or counts[key] < 0 for key in ("tp", "fp", "fn")) \
                or any(not _ratio(counts.get(key)) for key in ("precision", "recall", "f1")):
            return False
    if "false_assertion" not in report:
        return True  # an older report that did not count them
    false = report["false_assertion"]
    return (isinstance(false, dict) and type(false.get("total")) is int and false["total"] >= 0
                             and isinstance(false.get("by_field"), dict)
                             and isinstance(false.get("by_detail"), dict))


def _normal_scope(scope):
    return None if scope is None else sorted(scope)


def scope_problem(thresholds: dict, reports: list) -> str | None:
    """Why these reports cannot be gated by these thresholds, or None."""
    scopes = [report.get("scored_fields") for report in reports]
    if any(not _scope_valid(scope) for scope in scopes):
        return "report_scored_fields_invalid"
    want = _normal_scope(thresholds["scored_fields"])
    if any(_normal_scope(scope) != want for scope in scopes):
        return "thresholds_scope_mismatch"
    return None


def overall(fields: dict) -> dict:
    """Micro-average tp/fp/fn over the item fields (see the module docstring)."""
    total = {"tp": 0, "fp": 0, "fn": 0}
    for name, counts in fields.items():
        if "." in name or name.startswith("med_") or name in _NOT_ITEMS:
            continue
        for key in total:
            total[key] += counts[key]
    return total


def _denominator(counts, metric: str) -> int:
    if not isinstance(counts, dict):
        return 0
    return counts["tp"] + counts["fp" if metric == "precision" else "fn"]


def _value(counts, metric: str) -> float | None:
    """The metric rounded as the report stores it, or None when it was not measured."""
    denominator = _denominator(counts, metric)
    return round(counts["tp"] / denominator, 3) if denominator else None


def _counts(report: dict, field: str):
    return overall(report["fields"]) if field == OVERALL else report["fields"].get(field)


def check(thresholds: dict, baseline: dict, candidate: dict) -> tuple[list[str], list[str]]:
    """Every threshold the candidate misses, and the drop checks left out for low support."""
    failures, skipped = [], []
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
    support = thresholds.get("min_support", 1)
    if allowed:
        for field in [OVERALL, *sorted(baseline["fields"])]:
            base_counts, counts = _counts(baseline, field), _counts(candidate, field)
            for metric, drop in sorted(allowed.items()):
                base = _value(base_counts, metric)
                if base is None:
                    continue  # nothing measured to fall from
                if _denominator(base_counts, metric) < support:
                    skipped.append(f"{field} {metric}: 分母 {_denominator(base_counts, metric)}"
                                   f" < min_support {support}")
                    continue
                got = _value(counts, metric)
                if got is None:
                    failures.append(f"{field} {metric}: 未測定（基準 {base:.3f}）")
                elif base - got > drop + _EPS:
                    failures.append(f"{field} {metric}: {base:.3f} -> {got:.3f}"
                                    f"（低下 {base - got:.3f} > 許容 {drop:.3f}）")
    return failures, skipped
