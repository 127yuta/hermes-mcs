#!/usr/bin/env python3
"""Summarize local-LLM call and repair metrics from saved log files as numbers only.

Read-only: reads the given log files (``mcs.log`` copies) and never opens
the ledger, the local LLM or the network. Two record shapes are used:

- ``event=local_llm_call`` lines (``local_llm._record_wire_call``) are
  grouped by route: count, error and finish-reason codes, prompt_ms /
  predicted_ms / seconds quantiles, the prompt share of LLM time and the
  prefix-cache hit ratio (the shared ``_llm_call_stats`` sums).
- extractor pass lines (a ``lane`` and an ``llm_calls`` block) are grouped
  by lane: first/repair call counts, repair rates and the fixed repair
  issue histogram, summed by the same ``_llm_call_stats``.

Output is an allowlist projection: fixed route/lane names, fixed codes and
finite numbers. Unknown routes fold into ``other``; any other field of a
line (patient ids, text, prompts) is never read into the result.

    python3 llm_call_report.py LOG [LOG ...] [--since TS] [--until TS] [--json]
"""
import argparse
import json
import math
import os
import sys

# flat-import bootstrap: put mcs/ root on sys.path, then _mcs_path
# registers every subdir holding .py files (any depth) as an import root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _mcs_path  # noqa: F401,E402

from extract_llm_admission import _llm_call_stats  # noqa: E402
import extract_quality  # noqa: E402

# The route names the callers set (local_llm.call_route): extract engine,
# attachment OCR, patient context, semantic transport; "unscoped" is
# local_llm's own label for a call without a route. Anything else is "other".
ROUTES = frozenset({
    "extract", "extract.repair", "ocr",
    "patient_context.scan", "patient_context.summary",
    "semantic.facts", "semantic.summary", "semantic.backlog",
    "semantic.quality_repair", "unscoped"})
LANES = (1, 2, 3)   # extract_llm_resident --lane
ERRORS = ("not_sent", "unreachable", "invalid", "transport")
FINISH = ("stop", "length", "tool_calls", "function_call", "content_filter")
TIMINGS = ("prompt_n", "cache_n", "predicted_n", "prompt_ms", "predicted_ms")
QUANTILES = (("p50", 0.50), ("p90", 0.90), ("p99", 0.99))
MAX_LINE_BYTES = 4 * 1024 * 1024
PASS_COUNTS = ("calls", "first_calls", "repair_calls", "repair_wins", "length_stops",
               "length_resplits", "probe_runs", "format_downgrades", "checkpoint_reuses")


def _number(value):
    """A finite non-negative int/float (never bool), else None."""
    if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max \
            or not math.isfinite(value):
        return None
    return value


def _quantiles(values) -> dict:
    """Nearest-rank quantiles with the observation count; empty is all None."""
    ordered = sorted(values)
    out = {"n": len(ordered)}
    for label, q in QUANTILES:
        out[label] = ordered[max(0, math.ceil(q * len(ordered)) - 1)] if ordered else None
    out["max"] = ordered[-1] if ordered else None
    return out


def _records(lines):
    """Yield parsed dict records; count unreadable lines without keeping them."""
    stats = {"lines": 0, "unreadable": 0, "oversized": 0}

    def gen():
        for raw in lines:
            stats["lines"] += 1
            if len(raw) > MAX_LINE_BYTES:
                stats["oversized"] += 1
                continue
            try:
                record = json.loads(raw)
            except (ValueError, RecursionError):   # JSONDecodeError, bad UTF-8, huge ints
                stats["unreadable"] += 1
                continue
            if isinstance(record, dict):
                yield record
    return gen(), stats


def _in_window(record, since, until) -> bool:
    ts = _number(record.get("ts"))
    if since is None and until is None:
        return True
    return ts is not None and (since is None or ts >= since) and (until is None or ts < until)


def _call_report(rows) -> dict:
    """One route's numbers from its allowlisted call rows."""
    metas = [{"calls": 1, "timings": row["timings"]} for row in rows]
    sums = _llm_call_stats(metas) or {}
    both = [(row["timings"]["prompt_ms"], row["timings"]["predicted_ms"]) for row in rows
            if "prompt_ms" in row["timings"] and "predicted_ms" in row["timings"]]
    prompt_total = sum(p for p, _ in both)
    total = prompt_total + sum(d for _, d in both)
    share = prompt_total / total if 0 < total < math.inf else None   # overflow -> unobserved
    status = {"2xx": 0, "4xx": 0, "5xx": 0, "other": 0, "none": 0}
    for row in rows:
        code = row["status"]
        status["none" if code is None else f"{code // 100}xx"
               if f"{code // 100}xx" in status else "other"] += 1
    return {
        "calls": len(rows),
        "errors": {code: sum(row["error"] == code for row in rows) for code in (*ERRORS, "other")},
        "finish_reason": {code: sum(row["finish"] == code for row in rows) for code in (*FINISH, "none")},
        "status": status,
        "seconds": _quantiles([row["seconds"] for row in rows if row["seconds"] is not None]),
        "prompt_ms": _quantiles([row["timings"]["prompt_ms"] for row in rows if "prompt_ms" in row["timings"]]),
        "predicted_ms": _quantiles([row["timings"]["predicted_ms"] for row in rows
                                    if "predicted_ms" in row["timings"]]),
        "prompt_ms_sum": sums.get("prompt_ms"),
        "predicted_ms_sum": sums.get("predicted_ms"),
        "prompt_share": round(share, 3) if share is not None and math.isfinite(share) else None,
        "prompt_share_calls": len(both),
        "prompt_n": sums.get("prompt_n"),
        "cache_n": sums.get("cache_n"),
        "cache_hit_ratio": sums.get("cache_hit_ratio"),
    }


def _pass_report(blocks) -> dict:
    """One lane's repair numbers from its passes' llm_calls blocks."""
    sums = _llm_call_stats(blocks) or {}
    counts = {key: sums.get(key) for key in PASS_COUNTS}

    def ratio(numerator, denominator):
        n, d = counts[numerator], counts[denominator]
        return round(n / d, 3) if n is not None and d else None
    issues = sums.get("repair_issues")
    return {"passes": len(blocks), **counts,
            "repair_rate": ratio("repair_calls", "first_calls"),
            "repair_win_rate": ratio("repair_wins", "repair_calls"),
            "repair_issues": ({key: issues[key] for key in extract_quality._ISSUE_KEYS}
                              if isinstance(issues, dict) else None)}


def summarize(lines, *, since=None, until=None) -> dict:
    """Aggregate an iterable of raw log lines (bytes or str) into a content-free report."""
    records, stats = _records(lines)
    calls: dict[str, list] = {}
    passes: dict[str, list] = {}
    for record in records:
        if not _in_window(record, since, until):
            continue
        if record.get("event") == "local_llm_call":
            route = record.get("route")
            route = route if isinstance(route, str) and route in ROUTES else "other"
            timings = {key: value for key in TIMINGS
                       if (value := _number(record.get(key))) is not None}
            status = record.get("status")
            error = record.get("error")
            finish = record.get("finish_reason")
            calls.setdefault(route, []).append({
                "timings": timings,
                "seconds": _number(record.get("seconds")),
                "status": status if type(status) is int and 0 <= status < 1000 else None,
                "error": None if error is None else error if error in ERRORS else "other",
                "finish": finish if isinstance(finish, str) and finish in FINISH else "none"})
        elif "event" not in record and isinstance(record.get("llm_calls"), dict):
            lane = record.get("lane")
            name = f"lane{lane}" if type(lane) is int and lane in LANES else "other"
            block = record["llm_calls"]
            passes.setdefault(name, []).append(
                {key: block[key] for key in (*PASS_COUNTS, "repair_issues") if key in block})
    return {"input": dict(stats),
            "local_llm_call": {route: _call_report(rows) for route, rows in sorted(calls.items())},
            "extract_passes": {lane: _pass_report(blocks) for lane, blocks in sorted(passes.items())}}


def _bounded_lines(handle):
    """Yield lines of at most MAX_LINE_BYTES + 1 bytes; a longer line yields one
    over-long chunk (counted as oversized) and its rest is skipped, so a file
    without newlines never has to fit in memory."""
    while chunk := handle.readline(MAX_LINE_BYTES + 1):
        yield chunk
        if len(chunk) > MAX_LINE_BYTES and not chunk.endswith(b"\n"):
            while (rest := handle.readline(MAX_LINE_BYTES + 1)) and not rest.endswith(b"\n"):
                pass


def _iter_files(paths):
    for path in paths:
        with open(path, "rb") as handle:
            yield from _bounded_lines(handle)


def _table(report) -> str:
    def fmt(value):
        return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)
    out = [f"lines={report['input']['lines']} unreadable={report['input']['unreadable']} "
           f"oversized={report['input']['oversized']}",
           "route calls err length prompt_ms.p50 prompt_ms.p90 predicted_ms.p50 "
           "predicted_ms.p90 prompt_share cache_hit_ratio"]
    for route, r in report["local_llm_call"].items():
        out.append(" ".join(fmt(v) for v in (
            route, r["calls"], sum(r["errors"].values()), r["finish_reason"]["length"],
            r["prompt_ms"]["p50"], r["prompt_ms"]["p90"], r["predicted_ms"]["p50"],
            r["predicted_ms"]["p90"], r["prompt_share"], r["cache_hit_ratio"])))
    out.append("lane passes calls first_calls repair_calls repair_rate repair_win_rate")
    for lane, r in report["extract_passes"].items():
        out.append(" ".join(fmt(v) for v in (
            lane, r["passes"], r["calls"], r["first_calls"], r["repair_calls"],
            r["repair_rate"], r["repair_win_rate"])))
    return "\n".join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", nargs="+", help="log files to read (explicit; no default)")
    parser.add_argument("--since", type=float, help="epoch seconds, inclusive")
    parser.add_argument("--until", type=float, help="epoch seconds, exclusive")
    parser.add_argument("--json", action="store_true", help="one JSON object")
    args = parser.parse_args(argv)
    try:
        report = summarize(_iter_files(args.logs), since=args.since, until=args.until)
    except OSError as error:
        print(json.dumps({"error": "log_unreadable", "errno": error.errno}))
        return 2
    # allow_nan=False: --json is always strict JSON (every number above is finite or null)
    print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else _table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
