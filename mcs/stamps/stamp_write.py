"""Own confirmed stamp intent, admission and restore-safe single-attempt execution.

Read and formatting contracts live beside this module. The caller supplies the
writer connection, live configuration, runtime data root and authenticated adapter.
Admission shares the command receipt transaction; network runs only after commit
under the collector's run lock. External attempt witnesses survive DB restoration.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid

from mcs_contract import MCSError
from mcs_util import canonical, payload_hash, positive, valid_hash, valid_text, valid_uuid
from message_observations import decode_metadata, get_message_metadata
import notify_scope
from safe_io import (STAGING_PREFIXES, STAGING_SUFFIX, atomic_write, fsync_dir,
                     publish_new_bytes, read_private_bytes)
from site_time import observation_timestamp
from stamp_contract import REACTION_LABELS, STAMP_EMOJI, options, own_observation as _own
import stamp_contract
import stamp_read
import mcs_account

KIND = "mcs_stamp_operation_v1"
INSTANCE_KIND = stamp_read.INSTANCE_KIND
BATCH_CMD = "ops.mcs_reaction_local_batch"
BATCH_CANCEL_CMD = "ops.mcs_reaction_local_batch_cancel"
BATCH_CANCEL_KIND = "mcs_stamp_batch_cancel_v1"
RATE_KIND = "mcs_stamp_rate_v1"
MAX_SCOPE_OPERATIONS = 512
MAX_FORM_POSTS = 20
MAX_BATCH_ENTRIES = 20
# 10 posts per minute, spaced evenly. The durable reservation is conservative:
# a crash after reserving a slot can delay later writes, never multiply them.
MIN_WIRE_INTERVAL_S = 6.0
INTENT_MAX_AGE_S = 1200  # One 10-minute collection interval plus bounded collection time.
TERMINAL = frozenset({"confirmed", "rejected"})
_TOKEN = re.compile(r"[0-9a-f]{32}")
# Bounded publish backoff: n-th failed publication waits 60s * 2**(n-1), capped.
PUBLISH_BACKOFF_BASE_S = 60
PUBLISH_BACKOFF_CAP_S = 3600
# Reconciliation is GET-only and ends one hour after the send attempt; records
# written before attempt timestamps existed get the same hour from the first
# post-upgrade check that can save the field.
RECONCILE_WINDOW_S = 3600
# SQL mirror of _publish_state's due rule: rows predating retry bookkeeping are
# due from creation; corrupt due values are due now rather than hidden forever.
_PUBLISH_DUE = ("CASE WHEN json_type(content,'$.publish_next_at') IN ('integer','real') "
                "AND json_extract(content,'$.publish_next_at') >= 0 "
                "AND json_extract(content,'$.publish_next_at') <= ? "
                "THEN json_extract(content,'$.publish_next_at') "
                "WHEN json_extract(content,'$.publish_next_at') IS NULL THEN created_at "
                "ELSE ? END")


class StampRefused(ValueError):
    """A module-owned rejection code safe for the operation receipt."""


def enabled(cfg, actor=None):
    value = options(cfg)
    # On by default once the MCS account and at least one operator are
    # configured; `"enabled": false` turns it off. Neither identity is ever
    # guessed. The execution account resolves through the canonical
    # mcs_account_user_id binding (legacy stamps.account_user_id alias still
    # counts); a conflicted binding yields no account and keeps writes off.
    # External-chat actors are enabled only for the current interactive
    # transport; homecare actors belong to the local screen and never
    # arrive from chat cards.
    if (value.get("enabled", True) is not True or mcs_account.account_user_id(cfg) is None
            or not notify_scope.interactive_enabled(cfg)):
        return False
    transport = notify_scope.active_transport(cfg)
    allowed = {a for a in stamp_contract.operator_set(value)
               if not a.startswith("homecare:") and a.split(":", 1)[0] == transport}
    if not allowed:
        return False
    return actor is None or actor in allowed


def _latest(db, mid):
    row = db.execute("SELECT content FROM artifacts WHERE kind=? AND message_id=? "
                     "ORDER BY artifact_id DESC LIMIT 1", (KIND, mid)).fetchone()
    return json.loads(row[0]) if row else None


def configured(cfg) -> bool:
    """Whether stamp sending has any operator at all — chat-transport or resident-screen —
    so periodic processing runs the drain for homecare-only setups too."""
    return enabled(cfg) or _any_local_operator(cfg)


def _local_operators(cfg) -> frozenset | None:
    """The configured homecare operators, or ``None`` when local sending is off:
    a stamps section the validator rejects, stamps disabled, or no bound account."""
    value = options(cfg)
    if not value or value.get("enabled", True) is not True \
            or mcs_account.account_user_id(cfg) is None:
        return None
    return frozenset(a for a in stamp_contract.operator_set(value) if a.startswith("homecare:"))


def _any_local_operator(cfg) -> bool:
    """Whether any homecare operator is configured, so the drain runs even with no chat operator."""
    return bool(_local_operators(cfg))


def local_send_problem(cfg, actor) -> str | None:
    """``None`` when the resident-screen operator may send, else the fixed reason:
    ``unavailable`` (no usable configuration) / ``sending_disabled`` (account unbound,
    stamps off or a stamps section the validator rejects) / ``not_operator`` (the
    staff member is not a registered operator)."""
    if not isinstance(cfg, dict):
        return "unavailable"
    operators = _local_operators(cfg)
    if operators is None:
        return "sending_disabled"
    return None if isinstance(actor, str) and actor in operators else "not_operator"


def enabled_local(cfg, actor) -> bool:
    """Whether a homecare staff member may send stamps through the resident local screen.

    Unlike the chat-transport path there is no interactive transport to match: the
    resident screen is its own authenticated surface.  The actor must be an explicit
    ``homecare:<staff_id>`` entry of the configured operators and the execution
    account must be bound."""
    return local_send_problem(cfg, actor) is None


_INTENT_FIELDS = frozenset({"message_id", "source_hash", "expected_own", "reason", "mcs_user_id",
                            "op", "reaction_type", "confirmed_at"})


def validate_local_operation(req, base):
    """The resident-screen stamp command: server-resolved homecare actor, no card or token."""
    if req.keys() - (base | _INTENT_FIELDS | {"batch_id"}):
        return "unknown_field"
    if any(not positive(req.get(k)) for k in ("project_id", "message_id", "mcs_user_id")):
        return "stamp_target_invalid"
    if not isinstance(req.get("actor"), str) or not stamp_contract.valid_actor(req["actor"]) \
            or not req["actor"].startswith("homecare:"):
        return "stamp_not_allowed"
    if not valid_hash(req.get("source_hash")):
        return "stamp_target_invalid"
    if "batch_id" in req and not valid_uuid(req.get("batch_id")):
        return "stamp_batch_invalid"
    return _validate_intent(req)


def validate_batch_operation(req, base):
    """One projectless approval for up to 20 resident-screen accepted stamps."""
    if req.get("project_id") is not None:
        return "bad_project_id"
    if req.keys() - (base | {"mcs_user_id", "op", "reaction_type", "reason", "confirmed_at", "entries"}):
        return "unknown_field"
    if not positive(req.get("mcs_user_id")) or req.get("op") != "add" or req.get("reaction_type") != "accepted":
        return "stamp_operation_invalid"
    if not isinstance(req.get("actor"), str) or not stamp_contract.valid_actor(req["actor"]) \
            or not req["actor"].startswith("homecare:"):
        return "stamp_not_allowed"
    if not valid_text(req.get("reason"), 200):
        return "reason_required"
    if observation_timestamp(req.get("confirmed_at")) is None:
        return "stamp_target_invalid"
    entries = req.get("entries")
    if not isinstance(entries, list) or not entries or len(entries) > MAX_BATCH_ENTRIES:
        return "stamp_batch_invalid"
    commands, targets = set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {
                "entry_command_id", "project_id", "message_id", "source_hash", "expected_own"}:
            return "stamp_batch_entry_invalid"
        if not valid_uuid(entry.get("entry_command_id")) \
                or any(not positive(entry.get(k)) for k in ("project_id", "message_id")) \
                or not valid_hash(entry.get("source_hash")):
            return "stamp_batch_entry_invalid"
        own = entry.get("expected_own")
        if (not isinstance(own, dict) or set(own) != {"type", "observed_at"}
                or (own["type"] is not None and (not isinstance(own["type"], str)
                                                 or own["type"] not in REACTION_LABELS))
                or observation_timestamp(own["observed_at"]) is None):
            return "stamp_observation_required"
        key = (entry["project_id"], entry["message_id"])
        if entry["entry_command_id"] in commands or key in targets:
            return "duplicate_entry"
        commands.add(entry["entry_command_id"])
        targets.add(key)
    return None


def validate_batch_cancel_operation(req, base):
    """A projectless stop for one batch, pinned to its batch command."""
    if req.get("project_id") is not None:
        return "bad_project_id"
    if req.keys() - (base | {"batch_command_id", "reason", "confirmed_at"}):
        return "unknown_field"
    if not valid_uuid(req.get("batch_command_id")):
        return "stamp_batch_invalid"
    if not isinstance(req.get("actor"), str) or not stamp_contract.valid_actor(req["actor"]) \
            or not req["actor"].startswith("homecare:"):
        return "stamp_not_allowed"
    if not valid_text(req.get("reason"), 200):
        return "reason_required"
    return None if observation_timestamp(req.get("confirmed_at")) is not None else "stamp_target_invalid"


def validate_operation(req, base):
    if req.keys() - (base | _INTENT_FIELDS | {"card_id", "token", "form_hash"}):
        return "unknown_field"
    if any(not positive(req.get(k)) for k in ("card_id", "message_id", "mcs_user_id")):
        return "stamp_target_invalid"
    if (not isinstance(req.get("token"), str) or _TOKEN.fullmatch(req["token"]) is None
            or not valid_hash(req.get("source_hash")) or not valid_hash(req.get("form_hash"))):
        return "stamp_target_invalid"
    return _validate_intent(req, allow_legacy_time=True)


def _validate_intent(req, *, allow_legacy_time=False):
    if not valid_text(req.get("reason"), 200):
        return "reason_required"
    at = req.get("confirmed_at")
    # Only older chat envelopes predate confirmed_at. Explicit null is always invalid.
    if not allow_legacy_time or "confirmed_at" in req:
        if observation_timestamp(at) is None:
            return "stamp_target_invalid"
    own = req.get("expected_own")
    if (not isinstance(own, dict) or set(own) != {"type", "observed_at"}
            or (own["type"] is not None and (not isinstance(own["type"], str)
                                             or own["type"] not in REACTION_LABELS))
            or observation_timestamp(own["observed_at"]) is None):
        return "stamp_observation_required"
    if req.get("op") == "cancel" and own["type"] is None:
        return "stamp_operation_invalid"
    return stamp_contract.operation_error(req)


def form(db, card, cfg, actor, now, token) -> dict:
    """Read selectable posts from the exact rendered manifest on a borrowed snapshot."""
    if not enabled(cfg, actor):
        return {"error": "stamp_not_allowed"}
    if card["kind"] != "thread" or card["delivery_state"] == "revoked":
        return {"error": "stamp_target_invalid"}
    patient = db.execute("SELECT is_archived FROM patients WHERE project_id=?", (card["project_id"],)).fetchone()
    tok = db.execute("SELECT * FROM notification_action_tokens WHERE token=?", (token,)).fetchone()
    if (patient is None or patient[0] or tok is None or tok["action"] not in ("stamp", "stamp_press")
            or tok["card_id"] != card["card_id"]):
        return {"error": "stamp_target_invalid"}
    if tok["expires_at"] <= now:
        return {"error": "token_expired"}
    scope = notify_scope.delivery_scope(cfg)
    if scope is None or not notify_scope.scope_matches(card, scope):
        return {"error": "scope_mismatch"}
    manifest = db.execute("SELECT shown FROM notification_view_manifests WHERE manifest_id=? "
                          "AND card_id=? AND source_generation=?", (tok["need_manifest_id"],
                          card["card_id"], tok["need_source_gen"])).fetchone()
    try:
        mids = json.loads(manifest[0]) if manifest else []
    except (ValueError, TypeError):
        mids = []
    if not isinstance(mids, list) or any(not positive(m) for m in mids):
        return {"error": "stamp_target_invalid"}
    posts = []
    for mid in mids[:MAX_FORM_POSTS]:
        row = db.execute("SELECT message_id,parent_id,body_state,content_hash,posted_at,sender_name "
                         "FROM messages WHERE message_id=? AND project_id=?", (mid, card["project_id"])).fetchone()
        if (row is None or row["body_state"] != "full" or not valid_hash(row["content_hash"])
                or row["parent_id"] != (None if mid == card["root_message_id"] else card["root_message_id"])):
            continue
        own = _own(get_message_metadata(db, mid))
        prior = _latest(db, mid)
        if prior and prior.get("state") not in TERMINAL:
            own["state"] = "pending"
        at = row["posted_at"] or ""
        attached = db.execute("SELECT 1 FROM attachments WHERE message_id=? LIMIT 1", (mid,)).fetchone()
        # The sender tells same-minute replies apart; the existing layout is kept
        # (LINE WORKS numbers choices itself, so the label carries no number).
        sender = " ".join(str(row["sender_name"] or "").split())[:12]
        posts.append({"opt": f"p{len(posts) + 1}", "message_id": mid,
                      "source_hash": row["content_hash"], "own": own,
                      "label": f"{at[5:16].replace('T', ' ')} "
                               + ("根元" if mid == card["root_message_id"] else "返信")
                               + (f" {sender}" if sender else "")
                               + ("（添付あり）" if attached else "")})
    if not posts:
        return {"error": "stamp_target_invalid"}
    # types keep MCS's own order and names; emoji is a separate key so older UIs ignore it.
    result = {"posts": posts, "types": [list(kv) for kv in REACTION_LABELS.items()],
              "emoji": dict(STAMP_EMOJI),
              "project_id": card["project_id"], "card_id": card["card_id"], "token": token,
              "mcs_user_id": mcs_account.account_user_id(cfg)}
    # Other posts' re-observation must not void a confirm: the selected post's
    # own state is matched separately against expected_own at admission.
    result["form_hash"] = _form_hash(result)
    return result


def _form_hash(value, *, legacy=False):
    excluded = {"own"} if legacy else {"own", "source_hash", "label"}
    return payload_hash({**{k: v for k, v in value.items() if k != "form_hash"}, "posts": [
        {k: v for k, v in post.items() if k not in excluded} for post in value["posts"]]})


def refresh_rejected(ledger, req, result, cfg, now=None):
    """Renew stale choices and spent Slack presses, never a rejected intent."""
    if result.get("outcome") != "rejected":
        return result
    error, actor = result.get("error"), req.get("actor")
    stale = error in {"stale_source", "source_changed", "stamp_target_changed", "stamp_own_changed"}
    spent = (isinstance(actor, str) and actor.startswith("slack:")
             and error in {"stamp_account_mismatch", "stamp_intent_expired", "stamp_server_rejected",
                           "stamp_observation_required", "stamp_reconcile_expired"})
    if not (stale or spent) or not enabled(cfg, actor):
        return result
    try:
        now = time.time() if now is None else now
        db = ledger.db
        tok = db.execute("SELECT * FROM notification_action_tokens WHERE token=?",
                         (req.get("token"),)).fetchone()
        if tok is None or tok["action"] not in {"stamp", "stamp_press"} or tok["expires_at"] <= now:
            return result
        if spent and tok["action"] != "stamp_press":
            return result
        card = notify_scope.card_row(db, tok["card_id"])
        scope = notify_scope.delivery_scope(cfg)
        if (card is None or card["kind"] != "thread" or card["delivery_state"] == "revoked"
                or scope is None or not notify_scope.scope_matches(card, scope)
                or req.get("card_id", card["card_id"]) != card["card_id"]
                or req.get("project_id", card["project_id"]) != card["project_id"]):
            return result
        patient = db.execute("SELECT is_archived FROM patients WHERE project_id=?",
                             (card["project_id"],)).fetchone()
        mid = req.get("message_id", card["root_message_id"])
        member = db.execute("SELECT 1 FROM messages WHERE message_id=? AND project_id=? "
                            "AND (message_id=? OR parent_id=?)", (mid, card["project_id"],
                            card["root_message_id"], card["root_message_id"])).fetchone()
        if patient is None or patient[0] or member is None:
            return result
        import notify_cards
        options = {"spent_stamp_token": tok["token"]} if spent else {}
        notify_cards.rerender_message_cards(ledger, cfg, card["project_id"], mid, now=now, **options)
        return {**result, "stamp_reselect": True}
    except Exception as exc:
        # Rendering is best effort; the original refusal remains authoritative.
        return {**result, "rerender_error": type(exc).__name__}


def _private_dir(path):
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    meta = path.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_mode & 0o077 or meta.st_uid != os.getuid():
        raise StampRefused("stamp_witness_invalid")
    # Repair a prior mkdir whose parent fsync failed before allowing any wire call.
    fsync_dir(path.parent)
    return path


def _json(path):
    from mcs_requests import parse_command
    value = parse_command(read_private_bytes(path))
    if not isinstance(value, dict):
        raise StampRefused("stamp_witness_invalid")
    return value


def _namespace(db, root, *, create=False):
    directory = Path(root) / "stamp_operations"
    saved = db.execute("SELECT content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
                       (INSTANCE_KIND,)).fetchone()
    if saved is not None:
        expected = json.loads(saved[0])["namespace"]
        if not isinstance(expected, str) or str(uuid.UUID(expected)) != expected:
            raise StampRefused("stamp_restore_hold")
        if _json(directory / "instance.json") != {"namespace": expected}:
            raise StampRefused("stamp_restore_hold")
        _private_dir(directory)
        return directory, expected
    if not create:
        raise StampRefused("stamp_restore_hold")
    _private_dir(directory)
    marker = directory / "instance.json"
    if not marker.exists():
        publish_new_bytes(marker, canonical({"namespace": str(uuid.uuid4())}))
    value = _json(marker)
    namespace = value.get("namespace")
    if set(value) != {"namespace"} or str(uuid.UUID(namespace)) != namespace:
        raise StampRefused("stamp_witness_invalid")
    fsync_dir(directory)
    # A DB copied with pre-existing operations needs its original namespace.
    if db.execute("SELECT 1 FROM artifacts WHERE kind=? LIMIT 1", (KIND,)).fetchone():
        raise StampRefused("stamp_restore_hold")
    db.execute("INSERT INTO artifacts(kind,content,meta,created_at) VALUES(?,?,'{}',?)",
               (INSTANCE_KIND, canonical(value).decode(), time.time()))
    return directory, namespace


def live_post_state(db, req):
    """The live-ledger own-stamp state of the target post, or a refusal code."""
    row = db.execute("SELECT project_id, body_state, content_hash FROM messages WHERE message_id=?",
                     (req["message_id"],)).fetchone()
    if row is None or row["project_id"] != req["project_id"]:
        return None, "stamp_target_invalid"
    patient = db.execute("SELECT is_archived FROM patients WHERE project_id=?", (req["project_id"],)).fetchone()
    if patient is None or patient["is_archived"]:
        return None, "stamp_target_invalid"
    # Same observation rule as the chat card: a failed latest fetch leaves the
    # older reactions in place, so it must read as unknown here too.
    return _own(get_message_metadata(db, req["message_id"])), None


def _local_account_matches(req, cfg):
    return enabled_local(cfg, req["actor"]) and mcs_account.account_user_id(cfg) == req["mcs_user_id"]


def enqueue_tx(db, req, cfg, root, now):
    """Validate and enqueue on the receipt owner's transaction; never perform HTTP."""
    if req["cmd"] == "ops.mcs_reaction_local":
        return _enqueue_local_tx(db, req, cfg, root, now)
    if not enabled(cfg, req["actor"]) or root is None:
        return "stamp_not_allowed", {}
    card = notify_scope.card_row(db, req["card_id"])
    if card is None:
        return "card_missing", {}
    current = form(db, card, cfg, req["actor"], now, req["token"])
    if current.get("error"):
        return current["error"], {}
    if req["mcs_user_id"] != current["mcs_user_id"]:
        return "stamp_account_mismatch", {}
    if req["project_id"] != current["project_id"]:
        return "scope_mismatch", {}
    post = next((p for p in current["posts"] if p["message_id"] == req["message_id"]), None)
    if post is None:
        return "stamp_target_invalid", {}
    if req["form_hash"] not in (current["form_hash"], _form_hash(current, legacy=True)):
        return "stamp_target_changed", {}
    if post["own"]["state"] == "pending":
        return "stamp_result_unknown", {}
    error = _observation_problem(req, post["own"])
    if error is not None:
        return error, {}
    return _queue_intent_tx(db, req, root, now)


def _enqueue_local_tx(db, req, cfg, root, now):
    """Validate and enqueue a resident-screen stamp command on the live ledger; never perform HTTP."""
    if root is None or not _local_account_matches(req, cfg):
        return "stamp_not_allowed", {}
    own, error = _local_live_own(db, req)
    if error is None:
        error = _observation_problem(req, own)
    if error is not None:
        return error, {}
    return _queue_intent_tx(db, req, root, now)


def _local_live_own(db, req):
    """The observed own stamp of a resident-screen target, or a refusal code.

    A cancel needs an own stamp to remove; both the enqueue and the send recheck
    read the live post the same way."""
    own, error = live_post_state(db, req)
    if error is not None:
        return own, error
    if own["state"] != "observed":
        return own, "stamp_observation_required"
    if req["op"] == "cancel" and own["type"] is None:
        return own, "stamp_own_changed"
    return own, None


def _observation_problem(req, own):
    if own["state"] != "observed":
        return "stamp_observation_required"
    expected = req["expected_own"]
    if expected["type"] != own["type"] or own["observed_at"] < expected["observed_at"]:
        return "stamp_own_changed"
    return None


def _queue_intent_tx(db, req, root, now):
    """Bind a verified intent to the external attempt history in the receipt transaction."""
    try:
        directory, namespace = _namespace(db, root, create=True)
        _, witnesses = _scope_witnesses(directory, req, namespace)
        if len(witnesses) >= MAX_SCOPE_OPERATIONS:
            return "stamp_witness_capacity", {}
        if any(w["state"] not in TERMINAL for w in witnesses.values()):
            return "stamp_result_unknown", {}
    except StampRefused as exc:
        return str(exc), {}
    except (OSError, ValueError, KeyError, TypeError):
        return "stamp_restore_hold", {}
    # The intent ages from the human confirm, not from when the runner got to it.
    confirmed = req.get("confirmed_at", now)
    if not now - INTENT_MAX_AGE_S <= confirmed <= now + 60:
        return "stamp_intent_expired", {}
    value = {"request": req, "namespace": namespace, "state": "queued", "queued_at": min(confirmed, now),
             "frontier": payload_hash(witnesses)}
    db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
               "VALUES(?,?,?,?,?,?)", (KIND, req["project_id"], req["message_id"],
               canonical(value).decode(), canonical({"command_id": req["command_id"]}).decode(), now))
    return None, {"cmd": req["cmd"], "stamp_state": "queued", "scheduled": True, "stamp_op": req["op"]}


def _batch_child(req, entry):
    return {"version": 1, "cmd": "ops.mcs_reaction_local",
            "command_id": entry["entry_command_id"], "actor": req["actor"], "human_confirmed": True,
            "project_id": entry["project_id"], "message_id": entry["message_id"],
            "mcs_user_id": req["mcs_user_id"], "source_hash": entry["source_hash"],
            "reason": req["reason"], "op": "add", "reaction_type": "accepted",
            "confirmed_at": req["confirmed_at"], "expected_own": dict(entry["expected_own"]),
            "batch_id": req["command_id"]}


def _insert_child_receipt_tx(db, req, extra, now):
    digest = payload_hash(req)
    receipt = {"command_id": req["command_id"], "payload_hash": digest,
               "project_id": req["project_id"], "request_id": None,
               "outcome": "applied", "error": None, "actor": req["actor"], "reason": None,
               "loop_ref": None, "revision": None, "before": None, "after": None,
               "processed_at": now, **extra}
    db.execute("INSERT INTO command_receipts VALUES(?,?,?,?,?,?,?)",
               (req["command_id"], digest, req["project_id"], None, "applied",
                canonical(receipt).decode(), now))


def _batch_receipt_row(db, batch_id):
    row = db.execute("SELECT outcome,receipt_json FROM command_receipts WHERE command_id=?",
                     (batch_id,)).fetchone()
    if row is None or row["outcome"] != "applied":
        return None
    try:
        receipt = json.loads(row["receipt_json"])
    except (TypeError, ValueError):
        return None
    return receipt if isinstance(receipt, dict) and receipt.get("cmd") == BATCH_CMD else None


def _batch_cancellation(db, batch_id, actor=None):
    rows = db.execute("SELECT content FROM artifacts WHERE kind=? "
                      "AND json_extract(meta,'$.batch_command_id')=? ORDER BY artifact_id",
                      (BATCH_CANCEL_KIND, batch_id)).fetchall()
    for row in rows:
        try:
            value = json.loads(row[0])
        except (TypeError, ValueError):
            continue
        if (isinstance(value, dict) and value.get("batch_command_id") == batch_id
                and valid_uuid(value.get("cancel_command_id"))
                and (actor is None or value.get("actor") == actor)):
            return value
    return None


def _reject_child_tx(db, req, now, error):
    """Record one post's pre-send refusal as its own receipt; other approved posts still proceed."""
    value = {"request": req, "state": "rejected", "error": error, "updated_at": now,
             "result_published": False, "publish_attempts": 0, "publish_next_at": now}
    linked = db.execute("SELECT 1 FROM messages WHERE message_id=? AND project_id=?",
                        (req["message_id"], req["project_id"])).fetchone() is not None
    db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) "
               "VALUES(?,?,?,?,?,?)", (KIND, req["project_id"], req["message_id"] if linked else None,
               canonical(value).decode(), canonical({"command_id": req["command_id"]}).decode(), now))
    _insert_child_receipt_tx(db, req, {"cmd": req["cmd"], "stamp_state": "rejected", "stamp_error": error,
                                       "scheduled": True, "stamp_op": req["op"]}, now)


def apply_batch_tx(db, req, cfg, root, now):
    """Expand one approved batch into per-post commands inside the batch receipt transaction."""
    if root is None or not _local_account_matches(req, cfg):
        return "stamp_not_allowed", {}
    if _batch_cancellation(db, req["command_id"], req["actor"]):
        return "stamp_batch_stopped", {}
    entries = [_batch_child(req, entry) for entry in req["entries"]]
    ids = [child["command_id"] for child in entries]
    marks = ",".join("?" for _ in ids)
    if db.execute(f"SELECT 1 FROM command_receipts WHERE command_id IN ({marks}) LIMIT 1", ids).fetchone() \
            or db.execute(f"SELECT 1 FROM artifacts WHERE kind=? AND json_extract(meta,'$.command_id') IN ({marks}) LIMIT 1",
                          (KIND, *ids)).fetchone():
        return "command_id_conflict", {}
    db.execute("SAVEPOINT mcs_stamp_batch")
    error = None
    try:
        for child in entries:
            error, extra = _enqueue_local_tx(db, child, cfg, root, now)
            if error is not None:
                _reject_child_tx(db, child, now, error)
            else:
                _insert_child_receipt_tx(db, child, extra, now)
    except Exception:
        db.execute("ROLLBACK TO mcs_stamp_batch")
        db.execute("RELEASE mcs_stamp_batch")
        raise
    db.execute("RELEASE mcs_stamp_batch")
    return None, {"cmd": BATCH_CMD, "stamp_state": "queued", "scheduled": True, "stamp_op": "add",
                  "entry_count": len(entries),
                  "entries": [{"entry_command_id": child["command_id"], "project_id": child["project_id"],
                               "message_id": child["message_id"]} for child in entries]}


def _stop_batch_entry_tx(db, row, now):
    value = json.loads(row["content"])
    req = value.get("request") if isinstance(value, dict) else None
    if not isinstance(req, dict) or value.get("state") != "queued":
        return False
    value = {**value, "state": "rejected", "error": "stamp_batch_stopped", "updated_at": now,
             "result_published": False, "publish_attempts": 0, "publish_next_at": now}
    db.execute("UPDATE artifacts SET content=? WHERE artifact_id=? AND kind=?",
               (canonical(value).decode(), row["artifact_id"], KIND))
    receipt_row = db.execute("SELECT receipt_json FROM command_receipts WHERE command_id=?",
                             (req["command_id"],)).fetchone()
    if receipt_row is not None:
        receipt = json.loads(receipt_row[0])
        receipt.update(stamp_state="rejected", stamp_error="stamp_batch_stopped")
        db.execute("UPDATE command_receipts SET receipt_json=? WHERE command_id=?",
                   (canonical(receipt).decode(), req["command_id"]))
    _mark_local_confirmation(db, row["artifact_id"])
    return True


def apply_batch_cancel_tx(db, req, now):
    """Record a stop independently of command order, then stop only still-queued entries."""
    batch = _batch_receipt_row(db, req["batch_command_id"])
    if batch is not None and batch.get("actor") != req["actor"]:
        return "actor_mismatch", {}
    existing = _batch_cancellation(db, req["batch_command_id"], req["actor"])
    if existing is None:
        value = {"batch_command_id": req["batch_command_id"], "cancel_command_id": req["command_id"],
                 "actor": req["actor"], "cancelled_at": now}
        db.execute("INSERT INTO artifacts(kind,content,meta,created_at) VALUES(?,?,?,?)",
                   (BATCH_CANCEL_KIND, canonical(value).decode(),
                    canonical({"batch_command_id": req["batch_command_id"]}).decode(), now))
    rows = db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=? "
                      "AND json_extract(content,'$.request.batch_id')=? "
                      "AND json_extract(content,'$.state')='queued' ORDER BY artifact_id",
                      (KIND, req["batch_command_id"])).fetchall()
    stopped = 0
    for row in rows:
        try:
            child = json.loads(row["content"]).get("request", {})
        except (TypeError, ValueError, AttributeError):
            child = {}
        if child.get("actor") == req["actor"] and _stop_batch_entry_tx(db, row, now):
            stopped += 1
    return None, {"cmd": BATCH_CANCEL_CMD, "batch_command_id": req["batch_command_id"],
                  "stopped_entries": stopped}


def _scope_witnesses(directory, req, namespace):
    scope = _private_dir(directory / f"{req['project_id']}-{req['message_id']}-{req['mcs_user_id']}")
    found = {}
    with os.scandir(scope) as entries:
        for index, entry in enumerate(entries):
            if index >= MAX_SCOPE_OPERATIONS * 2:
                raise StampRefused("stamp_witness_capacity")
            if entry.name.startswith(STAGING_PREFIXES) and entry.name.endswith(STAGING_SUFFIX):
                # Unpublished safe_io staging may survive a crash; it grants no attempt.
                read_private_bytes(scope / entry.name)
                continue
            if len(found) >= MAX_SCOPE_OPERATIONS or not entry.name.endswith(".json"):
                raise StampRefused("stamp_witness_capacity")
            key = entry.name[:-5]
            try:
                value = _json(scope / entry.name) if str(uuid.UUID(key)) == key else {}
            except ValueError:    # a bad name or an unreadable/non-JSON record (StampRefused too)
                value = {}
            if (value.get("namespace") != namespace or value.get("command_id") != key
                    or value.get("scope") != [req[k] for k in ("project_id", "message_id", "mcs_user_id")]
                    or not valid_hash(value.get("payload_hash"))
                    or value.get("state") not in {"started", "unknown", "confirmed", "rejected"}
                    or not valid_text(value.get("error"), 64, nullable=True)):
                raise StampRefused("stamp_witness_invalid")
            found[key] = value
    return scope, found


def _approved(db, req):
    from mcs_requests import parse_command, validate
    try:
        if validate(req) is not None:
            return False
        row = db.execute("SELECT payload_hash,outcome,receipt_json FROM command_receipts "
                         "WHERE command_id=?", (req["command_id"],)).fetchone()
        if row is None or row["outcome"] != "applied" or row["payload_hash"] != payload_hash(req):
            return False
        receipt = parse_command(row["receipt_json"])
        return (isinstance(receipt, dict) and receipt.get("scheduled") is True
                and receipt.get("cmd") in ("ops.mcs_reaction", "ops.mcs_reaction_local") \
                and receipt.get("outcome") == "applied"
                and receipt.get("command_id") == req["command_id"]
                and receipt.get("payload_hash") == row["payload_hash"]
                and receipt.get("actor") == req["actor"] and receipt.get("project_id") == req["project_id"])
    except (ValueError, KeyError, TypeError):
        return False


def _local_snapshot_due(db, req, state):
    """A rejection can also leave the board showing a stale stamp from before the live check."""
    if state == "confirmed":
        return True
    own = _own(get_message_metadata(db, req["message_id"]))
    return own["state"] == "observed" and own["type"] != req["expected_own"]["type"]


def _mark_local_confirmation(db, artifact_id):
    """Publish the final local observation with its receipt, even without a notification card."""
    from notify_card_state import mark_snapshot_dirty

    # The receipt and the capture can both change in place. Only the instance's optional metadata
    # changes here; never edit the namespace or try to repair an unreadable object during settlement.
    instance = stamp_read.instance_metadata(db.execute)
    if instance is not None:
        instance_id, meta = instance
        meta[stamp_read.LOCAL_CONFIRMATION] = artifact_id
        db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=? AND kind=?",
                   (json.dumps(meta, separators=(",", ":")), instance_id, INSTANCE_KIND))
    # Older, stamp-only databases may lack the notification publisher's dirty flag.
    columns = {row[1]: row[5] for row in db.execute("PRAGMA table_info(notification_meta)")}
    if "notify_dirty" in columns and columns.get("singleton") == 1:
        mark_snapshot_dirty(db)


def _save_outcome(ledger, artifact_id, value, state, error=None):
    settled = state in TERMINAL and value.get("state") != state
    value = {**value, "state": state, "error": error, "updated_at": time.time(),
             "result_published": False}
    if settled:
        # A newly settled result re-enters publication as a first attempt; the
        # same state's replay keeps the retry slot it already had.
        value["publish_attempts"] = 0
        value["publish_next_at"] = value["updated_at"]
    req = value["request"]
    if not _approved(ledger.db, req):
        raise StampRefused("stamp_receipt_invalid")
    with ledger.db:
        ledger.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=? AND kind=?",
                          (canonical(value).decode(), artifact_id, KIND))
        row = ledger.db.execute("SELECT receipt_json FROM command_receipts WHERE command_id=?",
                                (req["command_id"],)).fetchone()
        if row:
            receipt = json.loads(row[0])
            receipt.update(stamp_state=state, stamp_error=error)
            if error == "stamp_account_mismatch" and value.get("stamp_account_check") in ("unverified", "mismatch"):
                receipt["stamp_account_check"] = value["stamp_account_check"]
            ledger.db.execute("UPDATE command_receipts SET receipt_json=? WHERE command_id=?",
                              (canonical(receipt).decode(), req["command_id"]))
            # Only the first terminal transition marks this artifact. A retry of result
            # publication must not schedule another copy of the same snapshot.
            if (settled and req["cmd"] == "ops.mcs_reaction_local"
                    and _local_snapshot_due(ledger.db, req, state)):
                _mark_local_confirmation(ledger.db, artifact_id)
    return value


def receipt_result(receipt):
    """The answer a stamp receipt gives: an execution-time rejection ends the command as rejected."""
    result = dict(receipt)
    if result.get("stamp_state") == "rejected":
        result.update(outcome="rejected", error=result.get("stamp_error") or "stamp_target_changed")
    return result


def watch_result(db, command_id, request_id):
    """Route a queued press's later result to its click followup; False when it cannot."""
    try:
        if str(uuid.UUID(request_id)) != request_id:
            return False
        with db:
            # Keep earlier clicks, including the single ID written by older versions.
            # A JSON object makes concurrent or repeated registration of the same ID idempotent.
            return db.execute(
                "UPDATE artifacts SET meta=json_insert(meta, '$.followup_request_id', ?1, ?2, 1) "
                "WHERE kind=?3 AND json_extract(meta,'$.command_id')=?4 "
                "AND json_extract(content,'$.state')='queued'",
                (request_id, f'$.followup_request_ids."{request_id}"', KIND, command_id),
            ).rowcount > 0
    except (AttributeError, TypeError, ValueError, sqlite3.Error):
        return False


def _publish_result(ledger, root, value):
    """Publish committed status on the existing private followup channel."""
    import notify_spool
    req = value["request"]
    if not _approved(ledger.db, req):
        raise StampRefused("stamp_receipt_invalid")
    row = ledger.db.execute("SELECT receipt_json FROM command_receipts WHERE command_id=?",
                            (req["command_id"],)).fetchone()
    if row is None:
        return
    result = receipt_result(json.loads(row[0]))
    notify_spool.ensure_dirs(root)
    results = notify_spool.notify_dirs(root)["cmd_results"]
    notify_spool.publish_file(results, req["command_id"] + ".json", canonical(result))
    if result.get("stamp_state") != "queued":
        row = ledger.db.execute("SELECT meta FROM artifacts WHERE kind=? AND json_extract(meta,'$.command_id')=?",
                                (KIND, req["command_id"])).fetchone()
        if row:
            meta = json.loads(row[0])
            clicks = (meta.get("followup_request_id"), *meta.get("followup_request_ids", {}))
            for click in dict.fromkeys(clicks):
                if isinstance(click, str):
                    notify_spool.publish_file(results, str(uuid.UUID(click)) + ".json",
                                              canonical({**result, "request_id": click}))
    with ledger.db:
        ledger.db.execute("UPDATE artifacts SET content=json_set(content,'$.result_published',json('true')) "
                          "WHERE kind=? AND json_extract(meta,'$.command_id')=?",
                          (KIND, req["command_id"]))


def _publish_state(value, now):
    """(attempts, due, repaired) from stored retry bookkeeping; corrupt -> due now."""
    attempts = value.get("publish_attempts", 0)
    repaired = False
    # The reservation below writes attempts + 1, so a counter already at the
    # SQLite INTEGER bound cannot store it — repair like any other corruption.
    if type(attempts) is not int or attempts < 0 or attempts >= 2**63 - 1:
        if "publish_attempts" in value:
            repaired = True
        attempts = 0
    due = value.get("publish_next_at")
    if due is None:
        eligible = True                     # old rows are due from creation time
    elif type(due) in (int, float) and 0 <= due <= now + PUBLISH_BACKOFF_CAP_S:
        eligible = due <= now
    else:
        eligible, repaired = True, True
    return attempts, eligible, repaired


def _reserve_publish(ledger, artifact_id, attempts, now):
    """Commit the retry slot for this attempt before the publication can fail."""
    delay = min(PUBLISH_BACKOFF_BASE_S * 2 ** min(attempts, 6), PUBLISH_BACKOFF_CAP_S)
    with ledger.db:
        ledger.db.execute("UPDATE artifacts SET content=json_set(content,'$.publish_attempts',?,"
                          "'$.publish_next_at',?) WHERE artifact_id=? AND kind=?",
                          (attempts + 1, now + delay, artifact_id, KIND))


def _publish_diagnostics(db, counts, now):
    row = db.execute("SELECT COUNT(*),MIN(COALESCE(json_extract(content,'$.updated_at'),created_at)) "
                     "FROM artifacts WHERE kind=? AND json_valid(content) "
                     "AND json_extract(content,'$.state') IN ('confirmed','rejected') "
                     "AND json_extract(content,'$.result_published') IS NOT 1", (KIND,)).fetchone()
    counts["publish_pending"] = row[0]
    counts["publish_oldest_wait_s"] = 0 if row[1] is None else max(0, int(now - row[1]))
    return counts


def _fresh_post(adapter, ledger, req):
    row = ledger.db.execute("SELECT parent_id,body_state FROM messages WHERE message_id=? AND project_id=?",
                            (req["message_id"], req["project_id"])).fetchone()
    if row is None:
        raise StampRefused("source_missing")
    # Card-issued operations bind the post to its notification card; local-screen ones carry
    # no card — the live-ledger observation and the expected evidence are their binding instead.
    if req.get("card_id") is not None:
        card = notify_scope.card_row(ledger.db, req["card_id"])
        if card is None or card["project_id"] != req["project_id"] or row["parent_id"] != (
                None if req["message_id"] == card["root_message_id"] else card["root_message_id"]):
            raise StampRefused("stamp_target_invalid")
    if row["body_state"] != "full":
        raise StampRefused("stamp_target_invalid")
    post = adapter.fetch_message_metadata(req["project_id"], req["message_id"], parent_id=row[0])
    if (post.message_id != req["message_id"] or post.project_id != req["project_id"]
            or post.parent_id != row[0] or post.body_state != "full"):
        raise StampRefused("stamp_target_invalid")
    if req["cmd"] == "ops.mcs_reaction_local" and valid_hash(req.get("source_hash")) \
            and hashlib.sha256((post.body_html or "").encode()).hexdigest() != req["source_hash"]:
        raise StampRefused("stamp_target_changed")
    now = time.time()
    captured = {key: {"value": value, "observed_at": now} for key, value in post.metadata.items()}
    own = _own(decode_metadata((canonical(captured).decode(), now,
                               ",".join(post.metadata_errors) or None)))
    if own["state"] != "observed":
        raise StampRefused("stamp_observation_required")
    ledger.save_metadata_shadow(post, publish=True)
    return own["type"]


def _check_authorized(req, cfg, root):
    if req["cmd"] == "ops.mcs_reaction_local":
        allowed = _local_account_matches(req, cfg)
    else:
        allowed = enabled(cfg, req["actor"]) and mcs_account.account_user_id(cfg) == req["mcs_user_id"]
    if not allowed:
        raise StampRefused("stamp_not_allowed")
    import notify_spool
    if notify_spool.restore_pending(root) is not None:
        raise StampRefused("stamp_restore_hold")


def _check_live_intent(db, req, cfg, root, now, value):
    """Recheck the same grant before and after fetching the fresh post."""
    _check_authorized(req, cfg, root)
    if now - value["queued_at"] > INTENT_MAX_AGE_S:
        raise StampRefused("stamp_intent_expired")
    if req["cmd"] == "ops.mcs_reaction_local":
        # The source hash records what was shown. Local sends use the live
        # observation without a notification card, token or form.
        _, error = _local_live_own(db, req)
        if error is not None:
            raise StampRefused(error)
        return
    card = notify_scope.card_row(db, req["card_id"])
    if card is None:
        raise StampRefused("card_missing")
    current = form(db, card, cfg, req["actor"], now, req["token"])
    if current.get("error"):
        raise StampRefused(current["error"])
    if current["project_id"] != req["project_id"] or not any(
            p["message_id"] == req["message_id"]
            for p in current["posts"]):
        raise StampRefused("stamp_target_invalid")


def _check_reconciliation(db, req, cfg, root):
    if req["cmd"] == "ops.mcs_reaction_local":
        # This read-only check uses the local operator and live patient scope.
        if not _local_account_matches(req, cfg):
            raise StampRefused("stamp_not_allowed")
        _, error = live_post_state(db, req)
        if error is not None:
            raise StampRefused(error)
        return
    _check_authorized(req, cfg, root)
    card = notify_scope.card_row(db, req["card_id"])
    scope = notify_scope.delivery_scope(cfg)
    if (card is None or card["project_id"] != req["project_id"]
            or card["delivery_state"] == "revoked" or scope is None
            or not notify_scope.scope_matches(card, scope)):
        raise StampRefused("scope_mismatch")


def _wire_slot_wait(db, now):
    row = db.execute("SELECT content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
                     (RATE_KIND,)).fetchone()
    if row is None:
        return 0.0
    try:
        last = observation_timestamp(json.loads(row[0]).get("last_wire_at"))
    except (TypeError, ValueError, AttributeError):
        last = None
    return 0.0 if last is None else max(0.0, last + MIN_WIRE_INTERVAL_S - now)


def _reserve_wire_slot(db, at):
    value = canonical({"last_wire_at": at}).decode()

    def write():
        row = db.execute("SELECT artifact_id FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
                         (RATE_KIND,)).fetchone()
        if row is None:
            db.execute("INSERT INTO artifacts(kind,content,meta,created_at) VALUES(?,?,'{}',?)",
                       (RATE_KIND, value, at))
        else:
            db.execute("UPDATE artifacts SET content=? WHERE artifact_id=? AND kind=?",
                       (value, row["artifact_id"], RATE_KIND))

    # Never commit a caller-owned transaction from inside the wire path. Outside one,
    # the reservation itself is durable before the POST; inside one it follows that transaction.
    if db.in_transaction:
        write()
    else:
        with db:
            write()


def _batch_stop_requested(root, batch_id, actor):
    """A validated stop file waiting in cmd_int pauses later wire posts until the command pass applies it."""
    if not valid_uuid(batch_id):
        return False
    try:
        import notify_spool
        from mcs_requests import read_command, validate
        directory = notify_spool.notify_dirs(root)["cmd_int"]
        names = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
    except (OSError, TypeError):
        return False
    for name in names[:512]:
        try:
            req = read_command(os.path.join(directory, name))
            if (isinstance(req, dict) and req.get("cmd") == BATCH_CANCEL_CMD
                    and req.get("batch_command_id") == batch_id and req.get("actor") == actor
                    and validate(req) is None):
                return True
        except (OSError, ValueError, TypeError, RecursionError):
            continue
    return False


def _execute(ledger, adapter, cfg, root, row, now, deadline):
    value = json.loads(row["content"])
    req = value["request"]
    if (not _approved(ledger.db, req) or row["project_id"] != req["project_id"]
            or row["message_id"] != req["message_id"]):
        raise StampRefused("stamp_receipt_invalid")
    directory, namespace = _namespace(ledger.db, root)
    if namespace != value["namespace"]:
        raise StampRefused("stamp_restore_hold")
    scope, witnesses = _scope_witnesses(directory, req, namespace)
    prior = witnesses.get(req["command_id"])
    digest = payload_hash(req)
    if prior and prior["payload_hash"] != digest:
        raise StampRefused("stamp_witness_invalid")
    if prior is None and value["state"] != "queued":
        raise StampRefused("stamp_witness_invalid")
    if prior is not None and prior["state"] in TERMINAL:
        # Restore replays the original observed outcome, not the post's later state.
        # Only the server-refusal path writes a rejected witness; older ones carry no error.
        _save_outcome(ledger, row["artifact_id"], value, prior["state"], prior.get("error") or (
            "stamp_server_rejected" if prior["state"] == "rejected" else None))
        return prior["state"]
    try:
        # Reconciliation remains GET-only after intent expiry; authorization and
        # patient scope still apply, but a stale token never grants another POST.
        if prior is None:
            _check_live_intent(ledger.db, req, cfg, root, now, value)
            if len(witnesses) >= MAX_SCOPE_OPERATIONS:
                raise StampRefused("stamp_witness_capacity")
        else:
            _check_reconciliation(ledger.db, req, cfg, root)
        if any(k != req["command_id"] and w["state"] not in TERMINAL for k, w in witnesses.items()):
            raise StampRefused("stamp_result_unknown")
        # Write proof is the direct /users/self id only: the shared facility
        # account is excluded from staff rosters by design, so the is_self
        # roster fallback can never prove it and is not consulted. A response
        # without a direct id cannot prove the account — writes stay off.
        from self_identity import normalize_sender_id
        profile = adapter.self_profile()
        account = normalize_sender_id(profile.get("sender_id"))
        if account is None or account != req["mcs_user_id"]:
            # Keep the established refusal code. The optional detail contains
            # no identifiers and never alters the approved request or its hash.
            value = {**value, "stamp_account_check": "unverified" if account is None else "mismatch"}
            raise StampRefused("stamp_account_mismatch")
        if prior is None and valid_uuid(req.get("batch_id", "")):
            if _batch_stop_requested(root, req["batch_id"], req["actor"]):
                return "held"
            wait = _wire_slot_wait(ledger.db, time.time())
            if wait:
                if time.monotonic() + wait + 2 >= deadline:
                    return "held"
                time.sleep(wait)
                _check_live_intent(ledger.db, req, cfg, root, time.time(), value)
        actual = _fresh_post(adapter, ledger, req)
        if prior is None:
            _check_live_intent(ledger.db, req, cfg, root, time.time(), value)
    except StampRefused as exc:
        # A pending restore holds the approved intent (drain keeps it queued) instead of ending it.
        if prior is None and str(exc) != "stamp_restore_hold":
            _save_outcome(ledger, row["artifact_id"], value, "rejected", str(exc))
            return "rejected"
        raise
    desired = req.get("reaction_type") if req["op"] == "add" else None
    path = scope / (req["command_id"] + ".json")
    attempted_at = prior.get("attempted_at") if prior else None
    if observation_timestamp(attempted_at) is None:
        attempted_at = now
    witness = {"command_id": req["command_id"], "payload_hash": digest,
               "namespace": namespace, "scope": [req[k] for k in ("project_id", "message_id", "mcs_user_id")],
               "state": "started", "attempted_at": attempted_at}
    outcome_error = None
    if prior is not None:
        # Even after DB rollback, an attempted operation is reconciled by GET only.
        if actual == desired:
            state = "confirmed"
        elif now - attempted_at >= RECONCILE_WINDOW_S:
            state, outcome_error = "rejected", "stamp_reconcile_expired"
        else:
            state = "unknown"
    elif actual == desired:
        state = "confirmed"
    else:
        if (value["state"] != "queued" or actual != req["expected_own"]["type"]
                or value.get("frontier") != payload_hash(witnesses)):
            error = "stamp_own_changed" if actual != req["expected_own"]["type"] else "stamp_target_changed"
            _save_outcome(ledger, row["artifact_id"], value, "rejected", error)
            return "rejected"
        if time.monotonic() + 2 >= deadline:
            raise TimeoutError("stamp_wait_deadline")
        publish_new_bytes(path, canonical(witness))
        refused = False
        try:
            try:
                _reserve_wire_slot(ledger.db, time.time())
                adapter.write_reaction(req["message_id"], req.get("reaction_type"), cancel=req["op"] == "cancel")
            except MCSError as error:
                # A definite client refusal; session, throttling and server errors stay unknown.
                if not (type(error) is MCSError and error.kind == "http_error"
                        and isinstance(error.status, int) and 400 <= error.status < 500
                        and error.status not in (401, 403, 408, 429)):
                    raise
                refused = True
            actual = _fresh_post(adapter, ledger, req)
            if actual == desired:
                state = "confirmed"
            elif refused and actual == req["expected_own"]["type"]:
                # Refused and read back unchanged: terminal, so the post is not locked forever.
                state, outcome_error = "rejected", "stamp_server_rejected"
            else:
                state = "unknown"
        except Exception:
            state = "unknown"
    witness["state"] = state
    witness["error"] = outcome_error
    if prior is None and not path.exists():
        publish_new_bytes(path, canonical(witness))
    else:
        atomic_write(str(path), lambda f: f.write(canonical(witness).decode()), mode=0o600, makedirs=False)
    _save_outcome(ledger, row["artifact_id"], value, state, witness["error"])
    return state


def _move_behind(ledger, artifact_id):
    """Re-order a row behind the others in the drain windows so a failing row cannot starve them."""
    with ledger.db:
        ledger.db.execute("UPDATE artifacts SET content=json_set(content,'$.updated_at',?) "
                          "WHERE artifact_id=? AND kind=?", (time.time(), artifact_id, KIND))


def drain(ledger, adapter, cfg, root, deadline):
    """Execute bounded queued work and reconcile unknowns; caller holds run.lock."""
    counts = {"confirmed": 0, "unknown": 0, "rejected": 0, "held": 0,
              "publish_pending": 0, "publish_oldest_wait_s": 0,
              "publish_failed": 0, "publish_retry_repaired": 0}
    if not configured(cfg):
        return counts
    # Distinct windows stop old unknowns starving newly approved other posts.
    seen = set()
    for state in ("queued", "unknown", "publish"):
        if state == "publish":
            now = time.time()           # settled during this drain -> due at once
            rows = ledger.db.execute(
                "SELECT artifact_id,project_id,message_id,content FROM ("
                "SELECT artifact_id,project_id,message_id,content," + _PUBLISH_DUE +
                " AS due_at FROM artifacts WHERE kind=? AND json_valid(content) "
                "AND json_extract(content,'$.state') IN ('confirmed','rejected') "
                "AND json_extract(content,'$.result_published') IS NOT 1) "
                "WHERE due_at<=? ORDER BY due_at,artifact_id LIMIT 4",
                (now + PUBLISH_BACKOFF_CAP_S, now, KIND, now)).fetchall()
        else:
            rows = ledger.db.execute("SELECT artifact_id,project_id,message_id,content FROM artifacts WHERE kind=? "
                                     "AND json_valid(content) AND json_extract(content,'$.state')=? "
                                     "ORDER BY COALESCE(json_extract(content,'$.updated_at'),created_at),artifact_id "
                                     "LIMIT ?", (KIND, state, MAX_BATCH_ENTRIES if state == "queued" else 4)).fetchall()
        for row in rows:
            if row["artifact_id"] in seen:
                continue
            seen.add(row["artifact_id"])
            if time.monotonic() + 5 >= deadline:
                return _publish_diagnostics(ledger.db, counts, time.time())
            try:
                if state != "publish":
                    counts[_execute(ledger, adapter, cfg, root, row, time.time(), deadline)] += 1
            except Exception:
                # Invalid/absent external state never grants a fresh wire attempt.
                counts["held"] += 1
                value = json.loads(row["content"])
                if (isinstance(value, dict) and isinstance(value.get("request"), dict)
                        and _approved(ledger.db, value["request"])):
                    _save_outcome(ledger, row["artifact_id"], value, state, "stamp_check_held")
                else:
                    _move_behind(ledger, row["artifact_id"])
            value = json.loads(ledger.db.execute(
                "SELECT content FROM artifacts WHERE artifact_id=?", (row["artifact_id"],)).fetchone()[0])
            if state == "queued" and value.get("state") == "rejected":
                check = value.get("stamp_account_check")
                if check in ("unverified", "mismatch"):
                    key = "account_" + check
                    counts[key] = counts.get(key, 0) + 1
                if value.get("error") == "stamp_intent_expired":
                    counts["intent_expired"] = counts.get("intent_expired", 0) + 1
            try:
                attempts, eligible, repaired = _publish_state(value, time.time())
                if not eligible:
                    continue                        # publication backoff has not matured
                counts["publish_retry_repaired"] += repaired
                _reserve_publish(ledger, row["artifact_id"], attempts, time.time())
                _publish_result(ledger, root, value)
            except Exception:
                # A failed publication already committed its next retry slot.
                counts["held"] += 1
                counts["publish_failed"] += 1
                continue
            try:
                rerender = value.get("state") in {"confirmed", "unknown"}
                if value.get("state") == "rejected":
                    refreshed = refresh_rejected(ledger, value["request"],
                                                 {"outcome": "rejected", "error": value.get("error")}, cfg)
                    rerender = not refreshed.get("stamp_reselect")    # a reselect card replaces it
                if rerender:
                    import notify_cards
                    req = value["request"]
                    notify_cards.rerender_message_cards(ledger, cfg, req["project_id"], req["message_id"])
            except Exception:
                # The durable outcome stays authoritative if followup/render publication fails;
                # spool recovery owns rerender, so this is not a publication failure.
                counts["held"] += 1
                _move_behind(ledger, row["artifact_id"])    # a failing row must not pin the 4-row window
    return _publish_diagnostics(ledger.db, counts, time.time())
