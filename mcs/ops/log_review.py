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
    def nothing(state):
        if checkpoint is None or checkpoint[0] == 0:
            return {"ok": True, "records": 0, "state": state}
        return {"ok": False, "records": 0, "state": state, "problem": "records_missing"}

    path = homecare_store.default_path(root) if ledger is None else Path(ledger)
    if not path.exists():
        if ledger is not None:
            return {"ok": False, "records": 0, "problem": "ledger_not_found"}
        return nothing("no_homecare_ledger")
    db = homecare_store.connect_readonly(path)
    try:
        db.execute("BEGIN")  # one snapshot for the schema and both tables while the resident keeps writing
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='output_event_chain'").fetchone():
            if db.execute("SELECT 1 FROM schema_migrations WHERE module='core' AND number=56").fetchone():
                return {"ok": False, "records": 0, "problem": "chain_table_missing"}
            return nothing("not_migrated")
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
        return found
    problem = found.get("checkpoint")
    return {**found, "problem": "chain_broken" if problem is None else
            "checkpoint_changed" if problem == "changed" else problem}


def _checked(verify, baseline, restart):
    """One log's part of the record: what was found, and the ``baseline`` the next review compares with."""
    def run(against):
        try:
            found = verify(None if against is None else (against["records"], against["head"]))
        except (OSError, ValueError, sqlite3.Error, access_log.AccessLogError) as error:
            code = str(error) if isinstance(error, access_log.AccessLogError) else safe_error_code(error)
            return {"ok": False, "records": 0, "problem": code}
        if found["ok"] and against is not None and found.get("unchained", 0) > against.get("unchained", 0):
            return {**found, "ok": False, "problem": "unchained_increased"}
        return found

    found, entry = run(baseline), {"compared": baseline is not None}
    if not found["ok"] and restart and baseline is not None:
        again = run(None)
        if again["ok"]:
            entry = {"compared": False, "restarted": {"problem": found["problem"], "baseline": baseline}}
            found = again
    entry.update({key: found[key] for key in ("ok", "records", "head", "unchained", "state", "problem",
                                              "output_id", "broken_at") if found.get(key) is not None})
    if found["ok"]:
        baseline = {"records": found["records"], "head": found.get("head", access_log.GENESIS),
                    "unchained": found.get("unchained", 0)}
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

    def outputs(checkpoint):
        return verify_outputs(data_dir.parent, checkpoint=checkpoint, ledger=req.get("homecare_db"))

    verifiers = {"access_log": lambda checkpoint: _access(data_dir, checkpoint), "output_log": outputs}
    logs = {name: _checked(verify, last.get(name, {}).get("baseline"), name in req["restart"])
            for name, verify in verifiers.items()}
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
