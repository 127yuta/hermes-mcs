"""施設・ユニットごとの巡回と、そこに含まれる複数患者の訪問を1つの記録として扱う。"""
import hashlib
import json
import time

import homecare_absences
import homecare_facilities as facilities
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_visits as visits

FIELDS = ("facility_id", "unit_id", "staff_id", "round_date", "start_time", "note", "kind", "patient_ids")
EDIT_FIELDS = ("staff_id", "start_time", "note")


def _named(patient_ids):
    """Field names that tell the screen which residents a refusal is about."""
    return [f"patient:{patient}" for patient in patient_ids]


def _optional_id(values, bad, field):
    try:
        return None if values.get(field) in (None, "") else records.record_id(values.get(field))
    except ValueError:
        bad.append(field)
        return None


def _start_time(values, bad):
    value = values.get("start_time") or None
    if value is not None and not records.clock_time(value):
        bad.append("start_time")
    return value


def _require_staff(db, staff_id, held=None):
    if staff_id is not None and staff_id != held and db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (staff_id,)).fetchone() is None:
        raise records.InvalidFields(["staff_id"])


def _patient_ids(values, bad):
    ids = values.get("patient_ids")
    if ids in (None, ""):
        return None
    if not isinstance(ids, list) or len(ids) > 200:
        bad.append("patient_ids")
        return []
    cleaned = []
    for value in ids:
        try:
            patient = records.record_id(value)
        except ValueError:
            bad.append("patient_ids")
            continue
        if patient not in cleaned:
            cleaned.append(patient)
    return cleaned


def _clean(db, registry, values):
    bad = records.unknown_fields(values, FIELDS)
    row = {"note": records.text_field(values, bad, "note", 500), "unit_id": _optional_id(values, bad, "unit_id"),
           "staff_id": _optional_id(values, bad, "staff_id"), "start_time": _start_time(values, bad)}
    try:
        row["facility_id"] = records.record_id(values.get("facility_id"))
    except ValueError:
        bad.append("facility_id")
    row["round_date"] = values.get("round_date")
    if not records.calendar_date(row["round_date"]):
        bad.append("round_date")
    row["kind"] = values.get("kind")
    if not isinstance(row["kind"], str) or row["kind"] not in registry.visit_kinds:
        bad.append("kind")
    ids = _patient_ids(values, bad)
    if bad:
        raise records.InvalidFields(bad)
    if not facilities.require_facility(db, row["facility_id"])["active"]:
        raise records.InvalidFields(["facility_id"])
    if row["unit_id"] is not None and db.execute(
            "SELECT 1 FROM facility_units WHERE unit_id=? AND facility_id=? AND active=1",
            (row["unit_id"], row["facility_id"])).fetchone() is None:
        raise records.InvalidFields(["unit_id"])
    _require_staff(db, row["staff_id"])
    return row, ids


def _choose(rows, ids):
    """The residents the round visits, with the ones it left out (default) or the absent ones it was asked to include.

    By default only residents whose service is active and who are not absent go in; the others are left out
    and named, each with its absence kind and patient status, as the facility candidates list shows them."""
    residents = {stay["patient_id"]: stay for stay in rows}
    absent = {patient for patient, stay in residents.items() if stay["absence_kind"]}
    if ids is None:
        ids = [patient for patient in residents
               if patient not in absent and residents[patient]["patient_status"] == "active"]
        left_out = [patient for patient in residents if patient not in ids]
    else:
        outside = [patient for patient in ids if patient not in residents]
        if outside:
            raise records.InvalidFields(["patient_ids", *_named(outside)])
        left_out = []
    if not ids:
        raise records.InvalidFields(["patient_ids"])

    def note(patient):
        return {"patient_id": patient, "name": residents[patient]["name"],
                "absence_kind": residents[patient]["absence_kind"],
                "patient_status": residents[patient]["patient_status"]}
    return ids, [note(patient) for patient in left_out], [note(patient) for patient in ids if patient in absent]


def round_row(db, round_id):
    row = db.execute(
        "SELECT r.*, f.name AS facility_name,u.name AS unit_name,s.name AS staff_name FROM visit_rounds r "
        "JOIN facilities f USING(facility_id) LEFT JOIN facility_units u ON u.unit_id=r.unit_id "
        "LEFT JOIN staff s USING(staff_id) WHERE r.round_id=?", (round_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _audited(row):
    return {key: row[key] for key in ("facility_id", "unit_id", "staff_id", "round_date", "start_time", "status", "note")}


def _write_result(db, registry, record, reply):
    """Build API warnings before committing the round and its visits. Direct callers get the record alone."""
    return record if reply is None else reply(db, registry, record)


def create(db, registry, values, *, actor, expected_candidates=None, allowed=None, reply=None):
    """Create one unit-level round and its checked per-patient visit rows in one transaction.

    Without ``patient_ids`` absent residents and residents whose service is not active (suspended or ended) are
    left out and listed in ``skipped``; absent residents chosen on
    purpose are listed in ``absent``.  A second planned round for the same place, day and time is refused.
    """
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    with homecare_store.transaction(db):
        row, patient_ids = _clean(db, registry, values)
        records.require_actor(db, actor)
        patients = links.in_scope_patient_ids(db, allowed)
        rows = _reviewed_candidates(db, row, expected_candidates, patients, patient_ids)
        patient_ids, skipped, absent = _choose(rows, patient_ids)
        _refuse_duplicate(db, row, row["start_time"])
        now = time.time()
        round_id = db.execute(
            "INSERT INTO visit_rounds(facility_id,unit_id,staff_id,round_date,start_time,note,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (row["facility_id"], row["unit_id"], row["staff_id"], row["round_date"], row["start_time"],
             row["note"], now, now)).lastrowid
        created_visits = [visits.create_tx(db, registry, {
            "patient_id": patient_id, "staff_id": row["staff_id"], "kind": row["kind"],
            "visit_date": row["round_date"], "start_time": row["start_time"], "note": row["note"],
            "round_id": round_id}, actor=actor) for patient_id in patient_ids]
        created = round_row(db, round_id)
        homecare_store.audit(db, actor, "visit_round.create", round_id, None, _audited(created))
        record = {**created, "visits": created_visits, "skipped": skipped, "absent": absent}
        return _write_result(db, registry, record, reply)


def _planned(db, round_id, expected_version):
    if type(expected_version) is not int:
        raise records.InvalidFields(["expected_version"])
    before = round_row(db, round_id)
    if before["status"] != "planned":
        raise ValueError("round_not_planned")
    if before["version"] != expected_version:
        raise homecare_store.Conflict("version_conflict")
    return before


def _review_digest(db, day, children):
    """Bind the review to the visits and the absence flags displayed alongside them, in stable ID order."""
    return _digest_with(children, homecare_absences.active_on(db, day, [visit["patient_id"] for visit in children]))


def _digest_with(children, absences):
    """Bind both the room shown and the stay it belongs to, including facility-wide rounds."""
    for visit in children:
        visit["absence_kind"] = absences.get(visit["patient_id"], {}).get("kind")
    rows = sorted((v["visit_id"], v["version"], v["absence_kind"], v["residency_id"], v["resident_unit_id"],
                   v["room_label"], v["round_order"]) for v in children)
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


# Resolve the winning stay for the day before checking the place. A move on the last day of a
# previous stay must not reveal the new room on the old round, or fall back to the old room.
_MEMBERS = f"""FROM visits v JOIN visit_rounds parent ON parent.round_id=v.round_id
    LEFT JOIN patient_residencies r ON r.patient_id=v.patient_id AND {facilities.RESIDENT_ON_VISIT}
    AND r.facility_id=parent.facility_id AND (parent.unit_id IS NULL OR r.unit_id=parent.unit_id)"""
_DUPLICATE = """EXISTS(SELECT 1 FROM visits other WHERE other.round_id=v.round_id
    AND other.patient_id=v.patient_id AND other.visit_id!=v.visit_id AND other.status!='cancelled')"""


def can_rejoin(db, visit_id, restored):
    """Only a resident without another live visit may return to this planned round."""
    parent = db.execute(f"SELECT parent.* {_MEMBERS} WHERE v.visit_id=? AND r.residency_id IS NOT NULL "
                        f"AND NOT {_DUPLICATE}", (visit_id,)).fetchone()
    return (parent is not None and parent["status"] == "planned" and visits.matches_round(restored, parent)
            and not _duplicate_round(db, parent, parent["start_time"], own=parent["round_id"]))


def routable_visits(db, visit_ids):
    """Exclude moved and duplicate members even if the other visit is outside the requested staff scope."""
    if not visit_ids:
        return set()
    marks, args = homecare_store.in_values(visit_ids)
    return {row[0] for row in db.execute(
        f"SELECT v.visit_id {_MEMBERS} WHERE v.visit_id IN ({marks}) AND v.status='planned' "
        f"AND r.residency_id IS NOT NULL AND NOT {_DUPLICATE}", args)}


def _members(db, round_ids):
    marks, args = homecare_store.in_values(round_ids)
    return [visits.visit_row(row) for row in db.execute(
        "SELECT v.*,p.name AS patient_name,p.kana,s.name AS staff_name,r.room_label,r.round_order,"
        "r.residency_id,r.unit_id AS resident_unit_id,r.residency_id IS NULL AS residency_mismatch,"
        f"v.status!='cancelled' AND {_DUPLICATE} AS duplicate_patient {_MEMBERS} "
        "JOIN patients p ON p.patient_id=v.patient_id LEFT JOIN staff s ON s.staff_id=v.staff_id "
        f"WHERE v.round_id IN ({marks}) "
        "ORDER BY v.round_id,r.round_order IS NULL,r.round_order,r.room_label,p.kana,p.name,v.visit_id", args)]


def _children(db, before, expected_digest, patients):
    # Writes use creation order, not today's room order.
    children = sorted(_members(db, [before["round_id"]]), key=lambda child: child["visit_id"])
    if patients is not None and any(child["patient_id"] not in patients for child in children):
        raise ValueError("project_not_allowed")
    # A single visit can change independently without a new version of the parent round.
    if expected_digest is not None and _review_digest(db, before["round_date"], children) != expected_digest:
        raise homecare_store.Conflict("version_conflict")
    return children


def _bump(db, round_id, version, sets="", args=()):
    db.execute(f"UPDATE visit_rounds SET {sets}version=version+1,updated_at=? WHERE round_id=? AND version=?",
               (*args, time.time(), round_id, version))


def _duplicate_round(db, place, start_time, *, own=None):
    """An empty planned round can be replaced. Adding or restoring a member must not revive it over its replacement."""
    return db.execute(
        "SELECT 1 FROM visit_rounds r WHERE facility_id=? AND unit_id IS ? AND round_date=? AND start_time IS ? "
        "AND status='planned' AND round_id IS NOT ? "
        "AND EXISTS(SELECT 1 FROM visits v WHERE v.round_id=r.round_id AND v.status!='cancelled')",
        (place["facility_id"], place["unit_id"], place["round_date"], start_time, own)).fetchone() is not None


def _refuse_duplicate(db, place, start_time, *, own=None):
    if _duplicate_round(db, place, start_time, own=own):
        raise homecare_store.Conflict("round_already_planned")


def update(db, registry, round_id, values, *, expected_version, actor, expected_digest=None, allowed=None, reply=None):
    """Change a planned round's staff, start time or note; its planned visits follow the new staff and time.

    A visit under way is not moved, and one left behind would no longer match its round, so a new staff member or time
    is refused while a visit it would change is under way. ``under_way`` names visits that did not match before and stay.
    """
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, EDIT_FIELDS)
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = _planned(db, round_id, expected_version)
        merged = {field: before[field] for field in EDIT_FIELDS} | values
        row = {"staff_id": _optional_id(merged, bad, "staff_id"), "start_time": _start_time(merged, bad),
               "note": records.text_field(merged, bad, "note", 500)}
        if bad:
            raise records.InvalidFields(bad)
        _require_staff(db, row["staff_id"], held=before["staff_id"])
        if row["start_time"] != before["start_time"]:
            _refuse_duplicate(db, before, row["start_time"], own=round_id)
        patients = links.in_scope_patient_ids(db, allowed)
        children = _children(db, before, expected_digest, patients)
        companions = visits.companions_of(db, [child["visit_id"] for child in children])
        joined = [child["patient_id"] for child in children if child["status"] == "planned" and any(
            entry["staff_id"] == row["staff_id"] for entry in companions.get(child["visit_id"], ()))]
        if joined:
            raise records.InvalidFields(["staff_companion", *_named(joined)])
        following = [child for child in children if child["status"] == "planned"
                     and (child["staff_id"], child["start_time"]) != (row["staff_id"], row["start_time"])]
        held = visits.under_way_ids(db, registry, [child["visit_id"] for child in following])
        if held and (row["staff_id"], row["start_time"]) != (before["staff_id"], before["start_time"]):
            raise homecare_store.Conflict("round_under_way")
        _bump(db, round_id, expected_version, "staff_id=?,start_time=?,note=?,", tuple(row.values()))
        for child in following:
            if child["visit_id"] not in held:
                visits.update_tx(db, registry, child["visit_id"], {"staff_id": row["staff_id"], "start_time": row["start_time"]},
                                 expected_version=child["version"], actor=actor, in_round=True)
        after = round_row(db, round_id)
        homecare_store.audit(db, actor, "visit_round.update", round_id, _audited(before), _audited(after))
        return _write_result(db, registry, {**after, "under_way": sorted(held)}, reply)


def _additional_kind(children, *, legacy=False):
    """A late addition has no default if the remaining visits disagree."""
    kinds = {child["kind"] for child in children if child["status"] != "cancelled"}
    if not kinds and legacy:
        # Older callers can re-add a cancelled visit without a kind when all had the same kind.
        kinds = {child["kind"] for child in children}
    return next(iter(kinds)) if len(kinds) == 1 else None


def add(db, registry, round_id, values, *, expected_version, actor, expected_digest=None, expected_candidates=None,
        allowed=None, reply=None):
    """Add one more resident of the round's place to a planned round as a visit of its own."""
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, ("patient_id", "kind"))
    try:
        patient_id = records.record_id(values.get("patient_id"))
    except ValueError:
        bad.append("patient_id")
    if bad:
        raise records.InvalidFields(bad)
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = _planned(db, round_id, expected_version)
        patients = links.in_scope_patient_ids(db, allowed)
        children = _children(db, before, expected_digest, patients)
        rows = _reviewed_candidates(db, before, expected_candidates, patients, [patient_id])
        if not any(stay["patient_id"] == patient_id for stay in rows) \
                or any(child["patient_id"] == patient_id and child["status"] != "cancelled" for child in children):
            raise records.InvalidFields(["patient_id", *_named([patient_id])])
        _refuse_duplicate(db, before, before["start_time"], own=round_id)
        kind = values.get("kind")
        if kind in (None, ""):
            kind = _additional_kind(children, legacy=True)
        added = visits.create_tx(db, registry, {
            "patient_id": patient_id, "staff_id": before["staff_id"], "kind": kind, "visit_date": before["round_date"],
            "start_time": before["start_time"], "note": before["note"], "round_id": round_id}, actor=actor)
        _bump(db, round_id, expected_version)
        after = round_row(db, round_id)
        homecare_store.audit(db, actor, "visit_round.add", round_id, None, {"visit_id": added["visit_id"],
                                                                            "patient_id": patient_id})
        absence = homecare_absences.active_on(db, before["round_date"], [patient_id]).get(patient_id)
        name = records.get(db, "patient", patient_id)["name"]
        record = {**after, "added": added, "absent": [] if absence is None else [
            {"patient_id": patient_id, "name": name, "absence_kind": absence["kind"]}]}
        return _write_result(db, registry, record, reply)


def candidates(db, round_date, *, facility_id, unit_id=None):
    """The residents a round on ``round_date`` can visit, in round order, each with that day's absence kind and status."""
    if not records.calendar_date(round_date):
        raise ValueError("bad_request")
    facilities.require_facility(db, facility_id)
    rows = facilities.resident_rows(db, today=round_date, facility_id=facility_id, unit_id=unit_id)
    absent = homecare_absences.active_on(db, round_date, [row["patient_id"] for row in rows])
    return [{key: row[key] for key in ("patient_id", "name", "kana", "birth_date", "unit_id", "room_label", "round_order",
                                       "patient_status")}
            | {"absence_kind": absent[row["patient_id"]]["kind"] if row["patient_id"] in absent else None}
            for row in rows]


def candidate_review(db, round_date, *, facility_id, unit_id=None, patients=None):
    """Bind the selected place and date to the residents, names, rooms and absence flags presented for review.

    ``patients`` limits only the items handed back (None includes all): the digest still covers the whole
    roster, including hidden residents, for creation and addition in every launch (#1206)."""
    items = candidates(db, round_date, facility_id=facility_id, unit_id=unit_id)
    facility = facilities.require_facility(db, facility_id)
    unit = db.execute("SELECT name,active FROM facility_units WHERE facility_id=? AND unit_id=?",
                      (facility_id, unit_id)).fetchone()
    review = {"facility_id": facility_id, "unit_id": unit_id, "round_date": round_date, "items": items,
              "facility_name": facility["name"], "unit_name": unit["name"] if unit else None}
    content = (review, facility["active"], unit["active"] if unit else None)
    digest = hashlib.sha256(json.dumps(content, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    shown = items if patients is None else [row for row in items if row["patient_id"] in patients]
    return {**review, "items": shown, "digest": digest}


def _reviewed_candidates(db, row, expected, patients, selected):
    if patients is not None and selected and not patients.issuperset(selected):
        raise ValueError("project_not_allowed")
    review = candidate_review(db, row["round_date"], facility_id=row["facility_id"], unit_id=row["unit_id"],
                              patients=patients)
    if expected is not None and review["digest"] != expected:
        raise homecare_store.Conflict("version_conflict")
    return review["items"]


def other_visits(db, created):
    """Warnings for the round's residents who already have another visit that day that is not cancelled."""
    return [{"code": "patient_has_visit", "patient_id": row["patient_id"], "patient_name": row["name"],
             "visit_id": row["visit_id"]} for row in db.execute(
        "SELECT v.visit_id,v.patient_id,p.name FROM visits v JOIN patients p USING(patient_id) "
        "WHERE v.visit_date=? AND v.status!='cancelled' AND v.round_id IS NOT ? AND v.patient_id IN "
        "(SELECT patient_id FROM visits WHERE round_id=? AND status!='cancelled') ORDER BY v.visit_id",
        (created["round_date"], created["round_id"], created["round_id"]))]


def for_day(db, round_date, *, facility_id=None, patients=None):
    """Rounds on one day with their patient visits, unit first and then round order.

    ``patients`` limits the child visits to those patients (None includes all, an empty scope none);
    a round whose visits all leave the scope is dropped with them (#1206)."""
    if not records.calendar_date(round_date):
        raise ValueError("bad_request")
    params = [round_date]
    sql = ("SELECT r.*, f.name AS facility_name,u.name AS unit_name,s.name AS staff_name FROM visit_rounds r "
           "JOIN facilities f USING(facility_id) LEFT JOIN facility_units u ON u.unit_id=r.unit_id "
           "LEFT JOIN staff s USING(staff_id) WHERE r.round_date=?")
    if facility_id is not None:
        sql += " AND r.facility_id=?"
        params.append(facility_id)
    rows = [dict(row) for row in db.execute(sql + " ORDER BY f.name,r.unit_id IS NULL,r.unit_id,r.start_time IS NULL,"
                                            "r.start_time,r.round_id", params)]
    if not rows:
        return rows
    # One read for the visits of every round of the day, and one for their patients' absences.
    children = {row["round_id"]: [] for row in rows}
    for visit in _members(db, list(children)):
        children[visit["round_id"]].append(visit)
    partial = set()
    if patients is not None:
        for round_id in children:
            kept = [visit for visit in children[round_id] if visit["patient_id"] in patients]
            if len(kept) != len(children[round_id]):
                partial.add(round_id)
            children[round_id] = kept
        rows = [row for row in rows if children[row["round_id"]]]
    absences = homecare_absences.active_on(
        db, round_date, [visit["patient_id"] for visits_of in children.values() for visit in visits_of])
    for row in rows:
        row["visits"] = children[row["round_id"]]
        row["suggested_kind"] = _additional_kind(row["visits"])
        # Batch operations confirm every visit of the round; a partially visible round is read-only,
        # so its digest is never a filtered one that could only fail the round-wide check (#1206).
        if row["round_id"] in partial:
            row["partial"] = True
        # _digest_with also annotates each visible visit with its absence of the day; the partial
        # round only loses the digest, never the absence care its residents need (#1206).
        digest = _digest_with(row["visits"], absences)
        row["visits_digest"] = None if row["round_id"] in partial else digest
    return rows


def _actual_times(actuals, children):
    """The actual times sent with a completion, by visit; each names one of the round's planned visits once.

    The times themselves are checked where every visit edit is (``homecare_visits``)."""
    planned = {child["visit_id"] for child in children if child["status"] == "planned"}
    times = {}
    for item in actuals if isinstance(actuals, list) else [None]:
        if not isinstance(item, dict) or records.unknown_fields(item, ("visit_id", *visits.ACTUAL_FIELDS)) \
                or type(item.get("visit_id")) is not int or item["visit_id"] not in planned or item["visit_id"] in times:
            raise records.InvalidFields(["actuals"])
        times[item["visit_id"]] = {field: item[field] for field in visits.ACTUAL_FIELDS if field in item}
    return times


def set_status(db, registry, round_id, status, *, expected_version, actor, expected_digest=None, allowed=None,
               actuals=None):
    """Complete or cancel a planned round and its unchecked child visits in one transaction.

    Completion needs the round's staff and at least one visit that is not cancelled; when any visit cannot be
    made done by the actor, nothing is written and ``fields`` names those residents. A round with a visit under way
    is not cancelled. ``actuals`` optionally gives the actual times of some of those visits (None gives none); a wrong
    time is refused for the whole round too.
    """
    if status not in ("done", "cancelled"):
        raise ValueError("bad_request")
    if status == "cancelled" and actuals is not None:
        raise records.InvalidFields(["actuals"])
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        before = _planned(db, round_id, expected_version)
        patients = links.in_scope_patient_ids(db, allowed)
        children = _children(db, before, expected_digest, patients)
        if status == "done":
            if before["staff_id"] is None:
                raise records.InvalidFields(["staff_id"])
            if all(child["status"] == "cancelled" for child in children):
                raise ValueError("round_has_no_visits")
            outside = [child["patient_id"] for child in children
                       if child["status"] == "planned" and child["residency_mismatch"]]
            if outside:
                raise records.InvalidFields(["residency_mismatch", *_named(outside)])
            duplicates = {child["patient_id"] for child in children if child["duplicate_patient"]}
            if duplicates:
                raise records.InvalidFields(["duplicate_patient", *_named(duplicates)])
            mismatched = [child["patient_id"] for child in children
                          if child["status"] == "planned" and not visits.matches_round(child, before)]
            if mismatched:
                raise records.InvalidFields(["round_id", *_named(mismatched)])
            times = {} if actuals is None else _actual_times(actuals, children)
            refused, mistimed = [], []
            for child in children:
                if child["status"] != "planned":
                    continue
                try:
                    visits.update_tx(db, registry, child["visit_id"],
                                     {"status": "done", "staff_id": child["staff_id"] or before["staff_id"],
                                      **times.get(child["visit_id"], {})},
                                     expected_version=child["version"], actor=actor, in_round=True)
                except records.InvalidFields as error:
                    if not set(error.fields) <= set(visits.ACTUAL_FIELDS):
                        raise
                    mistimed += [*error.fields, *_named([child["patient_id"]])]
                except ValueError as error:
                    if str(error) != "visit_not_qualified":
                        raise
                    refused.append(child["patient_id"])
            if mistimed:
                raise records.InvalidFields(mistimed)
            if refused:
                error = ValueError("visit_not_qualified")
                error.fields = _named(refused)
                raise error
        else:
            if any(child["status"] == "done" for child in children):
                raise homecare_store.Conflict("round_has_done_visits")
            if visits.under_way_ids(db, registry, [child["visit_id"] for child in children if child["status"] == "planned"]):
                raise homecare_store.Conflict("round_under_way")
            for child in children:
                if child["status"] == "planned":
                    visits.update_tx(db, registry, child["visit_id"], {"status": "cancelled"},
                                     expected_version=child["version"], actor=actor, in_round=True)
        _bump(db, round_id, expected_version, "status=?,", (status,))
        after = round_row(db, round_id)
        homecare_store.audit(db, actor, f"visit_round.{status}", round_id, before, after)
    return after


RETURN_REASONS = ("unvisited", "absent", "unrecorded", "save_unknown")


def _unsaved_evidence(db, registry, visit_ids):
    """Each enabled module's unsaved-record evidence for the visits, keyed by visit.

    A module declares ``visit_unsaved(db, visit_ids)`` returning ``{visit_id: {"state": ...}}`` with state
    ``unrecorded`` (the visit is done but its record is not saved), ``save_unknown`` (a save was attempted and
    its outcome is not known), ``followup`` (the record is saved but asks for a follow-up) or ``None`` (nothing
    pending). A module without the hook reports nothing; the core never guesses from another module's data."""
    found = {}
    for module in registry.modules:
        read = getattr(module.api, "visit_unsaved", None)
        if read is not None and visit_ids:
            for vid, evidence in (read(db, visit_ids) or {}).items():
                if evidence and vid not in found:
                    found[vid] = evidence
    return found


def pending_returns(db, registry, round_id, *, allowed=None):
    """The residents to look over once more before leaving the facility, in the round's room order (#1954).

    ``items`` classifies each live child visit once, by the first matching reason in RETURN_REASONS order:
    ``unvisited`` (still planned), ``absent`` (the resident is absent that day and the visit is still planned,
    so a revisit decision is pending), ``unrecorded`` / ``save_unknown`` (a module's unsaved-record evidence).
    Already-recorded visits whose evidence asks for a follow-up go in ``followups`` — they are never return
    targets and a follow-up is never a revisit decision. Cancelled visits and phone-only contacts (which are
    never round members) do not appear. One patient in two visits of the round keeps both rows; one visit with
    several reasons appears once with the reason to confirm first (save-unknown before unrecorded before
    unvisited). ``incomplete`` is true when any module exposes no unsaved-evidence hook, so the reader never
    shows "everyone done" from a partial picture.
    """
    row = round_row(db, round_id)
    if row is None:
        raise ValueError("round_not_found")
    children = _members(db, [round_id])
    live = [child for child in children if child["status"] != "cancelled"]
    patients = links.in_scope_patient_ids(db, allowed)
    if patients is not None:
        live = [child for child in live if child["patient_id"] in patients]
    absences = homecare_absences.active_on(db, row["round_date"], [child["patient_id"] for child in live])
    evidence = _unsaved_evidence(db, registry, [child["visit_id"] for child in live])
    hooked = any(getattr(module.api, "visit_unsaved", None) is not None for module in registry.modules)
    items, followups = [], []
    for child in live:
        state = (evidence.get(child["visit_id"]) or {}).get("state")
        entry = {"visit_id": child["visit_id"], "version": child["version"],
                 "patient_id": child["patient_id"], "patient_name": child["patient_name"],
                 "room_label": child["room_label"], "round_order": child["round_order"],
                 "round_id": round_id, "round_version": row["version"], "status": child["status"]}
        if state == "save_unknown":
            items.append({**entry, "reason": "save_unknown"})
        elif state == "unrecorded":
            items.append({**entry, "reason": "unrecorded"})
        elif state == "followup":
            followups.append({**entry, "reason": "followup"})
        elif child["status"] == "planned" and child["patient_id"] in absences:
            items.append({**entry, "reason": "absent", "absence_kind": absences[child["patient_id"]].get("kind")})
        elif child["status"] == "planned":
            items.append({**entry, "reason": "unvisited"})
    return {"round_id": round_id, "round_version": row["version"], "round_date": row["round_date"],
            "items": items, "followups": followups, "incomplete": not hooked,
            "total": len(items), "missing": sum(1 for item in items if item["reason"] != "unvisited")}
