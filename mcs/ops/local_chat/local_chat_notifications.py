"""まちそいの通知への人の操作: 送信結果不明の運用通知の取り下げと、MCS投稿の通知の理由付き却下・誤りの報告。"""
import json
from pathlib import Path
import sqlite3
import uuid

import homecare_notifications
import homecare_store
import notification_cancel
import request_build
from local_chat_requests import fixed_code, _gate, staff_actor
from maintenance_errors import MaintenanceError
from mcs_util import payload_hash, positive, valid_text, valid_uuid
from operation_contract import DISMISS_REASON_CODES, EXTRACT_FEEDBACK_FIELDS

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
    if not handler.user.get("admin"):
        handler._error(403, "admin_required")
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
    """Pin the exact current state of one alert and issue the idempotent command id for its retirement.

    A body naming a ``notification_id`` is a staff notification's reasoned dismissal or error report instead."""
    if isinstance(body, dict) and "notification_id" in body:
        feedback_preview(handler, body)
        return
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    if not handler.user.get("admin"):
        handler._error(403, "admin_required")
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
    """Apply the pinned retirement through notification_cancel's audited, backup-taking operation.

    A hashed command payload (a notification's dismissal or error report) is enqueued for the runner instead,
    once feedback_confirm has bound it to the notification it was built from."""
    if isinstance(body, dict) and "payload_hash" in body:
        feedback_confirm(handler, body)
        return
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    if not handler.user.get("admin"):
        handler._error(403, "admin_required")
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


# Reasoned dismissal and error report on an MCS-post notification. They are the same human commands as the chat
# card buttons (ops.signal_dismiss / ops.extract_feedback): built here from the stored notification and the
# published snapshot, confirmed only by feedback_confirm, which rebuilds them from the same notification, then
# enqueued like a task (local_chat_requests.enqueue_confirmed: access log, command inbox) and settled only by
# the runner's receipt.
FEEDBACK_KEYS = frozenset({"notification_id", "operation", "reason", "reason_code", "field", "signal_key",
                           "command_id"})
FEEDBACK_CMDS = frozenset({"ops.signal_dismiss", "ops.extract_feedback"})


def _notified_post(handler, notification_id):
    """``(project_id, message_id)`` of the signed-in staff member's own MCS notification, from the home-care ledger."""
    server = handler.server
    if getattr(server, "homecare", None) is None:
        raise ValueError("not_found")
    db = homecare_store.connect(server.homecare, server.homecare_registry.modules)
    try:
        return homecare_notifications.mcs_post_of(
            db, notification_id, actor=handler.user["staff_id"], allowed_projects=server.allowed)
    finally:
        db.close()


def _open_signals(db, project_id, message_id):
    """Open signals of this room whose stored evidence cites the notified post, newest generation only."""
    from signal_store import latest_signal_rows, signal_content, signal_message_ids
    signals = {}
    for key, row in latest_signal_rows(db, project_id=project_id).items():
        content = signal_content(row["content"], project_id)
        if content is not None and content["state"] == "open" and message_id in signal_message_ids(content):
            signals[key] = {"artifact_id": row["artifact_id"], "type": content["type"]}
    return signals


def _extract_ref(db, project_id, message_id):
    from notify_action_context import _extract_ref as card_extract_ref
    return card_extract_ref(db, project_id, mid=message_id)


def feedback_options(db, project_id, message_id):
    """What a reasoned dismissal or error report could act on for this post now: never patient text."""
    from notify_signal_text import SIGNAL_TYPE_LABEL
    signals = _open_signals(db, project_id, message_id)
    return {"report": _extract_ref(db, project_id, message_id) is not None,
            "fields": list(EXTRACT_FEEDBACK_FIELDS),
            "reason_codes": list(DISMISS_REASON_CODES),
            "signals": [{"signal_key": key, "type": value["type"],
                         "label": SIGNAL_TYPE_LABEL.get(value["type"], "確認が必要な投稿")}
                        for key, value in sorted(signals.items())]}


def _feedback_payload(handler, db, body, project_id, message_id):
    operation = body.get("operation")
    error = request_build.reason_error(body)
    if error:
        raise ValueError(error)
    fields = {"command_id": body.get("command_id")}
    if operation == "report":
        if body.keys() - {"notification_id", "operation", "reason", "field", "command_id"}:
            raise ValueError("bad_request")
        if body.get("field") not in EXTRACT_FEEDBACK_FIELDS:
            raise ValueError("bad_field")
        ref = _extract_ref(db, project_id, message_id)
        if ref is None:
            raise ValueError("extraction_changed")
        payload = request_build.command_base(staff_actor(handler), fields, project_id, "ops.extract_feedback")
        payload.update(message_id=ref["message_id"], artifact_id=ref["artifact_id"], field=body["field"],
                       reason=body["reason"])
    elif operation == "dismiss":
        if body.keys() - {"notification_id", "operation", "reason", "reason_code", "signal_key", "command_id"}:
            raise ValueError("bad_request")
        if body.get("reason_code") not in DISMISS_REASON_CODES:
            raise ValueError("bad_reason_code")
        # Validate before the dict lookup: an unhashable (list/dict) signal_key would escape as a TypeError.
        signal_key = body.get("signal_key")
        if not isinstance(signal_key, str) or not signal_key:
            raise ValueError("bad_request")
        signal = _open_signals(db, project_id, message_id).get(signal_key)
        if signal is None:
            raise ValueError("signal_not_open")
        payload = request_build.command_base(staff_actor(handler), fields, project_id, "ops.signal_dismiss")
        # The card gate (notify_cmds._human_cmd_check): a reason and the pinned signal generation are mandatory.
        payload.update(signal_key=body["signal_key"], reason=body["reason"], reason_code=body["reason_code"],
                       expected_signal_artifact_id=signal["artifact_id"])
    else:
        raise ValueError("bad_operation")
    import mcs_requests
    error = mcs_requests.validate(payload)
    if error:
        raise ValueError(error)
    return payload


def feedback_preview(handler, body):
    """Without ``operation``: the options of one notification. With it: the pinned human command to confirm."""
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    if (not isinstance(body, dict) or "actor" in body or not set(body) <= FEEDBACK_KEYS
            or not positive(body.get("notification_id"))):
        handler._error(400, "bad_request")
        return
    try:
        project_id, message_id = _notified_post(handler, body["notification_id"])
        with handler._view() as view:
            if "operation" not in body:
                if set(body) != {"notification_id"}:
                    raise ValueError("bad_request")
                answer = {"operation": "notification_feedback", "phase": "options",
                          "project_id": project_id, "message_id": message_id,
                          **feedback_options(view.db, project_id, message_id)}
                payload = None
            else:
                payload = _feedback_payload(handler, view.db, body, project_id, message_id)
    except ValueError as exc:
        handler._error(404 if str(exc) == "not_found" else 400, fixed_code(exc))
        return
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    if not handler._audit("view", "notification_feedback_preview", project_id=project_id,
                          patients=[project_id], outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    if payload is not None:
        answer = {"operation": "notification_feedback", "phase": "preview", "payload": payload,
                  "payload_hash": payload_hash(payload)}
    handler._json(200, answer)


def _feedback_body(notification_id, payload):
    """The preview request a feedback payload answers, to build it again from the notification."""
    if payload.get("cmd") == "ops.extract_feedback":
        return {"notification_id": notification_id, "operation": "report", "reason": payload.get("reason"),
                "field": payload.get("field"), "command_id": payload.get("command_id")}
    return {"notification_id": notification_id, "operation": "dismiss", "reason": payload.get("reason"),
            "reason_code": payload.get("reason_code"), "signal_key": payload.get("signal_key"),
            "command_id": payload.get("command_id")}


def feedback_confirm(handler, body):
    """Enqueue a dismissal or error report only as its preview built it from the caller's own notification.

    The payload hash is unkeyed, so a hashed payload alone proves nothing: the server builds the command again
    from ``notification_id`` (the signed-in staff member's notification, a signal citing that post or its
    extraction) and accepts nothing else. The generic task confirms never accept these commands."""
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    if (not isinstance(body, dict) or set(body) != {"notification_id", "payload", "payload_hash"}
            or not positive(body.get("notification_id"))):
        handler._error(400, "bad_confirmation")
        return
    import local_chat_requests
    command = {"payload": body["payload"], "payload_hash": body["payload_hash"]}
    error = local_chat_requests.confirmation_error(handler, command, FEEDBACK_CMDS)
    if error is None:
        from notify_cmds import _human_cmd_check
        # the chat cards' stricter gate: a reason, and a dismissal pins the signal generation it acted on
        error = "invalid_command" if _human_cmd_check(command["payload"]) else None
    if error is not None:
        handler._error(400, error)
        return
    payload = command["payload"]
    try:
        project_id, message_id = _notified_post(handler, body["notification_id"])
    except ValueError as exc:
        handler._error(404 if str(exc) == "not_found" else 400, fixed_code(exc))
        return
    except (OSError, sqlite3.Error):
        handler._error(503, "storage_unavailable")
        return

    def state_error(payload, view):
        error = verify_feedback_state(payload, view)
        if error:
            return error
        # The pinned signal or extraction is current, so a payload this notification cannot build is not its own.
        try:
            expected = _feedback_payload(handler, view.db, _feedback_body(body["notification_id"], payload),
                                         project_id, message_id)
        except ValueError:
            return "notification_mismatch"
        return None if expected == payload else "notification_mismatch"
    local_chat_requests.enqueue_confirmed(handler, payload, state_error, "notification_feedback")


def verify_feedback_state(payload, view) -> str | None:
    """Confirm-time check that the pinned signal generation or extraction is still the current one."""
    if payload.get("cmd") == "ops.signal_dismiss":
        from signal_store import pinned_signal, signal_content
        error, row, _ = pinned_signal(
            view.db, payload["signal_key"], payload["project_id"], payload["expected_signal_artifact_id"])
        if error:
            return error
        return None if signal_content(row["content"], row["project_id"]) is not None else "signal_corrupt"
    ref = _extract_ref(view.db, payload["project_id"], payload["message_id"])
    return None if ref is not None and ref["artifact_id"] == payload["artifact_id"] else "extraction_changed"


def renotify_urgent(db, snapshot, cfg, *, allowed=None, now=None):
    """Re-alert unconfirmed urgent MCS notifications and own-office requests under the chat cards' escalation rules.

    ``urgency_escalation`` decides everything (default off; ``shadow`` shows staff nothing). Whether a post
    still calls for a re-alert (current LLM verdict, QC veto, own-office request, anyone's confirmation,
    request or reply) and the wait, interval, count, daily cap and room cooldown come from notify_urgent, read
    on the published snapshot. Only recipients inside ``allowed`` who have opened no alert of the post and
    still have one listed (neither hidden nor snoozed) are re-alerted; the care board counts its own repeats,
    apart from the chat cards'."""
    import time
    import notify_urgent
    from homecare_store import transaction
    from mcs_view import View
    opts = notify_urgent.settings(cfg or {})
    if opts is None or opts["mode"] != "on":
        return 0
    now = time.time() if now is None else now
    state = homecare_notifications.urgent_repeat_state(db, now=now)
    posts = {key: post for key, post in state["posts"].items() if allowed is None or key[0] in allowed}
    req_state = homecare_notifications.request_repeat_state(db, now=now, lookback_s=notify_urgent.REQUEST_FRESH_S)
    req_posts = {
        key: post for key, post in req_state["posts"].items()
        if (allowed is None or key[0] in allowed) and key not in posts
    }
    if not posts and not req_posts:
        return 0

    def entry(post, round_no, at):
        return {"event_id": (post, round_no), "project_id": post[0], "state": "accepted",
                "created_at": at, "updated_at": at,
                "p": {"message_id": post[1], "hash": "", "stage": f"E2:{round_no}"}}
    history = [entry(r["post"], r["round"], r["at"]) for r in (*state["rounds"], *req_state["rounds"])]
    due = []
    due_requests = []
    view = View(snapshot)
    try:
        # Newest posts first, as on the chat cards, so older ones never use up the daily cap first.
        for key in sorted(posts, key=lambda key: key[1], reverse=True):
            stage, reason = notify_urgent.next_repeat(history, opts, project_id=key[0], message_id=key[1],
                                                      first_delivered_at=posts[key]["first_at"], now=now)
            if reason or notify_urgent.still_unhandled(view.db, cfg, key[1], now):
                continue
            round_no = int(stage.split(":", 1)[1])
            due.append((key, round_no))
            history.append(entry(key, round_no, now))
        for key in sorted(req_posts, key=lambda key: key[1], reverse=True):
            first_at = req_posts[key]["first_at"]
            if now < first_at + opts["request_after_min"] * 60 or now > first_at + notify_urgent.REQUEST_FRESH_S:
                continue
            stage, reason = notify_urgent.next_repeat(history, opts, project_id=key[0], message_id=key[1],
                                                      first_delivered_at=first_at, now=now)
            if reason:
                continue
            row = notify_urgent._current(view.db, key[1])
            if row is None or row["kind"] == "extract_v1" or row["urgency"] == "high":
                continue
            if not notify_urgent._own_office_request(view.db, cfg or {}, row):
                continue
            if notify_urgent._engagement(view.db, row, cfg or {}, now):
                continue
            round_no = int(stage.split(":", 1)[1])
            due_requests.append((key, round_no))
            history.append(entry(key, round_no, now))
    finally:
        view.close()
    emitted = 0
    for key, round_no in due:
        with transaction(db):
            emitted += len(homecare_notifications.emit_urgent_repeat_tx(db, posts[key], round_no, now=now))
    for key, round_no in due_requests:
        with transaction(db):
            emitted += len(homecare_notifications.emit_request_repeat_tx(db, req_posts[key], round_no, now=now))
    return emitted


def _read_bounded_json(path, max_bytes=1024 * 1024):
    """Read a non-PHI status JSON file safely, returning None when absent or unreadable."""
    if path is None:
        return None
    p = Path(path)
    try:
        st = p.stat()
        if st.st_size <= 0 or st.st_size > max_bytes:
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


# Keep legacy 402 and budget markers alongside the current Jev reasons.
# A stop on another cloud provider is not evidence of a Jev payment failure.
_JEV_ALERT_REASONS = (
    "semantic_jev_payment_required", "semantic_jev_budget_exceeded",
    "http_402", "HTTP 402", "402", "jev_402", "jev_budget", "jev_budget_exceeded", "jev_budget_exhausted",
)
_LEGACY_BUDGET_STATES = ("budget", "budget_exceeded", "budget_exhausted")


def _has_jev_budget_or_402(health):
    reasons = health.get("state_reasons")
    if isinstance(reasons, list) and any(reason in _JEV_ALERT_REASONS for reason in reasons):
        return True
    for key in ("jev", "cloud", "cloud_circuit"):
        section = health.get(key)
        if not isinstance(section, dict):
            continue
        for field in ("state", "reason", "last_error", "code", "status"):
            val = section.get(field)
            if val in _JEV_ALERT_REASONS or val in _LEGACY_BUDGET_STATES:
                return True
        if section.get("budget_exhausted") is True or section.get("http_402") is True:
            return True
    return False


def _data_dir(server):
    root = _root(server)
    if root is not None:
        return root / "data"
    status_path = getattr(server, "status_path", None)
    if status_path is not None:
        return Path(status_path).parent
    homecare = getattr(server, "homecare", None)
    if homecare is not None:
        return Path(homecare).parent
    return None


# Guidance for the room's paired failure kind, without any patient or room content:
# notifications can be mirrored outside the machine, so the texts never name anyone.
_AUTO_ARCHIVE_GUIDANCE = {
    "forbidden": "MCSが部屋から外された可能性があります。引き続き支援する場合は、MCSのアカウントを部屋に再招待してください。",
    "http_error": "部屋が削除された可能性があります。引き続き支援する場合は、部屋を再作成し利用者との紐付けをやり直してください。",
}
_AUTO_ARCHIVE_UNKNOWN = "参加状況を確認してください。"


def _auto_archive_alerts(live_db):
    """One alert per room the collector auto-archived after its review hold expired.

    The event rows stay in the ledger and the per-event dedupe key announces each exactly once,
    so a room restored and archived again is announced again while a re-read row stays silent.
    Rows that fail to parse are skipped: a later poll tries them again."""
    import artifact_content
    rows = live_db.execute(
        "SELECT content FROM artifacts WHERE kind='frontier_auto_archive_v1' "
        "ORDER BY artifact_id DESC LIMIT 100").fetchall()
    alerts = []
    for row in rows:
        try:
            event = json.loads(artifact_content.json_text(row["content"]))
        except (TypeError, ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        pid, at, reason = event.get("project_id"), event.get("at"), event.get("reason")
        if not (type(pid) is int and pid > 0 and type(at) in (int, float) and at > 0
                and (reason is None or (isinstance(reason, str) and reason in _AUTO_ARCHIVE_GUIDANCE))):
            continue
        guidance = _AUTO_ARCHIVE_GUIDANCE.get(reason, _AUTO_ARCHIVE_UNKNOWN)
        alerts.append({
            "code": "frontier_auto_archived",
            "severity": "important",
            "dedupe_key": f"sysalert:frontier_auto_archived:{pid}:{at}",
            "title": "【システム】一覧にない部屋をアーカイブしました",
            "summary": (f"長期間MCSの一覧に戻らなかった部屋をアーカイブしました。{guidance}"
                        "蓄積済みのデータは残っており、対象の利用者はまちそいで「アーカイブ」として表示されています。"
                        "部屋が一覧に復帰すれば自動的にアーカイブは解除され、収集が再開します。"),
        })
    return alerts


def collect_system_alerts(server, *, now=None):
    """Inspect health.json, local_chat_status.json and notification_holds for admin operational alerts."""
    alerts = []
    data_dir = _data_dir(server)

    health_path = getattr(server, "health_path", None) or (data_dir / "health.json" if data_dir else None)
    health = _read_bounded_json(health_path)
    if health is not None:
        reasons = health.get("state_reasons") if isinstance(health.get("state_reasons"), list) else []
        run_status = health.get("run_status")
        if run_status == "session_expired" or "session_expired" in reasons:
            alerts.append({
                "code": "mcs_session_expired",
                "severity": "urgent",
                "title": "【システム】MCS のログインが切れています",
                "summary": "MCS からの新着取得が止まっています。再ログインを行ってください。",
            })
        if run_status == "failed" or "run_failed" in reasons or health.get("collection") == "failed":
            alerts.append({
                "code": "mcs_collection_failed",
                "severity": "important",
                "title": "【システム】MCS の収集に失敗しました",
                "summary": "直近の収集が失敗しています。運用状況を確認してください。",
            })
        # The lane's episode is the local_llm_down reason code; health.json still carries
        # stall_marks.llm_down_since only so older readers keep their shape, always None.
        stall_marks = health.get("stall_marks")
        legacy_down = isinstance(stall_marks, dict) and stall_marks.get("llm_down_since") is not None
        if "local_llm_down" in reasons or legacy_down:
            alerts.append({
                "code": "llm_down",
                "severity": "important",
                "title": "【システム】LLM 解析が停止しています",
                "summary": "ローカル LLM への接続または処理が停止しています。稼働状況を確認してください。",
            })
        if _has_jev_budget_or_402(health):
            payment = "semantic_jev_payment_required" in reasons
            alerts.append({
                "code": "jev_budget_or_402",
                "severity": "important",
                "title": ("【システム】Jevの支払いエラー（402）。契約と残高を確認してください" if payment else
                          "【システム】クラウド LLM の予算上限または課金エラー（402）"),
                "summary": ("未処理分は後で解析します。処理済みの投稿で省略した外部確認は復旧後もそのままです。" if payment else
                            "クラウド LLM（Jev）の予算上限または 402 エラーにより解析が制限されています。設定と残高を確認してください。"),
            })

    status_path = getattr(server, "status_path", None) or (data_dir / "local_chat_status.json" if data_dir else None)
    status = _read_bounded_json(status_path)
    if status is not None:
        tls = status.get("tls")
        if isinstance(tls, dict):
            fails = tls.get("consecutive_failures")
            has_fail = (isinstance(fails, int) and fails > 0) or tls.get("state") in ("error", "failed") or bool(tls.get("last_error"))
            if has_fail:
                alerts.append({
                    "code": "tls_renew_failed",
                    "severity": "important",
                    "title": "【システム】HTTPS 証明書の更新に失敗しています",
                    "summary": "まちそいの TLS 証明書更新でエラーが続いています。Tailscale と証明書の状態を確認してください。",
                })

    import local_chat_homecare
    # A server without a live ledger has no notification outbox at all, and before the first
    # collection none was ever created, so there is nothing to check. Otherwise an unreadable
    # or too-slow read is never the same as "no holds": unknown send outcomes could be waiting,
    # so the admins get one distinct alert.
    if getattr(server, "live_ledger", None) is not None and not local_chat_homecare.before_first_collection(server):
        holds_unreadable = False
        live_db = _live_db(server)
        if live_db is None:
            holds_unreadable = True
        else:
            import time
            import sql_deadline
            try:
                sql_deadline.stop_at(live_db, time.monotonic() + 2.0, steps=1000, clock=time.monotonic)
                held_items, more = _retirement_rows(live_db, limit=5)
            except (OSError, sqlite3.Error, ValueError, RecursionError):
                held_items, more = [], False
                holds_unreadable = True
            # A failed read here loses only this poll's archive alerts; the events stay
            # recorded in the ledger and the next poll announces them. It is never the
            # holds check failing, so it must not raise the unreadable-holds alert.
            try:
                alerts.extend(_auto_archive_alerts(live_db))
            except (OSError, sqlite3.Error, ValueError, RecursionError):
                pass
            finally:
                sql_deadline.release(live_db)
                live_db.close()
            if held_items:
                count_text = f"{len(held_items)}+" if more else str(len(held_items))
                alerts.append({
                    "code": "notification_holds",
                    "severity": "important",
                    "title": f"【システム】送信結果不明の保留通知が {count_text} 件あります",
                    "summary": "送信結果が確認できていない運用通知が保留されています。運用画面から確認・取り下げを行ってください。",
                })
        # No paths, exception text or counts: the alert only says the check itself could not run.
        if holds_unreadable:
            alerts.append({
                "code": "notification_holds_unreadable",
                "severity": "important",
                "title": "【システム】送信結果が不明な通知の確認ができませんでした",
                "summary": "保留中の運用通知を読み取れませんでした。送信結果が不明な通知が残っていないか、運用画面と台帳の状態を確認してください。",
            })

    return alerts


def sync_system_alerts(db, server, *, now=None):
    """Collect operational anomalies and deliver deduplicated ``system_alert`` notifications to admins."""
    if server is None:
        return 0
    alerts = collect_system_alerts(server, now=now)
    if not alerts:
        return 0
    return homecare_notifications.sync_system_alerts(db, alerts, now=now)
