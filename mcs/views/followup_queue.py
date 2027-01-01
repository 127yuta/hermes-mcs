"""Shared read-model rows for follow-up lists and the daily digest."""
import json
from datetime import datetime

import clinical_urgency
import initial_import_state
import self_identity
import signal_store
from addressee import addressed_to_us
from message_metadata import mentions_own_station, mentions_self
from message_observations import (
    capture_page,
    decode_metadata,
    get_message_metadata,
    response_observation,
)
from snapshot_access import table_exists
from stamp_format import others_reaction_count
from unanswered_configuration import modules_from_config as _unanswered_modules_from_config
from unanswered_contract import by_signal_type as _unanswered_by_type


_UNANSWERED_REQUEST_TYPES = None


def _unanswered_request_types():
    """Stored types of declaration-driven requests addressed to the own office (#1974)."""
    global _UNANSWERED_REQUEST_TYPES
    if _UNANSWERED_REQUEST_TYPES is None:
        _UNANSWERED_REQUEST_TYPES = frozenset(
            spec.signal_type
            for _mod, spec, kind in _unanswered_by_type(_unanswered_modules_from_config(None)).values()
            if kind == "request")
    return _UNANSWERED_REQUEST_TYPES


def norm_name(text) -> str:
    return "".join(str(text or "").split())


def assignee_matches(assignee, name) -> bool:
    """Stored assignee match for a display name, whitespace-insensitive."""
    who = norm_name(name)
    stored = norm_name(assignee)
    return bool(who) and (stored == who or stored.split("（", 1)[0] == who)


DAY_S = 86400
OWN_POST_DAYS = 7
STALE_ALERT_D = 3
UNREAD = object()


def _has_column(db, table: str, column: str) -> bool:
    return any(row[1] == column for row in db.execute(f"PRAGMA table_info({table})"))


def initial_history_ids(db, rows) -> set:
    """Initial-import history message IDs among ``rows`` (safe on minimal stub schemas)."""
    if not rows:
        return set()
    has_meta = table_exists(db, "message_metadata")
    has_cohort = _has_column(db, "patients", "initial_import")
    if not has_meta and not has_cohort:
        return set()
    history, live = set(), set()
    if has_meta:
        mids = list(dict.fromkeys(r["message_id"] for r in rows))
        for offset in range(0, len(mids), 900):
            group = mids[offset:offset + 900]
            for mid, role in db.execute(
                    "SELECT message_id, CASE WHEN json_valid(content) "
                    "THEN json_extract(content,'$._initial_import.role') END "
                    "FROM message_metadata WHERE source='capture' AND message_id IN ("
                    + ",".join("?" * len(group)) + ")",
                    group):
                if role == "history":
                    history.add(mid)
                elif role == "live":
                    live.add(mid)
    if has_cohort:
        boundaries = {}
        for pid in {r["project_id"] for r in rows
                    if r["message_id"] not in history and r["message_id"] not in live}:
            try:
                state = initial_import_state.load(db, pid)
            except ValueError:
                state = None
            if state is not None:
                boundaries[pid] = state["boundary_ts"]
        for r in rows:
            mid = r["message_id"]
            boundary = boundaries.get(r["project_id"])
            if boundary is not None and mid not in history and mid not in live:
                stamp = r["posted_at_ts"]
                if type(stamp) is not int or stamp < boundary:
                    history.add(mid)
    return history


def age_floor(cfg, since, until):
    """The optional posted-at floor of ``notify_max_age_h`` for a [since, until) window, or None.

    Measured from the window end but never above its start, so days:N keeps N days."""
    max_age = (cfg or {}).get("notify_max_age_h")
    return (min(until - float(max_age) * 3600, since)
            if type(max_age) in (int, float) and max_age > 0 else None)


def new_message_rows(db, since, until, ok, floor=None):
    """Rows first seen in the window, filtered to the caller's project scope and excluding initial-import history."""
    candidates = [r for r in db.execute(
        """SELECT m.message_id, m.project_id, m.profession, m.posted_at_ts
           FROM messages m JOIN patients p ON p.project_id=m.project_id
           WHERE m.first_seen>=? AND m.first_seen<?
              AND COALESCE(m.body_state,'')!='deleted'
           ORDER BY COALESCE(p.is_archived,0), m.first_seen, m.message_id""",
        (since, until))
        if ok(r["project_id"])
        and (floor is None or not r["posted_at_ts"] or r["posted_at_ts"] >= floor)]
    excluded = initial_history_ids(db, candidates)
    return [r for r in candidates if r["message_id"] not in excluded] if excluded else candidates


def urgent_rows(db, since, until, ok, floor=None, rows=None):
    """Urgent rows as ``(project_id, message_id, source)``."""
    rows = new_message_rows(db, since, until, ok, floor) if rows is None else rows
    return [(r["project_id"], r["message_id"], u) for r in rows
            if (u := clinical_urgency.message_urgency(db, r["message_id"]))]


def task_due_rows(db, today, ok, mine_name=None):
    """Open task rows visible to the scope; ``mine_name`` applies the recorded assignee match."""
    return [t for t in db.execute(
        "SELECT request_id, project_id, assignee, due_date, revision FROM requests "
        "WHERE status IN ('open','in_progress') ORDER BY request_id")
        if ok(t["project_id"])
        and (mine_name is None or assignee_matches(t["assignee"], mine_name))]


def open_signal_counts(latest, ok, archived, excluded):
    """Open signal counts split into active/archived patients."""
    by_type = {False: {}, True: {}}
    for c in latest.values():
        if c and c["state"] == "open" and ok(c["project_id"]) \
                and c["type"] not in excluded:
            part = by_type[c["project_id"] in archived]
            part[c["type"]] = part.get(c["type"], 0) + 1
    return by_type


def stale_unacked(db, now, latest=UNREAD):
    """Open alert keys first detected more than STALE_ALERT_D days ago and never acked."""
    if latest is UNREAD:
        latest = signal_store.latest_signal_states(db)
    open_by_key = {k: c for k, c in latest.items()
                   if c and c["state"] == "open"}
    if not open_by_key:
        return []
    stale = set()
    for k, first_open in db.execute(
            "SELECT json_extract(meta,'$.key'), MIN(created_at) "
            "FROM artifacts WHERE kind='signal_v1' AND json_valid(meta) "
            "GROUP BY json_extract(meta,'$.key')"):
        if k in open_by_key and type(first_open) in (int, float) \
                and now - first_open >= STALE_ALERT_D * DAY_S:
            stale.add(k)
    acked = set()
    for (shown,) in db.execute(
            "SELECT m.shown FROM notification_acknowledgements a "
            "JOIN notification_view_manifests m "
            "ON m.manifest_id=a.manifest_id "
            "WHERE a.withdrawn_at IS NULL"):
        try:
            shown_keys = json.loads(shown or "[]")
        except (ValueError, TypeError, RecursionError):
            continue
        if isinstance(shown_keys, list):
            acked.update(k for k in shown_keys if isinstance(k, str))
    return [(k, open_by_key[k]) for k in stale - acked]


def recent_posts(db, until, ok, where="", params=(), days=OWN_POST_DAYS):
    """Recent non-deleted posts in active patient rooms."""
    return [r for r in db.execute(
        "SELECT m.message_id,m.project_id,m.parent_id,m.sender_id,m.posted_at_ts "
        "FROM messages m JOIN patients p ON p.project_id=m.project_id "
        "WHERE m.posted_at_ts>=? AND m.posted_at_ts<? "
        "AND COALESCE(p.is_archived,0)=0 AND COALESCE(m.body_state,'')!='deleted' "
        + where + " ORDER BY m.posted_at_ts,m.message_id",
        (until - days * DAY_S, until, *params)) if ok(r["project_id"])]


def _capture_metadata(db, message_ids) -> dict:
    """Batch-read capture metadata in SQLite-safe chunks (<=900 IDs per query)."""
    ids = list(dict.fromkeys(message_ids))
    if not ids:
        return {}
    out = {}
    for offset in range(0, len(ids), 900):
        out.update(capture_page(db, ids[offset:offset + 900]))
    return out


def response_state(db, row, self_id, as_of, *, meta=None):
    """Response observation facts for one post: (self replied, self reaction, state token)."""
    if meta is None:
        meta = get_message_metadata(db, row["message_id"], as_of=as_of, self_id=self_id)
        observed = meta["response_observation"]
    else:
        observed = response_observation(
            db, row["message_id"], meta, as_of=as_of, self_id=self_id)
    replied = observed["reply"]["state"] == "observed"
    stamp_state = observed["self_reaction"]["state"]
    mine = (bool(observed["self_reaction"]["types"])
            if stamp_state == "observed" else None)
    stamp = ("reaction_invalid" if meta["reactions_status"] == "invalid"
             else "reaction_failed" if stamp_state == "failed"
             else "reaction_missing") if mine is None \
        else ("reaction_present" if mine else "reaction_absent")
    reply = ("reply_present" if replied else "reply_unknown"
             if observed["reply"]["state"] == "unknown" or self_id is None else "reply_absent")
    return replied, mine, (reply, stamp)


def own_unreacted_rows(db, until, ok, self_id):
    """Self-authored root posts with no observed reaction from others."""
    if self_id is None:
        return {"rows": [], "unfetched": 0, "invalid": 0, "self_id_missing": True}
    rows, unfetched, invalid = [], 0, 0
    targets = [r for r in recent_posts(db, until, ok, "AND m.parent_id IS NULL")
               if self_identity.normalize_sender_id(r["sender_id"]) == self_id]
    meta_by_mid = _capture_metadata(db, [r["message_id"] for r in targets])
    for r in targets:
        meta = meta_by_mid[r["message_id"]]
        others = others_reaction_count(meta)
        if others is None:
            invalid += meta["reactions_status"] == "invalid"
            unfetched += meta["reactions_status"] != "invalid"
        elif others == 0:
            rows.append({"project_id": r["project_id"], "message_id": r["message_id"],
                         "posted_at_ts": r["posted_at_ts"], "metadata": meta})
    return {"rows": rows, "unfetched": unfetched, "invalid": invalid,
            "self_id_missing": False}


def addressed_unanswered_rows(db, until, ok, self_id, signals_on,
                              archived=frozenset(), *, latest=UNREAD):
    """Addressed posts without a later self reply/self reaction.

    Returns row facts and acquisition counts; Japanese lines stay in the caller.
    """
    rows, signal_mids = [], set()
    if signals_on:
        if latest is UNREAD:
            latest = signal_store.latest_signal_states(db)
        signal_msgs = []
        for c in latest.values():
            mids = ((c.get("evidence") or {}).get("message_ids") or []) if c else []
            if not (c and c["state"] == "open" and ok(c["project_id"])
                    and c["type"] == "pharmacist_request_unanswered" and mids):
                continue
            msg = db.execute("SELECT message_id,project_id,parent_id,posted_at_ts "
                             "FROM messages WHERE message_id=? AND project_id=?",
                             (mids[0], c["project_id"])).fetchone()
            if not (msg and type(msg["posted_at_ts"]) in (int, float)
                    and until - OWN_POST_DAYS * DAY_S <= msg["posted_at_ts"] < until):
                continue
            signal_mids.add(msg["message_id"])
            signal_msgs.append((c["project_id"], msg))
        signal_meta = (
            _capture_metadata(db, [m["message_id"] for _, m in signal_msgs])
            if signal_msgs and self_id else {}
        )
        for pid, msg in signal_msgs:
            state = (response_state(db, msg, self_id, until, meta=signal_meta[msg["message_id"]])[2]
                     if self_id else ("reply_unknown", "reaction_missing"))
            rows.append({"project_id": pid, "message_id": msg["message_id"],
                         "kind": "signal", "state": state, "posted_at_ts": msg["posted_at_ts"]})
    unknown, station_own, station_other, scanned = 0, 0, 0, 0
    own_users = self_identity.own_sender_ids(db)
    station_ids = self_identity.own_station_ids(db)
    if self_id is not None or own_users or station_ids:
        candidates = recent_posts(db, until, ok, "")
        scanned = len(candidates)
        targets = [r for r in candidates
                   if not (self_id is not None
                           and self_identity.normalize_sender_id(r["sender_id"]) == self_id)]
        meta_by_mid = _capture_metadata(db, [r["message_id"] for r in targets])
        for r in targets:
            meta = meta_by_mid[r["message_id"]]
            hit = addressed_to_us(
                db, r["message_id"], metadata=meta, self_id=self_id,
                own_user_ids=own_users, station_ids=station_ids)
            if hit is None:
                unknown += 1
                continue
            # Without own station IDs a station mention stays undecided; it is
            # never reported as another facility's.
            own_station_hit = mentions_own_station(meta, station_ids)
            if own_station_hit is True:
                station_own += 1
            elif own_station_hit is False and any(m["type"] == "station" for m in meta["mentions"]):
                station_other += 1
            if not hit or r["message_id"] in signal_mids:
                continue
            replied, mine, state = response_state(db, r, self_id, until, meta=meta)
            if not replied and not mine:
                if own_station_hit is True:
                    addressed_kind = "station"
                elif mentions_self(meta, self_id) is True:
                    addressed_kind = "self"
                else:
                    addressed_kind = "staff"
                rows.append({"project_id": r["project_id"], "message_id": r["message_id"],
                             "kind": "mention", "addressed_kind": addressed_kind,
                             "state": state, "posted_at_ts": r["posted_at_ts"]})
    else:
        scanned = len(recent_posts(db, until, ok, ""))
    rows.sort(key=lambda r: r["project_id"] in archived)
    return {"rows": rows, "station": station_own + station_other,
            "station_own": station_own, "station_other": station_other,
            "unknown": unknown,
            "self_id_missing": self_id is None,
            "own_identity_known": bool(own_users or station_ids),
            "scanned": scanned}


_CONTACT_FIELDS = ("contact_id", "thread_id", "patient_id", "result", "contacted_at",
                   "next_staff_id", "next_staff_name", "due_date", "due_time", "overdue")


def unanswered_contacts(read) -> dict:
    """Contacts without a recorded reply, each with who follows up. ``read`` is the caller's care-ledger reader.

    ``total`` and ``by_staff`` count the rows the reader left out too; a ``total`` of None means the ledger was not
    read, never zero."""
    found = read()
    if found["state"] != "ok":
        return {"rows": [], "total": None, "by_staff": {}}
    rows = [{field: item[field] for field in _CONTACT_FIELDS} for item in found["items"]]
    return {"rows": rows, "total": len(rows) + found["omitted"], "by_staff": found["by_staff"]}


def rx_period_rows(latest, ok, archived, today, ahead):
    """Open period-expression signal rows as sorted ``(archived, end_date, project_id)``."""
    ends = []
    for c in latest.values():
        if not c or c["state"] != "open" or c["type"] not in ("rx_period_expiry", "rx_period_lapsed") \
                or not ok(c["project_id"]):
            continue
        try:
            end_d = datetime.strptime(str((c.get("evidence") or {}).get("end")), "%Y-%m-%d").date()
        except ValueError:
            continue
        if (end_d - today).days <= ahead:
            ends.append((c["project_id"] in archived, end_d, c["project_id"]))
    return sorted(set(ends))


def self_reaction_counts(db, since, until, keep=None) -> tuple:
    """Count current self reactions on posts whose capture observation is in the window."""
    if not table_exists(db, "message_metadata"):
        return 0, {}
    rows = db.execute(
        "SELECT x.message_id,m.project_id,x.content,x.checked_at,x.last_error "
        "FROM message_metadata x "
        "JOIN messages m ON m.message_id=x.message_id "
        "JOIN patients p ON p.project_id=m.project_id "
        "WHERE x.source='capture' AND json_valid(x.content) "
        "AND json_extract(x.content,'$.reactions.observed_at')>=? "
        "AND json_extract(x.content,'$.reactions.observed_at')<? "
        "AND COALESCE(p.is_archived,0)=0 AND COALESCE(m.body_state,'')!='deleted'",
        (since, until))
    posts, counts = 0, {}
    for row in rows:
        if keep is not None and row["project_id"] not in keep:
            continue
        meta = decode_metadata((row["content"], row["checked_at"], row["last_error"]))
        types = {r["type"] for r in meta["reactions"] or [] if r["self_reacted"]}
        if not types:
            continue
        posts += 1
        for reaction_type in types:
            counts.setdefault(reaction_type, set()).add(row["message_id"])
    return posts, counts
