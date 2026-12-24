"""Record that a person reviewed the access and output logs, and check both against the last recorded review.

The review is the human-confirmed ``ops.log_review`` command; its receipt is the record. The counts and heads
in it are read here, never taken from the request. A log that fails the check is recorded as failed and keeps
its last good value, so later reviews keep failing until someone names it in ``restart`` and says why.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3

import access_log
import homecare_output_chain
import homecare_store
from mcs_util import safe_error_code
from site_time import JST

CMD = "ops.log_review"
LOGS = ("access_log", "output_log")
MAX_DAYS = 400
_SHOWN = ("command_id", "outcome", "error", "actor", "reason", "days", "reviewed_at", "ok", "logs")


def verify_outputs(root, *, checkpoint=None, ledger=None):
    """The home-care output records, read only. A site without the ledger or the chain yet has nothing to check.

    ``ledger`` is the file the care board was started with (``--homecare-db``); a named file that is missing fails."""
    return _verify_ledger(homecare_store.default_path(root) if ledger is None else Path(ledger),
                          checkpoint, named=ledger is not None)


def _verify_ledger(path, checkpoint, *, named):
    def nothing(state, **counts):
        if checkpoint is None or checkpoint[0] == 0:
            return {"ok": True, "records": 0, "state": state, **counts}
        return {"ok": False, "records": 0, "state": state, "problem": "records_missing", **counts}

    if not path.exists():
        if named:
            return {"ok": False, "records": 0, "problem": "ledger_not_found"}
        return nothing("no_homecare_ledger")
    db = homecare_store.connect_readonly(path)
    try:
        db.execute("BEGIN")  # one snapshot for the schema and both tables while the resident keeps writing
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "output_event_chain" not in tables:
            if db.execute("SELECT 1 FROM schema_migrations WHERE module='core' AND number=56").fetchone():
                return {"ok": False, "records": 0, "problem": "chain_table_missing"}
            # Counted before the update too, so the first review after it does not take them for new ones.
            return nothing("not_migrated", unchained=db.execute(
                "SELECT COUNT(*) FROM output_events").fetchone()[0] if "output_events" in tables else 0)
        return homecare_output_chain.verify(db, checkpoint=checkpoint)
    finally:
        db.close()


def _text(value, limit) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value == value.strip() and "\x00" not in value


def validate_operation(req, common) -> str | None:
    """Operation rules for ops.log_review after the shared human-confirmed envelope."""
    if req.get("project_id") is not None:
        return "bad_project_id"
    if req.keys() - (set(common) | {"reason", "days", "restart", "homecare_db"}):
        return "unknown_field"
    if not _text(req.get("actor"), 120):
        return "bad_actor"
    if not _text(req.get("reason"), 500):
        return "bad_reason"
    if type(req.get("days")) is not int or not 1 <= req["days"] <= MAX_DAYS:
        return "bad_days"
    restart = req.get("restart")
    if (not isinstance(restart, list) or any(not isinstance(name, str) or name not in LOGS for name in restart)
            or restart != sorted(set(restart))):
        return "bad_restart"
    ledger = req.get("homecare_db")
    if ledger is not None and not (_text(ledger, 1024) and os.path.isabs(ledger)):
        return "bad_homecare_db"
    return None


def _access(data_dir, checkpoint):
    found = access_log.verify(data_dir, checkpoint=checkpoint)
    if found["ok"]:
        # A board started with another --access-log-dir leaves nothing here: say so, never a plain zero.
        return found if found["files"] else {**found, "state": "no_access_log"}
    problem = found.get("checkpoint")
    return {**found, "problem": "chain_broken" if problem is None else
            "checkpoint_changed" if problem == "changed" else problem}


def _checked(verify, baseline, restart, **place):
    """One log's part of the record: what was found, and the ``baseline`` the next review compares with.

    ``place`` names the file a log can be read from elsewhere; another file is not the same log."""
    def run(against):
        try:
            found = verify(None if against is None else (against["records"], against["head"]))
        except (OSError, ValueError, sqlite3.Error, access_log.AccessLogError) as error:
            code = str(error) if isinstance(error, access_log.AccessLogError) else safe_error_code(error)
            found = {"ok": False, "records": 0, "problem": code}
        if against is None or found.get("problem") == "ledger_not_found":
            return found
        if found["ok"] and found.get("unchained", 0) != against["unchained"]:  # append-only: neither more nor fewer
            found = {**found, "ok": False, "problem": "unchained_changed"}
        if any(against.get(key) != value for key, value in place.items()):
            # A moved ledger must still show what no longer matches in it.
            return {**found, "ok": False, "problem": "ledger_changed", "content_problem": found.get("problem")}
        return found

    found, entry = run(baseline), {"compared": baseline is not None, **place}
    if not found["ok"] and restart and baseline is not None:
        why = {key: found[key] for key in ("problem", "content_problem") if found.get(key) is not None}
        found = run(None)
        entry = {"compared": False, **place,
                 "restarted" if found["ok"] else "restart_failed": {**why, "baseline": baseline}}
    entry.update({key: found[key] for key in ("ok", "records", "head", "unchained", "state", "problem",
                                              "content_problem", "output_id", "broken_at") if found.get(key) is not None})
    if found["ok"]:
        baseline = {"records": found["records"], "head": found.get("head", access_log.GENESIS),
                    "unchained": found.get("unchained", 0), **place}
    entry["baseline"] = baseline
    return entry


def apply_tx(db, req, now) -> tuple[str | None, dict]:
    """Check both logs beside the ledger's own install and return the record for this command's receipt."""
    from mcs_requests import newest_applied_receipt
    main = db.execute("PRAGMA database_list").fetchone()[2]
    if not main:
        return "ledger_unavailable", {}
    data_dir = Path(main).parent
    last = (newest_applied_receipt(db, CMD) or {}).get("logs", {})
    baselines = {name: last.get(name, {}).get("baseline") for name in LOGS}
    named = req.get("homecare_db")
    # Beside the ledger itself, so a linked data directory is not mistaken for a site without one.
    path = Path(named) if named else data_dir / homecare_store.default_path("").name
    logs = {"access_log": _checked(lambda checkpoint: _access(data_dir, checkpoint),
                                   baselines["access_log"], "access_log" in req["restart"]),
            "output_log": _checked(lambda checkpoint: _verify_ledger(path, checkpoint, named=bool(named)),
                                   baselines["output_log"], "output_log" in req["restart"],
                                   ledger=os.path.realpath(path))}
    return None, {"cmd": CMD, "reason": req["reason"], "days": req["days"],
                  "reviewed_at": datetime.fromtimestamp(now, JST).isoformat(timespec="seconds"),
                  "ok": all(entry["ok"] for entry in logs.values()), "logs": logs}


def shown(receipt) -> dict:
    """The part of a stored review a person reads."""
    return {key: receipt[key] for key in _SHOWN if key in receipt}


def history(db, limit) -> list[dict]:
    """The newest recorded reviews first, in commit order (never the wall clock)."""
    rows = db.execute("SELECT receipt_json FROM command_receipts WHERE outcome='applied' "
                      "AND json_extract(receipt_json,'$.cmd')=? ORDER BY rowid DESC LIMIT ?", (CMD, limit))
    return [shown(json.loads(row[0])) for row in rows]
