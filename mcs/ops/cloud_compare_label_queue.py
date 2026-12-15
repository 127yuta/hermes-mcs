#!/usr/bin/env python3
"""List cloud_compare_v1 records by local/cloud fact disagreement for human labeling.

Read-only: opens the ledger with a ``mode=ro`` URI, a short busy timeout and
a statement deadline, and reads only ``cloud_compare_v1`` artifacts in a
bounded window. Each listed row carries identifiers (artifact_id,
project_id, route) and counts only — no message text, names or unit keys.

Rows are ranked by ``mismatch = local_only + cloud_only`` (facts found by
only one side), larger first, ties by artifact_id. Rows still pending,
legacy (unversioned, no unit denominator), with an unmeasured side or with
inconsistent counts are only counted. A deadline or row-budget stop
reports the list as not obtained, never a partial list.

    python3 cloud_compare_label_queue.py [--db PATH] [--days 30] [--limit 50] [--json]
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

# flat-import bootstrap: put mcs/ root on sys.path, then _mcs_path
# registers every subdir holding .py files (any depth) as an import root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _mcs_path  # noqa: F401,E402

from mcs_util import HOME, loads_dict  # noqa: E402 — honours MCS_ROOT
import sql_deadline  # noqa: E402

DB = os.path.join(HOME, "data", "ledger.db")
READ_SECONDS = 10.0
READ_ROWS = 100_000
ROUTES = frozenset({"reextract", "patient_context"})
COUNTS = ("local_facts", "cloud_facts", "matched", "rejected", "held", "repairs")


def _count(value):
    return value if type(value) is int and 0 <= value <= 2**53 else None


def _route(meta):
    route = meta.get("route") if isinstance(meta, dict) else None
    return route if isinstance(route, str) and route in ROUTES else "other"


def _row(artifact_id, project_id, created_at, meta):
    """Project one artifact to identifiers and counts, or an exclusion code."""
    if not isinstance(meta, dict):
        return None, "invalid"
    if meta.get("uncompared") == "pending":
        return None, "pending"
    if meta.get("version") != 2:
        return None, "legacy"   # no unit denominator (cloud_cli._comparison_report)
    if meta.get("units") != 1:
        return None, "invalid"
    counts = {key: _count(meta.get(key)) for key in COUNTS}
    local, cloud, matched = counts["local_facts"], counts["cloud_facts"], counts["matched"]
    if local is None or cloud is None or matched is None:
        return None, "unmeasured"
    if matched > min(local, cloud):
        return None, "invalid"
    return {"artifact_id": artifact_id,
            "project_id": project_id if type(project_id) is int else None,
            "route": _route(meta),
            "created_at": int(created_at) if type(created_at) in (int, float) else None,
            **counts,
            "local_only": local - matched, "cloud_only": cloud - matched,
            "mismatch": local + cloud - 2 * matched}, None


def queue(db_path, *, days=30.0, limit=50, route=None, now=None,
          read_seconds=READ_SECONDS, read_rows=READ_ROWS) -> dict:
    """Return the ranked queue, or ``{"unknown": code}`` when it was not fully read."""
    now = time.time() if now is None else now
    excluded = {"pending": 0, "legacy": 0, "unmeasured": 0, "invalid": 0}
    rows = []
    deadline = time.monotonic() + read_seconds
    try:
        with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True,
                                     timeout=max(0.0, min(1.0, read_seconds)))) as db:
            sql_deadline.stop_at(db, deadline)
            cursor = db.execute(
                "SELECT artifact_id, project_id, created_at, meta FROM artifacts "
                "WHERE kind='cloud_compare_v1' AND created_at>=? ORDER BY artifact_id LIMIT ?",
                (now - days * 86400, read_rows + 1))
            for n, (artifact_id, project_id, created_at, meta) in enumerate(cursor, 1):
                if time.monotonic() >= deadline:
                    return {"unknown": "deadline"}
                if n > read_rows:
                    return {"unknown": "row_budget_exceeded"}
                meta = loads_dict(meta)
                if route is not None and _route(meta) != route:
                    continue
                row, reason = _row(artifact_id, project_id, created_at, meta)
                if reason is not None:
                    excluded[reason] += 1
                else:
                    rows.append(row)
    except sqlite3.Error as error:
        code = getattr(error, "sqlite_errorcode", None)
        return {"unknown": "deadline" if code == sqlite3.SQLITE_INTERRUPT else "ledger_unreadable"}
    rows.sort(key=lambda r: (-r["mismatch"], r["artifact_id"]))
    return {"window_days": days, "ranked": len(rows), "excluded": excluded,
            "rows": rows[:max(0, limit)]}


def _table(report) -> str:
    if "unknown" in report:
        return f"not obtained: {report['unknown']}"
    keys = ("artifact_id", "project_id", "route", "mismatch", "local_only", "cloud_only",
            "local_facts", "cloud_facts", "matched", "rejected", "held", "repairs")
    out = [f"ranked={report['ranked']} excluded=" + ",".join(
        f"{k}:{v}" for k, v in report["excluded"].items()), " ".join(keys)]
    out += [" ".join("-" if row[k] is None else str(row[k]) for k in keys) for row in report["rows"]]
    return "\n".join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=DB, help="ledger path (opened read-only)")
    parser.add_argument("--days", type=float, default=30.0, help="window in days (default 30)")
    parser.add_argument("--limit", type=int, default=50, help="rows to list (default 50)")
    parser.add_argument("--route", choices=sorted(ROUTES), help="only this route")
    parser.add_argument("--json", action="store_true", help="one JSON object")
    args = parser.parse_args(argv)
    report = queue(args.db, days=args.days, limit=args.limit, route=args.route)
    print(json.dumps(report, sort_keys=True) if args.json else _table(report))
    return 0 if "unknown" not in report else 2


if __name__ == "__main__":
    sys.exit(main())
