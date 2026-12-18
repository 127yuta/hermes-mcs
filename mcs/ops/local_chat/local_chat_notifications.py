"""ケアボードから、送信結果不明の運用通知を証拠を残したまま人が確認して取り下げる。"""
import json
from pathlib import Path
import sqlite3
import uuid

import notification_cancel
from local_chat_requests import fixed_code, _gate, staff_actor
from maintenance_errors import MaintenanceError
from mcs_util import positive, valid_text, valid_uuid

CONFLICT_ERRORS = frozenset({
    "stale_plan", "operation_lock_held", "lifecycle_operation_pending",
    "restore_delivery_held", "command_id_conflict", "worker_not_stopped"})


def _live_db(server):
    path = getattr(server, "live_ledger", None)
    if path is None:
        return None
    try:
        db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    except (OSError, sqlite3.Error, ValueError):
        return None
    db.row_factory = sqlite3.Row
    return db


def _root(server):
    path = getattr(server, "live_ledger", None)
    if path is None:
        return None
    path = Path(path)
    if path.name != "ledger.db" or path.parent.name != "data":
        return None
    return path.parent.parent


def _restore_delivery_held(db):
    return db.execute(
        "SELECT 1 FROM notification_restore_holds WHERE released_at IS NULL LIMIT 1").fetchone() is not None


def _retirement_rows(db, limit=20):
    kinds = sorted(notification_cancel.SYSTEM_ALERT_KINDS)
    marks = ",".join("?" * len(kinds))
    rows = db.execute(
        "SELECT event_id,kind,created_at,updated_at,attempts,progress FROM notify_outbox "
        f"WHERE kind IN ({marks}) AND project_id IS NULL AND route='text' "
        "AND state='failed' AND next_try IS NULL "
        "AND CASE WHEN json_valid(progress) THEN json_extract(progress,'$.hold_reason') END "
        "IN ('send_outcome_unknown','restore_text_unverified') "
        "ORDER BY created_at DESC,event_id DESC LIMIT ?",
        (*kinds, limit + 1)).fetchall()
    restore_held = _restore_delivery_held(db)
    answer = []
    for row in rows[:limit]:
        try:
            progress = json.loads(row["progress"] or "{}")
        except (TypeError, ValueError, RecursionError):
            progress = {}
        item = {"event_id": row["event_id"], "kind": row["kind"], "created_at": row["created_at"],
                "updated_at": row["updated_at"], "attempts": row["attempts"],
                "hold_reason": progress.get("hold_reason") if isinstance(progress, dict) else None}
        if restore_held:
            item["retirable"] = False
            item["error"] = "restore_delivery_held"
            answer.append(item)
            continue
        try:
            notification_cancel.build_plan(db, [row["event_id"]], action="retire_operational_alert")
        except ValueError as exc:
            item["retirable"] = False
            item["error"] = fixed_code(exc)
        else:
            item["retirable"] = True
        answer.append(item)
    return answer, len(rows) > limit


def holds(handler, query):
    """List operational alerts whose text send outcome is unknown, without payload or destination data."""
    denied = _gate(handler)
    if denied:
        handler._send(denied)
        return
    db = _live_db(handler.server)
    if db is None:
        handler._error(404, "result_unavailable")
        return
    try:
        items, more = _retirement_rows(db)
    except (OSError, sqlite3.Error, ValueError, RecursionError):
        db.close()
        handler._error(503, "result_unavailable")
        return
    db.close()
    if not handler._audit("view", "notification_holds", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"items": items, "more": more})


def preview(handler, body):
    """Pin the exact current state of one alert and issue the idempotent command id for its retirement."""
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    if not isinstance(body, dict) or set(body) != {"event_id"} or not positive(body.get("event_id")):
        handler._error(400, "bad_request")
        return
    db = _live_db(handler.server)
    if db is None:
        handler._error(404, "result_unavailable")
        return
    try:
        if _restore_delivery_held(db):
            db.close()
            handler._error(409, "restore_delivery_held")
            return
        plan = notification_cancel.build_plan(db, [body["event_id"]], action="retire_operational_alert")
    except ValueError as exc:
        db.close()
        handler._error(400, fixed_code(exc))
        return
    except (OSError, sqlite3.Error, RecursionError):
        db.close()
        handler._error(503, "result_unavailable")
        return
    db.close()
    if not handler._audit("view", "notification_retire_preview", outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"operation": "notification_retire", "phase": "preview",
                        "command_id": str(uuid.uuid4()), "plan": plan})


def _request_error(body):
    if not isinstance(body, dict) or set(body) != {"command_id", "reason", "plan"}:
        return "bad_confirmation"
    if not valid_uuid(body.get("command_id")):
        return "bad_command_id"
    if not valid_text(body.get("reason"), 2000):
        return "reason_required"
    if (not isinstance(body.get("plan"), dict)
            or body["plan"].get("action") != "retire_operational_alert"):
        return "bad_plan"
    return None


def confirm(handler, body):
    """Apply the pinned retirement through notification_cancel's audited, backup-taking operation."""
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    error = _request_error(body)
    if error is not None:
        handler._error(400, error)
        return
    root = _root(handler.server)
    if root is None:
        handler._error(404, "result_unavailable")
        return
    kind = "ops.notification_retire_operational_alert"
    if not handler._audit("command", kind, outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return
    request = {"command_id": body["command_id"], "actor": staff_actor(handler), "reason": body["reason"],
               "human_confirmed": True, "plan": body["plan"]}
    try:
        receipt = notification_cancel.apply(root, request, wait_seconds=10)
    except ValueError as exc:
        code = fixed_code(exc)
        handler._audit("command", kind, outcome="rejected")
        handler._error(409 if code in CONFLICT_ERRORS else 400, code)
        return
    except MaintenanceError as exc:
        handler._audit("command", kind, outcome="operation_failed")
        handler._error(503, fixed_code(exc))
        return
    except (OSError, sqlite3.Error, RecursionError):
        handler._audit("command", kind, outcome="operation_failed")
        handler._error(503, "operation_failed")
        return
    handler._audit("command", kind, outcome="applied")
    answer = {key: receipt.get(key) for key in (
        "kind", "outcome", "command_id", "processed_at", "event_ids",
        "action", "delivery_outcome", "residual", "remote_operations")}
    handler._json(200, {"operation": "notification_retire", "phase": "confirm", "receipt": answer})
