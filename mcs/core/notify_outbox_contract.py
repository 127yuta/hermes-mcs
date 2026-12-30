"""Delivery-route classification, transactional insertion, and durable keys of notification intents."""
import json
import re
import time

from mcs_values import payload_hash, positive, strict_json

INTERACTIVE_KINDS = frozenset({"new_messages", "signal", "daily_digest", "urgent_notice", "patient_history"})
_KEY_RE = re.compile(r"[0-9a-f]{64}\Z")

# A read/modify/write under BEGIN IMMEDIATE and a conditional UPDATE
# must both check every part of the delivery identity and receipt.
_ATTEMPT_FIELDS = ("event_id", "kind", "project_id", "payload", "state", "next_try", "attempts", "progress")
DELIVERY_MATCH_SQL = (
    "state IN ('pending','failed') AND next_try IS NOT NULL AND route IS :route AND "
    + " AND ".join(f"{key} IS :{key}" for key in _ATTEMPT_FIELDS)
)


def delivery_params(ev):
    """Bind a pending outbox row without adopting other fields as SQL parameters."""
    return {key: ev[key] for key in (*_ATTEMPT_FIELDS, "route")}


def delivery_route(ev):
    """Legacy events without a route use text delivery."""
    try:
        return ev["route"] or "text"
    except (KeyError, IndexError):
        return "text"


def same_delivery_attempt(current, expected, *, route=None):
    """Match the live intent and its exact receipt, including the JSON value types."""
    return (current is not None and current["state"] in ("pending", "failed")
            and current["next_try"] is not None
            and delivery_route(current) == (delivery_route(expected) if route is None else route)
            and all(current[key] == expected[key] for key in _ATTEMPT_FIELDS))


def text_progress_json(next_chunk, sent_ids, fingerprint, sending=None):
    """The durable receipt and the sender's expected copy must use the same encoding."""
    return json.dumps({"next": next_chunk, "sent": sent_ids,
                       "fingerprint": fingerprint, "sending": sending})


def intent_key(kind, identity):
    """Stable key for one logical notification intent, never for its changing payload."""
    return payload_hash(["notify-outbox-intent/v1", kind, identity])


def new_messages_key(project_id, message_ids, rescue_of=None):
    """Coverage identity for one new-message notification batch."""
    ids = sorted(set(message_ids))
    return intent_key("new_messages", ["coverage/v1", project_id, ids, rescue_of])


def update_notice_key(notice_id):
    """Identity of one update notification intent across journal replays."""
    return intent_key("update_notice", ["notice/v1", notice_id])


def _stored_intent_key(row):
    try:
        payload = strict_json(row[3])
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    kind = row[1]
    if kind == "new_messages":
        ids = payload.get("message_ids")
        rescue = payload.get("rescue_of")
        if (isinstance(ids, list) and ids and all(positive(mid) for mid in ids)
                and (rescue is None or positive(rescue))):
            return new_messages_key(row[2], ids, rescue)
    elif kind == "update_notice" and isinstance(payload.get("notice_id"), str) and payload["notice_id"]:
        try:
            return update_notice_key(payload["notice_id"])
        except UnicodeEncodeError:
            # JSON permits escaped lone surrogates, but the key requires UTF-8.
            return None
    return None


def backfill_intent_keys_tx(db):
    """Populate durable keys for unscanned rows inside the schema migration transaction."""
    if not db.in_transaction:
        raise ValueError("outbox_transaction_required")
    scan = db.execute(
        "SELECT last_event_id FROM notification_outbox_idempotency_scan WHERE scan_id=1").fetchone()
    scanned = 0 if scan is None else scan[0]
    rows = db.execute(
        "SELECT event_id,kind,project_id,payload FROM notify_outbox WHERE event_id>? ORDER BY event_id",
        (scanned,)).fetchall()
    for row in rows:
        key = _stored_intent_key(row)
        if key is None:
            continue
        if db.execute(
                "SELECT 1 FROM notification_outbox_idempotency WHERE dedupe_key=?",
                (key,)).fetchone() is not None:
            continue
        db.execute(
            "INSERT INTO notification_outbox_idempotency(dedupe_key,event_id) VALUES(?,?)",
            (key, row[0]))
    maximum = db.execute("SELECT COALESCE(MAX(event_id),?) FROM notify_outbox", (scanned,)).fetchone()[0]
    target = max(scanned, maximum)
    if scan is None or target != scanned:
        db.execute(
            "INSERT INTO notification_outbox_idempotency_scan(scan_id,last_event_id) VALUES(1,?) "
            "ON CONFLICT(scan_id) DO UPDATE SET last_event_id=excluded.last_event_id",
            (target,))


def insert_intent_once_tx(db, kind, project_id, payload, dedupe_key,
                          next_try=None, route=None, *, suppressed=False):
    """Insert an intent unless its durable identity already exists.

    Returns the new or original event id. A different logical intent must use
    a different key.
    """
    if not db.in_transaction:
        raise ValueError("outbox_transaction_required")
    if not isinstance(dedupe_key, str) or _KEY_RE.fullmatch(dedupe_key) is None:
        raise ValueError("outbox_idempotency_key_invalid")
    row = db.execute(
        "SELECT event_id FROM notification_outbox_idempotency WHERE dedupe_key=?",
        (dedupe_key,)).fetchone()
    if row is not None:
        return row[0]
    event_id = insert_intent_tx(db, kind, project_id, payload, next_try, route)
    if suppressed:
        # Only this new, uncommitted intent can be silenced. A replay keeps the original receipt.
        db.execute("UPDATE notify_outbox SET state='suppressed',next_try=NULL WHERE event_id=?", (event_id,))
    db.execute(
        "INSERT INTO notification_outbox_idempotency(dedupe_key,event_id) VALUES(?,?)",
        (dedupe_key, event_id))
    return event_id


def insert_intent_tx(db, kind, project_id, payload, next_try=None, route=None, now=None):
    """Insert one pending intent into the caller's active write transaction.

    The caller owns BEGIN/commit/rollback, so the intent commits or rolls back
    with the ledger state that justifies it. ``next_try`` delays first pickup
    (scheduled digests); default is immediately."""
    if not db.in_transaction:
        raise ValueError("outbox_transaction_required")
    now = time.time() if now is None else now
    # eligible kinds are marked 'interactive' at insert; the interactive flag
    # itself is evaluated at delivery time, so a kill switch never strands a
    # sealed card pipeline
    if route not in ("interactive", "text"):
        route = "interactive" if kind in INTERACTIVE_KINDS else "text"
    cur = db.execute("""
      INSERT INTO notify_outbox(kind,project_id,payload,state,next_try,
        route,created_at,updated_at)
      VALUES(?,?,?,'pending',?,?,?,?)
    """, (kind, project_id, json.dumps(payload, ensure_ascii=False),
          next_try if next_try is not None else now, route, now, now))
    return cur.lastrowid
