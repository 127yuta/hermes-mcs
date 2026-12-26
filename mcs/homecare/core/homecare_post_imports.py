"""The occupation-neutral half of importing template posts from the MCS ledger (#1019 stage 2).

The library owns the scan order, the checkpoint, the waiting of incomplete or causally early posts and the retry
after a room is linked. It has no table of its own: a module declares its tables, its templates and what one post
changes as a ``PostImport``, and keeps that declaration as a constant beside its own code.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import json
import re
import time

import homecare_links
from homecare_store import system_audit, transaction
from mcs_contract import valid_id
import patient_channels
import sql_deadline
from site_time import JST
from snapshot_access import table_exists

# Lengths of the copied post's columns in the module's events table.
EVENT_TEXT_LIMITS = {"sender_name": 100, "organization": 100, "posted_at": 40}
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class PostImport:
    """What one module gives the shared import.

    The four relations are the module's own, with the columns of the ``pharmacy_cooperation_*`` ones; their names
    are written into SQL, so they must be constants of the module, never a value from a request or a setting.
    ``parse`` returns the template's fields, at least ``event_kind`` and ``template_no``, or None for another post.
    ``apply(db, registry, patient_id, parsed, source, now)`` writes one post to the module's records and returns
    the case it belongs to, or None.
    """
    events: str
    waiting_events: str
    pending_messages: str
    import_state: str
    # A post without any of these strings is skipped without parsing it.
    markers: tuple[str, ...]
    parse: Callable
    apply: Callable
    # Kinds that concern no single patient: copied, never applied.
    patientless_kinds: frozenset[str]
    # Threaded replies of these kinds wait until the parent post of ``request_kind`` has been imported.
    reply_kinds: frozenset[str]
    request_kind: str
    system_actor: str
    # The audit kinds are ``<audit_prefix>.import``, ``.import_failed``, ``.link`` and ``.apply_failed``.
    audit_prefix: str
    # How many waiting events one scan retries.
    relink_limit: int

    def __post_init__(self):
        for name in (self.events, self.waiting_events, self.pending_messages, self.import_state):
            if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
                raise ValueError(f"not a table name: {name!r}")


def _message_posted_at(row):
    if row["posted_at"]:
        return row["posted_at"][:EVENT_TEXT_LIMITS["posted_at"]]
    if type(row["posted_at_ts"]) in (int, float):
        return datetime.fromtimestamp(row["posted_at_ts"], JST).isoformat(timespec="seconds")
    return ""


def patient_rooms(db, sources):
    """``{project_id: patient_id}`` for every room that is exactly one patient's own confirmed room.

    Automatic registration supports display. Only staff-confirmed sources may change a module's records.
    """
    rooms = {}
    confirmed = homecare_links.confirmed_sources(db, rooms=sources)
    for row in homecare_links.current_rows(db, rooms=sources):
        if row["kind"] == "patient_room" and (row["patient_id"], row["project_id"]) in confirmed:
            rooms.setdefault(row["project_id"], []).append(row["patient_id"])
    return {project_id: patients[0] for project_id, patients in rooms.items() if len(patients) == 1}


@contextmanager
def _savepoint(db):
    """Undo only this block's writes when it fails, leaving the rest of the scan's transaction intact."""
    db.execute("SAVEPOINT coop_post")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK TO coop_post")
        db.execute("RELEASE coop_post")
        raise
    db.execute("RELEASE coop_post")


def _apply_or_failure(spec, db, registry, patient_id, parsed, source, now, blocked_thread_request=False):
    """``(case_id, None)`` once the post is applied, or ``(None, error name)`` with none of its writes kept."""
    if blocked_thread_request:
        return None, "UnimportedThreadRequest"
    try:
        with _savepoint(db):
            return spec.apply(db, registry, patient_id, parsed, source, now), None
    except Exception as error:  # one malformed post must not stop every later post from being imported
        return None, type(error).__name__


def _audit_apply_failure(spec, db, registry, event_id, patient_id, error, source):
    system_audit(db, registry, spec.system_actor, f"{spec.audit_prefix}.apply_failed", event_id, None,
                 {"patient_id": patient_id, "error": error, "match_state": "unlinked"}, source=source)


def _insert_event(spec, db, row, parsed, patient_id, case_id, match_state, now, source_karte_id, source_shared):
    cursor = db.execute(
        f"INSERT INTO {spec.events}(case_id,patient_id,project_id,message_id,template_no,event_kind,"
        "match_state,parent_id,sender_id,sender_name,organization,posted_at,posted_at_ts,body_text,parsed_json,imported_at,"
        "source_karte_id,source_shared) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, patient_id, row["project_id"], row["message_id"], parsed["template_no"], parsed["event_kind"],
         match_state, row["parent_id"], row["sender_id"],
         (row["sender_name"] or "")[:EVENT_TEXT_LIMITS["sender_name"]],
         (row["organization"] or "")[:EVENT_TEXT_LIMITS["organization"]],
         _message_posted_at(row), row["posted_at_ts"], row["body_text"],
         json.dumps(parsed, ensure_ascii=False, sort_keys=True), now, source_karte_id, source_shared))
    return cursor.lastrowid


def _relink_unlinked(spec, ledger_db, db, registry, rooms, now, *, charts, last_seq, legacy_cursor, boundary):
    """Apply already imported events whose room was linked after the first scan.

    Only events in a room that is now a confirmed patient room are read, so posts in rooms that stay unlinked never
    crowd out the ones that can be applied. Only the internal association columns change; the trigger keeps the
    copied post itself immutable. Posts are retried in message order so a later report cannot overtake
    an earlier answer. Threaded responses stay pending until their request has been imported.
    An event that names its patient but stays ``unlinked`` could not be applied; it waits for a person, not a retry.
    """
    if not rooms:
        return 0
    # Materialize once to avoid parsing all rooms again for every unresolved post.
    # Filter before LIMIT so a different chart's old events cannot starve later requests.
    projects = {pid: [charts.get(pid), patient] for pid, patient in rooms.items()}
    rows = db.execute(
        "WITH current AS MATERIALIZED (SELECT CAST(key AS INTEGER) AS project, json_extract(value,'$[0]') AS chart, "
        "json_extract(value,'$[1]') AS patient FROM json_each(?)) "
        f"SELECT e.* FROM {spec.waiting_events} e JOIN current ON e.project_id=current.project "
        "WHERE (e.required_chart IS NULL OR e.required_chart=current.chart) "
        "AND (e.parent_patient_id IS NULL OR e.parent_patient_id=current.patient) "
        f"AND NOT EXISTS(SELECT 1 FROM {spec.pending_messages} p "
        "WHERE p.project_id=e.project_id AND p.message_id<e.message_id AND p.source_shared=0 "
        "AND (p.source_karte_id IS NULL OR p.source_karte_id=current.chart)) "
        "ORDER BY message_id LIMIT ?", (json.dumps(projects), spec.relink_limit)).fetchall()
    relinked = 0
    for row in rows:
        patient_id = rooms[row["project_id"]]
        source = {"project_id": row["project_id"], "message_id": row["message_id"],
                      "parent_id": row["parent_id"], "sender_id": row["sender_id"], "posted_at": row["posted_at"] or ""}
        try:
            parsed = json.loads(row["parsed_json"])
        except (ValueError, TypeError):
            parsed = None
        if not isinstance(parsed, dict):
            # a stored event that can never be applied leaves the retry queue once,
            # with the same failure audit as a post whose application failed
            case_id, error = None, "invalid_event"
        else:
            thread_state = _thread_request_state(spec, ledger_db, db, row, parsed, last_seq, legacy_cursor, boundary)
            if thread_state == "wait":
                continue
            case_id, error = _apply_or_failure(spec, db, registry, patient_id, parsed, source, now,
                                               blocked_thread_request=thread_state == "stale")
        if error is not None:
            db.execute(f"UPDATE {spec.events} SET patient_id=? WHERE event_id=?", (patient_id, row["event_id"]))
            _audit_apply_failure(spec, db, registry, row["event_id"], patient_id, error, source)
            continue
        db.execute(f"UPDATE {spec.events} SET patient_id=?,case_id=?,match_state='linked' WHERE event_id=?",
                   (patient_id, case_id, row["event_id"]))
        system_audit(db, registry, spec.system_actor, f"{spec.audit_prefix}.link", row["event_id"],
                     {"match_state": "unlinked"}, {"patient_id": patient_id, "case_id": case_id, "match_state": "linked"},
                     source=source)
        relinked += 1
    return relinked


def _import_post(spec, db, registry, patient_id, row, parsed, now, *, source_karte_id, source_shared,
                 blocked_thread_request=False):
    """Record one template post and apply it to its patient's ledger; returns the stored match state."""
    source = {"project_id": row["project_id"], "message_id": row["message_id"],
                  "parent_id": row["parent_id"], "sender_id": row["sender_id"], "posted_at": _message_posted_at(row)}
    case_id = error = None
    if row["parent_id"]:
        parent = db.execute(
            f"SELECT source_shared,source_karte_id,patient_id FROM {spec.events} "
            "WHERE project_id=? AND message_id=?", (row["project_id"], row["parent_id"])).fetchone()
        if parent:
            source_shared = source_shared or parent["source_shared"]
            if parent["source_karte_id"] not in (None, source_karte_id) or parent["patient_id"] not in (None, patient_id):
                patient_id = None
    if source_shared:
        patient_id = None
    if parsed["event_kind"] not in spec.patientless_kinds and patient_id is not None and db.execute(
            f"SELECT 1 FROM {spec.waiting_events} WHERE project_id=? "
            "AND (required_chart IS NULL OR required_chart=?) "
            "AND (parent_patient_id IS NULL OR parent_patient_id=?) LIMIT 1",
            (row["project_id"], source_karte_id, patient_id)).fetchone():
        # earlier events of the same room are still waiting for their relink: this
        # post queues behind them instead of overtaking request → answer order
        patient_id = None
    if patient_id is not None and parsed["event_kind"] not in spec.patientless_kinds:
        case_id, error = _apply_or_failure(spec, db, registry, patient_id, parsed, source, now,
                                           blocked_thread_request=blocked_thread_request)
    if parsed["event_kind"] in spec.patientless_kinds:
        stored_patient_id, match_state = None, "not_patient"
    else:
        # A post that could not be applied keeps its patient but stays unlinked, visible for a person to review.
        stored_patient_id, match_state = patient_id, "linked" if patient_id is not None and error is None else "unlinked"
    event_id = _insert_event(spec, db, row, parsed, stored_patient_id, case_id, match_state, now, source_karte_id, source_shared)
    system_audit(db, registry, spec.system_actor, f"{spec.audit_prefix}.import", event_id,
                 None, {"template_no": parsed["template_no"], "event_kind": parsed["event_kind"],
                        "patient_id": stored_patient_id, "case_id": case_id, "match_state": match_state},
                 source=source)
    if error is not None:
        _audit_apply_failure(spec, db, registry, event_id, patient_id, error, source)
    return match_state


def _thread_request_state(spec, ledger_db, homecare_db, row, parsed, last_seq, legacy_cursor, boundary):
    if parsed["event_kind"] not in spec.reply_kinds:
        return "clear"
    parent_id = row["parent_id"]
    if type(parent_id) is not int or parent_id <= 0:
        return "clear"
    if homecare_db.execute(
            f"SELECT 1 FROM {spec.events} WHERE project_id=? AND message_id=?",
            (row["project_id"], parent_id)).fetchone():
        return "clear"
    if homecare_db.execute(
            f"SELECT 1 FROM {spec.pending_messages} WHERE project_id=? AND message_id=?",
            (row["project_id"], parent_id)).fetchone():
        return "wait"
    parent_rows = _messages_by_ids(ledger_db, [parent_id])
    if not parent_rows:
        return "wait"
    parent = parent_rows[0]
    if _body_acquisition_pending(parent):
        return "wait"
    parent_parsed = spec.parse(parent["body_text"] or "")
    if parent_parsed is None or parent_parsed["event_kind"] != spec.request_kind:
        return "clear"
    acquired = ledger_db.execute("SELECT seq FROM message_acquisition WHERE message_id=?", (parent_id,)).fetchone()
    if acquired is not None:
        return "wait" if acquired[0] > last_seq else "stale"
    return "wait" if legacy_cursor < parent_id <= boundary else "stale"


def _body_acquisition_pending(row):
    """Whether this ledger row may still be replaced by its complete body.

    A root post whose list row carries no text is terminal-in-effect; snippets
    and unknown reply bodies are the states the reply/thread jobs can upgrade."""
    state = row["body_state"]
    return state == "snippet" or (state == "unknown" and bool(row["parent_id"]))


def _mark_pending_message(spec, homecare_db, row, now, source_karte_id, source_shared):
    homecare_db.execute(
        f"INSERT INTO {spec.pending_messages}("
        "message_id,project_id,first_seen_at,last_seen_at,source_karte_id,source_shared) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET "
        "project_id=excluded.project_id,last_seen_at=excluded.last_seen_at,"
        "source_karte_id=COALESCE(source_karte_id,excluded.source_karte_id),"
        "source_shared=MAX(source_shared,excluded.source_shared)",
        (row["message_id"], row["project_id"], now, now, source_karte_id, source_shared))


def _clear_pending_message(spec, homecare_db, message_id):
    homecare_db.execute(f"DELETE FROM {spec.pending_messages} WHERE message_id=?", (message_id,))


def _messages_by_ids(ledger_db, message_ids):
    if not message_ids:
        return []
    marks = ",".join("?" for _ in message_ids)
    rows = ledger_db.execute(
        "SELECT message_id,project_id,parent_id,sender_id,sender_name,organization,"
        f"posted_at,posted_at_ts,body_text,body_state FROM messages WHERE message_id IN ({marks})",
        tuple(message_ids)).fetchall()
    by_id = {row["message_id"]: row for row in rows}
    return [by_id[message_id] for message_id in message_ids if message_id in by_id]


def scan_messages(spec, ledger_db, homecare_db, registry, *, limit, now=None):
    """Import newly collected MCS template posts in ledger acquisition order.

    Patient association uses only the human-confirmed patient-room link in the home-care ledger. Posts in
    unlinked or shared rooms are preserved as unlinked events for review rather than guessed from names.
    Snippets, not-yet-fetched reply bodies, and threaded responses whose request has not been imported are kept
    as id-only pending rows and retried when acquisition or a later scan supplies the missing predecessor:
    a partial or causally early template is never imported as if complete, and the checkpoint cannot skip it.
    Each post is isolated, so one that cannot be stored or applied never holds the checkpoint back.
    A ledger read the run deadline interrupts is not such a failure: it is raised. Before the commit the whole scan
    is rolled back and the next run reads the same posts again; in the closing count of what is left, the scan is
    already saved and the next run continues after it.
    """
    now = time.time() if now is None else now
    state = homecare_db.execute(
        f"SELECT last_message_id,last_acquisition_seq,legacy_message_id FROM {spec.import_state} "
        "WHERE state_id=1").fetchone()
    last_message = 0 if state is None else state["last_message_id"]
    last_seq = 0 if state is None else state["last_acquisition_seq"]
    legacy_cursor = 0 if state is None else state["legacy_message_id"]
    boundary = ledger_db.execute(
        "SELECT boundary_message_id FROM message_acquisition_state WHERE state_id=1").fetchone()[0]
    maximum_seq = ledger_db.execute("SELECT COALESCE(MAX(seq),0) FROM message_acquisition").fetchone()[0]
    remaining = max(0, boundary - legacy_cursor) + max(0, maximum_seq - last_seq)
    sources = patient_channels.rooms(ledger_db, None) if table_exists(ledger_db, "patients") else []
    charts = {r["project_id"]: r["karte_id"] for r in sources if valid_id(r["karte_id"])}
    shared_rooms = {r["project_id"] for r in sources if r.get("project_type") == "group"}
    # Rotate the retry window. A permanently incomplete body must not starve
    # a different room beyond the batch boundary. Apply the chosen rows in ID order.
    pending_sources = {mid: (chart, shared) for mid, chart, shared in homecare_db.execute(
        f"SELECT message_id,source_karte_id,source_shared FROM {spec.pending_messages} "
        "ORDER BY last_seen_at,message_id LIMIT ?",
        (max(1, limit // 2),))}
    pending_ids = sorted(pending_sources)
    pending_rows = _messages_by_ids(ledger_db, pending_ids)
    if remaining == 0 and not pending_ids:
        with transaction(homecare_db):
            rooms = patient_rooms(homecare_db, sources)
            relinked = _relink_unlinked(spec, ledger_db, homecare_db, registry, rooms, now, charts=charts,
                                        last_seq=last_seq, legacy_cursor=legacy_cursor, boundary=boundary)
        return {"done": 0, "imported": 0, "unlinked": 0, "relinked": relinked, "pending": 0,
                "last_message_id": last_message, "left": 0}
    scan_budget = max(1, limit - len(pending_rows))
    legacy_rows = [] if legacy_cursor >= boundary else ledger_db.execute(
        "SELECT message_id,project_id,parent_id,sender_id,sender_name,organization,"
        "posted_at,posted_at_ts,body_text,body_state "
        "FROM messages WHERE message_id>? AND message_id<=? ORDER BY message_id LIMIT ?",
        (legacy_cursor, boundary, scan_budget)).fetchall()
    new_budget = max(0, scan_budget - len(legacy_rows))
    new_rows = [] if new_budget == 0 or maximum_seq <= last_seq else ledger_db.execute(
        "SELECT a.seq,m.message_id,m.project_id,m.parent_id,m.sender_id,m.sender_name,m.organization,"
        "m.posted_at,m.posted_at_ts,m.body_text,m.body_state "
        "FROM message_acquisition a JOIN messages m ON m.message_id=a.message_id "
        "WHERE a.seq>? ORDER BY a.seq LIMIT ?",
        (last_seq, new_budget)).fetchall()
    rows = []
    seen_rows = set()
    for row in [*pending_rows, *legacy_rows, *new_rows]:
        if row["message_id"] not in seen_rows:
            rows.append(row)
            seen_rows.add(row["message_id"])
    imported = unlinked = pending = 0
    with transaction(homecare_db):
        rooms = patient_rooms(homecare_db, sources)
        relinked = _relink_unlinked(spec, ledger_db, homecare_db, registry, rooms, now,
                                    charts=charts, last_seq=last_seq, legacy_cursor=legacy_cursor, boundary=boundary)
        seen_pending = {row["message_id"] for row in pending_rows}
        for missing in set(pending_ids) - seen_pending:
            _clear_pending_message(spec, homecare_db, missing)
        blocked_sources = set()
        for row in rows:
            project = row["project_id"]
            first_chart, was_shared = pending_sources.get(row["message_id"], (None, False))
            chart = first_chart or charts.get(project)
            shared = was_shared or project in shared_rooms
            if homecare_db.execute(f"SELECT 1 FROM {spec.events} WHERE message_id=?",
                                   (row["message_id"],)).fetchone():
                _clear_pending_message(spec, homecare_db, row["message_id"])
                continue
            if _body_acquisition_pending(row):
                _mark_pending_message(spec, homecare_db, row, now, chart, shared)
                blocked_sources.add((project, chart, shared))
                pending += 1
                continue
            try:
                body_text = row["body_text"] or ""
                if not any(marker in body_text for marker in spec.markers):
                    _clear_pending_message(spec, homecare_db, row["message_id"])
                    continue
                parsed = spec.parse(body_text)
                if parsed is None:
                    _clear_pending_message(spec, homecare_db, row["message_id"])
                    continue
                thread_state = _thread_request_state(spec, ledger_db, homecare_db, row, parsed, last_seq, legacy_cursor, boundary)
                if thread_state == "wait":
                    _mark_pending_message(spec, homecare_db, row, now, chart, shared)
                    pending += 1
                    continue
                earlier_pending = (project, chart, shared) in blocked_sources or homecare_db.execute(
                    f"SELECT 1 FROM {spec.pending_messages} "
                    "WHERE project_id=? AND message_id<? AND source_shared=? "
                    "AND (source_karte_id IS NULL OR source_karte_id=?) LIMIT 1",
                    (project, row["message_id"], shared, chart)).fetchone() is not None
                if earlier_pending:
                    # A template whose own body is complete still waits behind an older
                    # unresolved predecessor in the same room; request → answer order cannot
                    # be reconstructed if the newer one overtakes it.
                    _mark_pending_message(spec, homecare_db, row, now, chart, shared)
                    pending += 1
                    continue
                _clear_pending_message(spec, homecare_db, row["message_id"])
                with _savepoint(homecare_db):
                    patient = rooms.get(project) if chart == charts.get(project) else None
                    match_state = _import_post(spec, homecare_db, registry, patient, row, parsed, now, source_karte_id=chart,
                                               source_shared=shared, blocked_thread_request=thread_state == "stale")
            except Exception as error:  # e.g. a post without a room id cannot even be recorded as an event
                if sql_deadline.interrupted(error):
                    raise
                system_audit(homecare_db, registry, spec.system_actor, f"{spec.audit_prefix}.import_failed",
                             row["message_id"], None, {"error": type(error).__name__},
                             source={"project_id": row["project_id"], "message_id": row["message_id"]})
                continue
            imported += 1
            unlinked += match_state == "unlinked"
        legacy_checkpoint = legacy_rows[-1]["message_id"] if legacy_rows else legacy_cursor
        checkpoint_seq = new_rows[-1]["seq"] if new_rows else last_seq
        if new_rows:
            checkpoint = new_rows[-1]["message_id"]
        elif legacy_rows:
            checkpoint = legacy_rows[-1]["message_id"]
        else:
            checkpoint = last_message
        homecare_db.execute(
            f"INSERT INTO {spec.import_state}("
            "state_id,last_message_id,last_acquisition_seq,legacy_message_id,updated_at) VALUES(1,?,?,?,?) "
            "ON CONFLICT(state_id) DO UPDATE SET last_message_id=excluded.last_message_id,"
            "last_acquisition_seq=excluded.last_acquisition_seq,legacy_message_id=excluded.legacy_message_id,"
            "updated_at=excluded.updated_at",
            (checkpoint, checkpoint_seq, legacy_checkpoint, now))
    latest_seq = ledger_db.execute("SELECT COALESCE(MAX(seq),0) FROM message_acquisition").fetchone()[0]
    left = max(0, boundary - legacy_checkpoint) + max(0, latest_seq - checkpoint_seq)
    return {"done": len(rows), "imported": imported, "unlinked": unlinked,
            "relinked": relinked, "pending": pending, "last_message_id": checkpoint,
            "left": left}
