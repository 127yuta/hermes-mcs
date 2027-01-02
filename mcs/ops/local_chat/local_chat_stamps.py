"""まちそいから職員が承認したスタンプ操作を検証して取込口へ渡し、その結果を答える。"""
import json
import re
import sqlite3
import time
import uuid

import local_chat_rounds
import mcs_account
import mcs_util
import notify_spool
import operation_contract
import round_batch_guard
import stamp_contract
import stamp_write
from local_chat_requests import staff_actor
from snapshot_access import snapshot_meta

STAMP_FIELDS = frozenset({"project_id", "message_id", "op", "reaction_type", "reason", "generation_id"})
STAMP_BATCH_FIELDS = frozenset({"items", "reason", "generation_id"})
STAMP_BATCH_CANCEL_FIELDS = frozenset({"batch_command_id", "reason"})
_STATUS_QUERY = re.compile(r"id=([0-9a-fA-F-]{36})")


def _stamp_config():
    """Use the same read for the session and the queue, distinguishing unreadable settings from defaults."""
    cfg, state = mcs_util.config_read_state(mcs_util.CONF_PATH)
    return cfg if state in ("read", "missing") else None


def available(handler):
    """``True`` when this staff member may send stamps, or the fixed reason the buttons
    stay disabled: the intake, configuration or operator is unavailable."""
    cmd_int = handler.server.cmd_int
    # The intake is wired only for a resident (--tailnet-host) launch, whose answers all have a staff session.
    if cmd_int is None or not cmd_int.is_dir():
        return "intake_unavailable"
    try:
        cfg = _stamp_config()
    except Exception:
        # An unreadable or inconsistent configuration must never cost the session answer
        # itself — the screen depends on it.  Stamps simply stay disabled.
        return "config_unreadable"
    problem = stamp_write.local_send_problem(cfg, staff_actor(handler))
    if problem == "unavailable":
        return "config_unreadable"
    return problem if problem else True


def _receipt_state(receipt):
    """The page's answer for one stamp receipt: confirmed, rejected (with its error) or unknown."""
    state = receipt.get("stamp_state")
    if state in ("confirmed", "rejected", "queued"):
        answer = state
    elif receipt.get("outcome") == "rejected":
        answer = "rejected"
    else:
        answer = "unknown"
    out = {"state": answer}
    if answer == "rejected":
        error = receipt.get("stamp_error") if isinstance(receipt.get("stamp_error"), str) else receipt.get("error")
        if isinstance(error, str):
            out["error"] = error
            if error == "stamp_account_mismatch" and receipt.get("stamp_account_check") in ("unverified", "mismatch"):
                out["stamp_account_check"] = receipt["stamp_account_check"]
    return out


def _audit_status(handler, project_id=None):
    if not handler.server.tailnet_host:
        return True
    pid = project_id if type(project_id) is int else None
    return handler._audit("view", "stamp_status", project_id=pid,
                          patients=[pid] if pid is not None else (), outcome="ok")


def status(handler, query):
    """The recorded outcome of one queued local stamp operation.

    The receipt file under cmd_results is the same publication the chat transports
    consume; reading it never interferes.  ``queued`` is the absence of a result —
    the intake file may still wait for its drain.  Answers are one of
    送信確認済み (confirmed) / 結果不明 (unknown) / 拒否 (rejected) / queued."""
    if handler.user is None and handler.server.tailnet_host:
        handler._send(403)
        return
    match = _STATUS_QUERY.fullmatch(query or "")
    try:
        command_id = str(uuid.UUID(match.group(1))) if match else None
    except ValueError:
        command_id = None
    if command_id is None:
        handler._error(400, "bad_request")
        return

    def unavailable(state="unknown"):
        if not _audit_status(handler):
            handler._error(503, "access_log_unavailable")
            return
        handler._json(200, {"state": state})

    if handler.server.cmd_int is None:
        return unavailable()
    try:
        raw = (handler.server.cmd_int.parent / "cmd_results" / (command_id + ".json")).read_bytes()
        receipt = json.loads(raw)
    except FileNotFoundError:
        return unavailable("queued")
    except (OSError, ValueError, RecursionError):
        return unavailable()
    if not isinstance(receipt, dict):
        return unavailable()
    project_id = receipt.get("project_id")
    if handler.server.allowed is not None and project_id is not None:
        if type(project_id) is not int or project_id not in handler.server.allowed:
            handler._error(403, "project_not_allowed")
            return
    actor = receipt.get("actor")
    if actor is not None and handler.user is not None:
        is_admin = bool(handler.user.get("admin"))
        if not is_admin and actor != staff_actor(handler):
            handler._error(403, "actor_mismatch")
            return
    if not _audit_status(handler, project_id):
        handler._error(503, "access_log_unavailable")
        return
    handler._json(200, _receipt_state(receipt))


def _body_valid(body):
    return (mcs_util.positive(body.get("project_id")) and mcs_util.positive(body.get("message_id"))
            and mcs_util.valid_text(body.get("reason"), 200) and stamp_contract.operation_error(body) is None)


def _command(handler, snap, body, account):
    """``(intake request, None)`` built from the snapshot's evidence, or ``(None, fixed error)``."""
    pid, mid, op = body["project_id"], body["message_id"], body["op"]
    allowed = handler.server.allowed
    if allowed is not None and pid not in allowed:
        return None, "stamp_target_invalid"
    # A stale page must not approve a changed post or cancel a different own stamp.
    meta = snapshot_meta(snap)
    if not meta["published"]:
        return None, "snapshot_unavailable"
    if body.get("generation_id") != meta["generation_id"]:
        return None, "stamp_snapshot_changed"
    # The same target check (post of this unarchived patient) the drain re-runs on the live ledger.
    own, error = stamp_write.live_post_state(snap, {"project_id": pid, "message_id": mid})
    if error is not None:
        return None, error
    row = snap.execute("SELECT content_hash, body_state FROM messages WHERE message_id=?", (mid,)).fetchone()
    if row["body_state"] != "full" or not isinstance(row["content_hash"], str) or len(row["content_hash"]) != 64:
        return None, "stamp_target_invalid"
    if own["state"] != "observed":
        return None, "stamp_observation_required"
    if op == "cancel" and own["type"] is None:
        return None, "stamp_own_changed"
    now = time.time()
    req = {"version": 1, "cmd": "ops.mcs_reaction_local",
           "command_id": str(uuid.uuid4()), "actor": staff_actor(handler), "human_confirmed": True,
           "project_id": pid, "message_id": mid, "mcs_user_id": account,
           "source_hash": row["content_hash"], "reason": body["reason"].strip(), "op": op,
           "confirmed_at": now,
           "expected_own": {"type": own["type"], "observed_at": own["observed_at"]}}
    if op == "add":
        req["reaction_type"] = body["reaction_type"]
    common = {"version", "cmd", "command_id", "actor", "human_confirmed", "project_id"}
    invalid = operation_contract.validate_ops(req, common)
    return (None, invalid) if invalid else (req, None)


def queue(handler, body):
    """Queue one stamp operation an authenticated staff member approved on the resident screen.

    The browser names the displayed generation, target, operation and reason.  The actor is the
    session's staff member, the account the configured execution account, and the evidence
    (source hash, own-stamp observation) is read on the server from the snapshot — never
    from what the page sends.  The answer is the queued state, never a sent one."""
    server = handler.server
    if not server.tailnet_host or handler.user is None or not handler._csrf_ok():
        handler._send(403)
        return
    if server.cmd_int is None or not server.cmd_int.is_dir():
        handler._error(503, "stamp_unavailable")
        return
    if not isinstance(body, dict) or body.keys() - STAMP_FIELDS:
        handler._error(400, "bad_request")
        return
    cfg = _stamp_config()
    if cfg is None:
        handler._error(503, "config_unreadable")
        return
    account = mcs_account.account_user_id(cfg)
    if account is None or not stamp_write.enabled_local(cfg, staff_actor(handler)):
        handler._error(403, "stamp_not_allowed")
        return
    if not _body_valid(body):
        handler._error(400, "bad_request")
        return
    if server.snapshot is None:
        handler._send(404)
        return
    try:
        snap = local_chat_rounds.open_readonly_sqlite(server.snapshot)
        try:
            snap.execute("BEGIN")
            req, error = _command(handler, snap, body, account)
        finally:
            snap.close()
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    if error is not None:
        handler._error(503 if error == "snapshot_unavailable" else 400, error)
        return
    pid = body["project_id"]
    if not handler._audit("stamp", "ops.mcs_reaction_local", project_id=pid, outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        notify_spool.publish_file(str(server.cmd_int), req["command_id"] + ".json",
                                  json.dumps(req, ensure_ascii=False).encode())
    except OSError:
        handler._audit("stamp", "ops.mcs_reaction_local", project_id=pid, outcome="enqueue_failed")
        # Directory sync can fail after the rename, even after the consumer took the file.
        # No error code: older clients treat a 5xx with one as a definite refusal and unlock.
        handler._json(503, {"outcome": "unknown", "command_id": req["command_id"]})
        return
    handler._json(200, {"outcome": "queued", "command_id": req["command_id"]})


def _batch_body_valid(body):
    items = body.get("items")
    if not isinstance(items, list) or not items or len(items) > stamp_write.MAX_BATCH_ENTRIES:
        return False
    targets = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"project_id", "message_id"} \
                or not mcs_util.positive(item.get("project_id")) or not mcs_util.positive(item.get("message_id")):
            return False
        key = (item["project_id"], item["message_id"])
        if key in targets:
            return False
        targets.add(key)
    return mcs_util.valid_text(body.get("reason"), 200)


def _batch_command(handler, snap, body, account):
    """Build the projectless batch command and per-post evidence in one snapshot transaction."""
    entries = []
    confirmed_at = time.time()
    for item in body["items"]:
        mention = snap.execute(
            "SELECT 1 FROM followup_items WHERE project_id=? AND message_id=? AND kind IN ("
            + ",".join("?" for _ in round_batch_guard.BATCHABLE_KINDS) + ") AND closed_at IS NULL LIMIT 1",
            (item["project_id"], item["message_id"], *sorted(round_batch_guard.BATCHABLE_KINDS))).fetchone()
        if mention is None or round_batch_guard.entry_error(snap, item["project_id"], item["message_id"]) is not None:
            return None, "batch_forbidden_kind"
        single = {"project_id": item["project_id"], "message_id": item["message_id"],
                  "op": "add", "reaction_type": "accepted", "reason": body["reason"],
                  "generation_id": body["generation_id"]}
        child, error = _command(handler, snap, single, account)
        if error is not None:
            return None, error
        child["confirmed_at"] = confirmed_at
        entries.append({"entry_command_id": child["command_id"], "project_id": child["project_id"],
                        "message_id": child["message_id"], "source_hash": child["source_hash"],
                        "expected_own": dict(child["expected_own"])})
    req = {"version": 1, "cmd": stamp_write.BATCH_CMD,
           "command_id": str(uuid.uuid4()), "actor": staff_actor(handler), "human_confirmed": True,
           "mcs_user_id": account, "op": "add", "reaction_type": "accepted",
           "reason": body["reason"].strip(), "confirmed_at": confirmed_at, "entries": entries}
    common = {"version", "cmd", "command_id", "actor", "human_confirmed", "project_id"}
    invalid = operation_contract.validate_ops(req, common)
    return (None, invalid) if invalid else (req, None)


def queue_batch(handler, body):
    """Queue one human approval for up to 20 accepted stamps; receipts stay per post."""
    server = handler.server
    if not server.tailnet_host or handler.user is None or not handler._csrf_ok():
        handler._send(403)
        return
    if server.cmd_int is None or not server.cmd_int.is_dir():
        handler._error(503, "stamp_unavailable")
        return
    if not isinstance(body, dict) or body.keys() - STAMP_BATCH_FIELDS or not _batch_body_valid(body):
        handler._error(400, "bad_request")
        return
    cfg = _stamp_config()
    if cfg is None:
        handler._error(503, "config_unreadable")
        return
    account = mcs_account.account_user_id(cfg)
    if account is None or not stamp_write.enabled_local(cfg, staff_actor(handler)):
        handler._error(403, "stamp_not_allowed")
        return
    if server.snapshot is None:
        handler._send(404)
        return
    try:
        snap = local_chat_rounds.open_readonly_sqlite(server.snapshot)
        try:
            snap.execute("BEGIN")
            req, error = _batch_command(handler, snap, body, account)
        finally:
            snap.close()
    except (OSError, sqlite3.Error):
        handler._error(503, "snapshot_unavailable")
        return
    if error is not None:
        handler._error(503 if error == "snapshot_unavailable" else 400, error)
        return
    projects = sorted({entry["project_id"] for entry in req["entries"]})
    if not handler._audit("stamp", stamp_write.BATCH_CMD, patients=projects, outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        notify_spool.publish_file(str(server.cmd_int), req["command_id"] + ".json",
                                  json.dumps(req, ensure_ascii=False).encode())
    except OSError:
        handler._audit("stamp", stamp_write.BATCH_CMD, patients=projects, outcome="enqueue_failed")
        handler._json(503, {"outcome": "unknown", "command_id": req["command_id"]})
        return
    handler._json(200, {"outcome": "queued", "command_id": req["command_id"],
                        "entries": [{"entry_command_id": entry["entry_command_id"],
                                     "project_id": entry["project_id"],
                                     "message_id": entry["message_id"]} for entry in req["entries"]]})


def cancel_batch(handler, body):
    """Queue a validated stop for one batch. Already attempted posts are never rolled back."""
    server = handler.server
    if not server.tailnet_host or handler.user is None or not handler._csrf_ok():
        handler._send(403)
        return
    if server.cmd_int is None or not server.cmd_int.is_dir():
        handler._error(503, "stamp_unavailable")
        return
    if not isinstance(body, dict) or body.keys() - STAMP_BATCH_CANCEL_FIELDS \
            or not mcs_util.valid_uuid(body.get("batch_command_id")) \
            or not mcs_util.valid_text(body.get("reason"), 200):
        handler._error(400, "bad_request")
        return
    req = {"version": 1, "cmd": stamp_write.BATCH_CANCEL_CMD,
           "command_id": str(uuid.uuid4()), "actor": staff_actor(handler), "human_confirmed": True,
           "batch_command_id": body["batch_command_id"], "reason": body["reason"].strip(),
           "confirmed_at": time.time()}
    common = {"version", "cmd", "command_id", "actor", "human_confirmed", "project_id"}
    invalid = operation_contract.validate_ops(req, common)
    if invalid is not None:
        handler._error(400, invalid)
        return
    if not handler._audit("stamp", stamp_write.BATCH_CANCEL_CMD, outcome="submit"):
        handler._error(503, "access_log_unavailable")
        return
    try:
        notify_spool.publish_file(str(server.cmd_int), req["command_id"] + ".json",
                                  json.dumps(req, ensure_ascii=False).encode())
    except OSError:
        handler._audit("stamp", stamp_write.BATCH_CANCEL_CMD, outcome="enqueue_failed")
        handler._json(503, {"outcome": "unknown", "command_id": req["command_id"]})
        return
    handler._json(200, {"outcome": "queued", "command_id": req["command_id"],
                        "batch_command_id": body["batch_command_id"]})


def batch_status(handler, query):
    """Read the batch receipt and each post's own receipt without touching the command spool."""
    if handler.user is None and handler.server.tailnet_host:
        handler._send(403)
        return
    match = _STATUS_QUERY.fullmatch(query or "")
    try:
        command_id = str(uuid.UUID(match.group(1))) if match else None
    except ValueError:
        command_id = None
    if command_id is None or handler.server.cmd_int is None:
        handler._error(400 if command_id is None else 503,
                       "bad_request" if command_id is None else "stamp_unavailable")
        return
    results = handler.server.cmd_int.parent / "cmd_results"
    try:
        batch = json.loads((results / (command_id + ".json")).read_bytes())
    except FileNotFoundError:
        batch = None
    except (OSError, ValueError, RecursionError):
        batch = {}
    if batch is None:
        if not _audit_status(handler):
            handler._error(503, "access_log_unavailable")
            return
        handler._json(200, {"state": "queued", "entries": []})
        return
    if not isinstance(batch, dict):
        batch = {}
    actor = batch.get("actor")
    if actor is not None and handler.user is not None and not handler.user.get("admin") \
            and actor != staff_actor(handler):
        handler._error(403, "actor_mismatch")
        return
    entries = []
    projects = set()
    for entry in batch.get("entries") if isinstance(batch.get("entries"), list) else []:
        if not isinstance(entry, dict) or not mcs_util.valid_uuid(entry.get("entry_command_id")) \
                or not mcs_util.positive(entry.get("project_id")) or not mcs_util.positive(entry.get("message_id")):
            continue
        if handler.server.allowed is not None and entry["project_id"] not in handler.server.allowed:
            handler._error(403, "project_not_allowed")
            return
        projects.add(entry["project_id"])
        try:
            receipt = json.loads((results / (entry["entry_command_id"] + ".json")).read_bytes())
            state = _receipt_state(receipt) if isinstance(receipt, dict) else {"state": "unknown"}
        except FileNotFoundError:
            state = {"state": "queued"}
        except (OSError, ValueError, RecursionError):
            state = {"state": "unknown"}
        entries.append({"command_id": entry["entry_command_id"], "project_id": entry["project_id"],
                        "message_id": entry["message_id"], **state})
    if not entries:
        states = {"rejected"} if batch.get("outcome") == "rejected" else {"unknown"}
    else:
        states = {entry["state"] for entry in entries}
    if states == {"confirmed"}:
        overall = "confirmed"
    elif states == {"rejected"}:
        overall = "rejected"
    elif "unknown" in states:
        overall = "unknown"
    elif "queued" in states:
        overall = "queued"
    else:
        overall = "partial"
    if not _audit_status(handler):
        handler._error(503, "access_log_unavailable")
        return
    answer = {"state": overall, "entries": entries}
    if overall in ("rejected", "partial") and isinstance(batch.get("error"), str):
        answer["error"] = batch["error"]
    handler._json(200, answer)
