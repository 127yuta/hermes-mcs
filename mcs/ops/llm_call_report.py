#!/usr/bin/env python3
"""Summarize local-LLM call and repair metrics from saved log files as numbers only.

Read-only: reads the given log files (``mcs.log`` copies) and never opens
the ledger, the local LLM or the network. Two record shapes are used:

- ``event=local_llm_call`` lines (``local_llm._record_wire_call``) are
  grouped by route: count, error and finish-reason codes, prompt_ms /
  predicted_ms / seconds quantiles, the prompt share of LLM time and the
  prefix-cache hit ratio (the shared ``_llm_call_stats`` sums).
  Records that carry the request shape add the length-stop and cap-hit
  rates, output-token quantiles, characters per prompt token, the format
  and output-cap histograms, the repetition of length stops and the slot
  length the server reported.
- extractor pass lines (a ``lane`` and an ``llm_calls`` block) are grouped
  by lane: first/repair call counts, repair rates and the fixed repair
  issue histogram, summed by the same ``_llm_call_stats``.

``health_block`` reads the newest ``mcs.log`` records (the live file, then
rotated copies, under a byte bound) into the health report's LLM block.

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
import time

# flat-import bootstrap: put mcs/ root on sys.path, then _mcs_path
# registers every subdir holding .py files (any depth) as an import root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _mcs_path  # noqa: F401,E402

from extract_llm_admission import _llm_call_stats  # noqa: E402
import extract_quality  # noqa: E402
import llm_activity  # noqa: E402
from local_llm import SLOT_CTX_TOKENS  # noqa: E402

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
FORMATS = ("schema", "object", "plain", "other")   # local_llm._request_shape codes
MAX_CAPS = 16   # distinct output caps kept per route; more fold into "other"

# Health block: the last day of call records, read newest first under a byte
# bound (rotation keeps 5 MiB copies and production writes 11-30 MB a day).
HEALTH_WINDOW_S = llm_activity.WINDOW
HEALTH_MAX_BYTES = 32 * 1024 * 1024
LOG_NAME = "mcs.log"            # run_log.LOG
LOG_BACKUPS = "mcs-log-backups"  # run_log.BACKUPS
LOG_STATE = ".mcs-log-state.json"  # run_log.STATE
MAX_STATE_BYTES = 262144        # run_log.MAX_STATE
CALL_MARK = b'"local_llm_call"'   # the event value; JSON parsing still decides
# Length-stop share of calls per route measured 2026-12-09..12-17 before the
# transport fixes (mixed output caps). A route warns when its last-day share
# exceeds max(2 x baseline, baseline + 2 points) over at least LENGTH_MIN_CALLS
# calls. Re-base on the first 7 days after the fixes; a warning never changes
# the health verdict.
LENGTH_BASELINE = {
    "extract": 0.013, "extract.repair": 0.009, "ocr": 0.007,
    "patient_context.scan": 0.092, "patient_context.summary": 0.0,
    "semantic.facts": 0.002, "semantic.summary": 0.098}
LENGTH_MIN_CALLS = 50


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


def _ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def _shape_report(rows) -> dict:
    """Length, cap, output, format and repetition numbers of one route's rows."""
    finished = [row for row in rows if row["finish"] != "none"]
    capped = [row for row in rows if row["cap"] is not None and "predicted_n" in row["timings"]]
    sized = [row for row in rows if row["prompt_chars"] is not None
             and "prompt_n" in row["timings"] and "cache_n" in row["timings"]]
    tokens = sum(row["timings"]["prompt_n"] + row["timings"]["cache_n"] for row in sized)
    chars = sum(row["prompt_chars"] for row in sized)
    caps: dict[str, int] = {}
    for row in rows:
        if row["cap"] is not None:
            key = str(row["cap"]) if str(row["cap"]) in caps or len(caps) < MAX_CAPS else "other"
            caps[key] = caps.get(key, 0) + 1
    return {
        "length_rate": _ratio(sum(row["finish"] == "length" for row in rows), len(rows)),
        "length_share_of_finished": _ratio(sum(row["finish"] == "length" for row in finished),
                                           len(finished)),
        "cap_hit_rate": _ratio(sum(row["timings"]["predicted_n"] >= row["cap"] for row in capped),
                               len(capped)),
        "cap_hit_calls": len(capped),
        "predicted_n": _quantiles([row["timings"]["predicted_n"] for row in rows
                                   if "predicted_n" in row["timings"]]),
        "chars_per_token": round(chars / tokens, 3) if tokens and math.isfinite(chars / tokens) else None,
        "chars_per_token_calls": len(sized),
        "formats": {code: sum(row["fmt"] == code for row in rows) for code in (*FORMATS, "none")},
        "caps": caps,
        "repeat_ratio": _quantiles([row["repeat"] for row in rows if row["repeat"] is not None]),
    }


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
        **_shape_report(rows),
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


def _count_value(value, low=0):
    """An int count of at least *low* (never bool), else None."""
    return value if type(value) is int and low <= value <= sys.maxsize else None


def summarize(lines, *, since=None, until=None) -> dict:
    """Aggregate an iterable of raw log lines (bytes or str) into a content-free report."""
    records, stats = _records(lines)
    activity = llm_activity.empty()
    calls: dict[str, list] = {}
    passes: dict[str, list] = {}
    slot_ctx: dict[int, int] = {}
    slot_ctx_last = None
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
            llm_activity.record(activity, llm_activity.local_outcome(status, error), _number(record.get("ts")))
            finish = record.get("finish_reason")
            fmt = record.get("fmt")
            repeat = _number(record.get("repeat_ratio"))
            calls.setdefault(route, []).append({
                "timings": timings,
                "seconds": _number(record.get("seconds")),
                "status": status if type(status) is int and 0 <= status < 1000 else None,
                "error": None if error is None else error if error in ERRORS else "other",
                "finish": finish if isinstance(finish, str) and finish in FINISH else "none",
                "cap": _count_value(record.get("cap"), 1),
                "fmt": fmt if isinstance(fmt, str) and fmt in FORMATS else "none",
                "prompt_chars": _count_value(record.get("prompt_chars")),
                "repeat": repeat if repeat is not None and repeat <= 1 else None})
            ctx = _count_value(record.get("slot_ctx"), 1)
            if ctx is not None and (ctx in slot_ctx or len(slot_ctx) < MAX_CAPS):
                slot_ctx[ctx] = slot_ctx.get(ctx, 0) + 1
                ts = _number(record.get("ts"))
                if ts is not None and (slot_ctx_last is None or ts >= slot_ctx_last[0]):
                    slot_ctx_last = (ts, ctx)
        elif "event" not in record and isinstance(record.get("llm_calls"), dict):
            lane = record.get("lane")
            name = f"lane{lane}" if type(lane) is int and lane in LANES else "other"
            block = record["llm_calls"]
            passes.setdefault(name, []).append(
                {key: block[key] for key in (*PASS_COUNTS, "repair_issues") if key in block})
    return {"input": dict(stats), "activity": activity,
            "local_llm_call": {route: _call_report(rows) for route, rows in sorted(calls.items())},
            "extract_passes": {lane: _pass_report(blocks) for lane, blocks in sorted(passes.items())},
            "slot_ctx": {"last": slot_ctx_last[1] if slot_ctx_last else None,
                         "values": {str(k): v for k, v in sorted(slot_ctx.items())}}}


def _bounded_lines(handle, *, remaining=None, discard=False, deadline=None):
    """Yield each line's first bounded chunk, skipping any continuation and a partial first line."""
    while remaining is None or remaining > 0:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError
        limit = MAX_LINE_BYTES + 1
        chunk = handle.readline(limit if remaining is None else min(remaining, limit))
        if not chunk:
            return
        if remaining is not None:
            remaining -= len(chunk)
        if not discard:
            yield chunk
        discard = not chunk.endswith(b"\n")


def _iter_files(paths):
    for path in paths:
        with open(path, "rb") as handle:
            yield from _bounded_lines(handle)


def _non_archive_backups(data_dir: str) -> set[str]:
    """Backup names that are legacy import snapshots or append stages, not rotated copies.

    ``run_log.migrate()`` keeps each imported legacy log's recovery copy inside
    ``mcs-log-backups/`` after appending its bytes to ``mcs.log``, and in-flight
    appends stage there too. Reading those files alongside ``mcs.log`` would
    count the same records twice; rotation archives are never named as ``backup``
    or ``stage`` in ``.mcs-log-state.json``."""
    excluded: set[str] = set()
    for state_path in (os.path.join(data_dir, LOG_BACKUPS, LOG_STATE),
                       os.path.join(data_dir, LOG_STATE)):
        try:
            fd = os.open(state_path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            with os.fdopen(fd, "rb") as handle:
                raw = handle.read(MAX_STATE_BYTES + 1)
        except OSError:
            continue
        if len(raw) > MAX_STATE_BYTES:
            continue
        try:
            state = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            continue
        if not isinstance(state, dict):
            continue
        sources = state.get("sources")
        if isinstance(sources, dict):
            for record in sources.values():
                if isinstance(record, dict) and isinstance(record.get("backup"), str):
                    excluded.add(record["backup"])
        pending = state.get("pending")
        if isinstance(pending, dict):
            if isinstance(pending.get("stage"), str):
                excluded.add(pending["stage"])
            next_source = pending.get("next_source")
            if isinstance(next_source, dict) and isinstance(next_source.get("backup"), str):
                excluded.add(next_source["backup"])
    return excluded


def recent_call_lines(data_dir: str, since: float, *, max_bytes: int = HEALTH_MAX_BYTES,
                      deadline: float | None = None):
    """Call-record lines of ``mcs.log`` and its rotated copies changed since *since*.

    Newest first: the live log, then copies by modification time, each read
    from its tail so the byte bound keeps the newest records. Lines that are
    not call records are skipped unparsed. A file is read once by its identity
    (rotation renames the live log into the copies, so a rotation between the
    listing and the read cannot count one file twice); two records with the
    same bytes are both kept. Legacy import snapshots and append staging files
    referenced by ``.mcs-log-state.json`` are excluded so imported records are
    not counted alongside ``mcs.log``. Returns ``(lines, info)``; ``info["complete"]``
    is False when the bound or the deadline left older in-window bytes unread,
    and ``info["log"]`` is ``"missing"`` without a live log."""
    info = {"bytes_read": 0, "files": 0, "complete": True, "log": "present"}
    live = os.path.join(data_dir, LOG_NAME)
    paths = [live]
    backups = os.path.join(data_dir, LOG_BACKUPS)
    excluded = _non_archive_backups(data_dir)
    try:
        with os.scandir(backups) as scan:
            entries = list(scan)
    except (FileNotFoundError, NotADirectoryError):
        entries = []
    copies = []
    for entry in entries:
        try:
            if (entry.name.endswith(".bin") and entry.name not in excluded
                    and entry.is_file(follow_symlinks=False)):
                mtime = entry.stat(follow_symlinks=False).st_mtime
                if mtime >= since:
                    copies.append((mtime, entry.path))
        except OSError:
            continue
    paths += [path for _mtime, path in sorted(copies, reverse=True)]
    seen = set()   # (st_dev, st_ino) of the files already read
    lines = []
    for path in paths:
        if deadline is not None and time.monotonic() >= deadline:
            info["complete"] = False
            break
        left = max_bytes - info["bytes_read"]
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            if path == live:
                info["log"] = "missing"
            continue
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if (st.st_dev, st.st_ino) in seen:
                continue
            seen.add((st.st_dev, st.st_ino))
            size = st.st_size
            offset = max(0, size - left)
            discard = False
            if offset:
                info["complete"] = False
                # Probe the separator just before the window. An aligned first record is complete.
                handle.seek(offset - 1)
                discard = handle.read(1) != b"\n"
            info["files"] += 1
            try:
                # An active log may grow while it is read. Stop at the size we observed.
                for line in _bounded_lines(handle, remaining=size - offset, discard=discard, deadline=deadline):
                    if CALL_MARK in line:
                        lines.append(line.rstrip(b"\r\n"))
            except TimeoutError:
                info["complete"] = False
                break
            finally:
                info["bytes_read"] += handle.tell() - offset
        if info["bytes_read"] >= max_bytes:
            if path != paths[-1]:
                info["complete"] = False
            break
    return lines, info


def health_block(data_dir: str, now: float, *, deadline: float | None = None) -> dict:
    """The health report's ``llm_calls_24h`` block: per-route call and
    length-stop counts of the last day, the routes whose length-stop share is
    high against LENGTH_BASELINE, and whether the slot length the server
    reported differs from local_llm.SLOT_CTX_TOKENS. Numbers and fixed route
    names only; a warning here never changes the health verdict."""
    since = now - HEALTH_WINDOW_S
    block = {"window_s": HEALTH_WINDOW_S, "counted_at": now, "status": "unknown",
             "bytes_read": 0, "routes": {}, "length_rate_high": [],
             "slot_ctx": None, "slot_ctx_expected": SLOT_CTX_TOKENS, "slot_ctx_mismatch": None}
    try:
        lines, info = recent_call_lines(data_dir, since, deadline=deadline)
    except OSError:
        block["reason"] = "log_unreadable"
        return block
    block["bytes_read"] = info["bytes_read"]
    if info["log"] == "missing":
        block["reason"] = "log_missing"
        return block
    report = summarize(lines, since=since, until=now + 1)
    block["activity"] = report["activity"]
    for route, numbers in report["local_llm_call"].items():
        calls = numbers["calls"]
        length = numbers["finish_reason"]["length"]
        base = LENGTH_BASELINE.get(route)
        entry = {"calls": calls, "length": length, "length_rate": numbers["length_rate"]}
        if base is not None:
            entry["threshold"] = round(max(2 * base, base + 0.02), 4)
            if calls >= LENGTH_MIN_CALLS and length / calls > entry["threshold"]:
                block["length_rate_high"].append(route)
        block["routes"][route] = entry
    ctx = report["slot_ctx"]["last"]
    block["slot_ctx"] = ctx
    block["slot_ctx_mismatch"] = None if ctx is None else ctx != SLOT_CTX_TOKENS
    block["status"] = "recorded" if info["complete"] else "partial"
    return block


def _table(report) -> str:
    def fmt(value):
        return "-" if value is None else f"{value:.3f}" if isinstance(value, float) else str(value)
    out = [f"lines={report['input']['lines']} unreadable={report['input']['unreadable']} "
           f"oversized={report['input']['oversized']}",
           "route calls err length length_rate cap_hit_rate predicted_n.p90 prompt_ms.p50 "
           "prompt_ms.p90 predicted_ms.p50 predicted_ms.p90 prompt_share cache_hit_ratio "
           "chars_per_token"]
    for route, r in report["local_llm_call"].items():
        out.append(" ".join(fmt(v) for v in (
            route, r["calls"], sum(r["errors"].values()), r["finish_reason"]["length"],
            r["length_rate"], r["cap_hit_rate"], r["predicted_n"]["p90"],
            r["prompt_ms"]["p50"], r["prompt_ms"]["p90"], r["predicted_ms"]["p50"],
            r["predicted_ms"]["p90"], r["prompt_share"], r["cache_hit_ratio"],
            r["chars_per_token"])))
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
