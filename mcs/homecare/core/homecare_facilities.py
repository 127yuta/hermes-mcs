"""施設・ユニット・入居期間と施設の連絡先の台帳操作を監査つきで提供する。"""
from datetime import datetime
import json
import re
import string
import time

import homecare_links as links
import homecare_store
import homecare_records as records
import homecare_visits as visits
from mcs_util import positive, search_fold

# The one "resident on day D" rule for scopes, counts and lists: ended_on is the last day of residence,
# so a future start is not resident yet and a future end still is.  Bind the day twice.
# Imported stays can share a boundary day. Resolve the stay before filtering by facility or
# unit, so neither a schedule nor a route can include the departing facility as well.
_RESIDENCY = """r.residency_id=(SELECT stay.residency_id FROM patient_residencies stay
    WHERE stay.patient_id={patient_id} AND stay.started_on<={day}
      AND (stay.ended_on IS NULL OR stay.ended_on>={day})
    ORDER BY stay.started_on DESC, stay.residency_id DESC LIMIT 1)"""
RESIDENT_ON = _RESIDENCY.format(patient_id="r.patient_id", day="?")
RESIDENT_ON_VISIT = _RESIDENCY.format(patient_id="r.patient_id", day="v.visit_date")
_RESIDENT_ON_WANTED_DAY = _RESIDENCY.format(patient_id="v.patient_id", day="v.visit_date")
# The list and the checks before closing a facility or unit include every scheduled stay.
_CURRENT_OR_FUTURE = f"(r.started_on>? OR {RESIDENT_ON})"
FACILITY_FIELDS = ("name", "kind", "kind_code", "specified", "postal_code", "address", "visit_cycle", "note",
                   "night_nursing", "mcs_organization")
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")

CONTACT_FIELDS = ("facility_id", "name", "role", "phone", "time_band", "note", "active", "starts_at", "ends_at")
_POSTAL = re.compile(r"[0-9]{7}")
_ROOM_DIGITS = string.digits + "０１２３４５６７８９"
_ROOM_MARKS = "-‐—−/・"
_ROOM_SEPARATORS = " 　" + _ROOM_MARKS
_ROOM_SUFFIX = re.compile(
    rf"[{re.escape(_ROOM_SEPARATORS)}]+[0-9０-９]+(?:[{re.escape(_ROOM_MARKS)}][0-9０-９]+)*(?:号室)?\Z")
# The fixed facility-kind choices, in display order. Their text must match the migration's exact-match move,
# so a display here is never reworded once a ledger may carry it.
FACILITY_KINDS = {"group_home": "認知症対応型グループホーム", "paid_home": "有料老人ホーム",
                  "serviced_housing": "サービス付き高齢者向け住宅", "special_home": "特別養護老人ホーム",
                  "geriatric_facility": "介護老人保健施設", "medical_care_home": "介護医療院",
                  "care_house": "養護・軽費老人ホーム", "short_stay": "短期入所",
                  "disability_facility": "障害者の施設", "other": "その他"}
# Only these two kinds carry the designated-facility answer; '' means not answered yet.
SPECIFIED_KINDS = ("paid_home", "serviced_housing")
NIGHT_NURSING_LABELS = {"onsite": "施設内に配置", "on_call": "オンコール", "absent": "配置なし", "unknown": "不明"}
SPECIFIED_LABELS = {"yes": "あり", "no": "なし", "unknown": "不明"}


def require_facility(db, facility_id):
    row = db.execute("SELECT * FROM facilities WHERE facility_id=?", (facility_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _clean_facility(values):
    values = values if isinstance(values, dict) else {}
    bad = records.unknown_fields(values, FACILITY_FIELDS)
    row = {field: records.text_field(values, bad, field, limit)
           for field, limit in (("name", 100), ("kind", 30), ("kind_code", 30), ("specified", 10),
                                ("postal_code", 8), ("address", 200), ("visit_cycle", 100), ("note", 500),
                                ("night_nursing", 10), ("mcs_organization", 100))}
    if row["night_nursing"] not in ("", *NIGHT_NURSING_LABELS):
        bad.append("night_nursing")
    if any(ord(char) < 32 for char in row["mcs_organization"]):
        bad.append("mcs_organization")
    if not row["name"]:
        bad.append("name")
    if row["postal_code"] and not _POSTAL.fullmatch(row["postal_code"]):
        bad.append("postal_code")
    if row["kind_code"] not in ("", *FACILITY_KINDS):
        bad.append("kind_code")
    # The free text is the detail of "other" only: no guessing what a named kind or an unregistered one means.
    if row["kind"] and row["kind_code"] != "other":
        bad.append("kind")
    if row["specified"] not in ("", *SPECIFIED_LABELS) or row["specified"] and row["kind_code"] not in SPECIFIED_KINDS:
        bad.append("specified")
    if bad:
        raise records.InvalidFields(bad)
    return row


def create_facility_tx(db, values, *, actor):
    """The checked facility creation inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("facility write outside transaction")
    records.require_actor(db, actor)
    row, now = _clean_facility(values), time.time()
    cursor = db.execute(
        "INSERT INTO facilities(name,kind,kind_code,specified,postal_code,address,visit_cycle,note,"
        "night_nursing,mcs_organization,active,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)", (*row.values(), now, now))
    created = {"facility_id": cursor.lastrowid, **row, "active": 1, "version": 1}
    homecare_store.audit(db, actor, "facility.create", cursor.lastrowid, None, created)
    return created


def create_facility(db, values, *, actor):
    """Create one facility with its place and visiting information, and audit it."""
    with homecare_store.transaction(db):
        return create_facility_tx(db, values, actor=actor)


def _active(values, current):
    """``values["active"]`` as 0 or 1, the current state when it is not given."""
    active = values.pop("active", current)
    if active not in (0, 1, True, False):
        raise records.InvalidFields(["active"])
    return int(active)


def _lives_there(db, column, value):
    """Someone lives there today or has a scheduled stay there."""
    today = visits.site_today()
    return db.execute(f"SELECT 1 FROM patient_residencies r WHERE r.{column}=? AND {_CURRENT_OR_FUTURE}",
                      (value, today, today, today)).fetchone() is not None


def update_facility(db, facility_id, values, *, expected_version, actor):
    """Edit a facility's register fields with a version check, or end it (``active`` 0) once nobody lives there."""
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    values = dict(values)
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = require_facility(db, facility_id)
        if before["version"] != expected_version:
            raise homecare_store.Conflict("version_conflict")
        active = _active(values, before["active"])
        row = _clean_facility({field: before[field] for field in FACILITY_FIELDS} | values)
        if before["active"] and not active and _lives_there(db, "facility_id", facility_id):
            raise homecare_store.Conflict("facility_in_use")
        db.execute("UPDATE facilities SET name=?,kind=?,kind_code=?,specified=?,postal_code=?,address=?,visit_cycle=?,note=?,"
                   "night_nursing=?,mcs_organization=?,active=?,version=version+1,updated_at=? WHERE facility_id=? AND version=?",
                   (*row.values(), active, time.time(), facility_id, expected_version))
        after = require_facility(db, facility_id)
        homecare_store.audit(db, actor, "facility.update", facility_id, before, after)
    return after


def _clean_unit(values):
    values = values if isinstance(values, dict) else {}
    bad = records.unknown_fields(values, ("facility_id", "name", "sort_order"))
    row = {"name": records.text_field(values, bad, "name", 100, required=True)}
    row["sort_order"] = _order(values.get("sort_order"), bad, "sort_order")
    try:
        row["facility_id"] = records.record_id(values.get("facility_id"))
    except ValueError:
        bad.append("facility_id")
        row["facility_id"] = None
    if bad:
        raise records.InvalidFields(bad)
    return row


def create_unit_tx(db, values, *, actor):
    """The checked unit creation inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("facility write outside transaction")
    records.require_actor(db, actor)
    row = _clean_unit(values)
    require_facility(db, row["facility_id"])
    if db.execute("SELECT 1 FROM facility_units WHERE facility_id=? AND name=?",
                  (row["facility_id"], row["name"])).fetchone():
        raise records.InvalidFields(["name"])
    cursor = db.execute(
        "INSERT INTO facility_units(facility_id,name,sort_order,active,created_at,updated_at) VALUES(?,?,?,1,?,?)",
        (row["facility_id"], row["name"], row["sort_order"], time.time(), time.time()))
    created = {"unit_id": cursor.lastrowid, **row, "active": 1}
    homecare_store.audit(db, actor, "facility_unit.create", cursor.lastrowid, None, created)
    return created


def create_unit(db, values, *, actor):
    """Create one unit inside its facility, its name unique there, and audit it."""
    with homecare_store.transaction(db):
        return create_unit_tx(db, values, actor=actor)


def update_unit(db, unit_id, values, *, actor, expected=None):
    """Rename, reorder, end (``active`` 0) or reopen a unit; a unit is not ended while someone lives there.

    Compare the fields shown for review under the write lock. Older callers may lack a snapshot.
    """
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    values = dict(values)
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = db.execute("SELECT unit_id,facility_id,name,sort_order,active FROM facility_units WHERE unit_id=?",
                            (unit_id,)).fetchone()
        if before is None:
            raise ValueError("not_found")
        before = dict(before)
        if expected is not None and before != expected:
            raise homecare_store.Conflict("version_conflict")
        active = _active(values, before["active"])
        row = _clean_unit({"facility_id": before["facility_id"], "name": before["name"],
                           "sort_order": before["sort_order"]} | values)
        if row["facility_id"] != before["facility_id"]:
            raise records.InvalidFields(["facility_id"])
        if row["name"] != before["name"] and db.execute(
                "SELECT 1 FROM facility_units WHERE facility_id=? AND name=?", (row["facility_id"], row["name"])).fetchone():
            raise records.InvalidFields(["name"])
        if before["active"] and not active and _lives_there(db, "unit_id", unit_id):
            raise homecare_store.Conflict("unit_in_use")
        db.execute("UPDATE facility_units SET name=?,sort_order=?,active=?,updated_at=? WHERE unit_id=?",
                   (row["name"], row["sort_order"], active, time.time(), unit_id))
        after = {**before, "name": row["name"], "sort_order": row["sort_order"], "active": active}
        homecare_store.audit(db, actor, "facility_unit.update", unit_id, before, after)
    return after


def _order(value, bad, field):
    if value in (None, ""):
        return None
    if type(value) is not int or not 1 <= value <= 9999:
        bad.append(field)
        return None
    return value


def _clean_residency(values):
    values = values if isinstance(values, dict) else {}
    bad = records.unknown_fields(values, ("patient_id", "facility_id", "unit_id", "started_on",
                                          "room_label", "round_order", "note"))
    ids = {}
    for field in ("patient_id", "facility_id", "unit_id"):
        try:
            ids[field] = (None if field == "unit_id" and values.get(field) in (None, "")
                          else records.record_id(values.get(field)))
        except ValueError:
            bad.append(field)
    row = {**ids, "started_on": values.get("started_on"),
           "note": records.text_field(values, bad, "note", 200),
           "room_label": records.text_field(values, bad, "room_label", 30),
           "round_order": _order(values.get("round_order"), bad, "round_order")}
    if not records.calendar_date(row["started_on"]):
        bad.append("started_on")
    if bad:
        raise records.InvalidFields(bad)
    return row


def _overlaps_residency(db, patient_id, started_on, ended_on=None, *, own=None):
    """Another residency of the patient shares a day with ``[started_on, ended_on]`` (an open end runs on for ever)."""
    return db.execute("SELECT 1 FROM patient_residencies WHERE patient_id=? AND residency_id IS NOT ? "
                      "AND (ended_on IS NULL OR ended_on>=?) AND (? IS NULL OR started_on<=?)",
                      (patient_id, own, started_on, ended_on, ended_on)).fetchone() is not None


def start_residency_tx(db, values, *, actor, allowed=None):
    """The checked residency start inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("residency write outside transaction")
    records.require_actor(db, actor)
    row = _clean_residency(values)
    links.require_patient_scope(db, row["patient_id"], allowed)
    records.get(db, "patient", row["patient_id"])
    if not require_facility(db, row["facility_id"])["active"]:
        raise records.InvalidFields(["facility_id"])
    if row["unit_id"] is not None and db.execute(
            "SELECT 1 FROM facility_units WHERE unit_id=? AND facility_id=? AND active=1",
            (row["unit_id"], row["facility_id"])).fetchone() is None:
        raise records.InvalidFields(["unit_id"])
    # An open residency, or a closed one still running on the new first day, must be ended first.
    if _overlaps_residency(db, row["patient_id"], row["started_on"]):
        raise homecare_store.Conflict("already_resident")
    created = {**row, "ended_on": None}
    created["residency_id"] = db.execute(
        "INSERT INTO patient_residencies(patient_id,facility_id,unit_id,started_on,room_label,round_order,note) "
        "VALUES(?,?,?,?,?,?,?)",
        (row["patient_id"], row["facility_id"], row["unit_id"], row["started_on"], row["room_label"],
         row["round_order"], row["note"])).lastrowid
    homecare_store.audit(db, actor, "residency.start", row["patient_id"], None, created)
    return created


def start_residency(db, values, *, actor, allowed=None):
    """Place a patient in a facility (and optionally a unit) from a day on; one residency at a time."""
    with homecare_store.transaction(db):
        return start_residency_tx(db, values, actor=actor, allowed=allowed)


def _prefix(strings):
    if not strings:
        return ""
    # Prefer the longest delimited numeric room when every residence agrees
    # on the name: "施設-1-01" keeps "1-01", but "施設2-101" keeps "施設2".
    suffixes = [_ROOM_SUFFIX.search(text) for text in strings]
    if all(suffixes):
        names = {match.string[:match.start()] for match in suffixes}
        if len(names) == 1:
            return names.pop()

    # Free-form labels and rooms without a separator use the common prefix.
    prefix = strings[0]
    for text in strings[1:]:
        while prefix and not text.startswith(prefix):
            prefix = prefix[:-1]
    # Keep the space boundary for free-form rooms such as "1-01A".
    before_room = prefix.rstrip(_ROOM_DIGITS + _ROOM_MARKS)
    if before_room.endswith((" ", "　")):
        return before_room.rstrip(_ROOM_SEPARATORS)
    return prefix.rstrip(_ROOM_DIGITS).rstrip(_ROOM_SEPARATORS)


def candidates(db, *, patients=None):
    """Same-address active patients not yet placed anywhere, grouped for a person to review as possible facilities.

    ``patients`` limits the candidates to those patients — a group forms only when at least two of the
    same-address patients are inside it (None includes all patients, an empty scope none) (#1206)."""
    placed = {row[0] for row in db.execute("SELECT patient_id FROM patient_residencies")}
    rows = [dict(row) for row in db.execute(
        "SELECT patient_id,version,name,kana,address,residence FROM patients WHERE status='active' AND trim(address)!='' "
        "ORDER BY kana,name,patient_id")]
    grouped = {}
    for row in rows:
        if row["patient_id"] not in placed and (patients is None or row["patient_id"] in patients):
            grouped.setdefault(search_fold(row["address"]), []).append(row)
    answer = []
    for members in grouped.values():
        if len(members) < 2:
            continue
        prefix = _prefix([(row["residence"] or "").strip() for row in members if (row["residence"] or "").strip()])
        answer.append({"address": members[0]["address"], "residence_prefix": prefix,
                       "patients": [{**row, "room_label": ((row["residence"] or "").strip()[len(prefix):].strip(_ROOM_SEPARATORS)
                                                            if prefix else "")} for row in members]})
    return sorted(answer, key=lambda group: (-len(group["patients"]), group["address"]))


def import_candidates(db, values, *, actor, allowed=None):
    """Create one reviewed facility, optional unit and its residency rows in one transaction, audited as one import."""
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, ("facility", "unit_name", "started_on", "residents"))
    facility = values.get("facility")
    unit_name = values.get("unit_name") or ""
    started_on = values.get("started_on")
    residents = values.get("residents")
    if not isinstance(facility, dict):
        bad.append("facility")
    if not isinstance(unit_name, str) or len(unit_name.strip()) > 100:
        bad.append("unit_name")
    if not records.calendar_date(started_on):
        bad.append("started_on")
    if not isinstance(residents, list) or not 1 <= len(residents) <= 200:
        bad.append("residents")
        residents = []
    cleaned, versions = [], {}
    for item in residents:
        if not isinstance(item, dict):
            bad.append("residents")
            continue
        try:
            patient_id = records.record_id(item.get("patient_id"))
        except ValueError:
            bad.append("residents")
            continue
        item_bad = []
        if "expected_version" in item:
            if type(item["expected_version"]) is not int:
                item_bad.append("expected_version")
            else:
                versions[patient_id] = item["expected_version"]
        room = records.text_field(item, item_bad, "room_label", 30)
        order = _order(item.get("round_order"), item_bad, "round_order")
        if item_bad:
            bad.append("residents")
        elif patient_id not in [row["patient_id"] for row in cleaned]:
            cleaned.append({"patient_id": patient_id, "room_label": room, "round_order": order})
    if bad:
        raise records.InvalidFields(bad)
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        keys = set()
        for item in cleaned:
            links.require_patient_scope(db, item["patient_id"], allowed)
            patient = records.get(db, "patient", item["patient_id"])
            if patient["patient_id"] in versions and patient["version"] != versions[patient["patient_id"]]:
                raise homecare_store.Conflict("version_conflict")
            keys.add(search_fold(patient["address"] or ""))
            # The candidate list was read earlier: a patient since ended or placed is named, not imported.
            if patient["status"] != "active":
                raise records.InvalidFields([f"residents.{patient['patient_id']}"])
            if _overlaps_residency(db, patient["patient_id"], started_on):
                raise _resident_conflict(patient["patient_id"])
        if len(keys) != 1 or "" in keys:
            raise records.InvalidFields(["residents"])
        created_facility = create_facility_tx(db, facility, actor=actor)
        unit = create_unit_tx(db, {"facility_id": created_facility["facility_id"], "name": unit_name.strip()},
                              actor=actor) if unit_name.strip() else None
        residencies = [start_residency_tx(db, {**item, "facility_id": created_facility["facility_id"],
                                               "unit_id": None if unit is None else unit["unit_id"],
                                               "started_on": started_on}, actor=actor)
                       for item in cleaned]
        homecare_store.audit(db, actor, "facility.import", created_facility["facility_id"], None,
                             {"facility_id": created_facility["facility_id"],
                              "unit_id": None if unit is None else unit["unit_id"],
                              "residency_ids": [row["residency_id"] for row in residencies],
                              "patient_ids": [row["patient_id"] for row in residencies]})
    return {"facility": created_facility, "unit": unit, "residencies": residencies}


def _resident_conflict(patient_id):
    conflict = homecare_store.Conflict("already_resident")
    conflict.fields = [f"residents.{patient_id}"]
    return conflict


def update_residency(db, residency_id, values, *, expected_version, actor, allowed=None):
    """Edit a resident's unit, room, round order, start day or note; facility moves stay end/start operations."""
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    fields = ("unit_id", "started_on", "room_label", "round_order", "note")
    bad = records.unknown_fields(values, fields)
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = db.execute("SELECT * FROM patient_residencies WHERE residency_id=?", (residency_id,)).fetchone()
        if before is None:
            raise ValueError("not_found")
        before = dict(before)
        links.require_patient_scope(db, before["patient_id"], allowed)
        if before["version"] != expected_version:
            raise homecare_store.Conflict("version_conflict")
        merged = {field: before[field] for field in fields} | values
        try:
            unit_id = None if merged.get("unit_id") in (None, "") else records.record_id(merged.get("unit_id"))
        except ValueError:
            bad.append("unit_id")
            unit_id = None
        if not records.calendar_date(merged.get("started_on")):
            bad.append("started_on")
        note = records.text_field(merged, bad, "note", 200)
        room_label = records.text_field(merged, bad, "room_label", 30)
        round_order = _order(merged.get("round_order"), bad, "round_order")
        if bad:
            raise records.InvalidFields(bad)
        if unit_id is not None and db.execute(
                "SELECT 1 FROM facility_units WHERE unit_id=? AND facility_id=? AND (active=1 OR unit_id=?)",
                (unit_id, before["facility_id"], before["unit_id"])).fetchone() is None:
            raise records.InvalidFields(["unit_id"])
        if before["ended_on"] is not None and merged["started_on"] > before["ended_on"]:
            raise records.InvalidFields(["started_on"])
        # Only a real overlap with the edited stay's own days refuses: a closed stay's start can move freely
        # between the patient's other stays.
        if merged["started_on"] != before["started_on"] and _overlaps_residency(
                db, before["patient_id"], merged["started_on"], before["ended_on"], own=residency_id):
            raise homecare_store.Conflict("already_resident")
        db.execute("UPDATE patient_residencies SET unit_id=?,started_on=?,room_label=?,round_order=?,note=?,"
                   "version=version+1 WHERE residency_id=? AND version=?",
                   (unit_id, merged["started_on"], room_label, round_order, note, residency_id, expected_version))
        after = dict(db.execute("SELECT * FROM patient_residencies WHERE residency_id=?", (residency_id,)).fetchone())
        homecare_store.audit(db, actor, "residency.update", before["patient_id"], before, after)
    return after


def end_residency(db, residency_id, ended_on, *, expected_version, actor, allowed=None):
    """Close an open residency on its last day of residence, never before it started, with a version check."""
    if not records.calendar_date(ended_on):
        raise records.InvalidFields(["ended_on"])
    if type(expected_version) is not int:
        raise records.InvalidFields(["expected_version"])
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = db.execute("SELECT residency_id,patient_id,facility_id,unit_id,started_on,ended_on,room_label,"
                            "round_order,note,version FROM patient_residencies WHERE residency_id=?",
                            (residency_id,)).fetchone()
        if before is None:
            raise ValueError("not_found")
        before = dict(before)
        links.require_patient_scope(db, before["patient_id"], allowed)
        if before["version"] != expected_version:
            raise homecare_store.Conflict("version_conflict")
        if before["ended_on"] is not None:
            raise ValueError("not_found")
        if ended_on < before["started_on"]:
            raise records.InvalidFields(["ended_on"])
        db.execute("UPDATE patient_residencies SET ended_on=?,version=version+1 WHERE residency_id=?", (ended_on, residency_id))
        after = {**before, "ended_on": ended_on, "version": before["version"] + 1}
        homecare_store.audit(db, actor, "residency.end", before["patient_id"], before, after)
    return after


def residents(db, *, today, facility_id=None, unit_id=None):
    """Ledger patient ids resident on ``today``, in one facility or unit when one is named."""
    sql, args = "SELECT r.patient_id FROM patient_residencies r WHERE " + RESIDENT_ON, [today, today]
    for column, value in (("facility_id", facility_id), ("unit_id", unit_id)):
        if value is not None:
            sql += f" AND r.{column}=?"
            args.append(value)
    return {row[0] for row in db.execute(sql, args)}


def resident_rows(db, *, today, facility_id=None, unit_id=None):
    """Residents on ``today`` in round order, with the room and unit placement and the patient's service status."""
    sql, args = ("SELECT r.*, p.name,p.kana,p.birth_date,p.status AS patient_status FROM patient_residencies r JOIN patients p USING(patient_id) WHERE "
                 + RESIDENT_ON), [today, today]
    for column, value in (("facility_id", facility_id), ("unit_id", unit_id)):
        if value is not None:
            sql += f" AND r.{column}=?"
            args.append(value)
    sql += " ORDER BY r.round_order IS NULL,r.round_order,r.room_label,p.kana,p.name,r.residency_id"
    return [dict(row) for row in db.execute(sql, args)]


def shared_surnames(rows):
    """Ids of the listed residents whose family name another listed resident also has.

    A name written without a space has no known family name, so it is compared whole."""
    groups = {}
    for row in rows:
        parts = (row["name"] or "").split(maxsplit=1)
        groups.setdefault(parts[0] if len(parts) == 2 else row["name"], []).append(row["patient_id"])
    return {patient_id for group in groups.values() if len(group) > 1 for patient_id in group}


def _clean_contact(db, values):
    bad = records.unknown_fields(values, CONTACT_FIELDS)
    row = {field: records.text_field(values, bad, field, limit)
           for field, limit in (("name", 60), ("role", 40), ("phone", 20), ("time_band", 60), ("note", 200))}
    try:
        row["facility_id"] = records.record_id(values.get("facility_id"))
    except ValueError:
        bad.append("facility_id")
    if not row["role"]:
        bad.append("role")
    if not row["phone"]:
        bad.append("phone")
    active = values.get("active", 1)
    if active not in (0, 1, True, False):
        bad.append("active")
    row["active"] = int(bool(active))
    hours = []
    for field in ("starts_at", "ends_at"):
        value = values.get(field) or ""
        if not isinstance(value, str) or (value and not _CLOCK.fullmatch(value)):
            bad.append(field)
            value = ""
        hours.append(value)
    row["starts_at"], row["ends_at"] = hours
    if not bad and bool(row["starts_at"]) != bool(row["ends_at"]):
        # 片方だけでは窓口の時間帯を決められない。両方あるか両方なしか。
        bad.extend(("starts_at", "ends_at"))
    if not bad and row["starts_at"] and row["starts_at"] == row["ends_at"]:
        bad.extend(("starts_at", "ends_at"))
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    require_facility(db, row["facility_id"])
    return row


def create_contact(db, values, *, actor):
    """Record one facility contact or shift window."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        row, now = _clean_contact(db, values if isinstance(values, dict) else {}), time.time()
        contact_id = db.execute(
            "INSERT INTO facility_contacts(facility_id,name,role,phone,time_band,note,active,starts_at,ends_at,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (row["facility_id"], row["name"], row["role"], row["phone"], row["time_band"], row["note"],
             row["active"], row["starts_at"], row["ends_at"], now, now)).lastrowid
        created = {**row, "contact_id": contact_id, "version": 1}
        homecare_store.audit(db, actor, "facility_contact.create", contact_id, None, created)
    return created


def update_contact(db, contact_id, values, *, expected_version, actor):
    """Edit one facility contact with a version check."""
    if not isinstance(values, dict) or type(expected_version) is not int:
        raise records.InvalidFields(["values"])
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = db.execute("SELECT * FROM facility_contacts WHERE contact_id=?", (contact_id,)).fetchone()
        if before is None:
            raise ValueError("not_found")
        before = dict(before)
        if before["version"] != expected_version:
            raise homecare_store.Conflict("version_conflict")
        row = _clean_contact(db, {field: before[field] for field in CONTACT_FIELDS} | values)
        db.execute("UPDATE facility_contacts SET facility_id=?,name=?,role=?,phone=?,time_band=?,note=?,active=?,"
                   "starts_at=?,ends_at=?,version=version+1,updated_at=? WHERE contact_id=? AND version=?",
                   (row["facility_id"], row["name"], row["role"], row["phone"], row["time_band"], row["note"],
                    row["active"], row["starts_at"], row["ends_at"], time.time(), contact_id, expected_version))
        after = dict(db.execute("SELECT * FROM facility_contacts WHERE contact_id=?", (contact_id,)).fetchone())
        homecare_store.audit(db, actor, "facility_contact.update", contact_id, before, after)
    return after


_RESIDENCY_COLUMNS = """r.patient_id,r.residency_id,r.facility_id,r.unit_id,r.started_on,r.ended_on,r.room_label,
                   f.name AS facility_name,u.name AS unit_name"""
_RESIDENCY_JOINS = """JOIN facilities f ON f.facility_id=r.facility_id
            LEFT JOIN facility_units u ON u.unit_id=r.unit_id AND u.facility_id=r.facility_id"""


def _labeled_residency(row):
    found = dict(row)
    found["label"] = " / ".join(part for part in (found["facility_name"], found["unit_name"], found["room_label"]) if part)
    return found


def residencies_on(db, patient_ids, on_date, *, include_version=False):
    """The residency visible on ``on_date`` for each requested patient, as ``{patient_id: row}``.

    The row names the facility, unit and room label; ``label`` is the one-line place shared by the
    patient sheet, visit cards and reports. The patient detail also checks the source edition.
    Patients without a residency on that day are absent.
    """
    ids = sorted({patient_id for patient_id in patient_ids if positive(patient_id)})
    if not ids or not records.calendar_date(on_date):
        return {}
    marks = ",".join("?" for _ in ids)
    columns = _RESIDENCY_COLUMNS + (",r.version" if include_version else "")
    rows = db.execute(
        f"""SELECT {columns}
            FROM patient_residencies r {_RESIDENCY_JOINS}
            WHERE r.patient_id IN ({marks}) AND {RESIDENT_ON}""",
        [*ids, on_date, on_date])
    return {row["patient_id"]: _labeled_residency(row) for row in rows}


def post_affiliation(db, patient_id, today):
    """The exact present-day label and start of this stay, never an assertion of employment."""
    match = db.execute(
        "SELECT f.facility_id,f.mcs_organization,r.started_on FROM patient_residencies r "
        "JOIN facilities f ON f.facility_id=r.facility_id "
        f"WHERE r.patient_id=? AND {RESIDENT_ON} AND f.active=1 AND f.mcs_organization<>'' "
        "AND NOT EXISTS (SELECT 1 FROM facilities other WHERE other.facility_id<>f.facility_id "
        "AND other.mcs_organization=f.mcs_organization)", (patient_id, today, today)).fetchone()
    if not match or not match["mcs_organization"].strip() or not records.calendar_date(match["started_on"]):
        return None
    start = datetime.fromisoformat(match["started_on"]).replace(tzinfo=visits.SITE_TIME)
    return match["facility_id"], match["mcs_organization"], start.timestamp()


def shared_window(db, facility_id):
    """Show only anonymous shifts explicitly using this facility's registered main line."""
    office = db.execute(
        "SELECT o.organization_id,o.phone FROM organizations o JOIN facilities f USING(facility_id) "
        "WHERE o.facility_id=? AND o.active=1 AND f.active=1", (facility_id,)).fetchone()
    if not office or not records.reachable_phone(office["phone"]):
        return None
    phone = office["phone"]
    digits = re.sub(r"\D", "", search_fold(phone))
    shifts = {}
    for name, role, hours, number in db.execute(
            "SELECT name,role,time_band,phone FROM facility_contacts WHERE facility_id=? AND active=1 "
            "UNION ALL SELECT name,role,hours,phone FROM organization_contacts WHERE organization_id=?",
            (facility_id, office["organization_id"])):
        if not all(isinstance(field, str) for field in (name, role, hours, number)):
            return None
        if name:
            # A shared number that also appears as someone's direct line is ambiguous.
            if re.sub(r"\D", "", search_fold(number)) == digits:
                return None
            continue
        if number != phone or not role.strip() or not hours.strip():
            continue
        shifts[role, hours] = {"role": role, "hours": hours}
    return {"phone": phone, "shifts": list(shifts.values())} if shifts else None


def in_shift(row, minutes):
    """Whether a contact's structured hours cover ``minutes`` of the day; None when unstructured.

    Overnight windows (starts after ends) cover the end of one day and the start of the next."""
    try:
        start, end = row["starts_at"] or "", row["ends_at"] or ""
    except (KeyError, IndexError):
        return None
    if not start or not end:
        return None
    if not isinstance(minutes, int) or not 0 <= minutes < 24 * 60:
        return None
    opens = int(start[:2]) * 60 + int(start[3:])
    closes = int(end[:2]) * 60 + int(end[3:])
    if opens < closes:
        return opens <= minutes < closes
    return minutes >= opens or minutes < closes


def shift_change(db, patient_id, recipient, *, minutes, today=None):
    """The in-shift alternative for an off-shift facility window, or None.

    A callback crossing shift boundaries shows only the window change: the same facility's other
    contact of the same role is offered, never a silent replacement. Patients no longer in the
    facility and unstructured windows yield nothing."""
    if not isinstance(recipient, dict) or recipient.get("kind") != "facility":
        return None
    if in_shift(recipient, minutes) is not False:
        return None
    today = today or visits.site_today()
    residency = residencies_on(db, [patient_id], today).get(patient_id)
    if not residency:
        return None
    rows = db.execute(
        "SELECT * FROM facility_contacts WHERE facility_id=? AND active=1 AND contact_id<>? ORDER BY contact_id",
        (residency["facility_id"], recipient.get("id"))).fetchall()
    for row in rows:
        if row["role"] == recipient.get("role") and in_shift(row, minutes) is True:
            return {"contact_id": row["contact_id"], "role": row["role"], "name": row["name"],
                    "phone": row["phone"], "starts_at": row["starts_at"], "ends_at": row["ends_at"]}
    return None


def residencies_by_date(db, patient_id, days):
    """One patient's visit days mapped to the stay on each day, or None for gaps and invalid dates."""
    by_day: dict[str | None, dict | None] = dict.fromkeys(days)
    valid = sorted(day for day in by_day if day is not None and records.calendar_date(day))
    if not valid or not positive(patient_id):
        return by_day
    if len(valid) == 1:
        day, = valid
        by_day[day] = residencies_on(db, [patient_id], day).get(patient_id)
        return by_day

    # Drive the lookup from the requested days. Correlating on v lets SQLite find the winning
    # stay once per day instead of repeating the search for each of the patient's stays.
    rows = db.execute(
        f"""WITH wanted(patient_id,visit_date) AS (SELECT ?,value FROM json_each(?))
            SELECT v.visit_date,{_RESIDENCY_COLUMNS}
            FROM wanted v CROSS JOIN patient_residencies r ON r.patient_id=v.patient_id AND {_RESIDENT_ON_WANTED_DAY}
            {_RESIDENCY_JOINS}""",
        (patient_id, json.dumps(valid)))
    for row in rows:
        found = _labeled_residency(row)
        by_day[found.pop("visit_date")] = found
    return by_day


def list_facilities(db, *, today=None, patients=None):
    """Every facility with units, contacts, the counts resident and absent on ``today``, residencies not yet ended
    and ``next_round``, the next planned round from ``today`` on (None when none is planned).

    ``patients`` limits the residencies, both counts and the next round to visible patients.
    None includes the entire office, including rounds without members (#1206)."""
    today = today or visits.site_today()
    facilities = [dict(row) for row in db.execute(
        "SELECT * FROM facilities ORDER BY active DESC,name,facility_id")]
    units, stays, contacts = {}, {}, {}
    for row in db.execute("SELECT unit_id,facility_id,name,sort_order,active FROM facility_units "
                          "ORDER BY sort_order IS NULL,sort_order,name,unit_id"):
        units.setdefault(row["facility_id"], []).append(dict(row))
    clause, scope_values = links.patients_clause(patients, "r.patient_id")
    for row in db.execute(
            "SELECT r.residency_id,r.version,r.facility_id,r.unit_id,r.patient_id,p.name,p.birth_date,r.started_on,r.ended_on,"
            "r.room_label,r.round_order,r.note,a.kind AS absence_kind "
            "FROM patient_residencies r JOIN patients p USING(patient_id) "
            "LEFT JOIN patient_absences a ON a.patient_id=r.patient_id AND a.started_on<=? "
            "AND (a.ended_on IS NULL OR a.ended_on>=?) "
            f"WHERE {_CURRENT_OR_FUTURE}" + clause + " "
            "ORDER BY r.round_order IS NULL,r.round_order,r.room_label,p.kana,p.name,r.residency_id",
            (today,) * 5 + scope_values):
        stays.setdefault(row["facility_id"], []).append(dict(row))
    for row in db.execute("SELECT * FROM facility_contacts WHERE active=1 ORDER BY role,time_band,name,contact_id"):
        contacts.setdefault(row["facility_id"], []).append(dict(row))
    # The next facility visit is the earliest planned round from today on; a past unfinished plan is not next.
    visit_clause, visit_values = links.patients_clause(patients, "v.patient_id")
    visible = (f" AND EXISTS (SELECT 1 FROM visits v WHERE v.round_id=r.round_id{visit_clause})"
               if patients is not None else "")
    rounds = {row["facility_id"]: dict(row) for row in db.execute(
        "SELECT facility_id,round_id,round_date,start_time,unit_name FROM (SELECT r.facility_id,r.round_id,r.round_date,"
        "r.start_time,u.name AS unit_name,ROW_NUMBER() OVER (PARTITION BY r.facility_id ORDER BY r.round_date,"
        "r.start_time IS NULL,r.start_time,r.round_id) AS n FROM visit_rounds r "
        "LEFT JOIN facility_units u ON u.unit_id=r.unit_id WHERE r.status='planned' AND r.round_date>=?"
        f"{visible}) WHERE n=1", (today,) + visit_values)}
    for facility in facilities:
        key = facility["facility_id"]
        rows = stays.get(key, [])
        # _CURRENT_OR_FUTURE already resolved transfers and the launch scope.
        # Count that same list once, without binding a large patient set twice.
        current = [row for row in rows if row["started_on"] <= today]
        facility.update(residents=len({row["patient_id"] for row in current}),
                        absent=len({row["patient_id"] for row in current if row["absence_kind"]}),
                        units=units.get(key, []), residencies=rows, contacts=contacts.get(key, []),
                        next_round=rounds.get(key))
    return facilities
