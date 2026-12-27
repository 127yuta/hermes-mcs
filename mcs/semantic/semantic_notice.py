"""Own semantic notice eligibility, delivery dedupe and durable publication plans.

Readers borrow the caller's SQLite connection. Publication uses the actual
writer and preserves the caller's result/intent/transition transaction;
degraded fallback retains its existing per-intent writer commit behavior.
"""
from __future__ import annotations

import json
import sqlite3
import time

from mcs_util import loads_dict, payload_hash, positive, strict_json, valid_hash
import artifact_content
import semantic_policy
import semantic_render
import semantic_store
import semantic_transport
from semantic_policy import KIND_PLAN, POLICY_VERSION
from semantic_send_gate import enforce_block_reason, held_receipt_matches, initial_history_ids, released_batch_sql


def outbox_has_delivery(db, delivery_key: str) -> bool:
    """Whether a live or finished semantic_notice already carries this key.

    The json_valid guard keeps an unreadable payload from hiding a valid
    key further on; the match runs in SQL, not per-row in Python."""
    return db.execute(
        "SELECT 1 FROM notify_outbox WHERE kind='semantic_notice' AND state IN "
        "('pending','failed','accepted','suppressed') AND CASE WHEN "
        "json_valid(payload) THEN json_extract(payload,'$.delivery_key')=? "
        "ELSE 0 END LIMIT 1", (delivery_key,)).fetchone() is not None


def arrival_ids(raw) -> list[int]:
    return _arrival_ids(loads_dict(raw))


def _arrival_ids(payload) -> list[int]:
    if not isinstance(payload, dict):
        return []
    ids = payload.get("message_ids")
    if not isinstance(ids, list) or any(not positive(mid) for mid in ids):
        return []
    return ids


def arrival_source(source):
    """The notification sources produced by capture, reply fetching and self probes."""
    return source in ("unread", "discovery", "history", "reply_job", "self", "probe")


def unreadable_text(error):
    """CPython's invalid TEXT conversion has no SQLite error code. I/O errors must propagate."""
    return (getattr(error, "sqlite_errorcode", None) is None
            and str(error).startswith("Could not decode to UTF-8 column "))


def _origin_payload(row):
    """Duplicate keys or an unreadable payload cannot establish that a row is unrelated."""
    try:
        payload = strict_json(row["payload"])
    except (ValueError, TypeError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def _notice_targets(payload):
    if payload is None or type(payload.get("degraded", False)) is not bool:
        return None
    if payload.get("degraded"):
        if "target_message_id" in payload:
            return None
        ids = payload.get("target_message_ids")
        if not isinstance(ids, list) or any(not positive(mid) for mid in ids) or len(set(ids)) != len(ids):
            return None
        return ids
    mid = payload.get("target_message_id")
    return [mid] if positive(mid) and "target_message_ids" not in payload else None


def _card_dispatch_unsent(db, event_id, targets=None):
    """Outbox progress alone cannot prove that a card worker never sent."""
    from notify_card_state import _restore_hold_active, unsettled_attempt
    wanted = set(targets) if targets is not None else None
    matched = set()
    for row in db.execute(
            """SELECT ic.card_id,ic.delivery_id,ic.state AS intent_state,r.state AS render_state,
                      CASE WHEN octet_length(ic.coverage)<=1048576 THEN ic.coverage END AS coverage,
                      r.card_id AS render_card,
                      EXISTS(SELECT 1 FROM notification_delivery_attempts a
                             WHERE a.delivery_id=ic.delivery_id AND a.state='delivered') AS delivered,
                      EXISTS(SELECT 1 FROM notification_render_parts p
                             WHERE p.delivery_id=ic.delivery_id AND p.state NOT IN ('pending','not_sent')) AS started
               FROM notification_intent_cards ic LEFT JOIN notification_renders r USING(delivery_id)
               WHERE ic.event_id=?""", (event_id,)):
        if wanted is not None:
            try:
                covered = strict_json(row["coverage"])
            except (ValueError, TypeError, RecursionError):
                return False
            if not isinstance(covered, list) or not covered or not all(positive(mid) for mid in covered):
                return False
            matched.update(covered)
            if wanted.isdisjoint(covered):
                continue
        if (row["intent_state"] == "delivered" or row["delivered"] or row["started"]
                or row["render_state"] in ("sending", "unknown", "delivered", "held")
                or (row["delivery_id"] is not None and row["render_card"] != row["card_id"])
                or unsettled_attempt(db, row["card_id"])
                or _restore_hold_active(db, card_id=row["card_id"], delivery_id=row["delivery_id"])):
            return False
    return not matched or wanted.issubset(matched)


def _origin_progress(db, row, for_revival, codec, *, rescued=False):
    """Validate the delivery record only after establishing the target overlap."""
    if row["attempts"] is None or row["state"] is None:
        return None
    raw = row["progress"]
    try:
        if row["progress_text"] and isinstance(raw, bytes):
            raw = raw.decode(codec)
        progress = {} if raw in (None, "", b"") else strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(progress, dict):
        return None
    if "hold_reason" in progress or row["held_arrival"]:
        reason = progress.get("hold_reason")
        if row["held_notice"]:
            return progress if isinstance(reason, str) and reason.strip() else None
        from notify_flush_errors import PRE_SEND_MAX_ATTEMPTS
        preparation_failed = (row["interactive"] and row["attempts"] >= PRE_SEND_MAX_ATTEMPTS
                              and reason in ("dispatch_failed", "internal_failure"))
        if (not row["held_arrival"] or not isinstance(reason, str) or not reason.strip()
                or not (rescued or preparation_failed) or progress.get("sent")
                or progress.get("sending") is not None or not _card_dispatch_unsent(db, row["event_id"])):
            return None
    if ("invalid_progress" in progress or (for_revival and progress.get("sending") is not None)
            or not isinstance(progress.get("sent", []), list) or type(progress.get("next", 0)) is not int
            or progress.get("next", 0) != len(progress.get("sent", []))):
        return None
    return progress


def origin_event_id(db, project_id: int, message_ids: list, *, for_revival=False) -> int | None:
    """Return the event ID used by the existing target-specific notice and adoption gates."""
    origin = unconsumed_arrival(db, project_id, message_ids, for_revival=for_revival)
    return origin["event_id"] if origin is not None else None


def unconsumed_arrival(db, project_id, message_ids, *, for_revival=False, recorded_origin=None):
    """An undecodable origin cannot authorize a notice. Database failures remain visible."""
    try:
        return _unconsumed_arrival(db, project_id, message_ids, for_revival, recorded_origin)
    except sqlite3.OperationalError as error:
        if unreadable_text(error):
            return None
        raise


def _origin_fields():
    """Project bounded origin data and defer progress decoding until targets overlap."""
    return ("CASE WHEN octet_length(payload)<=1048576 THEN payload END AS payload,"
            "CASE WHEN state IN ('pending','failed','in_flight','accepted','suppressed') THEN state END AS state,"
            "CASE WHEN typeof(attempts)='integer' AND attempts>=0 THEN attempts END AS attempts,"
            "kind='semantic_notice' AND state='failed' AND next_try IS NULL AS held_notice,"
            "kind='new_messages' AND state='failed' AND next_try IS NULL AS held_arrival,"
            "route='interactive' AS interactive,"
            f"{released_batch_sql()} AS released_batch,"
            "typeof(progress)='text' AS progress_text,"
            "CASE WHEN octet_length(progress)>65536 THEN 0 ELSE CAST(progress AS BLOB) END AS progress")


def _arrival_row(db, project_id, event_id):
    return db.execute(
        f"SELECT event_id,{_origin_fields()} FROM notify_outbox "
        "WHERE kind='new_messages' AND project_id=? AND event_id=?", (project_id, event_id)).fetchone()


def _merged_batch(project_id, ids, payload, *, released=False):
    """A snapshot key can predate a merge or partial release from this batch."""
    from notify_batch import MARKER, payload_group_key, payload_groups
    if (payload.get(MARKER) is not True or "source" in payload or "rescue_of" in payload
            or not isinstance(payload.get("groups"), dict) or not payload["groups"]
            or type(payload.get("batch_window_end")) not in (int, float)):
        return False
    groups = payload_groups(payload, project_id)
    # A shared batch can lose all posts of its original patient.
    if project_id not in groups and not (released and payload_group_key(payload, project_id)[0] in ("facility", "unit")):
        return False
    return (payload["groups"] == {str(k): v for k, v in groups.items()}
            and all(type(mid) is int for group in payload["groups"].values() for mid in group)
            and sorted(mid for group in groups.values() for mid in group) == ids)


def _arrival_key_matches(db, project_id, event_id, ids, rescue, payload):
    """Capture and rescue use durable keys. Older direct arrivals can lack one."""
    from notify_outbox_contract import new_messages_key
    keys = db.execute(
        "SELECT dedupe_key=? FROM notification_outbox_idempotency WHERE event_id=? LIMIT 2",
        (new_messages_key(project_id, ids, rescue), event_id)).fetchall()
    if not keys:
        return rescue is None
    return len(keys) == 1 and (keys[0][0] == 1 or _merged_batch(project_id, ids, payload))


def _arrival_identity(db, project_id, row, targets, payload=None, *, historical_notice=None):
    """Only a verified past receipt can refer to coverage moved out of a batch."""
    if row is None:
        return None
    event_id = row["event_id"]
    if payload is None:
        payload = _origin_payload(row)
    ids = _arrival_ids(payload)
    if not ids or len(set(ids)) != len(ids):
        return None
    # Partial release shrinks coverage. Full release keeps the payload but
    # closes the entire batch. Neither can authorize a new send for a moved post.
    if row["released_batch"] or not set(targets).issubset(ids):
        if (historical_notice is None or not _merged_batch(project_id, ids, payload, released=True)
                or not held_receipt_matches(db, project_id, historical_notice)):
            return None
        return event_id
    rescue = payload.get("rescue_of")
    if "rescue_of" in payload and (not positive(rescue) or rescue >= event_id):
        return None
    if not _arrival_key_matches(db, project_id, event_id, ids, rescue, payload):
        return None
    if rescue is None:
        return event_id
    parent = _arrival_row(db, project_id, rescue)
    if parent is None or parent["released_batch"] or parent["state"] in (None, "suppressed"):
        return None
    original = _origin_payload(parent)
    if (not original or "rescue_of" in original or _arrival_ids(original) != ids
            or (payload.get("source") is not None and not isinstance(payload["source"], str))
            or original.get("source") != payload.get("source")
            or payload.get("notification_free", False) is not False
            or original.get("notification_free", False) is not False
            or not _arrival_key_matches(db, project_id, rescue, ids, None, original)):
        return None
    if parent["held_arrival"]:
        from semantic_intake_hold import _codec
        if _origin_progress(db, parent, False, _codec(db), rescued=True) is None:
            return None
    return rescue


def _separate_legacy_hold(db, project_id, notice_id, payload, ids, want):
    """Exclude only an intact pre-receipt shape on a separate arrival and thread."""
    from semantic_intake_hold import _arrival_targets
    root, event = payload.get("root_id"), payload.get("src_event_id")
    if (not positive(root) or not positive(event) or event >= notice_id or not want.isdisjoint(ids)
            or not all(valid_hash(payload.get(k)) for k in ("fingerprint", "policy_fingerprint"))
            or not all(isinstance(payload.get(k), str) and payload[k] for k in ("policy_version", "text"))):
        return False
    fields = {"root_id", "src_event_id", "delivery_key", "fingerprint", "policy_fingerprint", "policy_version", "text"}
    key = {"kind": "semantic_notice", "root": root, "fp": payload["fingerprint"]}
    if payload.get("degraded"):
        fields.update(("degraded", "target_message_ids"))
        key["degraded"] = 1
    else:
        if not valid_hash(payload.get("target_revision")):
            return False
        fields.update(("target_message_id", "target_revision"))
        key.update(mid=ids[0], policy=payload["policy_fingerprint"])
    if payload.keys() != fields or payload["delivery_key"] != payload_hash(key):
        return False
    try:
        original = _arrival_targets(db, project_id, event, strict=True)
    except ValueError:
        return False
    if (not original.issuperset(ids) or not original.isdisjoint(want)
            or _arrival_identity(db, project_id, _arrival_row(db, project_id, event), ids) is None):
        return False
    # An old key never authenticated the arrival or the whole target list.
    # Require independent ownership evidence, including the stored root.
    held = set(ids) | {root}
    roots = dict(db.execute(
        "SELECT message_id,COALESCE(parent_id,message_id) FROM messages "
        "WHERE project_id=? AND message_id IN (SELECT value FROM json_each(?))",
        (project_id, json.dumps(list(held | want)))))
    return (all(roots.get(mid) == root for mid in held)
            and all(positive(roots.get(mid)) and roots[mid] != root for mid in want))


def _unavailable_pairs(db, project_id, want, codec, *, for_revival=False, held_only=False):
    """Return blocked source/target pairs, or None for an unverifiable history."""
    from notify_flush_progress import _send_never_began
    from semantic_intake_hold import _arrival_targets
    # At dispatch the current notice can itself be in flight. Only a hold
    # blocks a valid continuation. Match the partial due-state index and
    # disqualify the full kind history index for this narrow lookup.
    restriction = ("+kind='semantic_notice' AND state IN ('pending','failed') "
                   "AND state='failed' AND next_try IS NULL"
                   if held_only else "kind='semantic_notice'")
    # A delivery attempt consumes its arrival event, not every future arrival
    # for the same message. A correction can have a separately recorded origin.
    unavailable = set()
    for row in db.execute(
            f"SELECT event_id,{_origin_fields()},"
            "typeof(next_try) IN ('integer','real') AND next_try BETWEEN 0 AND 1.7976931348623157e308 AS scheduled "
            f"FROM notify_outbox WHERE project_id=? AND {restriction}", (project_id,)):
        payload = _origin_payload(row)
        ids = _notice_targets(payload)
        if not ids:
            return None
        # A held payload may have lost a target. Never trust its IDs alone.
        if row["held_notice"] and not held_receipt_matches(db, project_id, payload):
            if _separate_legacy_hold(db, project_id, row["event_id"], payload, ids, want):
                continue
            return None
        if want.isdisjoint(ids):
            continue
        progress = _origin_progress(db, row, for_revival, codec)
        event_id = payload.get("src_event_id")
        if progress is None or not positive(event_id):
            return None
        if row["held_notice"]:
            # A missing reason or zero attempts cannot release a frozen delivery.
            # A frozen delivery blocks only its own source/target pairs.
            # Do not infer a distinct arrival from an unverified reference.
            try:
                original = _arrival_targets(db, project_id, event_id, strict=True)
            except ValueError:
                return None
            if not original.issuperset(ids):
                return None
        elif payload.get("degraded") or not (
                row["state"] in ("accepted", "in_flight") or row["attempts"] > 0
                or progress.get("sent") or progress.get("sending") is not None):
            continue
        if event_id >= row["event_id"]:
            return None
        source = _arrival_row(db, project_id, event_id)
        # A correction can precede the retry that closes a stale notice.
        # Its verified receipt still consumes only the retired batch.
        retrying = row["state"] == "failed" and row["scheduled"] and row["attempts"] > 0
        historical = row["state"] == "accepted" or (
            (row["state"] == "suppressed" or retrying) and _send_never_began(row))
        identity = _arrival_identity(db, project_id, source, ids, historical_notice=payload if historical else None)
        if identity is None:
            return None
        unavailable.update((identity, mid) for mid in ids if mid in want)
    return unavailable


def _active_rescue(db, project_id, event_id, payload, targets, codec, degraded):
    """A pending notice keeps its original receipt when only its arrival was rescued."""
    from notify_outbox_contract import new_messages_key
    key = new_messages_key(project_id, _arrival_ids(payload), event_id)
    found = db.execute("SELECT event_id FROM notification_outbox_idempotency WHERE dedupe_key=?", (key,)).fetchone()
    if found is None:
        return False
    rescue = _arrival_row(db, project_id, found[0])
    if (rescue is None or rescue["state"] == "suppressed" or rescue["held_arrival"]
            or _origin_progress(db, rescue, False, codec) is None
            or _arrival_identity(db, project_id, rescue, targets) != event_id):
        return False
    if degraded:
        from semantic_send_gate import DeferredSend, FreezeSend, StaleSend, _degraded_source_gate
        if not _card_dispatch_unsent(db, found[0], targets):
            return False
        try:
            _degraded_source_gate(rescue, False)
        except (DeferredSend, FreezeSend, StaleSend):
            return False
    return True


def delivery_hold_clear(db, project_id, event_id, targets, *, degraded=False, registering=False):
    """A batch must remain intact. A single held target blocks the whole notice."""
    from semantic_intake_hold import _codec
    try:
        codec = _codec(db)
        row = _arrival_row(db, project_id, event_id)
        if row is None or row["state"] == "suppressed":
            return False
        payload = _origin_payload(row)
        if payload is None:
            return False
        identity = _arrival_identity(db, project_id, row, targets, payload)
        if identity is None:
            return False
        if _origin_progress(db, row, False, codec) is None:
            # New notices must bind to the rescue itself. Only an already
            # registered notice can retain the held original as its source.
            if (registering or identity != event_id or not row["held_arrival"]
                    or not _active_rescue(db, project_id, event_id, payload, targets, codec, degraded)):
                return False
        if degraded and not _card_dispatch_unsent(db, event_id, targets):
            return False
        blocked = _unavailable_pairs(db, project_id, set(targets), codec, held_only=True)
    except sqlite3.OperationalError as error:
        if unreadable_text(error):
            return False
        raise
    return blocked is not None and all((identity, mid) not in blocked for mid in targets)


def _unconsumed_arrival(db, project_id, message_ids, for_revival, recorded_origin):
    """The recorded arrival, or the newest new_messages outbox intent covering any of these
    message ids — the stored origin event this evaluation descends
    from. Notification eligibility is decided by the recorded origin
    event, never by the semantic pipeline (INV-20, §20.3): a history
    import, archive-suppressed path, replay, or after-the-fact seed
    whose targets were never in a real arrival intent returns None and
    can produce artifacts only — no notice is generated (AT-055).
    A suppressed origin (archived/retracted arrival) counts as no
    origin — the send-time gate in semantic_send_gate re-checks the same
    condition in case suppression lands after enqueue. Replay of a
    genuinely notified thread re-derives the same eligibility, which
    is what lets a crash-lost intent heal."""
    if not message_ids:
        return None
    from semantic_intake_hold import _codec
    codec = _codec(db)
    want = set(message_ids)
    unavailable = _unavailable_pairs(db, project_id, want, codec, for_revival=for_revival)
    if unavailable is None:
        return None
    # A later reply may have a different origin. Verify the saved event
    # itself without replacing it with the newest event for a sibling.
    match, params = "", (project_id,)
    if recorded_origin is not None:
        match, params = " AND event_id=?", (project_id, recorded_origin["event_id"])
    for r in db.execute(
            f"SELECT event_id,{_origin_fields()} FROM notify_outbox "
            "WHERE kind='new_messages' AND project_id=? "
            f"AND state IS NOT 'suppressed'{match} "
            "ORDER BY event_id DESC", params):
        payload = _origin_payload(r)
        ids = _arrival_ids(payload)
        if not ids or len(set(ids)) != len(ids):
            return None
        covered = want.intersection(ids)
        if not covered:
            continue
        if not positive(r["event_id"]) or _origin_progress(db, r, for_revival, codec) is None:
            return None
        if for_revival:
            source = payload.get("source")
            if (not arrival_source(source) or payload.get("notification_free", False) is not False
                    or (recorded_origin is not None and source != recorded_origin["source"])):
                return None
        identity = _arrival_identity(db, project_id, r, covered, payload)
        if identity is None:
            return None
        if any((identity, mid) not in unavailable for mid in covered):
            return {"event_id": r["event_id"], "source": payload.get("source")}
        want.difference_update(covered)
        if not want:
            return None
    return None


@semantic_transport.with_local_model_scope
def emit_degraded(ledger, scfg: dict) -> int:
    """Enforce-only fallback: a new-messages intent whose thread still
    lacks a verified PASS or SKIPPED summary past delayed_notice_seconds gets ONE
    code-generated degraded notice through the existing outbox — no
    clinical claims, original-check instruction only (spec §19.3).
    Each (root, fingerprint) pair dedupes via delivery_key."""
    cutoff = time.time() - scfg["delayed_notice_seconds"]
    enqueued = 0
    # Only events still undelivered qualify — a base notification that
    # already reached Discord (accepted) or was dropped (suppressed)
    # must never get an extra "新着取得" degraded notice (§19.3). A
    # pending/failed event this old means delivery is genuinely stuck,
    # so the minimal code-generated notice covers the silence.
    events = ledger.db.execute(
        "SELECT event_id,project_id,payload,progress FROM notify_outbox "
        "WHERE kind='new_messages' AND state IN ('pending','failed') "
        "AND created_at<?", (cutoff,))
    for ev in events:
        progress = loads_dict(ev["progress"] or "{}")
        if not isinstance(progress, dict) or progress.get("sent"):
            continue
        ids = arrival_ids(ev["payload"])
        if not ids:
            continue
        ids = ids[:500]      # a malformed fat payload must not wedge the scan
        pid = ev["project_id"]
        history = initial_history_ids(ledger.db, pid, ids)
        ids = [mid for mid in ids if mid not in history]
        if not ids:
            continue
        if enforce_block_reason(ledger.db, scfg, pid) is not None:
            continue
        marks = ",".join("?" * len(ids)) or "NULL"
        roots = {r["r"] for r in ledger.db.execute(
            f"SELECT COALESCE(parent_id,message_id) r FROM messages "
            f"WHERE project_id=? AND message_id IN ({marks})", (pid, *ids))}
        for root in roots:
            import semantic_intake_hold
            semantic_intake_hold.validate_indexes(ledger.db)
            if semantic_intake_hold.has_held_root(ledger.db, pid, root):
                continue
            bundle = semantic_store.thread_bundle(ledger.db, pid, root)
            if bundle is None:
                continue
            fp = bundle["source_fingerprint"]
            arrivals = [m["message_id"] for m in bundle["members"]
                        if m["message_id"] in ids]
            from semantic_send_gate import current_summary
            policy = semantic_policy.policy_fingerprint(scfg)
            if arrivals and all(current_summary(ledger.db, pid, mid, bundle, policy,
                                                fact_source=scfg.get("fact_source")) is not None
                                for mid in arrivals):
                continue
            dkey = payload_hash({"kind": "semantic_notice", "root": root,
                                 "fp": fp, "degraded": 1})
            if ledger.db.in_transaction:
                raise ValueError('semantic_degraded_transaction_active')
            ledger.db.execute('BEGIN IMMEDIATE')
            with ledger.db:
                semantic_intake_hold.validate_indexes(ledger.db)
                if semantic_intake_hold.has_held_root(ledger.db, pid, root):
                    continue
                if outbox_has_delivery(ledger.db, dkey):
                    continue
                from semantic_send_gate import (_SourceUnverified, DeferredSend, FreezeSend, StaleSend,
                                                _degraded_source_gate, _degraded_summaries_ready, _source_event)
                try:
                    source_row, source = _source_event(ledger.db, pid, ev["event_id"])
                    if source_row is None or source_row["state"] == "suppressed":
                        continue
                    source_ids = source.get("message_ids")
                    if (not isinstance(source_ids, list) or not source_ids
                            or any(not positive(mid) for mid in source_ids)
                            or len(set(source_ids)) != len(source_ids)
                            or not arrivals or not set(arrivals).issubset(source_ids)):
                        continue
                    _degraded_source_gate(source_row, False)
                except (_SourceUnverified, DeferredSend, FreezeSend, StaleSend):
                    continue
                current_bundle = semantic_store.thread_bundle(ledger.db, pid, root)
                if current_bundle is None or current_bundle["source_fingerprint"] != fp:
                    continue
                current_ids = source_ids[:500]
                current_ids = set(current_ids) - initial_history_ids(ledger.db, pid, current_ids)
                member_ids = {m["message_id"] for m in current_bundle["members"]}
                if (set(arrivals) != current_ids.intersection(member_ids)
                        or not delivery_hold_clear(ledger.db, pid, ev["event_id"], arrivals,
                                                   degraded=True, registering=True)
                        or _degraded_summaries_ready(ledger.db, pid, current_bundle, arrivals, scfg)):
                    continue
                from inference_version import CURRENT_VERSION, VERSION_KEY
                text = semantic_render.render_degraded(ledger.db, pid)
                receipt = {"delivery_key": dkey, "root_id": root,
                           "src_event_id": ev["event_id"], "fingerprint": fp,
                           "policy_fingerprint": policy, "target_message_ids": arrivals,
                           "notice_text_hash": payload_hash(text),
                           "policy_version": semantic_policy.POLICY_VERSION}
                receipt_id = ledger.artifact_add_tx(
                    "semantic_degraded_notice_receipt", json.dumps(receipt, ensure_ascii=False),
                    project_id=pid, message_id=root,
                    meta={VERSION_KEY: CURRENT_VERSION, "fingerprint": fp,
                          "policy_fingerprint": policy})
                ledger.outbox_add_tx("semantic_notice", pid, {
                    "delivery_key": dkey, "root_id": root,
                    "degraded": True, "src_event_id": ev["event_id"],
                    "fingerprint": fp,
                    "policy_fingerprint": policy,
                    "target_message_ids": arrivals,
                    "text": text, "notice_text_hash": receipt["notice_text_hash"],
                    "degraded_receipt_id": receipt_id,
                    "policy_version": semantic_policy.POLICY_VERSION})
                enqueued += 1
    return enqueued


def plan_exists(db, message_id: int, fp: str,
                 status: str, policy=None) -> bool:
    """A notify_plan for THIS (generation, audit outcome) already
    recorded — replay and crash-retry must not stack duplicate plan
    rows. Keyed on status too: a plan left by a PENDING run does not
    satisfy a later PASS on the same fingerprint."""
    for r in db.execute(
            "SELECT meta FROM artifacts WHERE kind=? AND message_id=?",
            (KIND_PLAN, message_id)):
        m = loads_dict(r["meta"])
        if m is not None and m.get("fingerprint") == fp \
                and m.get("audit_status") == status \
                and (policy is None or m.get("policy_fingerprint") == policy):
            return True
    return False


def record_notice_plan_tx(ledger, pid, root, mid, fp, policy,
                          summary: dict, final_status: str, member: dict,
                          targets: list, *, mode, summary_mode,
                          notification_free, origin, content_quality) -> None:
    """Notice outbox intent and plan row for one target — called INSIDE the
    caller's ``with ledger.db`` with the analysis result."""
    # notification plan + outbox intent commit in the SAME
    # transaction as the analysis result — a crash can never
    # leave a saved summary without its notification intent
    # (§18.3). Reused results re-enter here so an intent lost
    # by an older crash is recreated on the next run. The two
    # dedupes are independent: the plan row keys on
    # (fingerprint, audit_status), the outbox row on its
    # delivery_key — a plan written by an earlier PENDING/shadow
    # run must not block a now-PASS enforce enqueue.
    from inference_version import CURRENT_VERSION, VERSION_KEY
    summary_clean = {k: v for k, v in summary.items()
                     if not k.startswith("_")}
    text = semantic_render.render_notice(ledger.db, pid, root, summary_clean,
                         final_status, targets=targets,
                         quality=content_quality,
                         focus_mid=mid)
    enqueued = False
    skipped_valid = False
    summary_receipt = None
    row = ledger.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind='semantic_summary' "
                            "AND project_id=? AND message_id=? ORDER BY artifact_id DESC LIMIT 1",
                            (pid, mid)).fetchone()
    if row is not None:
        try:
            stored = strict_json(artifact_content.json_text(row["content"]))
            if isinstance(stored, dict) and stored == summary_clean:
                summary_receipt = {"summary_artifact_id": row["artifact_id"],
                                   "summary_hash": payload_hash(stored)}
        except (TypeError, ValueError, RecursionError):
            pass
    if final_status == "SKIPPED":
        from semantic_send_gate import skipped_summary_current
        skipped_valid = skipped_summary_current(ledger.db, pid, mid, fp, policy, member["revision"], summary_mode)
    if (mode == "enforce" and summary_mode == "enforce"
            and (final_status == "PASS" or skipped_valid) and not notification_free
            and summary_receipt is not None):
        # per-target delivery key — one generation emits one
        # notice PER audited target; a shared (root, fp) key
        # would dedup every later target's claims out of the
        # notice while the header still claims them
        dkey = payload_hash({"kind": "semantic_notice",
                             "root": root, "fp": fp,
                             "mid": mid, "policy": policy})
        # per-target eligibility: THIS message must be covered
        # by a stored new_messages intent — a target that only
        # ever arrived via import/replay produces artifacts but
        # no notice, even when a sibling target was notified
        # (INV-20, AT-055)
        src_mid = origin_event_id(ledger.db, pid, [mid])
        if src_mid is not None \
                and not outbox_has_delivery(ledger.db, dkey):
            receipt = {"delivery_key": dkey, "root_id": root, "target_message_id": mid,
                       "src_event_id": src_mid, "fingerprint": fp, "policy_fingerprint": policy,
                       **summary_receipt, "notice_text_hash": payload_hash(text)}
            receipt_id = ledger.artifact_add_tx(
                "semantic_notice_receipt", json.dumps(receipt, ensure_ascii=False),
                project_id=pid, message_id=mid,
                meta={VERSION_KEY: CURRENT_VERSION, "fingerprint": fp, "policy_fingerprint": policy})
            ledger.outbox_add_tx("semantic_notice", pid, {
                "delivery_key": dkey, "root_id": root,
                "target_message_id": mid,
                "target_revision": member["revision"],
                "src_event_id": src_mid, "text": text,
                "fingerprint": fp,
                **summary_receipt,
                "notice_text_hash": payload_hash(text),
                "notice_receipt_id": receipt_id,
                "policy_version": POLICY_VERSION,
                "policy_fingerprint": policy})
            enqueued = True
    if not plan_exists(ledger.db, mid, fp, final_status, policy):
        plan_meta = {VERSION_KEY: CURRENT_VERSION, "fingerprint": fp, "policy_fingerprint": policy,
                     "audit_status": final_status, "publication_mode": summary_mode,
                     "mode": mode,
                     "origin": origin}
        if enqueued:
            plan_meta["enqueued"] = True
        ledger.artifact_add_tx(KIND_PLAN, json.dumps(
            {"root_id": root, "target_message_id": mid,
             "text": text}, ensure_ascii=False),
            project_id=pid, message_id=mid,
            meta=plan_meta)
