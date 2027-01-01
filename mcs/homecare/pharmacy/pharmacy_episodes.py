"""Visit episodes and work items (#447): where one home visit stands, and the human work hanging off it.

An episode is created ``planned`` for a planned pharmacist visit — one per visit at most. Its phase
moves only through ``transition_episode`` and a work item's status only through ``transition_work_item``
(#448); create/update/assign edit metadata and cannot confirm, complete or block either. Finishing the
visit, and completing an audit, a drug history or a report, are a pharmacist's confirmation. The patient
of both is always derived server-side from the visit or episode, never trusted from input, and the same
mismatch is refused by database triggers as well.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime

import homecare_states
import homecare_visits
from homecare_records import (
    InvalidFields, calendar_date, get, optional_positive_id, require_actor, require_write_target, text_field, unknown_fields,
)
from homecare_store import Conflict, audit, in_values, transaction
from mcs_util import positive
from pharmacy_staff import require_pharmacist
from site_time import JST

PHASES = ("planned", "departed", "onsite", "visit_finished", "blocked", "cancelled")
ACCOMPANYING = ("unknown", "yes", "no")
WORK_ITEM_KINDS = ("entry", "packaging", "audit", "stapling", "set", "delivery", "drug_history",
                   "report", "plan_review", "dispensing_exception", "remaining_medication")
WORK_ITEM_STATUSES = ("open", "in_progress", "blocked", "done", "cancelled")
# 中断した訪問は予定へ戻してからやり直す。訪問の終了と中止は終わりの状態で、どこへも変えない。
EPISODE_TRANSITIONS = {
    "planned": frozenset({"departed", "cancelled"}), "departed": frozenset({"onsite", "blocked", "cancelled"}),
    "onsite": frozenset({"visit_finished", "blocked"}), "blocked": frozenset({"planned", "cancelled"}),
    "visit_finished": frozenset(), "cancelled": frozenset()}
WORK_ITEM_TRANSITIONS = {
    "open": frozenset({"in_progress", "blocked", "done", "cancelled"}),
    "in_progress": frozenset({"open", "blocked", "done", "cancelled"}),
    "blocked": frozenset({"open", "in_progress", "cancelled"}), "done": frozenset(), "cancelled": frozenset()}
CLINICAL_WORK_KINDS = frozenset({"audit", "drug_history", "report"})
UNFINISHED = ("open", "in_progress", "blocked")
# The work a phase opens. Drug history and report follow the delivery, which has its own record later.
PHASE_WORK = {"departed": (("entry", "入力"),),
              "visit_finished": (("delivery", "配達"),)}
PRIORITIES = ("normal", "high", "urgent")
REASON_LIMIT = 500
EPISODE_CREATE_FIELDS = ("visit_id", "accompanying")
EPISODE_UPDATE_FIELDS = ("accompanying",)
WORK_ITEM_CREATE_FIELDS = ("episode_id", "kind", "title", "priority", "assignee_staff_id", "due_date")
WORK_ITEM_UPDATE_FIELDS = ("title", "priority", "due_date")
EPISODE_KINDS = tuple("pharmacy." + name for name in (
    "home_visit", "emergency_visit", "physician_joint", "emergency_joint", "multi_staff", "transition_initial", "leftover_check"))
PAGE_SIZE = 50
_UNSTORABLE = re.compile(r"[\x00\ud800-\udfff]")


# The visit can be cancelled, restored or reclassified independently. Keep its current
# state separate from the stored episode phase and work item status, including in history.
_VISIT_JOIN = "JOIN visits v ON v.visit_id=e.visit_id AND v.patient_id=e.patient_id "
_VISIT_FIELDS = "v.status AS visit_status,v.kind AS visit_kind"
_EPISODE_READ = (
    f"SELECT e.*,p.name AS patient_name,v.created_at AS visit_created_at,v.visit_date,v.start_time,{_VISIT_FIELDS} "
    "FROM pharmacy_visit_episodes e "
    "JOIN patients p ON p.patient_id=e.patient_id " + _VISIT_JOIN)
WORK_VISIT_JOIN = (
    "JOIN pharmacy_visit_episodes e ON e.episode_id=x.episode_id AND e.patient_id=x.patient_id " + _VISIT_JOIN)
_WORK_PARENT = "FROM pharmacy_work_items x " + WORK_VISIT_JOIN
_WORK_READ = (
    f"SELECT x.*,p.name AS patient_name,a.name AS assignee_name,e.visit_id,v.visit_date,{_VISIT_FIELDS} " + _WORK_PARENT +
    "JOIN patients p ON p.patient_id=x.patient_id LEFT JOIN staff a ON a.staff_id=x.assignee_staff_id ")


def episode(db, episode_id):
    row = db.execute(_EPISODE_READ + "WHERE e.episode_id=?", (episode_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def episode_events(db, episode_id):
    return [dict(row) for row in db.execute(
        "SELECT * FROM pharmacy_episode_events WHERE episode_id=? ORDER BY event_id", (episode_id,))]


def episodes_of_patient(db, patient_id, *, limit=PAGE_SIZE, offset=0):
    get(db, "patient", patient_id)
    rows = db.execute(
        _EPISODE_READ + "WHERE e.patient_id=? ORDER BY e.episode_id DESC LIMIT ? OFFSET ?",
        (patient_id, limit, offset)).fetchall()
    return [dict(row) for row in rows]


def episode_of_visit(db, visit_id, *, patient_id=None):
    row = db.execute(_EPISODE_READ + "WHERE e.visit_id=?", (visit_id,)).fetchone()
    if row is not None and patient_id is not None and row["patient_id"] != patient_id:
        raise ValueError("not_found")
    return None if row is None else dict(row)


def visit_progress(db, visit_ids):
    """Where each visit stands: None when a visit that can have an episode has none, no key when it cannot have one."""
    return progress_index(db, visit_ids)[0]


def visit_unsaved(db, visit_ids):
    """Unsaved-evidence for the round's return list (#1954): a done visit whose episode never closed.

    The episode follows the physical visit to ``visit_finished``; a done visit whose episode is missing or
    still mid-phase has work nobody closed out. States beyond ``unrecorded`` are not invented here: the
    pharmacy ledger does not yet distinguish a save whose outcome is unknown from one never attempted."""
    if not visit_ids:
        return {}
    progress, _episodes = progress_index(db, visit_ids)
    marks, params = in_values(visit_ids)
    statuses = {row["visit_id"]: row["status"] for row in db.execute(
        f"SELECT visit_id,status FROM visits WHERE visit_id IN ({marks})", params)}
    found = {}
    for vid in visit_ids:
        if statuses.get(vid) != "done" or vid not in progress:
            continue
        record = progress[vid]
        if record is None or record["phase"] not in ("visit_finished", "cancelled"):
            found[vid] = {"state": "unrecorded"}
    return found


def progress_index(db, visit_ids, *, rows=None):
    """Expose progress only for visible visits, even if the read also covered historical episodes."""
    if not visit_ids:
        return {}, {}
    visible = set(visit_ids)
    if rows is None:
        marks, params = in_values(visible)
        rows = db.execute(
            "SELECT v.visit_id,v.kind,e.episode_id,e.phase,e.departed_at,e.onsite_at,e.version AS episode_version "
            "FROM visits v LEFT JOIN pharmacy_visit_episodes e ON e.visit_id=v.visit_id AND e.patient_id=v.patient_id "
            f"WHERE v.visit_id IN ({marks})", params)
    progress, episodes = {}, {}
    for row in rows:
        vid = row["visit_id"]
        if vid not in visible:
            continue
        if row["episode_id"] is not None:
            progress[vid] = dict(phase=row["phase"], departed_at=row["departed_at"], onsite_at=row["onsite_at"],
                                 version=row["episode_version"])
            episodes[vid] = row["episode_id"]
        elif row["kind"] in EPISODE_KINDS:
            progress[vid] = None
    return progress, episodes


def work_item(db, work_item_id):
    row = db.execute(_WORK_READ + "WHERE x.work_item_id=?", (work_item_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


# Urgent work first, then high; inside one priority the nearest due date, and work without a due date last.
_WORK_ORDERS = {
    "newest": "x.work_item_id DESC",
    "due": "CASE x.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,x.due_date IS NULL,x.due_date,x.work_item_id",
    "completed": "x.completed_at DESC,x.work_item_id DESC",
}


def _work_filter(*, patient_id=None, episode_id=None, status=None, assignee=None, before=None, record_id=None,
                 visit_date=None, through=None, overdue_on=None, completed_on=None, patient_ids=None):
    clauses, args = [], []
    if patient_ids is not None:
        clauses.append("x.patient_id IN (" + ",".join("?" for _ in patient_ids) + ")" if patient_ids else "0")
        args.extend(sorted(patient_ids))
    if patient_id is not None:
        clauses.append("x.patient_id=?")
        args.append(patient_id)
    if record_id is not None:
        clauses.append("x.work_item_id=?")
        args.append(record_id)
    if through is not None:
        clauses.append("v.visit_date<=? AND v.status!='cancelled' AND x.status IN (?,?,?)")
        args.extend((through, *UNFINISHED))
        clauses.append(f"v.kind IN ({','.join('?' * len(EPISODE_KINDS))})")
        args.extend(EPISODE_KINDS)
    if overdue_on is not None:
        clauses.append("x.due_date<?")
        args.append(overdue_on)
    if completed_on is not None:
        start = datetime.combine(date.fromisoformat(completed_on), datetime.min.time(), JST).timestamp()
        clauses.append("x.status='done' AND x.completed_at>=? AND x.completed_at<?")
        args.extend((start, start + 86400))
    if visit_date is not None:
        clauses.append("v.visit_date=?")
        args.append(visit_date)
    if episode_id is not None:
        clauses.append("x.episode_id=?")
        args.append(episode_id)
    if status is not None:
        if status not in WORK_ITEM_STATUSES:
            raise ValueError("bad_request")
        clauses.append("x.status=?")
        args.append(status)
    if assignee == "none":
        clauses.append("x.assignee_staff_id IS NULL")
    elif assignee is not None:
        clauses.append("x.assignee_staff_id=?")
        args.append(assignee)
    if before is not None:
        if not positive(before):
            raise ValueError("bad_request")
        clauses.append("x.work_item_id<?")
        args.append(before)
    return f"WHERE {' AND '.join(clauses)}" if clauses else "", args


def work_items(db, *, order="newest", before=None, limit=PAGE_SIZE, offset=0, **filters):
    # The previous page's last row may no longer belong to the assignee, and its id marks a place only in id order.
    if order not in _WORK_ORDERS or before is not None and (offset or order != "newest"):
        raise ValueError("bad_request")
    where, args = _work_filter(before=before, **filters)
    rows = db.execute(f"{_WORK_READ}{where} ORDER BY {_WORK_ORDERS[order]} LIMIT ? OFFSET ?", (*args, limit, offset))
    return [dict(row) for row in rows]


def work_totals(db, *, through, patient_ids=None):
    """How much unfinished work the board holds up to ``through``, and how much of it needs a look first."""
    where, args = _work_filter(through=through, patient_ids=patient_ids)
    return dict(db.execute(
        "SELECT COUNT(*) AS count,COUNT(CASE WHEN x.due_date<? THEN 1 END) AS overdue,"
        "COUNT(CASE WHEN x.assignee_staff_id IS NULL THEN 1 END) AS unassigned,"
        "COUNT(CASE WHEN x.status='blocked' THEN 1 END) AS blocked " + _WORK_PARENT + where, (through, *args)).fetchone())


def offboarding_work_items(db, staff_id):
    """Count unfinished assignments, separating those the visit no longer lets staff reassign."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pharmacy_work_items'").fetchone():
        return None
    total, editable = db.execute(
        f"SELECT count(*),count(CASE WHEN v.kind IN ({','.join('?' * len(EPISODE_KINDS))}) AND v.status!='cancelled' THEN 1 END) " + _WORK_PARENT +
        "WHERE x.assignee_staff_id=? AND x.status IN ('open','in_progress','blocked')",
        (*EPISODE_KINDS, staff_id)).fetchone()
    return {"open": editable, "unavailable": total - editable}


def _check_home_visit(visit):
    if visit is None:
        raise ValueError("not_found")
    if visit["kind"] not in EPISODE_KINDS:
        raise ValueError("invalid_visit_kind")


def _episode_visit_for_write(db, episode_id):
    """Recheck the visit inside each write. A finished visit can still need reports and other follow-up."""
    visit = db.execute(
        "SELECT v.patient_id,v.kind,v.status FROM pharmacy_visit_episodes e " + _VISIT_JOIN +
        "WHERE e.episode_id=?",
        (episode_id,)).fetchone()
    _check_home_visit(visit)
    if visit["status"] == "cancelled":
        raise ValueError("visit_cancelled")
    return visit


def create_episode_tx(db, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("episode write outside transaction")
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    require_actor(db, actor)
    bad = unknown_fields(values, EPISODE_CREATE_FIELDS)
    visit_id = values.get("visit_id")
    if not positive(visit_id):
        bad.append("visit_id")
    accompanying = values.get("accompanying", "unknown")
    if accompanying not in ACCOMPANYING:
        bad.append("accompanying")
    if bad:
        raise InvalidFields(bad)
    visit = db.execute("SELECT patient_id, kind, status FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    _check_home_visit(visit)
    if visit["status"] != "planned":
        raise ValueError("visit_not_planned")
    if db.execute("SELECT 1 FROM pharmacy_visit_episodes WHERE visit_id=?", (visit_id,)).fetchone() is not None:
        raise ValueError("episode_exists")
    now = time.time()
    episode_id = db.execute(
        "INSERT INTO pharmacy_visit_episodes(visit_id,patient_id,accompanying,created_at,updated_at)"
        " VALUES(?,?,?,?,?)", (visit_id, visit["patient_id"], accompanying, now, now)).lastrowid
    db.execute(
        "INSERT INTO pharmacy_episode_events(episode_id,from_phase,to_phase,actor_staff_id,at) VALUES(?,?,?,?,?)",
        (episode_id, None, "planned", actor, now))
    created = episode(db, episode_id)
    audit(db, actor, "pharmacy.episode.create", episode_id, None, created)
    return created


def create_episode(db, values, *, actor):
    with transaction(db):
        return create_episode_tx(db, values, actor=actor)


def _reason(value, target):
    """The stripped reason; blocking and cancelling need one."""
    bad = []
    text = text_field({"reason": value}, bad, "reason", REASON_LIMIT)
    if bad or _UNSTORABLE.search(text):
        raise InvalidFields(["reason"])
    if not text and target in ("blocked", "cancelled"):
        raise ValueError("reason_required")
    return text


def open_phase_work(db, episode_id, phase, *, actor):
    """Open the work the phase starts, except a kind that already has an unfinished item in this episode."""
    for kind, title in PHASE_WORK.get(phase, ()):
        if db.execute("SELECT 1 FROM pharmacy_work_items WHERE episode_id=? AND kind=? AND status IN (?,?,?)",
                      (episode_id, kind, *UNFINISHED)).fetchone() is None:
            create_work_item_tx(db, {"episode_id": episode_id, "kind": kind, "title": title}, actor=actor)


def entry_receipts(db, visit_id, patient_id):
    """Keep the recorded link for history, but count only a current prescription as entered."""
    return db.execute(
        "SELECT r.receipt_id,x.prescription_id FROM pharmacy_rx_receipts r "
        "LEFT JOIN pharmacy_prescriptions x ON x.prescription_id=r.prescription_id "
        "AND x.patient_id=r.patient_id AND x.voided_at IS NULL "
        "WHERE r.visit_id=? AND r.patient_id=? AND r.cancelled_at IS NULL ORDER BY r.receipt_id",
        (visit_id, patient_id)).fetchall()


def _entry_waiting(db, visit_id, patient_id):
    """No active receipt yet leaves entry work undecided, including cancellation of the only receipt."""
    rows = entry_receipts(db, visit_id, patient_id)
    return any(rx is None for _, rx in rows) if rows else None


def settle_prescription_entries(db, prescription_id, *, actor):
    """Voiding or restoring a prescription can affect several receipts across visits."""
    visits = db.execute("SELECT DISTINCT visit_id FROM pharmacy_rx_receipts WHERE prescription_id=? "
                        "AND visit_id IS NOT NULL AND cancelled_at IS NULL", (prescription_id,)).fetchall()
    for visit, in visits:
        settle_entry_work(db, visit, actor=actor)


def settle_entry_work(db, visit_id, *, actor):
    """Keep the visit's prescription entry in step with its receipts, inside the receipt's own transaction.

    Nothing waiting completes the unfinished entry; a receipt that waits again after that opens a new one, because
    done is final. Without an episode, or for a visit that no longer takes this work, there is nothing to keep.
    """
    if not db.in_transaction:
        raise RuntimeError("work item write outside transaction")
    if visit_id is None:
        return
    kinds = ",".join("?" * len(EPISODE_KINDS))
    row = db.execute("SELECT e.episode_id,e.phase,e.patient_id FROM pharmacy_visit_episodes e " + _VISIT_JOIN +
                     f"WHERE e.visit_id=? AND e.phase!='cancelled' AND v.status!='cancelled' AND v.kind IN ({kinds})",
                     (visit_id, *EPISODE_KINDS)).fetchone()
    if row is None:
        return
    waiting = _entry_waiting(db, visit_id, row["patient_id"])
    if waiting is None:
        return
    entries = db.execute("SELECT work_item_id,status FROM pharmacy_work_items WHERE episode_id=? AND kind='entry' "
                         "ORDER BY work_item_id", (row["episode_id"],)).fetchall()
    if waiting:
        # A late receipt can arrive after finishing without a prescription or without departing.
        if row["phase"] in ("departed", "onsite", "visit_finished") or any(entry["status"] == "done" for entry in entries):
            open_phase_work(db, row["episode_id"], "departed", actor=actor)
        return
    for entry in entries:
        # A blocked entry keeps the reason someone wrote; it is resumed by hand first.
        if homecare_states.allows(WORK_ITEM_TRANSITIONS, entry["status"], "done"):
            _set_work_item_status(db, work_item(db, entry["work_item_id"]), "done", "受け取った処方箋を処方に結んだため",
                                  actor=actor)


def _finish_visit(db, registry, visit_id, *, actor, values=None):
    """Mark the visit done through the visit's own checked edit, unless someone already did."""
    visit = homecare_visits.visit(db, visit_id)
    if visit["status"] != "done":
        homecare_visits.update_tx(db, registry, visit_id, {**(values or {}), "status": "done"}, expected_version=visit["version"],
                                  actor=actor)


def _audit_phase(row):
    return {key: row[key] for key in ("visit_id", "phase", "version", "accompanying")}


def transition_episode_tx(db, registry, episode_id, to_phase, *, reason, expected_version, actor, run=False, values=None):
    """Move an episode one phase on, with its event, the visit's completion and its work items in one transaction."""
    require_write_target(db, actor, "episode", episode_id)
    if type(expected_version) is not int:
        raise InvalidFields(["expected_version"])
    if to_phase not in PHASES:
        raise InvalidFields(["to_phase"])
    if to_phase == "visit_finished":
        require_pharmacist(db, actor, registry)
    before = episode(db, episode_id)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    if not EPISODE_TRANSITIONS[before["phase"]]:
        raise ValueError("episode_closed")
    # The visit screen can skip unrecorded stages without inventing timestamps or events.
    skip = run and (before["phase"], to_phase) in {
        ("planned", "onsite"), ("planned", "visit_finished"), ("departed", "visit_finished")}
    if not skip and not homecare_states.allows(EPISODE_TRANSITIONS, before["phase"], to_phase):
        raise ValueError("bad_transition")
    reason = _reason(reason, to_phase)
    # An episode whose visit was cancelled or became another kind can still be closed; from onsite that goes
    # through blocked.
    if to_phase not in ("blocked", "cancelled"):
        _episode_visit_for_write(db, episode_id)
    elif to_phase == "cancelled" and before["visit_status"] == "done":
        # Cancelling is final and drops the audit, drug history and report a visit that happened still needs.
        raise ValueError("bad_transition")
    now = time.time()
    changes = {"phase": to_phase, "blocked_reason": reason if to_phase == "blocked" else None}
    if to_phase == "planned":
        # The next attempt has its own times; the earlier ones stay in the events.
        changes.update(departed_at=None, onsite_at=None)
    elif to_phase != "blocked":
        changes[f"{to_phase}_at"] = now
    if to_phase == "cancelled":
        changes["cancel_reason"] = reason
    db.execute(f"UPDATE pharmacy_visit_episodes SET {','.join(f'{field}=?' for field in changes)},"
               "version=version+1,updated_at=? WHERE episode_id=? AND version=?",
               (*changes.values(), now, episode_id, expected_version))
    db.execute(
        "INSERT INTO pharmacy_episode_events(episode_id,from_phase,to_phase,reason,actor_staff_id,at)"
        " VALUES(?,?,?,?,?,?)", (episode_id, before["phase"], to_phase, reason, actor, now))
    if to_phase == "visit_finished":
        _finish_visit(db, registry, before["visit_id"], actor=actor, values=values)
    # A receipt and its prescription may both have arrived before departure.
    if to_phase != "departed" or _entry_waiting(db, before["visit_id"], before["patient_id"]) is not False:
        open_phase_work(db, episode_id, to_phase, actor=actor)
    if to_phase == "cancelled":
        for row in db.execute("SELECT work_item_id FROM pharmacy_work_items WHERE episode_id=? AND status IN (?,?,?)"
                              " ORDER BY work_item_id", (episode_id, *UNFINISHED)).fetchall():
            _set_work_item_status(db, work_item(db, row["work_item_id"]), "cancelled", "", actor=actor)
    after = episode(db, episode_id)
    audit(db, actor, "pharmacy.episode.transition", episode_id, _audit_phase(before), _audit_phase(after))
    return after


def transition_episode(db, registry, episode_id, to_phase, *, reason, expected_version, actor):
    with transaction(db):
        return transition_episode_tx(db, registry, episode_id, to_phase, reason=reason,
                                     expected_version=expected_version, actor=actor)


def update_episode_tx(db, episode_id, values, *, expected_version, actor):
    require_write_target(db, actor, "episode", episode_id)
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise InvalidFields(["values"])
    bad = unknown_fields(values, EPISODE_UPDATE_FIELDS)
    accompanying = values.get("accompanying")
    if accompanying not in ACCOMPANYING:
        bad.append("accompanying")
    if bad:
        raise InvalidFields(bad)
    before = episode(db, episode_id)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    _episode_visit_for_write(db, episode_id)
    db.execute("UPDATE pharmacy_visit_episodes SET accompanying=?,version=version+1,updated_at=?"
               " WHERE episode_id=? AND version=?", (accompanying, time.time(), episode_id, expected_version))
    after = episode(db, episode_id)
    audit(db, actor, "pharmacy.episode.update", episode_id, _audit_phase(before), _audit_phase(after))
    return after


def update_episode(db, episode_id, values, *, expected_version, actor):
    with transaction(db):
        return update_episode_tx(db, episode_id, values, expected_version=expected_version, actor=actor)


def _due_date(values, bad):
    value = values.get("due_date")
    if value in (None, ""):
        return None
    if not calendar_date(value):
        bad.append("due_date")
    return value


def _work_item_details(values, bad, *, before=None):
    if before is not None and "title" not in values:
        title = before["title"]
    else:
        title = text_field(values, bad, "title", 100, required=True)
        # SQLite length() stops at NUL, and unpaired JSON surrogates cannot be bound as UTF-8.
        if _UNSTORABLE.search(title):
            bad.append("title")
    priority = values.get("priority", before["priority"] if before else "normal")
    if priority not in PRIORITIES:
        bad.append("priority")
    due_date = before["due_date"] if before and "due_date" not in values else _due_date(values, bad)
    return title, priority, due_date


def _clean_work_item_create(db, values):
    bad = unknown_fields(values, WORK_ITEM_CREATE_FIELDS)
    episode_id = values.get("episode_id")
    if not positive(episode_id):
        bad.append("episode_id")
    kind = values.get("kind")
    if kind not in WORK_ITEM_KINDS:
        bad.append("kind")
    title, priority, due_date = _work_item_details(values, bad)
    assignee = optional_positive_id(values, bad, "assignee_staff_id")
    if assignee is not None and db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone() is None:
        bad.append("assignee_staff_id")
    if bad:
        raise InvalidFields(bad)
    return {"episode_id": episode_id, "kind": kind, "title": title, "priority": priority,
            "assignee_staff_id": assignee, "due_date": due_date}


def create_work_item_tx(db, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("work item write outside transaction")
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    require_actor(db, actor)
    row = _clean_work_item_create(db, values)
    parent = _episode_visit_for_write(db, row["episode_id"])
    if db.execute("SELECT phase FROM pharmacy_visit_episodes WHERE episode_id=?",
                  (row["episode_id"],)).fetchone()["phase"] == "cancelled":
        raise ValueError("episode_closed")  # its work was cancelled with it
    now = time.time()
    work_item_id = db.execute(
        "INSERT INTO pharmacy_work_items(episode_id,patient_id,kind,title,priority,assignee_staff_id,due_date,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (row["episode_id"], parent["patient_id"], row["kind"], row["title"], row["priority"],
         row["assignee_staff_id"], row["due_date"], now, now)).lastrowid
    created = work_item(db, work_item_id)
    audit(db, actor, "pharmacy.work_item.create", work_item_id, None, created)
    return created


def create_work_item(db, values, *, actor):
    with transaction(db):
        return create_work_item_tx(db, values, actor=actor)


def update_work_item_tx(db, work_item_id, values, *, expected_version, actor):
    require_write_target(db, actor, "work_item", work_item_id)
    if not isinstance(values, dict) or not values or type(expected_version) is not int:
        raise InvalidFields(["values"])
    before = work_item(db, work_item_id)
    bad = unknown_fields(values, WORK_ITEM_UPDATE_FIELDS)
    title, priority, due_date = _work_item_details(values, bad, before=before)
    if bad:
        raise InvalidFields(bad)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    _episode_visit_for_write(db, before["episode_id"])
    db.execute("UPDATE pharmacy_work_items SET title=?,priority=?,due_date=?,version=version+1,updated_at=?"
               " WHERE work_item_id=? AND version=?",
               (title, priority, due_date, time.time(), work_item_id, expected_version))
    after = work_item(db, work_item_id)
    audit(db, actor, "pharmacy.work_item.update", work_item_id, before, after)
    return after


def update_work_item(db, work_item_id, values, *, expected_version, actor):
    with transaction(db):
        return update_work_item_tx(db, work_item_id, values, expected_version=expected_version, actor=actor)


def assign_work_item_tx(db, work_item_id, staff_id, *, expected_version, actor):
    require_write_target(db, actor, "work_item", work_item_id)
    if type(expected_version) is not int:
        raise InvalidFields(["values"])
    if not positive(staff_id) or db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (staff_id,)).fetchone() is None:
        raise InvalidFields(["staff_id"])
    before = work_item(db, work_item_id)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    _episode_visit_for_write(db, before["episode_id"])
    db.execute("UPDATE pharmacy_work_items SET assignee_staff_id=?,version=version+1,updated_at=?"
               " WHERE work_item_id=? AND version=?", (staff_id, time.time(), work_item_id, expected_version))
    after = work_item(db, work_item_id)
    audit(db, actor, "pharmacy.work_item.assign", work_item_id, before, after)
    return after


def assign_work_item(db, work_item_id, staff_id, *, expected_version, actor):
    with transaction(db):
        return assign_work_item_tx(db, work_item_id, staff_id, expected_version=expected_version, actor=actor)


def _set_work_item_status(db, before, status, reason, *, actor):
    """Write one status change; the caller has checked that it is allowed."""
    now = time.time()
    done = status == "done"
    db.execute("UPDATE pharmacy_work_items SET status=?,blocked_reason=?,completed_by=?,completed_at=?,"
               "version=version+1,updated_at=? WHERE work_item_id=? AND version=?",
               (status, reason if status == "blocked" else None, actor if done else None, now if done else None,
                now, before["work_item_id"], before["version"]))
    after = work_item(db, before["work_item_id"])
    # The table keeps only a blocking reason, so the audit entry carries the reason of any change.
    audit(db, actor, "pharmacy.work_item.transition", before["work_item_id"], before,
          {**after, **({"reason": reason} if reason else {})})
    return after


def transition_work_item_tx(db, registry, work_item_id, to_status, *, reason, expected_version, actor):
    """Move a work item to another status; completing an audit, a drug history or a report is a pharmacist's."""
    require_write_target(db, actor, "work_item", work_item_id)
    if type(expected_version) is not int:
        raise InvalidFields(["expected_version"])
    if to_status not in WORK_ITEM_STATUSES:
        raise InvalidFields(["to_status"])
    before = work_item(db, work_item_id)
    if to_status == "done" and before["kind"] in CLINICAL_WORK_KINDS:
        require_pharmacist(db, actor, registry)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    if not homecare_states.allows(WORK_ITEM_TRANSITIONS, before["status"], to_status):
        raise ValueError("bad_transition")
    reason = _reason(reason, to_status)
    if to_status != "cancelled":
        _episode_visit_for_write(db, before["episode_id"])
    return _set_work_item_status(db, before, to_status, reason, actor=actor)


def transition_work_item(db, registry, work_item_id, to_status, *, reason, expected_version, actor):
    with transaction(db):
        return transition_work_item_tx(db, registry, work_item_id, to_status, reason=reason,
                                       expected_version=expected_version, actor=actor)
