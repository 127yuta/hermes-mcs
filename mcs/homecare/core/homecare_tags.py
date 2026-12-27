"""患者のタグ（#645）: 事業所が決める短い印の一覧と、患者への付け外し。

出す範囲（visibility）はタグごとに決め、``for_patients`` が求められた面に合わせてサーバー側で落とす。
``visit_sheet_only`` の印は訪問票だけに出し、予定・患者一覧・帳票・地図の応答には載せない。
一覧を変えられるのは管理者だけ、付け外しは職員ができる。無効にしたタグは新しく付けられず、付いていた印は残る。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time

import homecare_records as records
from homecare_store import Conflict, audit, transaction
from mcs_util import positive

NAME_LIMIT = 12
PATIENT_LIMIT = 5
# The order the marks are read in: what keeps people safe first, then how to get in, whom to call, the rest.
CATEGORIES = ("safety", "access", "contact", "other")
VISIBILITIES = ("everywhere", "visit_sheet_only")
# Where a patient's marks are shown. Only the visit sheet carries those limited to it.
SURFACES = ("list", "visit_sheet")
_RANK = "CASE t.category WHEN 'safety' THEN 0 WHEN 'access' THEN 1 WHEN 'contact' THEN 2 ELSE 3 END, t.tag_id"


def for_patients(db, patient_ids, surface):
    """``{patient_id: [name, ...]}`` of the marks ``surface`` may show, in one read however many patients.

    A patient without one is absent: that is never a statement that nothing applies."""
    if surface not in SURFACES:
        raise ValueError("unknown tag surface")
    ids = sorted(set(patient_ids))
    if not ids:
        return {}
    shown = "" if surface == "visit_sheet" else " AND t.visibility='everywhere'"
    found = {}
    for row in db.execute(
            "SELECT p.patient_id,t.name FROM patient_tags p JOIN tags t USING(tag_id) WHERE p.removed_at IS NULL "
            f"AND p.patient_id IN (SELECT value FROM json_each(?)){shown} ORDER BY p.patient_id,{_RANK}",
            (json.dumps(ids),)):
        found.setdefault(row["patient_id"], []).append(row["name"])
    return found


def _public(row):
    return {**{key: row[key] for key in ("tag_id", "name", "category", "visibility", "version")},
            "active": bool(row["active"])}


def catalogue(db):
    """Every tag of the office in reading order, disabled ones included."""
    return [_public(row) for row in db.execute(f"SELECT t.* FROM tags t ORDER BY {_RANK}")]


def _tag(db, tag_id):
    row = db.execute("SELECT * FROM tags WHERE tag_id=?", (tag_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return _public(row)


def _name(values, bad):
    name = records.text_field(values, bad, "name", NAME_LIMIT, required=True)
    if any(ord(char) < 32 for char in name):
        bad.append("name")
    return name


def create(db, values, *, actor):
    """Add a tag as an administrator. Where it is shown is decided here and cannot be widened later."""
    with transaction(db):
        records.require_actor(db, actor, admin=True)
        if not isinstance(values, dict):
            raise ValueError("bad_request")
        bad = records.unknown_fields(values, ("name", "category", "visibility"))
        name = _name(values, bad)
        bad += [field for field, allowed in (("category", CATEGORIES), ("visibility", VISIBILITIES))
                if values.get(field) not in allowed]
        if bad:
            raise records.InvalidFields(bad)
        now = time.time()
        try:
            tag_id = db.execute("INSERT INTO tags(name,category,visibility,created_at,updated_at) VALUES(?,?,?,?,?)",
                                (name, values["category"], values["visibility"], now, now)).lastrowid
        except sqlite3.IntegrityError:
            raise records.InvalidFields(["name"]) from None
        after = _tag(db, tag_id)
        audit(db, actor, "tag.create", tag_id, None, after)
        return after


def update(db, tag_id, values, *, expected_version, actor):
    """Rename a tag, or stop and resume giving it, as an administrator. The marks already given stay."""
    with transaction(db):
        records.require_actor(db, actor, admin=True)
        if not isinstance(values, dict):
            raise ValueError("bad_request")
        before = _tag(db, tag_id)
        records.require_same_version(before, expected_version)
        bad = records.unknown_fields(values, ("name", "active"))
        values = before | values
        name = _name(values, bad)
        if type(values["active"]) is not bool:
            bad.append("active")
        if bad:
            raise records.InvalidFields(bad)
        try:
            db.execute("UPDATE tags SET name=?,active=?,version=version+1,updated_at=? WHERE tag_id=?",
                       (name, int(values["active"]), time.time(), tag_id))
        except sqlite3.IntegrityError:
            raise records.InvalidFields(["name"]) from None
        after = _tag(db, tag_id)
        audit(db, actor, "tag.update", tag_id, before, after)
        return after


def _held(db, patient_id):
    return [row["tag_id"] for row in db.execute(
        "SELECT tag_id FROM patient_tags WHERE patient_id=? AND removed_at IS NULL ORDER BY tag_id", (patient_id,))]


def _revision(db, patient_id, held):
    """Bind the tag set to this patient and the last assignment, independently of basic record edits.

    The indexed audit history also distinguishes an empty set that was changed and cleared again.
    Never expose the office-wide audit sequence in the response."""
    versions, event = db.execute("""
        SELECT (SELECT COALESCE(SUM(version),0) FROM tags),
               (SELECT MAX(event_id) FROM audit_events WHERE kind='patient_tag.update' AND entity_id=?)
    """, (patient_id,)).fetchone()
    return hashlib.sha256(json.dumps([patient_id, versions, event, held]).encode()).hexdigest()


def of_patient(db, patient_id):
    """One patient's marks for the visit sheet, with the choices and the revision a change is made against."""
    records.get(db, "patient", patient_id)
    held = _held(db, patient_id)
    return {"patient_id": patient_id, "tags": for_patients(db, [patient_id], "visit_sheet").get(patient_id, []),
            "tag_ids": held, "limit": PATIENT_LIMIT, "revision": _revision(db, patient_id, held),
            "choices": [tag for tag in catalogue(db) if tag["active"] or tag["tag_id"] in held]}


def save_for_patient(db, patient_id, tag_ids, *, expected_revision, actor):
    """Make ``tag_ids`` the patient's marks: give what is new, end what is gone, keep the rest and all earlier rows."""
    with transaction(db):
        records.require_actor(db, actor)
        records.get(db, "patient", patient_id)
        held = _held(db, patient_id)
        if expected_revision != _revision(db, patient_id, held):
            raise Conflict("version_conflict")
        if (not isinstance(tag_ids, list) or not all(positive(tag_id) for tag_id in tag_ids)
                or len(set(tag_ids)) != len(tag_ids) or len(tag_ids) > PATIENT_LIMIT):
            raise records.InvalidFields(["tag_ids"])
        added, removed = set(tag_ids) - set(held), set(held) - set(tag_ids)
        if added - {tag["tag_id"] for tag in catalogue(db) if tag["active"]}:
            raise records.InvalidFields(["tag_ids"])
        if added or removed:
            now = time.time()
            db.executemany("UPDATE patient_tags SET removed_by=?,removed_at=? "
                           "WHERE patient_id=? AND tag_id=? AND removed_at IS NULL",
                           [(actor, now, patient_id, tag_id) for tag_id in sorted(removed)])
            db.executemany("INSERT INTO patient_tags(patient_id,tag_id,added_by,added_at) VALUES(?,?,?,?)",
                           [(patient_id, tag_id, actor, now) for tag_id in sorted(added)])
            # The ids alone: a name limited to the visit sheet is not copied into the audit trail.
            audit(db, actor, "patient_tag.update", patient_id, {"patient_id": patient_id, "tag_ids": held},
                  {"patient_id": patient_id, "tag_ids": sorted(tag_ids)})
        return of_patient(db, patient_id)
