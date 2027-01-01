"""まちそいの依頼操作（人承認の preview・confirm・受領確認）と依頼一覧の閲覧を、認証済み職員だけに提供する。"""
import base64
import hmac
import json
import secrets
import sqlite3
from urllib.parse import parse_qs, urlencode

from homecare_records import record_id
import local_chat_access
import local_chat_homecare
import mcs_requests
import notify_levels
import patient_channels
import request_build
from mcs_util import canonical, payload_hash, positive, valid_hash
from operation_contract import NOTIFY_LEVEL_BATCH_MAX

CREATE_KEYS = frozenset({"action", "project_id", "source_message_id", "title", "assignee", "due_date", "reason",
                         "loop_artifact_id", "loop_match_confirmed"})
UPDATE_KEYS = frozenset({"action", "project_id", "request_id", "patch", "expected_revision", "expected_source_hash",
                         "reason", "loop_artifact_id", "loop_match_confirmed"})


def fixed_code(exc):
    """The error code of ``exc`` when it is a plain identifier, else ``bad_request``: no free text reaches the page."""
    code = str(exc)
    return code if code.isascii() and code.isidentifier() else "bad_request"


def project_error(server, project_id):
    """None when project_id is an authorized positive int, else the fixed error."""
    if not positive(project_id):
        return "bad_request"
    if server.allowed is not None and project_id not in server.allowed:
        return "project_not_allowed"
    return None


def _gate(handler, write=False):
    """None when a resident authenticated staff member may use the operations API,
    else the HTTP status to answer.  Normal launches do not carry the API at all
    (404 — nothing to probe); the inbox must be explicitly wired."""
    server = handler.server
    if not server.tailnet_host:
        return 404
    if handler.user is None or server.command_inbox is None or not server.command_inbox.is_dir():
        return 403
    if write and not handler._csrf_ok():
        return 403
    return None


def staff_actor(handler):
    """The command actor of the authenticated staff member; never taken from the request body."""
    return f"homecare:{handler.user['staff_id']}"


def signed_command_error(handler, body, commands, *, actor=None):
    """The fixed error of a confirmation body that is not an unchanged preview of one of ``commands``
    by this staff member (or ``actor``), else None.  Each operation adds its own payload checks after this one."""
    if not isinstance(body, dict) or set(body) != {"payload", "payload_hash"} or not isinstance(body["payload"], dict):
        return "bad_confirmation"
    payload, supplied = body["payload"], body["payload_hash"]
    if not valid_hash(supplied) or payload_hash(payload) != supplied:
        return "payload_hash_mismatch"
    if not isinstance(payload.get("cmd"), str) or payload["cmd"] not in commands:
        return "invalid_command"
    if payload.get("actor") != (actor or staff_actor(handler)):
        return "actor_mismatch"
    return None


def _input_error(handler, body):
    """The fixed error of a preview request, or None when its shape is acceptable."""
    if not isinstance(body, dict) or "actor" in body:
        # the actor is always the authenticated staff member, resolved server-side
        return "bad_request"
    action = body.get("action")
    keys = CREATE_KEYS if action == "create" else UPDATE_KEYS if action == "update" else None
    if keys is None or not set(body) <= keys:
        return "bad_request"
    error = project_error(handler.server, body.get("project_id")) or request_build.reason_error(body)
    if error is None and action == "create" and not positive(body.get("source_message_id")):
        error = "bad_source_message_id"
    if error is None and action == "update" and not positive(body.get("request_id")):
        error = "bad_request_id"
    return error


def _build(handler, view, body):
    """``(payload, loop candidate, error)`` of a previewed create or update, built only from the snapshot."""
    project_id = body["project_id"]
    if body["action"] == "create":
        source = request_build.source_row(view, project_id, body["source_message_id"])
        ref, candidate, error = request_build.loop_ref(body, view, project_id, body["source_message_id"])
        if error:
            return None, None, error
        return request_build.new_command(staff_actor(handler), body, project_id, "request.create",
                                         source_hash=source["content_hash"], loop_ref_value=ref), candidate, None
    current = request_build.current_request(view, project_id, body["request_id"])
    if "expected_revision" in body and body["expected_revision"] != current["revision"]:
        return None, None, "revision_conflict"
    if "expected_source_hash" in body and body["expected_source_hash"] != current["current_source_hash"]:
        return None, None, "source_changed"
    ref, candidate, error = request_build.loop_ref(body, view, project_id, current["source_message_id"])
    if error:
        return None, None, error
    return request_build.new_command(staff_actor(handler), body, project_id, "request.update",
                                     source_hash=current["current_source_hash"],
                                     revision=current["revision"], loop_ref_value=ref), candidate, None

EXTERNAL_KEYS = frozenset({"item", "channel", "reason", "note", "command_id", "target_kind", "signal_key",
                            "expected_signal_artifact_id", "loop_artifact_id", "request_id", "expected_revision", "message_id"})
EXTERNAL_CHANNELS = frozenset({"phone", "fax", "in_person", "other"})


def _external_payload(handler, view, body):
    """Build the pinned ops.handled_outside command of one durable inbox item."""
    if not isinstance(body, dict) or not set(body) <= EXTERNAL_KEYS or "actor" in body:
        raise ValueError("bad_request")
    item_id = body.get("item")
    if not isinstance(item_id, str) or len(item_id) != 32:
        raise ValueError("bad_item")
    if body.get("channel") not in EXTERNAL_CHANNELS:
        raise ValueError("bad_channel")
    if request_build.reason_error(body):
        raise ValueError(request_build.reason_error(body))
    row = view.db.execute(
        "SELECT item_id,source_key,kind,project_id,signal_key,message_id FROM followup_items "
        "WHERE item_id=? AND closed_at IS NULL", (item_id,)).fetchone()
    if row is None or (handler.server.allowed is not None and row["project_id"] not in handler.server.allowed):
        raise ValueError("item_not_found")
    fields = {"command_id": body.get("command_id"), "target_kind": None,
              "channel": body["channel"], "reason": body["reason"]}
    if body.get("note") is not None:
        fields["note"] = body.get("note")
    if row["kind"] in ("signal", "rx_period"):
        if not row["signal_key"] or body.get("target_kind") != "signal" \
                or body.get("signal_key") != row["signal_key"] \
                or not positive(body.get("expected_signal_artifact_id")):
            raise ValueError("bad_target")
        from signal_store import pinned_signal
        error, _, _ = pinned_signal(view.db, row["signal_key"], row["project_id"], body["expected_signal_artifact_id"])
        if error:
            raise ValueError(error)
        fields.update(target_kind="signal", signal_key=row["signal_key"],
                      expected_signal_artifact_id=body["expected_signal_artifact_id"])
    elif row["kind"] == "task":
        try:
            request_id = int((row["source_key"] or "").split(":", 1)[1])
        except (ValueError, IndexError, TypeError):
            raise ValueError("unsupported_target") from None
        if body.get("target_kind") != "task" or body.get("request_id") != request_id \
                or not positive(body.get("expected_revision")):
            raise ValueError("bad_target")
        current = view.db.execute("SELECT revision FROM requests WHERE request_id=? AND project_id=?",
                                  (request_id, row["project_id"])).fetchone()
        if current is None:
            raise ValueError("request_not_found")
        if current["revision"] != body["expected_revision"]:
            raise ValueError("request_changed")
        fields.update(target_kind="task", request_id=request_id,
                      expected_revision=body["expected_revision"])
    elif row["kind"] == "loop":
        try:
            loop_id = int((row["source_key"] or "").split(":", 1)[1])
        except (ValueError, IndexError, TypeError):
            raise ValueError("unsupported_target") from None
        if body.get("target_kind") != "loop" or body.get("loop_artifact_id") != loop_id:
            raise ValueError("bad_target")
        from request_loops import current_eligible_loop
        if current_eligible_loop(view.db, row["project_id"], loop_id) is None:
            raise ValueError("loop_not_current")
        fields.update(target_kind="loop", loop_artifact_id=loop_id)
    elif row["kind"] in ("mention", "urgent", "own_unreacted"):
        if not positive(row["message_id"]) or body.get("target_kind") != "message" \
                or body.get("message_id") != row["message_id"]:
            raise ValueError("bad_target")
        post = view.db.execute("SELECT message_id FROM messages WHERE message_id=? AND project_id=? "
                               "AND body_state='full'", (row["message_id"], row["project_id"])).fetchone()
        if post is None:
            raise ValueError("message_not_found")
        fields.update(target_kind="message", message_id=row["message_id"])
    else:
        raise ValueError("unsupported_target")
    payload = request_build.command_base(staff_actor(handler), fields, row["project_id"], "ops.handled_outside")
    payload.update({key: value for key, value in fields.items() if key != "command_id"})
    import mcs_requests
    error = mcs_requests.validate(payload)
    if error:
        raise ValueError(error)
    return payload


def external_preview(handler, body):
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    try:
        with handler._view() as view:
            payload = _external_payload(handler, view, body)
    except ValueError as exc:
        handler._error(400, fixed_code(exc))
        return
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    if not handler._audit("view", "external_preview", project_id=payload["project_id"], outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"operation": "handled_outside", "phase": "preview", "payload": payload,
                        "payload_hash": payload_hash(payload)})


def verify_external_state(payload, view) -> str | None:
    """Confirm-time target state check with the same fixed errors as command application."""
    target = payload.get("target_kind")
    project_id = payload.get("project_id")
    if target == "signal":
        from signal_store import pinned_signal
        return pinned_signal(view.db, payload["signal_key"], project_id, payload["expected_signal_artifact_id"])[0]
    if target == "task":
        row = view.db.execute("SELECT status,revision FROM requests WHERE request_id=? AND project_id=?",
                              (payload["request_id"], project_id)).fetchone()
        if row is None:
            return "request_not_found"
        if row["status"] not in ("open", "in_progress"):
            return "request_not_open"
        return None if row["revision"] == payload["expected_revision"] else "request_changed"
    if target == "message":
        row = view.db.execute("SELECT 1 FROM messages WHERE message_id=? AND project_id=? AND body_state='full'",
                              (payload["message_id"], project_id)).fetchone()
        return None if row else "message_not_found"
    from request_loops import current_eligible_loop
    return None if current_eligible_loop(view.db, project_id, payload["loop_artifact_id"]) else "loop_not_current"


def preview(handler, body):
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    error = _input_error(handler, body)
    if error is not None:
        handler._error(400, error)
        return
    try:
        with handler._view() as view:
            payload, candidate, error = _build(handler, view, body)
    except ValueError as exc:
        handler._error(400, fixed_code(exc))
        return
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    if error is not None:
        handler._error(400, error)
        return
    # The preview is built from this patient's thread (source hash, loop candidate): like every other
    # patient-scoped answer of a resident session it is shown only once the access log has it.
    if not handler._audit("view", "request_preview", project_id=body["project_id"], outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    answer = {"operation": "request", "phase": "preview", "payload": payload, "payload_hash": payload_hash(payload)}
    if payload.get("loop_ref") is not None and candidate is not None:
        answer["loop_candidate"] = candidate
    handler._json(200, answer)


# Commands the task, notify-level and off-MCS confirms enqueue. A notification's reasoned dismissal or error
# report has its own confirm (local_chat_notifications.feedback_confirm), bound to its preview notification.
CONFIRM_CMDS = ("request.create", "request.update", "ops.handled_outside", "ops.patient_notify_level_set",
                "ops.patient_notify_level_batch")
NOTIFY_LEVEL_KEYS = frozenset({"project_id", "level", "reason", "review_after_days", "command_id"})
NOTIFY_LEVEL_BATCH_KEYS = NOTIFY_LEVEL_KEYS - {"project_id"} | {"project_ids", "quiet_checks"}


def _notify_level_payload(handler, view, body):
    """Build the validated ops.patient_notify_level_set command from one preview body."""
    if not isinstance(body, dict) or not set(body) <= NOTIFY_LEVEL_KEYS or "actor" in body:
        raise ValueError("bad_request")
    error = project_error(handler.server, body.get("project_id")) or request_build.reason_error(body)
    if error is not None:
        raise ValueError(error)
    row = view.db.execute("SELECT project_id FROM patients WHERE project_id=?",
                          (body["project_id"],)).fetchone()
    if row is None:
        raise ValueError("project_not_found")
    return _with_level(request_build.command_base(
        staff_actor(handler), body, body["project_id"], "ops.patient_notify_level_set"), body)


def _with_level(payload, body):
    """Add the level, its reason and review date to one command, then validate it like the runner will."""
    payload["level"] = body.get("level")
    payload["reason"] = body["reason"]
    if "review_after_days" in body and body["review_after_days"] is not None:
        payload["review_after_days"] = body["review_after_days"]
    error = mcs_requests.validate(payload)
    if error:
        raise ValueError(error)
    return payload


def _notify_level_batch(handler, view, body):
    """The command that changes many rooms, and what the confirmation must show for each of them."""
    if not isinstance(body, dict) or not set(body) <= NOTIFY_LEVEL_BATCH_KEYS:
        raise ValueError("bad_request")
    ids = body.get("project_ids")
    if not isinstance(ids, list) or not 0 < len(ids) <= NOTIFY_LEVEL_BATCH_MAX or not all(map(positive, ids)) \
            or len(set(ids)) != len(ids):
        raise ValueError("bad_project_ids")
    error = next(filter(None, (project_error(handler.server, project) for project in ids)), None) \
        or request_build.reason_error(body)
    if error is not None:
        raise ValueError(error)
    marks = ",".join("?" for _ in ids)
    names = dict(view.db.execute(f"SELECT project_id,patient_name FROM patients WHERE project_id IN ({marks})",
                                 ids).fetchall())
    if len(names) != len(ids):
        raise ValueError("project_not_found")
    current = notify_levels.current_changes(view.db, ids)
    payload = request_build.command_base(staff_actor(handler), body, ids[0], "ops.patient_notify_level_batch")
    payload["entries"] = [{"project_id": project, "expected_change_id": current.get(project, (0,))[0]}
                          for project in ids]
    if "quiet_checks" in body:
        checks = body["quiet_checks"]
        if not isinstance(checks, list) or len(checks) != len(ids) or not all(map(valid_hash, checks)):
            raise ValueError("bad_request")
        payload["quiet_guard"] = payload_hash(checks)
    _with_level(payload, body)
    if len(canonical(payload)) > mcs_requests.MAX_COMMAND_BYTES:
        raise ValueError("command_too_large")
    return payload, [{"project_id": project, "patient_name": names[project],
                      "notify_level": current[project][1] if project in current else None} for project in ids]


def _projects(payload):
    """Every room one confirmed command touches."""
    return [entry["project_id"] for entry in payload["entries"]] if "entries" in payload else [payload.get("project_id")]


_RECHECK_REASON = "患者の背景情報の解析保留を確認し、再点検を依頼"
_RECHECK_CMD = "ops.patient_context_recheck"


def _recheck_denied(handler):
    # An office administrator in the authenticated workspace. Never the general request confirm.
    denied = _gate(handler, write=True)
    if denied:
        return denied
    if (handler.server.allowed is not None or getattr(handler.server, "read_only", False)
            or not handler.user.get("admin") or handler.server.live_ledger is None):
        return 403
    return None


def _recheck_plan(view, project, generation):
    import time

    import mcs_queries
    from mcs_util import load_config_checked
    import patient_context_recheck

    if not isinstance(generation, str) or not generation or generation != view.meta.get("generation_id"):
        return "snapshot_changed", None
    if not patient_channels.eligible(mcs_queries.patient_context_scope(view.db, project) or {}):
        return "patient_out_of_scope", None
    try:
        cfg = load_config_checked(wait=False)
    except (OSError, ValueError):
        return "config_unreadable", None
    plan = patient_context_recheck.preview(view.db, project, cfg=cfg, now=time.time())
    return plan["refusal"], plan


def context_recheck_preview(handler, body):
    """Offer the administrator a count-only preview for one patient room without releasing anything."""
    denied = _recheck_denied(handler)
    if denied:
        handler._send(denied)
        return
    if not isinstance(body, dict) or set(body) != {"project_id", "generation_id"} or not positive(body["project_id"]):
        handler._error(400, "bad_request")
        return
    project = body["project_id"]
    try:
        with handler._view() as view:
            error, plan = _recheck_plan(view, project, body["generation_id"])
    except (OSError, sqlite3.Error, ValueError):
        handler._error(503, "snapshot_unavailable")
        return
    if not handler._audit("view", "context_recheck_preview", project_id=project, outcome="refused" if error else "ok"):
        handler._error(503, "access_log_unavailable")
        return
    if error:
        handler._error(409, error)
        return
    payload = request_build.command_base(staff_actor(handler), {}, project, _RECHECK_CMD)
    payload.update(reason=_RECHECK_REASON, preview_hash=plan["preview_hash"])
    handler._json(200, {"operation": "patient_context_recheck", "phase": "preview",
                        "generation_id": body["generation_id"], "rows": plan["rows"], "released": plan["released"],
                        "other_patients": plan["other_patients"], "unreadable_rows": plan["unreadable_rows"],
                        "payload": payload, "payload_hash": payload_hash(payload)})


def context_recheck_confirm(handler, body):
    """Recheck role, patient, publication generation and approved targets before the receipt writer."""
    denied = _recheck_denied(handler)
    if denied:
        handler._send(denied)
        return
    if not isinstance(body, dict) or set(body) != {"payload", "payload_hash", "generation_id"}:
        handler._error(400, "bad_confirmation")
        return
    command = {k: body[k] for k in ("payload", "payload_hash")}
    error = confirmation_error(handler, command, (_RECHECK_CMD,))
    if error or command["payload"].get("reason") != _RECHECK_REASON:
        handler._error(400, error or "bad_reason")
        return

    def changed(payload, view):
        try:
            refusal, plan = _recheck_plan(view, payload["project_id"], body["generation_id"])
        except ValueError:
            return "snapshot_unavailable"
        if refusal:
            return refusal
        return "preview_changed" if payload["preview_hash"] != plan["preview_hash"] else None

    enqueue_confirmed(handler, command["payload"], changed, "patient_context_recheck")


def notify_level_preview(handler, body):
    """Build and audit a preview for changing one authorized patient's notification level."""
    _preview_level(handler, body, "patient_notify_level_set", "notify_level_preview",
                   lambda view: (_notify_level_payload(handler, view, body), None))


def notify_level_batch_preview(handler, body):
    """Build and audit a preview for changing the notification level of many authorized rooms at once."""
    _preview_level(handler, body, "patient_notify_level_batch", "notify_level_batch_preview",
                   lambda view: _notify_level_batch(handler, view, body))


def _preview_level(handler, body, operation, kind, build):
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    try:
        with handler._view() as view:
            payload, rooms = build(view)
    except ValueError as exc:
        handler._error(400, fixed_code(exc))
        return
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    projects = _projects(payload)
    if not handler._audit("view", kind, project_id=projects[0] if len(projects) == 1 else None,
                          patients=projects, outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"operation": operation, "phase": "preview",
                        "payload": payload, "payload_hash": payload_hash(payload),
                        **({"rooms": rooms} if rooms is not None else {})})


def _state_error(payload, view):
    if payload["cmd"] == "ops.handled_outside":
        return verify_external_state(payload, view)
    if payload["cmd"] == "ops.patient_notify_level_set":
        row = view.db.execute("SELECT 1 FROM patients WHERE project_id=?", (payload["project_id"],)).fetchone()
        return None if row else "project_not_found"
    if payload["cmd"] == "ops.patient_notify_level_batch":
        # A room missing from this snapshot, or one whose level moved since the preview, stops the whole batch.
        ids = _projects(payload)
        marks = ",".join("?" for _ in ids)
        if view.db.execute(f"SELECT count(*) FROM patients WHERE project_id IN ({marks})", ids).fetchone()[0] != len(ids):
            return "project_not_found"
        current = notify_levels.current_changes(view.db, ids)
        moved = any(current.get(entry["project_id"], (0,))[0] != entry["expected_change_id"]
                    for entry in payload["entries"])
        return "notify_level_changed" if moved else None
    return request_build.verify_request_state(payload, view, payload["project_id"])


def confirmation_error(handler, body, commands=CONFIRM_CMDS):
    """The fixed error of a confirm body, or None: its hash, one of ``commands``, the signed-in actor, the scope."""
    error = signed_command_error(handler, body, commands)
    if error is not None:
        return error
    payload = body["payload"]
    if mcs_requests.validate(payload):
        return "invalid_command"
    return next(filter(None, (project_error(handler.server, project) for project in _projects(payload))), None)


def confirm(handler, body):
    denied = _gate(handler, write=True)
    if denied:
        handler._send(denied)
        return
    error = confirmation_error(handler, body)
    if error is not None:
        handler._error(400, error)
        return
    payload = body["payload"]
    operation = ("handled_outside" if payload["cmd"] == "ops.handled_outside"
                 else payload["cmd"].removeprefix("ops.") if payload["cmd"].startswith("ops.patient_notify_level_")
                 else "request")
    enqueue_confirmed(handler, payload, _state_error, operation)


def enqueue_confirmed(handler, payload, state_error, operation):
    """Re-check a confirmed payload on the snapshot, record it in the access log, then enqueue it."""
    try:
        with handler._view() as view:
            error = state_error(payload, view)
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    if error:
        handler._error(409, error)
        return
    # The operation is first a fact in the access log; an operation that cannot be
    # recorded is never enqueued.  No title, reason or body — kind and project only.
    projects = _projects(payload)
    room = {"project_id": projects[0]} if len(projects) == 1 else {"project_id": None, "patients": projects}
    if not handler._audit("command", payload["cmd"], **room, outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        receipt = mcs_requests.enqueue(payload, str(handler.server.command_inbox))
    except (OSError, ValueError):
        handler._audit("command", payload["cmd"], **room, outcome="enqueue_failed")
        handler._error(503, "enqueue_failed")
        return
    handler._json(200, {"operation": operation, "phase": "confirm", "receipt": receipt})


def receipt(handler, query):
    """The authoritative outcome of one enqueued command, from the live ledger only."""
    denied = _gate(handler)
    if denied or handler.server.live_ledger is None:
        handler._send(denied or 404)
        return
    parts = parse_qs(query)
    command_id = (parts.get("command_id") or [""])[0]
    digest = (parts.get("payload_hash") or [""])[0]
    result = request_build.lookup_command_receipt(handler.server.live_ledger, command_id, digest)
    project = None
    if "project_id" in result:
        # A stored receipt belongs to one patient's room: the same scope as every other
        # patient-scoped answer.
        project = result.pop("project_id")
        if project is None:
            # A projectless command (a settings change, the daily closing) is an office-wide
            # operation: only the office-wide admin who may launch one reads its outcome.
            if handler.server.allowed is not None or not handler.user.get("admin"):
                handler._error(403, "forbidden")
                return
        else:
            error = project_error(handler.server, project)
            if error is not None:
                handler._error(400, error)
                return
    # A result query is a view under the compliance contract: it is answered only
    # once the access log has it, and never when the log cannot be written.
    if not handler._audit("view", "ops_receipt", project_id=project,
                          patients=[project] if project is not None else (), outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"receipt": result})


def read(handler, query):
    """The requests read model for one authorized channel — resident sessions only,
    recorded in the access log like every other patient-scoped read."""
    if not handler.server.tailnet_host or handler.user is None:
        handler._send(404)
        return
    try:
        parts = parse_qs(query, keep_blank_values=True, max_num_fields=10)
        project = record_id(local_chat_homecare.one_param(parts, "project"))
        requested = local_chat_homecare.one_param(parts, "request_id")
        request_id = record_id(requested) if requested is not None else None
        status = local_chat_homecare.one_param(parts, "status") or None
        cursor = local_chat_homecare.one_param(parts, "cursor") or None
    except ValueError:
        handler._error(400, "bad_request")
        return
    error = project_error(handler.server, project)
    if error is not None:
        handler._error(400, error)
        return
    try:
        local_chat_homecare.refresh_import(handler.server)
        with handler._view() as view:
            view.separate_projects = local_chat_homecare.channel_exclusions(
                getattr(handler.server, "homecare", None), view=view, allowed=handler.server.allowed, project=project)
            projects = patient_channels.view_projects(view, handler.server.allowed, project)
            result = view.read("requests", project=project, request_id=request_id, status=status, cursor=cursor,
                               **({"channel_projects": projects} if len(projects) > 1 else {}))
    except ValueError as exc:
        handler._error(400, fixed_code(exc))
        return
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    if not handler._audit("view", "requests", project_id=project, patients=list(projects), outcome="ok"):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, result)


_READ_ALL_KEYS = frozenset({"status", "assignee", "mine", "limit", "cursor"})
_READ_ALL_LIMIT = 200
_CURSOR_KEY = secrets.token_bytes(32)
_CURSOR_CHANGED = "cursor_scope_or_generation_changed"


def _read_all_context(handler, view, status, assignee, mine, limit):
    """Bind a continuation to the resolved filters, visible scope, staff identity and immutable snapshot."""
    allowed = handler.server.allowed
    return {"kind": "requests-all", "status": status or "", "assignee": assignee, "mine": mine == "1",
            "staff_id": handler.user.get("staff_id"), "scope": None if allowed is None else sorted(allowed),
            "generation_id": view.meta.get("generation_id"), "generated_at": view.meta.get("generated_at"),
            "limit": limit}


def _read_all_mac(context, position):
    return hmac.digest(_CURSOR_KEY, canonical({"context": context, "position": position}), "sha256").hex()


def _read_all_token(context, row):
    position = [1 if row["due_date"] is None else 0, row["due_date"], row["request_id"]]
    key = base64.urlsafe_b64encode(json.dumps(position, separators=(",", ":")).encode()).decode()
    return key + "." + _read_all_mac(context, position)


def _read_all_position(token, context):
    """Return the keyset position or fail closed: a moved/foreign continuation is never reinterpreted."""
    if not token.isascii() or len(token) > 512:
        raise ValueError("bad_request")
    key, dot, mac = token.rpartition(".")
    if not dot or not key or not mac:
        raise ValueError("bad_request")
    try:
        position = json.loads(base64.urlsafe_b64decode(key.encode()))
    except ValueError:
        raise ValueError("bad_request") from None
    if (not isinstance(position, list) or len(position) != 3 or position[0] not in (0, 1)
            or (position[1] is not None and not isinstance(position[1], str))
            or position[0] == 0 and not position[1]
            or position[0] == 1 and position[1] is not None
            or type(position[2]) is not int or position[2] <= 0):
        raise ValueError("bad_request")
    if not hmac.compare_digest(_read_all_mac(context, position), mac):
        raise ValueError(_CURSOR_CHANGED)
    return position



def read_all(handler, query):
    """Cross-patient MCS requests list (mytasks equivalent) within server.allowed, with assignee filter."""
    if not handler.server.tailnet_host:
        handler._send(404)
        return
    if handler.user is None:
        handler._send(403)
        return
    try:
        parts = parse_qs(query, keep_blank_values=True, max_num_fields=10)
    except ValueError:
        # More fields than the ceiling aborts parsing before any answer was sent.
        handler._error(400, "bad_request")
        return
    if set(parts) - _READ_ALL_KEYS or ("cursor" in parts and any(len(values) != 1 for values in parts.values())):
        handler._error(400, "bad_request")
        return
    status = (parts.get("status") or [""])[0].strip() or None
    if status is not None and status not in (*mcs_requests.STATUSES, "active"):
        handler._error(400, "bad_status")
        return
    assignee = (parts.get("assignee") or [""])[0].strip()
    if len(assignee) > 120:
        handler._error(400, "bad_request")
        return
    mine = (parts.get("mine") or [""])[0].strip()
    if mine not in ("", "0", "1"):
        handler._error(400, "bad_request")
        return
    if mine == "1":
        assignee = (handler.user.get("name") or "").strip()
    limit_raw = (parts.get("limit") or ["100"])[0].strip()
    if not (limit_raw.isascii() and limit_raw.isdigit()) or not 1 <= int(limit_raw) <= _READ_ALL_LIMIT:
        handler._error(400, "bad_request")
        return
    limit = int(limit_raw)
    cursor = (parts.get("cursor") or [""])[0].strip()
    if handler.server.allowed is not None and not handler.server.allowed:
        # An empty scope cannot have issued a continuation. Keep the first-page empty response only.
        if cursor:
            handler._error(400, _CURSOR_CHANGED)
            return
        if not handler._audit("view", "requests_all", project_id=None, patients=[], outcome="ok"):
            handler._error(503, "access_log_unavailable")
            return
        handler._json(200, {"items": [], "truncated": False, "next_cursor": None})
        return
    try:
        from notify_task_views import assignee_matches
        local_chat_homecare.refresh_import(handler.server)
        with handler._view() as view:
            context = _read_all_context(handler, view, status, assignee, mine, limit)
            try:
                position = _read_all_position(cursor, context) if cursor else None
            except ValueError as exc:
                handler._error(400, fixed_code(exc))
                return
            sql = (
                "SELECT r.request_id, r.project_id, p.patient_name, r.source_message_id, r.title, "
                "r.assignee, r.due_date, r.status, r.revision, r.created_at, r.updated_at, "
                f"{mcs_requests.SOURCE_STATE_SQL} AS source_state "
                "FROM requests r "
                "JOIN patients p ON p.project_id = r.project_id "
                "LEFT JOIN messages m ON m.message_id = r.source_message_id AND m.project_id = r.project_id "
                "WHERE 1=1"
            )
            params = []
            if handler.server.allowed is not None:
                import scope_temp
                sql += (" AND r.project_id IN (SELECT project_id FROM "
                        + scope_temp.project_table(view.db, sorted(handler.server.allowed)) + ")")
            if status == "active":
                sql += " AND r.status IN ('open', 'in_progress')"
            elif status is not None:
                sql += " AND r.status = ?"
                params.append(status)
            if position:
                rank, due_date, request_id = position
                sql += (" AND ((r.due_date IS NULL) > ?"
                        " OR ((r.due_date IS NULL) = ? AND r.due_date > ?)"
                        " OR ((r.due_date IS NULL) = ?"
                        " AND (r.due_date = ? OR (r.due_date IS NULL AND ? IS NULL)) AND r.request_id < ?))")
                params.extend((rank, rank, due_date, rank, due_date, due_date, request_id))
            sql += " ORDER BY r.due_date IS NULL, r.due_date ASC, r.request_id DESC"
            if not assignee:
                sql += " LIMIT ?"
                params.append(limit + 1)
            # No SQL LIMIT with an assignee filter: iterate the cursor so the first
            # limit + 1 matches suffice instead of materializing every row in scope.
            rows = view.db.execute(sql, params)
            items = []
            truncated = False
            for row in rows:
                if assignee and not assignee_matches(row["assignee"], assignee):
                    continue
                if len(items) >= limit:
                    truncated = True
                    break
                items.append(dict(row))
            snapshot = view.meta
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    patients = list(dict.fromkeys(row["project_id"] for row in items))
    # The filters this read settled on, not the raw query: it trims values and lets "mine" replace the assignee.
    applied = urlencode({"status": status or "", "mine" if mine == "1" else "assignee": "1" if assignee else ""})
    if not handler._audit("view", "requests_all", outcome="ok",
                          **local_chat_access.fields("requests_all", applied, None, patients)):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, {"snapshot": snapshot, "items": items, "truncated": truncated,
                        "next_cursor": _read_all_token(context, items[-1]) if truncated else None})
