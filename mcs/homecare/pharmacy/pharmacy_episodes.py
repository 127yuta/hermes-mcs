"""Visit episodes and work items (#447): where one home visit stands, and the human work hanging off it.

An episode is created ``planned`` for a planned ``pharmacy.home_visit`` — one per visit at most — and
phase transitions are a later issue's workflow API; here only ``accompanying`` is editable. Work items
are non-clinical metadata: create/update/assign cannot confirm, complete or block them, because those
are business-state operations the module workflow owns. The patient of both is always derived
server-side from the visit or episode, never trusted from input, and the same mismatch is refused by
database triggers as well.
"""
from __future__ import annotations

import re
import time

from homecare_records import (
    InvalidFields, calendar_date, get, optional_positive_id, require_actor, require_write_target, text_field, unknown_fields,
)
from homecare_store import Conflict, audit, transaction
from mcs_util import positive

PHASES = ("planned", "departed", "onsite", "visit_finished", "blocked", "cancelled")
ACCOMPANYING = ("unknown", "yes", "no")
WORK_ITEM_KINDS = ("entry", "packaging", "audit", "stapling", "set", "delivery", "drug_history",
                   "report", "plan_review", "dispensing_exception", "remaining_medication")
WORK_ITEM_STATUSES = ("open", "in_progress", "blocked", "done", "cancelled")
PRIORITIES = ("normal", "high", "urgent")
EPISODE_CREATE_FIELDS = ("visit_id", "accompanying")
EPISODE_UPDATE_FIELDS = ("accompanying",)
WORK_ITEM_CREATE_FIELDS = ("episode_id", "kind", "title", "priority", "assignee_staff_id", "due_date")
WORK_ITEM_UPDATE_FIELDS = ("title", "priority", "due_date")
EPISODE_KIND = "pharmacy.home_visit"
PAGE_SIZE = 50


# The visit can be cancelled, restored or reclassified independently. Keep its current
# state separate from the stored episode phase and work item status, including in history.
_VISIT_JOIN = "JOIN visits v ON v.visit_id=e.visit_id AND v.patient_id=e.patient_id "
_VISIT_FIELDS = "v.status AS visit_status,v.kind AS visit_kind"
_EPISODE_READ = (
    f"SELECT e.*,p.name AS patient_name,{_VISIT_FIELDS} FROM pharmacy_visit_episodes e "
    "JOIN patients p ON p.patient_id=e.patient_id " + _VISIT_JOIN)
_WORK_PARENT = (
    "FROM pharmacy_work_items w "
    "JOIN pharmacy_visit_episodes e ON e.episode_id=w.episode_id AND e.patient_id=w.patient_id " + _VISIT_JOIN)
_WORK_READ = (
    f"SELECT w.*,p.name AS patient_name,a.name AS assignee_name,e.visit_id,{_VISIT_FIELDS} " + _WORK_PARENT +
    "JOIN patients p ON p.patient_id=w.patient_id LEFT JOIN staff a ON a.staff_id=w.assignee_staff_id ")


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


def work_item(db, work_item_id):
    row = db.execute(_WORK_READ + "WHERE w.work_item_id=?", (work_item_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def work_items(db, *, patient_id=None, episode_id=None, status=None, assignee=None, before=None,
               limit=PAGE_SIZE, offset=0, patient_ids=None):
    clauses, args = [], []
    if patient_ids is not None:
        clauses.append("w.patient_id IN (" + ",".join("?" for _ in patient_ids) + ")" if patient_ids else "0")
        args.extend(sorted(patient_ids))
    if patient_id is not None:
        clauses.append("w.patient_id=?")
        args.append(patient_id)
    if episode_id is not None:
        clauses.append("w.episode_id=?")
        args.append(episode_id)
    if status is not None:
        if status not in WORK_ITEM_STATUSES:
            raise ValueError("bad_request")
        clauses.append("w.status=?")
        args.append(status)
    if assignee is not None:
        clauses.append("w.assignee_staff_id=?")
        args.append(assignee)
    if before is not None:
        # The previous page's last row may no longer belong to the assignee.
        if offset or not positive(before):
            raise ValueError("bad_request")
        clauses.append("w.work_item_id<?")
        args.append(before)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = db.execute(
        _WORK_READ + where +
        " ORDER BY w.work_item_id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    return [dict(row) for row in rows]


def offboarding_work_items(db, staff_id):
    """Count unfinished assignments, separating those the visit no longer lets staff reassign."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pharmacy_work_items'").fetchone():
        return None
    total, editable = db.execute(
        "SELECT count(*),count(CASE WHEN v.kind=? AND v.status!='cancelled' THEN 1 END) " + _WORK_PARENT +
        "WHERE w.assignee_staff_id=? AND w.status IN ('open','in_progress','blocked')",
        (EPISODE_KIND, staff_id)).fetchone()
    return {"open": editable, "unavailable": total - editable}


def _check_home_visit(visit):
    if visit is None:
        raise ValueError("not_found")
    if visit["kind"] != EPISODE_KIND:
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
    audit(db, actor, "pharmacy.episode.update", episode_id, before, after)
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
        if re.search(r"[\x00\ud800-\udfff]", title):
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
