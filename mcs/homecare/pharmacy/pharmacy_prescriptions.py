"""The pharmacy module's prescription history: a prescription and its drug lines, versioned and audited."""
from __future__ import annotations

from collections import Counter
import json
import math
import re
import time

import homecare_conditions
from homecare_records import (InvalidFields, calendar_date, clock_time, get, require_actor, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit, transaction
from mcs_util import positive
import pharmacy_rp as rp
import pharmacy_sources as sources
import pharmacy_staff

FIELDS = ("patient_id", "issued_on", "received_at", "prescription_kind", "institution", "department", "prescriber", "note", "lines",
          "prep_groups", "mixes")
# Why a prescription was voided; `other` always carries its reason in the note.
VOID_KINDS = {"wrong_patient": "患者の取り違え", "entry_error": "入力の誤り", "reissued": "出し直しで不要",
              "duplicate": "二重の登録", "other": "その他"}
# Reads that feed calculations (expected dates, notices, differences, the visit sheet) filter with this one condition.
EFFECTIVE = "voided_at IS NULL"
LINE_FIELDS = ("drug_name", "code_system", "drug_code", "dose", "usage", "days", "started_on", "ended_on",
               "line_kind", "timings", "per_day", "daily_quantity", "quantity_unit", "interval_days", "usage_read",
               "one_pack", "mixing", "comment", "rp_no", "times", "total_quantity", "total_unit", "route", "administration",
               "mix_no", "pack_exclusion", "pack_exclusion_note", "kind_source")
MAX_LINES = 60
_CODE = re.compile(r"^[0-9A-Za-z]{1,20}$")
_SYSTEM = re.compile(r"^[a-z][a-z0-9_]{0,19}$")


def _clean(db, values, *, previous=()):
    bad = unknown_fields(values, FIELDS)
    row = {"institution": text_field(values, bad, "institution", 100),
           "department": text_field(values, bad, "department", 60),
           "prescriber": text_field(values, bad, "prescriber", 60), "note": text_field(values, bad, "note", 500)}
    row["patient_id"] = values.get("patient_id")
    if not positive(row["patient_id"]) or db.execute(
            "SELECT 1 FROM patients WHERE patient_id=?", (row["patient_id"],)).fetchone() is None:
        bad.append("patient_id")
    row["issued_on"] = values.get("issued_on")
    if not calendar_date(row["issued_on"]):
        bad.append("issued_on")
    received = values.get("received_at")
    if received not in (None, "") and not (
            isinstance(received, str) and len(received) == 16 and received[10] == "T"
            and calendar_date(received[:10]) and clock_time(received[11:])):
        bad.append("received_at")
    row["received_at"] = received or None
    row["prescription_kind"] = values.get("prescription_kind", "")
    if row["prescription_kind"] not in ("", "regular", "temporary"):
        bad.append("prescription_kind")
    lines = values.get("lines", [])
    cleaned = []
    if not isinstance(lines, list) or not lines:
        bad.append("lines")
        lines = []
    elif len(lines) > MAX_LINES:
        bad.append(f"lines.{MAX_LINES + 1}")
        lines = []
    # There are no stable line ids. Match each saved quantity at most once, even across Rp reordering.
    previous_totals = Counter(rp.total_identity(line) for line in previous if line["times"] and line["total_quantity"] is not None)
    for index, line in enumerate(lines, 1):
        cleaned.append(_clean_line(line, bad, f"lines.{index}", previous_totals))
    if not bad:
        bad.extend(rp.rp_errors(cleaned))
    groups, mixes = [], []
    if not bad:
        groups, mixes = rp.clean_prep(values.get("prep_groups", []), values.get("mixes", []), cleaned, bad)
    if bad:
        raise InvalidFields(bad)
    return row, cleaned, {"prep_groups": groups, "mixes": mixes}


def _line_value(line, field, blank):
    """Only null and empty text clear a field. Keep other types for the field's validation."""
    value = line.get(field)
    return blank if value in (None, "") else value


def _clean_line(line, bad, where, previous_totals):
    if not isinstance(line, dict) or any(key not in LINE_FIELDS for key in line):
        bad.append(where)
        return {}
    errors = []
    row = {"drug_name": text_field(line, errors, "drug_name", 100, required=True),
           "dose": text_field(line, errors, "dose", 60), "usage": text_field(line, errors, "usage", 100),
           "comment": text_field(line, errors, "comment", 200)}
    # A mark records an instruction. No mark says nothing about the work actually performed.
    for field in ("one_pack", "mixing"):
        mark = line.get(field)
        if mark is not None and not isinstance(mark, bool):
            errors.append(field)
        row[field] = True if mark is True else None
    system, code = _line_value(line, "code_system", None), _line_value(line, "drug_code", None)
    # A master code is kept with the system it belongs to, or not at all.
    if (system is None) != (code is None) or system is not None and (
            not isinstance(system, str) or not _SYSTEM.fullmatch(system) or not isinstance(code, str)
            or not _CODE.fullmatch(code)):
        errors.append("drug_code")
    row["code_system"], row["drug_code"] = system, code
    for field, low, high in (("days", 1, 365), ("times", 1, 999), ("rp_no", 1, rp.MAX_RP), ("mix_no", 1, rp.MAX_MIXES)):
        row[field] = line.get(field)
        if row[field] is not None and (type(row[field]) is not int or not low <= row[field] <= high):
            errors.append(field)
            row[field] = None
    for field in ("started_on", "ended_on"):
        row[field] = _line_value(line, field, None)
        if row[field] is not None and not calendar_date(row[field]):
            errors.append(field)
            row[field] = None
    if row["started_on"] is not None and row["ended_on"] is not None and row["ended_on"] < row["started_on"]:
        errors.extend(("started_on", "ended_on"))
    import pharmacy_usage as _usage
    kind = _line_value(line, "line_kind", "")
    if not isinstance(kind, str) or kind and kind not in _usage.LINE_KINDS:
        errors.append("line_kind")
        kind = ""
    row["line_kind"] = kind
    row["timings"] = json.dumps(rp.clean_timings(line.get("timings", []), errors), ensure_ascii=False)
    row["per_day"] = line.get("per_day")
    if row["per_day"] is not None and (type(row["per_day"]) is not int or not 1 <= row["per_day"] <= 24):
        errors.append("per_day")
    for field in ("daily_quantity", "total_quantity"):
        amount = line.get(field)
        row[field] = None
        if amount is None:
            continue
        if type(amount) not in (int, float) or amount <= 0:
            errors.append(field)
            continue
        try:
            number = float(amount)
        except OverflowError:
            errors.append(field)
            continue
        if not math.isfinite(number):
            errors.append(field)
            continue
        row[field] = number
    row["quantity_unit"] = text_field(line, errors, "quantity_unit", 10)
    if row["daily_quantity"] is not None and not row["quantity_unit"]:
        errors.append("quantity_unit")
    for field, limit in (("total_unit", 10), ("route", 20), ("administration", 100), ("pack_exclusion", 20),
                         ("pack_exclusion_note", 100), ("kind_source", 10)):
        row[field] = text_field(line, errors, field, limit)
    row["interval_days"] = line.get("interval_days")
    if row["interval_days"] is not None and (type(row["interval_days"]) is not int or not 1 <= row["interval_days"] <= 31):
        errors.append("interval_days")
    usage_read = _line_value(line, "usage_read", "")
    if usage_read not in ("", "manual", "rule"):
        errors.append("usage_read")
    # Any structured value is a person's save: without the mark the read never happened on this row.
    row["usage_read"] = usage_read if usage_read in ("manual", "rule") else ""
    # An as-needed count sent as days (the screen before the rp form) is read by the same rule as a stored one.
    row = rp.prn_times(row)
    if not errors:
        errors.extend(rp.kind_errors(row, previous_totals))
    bad.extend(f"{where}.{field}" for field in errors)
    return row


def _line(row):
    # Every reader goes through here, so an old as-needed count reads as a count everywhere (copy, differences, review).
    return rp.prn_times({**dict(row), "timings": json.loads(row["timings"] or "[]"),
                         "one_pack": True if row["one_pack"] else None, "mixing": True if row["mixing"] else None})


def period_end(started_on, days):
    """The last day of a dosing period: start + days - 1 (the first day is the start itself). None without both."""
    if not calendar_date(started_on) or type(days) is not int or days < 1:
        return None
    import datetime
    try:
        return (datetime.date.fromisoformat(started_on) + datetime.timedelta(days=days - 1)).isoformat()
    except OverflowError:
        return None


def _with_lines(db, rows):
    """Prescription rows with their lines, groups and mixes, each read in one query for all of them.

    ``rp_numbers`` is the rp of each line as read (stored, or grouped for old data); it is never written back."""
    rows = [dict(row) for row in rows]
    ids = tuple(row["prescription_id"] for row in rows)
    lines = {key: [] for key in ids}
    groups = {key: [] for key in ids}
    mixes = {key: [] for key in ids}
    if ids:
        where = f"WHERE prescription_id IN ({','.join('?' * len(ids))}) ORDER BY prescription_id"
        for line in db.execute(f"SELECT prescription_id,{','.join(LINE_FIELDS)} FROM pharmacy_prescription_lines "
                               f"{where}, position", ids):
            lines[line["prescription_id"]].append({field: value for field, value in _line(line).items()
                                                   if field != "prescription_id"})
        by_number = {}
        for group in db.execute("SELECT prescription_id,group_no,kind,label,timings,note "
                                f"FROM pharmacy_prescription_prep_groups {where}, group_no", ids):
            shown = {"group_no": group["group_no"], "kind": group["kind"], "label": group["label"],
                     "timings": json.loads(group["timings"]), "note": group["note"], "positions": []}
            by_number[group["prescription_id"], group["group_no"]] = shown
            groups[group["prescription_id"]].append(shown)
        for member in db.execute("SELECT prescription_id,group_no,position FROM pharmacy_prescription_prep_members "
                                 f"{where}, group_no, position", ids):
            by_number[member["prescription_id"], member["group_no"]]["positions"].append(member["position"])
        for mix in db.execute(f"SELECT prescription_id,mix_no,rp_no,ratio_text,note FROM pharmacy_prescription_mixes "
                              f"{where}, mix_no", ids):
            mixes[mix["prescription_id"]].append({key: mix[key] for key in ("mix_no", "rp_no", "ratio_text", "note")})
    return [{**row, "lines": lines[key], "prep_groups": groups[key], "mixes": mixes[key],
             "rp_numbers": rp.rp_numbers(lines[key])} for row, key in zip(rows, ids)]


def prescription(db, prescription_id):
    row = db.execute("SELECT * FROM pharmacy_prescriptions WHERE prescription_id=?", (prescription_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return _with_lines(db, [row])[0]


# Earlier clients omit the check. A supplied null must not bypass it.
UNREVIEWED = object()


def _review_patient(db, patient_id, expected_patient_version, expected_allergies_digest):
    if expected_patient_version is not None:
        require_same_version(get(db, "patient", patient_id), expected_patient_version)
    if expected_allergies_digest is not UNREVIEWED:
        current = homecare_conditions.allergies_for_patient(db, patient_id)
        if expected_allergies_digest != homecare_conditions.allergies_digest(patient_id, current):
            raise Conflict("version_conflict")


def _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                           *, restoring=False, expected_allergies_digest=UNREVIEWED):
    """Check the prescription and the patient reviewed on screen under the same write lock."""
    before = prescription(db, prescription_id)
    if restoring and before["voided_at"] is None:
        raise Conflict("not_voided")
    if not restoring and before["voided_at"] is not None:
        raise ValueError("prescription_voided")
    require_same_version(before, expected_version)
    if expected_patient_id is not None and (not positive(expected_patient_id) or before["patient_id"] != expected_patient_id):
        raise Conflict("version_conflict")
    _review_patient(db, before["patient_id"], expected_patient_version, expected_allergies_digest)
    return before


def _write_lines(db, prescription_id, lines, prep):
    """Lines, groups and mixes are rewritten together, inside the caller's transaction."""
    for table in ("pharmacy_prescription_prep_members", "pharmacy_prescription_prep_groups",
                  "pharmacy_prescription_mixes", "pharmacy_prescription_lines"):
        db.execute(f"DELETE FROM {table} WHERE prescription_id=?", (prescription_id,))
    db.executemany(f"INSERT INTO pharmacy_prescription_lines(prescription_id,position,{','.join(LINE_FIELDS)}) "
                   f"VALUES(?,?,{','.join('?' * len(LINE_FIELDS))})",
                   [(prescription_id, position, *(line[field] for field in LINE_FIELDS))
                    for position, line in enumerate(lines, 1)])
    groups, members = rp.group_rows(prescription_id, prep["prep_groups"])
    db.executemany("INSERT INTO pharmacy_prescription_prep_groups(prescription_id,group_no,kind,label,timings,note) "
                   "VALUES(?,?,?,?,?,?)", groups)
    db.executemany("INSERT INTO pharmacy_prescription_prep_members(prescription_id,group_no,position) VALUES(?,?,?)",
                   members)
    db.executemany("INSERT INTO pharmacy_prescription_mixes(prescription_id,mix_no,rp_no,ratio_text,note) VALUES(?,?,?,?,?)",
                   [(prescription_id, mix["mix_no"], mix["rp_no"], mix["ratio_text"], mix["note"]) for mix in prep["mixes"]])


def _check_copy_source(db, patient_id, values, *, expected_source_version, expected_previous_key):
    """Check the source of a new draft both in the preview and inside the registration transaction."""
    copied_from = values.get("copied_from")
    if copied_from is None:
        if expected_source_version is not None or expected_previous_key is not None:
            raise InvalidFields(["copied_from"])
        return None
    if not positive(copied_from):
        raise InvalidFields(["copied_from"])
    origin = prescription(db, copied_from)
    require_same_version(origin, expected_source_version, optional=expected_previous_key is None)
    # The patient on a wrong-patient void is precisely the person this prescription did not belong to.
    if origin["patient_id"] != patient_id or origin["void_kind"] == "wrong_patient":
        raise ValueError("copy_not_allowed")
    # 前回Do alone promises the latest effective record. An insertion or a source merge
    # does not increment the copied prescription's version.
    if expected_previous_key is not None:
        if not isinstance(expected_previous_key, str) or not expected_previous_key:
            raise InvalidFields(["expected_previous_key"])
        previous = next((item for item in sources.previous_for_patient(db, patient_id)
                         if item["prescription_id"] == copied_from), None)
        if previous is None or sources.group_key(previous["effective_source_id"], previous["institution"],
                                                 previous["department"]) != expected_previous_key:
            raise Conflict("version_conflict")
    _check_carry_over(origin, values, copying=True)
    return copied_from


def create_tx(db, values, *, actor, expected_source_version=None, expected_patient_version=None,
              expected_previous_key=None, expected_allergies_digest=UNREVIEWED):
    """The checked prescription creation inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    require_actor(db, actor)
    row, lines, prep = _clean(db, {key: value for key, value in values.items() if key != "copied_from"})
    _review_patient(db, row["patient_id"], expected_patient_version, expected_allergies_digest)
    copied_from = _check_copy_source(db, row["patient_id"], values, expected_source_version=expected_source_version,
                                     expected_previous_key=expected_previous_key)
    row["entry_method"] = "copy" if copied_from is not None else "manual"
    now = time.time()
    source_id = sources.link_or_create_tx(db, row["institution"], row["department"])
    prescription_id = db.execute(
        f"INSERT INTO pharmacy_prescriptions({','.join(row)},source_id,copied_from,created_at,updated_at) VALUES"
        f"({','.join('?' * len(row))},?,?,?,?)", (*row.values(), source_id, copied_from, now, now)).lastrowid
    _write_lines(db, prescription_id, lines, prep)
    created = prescription(db, prescription_id)
    audit(db, actor, "pharmacy.prescription.create", prescription_id, None, created)
    return created


def create(db, values, *, actor, expected_source_version=None, expected_patient_version=None,
           expected_previous_key=None, expected_allergies_digest=UNREVIEWED):
    with transaction(db):
        return create_tx(db, values, actor=actor, expected_source_version=expected_source_version,
                         expected_patient_version=expected_patient_version, expected_previous_key=expected_previous_key,
                         expected_allergies_digest=expected_allergies_digest)


def update_tx(db, prescription_id, values, *, expected_version, actor,
              expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED):
    """The checked prescription replacement inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    # A prescription stays with the patient it was recorded for.
    if not isinstance(values, dict) or type(expected_version) is not int or "patient_id" in values or "copied_from" in values:
        raise InvalidFields(["values"])
    require_actor(db, actor)
    before = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                                    expected_allergies_digest=expected_allergies_digest)
    _check_carry_over(before, values)
    row, lines, prep = _clean(db, {field: before[field] for field in FIELDS} | values, previous=before["lines"])
    source_id = sources.link_or_create_tx(db, row["institution"], row["department"])
    db.execute(f"UPDATE pharmacy_prescriptions SET {','.join(f'{field}=?' for field in row)},source_id=?,"
               "version=version+1,updated_at=? WHERE prescription_id=? AND version=?",
               (*row.values(), source_id, time.time(), prescription_id, expected_version))
    _write_lines(db, prescription_id, lines, prep)
    # Both sides are read through prn_times, so reading an old as-needed count as times changes no period.
    # Counts, totals, groups, mixes, exclusions and routes never drop it (owner decision).
    periods = ("started_on", "ended_on", "days")
    if [[line[field] for field in periods] for line in before["lines"]] != [[line[field] for field in periods] for line in lines]:
        # A pharmacist's confirmation covers the periods they saw; changed periods need it again.
        db.execute("UPDATE pharmacy_prescriptions SET period_confirmed_by=NULL, period_confirmed_at=NULL "
                   "WHERE prescription_id=?", (prescription_id,))
    after = prescription(db, prescription_id)
    audit(db, actor, "pharmacy.prescription.update", prescription_id, before, after)
    return after


def _rp_form(record):
    """A record of the rp form: a line with a stored rp number, or a group or mix."""
    return any(line["rp_no"] is not None for line in record["lines"]) or bool(record["prep_groups"] or record["mixes"])


def _check_line_fields(previous, lines):
    """A retained drug must carry its 0020 fields even without an Rp number.

    Lines have no stable id. Count explicit fields per drug and kind, allowing for added, removed or
    reordered rows. Never transfer a missing instruction to another line. An explicit blank clears it.
    """
    fields = ("times", "total_quantity", "total_unit", "route", "administration",
              "pack_exclusion", "pack_exclusion_note", "kind_source")
    for name, kind in {(line["drug_name"], line["line_kind"]) for line in previous}:
        old = [line for line in previous if line["drug_name"] == name and line["line_kind"] == kind]
        required = {field for field in fields if any(line[field] for line in old)}
        if not required:
            continue
        sent = [line for line in lines if isinstance(line, dict) and isinstance(line.get("drug_name"), str)
                and line["drug_name"].strip() == name and line.get("line_kind", kind) == kind]
        removed = max(0, len(old) - len(sent))
        for field in required:
            supplied = sum(field in line or (field == "times" and line.get("days") is not None) for line in sent)
            if supplied + removed < sum(bool(line[field]) for line in old):
                raise ValueError("stale_client")


def _check_carry_over(before, values, *, copying=False):
    """What an update takes over from before (the table of design 2.8), judged on what was sent.

    No lines: everything carries over. Lines with rp numbers: groups and mixes are sent too, never filled from
    before. Lines without: an old screen, refused once the record has the rp form."""
    lines = values.get("lines")
    if not isinstance(lines, list):
        return
    if any(isinstance(line, dict) and line.get("rp_no") is not None for line in lines):
        missing = [key for key in ("prep_groups", "mixes") if key not in values]
        if missing and (not copying or _rp_form(before)):
            raise InvalidFields(missing)
    elif _rp_form(before):
        raise ValueError("stale_client")
    _check_line_fields(before["lines"], lines)


def draft(db, values, *, prescription_id=None, expected_source_version=None, expected_previous_key=None):
    """A prescription as a save would write it, through the same checks, with nothing written (no source either).

    ``prescription_id`` names the record being edited: its fields fill what the draft leaves out, as in an update.
    ``source_id`` is the surviving source of the spelling, None without a spelling, and -1 for a spelling no record
    has yet (a save would create it, so no earlier prescription shares it)."""
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    before = None
    if prescription_id is not None:
        if "patient_id" in values or "copied_from" in values:
            raise InvalidFields(["values"])
        before = prescription(db, prescription_id)
        _check_carry_over(before, values)
        values = {field: before[field] for field in FIELDS} | values
    row, lines, prep = _clean(db, {key: value for key, value in values.items() if key != "copied_from"},
                              previous=before["lines"] if before else ())
    _check_copy_source(db, row["patient_id"], values, expected_source_version=expected_source_version,
                       expected_previous_key=expected_previous_key)
    source_id = sources.find(db, row["institution"], row["department"])
    if source_id is None and sources.fold_of(row["institution"], row["department"]):
        source_id = -1
    shown = [_line(line) for line in lines]
    return {**row, "prescription_id": prescription_id, "source_id": source_id, "lines": shown, **prep,
            "rp_numbers": rp.rp_numbers(shown)}


def update(db, prescription_id, values, *, expected_version, actor,
           expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED):
    """Replace a prescription's fields and lines; it stays with the patient it was recorded for."""
    with transaction(db):
        return update_tx(db, prescription_id, values, expected_version=expected_version, actor=actor,
                         expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version,
                         expected_allergies_digest=expected_allergies_digest)


def for_patient(db, patient_id, *, limit=20, offset=0):
    """A patient's prescriptions, newest first, with their lines."""
    get(db, "patient", patient_id)
    return _with_lines(db, db.execute(
        "SELECT * FROM pharmacy_prescriptions WHERE patient_id=? "
        "ORDER BY issued_on DESC, prescription_id DESC LIMIT ? OFFSET ?", (patient_id, limit, offset)))


def effective_for_patient(db, patient_id, *, limit=20, offset=0):
    """A patient's prescriptions that count: the voided ones are left out everywhere calculations happen."""
    get(db, "patient", patient_id)
    return _with_lines(db, db.execute(
        f"SELECT * FROM pharmacy_prescriptions WHERE patient_id=? AND {EFFECTIVE} "
        "ORDER BY issued_on DESC, prescription_id DESC LIMIT ? OFFSET ?", (patient_id, limit, offset)))


def void_tx(db, prescription_id, kind, note, *, superseded_by=None, expected_version, actor,
            expected_patient_id=None, expected_patient_version=None):
    """The checked void inside a caller's transaction; the row and its history stay."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    bad = []
    if not isinstance(kind, str) or kind not in VOID_KINDS:
        bad.append("kind")
    note = text_field({"note": note}, bad, "note", 200)
    if kind == "other" and not note:
        bad.append("note")
    if type(expected_version) is not int:
        bad.append("expected_version")
    if bad:
        raise InvalidFields(bad)
    require_actor(db, actor)
    before = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version)
    if superseded_by is not None:
        if not positive(superseded_by) or superseded_by == prescription_id:
            raise InvalidFields(["superseded_by"])
        other = prescription(db, superseded_by)
        if other["patient_id"] != before["patient_id"] or other["voided_at"] is not None:
            raise InvalidFields(["superseded_by"])
    db.execute("UPDATE pharmacy_prescriptions SET voided_at=?,voided_by=?,void_kind=?,void_note=?,superseded_by=?,"
               "version=version+1,updated_at=? WHERE prescription_id=? AND version=?",
               (time.time(), actor, kind, note, superseded_by, time.time(), prescription_id, expected_version))
    after = prescription(db, prescription_id)
    audit(db, actor, "pharmacy.prescription.void", prescription_id, before, after)
    return after


def void(db, prescription_id, kind, note, *, superseded_by=None, expected_version, actor,
         expected_patient_id=None, expected_patient_version=None):
    """Void a mistaken or superseded prescription: it leaves every calculation but stays readable in the history."""
    with transaction(db):
        return void_tx(db, prescription_id, kind, note, superseded_by=superseded_by,
                       expected_version=expected_version, actor=actor,
                       expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version)


def restore_tx(db, prescription_id, note, *, expected_version, actor,
               expected_patient_id=None, expected_patient_version=None):
    """The checked undo of a void inside a caller's transaction; nothing is deleted either way."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    bad = []
    note = text_field({"note": note}, bad, "note", 200)
    if not note:
        bad.append("note")
    if type(expected_version) is not int:
        bad.append("expected_version")
    if bad:
        raise InvalidFields(bad)
    require_actor(db, actor)
    before = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                                    restoring=True)
    db.execute("UPDATE pharmacy_prescriptions SET voided_at=NULL,voided_by=NULL,void_kind=NULL,void_note='',"
               "superseded_by=NULL,version=version+1,updated_at=? WHERE prescription_id=? AND version=?",
               (time.time(), prescription_id, expected_version))
    after = prescription(db, prescription_id)
    audit(db, actor, "pharmacy.prescription.restore", prescription_id, before, {**after, "reason": note})
    return after


def restore(db, prescription_id, note, *, expected_version, actor,
            expected_patient_id=None, expected_patient_version=None):
    """Undo a void that was itself a mistake; the prescription counts again."""
    with transaction(db):
        return restore_tx(db, prescription_id, note, expected_version=expected_version, actor=actor,
                          expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version)


def confirm_periods_tx(db, prescription_id, *, expected_version, actor, registry,
                       expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED):
    """The checked period confirmation inside a caller's transaction; pharmacists only, office staff stop at drafts.

    The version is the one the pharmacist looked at, so periods edited since then are never confirmed unseen."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    if type(expected_version) is not int:
        raise InvalidFields(["expected_version"])
    pharmacy_staff.require_pharmacist(db, actor, registry)
    before = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                                    expected_allergies_digest=expected_allergies_digest)
    missing = [f"lines.{index}.started_on" for index, line in enumerate(before["lines"], 1) if not line["started_on"]]
    if missing:
        raise InvalidFields(missing)
    now = time.time()
    db.execute("UPDATE pharmacy_prescriptions SET period_confirmed_by=?, period_confirmed_at=?, version=version+1, "
               "updated_at=? WHERE prescription_id=? AND version=?", (actor, now, now, prescription_id, expected_version))
    after = prescription(db, prescription_id)
    audit(db, actor, "pharmacy.prescription.confirm-periods", prescription_id, before, after)
    return after


def confirm_periods(db, prescription_id, *, expected_version, actor, registry,
                    expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED):
    """Confirm the dosing periods of one prescription as checked by a pharmacist."""
    with transaction(db):
        return confirm_periods_tx(db, prescription_id, expected_version=expected_version, actor=actor, registry=registry,
                                  expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version,
                                  expected_allergies_digest=expected_allergies_digest)
