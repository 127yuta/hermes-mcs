#!/usr/bin/env python3
"""List cloud_compare_v1 records by local/cloud fact disagreement for human labeling.

PRIVATE OUTPUT: every listed row carries project_id, a per-patient
identifier. Treat the output as private data; never paste it into public
issues or shared logs.

Read-only: reuses cloud_cli's observation reader (``mode=ro``, query_only,
symlink/non-file refusal, deadline and row/byte budgets) and its
``_safe_log``/``_comparison_report`` projection and checks (version 2,
units 1, matched <= min(local, cloud)). Each row carries identifiers
(artifact_id, project_id, route) and counts only — no message text, names
or unit keys.

Rows are ranked by ``mismatch = local_only + cloud_only`` (facts found by
only one side), larger first, ties by artifact_id. Rows still pending,
legacy (no unit denominator), with an unmeasured side or with inconsistent
counts are only counted. A deadline or budget stop reports the list as not
obtained, never a partial list.

    python3 cloud_compare_label_queue.py [--root MCS_ROOT] [--days 30] [--limit 50] [--json]
"""
import argparse
import json
import math
import os
import sqlite3
import sys
import time

# flat-import bootstrap: put mcs/ root on sys.path, then _mcs_path
# registers every subdir holding .py files (any depth) as an import root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _mcs_path  # noqa: F401,E402

import cloud_cli  # noqa: E402
import cloud_policy as policy  # noqa: E402
from mcs_util import HOME, loads_dict  # noqa: E402 — honours MCS_ROOT

READ_SECONDS = 10.0
PRIVACY = ("Output contains project_id (a per-patient identifier): private data, "
           "never paste it into public issues or shared logs.")
_STOPS = {"read_deadline": "deadline", "row_budget_exceeded": "row_budget_exceeded"}


def _route(meta):
    route = meta.get("route") if isinstance(meta, dict) else None
    return route if route in policy.known_routes() else "other"


def _row(row, meta):
    """Project one artifact to identifiers and counts, or an exclusion code."""
    if not isinstance(meta, dict):
        return None, "invalid"
    if meta.get("uncompared") == "pending":
        return None, "pending"
    safe = cloud_cli._safe_log(row, meta)
    try:
        checked = cloud_cli._comparison_report([safe])
    except ValueError:      # matched > min(local, cloud), units != 1, bad validated_units
        return None, "invalid"
    if checked["legacy_records_without_unit_denominators"]:
        return None, "legacy"
    if not all(key in safe for key in ("local_facts", "cloud_facts", "matched")):
        return None, "unmeasured"
    local, cloud, matched = safe["local_facts"], safe["cloud_facts"], safe["matched"]
    return {"artifact_id": row["artifact_id"],
            "project_id": row["project_id"] if type(row["project_id"]) is int else None,
            "route": _route(meta),
            "created_at": int(row["created_at"]) if type(row["created_at"]) in (int, float) else None,
            "local_facts": local, "cloud_facts": cloud, "matched": matched,
            **{key: safe.get(key) for key in ("rejected", "held", "repairs")},
            "local_only": local - matched, "cloud_only": cloud - matched,
            "mismatch": local + cloud - 2 * matched}, None


def queue(root=None, *, days=30.0, limit=50, route=None, now=None,
          read_seconds=READ_SECONDS, read_rows=cloud_cli.READ_ROWS) -> dict:
    """Return the ranked queue, or ``{"unknown": code}`` when it was not fully read."""
    now = time.time() if now is None else now
    excluded = {"pending": 0, "legacy": 0, "unmeasured": 0, "invalid": 0}
    rows = []
    try:
        with cloud_cli._reader(root, seconds=read_seconds) as (db, deadline), \
                cloud_cli._reader_phase(db, rows=read_rows, size=cloud_cli.READ_BYTES,
                                        reason="row_budget_exceeded"):
            for row in db.execute(
                    "SELECT artifact_id, project_id, kind, model, created_at, meta FROM artifacts "
                    "WHERE kind='cloud_compare_v1' AND created_at>=? ORDER BY artifact_id",
                    (now - days * 86400,)):
                meta = loads_dict(row["meta"])
                if route is not None and _route(meta) != route:
                    continue
                found, reason = _row(row, meta)
                if reason is not None:
                    excluded[reason] += 1
                else:
                    rows.append(found)
            cloud_cli._check_reader(db, deadline)
    except cloud_cli._ReaderLimit as error:    # deadline or row/byte budget of this phase
        return {"unknown": _STOPS.get(str(error), "deadline")}
    except sqlite3.Error as error:
        return {"unknown": "deadline" if getattr(error, "sqlite_errorcode", None)
                == sqlite3.SQLITE_INTERRUPT else "ledger_unreadable"}
    except ValueError:                          # ledger_unavailable: missing, symlink, not a file
        return {"unknown": "ledger_unreadable"}
    rows.sort(key=lambda r: (-r["mismatch"], r["artifact_id"]))
    return {"window_days": days, "ranked": len(rows), "excluded": excluded,
            "rows": rows[:max(0, limit)]}


def _table(report) -> str:
    if "unknown" in report:
        return f"not obtained: {report['unknown']}"
    keys = ("artifact_id", "project_id", "route", "mismatch", "local_only", "cloud_only",
            "local_facts", "cloud_facts", "matched", "rejected", "held", "repairs")
    out = [f"# {PRIVACY}", f"ranked={report['ranked']} excluded=" + ",".join(
        f"{k}:{v}" for k, v in report["excluded"].items()), " ".join(keys)]
    out += [" ".join("-" if row[k] is None else str(row[k]) for k in keys) for row in report["rows"]]
    return "\n".join(out)


def _days(text):
    """A finite, positive window so the JSON report stays valid."""
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("days must be a finite positive number")
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], epilog=PRIVACY)
    parser.add_argument("--root", default=HOME,
                        help="MCS root holding data/ledger.db (opened read-only)")
    parser.add_argument("--days", type=_days, default=30.0, help="window in days (default 30)")
    parser.add_argument("--limit", type=int, default=50, help="rows to list (default 50)")
    parser.add_argument("--route", choices=sorted(policy.known_routes()), help="only this route")
    parser.add_argument("--json", action="store_true", help="one JSON object")
    args = parser.parse_args(argv)
    report = queue(args.root, days=args.days, limit=args.limit, route=args.route)
    print(json.dumps(report, sort_keys=True, allow_nan=False) if args.json else _table(report))
    return 0 if "unknown" not in report else 2


if __name__ == "__main__":
    sys.exit(main())
