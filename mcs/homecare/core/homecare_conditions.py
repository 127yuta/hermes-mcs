"""患者の病名・既往歴とアレルギー・副作用歴の台帳操作を監査つきで提供する。"""
import time
import unicodedata
import uuid

import homecare_store
import homecare_records as records
from mcs_util import payload_hash, positive

# Where a registration comes from; required so a registered name is never read as a diagnosis.
SOURCES = {"prescription": "処方箋", "doctor_document": "医師の指示・情報提供の文書",
           "patient_family": "本人や家族", "mcs_post": "MCS の投稿", "other": "その他"}
ALLERGY_KINDS = {"allergy": "アレルギー", "side_effect": "副作用"}
CONDITION_FIELDS = ("name", "source", "confirmed_on", "started_on", "ended_on", "note")
ALLERGY_FIELDS = ("kind", "cause", "symptom", "timing", "source", "confirmed_on", "note")


def _date(values, bad, field):
    value = values.get(field) or None
    if value is not None and not records.calendar_date(value):
        bad.append(field)
        return None
    return value


def for_patient(db, patient_id):
    """One patient's conditions, current ones first; a row with ``ended_on`` is the history."""
    return [dict(row) for row in db.execute(
        "SELECT * FROM patient_conditions WHERE patient_id=? ORDER BY ended_on IS NOT NULL,primary_flag DESC,name,condition_id",
        (patient_id,))]


def primary(db, patient_id):
    """The primary condition row of one patient, or None."""
    row = db.execute("SELECT * FROM patient_conditions WHERE patient_id=? AND primary_flag=1", (patient_id,)).fetchone()
    return None if row is None else dict(row)


def primary_of(db, patient_ids):
    """``{patient_id: primary condition name}`` for cards that show several patients."""
    ids = sorted({patient_id for patient_id in patient_ids if positive(patient_id)})
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return {row["patient_id"]: row["name"] for row in db.execute(
        f"SELECT patient_id,name FROM patient_conditions WHERE patient_id IN ({marks}) AND primary_flag=1", ids)}


def allergies_for_patient(db, patient_id):
    """One patient's active allergy and side-effect rows, plus the checked-and-none markers."""
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM patient_allergies WHERE patient_id=? AND active=1 ORDER BY kind,allergy_id", (patient_id,))]
    none = {row["kind"]: dict(row) for row in db.execute(
        "SELECT * FROM patient_allergy_none WHERE patient_id=?", (patient_id,))}
    return {"items": rows, "none": none}


def allergies_digest(patient_id, allergies):
    """Identify exactly the active rows and checked-none markers shown for this patient."""
    return payload_hash({"patient_id": patient_id, "allergies": allergies})


def _clean_condition(values):
    bad = records.unknown_fields(values, CONDITION_FIELDS)
    row = {"name": records.text_field(values, bad, "name", 100, required=True),
           "note": records.text_field(values, bad, "note", 200)}
    source = values.get("source", "")
    if not isinstance(source, str) or source not in SOURCES:
        bad.append("source")
    row["source"] = source
    for field in ("confirmed_on", "started_on", "ended_on"):
        row[field] = _date(values, bad, field)
    if row["started_on"] and row["ended_on"] and row["ended_on"] < row["started_on"]:
        bad.append("ended_on")
    if bad:
        raise records.InvalidFields(bad)
    return row


def create_condition_tx(db, patient_id, values, *, actor):
    """The checked condition registration inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("condition write outside transaction")
    records.require_actor(db, actor)
    row = _clean_condition(values if isinstance(values, dict) else {})
    if db.execute("SELECT 1 FROM patient_conditions WHERE patient_id=? AND name=?", (patient_id, row["name"])).fetchone():
        raise records.InvalidFields(["name"])
    now = time.time()
    cursor = db.execute(
        "INSERT INTO patient_conditions(patient_id,name,source,confirmed_on,started_on,ended_on,note,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (patient_id, row["name"], row["source"], row["confirmed_on"], row["started_on"], row["ended_on"], row["note"], now, now))
    created = {"condition_id": cursor.lastrowid, "patient_id": patient_id, **row, "primary_flag": 0, "version": 1}
    homecare_store.audit(db, actor, "condition.create", cursor.lastrowid, None, created)
    return created


def create_condition(db, patient_id, values, *, actor):
    """Register one condition name with its source."""
    with homecare_store.transaction(db):
        return create_condition_tx(db, patient_id, values, actor=actor)


def register_initial_tx(db, patient_id, entries, *, actor):
    """Only new sourced names are allowed during registration."""
    _save_entries_tx(db, patient_id, entries, actor=actor, initial=True)


def edit_patient_tx(db, patient_id, entries, *, actor):
    """Add or edit named conditions from the sheet. Only explicitly supplied rows change."""
    _save_entries_tx(db, patient_id, entries, actor=actor, initial=False)


def _batch_error(exc, index, initial):
    # The patient, contact and condition editors all have a field named 'name'.
    prefix = "initial_condition_" if initial else "condition_"
    error = records.InvalidFields([prefix + key for key in exc.fields])
    error.batch_index = index
    return error


def _save_entries_tx(db, patient_id, entries, *, actor, initial):
    if not db.in_transaction:
        raise RuntimeError("condition batch outside transaction")
    field = "initial_conditions" if initial else "condition_changes"
    if len(entries) > 30:
        raise records.InvalidFields([field])
    previous = None if initial else primary(db, patient_id)
    planned = []
    selected_index, unmark = None, False
    seen = set()
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise records.InvalidFields([field])
        values = dict(entry)
        try:
            before = None
            if not initial and "condition_id" in values:
                condition_id = records.record_id(values.pop("condition_id"))
                if condition_id in seen:
                    raise records.InvalidFields(["name"])
                seen.add(condition_id)
                before = _require_condition(db, condition_id)
                if before["patient_id"] != patient_id:
                    raise ValueError("not_found")
                version = values.pop("expected_version", None)
                if type(version) is not int or before["version"] != version or before["ended_on"]:
                    raise homecare_store.Conflict("version_conflict")
            was_primary = bool(before and before["primary_flag"])
            choose = values.pop("primary", was_primary)
            if type(choose) is not bool or choose and (selected_index or values.get("ended_on")):
                raise records.InvalidFields(["primary"])
            if choose:
                selected_index = index
            elif was_primary:
                unmark = True
            planned.append((before, values))
        except records.InvalidFields as exc:
            raise _batch_error(exc, index, initial) from exc
    if not planned:
        return
    records.require_actor(db, actor)
    # SQLite checks UNIQUE(patient_id, name) per row. Free the names being
    # exchanged inside this transaction, retaining the real originals for audit.
    if len(planned) > 1:
        for before, values in planned:
            if before and "name" in values and values["name"] != before["name"]:
                db.execute("UPDATE patient_conditions SET name=? WHERE condition_id=? AND version=?",
                           (uuid.uuid4().hex, before["condition_id"], before["version"]))
    selected = None
    for index, (before, values) in enumerate(planned, start=1):
        try:
            if before is None:
                saved = create_condition_tx(db, patient_id, values, actor=actor)
            else:
                saved = _update_checked(db, before, values, actor) if values else before
            if index == selected_index:
                selected = saved
        except records.InvalidFields as exc:
            raise _batch_error(exc, index, initial) from exc
    if selected and previous and selected["condition_id"] == previous["condition_id"]:
        return
    if selected and previous and not unmark:
        # A primary added by another operator cannot be replaced by a stale sheet.
        raise homecare_store.Conflict("version_conflict")
    if selected or unmark and primary(db, patient_id):
        set_primary_tx(db, patient_id, selected["condition_id"] if selected else None, actor=actor,
                       expected_version=selected["version"] if selected else None)


def _require_condition(db, condition_id):
    row = db.execute("SELECT * FROM patient_conditions WHERE condition_id=?", (condition_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def update_condition_tx(db, condition_id, values, *, expected_version, actor):
    """The checked condition edit inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("condition write outside transaction")
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    records.require_actor(db, actor)
    before = _condition_at(db, condition_id, expected_version)
    return _update_checked(db, before, values, actor)


def _condition_at(db, condition_id, expected_version):
    before = _require_condition(db, condition_id)
    if before["version"] != expected_version:
        raise homecare_store.Conflict("version_conflict")
    return before


def _update_checked(db, before, values, actor):
    condition_id, expected_version = before["condition_id"], before["version"]
    merged = {field: before[field] for field in CONDITION_FIELDS} | values
    row = _clean_condition(merged)
    clash = db.execute("SELECT condition_id FROM patient_conditions WHERE patient_id=? AND name=? AND condition_id<>?",
                       (before["patient_id"], row["name"], condition_id)).fetchone()
    if clash:
        raise records.InvalidFields(["name"])
    # An ended condition is history, so it can no longer be the patient's primary one (as in end_condition).
    db.execute("UPDATE patient_conditions SET name=?,source=?,confirmed_on=?,started_on=?,ended_on=?,note=?,"
               "primary_flag=CASE WHEN ? IS NULL THEN primary_flag ELSE 0 END,"
               "version=version+1,updated_at=? WHERE condition_id=? AND version=?",
               (row["name"], row["source"], row["confirmed_on"], row["started_on"], row["ended_on"], row["note"],
                row["ended_on"], time.time(), condition_id, expected_version))
    after = _require_condition(db, condition_id)
    homecare_store.audit(db, actor, "condition.update", condition_id, before, after)
    return after


def update_condition(db, condition_id, values, *, expected_version, actor):
    """Edit one condition's fields with a version check."""
    with homecare_store.transaction(db):
        return update_condition_tx(db, condition_id, values, expected_version=expected_version, actor=actor)


def end_condition_tx(db, condition_id, ended_on, *, expected_version, actor):
    """The checked condition close inside a caller's transaction; the row becomes history, never deleted."""
    if not db.in_transaction:
        raise RuntimeError("condition write outside transaction")
    if not records.calendar_date(ended_on) or type(expected_version) is not int:
        raise records.InvalidFields(["ended_on"])
    records.require_actor(db, actor)
    before = _condition_at(db, condition_id, expected_version)
    if before["ended_on"] is not None:
        raise ValueError("not_found")
    if before["started_on"] and ended_on < before["started_on"]:
        raise records.InvalidFields(["ended_on"])
    db.execute("UPDATE patient_conditions SET ended_on=?,primary_flag=0,version=version+1,updated_at=? "
               "WHERE condition_id=? AND version=?", (ended_on, time.time(), condition_id, expected_version))
    after = _require_condition(db, condition_id)
    homecare_store.audit(db, actor, "condition.end", condition_id, before, after)
    return after


def end_condition(db, condition_id, ended_on, *, expected_version, actor):
    """Close one condition on its last day; a closed row is the patient's history."""
    with homecare_store.transaction(db):
        return end_condition_tx(db, condition_id, ended_on, expected_version=expected_version, actor=actor)


def set_primary_tx(db, patient_id, condition_id, *, actor, expected_primary=None, expected_version=None):
    """The checked primary-condition switch inside a caller's transaction; exactly one row, or none with empty."""
    if not db.in_transaction:
        raise RuntimeError("condition write outside transaction")
    records.require_actor(db, actor)
    before = primary(db, patient_id)
    if expected_primary is not None:
        current = {"id": before["condition_id"], "version": before["version"]} if before else {}
        if expected_primary != current:
            raise homecare_store.Conflict("version_conflict")
    if condition_id is not None:
        row = _require_condition(db, condition_id)
        if row["patient_id"] != patient_id or row["ended_on"] is not None:
            raise ValueError("not_found")
        records.require_same_version(row, expected_version, optional=True)
    now = time.time()
    db.execute("UPDATE patient_conditions SET primary_flag=0,version=version+1,updated_at=? "
               "WHERE patient_id=? AND primary_flag=1", (now, patient_id))
    if condition_id is not None:
        db.execute("UPDATE patient_conditions SET primary_flag=1,version=version+1,updated_at=? WHERE condition_id=?",
                   (now, condition_id))
    after = primary(db, patient_id)
    homecare_store.audit(db, actor, "condition.set-primary", patient_id, before, after)
    return after


def set_primary(db, patient_id, condition_id, *, actor, expected_primary=None, expected_version=None):
    """Mark one open condition as the patient's primary; ``None`` clears the mark."""
    with homecare_store.transaction(db):
        return set_primary_tx(db, patient_id, condition_id, actor=actor, expected_primary=expected_primary,
                              expected_version=expected_version)


def _clean_allergy(values):
    bad = records.unknown_fields(values, ALLERGY_FIELDS)
    row = {"cause": records.text_field(values, bad, "cause", 100, required=True),
           "symptom": records.text_field(values, bad, "symptom", 200),
           "timing": records.text_field(values, bad, "timing", 100),
           "note": records.text_field(values, bad, "note", 200)}
    kind = values.get("kind", "")
    if not isinstance(kind, str) or kind not in ALLERGY_KINDS:
        bad.append("kind")
    row["kind"] = kind
    source = values.get("source", "")
    if not isinstance(source, str) or source not in SOURCES:
        bad.append("source")
    row["source"] = source
    row["confirmed_on"] = _date(values, bad, "confirmed_on")
    if bad:
        raise records.InvalidFields(bad)
    return row


def _cause_key(cause):
    # ＡＢＣ錠 and abc 錠 name the same cause; a second active row of it would only repeat the warning.
    return "".join(unicodedata.normalize("NFKC", cause).casefold().split())


def _refuse_repeated_cause(db, patient_id, row, allergy_id=None):
    """An active row of the same kind already names this cause: edit that row instead of adding another."""
    key = _cause_key(row["cause"])
    for other in db.execute("SELECT allergy_id,cause FROM patient_allergies WHERE patient_id=? AND kind=? AND active=1",
                            (patient_id, row["kind"])):
        if other["allergy_id"] != allergy_id and _cause_key(other["cause"]) == key:
            raise records.InvalidFields(["cause"])


def _require_allergy(db, allergy_id):
    row = db.execute("SELECT * FROM patient_allergies WHERE allergy_id=?", (allergy_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _checked_none(db, patient_id, kind, expected):
    """An empty object means no marker was shown. Legacy callers can omit the check."""
    previous = db.execute("SELECT confirmed_on,note FROM patient_allergy_none WHERE patient_id=? AND kind=?",
                          (patient_id, kind)).fetchone()
    state = dict(previous) if previous else {}
    if expected is not None and state != expected:
        raise homecare_store.Conflict("version_conflict")
    return state or None


def create_allergy_tx(db, patient_id, values, *, actor, expected_none=None):
    """The checked allergy or side-effect registration inside a caller's transaction.

    Registering a row supersedes the checked-and-none marker of its kind, in the same transaction.
    """
    if not db.in_transaction:
        raise RuntimeError("allergy write outside transaction")
    records.require_actor(db, actor)
    row = _clean_allergy(values if isinstance(values, dict) else {})
    _refuse_repeated_cause(db, patient_id, row)
    _checked_none(db, patient_id, row["kind"], expected_none)
    now = time.time()
    cursor = db.execute(
        "INSERT INTO patient_allergies(patient_id,kind,cause,symptom,timing,source,confirmed_on,note,active,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,1,?,?)",
        (patient_id, row["kind"], row["cause"], row["symptom"], row["timing"], row["source"], row["confirmed_on"],
         row["note"], now, now))
    created = {"allergy_id": cursor.lastrowid, "patient_id": patient_id, **row, "active": 1, "version": 1}
    homecare_store.audit(db, actor, "allergy.create", cursor.lastrowid, None, created)
    dropped = db.execute("DELETE FROM patient_allergy_none WHERE patient_id=? AND kind=? RETURNING *",
                         (patient_id, row["kind"])).fetchone()
    if dropped is not None:
        homecare_store.audit(db, actor, "allergy.none-clear", cursor.lastrowid, dict(dropped), None)
    return created


def create_allergy(db, patient_id, values, *, actor, expected_none=None):
    """Register one allergy or side-effect cause with its source."""
    with homecare_store.transaction(db):
        return create_allergy_tx(db, patient_id, values, actor=actor, expected_none=expected_none)


def update_allergy_tx(db, allergy_id, values, *, expected_version, actor):
    """The checked allergy edit inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("allergy write outside transaction")
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    records.require_actor(db, actor)
    before = _require_allergy(db, allergy_id)
    if before["version"] != expected_version:
        raise homecare_store.Conflict("version_conflict")
    merged = {field: before[field] for field in ALLERGY_FIELDS} | values
    row = _clean_allergy(merged)
    if row["kind"] != before["kind"]:
        raise records.InvalidFields(["kind"])  # the kind of a registered row is corrected by ending and re-registering
    # Only a changed cause is checked: two rows that already repeat one stay editable.
    if before["active"] and _cause_key(row["cause"]) != _cause_key(before["cause"]):
        _refuse_repeated_cause(db, before["patient_id"], row, allergy_id)
    db.execute("UPDATE patient_allergies SET cause=?,symptom=?,timing=?,source=?,confirmed_on=?,note=?,"
               "version=version+1,updated_at=? WHERE allergy_id=? AND version=?",
               (row["cause"], row["symptom"], row["timing"], row["source"], row["confirmed_on"], row["note"],
                time.time(), allergy_id, expected_version))
    after = _require_allergy(db, allergy_id)
    homecare_store.audit(db, actor, "allergy.update", allergy_id, before, after)
    return after


def update_allergy(db, allergy_id, values, *, expected_version, actor):
    """Edit one allergy row's fields with a version check."""
    with homecare_store.transaction(db):
        return update_allergy_tx(db, allergy_id, values, expected_version=expected_version, actor=actor)


def end_allergy_tx(db, allergy_id, *, expected_version, actor):
    """The checked allergy close inside a caller's transaction; the row stays as a record."""
    if not db.in_transaction:
        raise RuntimeError("allergy write outside transaction")
    if type(expected_version) is not int:
        raise records.InvalidFields(["expected_version"])
    records.require_actor(db, actor)
    before = _require_allergy(db, allergy_id)
    if not before["active"]:
        raise ValueError("not_found")
    if before["version"] != expected_version:
        raise homecare_store.Conflict("version_conflict")
    db.execute("UPDATE patient_allergies SET active=0,version=version+1,updated_at=? WHERE allergy_id=? AND version=?",
               (time.time(), allergy_id, expected_version))
    after = {**before, "active": 0, "version": before["version"] + 1}
    homecare_store.audit(db, actor, "allergy.end", allergy_id, before, after)
    return after


def end_allergy(db, allergy_id, *, expected_version, actor):
    """Retire one allergy row (a mistaken entry or no longer tracked); the row is never deleted."""
    with homecare_store.transaction(db):
        return end_allergy_tx(db, allergy_id, expected_version=expected_version, actor=actor)


def record_none_tx(db, patient_id, kind, confirmed_on, note="", *, actor, expected_none=None):
    """The checked-and-none registration inside a caller's transaction, refused while rows of the kind exist."""
    if not db.in_transaction:
        raise RuntimeError("allergy write outside transaction")
    records.require_actor(db, actor)
    bad = []
    if not isinstance(kind, str) or kind not in ALLERGY_KINDS:
        bad.append("kind")
    if not records.calendar_date(confirmed_on):
        bad.append("confirmed_on")
    note = records.text_field({"note": note}, bad, "note", 200)
    if bad:
        raise records.InvalidFields(bad)
    if db.execute("SELECT 1 FROM patient_allergies WHERE patient_id=? AND kind=? AND active=1", (patient_id, kind)).fetchone():
        raise ValueError("allergy_rows_exist")
    previous = _checked_none(db, patient_id, kind, expected_none)
    now = time.time()
    db.execute("INSERT INTO patient_allergy_none(patient_id,kind,confirmed_on,note,created_at) VALUES(?,?,?,?,?) "
               "ON CONFLICT(patient_id,kind) DO UPDATE SET confirmed_on=excluded.confirmed_on,note=excluded.note",
               (patient_id, kind, confirmed_on, note, now))
    after = {"patient_id": patient_id, "kind": kind, "confirmed_on": confirmed_on, "note": note}
    homecare_store.audit(db, actor, "allergy.none", patient_id, previous, after)
    return after


def record_none(db, patient_id, kind, confirmed_on, note="", *, actor, expected_none=None):
    """Record that this kind was checked and none was found, with the day it was confirmed."""
    with homecare_store.transaction(db):
        return record_none_tx(db, patient_id, kind, confirmed_on, note, actor=actor, expected_none=expected_none)

def allergies_of(db, patient_ids):
    """``{patient_id: {"items": active rows, "none": markers}}`` for cards that show several patients."""
    ids = sorted({patient_id for patient_id in patient_ids if positive(patient_id)})
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    out = {patient_id: {"items": [], "none": {}} for patient_id in ids}
    for row in db.execute(f"SELECT * FROM patient_allergies WHERE patient_id IN ({marks}) AND active=1 ORDER BY kind,allergy_id", ids):
        out[row["patient_id"]]["items"].append(dict(row))
    for row in db.execute(f"SELECT * FROM patient_allergy_none WHERE patient_id IN ({marks})", ids):
        out[row["patient_id"]]["none"][row["kind"]] = dict(row)
    return out

