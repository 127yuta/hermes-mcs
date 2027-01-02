"""Bounded, human-confirmed CCO operations for the MCS ledger.

The command envelope and receipt transaction live in :mod:`mcs_requests`.
This module owns only the ``ops.*`` payload rules and their SQL mutations so
the operation path can share the existing inbox and command receipt table.
The ``apply_tx`` entry point never commits; its caller already owns the
receipt transaction.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import time

import update_developers
from homecare_staff_login import staff_login
from mcs_util import canonical, payload_hash, positive, strict_json, valid_hash, valid_text, valid_uuid
from update_policy import RELEASE_TAG_RE, update_mode
from operation_contract import (ROUND_CONFIRMATION_STATES, bounded_integer, bounded_retry_update,
                                parse_retry_object, read_retry_payload,
                                retire_fresh_input_sql, retire_progress_sql, retry_error, retry_job_row,
                                valid_semantic_targets)
from mcs_queries import SEMANTIC_CONTROL_KIND as _CONTROL_ARTIFACT
from safe_io import fsync_dir, fdopen_owned
from stats_math import finite_number


_SEMANTIC_JOB = "semantic"
_HISTORY_JOB = "history"
_ADOPTION_ARTIFACT = "semantic_adoption"


def _history_payload(raw) -> dict | None:
    try:
        payload = json.loads(raw or "{}")
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    if type(payload.get("since")) is not int or payload["since"] < 0:
        return None
    if type(payload.get("page", 1)) is not int or payload.get("page", 1) < 1:
        return None
    pages = payload.get("pages", 10)
    if not bounded_integer(pages, 1, 40):
        return None
    if "trickle" in payload and type(payload["trickle"]) is not bool:
        return None
    try:
        canonical(payload).decode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return None
    return payload


def _project_exists(db, project_id: int) -> bool:
    return db.execute(
        "SELECT 1 FROM patients WHERE project_id=? LIMIT 1",
        (project_id,)).fetchone() is not None


def _apply_scan_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    project_id = req["project_id"]
    if not _project_exists(db, project_id):
        return "project_not_found", {}
    days = req.get("days", 14)
    pages = req.get("pages", 10)
    since = int(now - days * 86400)

    floor_row = db.execute(
        "SELECT history_floor FROM patients WHERE project_id=?",
        (project_id,)).fetchone()
    floor = floor_row["history_floor"] if floor_row else 0
    if floor is None:
        floor = 0
    if not finite_number(floor) or floor < 0 and floor != -1:
        return "invalid_history_floor", {}
    existing = db.execute(
        "SELECT job_id,state,attempts,payload,reason_code FROM fetch_jobs "
        "WHERE kind=? AND project_id=? AND message_id=0 "
        "ORDER BY job_id DESC LIMIT 1", (_HISTORY_JOB, project_id)
    ).fetchone()
    payload = _history_payload(existing["payload"]) if existing is not None else None
    import initial_import_state
    try:
        restart_payload = initial_import_state.failed_history_restart(db, project_id, existing)
    except ValueError:
        return "invalid_history_payload", {}
    restart = restart_payload is not None
    # Old complete cohorts can retain a floor while their proof is rechecked.
    if floor and floor <= since and not restart:
        return "already_floored", {}
    if existing is None:
        payload = {"since": since, "page": 1, "pages": pages,
                   "trickle": False}
        cur = db.execute(
            "INSERT INTO fetch_jobs(kind,project_id,message_id,parent_id,"
            "payload,state,next_try,created_at,updated_at) "
            "VALUES(?,?,0,NULL,?,'pending',?,?,?)",
            (_HISTORY_JOB, project_id, canonical(payload).decode("utf-8"), now, now, now))
        return None, {"job_id": cur.lastrowid, "since": since, "page": 1}

    if payload is None:
        return "invalid_history_payload", {}
    if restart:
        restart_payload["pages"] = max(pages, restart_payload.get("pages", 10))
        initial_import_state.restart_history_tx(db, project_id, existing["job_id"], restart_payload, now)
        return None, {"job_id": existing["job_id"], "since": 0, "page": 1}
    payload["since"] = min(since, payload["since"])
    payload["page"] = max(1, payload.get("page", 1))
    payload["pages"] = max(pages, payload.get("pages", 10))
    # An explicit CCO scan is a foreground walk, even when a prior trickle
    # reservation owns the same row.  Preserve the cursor and attempts.
    payload["trickle"] = False
    db.execute(
        "UPDATE fetch_jobs SET state='pending',payload=?,next_try=?,"
        "updated_at=? WHERE job_id=?",
        (canonical(payload).decode("utf-8"), now, now, existing["job_id"]))
    return None, {"job_id": existing["job_id"], "since": payload["since"],
                  "page": payload["page"]}


def _confirmed_semantic_job(db, req):
    """Match the exact job and the confirmed input before either kind of mutation."""
    row, error = retry_job_row(db, req["project_id"], req["job_id"])
    if error:
        return None, None, error
    payload = parse_retry_object(read_retry_payload(db, row))
    if payload is None:
        return row, None, "invalid_payload"
    try:
        current_hash = payload_hash(payload)
    except (TypeError, ValueError, RecursionError):
        return row, None, "invalid_payload"
    if current_hash != req["expected_payload_hash"]:
        return row, None, "payload_changed"
    return row, payload, None


def _apply_retry_tx(db, req: dict, now: float, cfg=None) -> tuple[str | None, dict]:
    row, payload, error = _confirmed_semantic_job(db, req)
    if error:
        return error, {"job_id": row["job_id"]} if row is not None else {}
    if "diagnosis_hash" in req:
        from job_diagnostics import diagnose_job
        from mcs_config import validate_config
        if not isinstance(cfg, dict) or validate_config(cfg)[0]:
            return "config_invalid", {"job_id": row["job_id"]}
        report = diagnose_job(db, cfg, req["job_id"], now=now)
        if report["diagnosis_hash"] != req["diagnosis_hash"]:
            return "diagnosis_changed", {"job_id": row["job_id"]}
        if report["blockers"]:
            return "retry_blocked", {"job_id": row["job_id"], "blockers": report["blockers"]}
        if report["remediation_code"] != req["remediation"]:
            return "remediation_mismatch", {"job_id": row["job_id"]}
    additional = req.get("additional_attempts")
    error = retry_error(row, payload, additional)
    if error:
        return error, {"job_id": row["job_id"],
                       "attempts": row["attempts"]}
    from semantic_runtime import attempt_limit
    old_limit = attempt_limit(payload)
    # Keep the accumulated attempt/generation/source fields intact while
    # invalidating a worker that captured the pre-retry payload.
    updated_payload = bounded_retry_update(db, payload, req["command_id"], additional, row["attempts"])
    if updated_payload is None:
        return "invalid_payload", {"job_id": row["job_id"]}
    extra = {"job_id": row["job_id"], "attempts": row["attempts"]}
    if "reason" in req:
        extra["reason"] = req["reason"]
    if "diagnosis_hash" in req:
        extra.update(diagnosis_hash=req["diagnosis_hash"], remediation=req["remediation"])
    if additional is not None:
        extra.update({
            "old_attempt_limit": old_limit,
            "new_attempt_limit": row["attempts"] + additional,
            "additional_attempts": additional,
        })
    rowid_alias = row['retry_rowid_alias']
    changes_before = db.total_changes
    cur = db.execute(
        "UPDATE main.fetch_jobs SET state='pending',payload=?,next_try=0,updated_at=? "
        f'WHERE "{rowid_alias}"=? AND job_id=? COLLATE BINARY AND kind=? AND project_id=? '
        "AND state IN ('failed','pending')",
        (updated_payload, now, row['retry_rowid'], row["job_id"], _SEMANTIC_JOB,
         req["project_id"]),
    )
    if cur.rowcount != 1 or db.total_changes != changes_before + 1 or db.execute(
            f'SELECT 1 FROM main.fetch_jobs WHERE "{rowid_alias}"=? '
            "AND job_id=? COLLATE BINARY AND kind=? AND project_id=? "
            "AND state='pending' AND attempts=? AND next_try=0 AND payload=? COLLATE BINARY",
            (row['retry_rowid'], row['job_id'], _SEMANTIC_JOB, req['project_id'],
             row['attempts'], updated_payload)).fetchone() is None:
        raise sqlite3.DatabaseError('retry_job_write_unverified')
    return None, extra


def _apply_semantic_retire_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    row, payload, error = _confirmed_semantic_job(db, req)
    if error:
        return error, {"job_id": row["job_id"]} if row is not None else {}
    if row["state"] != "pending":
        return "retire_not_pending", {"job_id": row["job_id"]}
    if row["attempts"] != 0:
        return "retire_attempted", {"job_id": row["job_id"]}
    # "Never run" is attempts=0 plus no semantic output for the root or any target
    # (checked below). updated_at is not used: defers and replay adoption touch it
    # without running the job. A reseed keeps the earlier targets, so output an
    # earlier run left still blocks the retirement, and the thread input it
    # merged in must be as old as the job (retire_fresh_input_sql).
    if (not finite_number(row["created_at"]) or row["created_at"] < 0
            or now - row["created_at"] < req["min_age_days"] * 86400):
        return "retire_age_unverified", {"job_id": row["job_id"]}
    targets = payload.get("targets")
    if not valid_semantic_targets(targets) or not valid_semantic_targets([row["message_id"]]):
        return "invalid_payload", {"job_id": row["job_id"]}
    progress, kinds = retire_progress_sql()
    # Use the already verified targets. A legacy JSON object may contain
    # repeated keys, and SQLite and Python need not pick the same occurrence.
    # input_changed_at is carried from the same parsed object for the same reason.
    checked = canonical({"targets": targets, **{key: payload[key] for key in ("input_changed_at",)
                                                 if key in payload}}).decode("utf-8")
    if db.execute(
            "WITH job(project_id,message_id,payload) AS (VALUES(?,?,?)) "
            f"SELECT 1 FROM job WHERE EXISTS ({progress})",
            (req["project_id"], row["message_id"], checked, *kinds)).fetchone() is not None:
        return "retire_progress_unverified", {"job_id": row["job_id"]}
    fresh, fresh_params = retire_fresh_input_sql(now - req["min_age_days"] * 86400)
    if db.execute(
            "WITH job(project_id,message_id,payload) AS (VALUES(?,?,?)) "
            f"SELECT 1 FROM job WHERE EXISTS ({fresh})",
            (req["project_id"], row["message_id"], checked, *fresh_params)).fetchone() is not None:
        return "retire_age_unverified", {"job_id": row["job_id"]}
    rowid_alias = row['retry_rowid_alias']
    changes_before = db.total_changes
    cur = db.execute(
        "UPDATE main.fetch_jobs SET state='failed',reason_code='semantic_retired',next_try=0,updated_at=? "
        f'WHERE "{rowid_alias}"=? AND job_id=? COLLATE BINARY AND kind=? AND project_id=? '
        "AND state='pending' AND attempts=0",
        (now, row['retry_rowid'], row["job_id"], _SEMANTIC_JOB, req["project_id"]),
    )
    if cur.rowcount != 1 or db.total_changes != changes_before + 1 or db.execute(
            f'SELECT 1 FROM main.fetch_jobs WHERE "{rowid_alias}"=? '
            "AND job_id=? COLLATE BINARY AND kind=? AND project_id=? "
            "AND state='failed' AND attempts=0 AND reason_code='semantic_retired' AND next_try=0",
            (row['retry_rowid'], row['job_id'], _SEMANTIC_JOB, req['project_id'])).fetchone() is None:
        raise sqlite3.DatabaseError('semantic_retire_write_unverified')
    return None, {"job_id": row["job_id"], "retired": True, "min_age_days": req["min_age_days"]}


def _apply_control_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    project_id = req["project_id"]
    if not _project_exists(db, project_id):
        return "project_not_found", {}
    content = "paused" if req["cmd"] == "ops.pause" else "running"
    rows = db.execute(
        "SELECT job_id,payload FROM fetch_jobs WHERE kind=? "
        "AND project_id=? AND state='pending' ORDER BY job_id",
        (_SEMANTIC_JOB, project_id),
    ).fetchall()
    parsed: list[tuple[int, dict]] = []
    skipped = 0
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except (ValueError, TypeError, RecursionError):
            skipped += 1
            continue
        if not isinstance(payload, dict):
            skipped += 1
            continue
        try:
            canonical(payload).decode("utf-8")
        except (TypeError, ValueError, RecursionError):
            skipped += 1
            continue
        parsed.append((row["job_id"], payload))

    meta = canonical({"command_id": req["command_id"],
                      "actor": req["actor"]}).decode("utf-8")
    cur = db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,"
        "created_at) VALUES(?,?,?,?,?,?,?)",
        (_CONTROL_ARTIFACT, project_id, None, content, "cco", meta, now),
    )
    control_generation = cur.lastrowid
    for job_id, payload in parsed:
        payload["control_generation"] = control_generation
        if req["cmd"] == "ops.resume":
            db.execute(
                "UPDATE fetch_jobs SET payload=?,next_try=0,updated_at=? "
                "WHERE job_id=? AND kind=? AND project_id=? AND state='pending'",
                (canonical(payload).decode("utf-8"), now, job_id, _SEMANTIC_JOB, project_id),
            )
        else:
            db.execute(
                "UPDATE fetch_jobs SET payload=?,updated_at=? "
                "WHERE job_id=? AND kind=? AND project_id=? AND state='pending'",
                (canonical(payload).decode("utf-8"), now, job_id, _SEMANTIC_JOB, project_id),
            )
    return None, {"control_artifact_id": control_generation,
                  "updated_jobs": len(parsed), "skipped_jobs": skipped,
                  "content": content}


def _apply_adopt_summary_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    from summary_review import comparison

    try:
        reviewed = comparison(db, req["project_id"], req["message_id"],
                              req["summary_artifact_id"])
    except ValueError as error:
        return "summary_invalid", {
            "message_id": req["message_id"],
            "summary_artifact_id": req["summary_artifact_id"],
            "reasons": [str(error)],
        }
    if reviewed["comparison_hash"] != req["comparison_hash"]:
        return "comparison_stale", {
            "message_id": req["message_id"],
            "summary_artifact_id": req["summary_artifact_id"],
            "comparison_hash": reviewed["comparison_hash"],
            "reasons": reviewed["reasons"],
        }
    if not reviewed["adoptable"]:
        return "summary_not_adoptable", {
            "message_id": req["message_id"],
            "summary_artifact_id": req["summary_artifact_id"],
            "comparison_hash": reviewed["comparison_hash"],
            "reasons": reviewed["reasons"],
        }
    candidate = reviewed["candidate"]
    bundle_fingerprint = candidate["meta"].get("fingerprint")
    policy_fingerprint = candidate["meta"].get("policy_fingerprint")
    content = {
        "summary_artifact_id": candidate["artifact_id"],
        "baseline_artifact_id": reviewed["baseline"]["artifact_id"],
        "comparison_hash": req["comparison_hash"],
        "actor": req["actor"],
        "reason": req["reason"],
        "command_id": req["command_id"],
    }
    meta = {
        "comparison_hash": req["comparison_hash"],
        "source_fingerprint": bundle_fingerprint,
        "policy_fingerprint": policy_fingerprint,
        "target_revision": candidate["meta"].get("target_revision"),
    }
    cur = db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,"
        "created_at) VALUES(?,?,?,?,?,?,?)",
        (_ADOPTION_ARTIFACT, req["project_id"], req["message_id"],
         canonical(content).decode("utf-8"),
         "human", canonical(meta).decode("utf-8"), now),
    )
    return None, {
        "adoption_artifact_id": cur.lastrowid,
        "message_id": req["message_id"],
        "summary_artifact_id": req["summary_artifact_id"],
        "baseline_artifact_id": reviewed["baseline"]["artifact_id"],
        "comparison_hash": req["comparison_hash"],
        "reason": req["reason"],
    }


def _apply_daily_close_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """Store one immutable closing version for the input set named by the preview."""
    import closing_view
    try:
        current = closing_view.closing_input(db, req["close_date"], req.get("project_ids"), now=now)
    except ValueError as exc:
        return str(exc), {}
    if current["input_hash"] != req["input_hash"]:
        return "closing_input_changed", {"close_date": req["close_date"]}
    version = db.execute(
        "SELECT COALESCE(MAX(version),0)+1 FROM daily_closings WHERE close_date=?",
        (req["close_date"],)).fetchone()[0]
    import json
    cursor = db.execute(
        """INSERT INTO daily_closings(close_date,version,actor,command_id,input_hash,counts_json,
                                      unconfirmed_json,uncounted_json,at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (req["close_date"], version, req["actor"], req["command_id"], req["input_hash"],
         json.dumps(current["counts"], ensure_ascii=False, sort_keys=True),
         json.dumps(current["unconfirmed"]), json.dumps(current["uncounted"]), now))
    scope = req.get("project_ids")
    db.execute("INSERT INTO daily_closing_scopes(closing_id,project_ids_json) VALUES(?,?)",
               (cursor.lastrowid, json.dumps("all" if scope is None else sorted(set(scope)))))
    return None, {"closing_id": cursor.lastrowid, "close_date": req["close_date"], "version": version,
                  "counts": current["counts"], "unconfirmed_count": len(current["unconfirmed"]),
                  "uncounted_count": len(current["uncounted"])}


def _apply_round_confirmation_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """Record one resident-screen confirmation, assignment handoff, deferral or outside handling."""
    row = db.execute(
        "SELECT project_id,parent_id,content_hash,body_state FROM messages WHERE message_id=?",
        (req["message_id"],)).fetchone()
    if row is None or row["project_id"] != req["project_id"]:
        return "message_not_found", {"message_id": req["message_id"]}
    if row["body_state"] != "full" or row["content_hash"] != req["source_hash"]:
        return "message_changed", {"message_id": req["message_id"]}
    result = {"message_id": req["message_id"], "state": req["state"], "at": now}
    if req["state"] == "assigned":
        card = db.execute(
            """SELECT c.card_id,c.revoked_at FROM notification_cards c
               JOIN notification_view_manifests m ON m.card_id=c.card_id
               JOIN json_each(m.shown) j ON j.type='integer' AND j.value=?
               WHERE c.kind='thread' AND c.delivery_state!='revoked' AND m.invalidated=0
               ORDER BY m.manifest_id DESC LIMIT 1""",
            (req["message_id"],)).fetchone()
        if card is None and row["parent_id"] is not None:
            card = db.execute(
                """SELECT card_id,revoked_at FROM notification_cards
                   WHERE kind='thread' AND delivery_state!='revoked'
                     AND project_id=? AND root_message_id IN (?,?)
                   ORDER BY card_id DESC LIMIT 1""",
                (req["project_id"], req["message_id"], row["parent_id"])).fetchone()
        if card is not None:
            # Checked after the pick: filtering in SQL would hand the claim to an older card.
            if card["revoked_at"] is not None:
                return "confirmation_changed", {}
            # SQLite promotes an overflowing integer to REAL. Only issue an exact version.
            assigned = db.execute(
                """INSERT INTO notification_triage(card_id,owner,defer_until,state,revision,last_actor,updated_at)
                   VALUES(?,?,NULL,'assigned',1,?,?)
                   ON CONFLICT(card_id) DO UPDATE SET owner=excluded.owner,defer_until=NULL,
                     state='assigned',revision=revision+1,last_actor=excluded.last_actor,
                     updated_at=excluded.updated_at
                   WHERE typeof(revision)='integer' AND revision>=0 AND revision<?
                   RETURNING revision""",
                (card["card_id"], req["actor"], req["actor"], now, 2**63 - 1)).fetchone()
            if assigned is None:
                return "confirmation_changed", {}
            return None, {**result, "card_id": card["card_id"], "record": "notification_triage",
                          "triage_revision": assigned["revision"]}
    cursor = db.execute(
        """INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,receipt_ref,at)
           VALUES(?,?,?,?,?,?,?)""",
        (req["message_id"], req["project_id"], req["actor"], req["state"],
         req["command_id"], req["command_id"], now))
    return None, {**result, "confirmation_id": cursor.lastrowid, "record": "round_confirmations"}


def _apply_round_confirmation_batch_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """Record one batch-approved confirmation as one receipted row per post.

    Every entry is checked before the first insert: a rejected receipt still commits, so a late
    failure must not leave earlier rows behind.
    """
    import round_batch_guard
    for entry in req["entries"]:
        row = db.execute(
            "SELECT project_id,content_hash,body_state FROM messages WHERE message_id=?",
            (entry["message_id"],)).fetchone()
        if row is None or row["project_id"] != req["project_id"]:
            return "message_not_found", {"message_id": entry["message_id"]}
        if row["body_state"] != "full" or row["content_hash"] != entry["source_hash"]:
            return "message_changed", {"message_id": entry["message_id"]}
        forbidden = round_batch_guard.entry_error(db, req["project_id"], entry["message_id"])
        if forbidden:
            return forbidden, {"message_id": entry["message_id"]}
    inserted = []
    for entry in req["entries"]:
        cursor = db.execute(
            """INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,receipt_ref,at)
               VALUES(?,?,?,?,?,?,?)""",
            (entry["message_id"], req["project_id"], req["actor"], "confirmed",
             entry["entry_command_id"], req["command_id"], now))
        inserted.append({"message_id": entry["message_id"], "confirmation_id": cursor.lastrowid,
                         "command_id": entry["entry_command_id"]})
    return None, {"record": "round_confirmations", "state": "confirmed", "at": now,
                  "count": len(inserted), "entries": inserted}


def _read_round_receipt(row) -> dict | None:
    """Read the direct receipt once. A batch entry id can also name an unrelated command."""
    if not isinstance(row["receipt_json"], str):
        return None
    try:
        receipt = strict_json(row["receipt_json"])
    except (TypeError, ValueError, RecursionError):
        return None
    at = row["processed_at"]
    digest = row["payload_hash"]
    if (not isinstance(receipt, dict) or receipt.get("outcome") != row["outcome"]
            or receipt.get("command_id") != row["command_id"] or not valid_uuid(row["command_id"])
            or not valid_hash(digest) or receipt.get("payload_hash", digest) != digest
            or not finite_number(receipt.get("processed_at")) or receipt["processed_at"] != at):
        return None
    if "record" not in receipt:
        return receipt
    # Only round receipts bind these fields. A separate task can name a request in the body alone.
    if (row["outcome"] != "applied" or "payload_hash" not in receipt or at <= 0
            or not positive(receipt.get("project_id")) or receipt["project_id"] != row["project_id"]
            or not valid_text(receipt.get("actor"), 120) or {"kind", "action"} & receipt.keys()
            or row["request_id"] is not None
            or any(receipt.get(k) is not None for k in ("error", "request_id", "revision", "before", "after", "loop_ref"))):
        return None
    return receipt


def _is_round_registration(receipt: dict) -> bool:
    """Distinguish a confirmation or assignment from a withdrawal of the same record type."""
    cmd = "ops.round_confirmation_batch" if "entries" in receipt else "ops.round_confirmation"
    if (receipt.get("cmd", cmd) != cmd or {"withdrawn", "confirmation_command_id"} & receipt.keys()
            or not finite_number(receipt.get("at")) or receipt["at"] != receipt["processed_at"]):
        return False
    if receipt.get("record") == "notification_triage":
        # Older receipts still identify the post, but cannot establish a card version.
        return (receipt.get("state") == "assigned" and not {"entries", "count", "confirmation_id"} & receipt.keys()
                and positive(receipt.get("message_id")) and positive(receipt.get("card_id"))
                and ("triage_revision" not in receipt or positive(receipt["triage_revision"])))
    return receipt.get("record") == "round_confirmations" and not {"card_id", "triage_revision"} & receipt.keys()


def _unrelated_to_round(receipt: dict) -> bool:
    """A missing record field alone cannot distinguish another operation from a damaged claim."""
    error = receipt.get("error")
    if receipt["outcome"] == "rejected":
        if not isinstance(error, str) or not error.strip():
            return False
    elif error is not None:
        return False
    # Notification receipts identify their kind and can keep the hash only in the column.
    if "payload_hash" not in receipt or "card_id" in receipt:
        kind = receipt.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            return False
    cmd = receipt.get("cmd", "")
    return (isinstance(cmd, str) and not cmd.startswith("ops.round_confirmation")
            and receipt.get("state") not in ROUND_CONFIRMATION_STATES and receipt.get("action") != "assign"
            and not {"triage_revision", "confirmation_id", "confirmation_command_id", "entries", "withdrawn"} & receipt.keys())


def _other_round_withdrawal(detail, receipt: dict) -> bool:
    """A release names a card too, but must point to a different original operation."""
    target = receipt.get("confirmation_command_id")
    cmd = "ops.round_confirmation_withdraw"
    if (receipt.get("withdrawn") is not True or receipt.get("cmd", cmd) != cmd
            or not valid_uuid(target) or target == detail["command_id"] or not positive(receipt.get("message_id"))
            or {"state", "at", "triage_revision", "count", "entries"} & receipt.keys()):
        return False
    if receipt["record"] == "notification_triage":
        return positive(receipt.get("card_id")) and "confirmation_id" not in receipt
    return (receipt["record"] == "round_confirmations" and "card_id" not in receipt
            and positive(receipt.get("confirmation_id")) and receipt["confirmation_id"] != detail["confirmation_id"])


def _round_batch_matches(detail, receipt: dict, own: bool) -> bool:
    """A parent must identify its own child exactly. A different batch may share only the post."""
    entries = receipt["entries"]
    count = receipt.get("count")
    if (receipt.get("state") != "confirmed" or {"message_id", "confirmation_id"} & receipt.keys()
            or not bounded_integer(count, 1, 100) or not isinstance(entries, list) or len(entries) != count):
        return False
    by_command = {}
    confirmations = set()
    messages = set()
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != {"command_id", "confirmation_id", "message_id"}:
            return False
        command, confirmation, message = entry["command_id"], entry["confirmation_id"], entry["message_id"]
        if not valid_uuid(command) or not positive(confirmation) or not positive(message):
            return False
        by_command[command] = (confirmation, message)
        confirmations.add(confirmation)
        messages.add(message)
    if len(by_command) != count or len(confirmations) != count or len(messages) != count:
        return False
    if own:
        return by_command.get(detail["command_id"]) == (detail["confirmation_id"], detail["message_id"])
    return detail["command_id"] not in by_command and detail["confirmation_id"] not in confirmations


def _round_detail_matches(detail, original) -> bool:
    """Only a batch child can share an id with another successful command."""
    own = detail["receipt_ref"] == detail["command_id"]
    if not own and (detail["state"] != "confirmed" or not valid_uuid(detail["receipt_ref"])):
        return False
    if original is None:
        # The detail identifies its own row even when the receipt is missing. It can never release a card.
        return True
    receipt = _read_round_receipt(original)
    if receipt is None:
        return False
    if "record" not in receipt:
        return (not own or receipt["outcome"] == "rejected") and _unrelated_to_round(receipt)
    if "withdrawn" in receipt:
        return not own and _other_round_withdrawal(detail, receipt)
    if receipt["record"] != "round_confirmations" or not _is_round_registration(receipt):
        return False
    if own and any(receipt.get(k) != detail[k] for k in ("actor", "project_id", "at", "state")):
        return False
    if "entries" in receipt:
        return _round_batch_matches(detail, receipt, own)
    return (own and "count" not in receipt
            and all(positive(receipt.get(k)) and receipt[k] == detail[k] for k in ("confirmation_id", "message_id")))


def _duplicate_round_assignment(db, receipt: dict) -> bool:
    """A card version must identify just one operation, even across staff, posts and rooms."""
    rows = db.execute(
        "SELECT * FROM command_receipts WHERE processed_at=? AND outcome='applied' AND command_id<>?",
        (float(receipt["at"]), receipt["command_id"]))
    for row in rows:
        other = _read_round_receipt(row)
        if (other is not None and other.get("record") == "notification_triage" and _is_round_registration(other)
                and other["card_id"] == receipt["card_id"] and other.get("triage_revision") == receipt["triage_revision"]):
            return True
    return False


def _apply_round_confirmation_withdraw_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """Withdraw one detail or release only the card assignment made by the named operation."""
    target = req["confirmation_command_id"]
    actor = req["actor"]
    detail = db.execute("SELECT * FROM round_confirmations WHERE command_id=?", (target,)).fetchone()
    original = db.execute("SELECT * FROM command_receipts WHERE command_id=?", (target,)).fetchone()
    # Even a withdrawn detail owns this id. Never fall through to a card with the same id.
    if detail is not None:
        if (detail["withdrawn_at"] is not None or detail["project_id"] != req["project_id"]
                or detail["message_id"] != req["message_id"]):
            return "confirmation_not_found", {}
        if (detail["actor"] != actor or req.get("confirmation_record") not in (None, "round_confirmations")
                or req.get("card_id") is not None or not _round_detail_matches(detail, original)):
            return "confirmation_changed", {}
        changed = db.execute(
            "UPDATE round_confirmations SET withdrawn_at=? WHERE confirmation_id=? AND withdrawn_at IS NULL",
            (now, detail["confirmation_id"])).rowcount
        if changed != 1:
            return "confirmation_changed", {}
        return None, {"record": "round_confirmations", "confirmation_id": detail["confirmation_id"],
                      "message_id": detail["message_id"], "confirmation_command_id": target, "withdrawn": True}

    if original is None or original["outcome"] != "applied" or original["project_id"] != req["project_id"]:
        return "confirmation_not_found", {}
    receipt = _read_round_receipt(original)
    if receipt is None:
        return "confirmation_changed", {}
    if receipt.get("record") != "notification_triage" or receipt.get("message_id") != req["message_id"]:
        return "confirmation_not_found", {}
    if not _is_round_registration(receipt):
        return "confirmation_changed", {}
    card_id = receipt["card_id"]
    revision = receipt.get("triage_revision")
    if (revision is None or revision == 2**63 - 1 or receipt["actor"] != actor
            or req.get("card_id") not in (None, card_id)
            or req.get("confirmation_record") not in (None, "notification_triage")
            or _duplicate_round_assignment(db, receipt)):
        return "confirmation_changed", {}
    changed = db.execute(
        """UPDATE notification_triage SET owner=NULL,state='open',revision=revision+1,last_actor=?,updated_at=?
           WHERE card_id=? AND revision=? AND state='assigned' AND owner=? AND last_actor=?
             AND defer_until IS NULL AND updated_at=?
             AND EXISTS (SELECT 1 FROM notification_cards c WHERE c.card_id=notification_triage.card_id
                         AND c.kind='thread' AND c.delivery_state!='revoked' AND c.revoked_at IS NULL)""",
        (actor, now, card_id, revision, actor, actor, original["processed_at"])).rowcount
    if changed != 1:
        return "confirmation_changed", {}
    return None, {"record": "notification_triage", "card_id": card_id, "message_id": req["message_id"],
                  "confirmation_command_id": target, "withdrawn": True}


def _open_signal(db, req: dict, details: dict, *, require_pin: bool) -> tuple:
    """``(error, error_details, row, content)`` of the newest signal_v1 transition of ``req['signal_key']``.

    The row and its decoded content come back only while that transition is still the open
    signal of ``req['project_id']`` the card showed; ``require_pin`` makes the displayed
    ``expected_signal_artifact_id`` mandatory instead of optional."""
    from signal_store import pinned_signal
    error, row, content = pinned_signal(
        db, req["signal_key"], req["project_id"], req.get("expected_signal_artifact_id"), require_pin=require_pin)
    if error:
        if error == "signal_changed":
            details = {**details, "current_artifact_id": row["artifact_id"]}
        elif error == "signal_not_open":
            details = {**details, "state": content.get("state")}
        return error, details, None, None
    return None, None, row, content


def _apply_signal_dismiss_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """Human dismissal of an open review-candidate signal. Appends a
    'dismissed' signal_v1 transition row carrying actor+reason — the
    evaluator keeps the key dismissed while its evidence is unchanged
    and reopens only if the underlying evidence moves on."""
    error, details, row, content = _open_signal(db, req, {"signal_key": req["signal_key"]}, require_pin=False)
    if error:
        return error, details
    evidence = content.get("evidence", {})
    if not isinstance(evidence, dict):
        return "signal_corrupt", {"signal_key": req["signal_key"]}
    dismissed = dict(content, state="dismissed", dismissed_at=now,
                     resolved_at=None, dismissed_by=req["actor"],
                     dismiss_reason=req["reason"],
                     dismiss_command_id=req["command_id"],
                     lifecycle={"event": "dismissed", "at": now})
    if req.get("reason_code"):
        dismissed["dismiss_reason_code"] = req["reason_code"]
    db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,"
        "meta,created_at) VALUES(?,?,?,?,?,?,?)",
        ("signal_v1", row["project_id"],
         evidence.get("message_id") or evidence.get("discharge_message_id"),
         json.dumps(dismissed, ensure_ascii=False), "human",
         json.dumps({"key": req["signal_key"],
                     "type": content.get("type"),
                     "command_id": req["command_id"],
                     "actor": req["actor"]}, ensure_ascii=False), now))
    return None, {"signal_key": req["signal_key"],
                  "signal_type": content.get("type")}


def _apply_handled_outside_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """MCSの外で済んだ対応を、却下ではなく人の対応記録として保存する。"""
    target = req["target_kind"]
    details = {"target_kind": target, "channel": req["channel"]}
    message_id = None
    if target == "signal":
        error, error_details, row, content = _open_signal(db, req, details, require_pin=True)
        if error:
            return error, error_details
        evidence = content.get("evidence") if isinstance(content.get("evidence"), dict) else {}
        message_id = evidence.get("message_id") or evidence.get("discharge_message_id")
        details["signal_key"] = req["signal_key"]
        details["signal_type"] = content.get("type")
        target_ref = {"signal_key": req["signal_key"], "signal_artifact_id": row["artifact_id"]}
    elif target == "loop":
        from request_loops import current_eligible_loop, loop_candidate_row
        row = loop_candidate_row(db, req["loop_artifact_id"])
        if row is None:
            return "loop_not_found", details
        if row["project_id"] != req["project_id"]:
            return "project_mismatch", details
        if current_eligible_loop(db, req["project_id"], req["loop_artifact_id"]) is None:
            return "loop_not_current", details
        message_id = row["message_id"]
        details["loop_artifact_id"] = row["artifact_id"]
        target_ref = {"loop_artifact_id": row["artifact_id"]}
    elif target == "message":
        # A post has no generation to pin: the record suppresses that message's follow-up rows for good.
        row = db.execute("SELECT message_id,project_id FROM messages WHERE message_id=?",
                         (req["message_id"],)).fetchone()
        if row is None:
            return "message_not_found", details
        if row["project_id"] != req["project_id"]:
            return "project_mismatch", details
        message_id = row["message_id"]
        details["message_id"] = row["message_id"]
        target_ref = {"message_id": row["message_id"]}
    else:
        row = db.execute("SELECT request_id,project_id,status,revision,source_message_id "
                         "FROM requests WHERE request_id=?", (req["request_id"],)).fetchone()
        if row is None:
            return "request_not_found", details
        if row["project_id"] != req["project_id"]:
            return "project_mismatch", details
        if row["status"] not in ("open", "in_progress"):
            return "request_not_open", {**details, "status": row["status"]}
        if row["revision"] != req["expected_revision"]:
            return "request_changed", {**details, "current_revision": row["revision"]}
        updated = db.execute(
            "UPDATE requests SET status='done',revision=revision+1,updated_at=? "
            "WHERE request_id=? AND revision=? AND status IN ('open','in_progress')",
            (now, req["request_id"], req["expected_revision"])).rowcount
        if updated != 1:
            return "request_changed", details
        message_id = row["source_message_id"]
        details.update(request_id=row["request_id"], status="done")
        target_ref = {"request_id": row["request_id"], "expected_revision": req["expected_revision"]}
    if target != "message" and (type(message_id) is not int or db.execute(
            "SELECT 1 FROM messages WHERE project_id=? AND message_id=?",
            (req["project_id"], message_id)).fetchone() is None):
        message_id = None
    record = {"type": "external_handling_v1", "target_kind": target, **target_ref,
              "channel": req["channel"], "reason": req["reason"], "note": req.get("note"),
              "actor": req["actor"], "handled_at": now, "command_id": req["command_id"]}
    cur = db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("external_handling_v1", req["project_id"], message_id,
         json.dumps(record, ensure_ascii=False), "human",
         json.dumps({"type": "external_handling_v1", "target_kind": target,
                     "command_id": req["command_id"], "actor": req["actor"]},
                    ensure_ascii=False), now))
    return None, {**details, "external_handling_artifact_id": cur.lastrowid}


def _apply_extract_feedback_tx(db, req: dict, now: float, cfg=None) \
        -> tuple[str | None, dict]:
    """Human ⚠ report on one extraction: an append-only
    extract_feedback_v1 artifact pinned to the extract_llm artifact the
    card showed. Only a report on the message's CURRENT extraction is
    accepted — it re-pends that message for exactly one re-extract
    (extract_llm pending_pred); the new artifact id ends the loop."""
    if 'source_key' in req:
        from attachment_feedback import apply_tx
        return apply_tx(db, req, now, cfg=cfg)
    from extraction_predicates import EXTRACT_FEEDBACK_KIND, current_extract_pred
    row = db.execute(
        f"""SELECT a.artifact_id, m.content_hash FROM artifacts a
            JOIN messages m ON m.message_id=a.message_id
            WHERE a.artifact_id=? AND a.kind='extract_llm'
              AND a.message_id=? AND m.project_id=?
              {current_extract_pred('a', 'm')}""",
        (req["artifact_id"], req["message_id"],
         req["project_id"])).fetchone()
    if row is None:
        return "extraction_changed", {"message_id": req["message_id"]}
    content = {"message_id": req["message_id"],
               "artifact_id": req["artifact_id"],
               "hash": row["content_hash"], "field": req["field"],
               "note": req["reason"], "actor": req["actor"], "at": now,
               "command_id": req["command_id"]}
    db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,"
        "meta,created_at) VALUES(?,?,?,?,?,?,?)",
        (EXTRACT_FEEDBACK_KIND, req["project_id"], req["message_id"],
         json.dumps(content, ensure_ascii=False), "human",
         json.dumps({"source_artifact_id": req["artifact_id"],
                     "hash": row["content_hash"],
                     "command_id": req["command_id"]}), now))
    return None, {"message_id": req["message_id"], "field": req["field"]}


def _apply_signal_policy_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """Human-approved threshold override for the signal evaluator.
    Appends a signal_policy_v1 artifact (latest wins, full audit trail);
    per-key bounds are enforced here so a confirmed command cannot push
    a detector into an absurd range. The policy is global — project_id
    on the envelope is only the acting context, stored as NULL."""
    from signal_policy import POLICY_KIND
    from signal_policy import THRESHOLDS
    policy = req["policy"]
    unknown = sorted(k for k in policy if k not in THRESHOLDS)
    if unknown:
        return "unknown_policy_key", {"keys": unknown}
    for name, value in policy.items():
        _, low, high = THRESHOLDS[name]
        if type(value) is not int or not (low <= value <= high):
            return "bad_policy_value", {"key": name,
                                        "bounds": [low, high]}
    content = {"policy": dict(policy), "actor": req["actor"],
               "reason": req["reason"], "command_id": req["command_id"],
               "approved_at": now}
    cur = db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,"
        "meta,created_at) VALUES(?,?,NULL,?,?,?,?)",
        (POLICY_KIND, None,
         canonical(content).decode("utf-8"),
         "human",
         canonical({"command_id": req["command_id"],
                    "actor": req["actor"]}).decode("utf-8"), now))
    return None, {"policy_artifact_id": cur.lastrowid,
                  "policy": dict(policy)}


class _RefstatRejected(ValueError):
    pass


@contextmanager
def _refstat_promotion(pending: str, approved: str, expected_hash: str):
    """Keep rollback files until the enclosing receipt transaction commits.

    Copy the claimed input into private staging so later writes through an
    already-open pending fd cannot mutate approved bytes. A process crash
    can leave recovery files; it must not destroy the previous baseline.
    """
    claimed = staged = backup = None
    promoted = False
    recovering = False
    try:
        fd, claim_path = tempfile.mkstemp(prefix=".refstat-", suffix=".pending",
                                         dir=os.path.dirname(pending))
        os.close(fd)
        try:
            os.replace(pending, claim_path)
        except OSError:
            os.unlink(claim_path)
            raise
        claimed = claim_path
        os.makedirs(os.path.dirname(approved), exist_ok=True)
        fd, staged = tempfile.mkstemp(prefix=".refstat-", suffix=".staged",
                                     dir=os.path.dirname(approved))
        with fdopen_owned(fd, "wb") as dest:
            source_fd = os.open(claimed, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with fdopen_owned(source_fd, "rb") as source:
                source_info = os.fstat(source.fileno())
                if not stat.S_ISREG(source_info.st_mode):
                    raise _RefstatRejected("refstat_not_pending")
                digest = hashlib.sha256()
                remaining = source_info.st_size
                while chunk := source.read(min(65536, remaining + 1)):
                    if len(chunk) > remaining:
                        raise _RefstatRejected("refstat_hash_mismatch")
                    dest.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            dest.flush()
            os.fsync(dest.fileno())
        if digest.hexdigest() != expected_hash:
            raise _RefstatRejected("refstat_hash_mismatch")
        if os.path.lexists(approved):
            if not stat.S_ISREG(os.lstat(approved).st_mode):
                raise _RefstatRejected("refstat_approved_not_regular")
            fd, backup_path = tempfile.mkstemp(prefix=".refstat-", suffix=".previous",
                                              dir=os.path.dirname(approved))
            os.close(fd)
            os.unlink(backup_path)
            os.link(approved, backup_path, follow_symlinks=False)
            backup = backup_path
        os.replace(staged, approved)
        staged = None
        promoted = True
        fsync_dir(os.path.dirname(approved), require_dir=False)
        yield
    except BaseException:
        recovering = True
        restored_dirs = []
        if promoted:
            if backup is not None:
                os.replace(backup, approved)
                backup = None
            else:
                os.unlink(approved)
            restored_dirs.append(os.path.dirname(approved))
        if claimed is not None:
            # A newer capture may already occupy pending. Never overwrite it.
            try:
                os.link(claimed, pending, follow_symlinks=False)
            except FileExistsError:
                claimed = None  # Retain the separate recovery input.
            else:
                os.unlink(claimed)
                claimed = None
            restored_dirs.append(os.path.dirname(pending))
        # Finish both logical restores before a directory sync can fail.
        # A sync error must not strand the claimed pending input.
        sync_error = None
        for directory in restored_dirs:
            try:
                fsync_dir(directory, require_dir=False)
            except OSError as error:
                if sync_error is None:
                    sync_error = error
        if sync_error is not None:
            raise sync_error
        raise
    finally:
        # Only private staging/recovery files are disposable. Cleanup errors
        # after a committed receipt must not turn success into a retry.
        for path in ((staged,) if recovering else (staged, backup, claimed)):
            if path is not None:
                with suppress(OSError):
                    os.unlink(path)


def _apply_refstat_approve_tx(db, req: dict, now: float,
                             filesystem_changes) -> tuple[str | None, dict]:
    """Human-approved promotion of a captured stats reference set:
    <data-dir>/refstats/pending/<name>.json -> approved/<name>.json plus
    a refstat_approval_v1 artifact pinning the exact approved bytes.

    File rollback remains armed through artifact/receipt insertion and
    the caller's COMMIT; only then can previous bytes be discarded."""
    # the capture side owns the name rule, artifact kind and layout
    from operation_contract import REFSTAT_APPROVAL_KIND, valid_reference_name, reference_path
    name, file_hash = req["name"], req["file_hash"]
    # re-asserted here too: apply_tx is public and this field reaches
    # the filesystem, unlike sibling ops' SQL-bound fields
    if not valid_reference_name(name):
        return "bad_refstat_name", {}
    main = db.execute("PRAGMA database_list").fetchone()["file"]
    if not main:
        return "refstat_no_data_dir", {}
    data_dir = os.path.dirname(os.path.abspath(main))
    pending = reference_path(data_dir, name, "pending")
    approved = reference_path(data_dir, name, "approved")
    if filesystem_changes is None:
        raise RuntimeError("refstat_transaction_scope_required")
    if not os.path.isfile(pending) or os.path.islink(pending):
        return "refstat_not_pending", {
            "approved_exists": os.path.isfile(approved)}
    try:
        filesystem_changes.enter_context(
            _refstat_promotion(pending, approved, file_hash))
    except _RefstatRejected as error:
        return str(error), {}
    except OSError:
        return "refstat_io_error", {}
    content = {"name": name, "file_hash": file_hash,
               "actor": req["actor"], "reason": req["reason"],
               "command_id": req["command_id"], "approved_at": now}
    cur = db.execute(
        "INSERT INTO artifacts(kind,project_id,message_id,content,model,"
        "meta,created_at) VALUES(?,?,NULL,?,?,?,?)",
        (REFSTAT_APPROVAL_KIND, None,
         canonical(content).decode("utf-8"),
         "human",
         canonical({"command_id": req["command_id"],
                    "actor": req["actor"]}).decode("utf-8"), now))
    return None, {"refstat_artifact_id": cur.lastrowid,
                  "name": name, "file_hash": file_hash}



def _apply_patient_notify_level_tx(db, req: dict, now: float) -> tuple[str | None, dict]:
    """Append the patient's notification level change; the latest row wins."""
    if not _project_exists(db, req["project_id"]):
        return "project_not_found", {}
    level = req["level"]
    days = req.get("review_after_days", 30)
    review_after = now + days * 86400 if level != "all" else None
    cur = db.execute(
        """INSERT INTO patient_notify_levels(project_id,level,actor,reason,changed_at,review_after)
           VALUES(?,?,?,?,?,?)""",
        (req["project_id"], level, req["actor"], req["reason"], now, review_after))
    return None, {"notify_level": level, "notify_level_change_id": cur.lastrowid,
                  "review_after": review_after}


def _apply_patient_notify_level_batch_tx(db, req: dict, now: float, stack) -> tuple[str | None, dict]:
    """Change every reviewed room or none: a rejected receipt still commits, so all are checked before the first write."""
    import notify_levels
    current = notify_levels.current_changes(db, [entry["project_id"] for entry in req["entries"]])
    refused = []
    for entry in req["entries"]:
        project = entry["project_id"]
        error = ("project_not_found" if not _project_exists(db, project)
                 else "notify_level_changed" if current.get(project, (0,))[0] != entry["expected_change_id"] else None)
        if error:
            refused.append({"project_id": project, "error": error})
    if refused:
        return refused[0]["error"], {"notify_level": req["level"], "entries": refused}
    if "quiet_guard" in req:
        from homecare_quiet_rooms import matches_locked
        if not matches_locked(db, req["entries"], req["quiet_guard"], now, stack):
            return "quiet_room_changed", {}
    applied = []
    for entry in req["entries"]:
        error, result = _apply_patient_notify_level_tx(db, {**req, "project_id": entry["project_id"]}, now)
        if error:
            raise RuntimeError(error)  # unreachable after the check above; an exception rolls every room back
        applied.append({"project_id": entry["project_id"], **result})
    return None, {"record": "patient_notify_levels", "notify_level": req["level"], "count": len(applied),
                  "entries": applied}


def prepare_update_pins(req: dict) -> dict:
    """Resolve update pin fields (target_sha via ls-remote, base_sha via
    HEAD) BEFORE the write transaction — network I/O must never run
    while apply_command holds the DB writer lock. Returns a copy with
    resolvable pins filled; unresolvable pins stay absent so the in-tx
    path rejects them with a stable reason. Non-apply commands pass
    through untouched."""
    if req.get("cmd") != "ops.update_apply":
        return req
    out = dict(req)
    try:
        import update_discovery
        from mcs_util import REPO
    except Exception:
        return out
    if out.get("target_sha") is None and out.get("tag"):
        try:
            sha = update_discovery.remote_tag_sha(out["tag"], checkout=REPO, environment=os.environ)
        except Exception:
            sha = None
        if sha is not None:
            out["target_sha"] = sha
    if out.get("base_sha") is None:
        try:
            base = update_discovery.current_version(checkout=REPO, environment=os.environ)[1]
        except Exception:
            base = None
        if base is not None:
            out["base_sha"] = base
    return out


def _apply_update_op_tx(db, req, current) -> tuple[str | None, dict]:
    """Schedule an updater run — the receipt commit IS the approval
    boundary (R7/S9): nothing executes inside this transaction; the
    drain layer spawns the detached updater AFTER commit. The receipt
    pins tag + target/base sha so approval is for a specific commit.
    Rejects up front when the updater cannot possibly run — a receipt
    that claims 'scheduled' while nothing can launch it is a lie (C).
    sha pins must arrive resolved (prepare_update_pins pre-tx); this
    function never performs network I/O inside the write transaction."""
    cfg = update_developers.require_approval_config()
    try:
        import update_journal
        import update_launch
        import update_reservation
        from mcs_util import HOME
        state_path = os.path.join(HOME, "data", "update_state.json")
        deployed, upd = update_launch.inspect_launch(
            root=HOME, hermes_wrapper=update_launch.HERMES_WRAPPER, cfg=cfg)
    except Exception:
        return "updater_not_deployed", {}
    if not deployed:
        return "updater_not_deployed", {}
    refused = update_developers.refusal(req, cfg, login_of=staff_login)
    if refused:
        return refused, {}
    if req["cmd"] == update_reservation.CANCEL:
        refused = update_reservation.refusal(db, req, update_journal.load_state(state_path))
        return refused, {} if refused else {"cmd": req["cmd"], "scheduled": True, "reason": req["reason"],
                                            "reservation_id": req["reservation_id"]}
    if update_mode({"update": upd}) == "off":
        # fail fast: accepting a receipt under mode=off would leave it
        # silently dormant while telling the user it was scheduled
        return "update_disabled", {}
    if req["cmd"] in ("ops.update_apply", update_reservation.SCHEDULE) \
            and RELEASE_TAG_RE.fullmatch(req["tag"]).group(4) \
            and not upd.get("include_prerelease"):
        # same opt-in as cmd_check's detection: only a notified
        # prerelease is approvable
        return "prerelease_not_enabled", {}
    extra = {"cmd": req["cmd"], "scheduled": True}
    if "tag" in req:
        extra["tag"] = req["tag"]
    if valid_text(req.get("reason"), 2000):
        extra["reason"] = req["reason"]
    if req["cmd"] == "ops.update_apply":
        sha = req.get("target_sha")
        if sha is None:
            # pins are resolved pre-tx by prepare_update_pins; absent
            # here means resolution failed there — never ls-remote
            # while holding the DB writer lock
            return "update_tag_unresolvable", {}
        extra["target_sha"] = sha
        base = req.get("base_sha")
        if base is None:
            # same contract as target_sha: an approval without the
            # reviewed-HEAD pin would let apply() skip its base check
            return "update_base_unresolvable", {}
        extra["base_sha"] = base
    elif req["cmd"] in (update_reservation.SCHEDULE, update_reservation.UNDO):
        refused = update_reservation.refusal(db, req, update_journal.load_state(state_path))
        if refused:
            return refused, {}
        extra.update({key: req[key] for key in ("target_sha", "base_sha", "start", "not_before", "not_after")})
        if "homecare_loss" in req:          # the agreement the rollback reads back from the receipt
            extra["homecare_loss"] = req["homecare_loss"]
    if update_reservation.launches_updater(extra):
        # The updater starts right after this commit and asks again; a morning start only asks then.
        import llm_operation
        refused = llm_operation.update_refusal()
        if refused:
            return refused, {}
    return None, extra


def _apply_restore_op_tx(db, req, current) -> tuple[str | None, dict]:
    """Record the per-restore consent — the committed receipt IS the
    approval (same boundary as the update ops). Consumed by the updater
    and the independent watchdog when they reach the DB-replace step;
    nothing executes inside this transaction. scheduled=True also makes
    job_ops spawn the updater so a held rollback converges at once."""
    terminal = update_developers.terminal_restore(req)
    if not terminal:
        refused = update_developers.refusal(req, update_developers.require_approval_config(), login_of=staff_login)
        if refused:
            return refused, {}
    extra = {"cmd": req["cmd"], "scheduled": True,
             "origin": update_developers.TERMINAL if terminal else update_developers.DEVELOPER,
             "report_id": req["report_id"],
             "backup_sha256": req["backup_sha256"],
             "backup_schema": req["backup_schema"]}
    if valid_text(req.get("reason"), 2000):
        extra["reason"] = req["reason"]
    return None, extra


def replay_tx(db, req: dict, receipt: dict, filesystem_changes) -> None:
    """Finish file effects an applied receipt promised but a stopped process never published."""
    if req.get("cmd") == "ops.external_transfer_acknowledge":
        from external_transfer import replay_tx as acknowledge_replay_tx
        acknowledge_replay_tx(getattr(db, "db", db), receipt, filesystem_changes)
    elif req.get("cmd") == "ops.jev_model_set":
        from jev_model_setup import replay_tx as jev_model_replay_tx
        jev_model_replay_tx(db, receipt, filesystem_changes)
    elif req.get("cmd") == "ops.settings_apply":
        from settings_ops import replay_tx as settings_replay_tx
        settings_replay_tx(db, receipt, filesystem_changes)


def apply_tx(db, req: dict, now: float | None = None, *,
             filesystem_changes=None, cfg=None, data_dir=None) -> tuple[str | None, dict]:
    """Apply one validated operation without committing its transaction."""
    owner, db = db, getattr(db, "db", db)
    current = time.time() if now is None else float(now)
    if req["cmd"].startswith("ops.previsit_"):
        from previsit_ops import apply_tx as apply_previsit_tx
        return apply_previsit_tx(db, req, current)
    if req["cmd"] in ("ops.mcs_reaction", "ops.mcs_reaction_local"):
        from stamp_write import enqueue_tx
        return enqueue_tx(db, req, cfg, data_dir, current)
    if req["cmd"] == "ops.mcs_reaction_local_batch":
        from stamp_write import apply_batch_tx
        return apply_batch_tx(db, req, cfg, data_dir, current)
    if req["cmd"] == "ops.mcs_reaction_local_batch_cancel":
        from stamp_write import apply_batch_cancel_tx
        return apply_batch_cancel_tx(db, req, current)
    if req["cmd"] in ("ops.drug_alias_apply", "ops.drug_alias_rollback"):
        from drug_alias import apply_tx as apply_alias_tx
        return apply_alias_tx(db, req, filesystem_changes)
    if req["cmd"] == "ops.external_transfer_acknowledge":
        from external_transfer import apply_tx as acknowledge_tx
        return acknowledge_tx(db, req, filesystem_changes, current)
    if req["cmd"] in ("ops.cloud_stop", "ops.cloud_resume"):
        from cloud_cli import apply_control_tx
        return apply_control_tx(db, req, current)
    if req["cmd"] == "ops.cloud_local_rebuild_approve":
        from extract_llm_local_rebuild import approve_tx
        return approve_tx(owner, req, current)
    if req["cmd"] == "ops.patient_context_reset":
        from patient_context_reset import apply_tx as reset_tx
        return reset_tx(db, req, current)
    if req["cmd"] == "ops.patient_context_recheck":
        from patient_context_recheck import apply_tx as recheck_tx
        return recheck_tx(owner, req, current, cfg=cfg, filesystem_changes=filesystem_changes)
    if req["cmd"] == "ops.slack_setup_discard":
        from slack_channel_setup import discard_hold_tx
        return discard_hold_tx(db, req, filesystem_changes)
    if req["cmd"] == "ops.provider_pending_finalize":
        from config_edit import finalize_provider_pending_tx
        return finalize_provider_pending_tx(db, req, filesystem_changes)
    if req["cmd"] == "ops.jev_model_set":
        from jev_model_setup import apply_tx as jev_model_tx
        return jev_model_tx(db, req, filesystem_changes)
    if req["cmd"] == "ops.settings_apply":
        from settings_ops import apply_tx as settings_apply_tx
        return settings_apply_tx(db, req, filesystem_changes)
    if req["cmd"] == "ops.log_review":
        from log_review import apply_tx as log_review_tx
        return log_review_tx(db, req, current)
    if req["cmd"] == "ops.patient_notify_level_set":
        return _apply_patient_notify_level_tx(db, req, current)
    if req["cmd"] == "ops.patient_notify_level_batch":
        return _apply_patient_notify_level_batch_tx(db, req, current, filesystem_changes)
    if req["cmd"] == "ops.scan":
        return _apply_scan_tx(db, req, current)
    if req["cmd"] == "ops.retry":
        return _apply_retry_tx(db, req, current, cfg)
    if req["cmd"] == "ops.semantic_retire":
        return _apply_semantic_retire_tx(db, req, current)
    if req["cmd"] in ("ops.pause", "ops.resume"):
        return _apply_control_tx(db, req, current)
    if req["cmd"] == "ops.adopt_summary":
        return _apply_adopt_summary_tx(db, req, current)
    if req["cmd"] == "ops.signal_dismiss":
        return _apply_signal_dismiss_tx(db, req, current)
    if req["cmd"] == "ops.daily_close":
        return _apply_daily_close_tx(db, req, current)
    if req["cmd"] == "ops.round_confirmation":
        return _apply_round_confirmation_tx(db, req, current)
    if req["cmd"] == "ops.round_confirmation_batch":
        return _apply_round_confirmation_batch_tx(db, req, current)
    if req["cmd"] == "ops.round_confirmation_withdraw":
        return _apply_round_confirmation_withdraw_tx(db, req, current)
    if req["cmd"] == "ops.handled_outside":
        return _apply_handled_outside_tx(db, req, current)
    if req["cmd"] == "ops.signal_policy":
        return _apply_signal_policy_tx(db, req, current)
    if req["cmd"] == "ops.extract_feedback":
        return _apply_extract_feedback_tx(db, req, current, cfg)
    if req["cmd"] == "ops.refstat_approve":
        return _apply_refstat_approve_tx(db, req, current, filesystem_changes)
    if req["cmd"] == "ops.restore_approve":
        return _apply_restore_op_tx(db, req, current)
    if req["cmd"] in ("ops.update_apply", "ops.update_schedule", "ops.update_cancel", "ops.update_undo",
                      "ops.update_rollback"):
        return _apply_update_op_tx(db, req, current)
    return "unknown_ops_cmd", {}


__all__ = ["apply_tx", "prepare_update_pins"]
