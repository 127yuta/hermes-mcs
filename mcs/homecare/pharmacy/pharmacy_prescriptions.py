"""The pharmacy module's prescription history: a prescription and its drug lines, versioned and audited."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import sqlite3
import time

import homecare_conditions
import homecare_states
from homecare_records import (InvalidFields, calendar_date, clock_time, get, require_actor, require_same_version,
                              text_field, unknown_fields)
from homecare_store import Conflict, audit, in_values, transaction
from mcs_util import canonical, loads_dict, payload_hash, positive
import pharmacy_directions as directions
import pharmacy_episodes as episodes
from pharmacy_instruction_fields import FieldValueError, check_stored_rps, clean_targets
import pharmacy_instruction_store as instruction_store
import pharmacy_instructions as instructions
import pharmacy_medication_changes as medication
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_read_matches as read_matches
import pharmacy_read_sources as read_sources
import pharmacy_registration as registration
import pharmacy_rp as rp
import pharmacy_rx_products as products
import pharmacy_sources as sources
import pharmacy_topical_recheck as topical_recheck
import pharmacy_staff
import pharmacy_usage_master

HEADER_FIELDS = ("patient_id", "issued_on", "received_at", "prescription_kind", "institution", "department", "prescriber", "note")
FIELDS = (*HEADER_FIELDS, "lines", "prep_groups", "mixes")
_PUBLIC_FIELDS = frozenset((*FIELDS, "instructions", "medication_changes", "paper_origin", "rp_numbers", "prescription_id", "version",
                            "created_at", "updated_at", "voided_at", "voided_by", "void_kind", "void_note",
                            "superseded_by", "source_id", "period_confirmed_by", "period_confirmed_at",
                            "copied_from", "entry_method", "dispensed_on", "onetime"))
_PROVENANCE_FIELDS = frozenset(("read_source_kind", "read_source_version", "issued_on_basis"))
# Why a prescription was voided; `other` always carries its reason in the note.
VOID_KINDS = {"wrong_patient": "患者の取り違え", "entry_error": "入力の誤り", "reissued": "出し直しで不要",
              "duplicate": "二重の登録", "other": "その他"}
# Reads that feed calculations (expected dates, notices, differences, the visit sheet) filter with this one condition.
EFFECTIVE = "voided_at IS NULL"
# No status column: "effective" is a row with an empty voided_at. A void can be taken back.
TRANSITIONS = {"effective": frozenset({"voided"}), "voided": frozenset({"effective"})}
LINE_FIELDS = ("drug_name", "code_system", "drug_code", "dose", "usage", "days", "started_on", "ended_on",
               "line_kind", "timings", "per_day", "daily_quantity", "quantity_unit", "interval_days", "usage_read",
               "one_pack", "mixing", "comment", "rp_no", "times", "total_quantity", "total_unit", "route", "administration",
               "mix_no", "pack_exclusion", "pack_exclusion_note", "kind_source", "direction", "dosage")
MAX_LINES = 60


def visit_cause_target(db, patient_id, prescription_id, version, *, self_id=None):
    """Whether this prescription may be newly named as a visit's cause.

    A legacy reference carried no version and keeps its historical existence check. A new reference names the version
    the operator saw, and a voided prescription is never a new cause."""
    row = db.execute("SELECT version,voided_at FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=?",
                     (patient_id, prescription_id)).fetchone()
    if row is None:
        return False
    if version is None:
        return True
    return row["version"] == version and row["voided_at"] is None


def _prn_minutes_supported(values):
    # This handshake belongs to the request, never to a stored instruction or its digest.
    return instructions.PRN_INTERVAL_MINUTES_ENABLED is True and values.get("prn_interval_minutes") is True


def _clean(db, values, *, before=None, read=None, copied_from=None):
    bad = unknown_fields(values, (*FIELDS, "instructions", "paper_origin", "copy_row_ids", "prn_interval_minutes",
                                  *medication.INPUTS))
    if "prn_interval_minutes" in values and not _prn_minutes_supported(values):
        raise ValueError("stale_client")
    if "regular_copy" in values and (before or copied_from is None):
        bad.append("regular_copy")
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
    for index, line in enumerate(lines, 1):
        cleaned.append(_clean_line(line, bad, f"lines.{index}"))
    if not bad:
        bad.extend(rp.rp_errors(cleaned))
    if not bad:
        directions.check_supplements(cleaned, bad)
    identities = {}
    unverified = []
    if not bad:
        selections = {i: line["selection_digest"] for i, line in enumerate(lines, 1) if "selection_digest" in line}
        unverified = products.validate(cleaned, bad, identities=identities, selections=selections)
    groups, mixes = [], []
    if not bad:
        groups, mixes = rp.clean_prep(values.get("prep_groups", []), values.get("mixes", []), cleaned, bad)
    if bad:
        raise InvalidFields(bad)
    prep = {"prep_groups": groups, "mixes": mixes, "unverified_products": unverified,
            "product_identities": identities}
    if read is not None and read.get("paper_origin") is not None:
        # A first edition must be the server-held original. Edit the prescription, or correct a saved edition.
        prep["paper_origin"] = paper_lifecycle.read_origin(read)
        if links := read["terms"].get("price_links"):
            prep["price_links"] = links
        if "paper_origin" in values:
            supplied = paper_lifecycle.clean_paper_origin(values["paper_origin"])
            supplied.setdefault("trace", prep["paper_origin"]["trace"])
            if supplied != prep["paper_origin"]:
                raise InvalidFields(["paper_origin"])
    elif "paper_origin" in values:
        if ((read is not None and values["paper_origin"] is not None)
                or (values["paper_origin"] is None and before and before.get("paper_origin"))):
            raise InvalidFields(["paper_origin"])
        if copied_from is not None:
            paper_lifecycle.check_not_copied_ephemeral(values["paper_origin"])
        if values["paper_origin"] is not None:
            prep["paper_origin"] = paper_lifecycle.clean_paper_origin(values["paper_origin"])
            if not before and "trace" in prep["paper_origin"]:
                raise InvalidFields(["paper_origin"])
    elif before and before.get("paper_origin") and copied_from is None:
        # _check_carry_over has established that the edit does not drop line-dependent paper instructions.
        prep["paper_origin"] = before["paper_origin"]
    if before and before.get("paper_origin"):
        links, originals = paper_lifecycle.load_read_products(db, before["prescription_id"])
        if links:
            prep["price_links"] = links
        if originals is not None:
            prep["original_rows"] = originals
    return row, cleaned, prep


def _clean_new(db, values, read):
    return _clean(db, {k: v for k, v in values.items() if k != "copied_from"},
                  copied_from=values.get("copied_from"), read=read)


def _line_value(line, field, blank):
    """Only null and empty text clear a field. Keep other types for the field's validation."""
    value = line.get(field)
    return blank if value in (None, "") else value


def _clean_line(line, bad, where):
    if not isinstance(line, dict) or any(key not in LINE_FIELDS and key not in ("selection_digest", "portion_codes")
                                         for key in line):
        bad.append(where)
        return {}
    errors = []
    row = {"drug_name": line.get("drug_name"), "usage": line.get("usage"),
           "comment": text_field(line, errors, "comment", 200)}
    if not directions.valid_text(row["drug_name"], 180):
        errors.append("drug_name")
    # A mark records an instruction. No mark says nothing about the work actually performed.
    for field in ("one_pack", "mixing"):
        mark = line.get(field)
        if mark is not None and not isinstance(mark, bool):
            errors.append(field)
        row[field] = True if mark is True else None
    system, code = _line_value(line, "code_system", None), _line_value(line, "drug_code", None)
    if not isinstance(system, str) or not system:
        errors.append("code_system")
    if not isinstance(code, str) or not code:
        errors.append("drug_code")
    row["code_system"], row["drug_code"] = system, code
    for field, low, high in (("days", 1, 999), ("times", 1, 999), ("rp_no", 1, rp.MAX_RP), ("mix_no", 1, rp.MAX_MIXES)):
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
    row["timings"] = rp.clean_timings(line.get("timings", []), errors)
    for field, limit in (("route", 20), ("administration", 100), ("pack_exclusion", 20),
                         ("pack_exclusion_note", 100), ("kind_source", 10)):
        row[field] = text_field(line, errors, field, limit)
    row["interval_days"] = line.get("interval_days")
    if row["interval_days"] is not None and (type(row["interval_days"]) is not int or not 1 <= row["interval_days"] <= 31):
        errors.append("interval_days")
    if line.get("usage_read") not in (None, "", "manual"):
        errors.append("usage_read")
    row["usage_read"] = "manual"
    directions.clean(line, row, errors)
    if not errors:
        errors.extend(rp.kind_errors(row))
    bad.extend(f"{where}.{field}" for field in dict.fromkeys(errors))
    return row


_JSON_FIELDS = ("timings", "direction", "dosage")


def _line(row, *, for_review=False):
    # Only rows predating Rp entry can contain an as-needed count in the days column.
    line = dict(row)
    directions.read_line(line, allow_unreadable=for_review)
    if line["dosage"] is not None:
        line["dosage"] = json.loads(line["dosage"])
    if isinstance(line["dosage"], dict) and "portion_codes" in line["dosage"]:
        line["portion_codes"] = line["dosage"].pop("portion_codes")
    for field in ("one_pack", "mixing"):
        line[field] = True if line[field] else None
    return rp.prn_times(line)


def _stored_values(line):
    # Keep the confirmed correspondence in the same JSON column as its ordered doses.
    if line.get("portion_codes"):
        line = {**line, "dosage": {**line["dosage"], "portion_codes": line["portion_codes"]}}
    return tuple(json.dumps(line[key], ensure_ascii=False, separators=(",", ":")) if key in _JSON_FIELDS else line[key]
                 for key in LINE_FIELDS)


def period_end(started_on, days):
    """The last day of a dosing period: start + days - 1 (the first day is the start itself). None without both."""
    if not calendar_date(started_on) or type(days) is not int or days < 1:
        return None
    import datetime
    try:
        return (datetime.date.fromisoformat(started_on) + datetime.timedelta(days=days - 1)).isoformat()
    except OverflowError:
        return None


def public_record(record):
    """Allow the same fields in live and audited editions. Older prescriptions keep their original shape."""
    record = dict(record)
    if record.get("medication_changes") is None:
        record.pop("medication_changes", None)
    elif isinstance(record["medication_changes"], str):
        record["medication_changes"] = json.loads(record["medication_changes"])
    if record.get("onetime") is None:
        record.pop("onetime", None)
    elif isinstance(record["onetime"], str):
        record["onetime"] = json.loads(record["onetime"])
    result = {key: value for key, value in record.items()
              if key in _PUBLIC_FIELDS or (key in _PROVENANCE_FIELDS and value is not None)}
    origin = record.get("copy_origin")
    if (record.get("entry_method") == "copy" and positive(record.get("copied_from"))
            and isinstance(origin, dict) and origin.keys() == {"kind", "source_version"}
            and origin["kind"] in ("previous_do", "history") and positive(origin["source_version"])):
        result["copy_origin"] = origin
    return result


def _attach_copy_origins(db, rows):
    """Read the immutable creation event once per batch. Never infer a route from the current latest record."""
    copies = {row["prescription_id"]: row for row in rows
              if row.get("entry_method") == "copy" and row.get("copied_from")}
    if not copies:
        return
    marks, args = in_values(copies)
    for key, raw in db.execute(
            "SELECT entity_id,after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
            f"AND entity_id IN ({marks}) GROUP BY entity_id HAVING count(*)=1", args):
        saved = loads_dict(raw)
        row = copies[key]
        if (saved and saved.get("entry_method") == "copy" and saved.get("version") == 1 and "copy_origin" in saved
                and all(positive(saved.get(field)) and saved[field] == row[field]
                        for field in ("patient_id", "prescription_id", "copied_from"))):
            row["copy_origin"] = saved["copy_origin"]


def _check_targets(item, lines, groups, mixes):
    """Check every reference before resolving their union. A surviving target cannot stand in for a lost one."""
    targets = clean_targets(item["targets"], lines, groups, mixes)
    value = item.get("value", {})
    if targets[0]["scope"] == "group" and "method" in value:
        if any(groups[ref["number"] - 1]["kind"] != value["method"] for ref in targets):
            raise FieldValueError("targets")
    # Even an existing component or diluent may now belong to a different RP or mix.
    # Older seals can describe a subset of the mixture. Dispensing checks the full recipe.
    members = {part.get("line_no") for part in value.get("components", ())}
    if (diluent := value.get("diluent", {}).get("line_no")) is not None:
        members.add(diluent)
    if members and not members <= instructions.positions(targets, lines, groups):
        raise FieldValueError("targets")


def index_course_members(lines, groups, orders=(), *, mixes=()):
    """Use row numbers for both preparation and additional instructions in a freshly read course."""
    # 前回Doの対象確認では位置だけを読む。明細を読んだ場合は、時点が欠けた処方を丸ごと保留する。
    missing = [f"lines.{index}.timings" for index, line in enumerate(lines, 1)
               if "timings" in line.keys() and line["timings"] is None]
    if missing:
        raise InvalidFields(missing)
    has_prep = bool(groups or mixes) or any(line.get("mix_no") is not None for line in lines)
    if not has_prep and not orders:
        return
    numbers = {line["position"]: index for index, line in enumerate(lines, 1)}
    for group in groups:
        if group.get("timings") is None:
            raise InvalidFields([f"prep_groups.{group['group_no']}.timings"])
        try:
            group["positions"] = [numbers[key] for key in group["positions"]]
        except KeyError:
            # A missing member must never select a different drug at the same ordinal.
            raise InvalidFields([f"prep_groups.{group['group_no']}.positions"]) from None
    # The save validator sets preparation marks. Give it only the ordered reference fields,
    # without the (possibly sparse) stored positions or any marks that could leak into history.
    refs = [{name: line.get(name) for name in ("rp_no", "mix_no", "pack_exclusion")} for line in lines]
    if has_prep:
        bad = []
        rp.clean_prep(groups, mixes or [], refs, bad)
        # The writer always marks members. The converse is false: a standalone mark is valid.
        for pos, (line, ref) in enumerate(zip(lines, refs, strict=True), 1):
            bad.extend(f"lines.{pos}.{mark}" for mark in ("one_pack", "mixing") if ref.get(mark) and not line.get(mark))
        if bad:
            raise InvalidFields(bad)
    if orders:
        ordered = instructions.ordered_targets(orders, numbers)
        for index, item in enumerate(ordered, 1):
            try:
                _check_targets(item, refs, groups, mixes)
            except FieldValueError:
                raise InvalidFields([f"instructions.{index}.targets"]) from None
    # Loading the RP editor must preserve the ordinal even for line and group targets.
    try:
        check_stored_rps(refs)
    except FieldValueError:
        raise InvalidFields(["lines.rp_no"]) from None
    return ordered if orders else None


def bind_course_members(record, lines, groups, *, for_review):
    """Keep a broken reference local to its course. Never show a partial mapping as a usable instruction."""
    mixes = record.get("mixes", [])
    try:
        orders = index_course_members(lines, groups, record.get("instructions"), mixes=mixes)
    except InvalidFields as error:
        if not for_review:
            raise
        record["unreadable_targets"] = error.fields
        record.pop("instructions", None)
        groups.clear()
        mixes.clear()
    else:
        if orders:
            record["instructions"] = orders


def with_verified_clear(db, course):
    """An absent audit field is not a removal. Trust only a sealed, empty instruction set."""
    if not course or "instructions" in course or course.get("unreadable_targets"):
        return course
    # The live pointer survives metadata-only revisions. Archived records have no
    # pointer, so a seal for a neighbouring version cannot establish their state.
    cleared = db.execute("""
        SELECT 1 FROM pharmacy_instruction_versions v
        JOIN pharmacy_prescriptions p ON p.prescription_id=v.owner_id AND p.patient_id=v.patient_id
        WHERE v.owner_kind='prescription' AND v.owner_id=? AND v.patient_id=? AND v.instruction_count=0
          AND v.version=CASE WHEN p.version=? THEN p.instruction_version ELSE ? END""",
        (course["prescription_id"], course["patient_id"], course["version"], course["version"])).fetchone()
    return dict(course, instruction_state="cleared", instructions=[]) if cleared else course


def _attach_instruction_state(record, empty_state, *, include_empty):
    """Use the pointer's meaning only after an empty list was read and the targets were checked."""
    if record.get("unreadable_targets"):
        state = "unreadable"
    elif record.get("instructions"):
        state = "present"
    elif record.get("instructions") == []:
        state = empty_state
        if not include_empty:
            del record["instructions"]
    else:
        state = "unavailable"
    record["instruction_state"] = state


def _with_lines(db, rows, *, for_review=False, positions=False, include_empty_instructions=False,
                include_instruction_state=False):
    """Prescription rows with their lines, groups and mixes, each read in one query for all of them.

    ``rp_numbers`` is the rp of each line as read (stored, or grouped for old data); it is never written back.
    ``positions`` also exposes the stored key for links and timeline bars. Preparation groups always index
    the ordered lines, including in prescriptions with gaps in their stored keys."""
    rows = [dict(row) for row in rows]
    if include_instruction_state:
        # attach consumes the pointer. A missing column is not a checked null.
        empty_states = {row["prescription_id"]: "empty" if row["instruction_version"] is None else "cleared"
                        for row in rows if "instruction_version" in row}
    instruction_store.attach(db, "prescription", rows,
                             include_empty=include_empty_instructions or include_instruction_state)
    paper_lifecycle.attach_paper_origins(db, rows)
    _attach_copy_origins(db, rows)
    rows = [public_record(row) for row in rows]
    ids = tuple(row["prescription_id"] for row in rows)
    lines = {key: [] for key in ids}
    stored, groups, mixes = stored_course_parts(db, ids, positions=True)
    for line in stored:
        decoded = _line(line, for_review=for_review)
        lines[decoded.pop("prescription_id")].append(decoded)
    for record, key in zip(rows, ids, strict=True):
        course = lines[key]
        record["mixes"] = mixes[key]
        bind_course_members(record, course, groups[key], for_review=for_review)
        if include_instruction_state:
            _attach_instruction_state(record, empty_states.get(key, "unavailable"),
                                      include_empty=include_empty_instructions)
        if not positions:
            for line in course:
                del line["position"]
    return [{**row, "lines": lines[key], "prep_groups": groups[key],
             "rp_numbers": rp.rp_numbers(lines[key])} for row, key in zip(rows, ids)]


def stored_course_parts(db, ids, *, positions=False):
    """Return a cursor for the stored lines plus preparation groups and mixes indexed by prescription.

    Internal use only. Keep the selected columns and ordering identical for review and display.
    """
    groups, mixes = _stored_preparations(db, ids)
    if not ids:
        return (), groups, mixes
    marks, args = in_values(ids)
    columns = ("position",) + LINE_FIELDS if positions else LINE_FIELDS
    stored = db.execute(f"SELECT prescription_id,{','.join(columns)} FROM pharmacy_prescription_lines "
                        f"WHERE prescription_id IN ({marks}) ORDER BY prescription_id, position", args)
    return stored, groups, mixes


def _stored_preparations(db, ids):
    groups = {key: [] for key in ids}
    mixes = {key: [] for key in ids}
    if not ids:
        return groups, mixes
    marks, args = in_values(ids)
    where = f"WHERE prescription_id IN ({marks}) ORDER BY prescription_id"
    by_number = {}
    for group in db.execute("SELECT prescription_id,group_no,kind,label,timings,note "
                            f"FROM pharmacy_prescription_prep_groups {where}, group_no", args):
        shown = {"group_no": group["group_no"], "kind": group["kind"], "label": group["label"],
                 "timings": rp.read_stored_timings(group["timings"]), "note": group["note"], "positions": []}
        by_number[group["prescription_id"], group["group_no"]] = shown
        groups[group["prescription_id"]].append(shown)
    for member in db.execute("SELECT prescription_id,group_no,position FROM pharmacy_prescription_prep_members "
                             f"{where}, group_no, position", args):
        key, number = member["prescription_id"], member["group_no"]
        if (key, number) not in by_number:
            # There is no foreign key to the group. Retain a missing header as an invalid group.
            by_number[key, number] = {"group_no": number, "positions": []}
            groups[key].append(by_number[key, number])
        by_number[key, number]["positions"].append(member["position"])
    for mix in db.execute(f"SELECT prescription_id,mix_no,rp_no,ratio_text,note FROM pharmacy_prescription_mixes "
                          f"{where}, mix_no", args):
        mixes[mix["prescription_id"]].append({key: mix[key] for key in ("mix_no", "rp_no", "ratio_text", "note")})
    return groups, mixes


def unreadable_course_ids(db, rows):
    """Check selected seals and preparations in one batch without loading drug names, doses or directions."""
    orders = {row["prescription_id"]: row.get("instructions") for row in rows}
    if not orders:
        return set()
    groups, mixes = _stored_preparations(db, orders)
    # A plain edition can still contain a dangling mix number, even if its header was lost.
    check_lines = {key: bool(orders[key] or groups[key] or mixes[key]) for key in orders}
    lines = {key: [] for key in orders}
    for row in db.execute("""
            SELECT l.prescription_id,l.position,l.rp_no,l.mix_no,l.pack_exclusion,l.one_pack,l.mixing
            FROM json_each(?) selected JOIN pharmacy_prescription_lines l ON l.prescription_id=selected.key
            WHERE selected.value OR l.mix_no IS NOT NULL
            ORDER BY l.prescription_id,l.position""", (json.dumps(check_lines),)):
        lines[row["prescription_id"]].append(dict(row))
    unreadable = set()
    for key, items in orders.items():
        try:
            index_course_members(lines[key], groups[key], items, mixes=mixes[key])
        except InvalidFields:
            unreadable.add(key)
    return unreadable


def course_counts(db, ids):
    """Return {prescription_id: (rp_count, drug_count)} using stored rp_no or legacy grouping."""
    if not ids:
        return {}
    marks, args = in_values(ids)
    counts = {}
    legacy = []
    for row in db.execute(
        f"SELECT prescription_id, count(*) AS drug_count, count(DISTINCT rp_no) AS rp_count, "
        f"count(rp_no) AS numbered FROM pharmacy_prescription_lines "
        f"WHERE prescription_id IN ({marks}) GROUP BY prescription_id", args):
        if row["numbered"] == row["drug_count"]:
            counts[row["prescription_id"]] = (row["rp_count"], row["drug_count"])
        else:
            legacy.append(row["prescription_id"])
    if legacy:
        stored, _, _ = stored_course_parts(db, tuple(legacy))
        by_id = {key: [] for key in legacy}
        for line in stored:
            decoded = _line(line, for_review=True)
            by_id[decoded.pop("prescription_id")].append(decoded)
        for key, lines in by_id.items():
            counts[key] = (len(set(rp.rp_numbers(lines))), len(lines))
    return counts


def for_ids(db, ids):
    """Read selected prescriptions in batches, preserving the same line, group and mix decoding as history."""
    result = {}
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        rows = db.execute("SELECT * FROM pharmacy_prescriptions WHERE prescription_id IN "
                          "(SELECT value FROM json_each(?))", (json.dumps(batch),))
        result.update((rx["prescription_id"], rx) for rx in _with_lines(db, rows, for_review=True))
    return result


def prescription(db, prescription_id, *, for_review=False, positions=False, include_empty_instructions=False,
                 include_instruction_state=False):
    """Only history and correction may read an explicitly flagged, unusable direction."""
    row = db.execute("SELECT * FROM pharmacy_prescriptions WHERE prescription_id=?", (prescription_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return _with_lines(db, [row], for_review=for_review, positions=positions,
                       include_empty_instructions=include_empty_instructions,
                       include_instruction_state=include_instruction_state)[0]


# Earlier clients omit the check. A supplied null must not bypass it.
UNREVIEWED = object()


def _draft_source_id(db, row):
    source_id = sources.find(db, row["institution"], row["department"])
    if source_id is None and sources.fold_of(row["institution"], row["department"]):
        source_id = -1
    return source_id


def _draft_comparison(db, prescription_id, row, lines, prep, *, include_instruction_numbers=False):
    """Use the same partner for preview and save. New drafts follow saved entries on the same day."""
    import pharmacy_copy

    source_id = _draft_source_id(db, row)
    subject = {**row, "prescription_id": prescription_id, "source_id": source_id}
    selection = pharmacy_copy.select_comparison(db, subject)
    previous = selection["previous"]
    selection.update(pharmacy_copy.course_details(
        previous, {"patient_id": row["patient_id"], "lines": lines, "mixes": prep["mixes"],
                   "prep_groups": prep["prep_groups"], "instructions": prep.get("instructions", ()),
                   "paper_origin": prep.get("paper_origin")}, include_line_pairs=True,
        include_instruction_numbers=include_instruction_numbers))
    return source_id, selection


def _review_digest(prescription_id, copy_source, row, lines, prep, selection, read=None, *, before=None, links=()):
    """Bind the normalized draft and the products still needing manual verification to one review.

    Include the origin and the duplicate warning for a new read. Corrections also bind the previous dates
    and their provenance, without copying source fields into editable values."""
    previous = selection["previous"]
    partner = [previous["prescription_id"], previous["version"]] if previous else None
    reviewed = [prescription_id, copy_source, row, lines, prep, selection["state"], partner,
                selection["differences"], selection["unchosen"]]
    if read is not None:
        reviewed.append(read)
        if "paper_origin" in prep:
            reviewed.append(paper_lifecycle.recheck_targets(prep["paper_origin"], {**row, "lines": lines, **prep}))
    elif before is not None:
        reviewed.append({key: before.get(key) for key in ("issued_on", "issued_on_basis", "dispensed_on",
                                                          "read_source_kind", "read_source_version")})
        if before.get("instructions") or prep.get("instructions"):
            reviewed.append([before["version"], before.get("instructions", [])])
        if before.get("medication_changes") or prep.get("medication_changes"):
            reviewed.append(["medication_changes", before["version"], before.get("medication_changes", [])])
        if before.get("paper_origin") or prep.get("paper_origin"):
            reviewed.append(["paper_origin", before["version"], before.get("paper_origin"), prep.get("paper_origin")])
        if links:
            reviewed.append(["dispensing_links", links])
    return hashlib.sha256(json.dumps(reviewed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _correction_links(db, before):
    """A link can change without advancing the prescription. Check it before replacing its rows."""
    import pharmacy_dispensing_sources as documents

    key = before["prescription_id"]
    editions = documents.linked_editions(db, before["patient_id"], prescription_ids=[key])
    stale = documents.stale_links(db, editions, {key: before})
    return [(source, edition["version"], source in stale) for source, edition in editions.items()]


def _read_terms(db, read, row, lines, *, documents=()):
    """Keep previous-prescription selection separate from candidate lookup and from the legacy duplicate alert."""
    record = {**row, "lines": lines}
    if read is not None:
        fields = read_sources.prescription_fields(read, row["issued_on"])
        record = read_matches.from_read(record, read)
    result = read_matches.compare(db, row["patient_id"], record, documents=documents)
    if read is None:
        return None, result, None
    terms = {**read["terms"], "origin": fields, "source_issued_on": read.get("source_issued_on"),
             "duplicate": result["duplicate"]}
    later = [(item["id"], item["version"]) for item in result["matches"] if item["reason"] == "later_dispensed"]
    if later:
        terms["later_dispensed"] = later
    return terms, result, fields


def _review_patient(db, patient_id, expected_patient_version, expected_allergies_digest, *, bind=False):
    version = digest = None
    if bind or expected_patient_version is not None:
        patient = get(db, "patient", patient_id)
        if expected_patient_version is not None:
            require_same_version(patient, expected_patient_version)
        version = patient["version"]
    if bind or expected_allergies_digest is not UNREVIEWED:
        current = homecare_conditions.allergies_for_patient(db, patient_id)
        digest = homecare_conditions.allergies_digest(patient_id, current)
        if expected_allergies_digest is not UNREVIEWED and expected_allergies_digest != digest:
            raise Conflict("version_conflict")
    return version, digest


def _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                           *, restoring=False, voiding=False, expected_allergies_digest=UNREVIEWED, positions=False):
    """Check the prescription and the patient reviewed on screen under the same write lock."""
    before = prescription(db, prescription_id, for_review=True, positions=positions)
    state = "effective" if before["voided_at"] is None else "voided"
    if restoring and not homecare_states.allows(TRANSITIONS, state, "effective"):
        raise Conflict("not_voided")
    # Every other checked write (void, edit, period confirmation) needs a record that can still be voided.
    if not restoring and not homecare_states.allows(TRANSITIONS, state, "voided"):
        raise ValueError("prescription_voided")
    require_same_version(before, expected_version)
    if expected_patient_id is not None and (not positive(expected_patient_id) or before["patient_id"] != expected_patient_id):
        raise Conflict("version_conflict")
    _review_patient(db, before["patient_id"], expected_patient_version, expected_allergies_digest)
    if not voiding and before.get("unreadable_targets"):
        raise InvalidFields(before["unreadable_targets"])
    return before


def _write_lines(db, prescription_id, lines, prep):
    """Lines, groups and mixes are rewritten together, inside the caller's transaction."""
    for table in ("pharmacy_prescription_prep_members", "pharmacy_prescription_prep_groups",
                  "pharmacy_prescription_mixes", "pharmacy_prescription_lines"):
        db.execute(f"DELETE FROM {table} WHERE prescription_id=?", (prescription_id,))
    db.executemany(f"INSERT INTO pharmacy_prescription_lines(prescription_id,position,{','.join(LINE_FIELDS)}) "
                   f"VALUES(?,?,{','.join('?' * len(LINE_FIELDS))})",
                   [(prescription_id, position, *_stored_values(line))
                    for position, line in enumerate(lines, 1)])
    groups, members = rp.group_rows(prescription_id, prep["prep_groups"])
    db.executemany("INSERT INTO pharmacy_prescription_prep_groups(prescription_id,group_no,kind,label,timings,note) "
                   "VALUES(?,?,?,?,?,?)", groups)
    db.executemany("INSERT INTO pharmacy_prescription_prep_members(prescription_id,group_no,position) VALUES(?,?,?)",
                   members)
    db.executemany("INSERT INTO pharmacy_prescription_mixes(prescription_id,mix_no,rp_no,ratio_text,note) VALUES(?,?,?,?,?)",
                   [(prescription_id, mix["mix_no"], mix["rp_no"], mix["ratio_text"], mix["note"]) for mix in prep["mixes"]])


def _check_copy_source(db, patient_id, values, lines, *, expected_source_version, expected_previous_key):
    """Check the source of a new draft both in the preview and inside the registration transaction."""
    copied_from = values.get("copied_from")
    if copied_from is None:
        if expected_source_version is not None or expected_previous_key is not None:
            raise InvalidFields(["copied_from"])
        return None
    if not positive(copied_from):
        raise InvalidFields(["copied_from"])
    try:
        origin = prescription(db, copied_from)
    except directions.UnreadableTimings:
        # A selected 前回Do source is no longer available, even if its version did not change.
        if expected_previous_key is not None:
            raise Conflict("version_conflict") from None
        raise
    require_same_version(origin, expected_source_version, optional=expected_previous_key is None)
    # The patient on a wrong-patient void is precisely the person this prescription did not belong to.
    if origin["patient_id"] != patient_id or origin["void_kind"] == "wrong_patient":
        raise ValueError("copy_not_allowed")
    # 前回Do alone promises the latest effective record. An insertion or a source merge
    # does not increment the copied prescription's version.
    if "regular_copy" in values:
        from pharmacy_medication_review import check_regular_copy
        check_regular_copy(db, patient_id, origin, values, lines, expected_previous_key, expected_source_version)
    elif expected_previous_key is not None:
        if not isinstance(expected_previous_key, str) or not expected_previous_key:
            raise InvalidFields(["expected_previous_key"])
        previous = next((item for item in sources.previous_for_patient(db, patient_id)
                         if item["prescription_id"] == copied_from), None)
        if previous is None or sources.group_key(previous["effective_source_id"], previous["institution"],
                                                 previous["department"]) != expected_previous_key:
            raise Conflict("version_conflict")
    _check_carry_over(origin, values, copying=True)
    if instructions.has_prn_interval_minutes(origin.get("instructions")) and expected_source_version is None:
        raise InvalidFields(["expected_source_version"])
    return origin


def _bind_portion_codes(values, lines, prep, *, before=None, copied=None, read=None):
    """Only a reviewed paper or an explicit row of the previous prescription can supply timing codes."""
    paper = prep.get("paper_origin")
    source = copied or (before if before and not before.get("paper_origin") else None)
    codes = paper_lifecycle.registered_codes(source) if source else []
    row_ids = None
    if paper:
        if any(map(any, codes)):
            raise InvalidFields(["paper_origin"])
        paper_lifecycle.bind_paper_lines(paper, lines, before=before, editing_lines="lines" in values,
                                          read_rows=read["terms"].get("paper_rows") if read else None,
                                          price_links=prep.get("price_links", ()), original_rows=prep.get("original_rows"))
    elif any(map(any, codes)):
        if "lines" in values:
            if "copy_row_ids" not in values:
                raise ValueError("stale_client")
            prep["copy_row_ids"] = values["copy_row_ids"]
            row_ids = values["copy_row_ids"]
        else:
            row_ids = list(range(1, len(lines) + 1))
        paper_lifecycle.bind_copied_codes(source, lines, row_ids, codes)
    if "copy_row_ids" in values and "copy_row_ids" not in prep:
        raise InvalidFields(["copy_row_ids"])
    # A client may echo the saved codes, but cannot introduce or change them through an ordinary row.
    for index, (sent, line) in enumerate(zip(values.get("lines", ()), lines), 1):
        if "portion_codes" in sent and ("portion_codes" not in line or sent["portion_codes"] != line["portion_codes"]):
            raise InvalidFields([f"lines.{index}.portion_codes"])
    return row_ids


def _instruction_lines(lines, prep, row_ids):
    """Project verified origins and ordered doses for comparison without changing either saved edition."""
    paper = prep.get("paper_origin")
    if not paper and row_ids is None:
        return lines
    if row_ids is None:
        row_ids = paper_lifecycle.trace_positions(paper, lines) or [None] * len(lines)
    codes = paper_lifecycle.registered_codes({"lines": lines, "paper_origin": paper})
    return [{**line, "origin_position": pos, "portion_codes": slots if any(slots) else None}
            for line, pos, slots in zip(lines, row_ids, codes, strict=True)]


def _bind_instructions(db, values, patient_id, lines, prep, *, actor, before=None, copied=None, read=None):
    """Validate retained sources, qualifications and confirmations against the same finalized targets."""
    copy_rows = _bind_portion_codes(values, lines, prep, before=before, copied=copied, read=read)
    # 対応表のない紙処方の残存行だけは、指示の照合用に時点コードを補う前の明細で比べる。
    origin = (before or {}).get("paper_origin")
    legacy_rows = (before, lines) if origin and "trace" not in origin else None
    prior = before or copied
    if prior and (prior.get("instructions") or prior.get("medication_changes")) and (before or "copy_row_ids" in prep):
        # A copy names positions in its immediate source. Paper corrections use each edition's own trace.
        row_ids = prep.get("copy_row_ids")
        previous_ids = range(1, len(prior["lines"]) + 1) if row_ids is not None else None
        prior = {**prior, "lines": _instruction_lines(prior["lines"], prior, previous_ids)}
        lines = _instruction_lines(lines, prep, row_ids)
    if "instructions" in values:
        items = instructions.clean(db, values["instructions"], patient_id, lines, prep["prep_groups"], prep["mixes"],
                                   before=prior if before else None, copied_from=values.get("copied_from"), read=read,
                                   allow_prn_interval_minutes=_prn_minutes_supported(values))
        if items:
            prep["instructions"] = items
    elif before and before.get("instructions"):
        # A paper-only edit can change a target without resubmitting any instruction.
        prep["instructions"] = before["instructions"]
    instructions.check_confirmations(lines, prep, before=prior, actor=actor, copying=before is None)
    medication.bind(db, values, patient_id, lines, prep, actor=actor, before=prior if before else None,
                    copied=copied, legacy_rows=legacy_rows)
    if "regular_copy" in values:
        prep["regular_copy"] = values["regular_copy"]
    return copy_rows


def _registration(db, values, row, lines, prep, read, selected, *, expected_source_version,
                  expected_previous_key, expected_patient_version=None, expected_allergies_digest=UNREVIEWED,
                  documents=(), preview=True, expected_digest=UNREVIEWED, actor=None, include_instruction_numbers=False):
    """Run the very same decision in a read snapshot and under the final write lock."""
    patient_id = row["patient_id"]
    terms, result, fields = _read_terms(db, read, row, lines, documents=documents)
    conflicts = result["conflicts"]
    patient = _review_patient(db, patient_id, expected_patient_version, expected_allergies_digest,
                              bind=bool(conflicts))
    origin = _check_copy_source(db, patient_id, values, lines, expected_source_version=expected_source_version,
                                expected_previous_key=expected_previous_key)
    _bind_instructions(db, values, patient_id, lines, prep, actor=actor, copied=origin, read=read)
    if origin and expected_source_version is not None and (prep.get("instructions") or "regular_copy" in prep):
        instructions.check_copied_instructions(origin, lines, prep)
    copied_from = origin["prescription_id"] if origin else None
    method = "read" if read is not None else "copy" if origin else "manual"
    if not preview and (conflicts and selected is None
                        or (read is not None or prep.get("instructions") or prep.get("paper_origin") or "copy_row_ids" in prep
                            or "medication_changes" in prep or "regular_copy" in prep or _prn_minutes_supported(values))
                        and expected_digest is UNREVIEWED):
        raise InvalidFields(["expected_digest"])
    if selected is not None and not conflicts:
        raise InvalidFields(["expected_digest"])
    shown = {}
    if origin and expected_source_version is not None:
        shown["copy_origin"] = {"kind": "previous_do" if expected_previous_key is not None else "history",
                                "source_version": origin["version"]}
    if preview or expected_digest is not UNREVIEWED or conflicts:
        source_id, selection = _draft_comparison(db, None, row, lines, prep,
                                                 include_instruction_numbers=include_instruction_numbers)
        # Even when no same-day conflict is found, bind the review to the checked version and latest-source key.
        copy_source = [copied_from, expected_source_version, expected_previous_key] if origin else None
        base = _review_digest(None, copy_source, row, lines, prep, selection, terms)
        alternatives = None
        if conflicts:
            alternatives = registration.options(base, result, patient=patient, method=method,
                                                copy_version=origin["version"] if origin else None,
                                                previous_key=expected_previous_key)
            shown["registration"] = alternatives
        digest = registration.selected_digest(base, alternatives, selected)
        if not preview and expected_digest != digest:
            raise InvalidFields(["expected_digest"])
        if preview:
            shown.update(source_id=source_id, selection=selection, digest=digest,
                         duplicate=result["duplicate"] if read is not None else None)
            if conflicts or read is not None:
                shown.update(read_matches.display(result))
    return copied_from, method, fields, shown


def _paper_write_basis(values, prep, *, before=None, read=None):
    """紙原指示を追記する場合だけ、その根拠を返す。同じ内容の再送は前の根拠を維持する。"""
    if not prep.get("paper_origin"):
        return None
    if before is not None:
        prior = before.get("paper_origin")
        if "paper_origin" not in values or prior and prep["paper_origin"] == paper_lifecycle.clean_paper_origin(prior):
            return None
    return "rx_original" if read is not None else "corrected"


def _join_evidence(saved, evidence):
    """根拠を監査の写しに足す。種類の名前が処方の欄と重なる場合は、上書きせず取引ごと止める。"""
    if taken := (saved.keys() | _PUBLIC_FIELDS) & evidence.keys():
        raise RuntimeError(f"evidence overwrites audited field: {', '.join(sorted(taken))}")
    saved.update(evidence)


def create_tx(db, values, *, actor, expected_source_version=None, expected_patient_version=None,
              expected_previous_key=None, expected_allergies_digest=UNREVIEWED, expected_digest=UNREVIEWED, read=None,
              registration_choice=registration.OMITTED, evidence=None):
    """The checked prescription creation inside a caller's transaction.

    Only ``pharmacy_read_session.verify`` supplies ``read``. Its origin and the prescription are acquired together,
    so a second registration of the same block is refused even for a different patient (``read_registered``).
    ``evidence`` supplies checked registration data. We persist the one-time marker and audit the result."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    if read is not None and values.get("copied_from") is not None:
        raise InvalidFields(["read"])
    require_actor(db, actor)
    row, lines, prep = _clean_new(db, values, read)
    selected = registration.choice(registration_choice)
    copied_from, method, fields, checked = _registration(
        db, values, row, lines, prep, read, selected, expected_source_version=expected_source_version,
        expected_previous_key=expected_previous_key, expected_allergies_digest=expected_allergies_digest,
        expected_patient_version=expected_patient_version, expected_digest=expected_digest, preview=False, actor=actor)
    row["entry_method"] = method
    if prep.get("medication_changes"):
        row["medication_changes"] = canonical(prep["medication_changes"]).decode()
    now = time.time()
    if fields is not None:
        read_source_id = read_sources.acquire_tx(db, row["patient_id"], fields, now=now)
        row.update(fields)
    else:
        row["issued_on_basis"] = "manual"
    source_id = sources.link_or_create_tx(db, row["institution"], row["department"])
    prescription_id = db.execute(
        f"INSERT INTO pharmacy_prescriptions({','.join(row)},source_id,copied_from,created_at,updated_at) VALUES"
        f"({','.join('?' * len(row))},?,?,?,?)", (*row.values(), source_id, copied_from, now, now)).lastrowid
    if fields is not None:
        db.execute("INSERT INTO pharmacy_read_prescriptions(prescription_id,read_source_id) VALUES(?,?)",
                   (prescription_id, read_source_id))
    _write_lines(db, prescription_id, lines, prep)
    if prep.get("instructions"):
        instruction_store.append_tx(db, "prescription", prescription_id, 1, row["patient_id"], actor, prep["instructions"])
    if basis := _paper_write_basis(values, prep, read=read):
        paper_lifecycle.save_paper_origin_tx(db, prescription_id, 1, row["patient_id"], actor, prep["paper_origin"],
                                             basis=basis,
                                             price_links=prep.get("price_links", ()),
                                             read_rows=read["terms"].get("paper_rows") if read else None)
    import pharmacy_registration_evidence as registration_evidence

    evidence = registration_evidence.write_tx(db, prescription_id, evidence, copy_origin=checked.get("copy_origin"))
    created = prescription(db, prescription_id)
    if "copy_origin" in checked:
        created["copy_origin"] = checked["copy_origin"]
    # 作成時に確認した元行と手入力の区別は、訂正後も作成記録から参照する。
    saved = dict(created)
    if "regular_copy" in prep:
        saved["regular_copy"] = prep["regular_copy"]
    elif "copy_row_ids" in prep:
        saved["copy_row_ids"] = prep["copy_row_ids"]
    _join_evidence(saved, evidence)
    audit(db, actor, "pharmacy.prescription.create", prescription_id, None, saved)
    if selected is not None:
        audit(db, actor, "pharmacy.prescription.separate", prescription_id, None,
              {"reason": selected.reason, "count": checked["registration"]["count"]})
    return created


def create(db, values, *, actor, expected_source_version=None, expected_patient_version=None,
           expected_previous_key=None, expected_allergies_digest=UNREVIEWED, expected_digest=UNREVIEWED,
           registration_choice=registration.OMITTED):
    with transaction(db):
        return create_tx(db, values, actor=actor, expected_source_version=expected_source_version,
                         expected_patient_version=expected_patient_version, expected_previous_key=expected_previous_key,
                         expected_allergies_digest=expected_allergies_digest, expected_digest=expected_digest,
                         registration_choice=registration_choice)


def update_tx(db, prescription_id, values, *, expected_version, actor,
              expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED,
              expected_digest=UNREVIEWED, evidence=None, ctx=None, rp_split=UNREVIEWED, mix_recheck=topical_recheck.OMITTED):
    """The checked prescription replacement inside a caller's transaction.

    ``evidence`` controls the one-time marker update and contributes to the audit, as in ``create_tx``."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    # A prescription stays with the patient it was recorded for.
    if not isinstance(values, dict) or type(expected_version) is not int or "patient_id" in values or "copied_from" in values:
        raise InvalidFields(["values"])
    require_actor(db, actor)
    before = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                                    expected_allergies_digest=expected_allergies_digest, positions=True)
    # An old prescription may have gaps. Replacing it renumbers positions, which invalidates dispensing links.
    positions = [line.pop("position") for line in before["lines"]]
    row, lines, prep, copy_rows = _clean_correction(db, before, values, actor=actor)
    rechecked = topical_recheck.check(
        topical_recheck.required(before, lines, prep), mix_recheck, saving=True)
    if (("copy_row_ids" in prep or "medication_changes" in prep
         or "instructions" in values and (before.get("instructions") or prep.get("instructions"))
         or "paper_origin" in values and (before.get("paper_origin") or prep.get("paper_origin")))
            and expected_digest is UNREVIEWED):
        raise InvalidFields(["expected_digest"])
    links = _correction_links(db, before)
    review = _correction_review(
        db, before, values, row, lines, prep, copy_rows, links, ctx, reviewing=expected_digest is not UNREVIEWED)
    if rp_split is not UNREVIEWED:
        import pharmacy_rp_split_review as split_review

        if expected_digest is UNREVIEWED:
            raise InvalidFields(["expected_digest"])
        recorded = split_review.review(db, review, expected_version, rp_split, ctx,
                                       onetime=(evidence or {}).get("onetime"))
        evidence = dict(evidence or {}, rp_split=recorded)
    if expected_digest is not UNREVIEWED and expected_digest != review["digest"]:
        raise InvalidFields(["expected_digest"])
    if "medication_changes" in prep:
        row["medication_changes"] = canonical(prep["medication_changes"]).decode() if prep["medication_changes"] else None
    source_id = sources.link_or_create_tx(db, row["institution"], row["department"])
    db.execute(f"UPDATE pharmacy_prescriptions SET {','.join(f'{field}=?' for field in row)},source_id=?,"
               "version=version+1,updated_at=? WHERE prescription_id=? AND version=?",
               (*row.values(), source_id, time.time(), prescription_id, expected_version))
    if (positions != list(range(1, len(lines) + 1)) or lines != before["lines"]
            or any(prep[key] != before[key] for key in ("prep_groups", "mixes"))):
        _write_lines(db, prescription_id, lines, prep)
    if before.get("instructions") or prep.get("instructions"):
        instruction_store.append_tx(db, "prescription", prescription_id, expected_version + 1,
                                    row["patient_id"], actor, prep.get("instructions", []))
    if basis := _paper_write_basis(values, prep, before=before):
        paper_lifecycle.save_paper_origin_tx(db, prescription_id, expected_version + 1, row["patient_id"], actor,
                                             prep["paper_origin"], basis=basis)
    if before["period_confirmed_at"] and not review["period_confirmation_kept"]:
        # A pharmacist's confirmation covers the periods they saw; changed periods need it again.
        db.execute("UPDATE pharmacy_prescriptions SET period_confirmed_by=NULL, period_confirmed_at=NULL "
                   "WHERE prescription_id=?", (prescription_id,))
    import pharmacy_registration_evidence as registration_evidence

    evidence = registration_evidence.write_tx(db, prescription_id, evidence, before=before)
    after = prescription(db, prescription_id)
    old_kind = before["prescription_kind"] or "regular"
    new_kind = after["prescription_kind"] or "regular"
    if old_kind != new_kind:
        # Preserve a separately chosen order kind (including partial) and any already started work.
        pending = db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=? "
                             "AND status='open' AND content_digest IS NULL AND kind=?", (prescription_id, old_kind)).fetchone()
        if pending:
            if db.execute("SELECT 1 FROM pharmacy_dispensing_orders WHERE prescription_id=? AND kind=? "
                          "AND status<>'cancelled'", (prescription_id, new_kind)).fetchone():
                raise Conflict("order_exists")
            db.execute("UPDATE pharmacy_dispensing_orders SET kind=?,updated_at=? WHERE order_id=?",
                       (new_kind, time.time(), pending[0]))
    import pharmacy_dispensing_lifecycle as lifecycle

    lifecycle.prescription_changed_tx(db, after, actor=actor, previously_stale={key for key, _, stale in links if stale})
    saved = dict(after)
    if "medication_withdrawals" in prep:
        saved["medication_withdrawals"] = prep["medication_withdrawals"]
    if copy_rows is not None:
        saved["copy_row_ids"] = copy_rows
    if rechecked:
        saved["mix_recheck"] = rechecked
    _join_evidence(saved, evidence)
    audit(db, actor, "pharmacy.prescription.update", prescription_id, _audit_positions(before, positions), saved)
    return after


def _period_name(line):
    return (line.get("drug_name") or "").strip()


def _period_product(line):
    """The visible product identity used only to notice repeated courses on one prescription."""
    code = line.get("drug_code") or ""
    if code:
        return "code", line.get("code_system") or "", code, _period_name(line)
    return "name", _period_name(line)


def _frozen(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return value


def _period_course(line):
    """Details that tell two courses of one product apart. They are not part of the period itself."""
    return tuple(_frozen(line.get(field)) for field in ("usage", "line_kind", "timings", "per_day", "direction"))


def _period_dose(line):
    """The normalized dose of one course. Two courses of one product and usage may differ only by it.

    The 201 amount is the daily amount of an oral drug (form 1) and the single amount of an as-needed one
    (form 2); for every other form it is the total supplied, a quantity rather than a dose, so a total-only
    correction keeps the confirmation like any other total."""
    dosage = line.get("dosage")
    if isinstance(dosage, dict) and (line.get("direction") or {}).get("form") not in ("1", "2"):
        dosage = {key: value for key, value in dosage.items() if key != "amount"}
    return _frozen(dosage), (line.get("dose") or "").strip()


def _product_compatible(before, current):
    before_code, current_code = before.get("drug_code") or "", current.get("drug_code") or ""
    if before_code and current_code:
        # The name belongs to the identity too, as in _period_product: two courses sharing one code under
        # different names are told apart, so exchanging their periods drops the confirmation.
        return (before_code == current_code and (before.get("code_system") or "") == (current.get("code_system") or "")
                and _period_name(before) == _period_name(current))
    if before_code:
        # Losing the code makes the product less certain, even under an unchanged display name.
        return False
    return bool(_period_name(before)) and _period_name(before) == _period_name(current)


def _period(line):
    return line["started_on"], line["ended_on"], line["days"], directions.spacing(line)


def _schedule_signatures(items, line_map=None):
    """X03: 服用スケジュール（kind=='schedule'）の追加・削除・内容変更を位置写像込みで比較する。"""
    signatures = []
    for item in items or ():
        if not isinstance(item, dict) or item.get("kind") != "schedule":
            continue
        targets = []
        for ref in item.get("targets") or ():
            scope = ref.get("scope")
            number = ref.get("number", 0)
            if scope == "line" and line_map is not None:
                number = line_map.get(number, number)
            targets.append((scope, number))
        signatures.append((
            item.get("status"),
            item.get("starts_on"),
            item.get("ends_on"),
            tuple(item.get("timings") or ()),
            _frozen(item.get("value")),
            tuple(sorted(targets)),
        ))
    return Counter(signatures)


def _draft_record(values, row, lines, prep, copy_rows, shown, *, before=None, read=None, origin=None):
    """訂正の照合とプレビューで、保存する行・追加指示・紙の根拠を同じ入力から組み立てる。"""
    prescription_id = before["prescription_id"] if before else None
    origin = before or origin or {}
    if before:
        shown["current_version"] = before["version"]
        shown.update({key: before[key] for key in ("copied_from", "copy_origin") if key in before})
    if origin.get("read_source_kind"):
        shown.update(read_source_kind=origin["read_source_kind"], dispensed_on=origin.get("dispensed_on"))
    if "instructions" in prep:
        shown["instructions"] = prep["instructions"]
    if copy_rows is not None:
        shown["copy_row_ids"] = copy_rows
    for field in medication.INPUTS:
        if field in prep:
            shown[field] = prep[field]
    result = {**row, **shown, "prescription_id": prescription_id, "lines": lines,
              "prep_groups": prep["prep_groups"], "mixes": prep["mixes"], "unverified_products": prep["unverified_products"],
              "rp_numbers": rp.rp_numbers(lines)}
    if before and "medication_changes" not in prep and before.get("medication_changes"):
        # 見出しだけの訂正で引き続き有効な指示。入力や応答に追加せず、試算で照合する。
        result["retained_medication_changes"] = before["medication_changes"]
    if "paper_origin" in prep:
        result["paper_origin"] = prep["paper_origin"]
        # 照合には保存後の根拠を使う。入力内容や確認用の digest には書き戻さない。
        result["paper_origin_basis"] = (_paper_write_basis(values, prep, before=before, read=read)
                                        or before["paper_origin"]["basis"])
    return result


def _correction_review(db, before, values, row, lines, prep, copy_rows, links, ctx, *, reviewing=True,
                       include_instruction_numbers=False):
    """訂正の確認と保存で、同じ入力・根拠・確定状態をダイジェストに結ぶ。"""
    from pharmacy_carryover_registration import correction

    key = before["prescription_id"]
    selection = digest = None
    if reviewing:
        source_id, selection = _draft_comparison(db, key, row, lines, prep,
                                                 include_instruction_numbers=include_instruction_numbers)
        digest = _review_digest(key, None, row, lines, prep, selection, before=before, links=links)
    else:
        source_id = _draft_source_id(db, row)
    result = _draft_record(values, row, lines, prep, copy_rows,
                           {"source_id": source_id, "selection": selection, "duplicate": None}, before=before)
    keep = bool(before["period_confirmed_at"] and _keeps_period_confirmation(before, lines, prep))
    invalidated = False
    if keep:
        invalidated, basis = correction(db, before, result, ctx)
        if reviewing and basis:
            digest = payload_hash([digest, basis, invalidated])
    result.update(digest=digest, period_confirmation_kept=keep and not invalidated, carryover_invalidated=invalidated)
    if result["period_confirmation_kept"]:
        result["period_confirmed_at"] = before["period_confirmed_at"]
    return result


def _keeps_period_confirmation(before, lines, prep):
    """訂正プレビューと保存で、薬剤師が確認した期間を維持する条件をそろえる。"""
    if "medication_changes" in prep and not _same_medication_changes(before, lines, prep["medication_changes"]):
        return False
    if any(line.get("unreadable_direction") for line in before["lines"]):
        return False
    # Reading an old as-needed count as times changes no period.
    # Counts, totals, groups, mixes, exclusions and routes never drop it (owner decision).
    return _same_periods(before["lines"], lines, before_instructions=before.get("instructions", ()),
                         current_instructions=prep.get("instructions", ()))


def _same_medication_changes(before, lines, items):
    """指示の内容が同じで、今回の行を指す番号がどれも同じ薬の同じ行を指し続ける場合だけ真。

    他の版への参照は番号も含めて一致が必要。行が移る場合は、内容から一意に同定できる行だけ番号を読み替える。"""
    # 転院の記録は次回の確認用で、今回の服用期間を変えない。
    old = medication.dose_changes(before.get("medication_changes"))
    items = medication.dose_changes(items)
    if len(old) != len(items):
        return False
    if not old:
        return True
    old_keys = instructions.course_line_keys(before["lines"])
    new_keys = instructions.course_line_keys(lines)

    def split(item):
        rest, numbers = dict(item), []
        if "position" in rest:
            numbers.append(rest.pop("position"))
        previous = rest.get("previous")
        if previous and "prescription_id" not in previous:
            rest["previous"] = {}
            numbers.append(previous["position"])
        return rest, numbers

    def alone(rows, line):
        # 製品コードが違えば同名でも別の薬。コードのない同名の行は区別できない。
        return sum(_product_compatible(line, other) or _product_compatible(other, line) for other in rows) == 1

    def same_line(was, now):
        if old_keys[was - 1] == new_keys[now - 1]:
            return True
        # 位置が同じで同じ製品の行が1つだけなら、行の内容の訂正は期間の照合に任せる。
        line, revised = before["lines"][was - 1], lines[now - 1]
        return (was == now and _product_compatible(line, revised)
                and alone(before["lines"], line) and alone(lines, revised))

    for previous, proposed in zip(old, items, strict=True):
        (old_rest, old_numbers), (new_rest, new_numbers) = split(previous), split(proposed)
        if (old_rest != new_rest or len(old_numbers) != len(new_numbers)
                or not all(map(same_line, old_numbers, new_numbers))):
            return False
    return True


def _same_periods(before, current, *, before_instructions=(), current_instructions=()):
    """Whether the same drug courses keep the same periods, independent of row order.

    A positional comparison both drops a confirmation after a harmless move and, worse, can keep it after two drugs
    exchange periods while changing places. Product identity is enough for unique drugs. When one visible product
    occurs in several courses, add the usage identity only for those duplicates; timing or frequency edits of a
    unique line do not by themselves invalidate a period confirmation. Among those duplicates a course whose dose
    still occurs after the edit must keep a line of that dose, so two doses exchanging periods drop the confirmation;
    only a dose without a counterpart on the other side (a corrected dose) may pair with a different one. A legacy
    row gains a product code through its unchanged name, while a change from one known code to another never
    matches."""
    if len(before) != len(current):
        return False
    # Count a newly coded course under the same name as its uncoded predecessor.
    # Otherwise every old dose appears removed and every new one appears added.
    # Pairing still checks every known code independently in _product_compatible.
    known_before = Counter(_period_product(line) for line in before if line.get("drug_code"))
    known_after = Counter(_period_product(line) for line in current if line.get("drug_code"))
    legacy_names = {_period_name(line) for line in before if not line.get("drug_code")}

    def group(line):
        product = _period_product(line)
        # A known product with the same number of rows cannot have gained a
        # legacy row. A namesake gaining a different code does not duplicate it.
        if _period_name(line) in legacy_names and known_after[product] > known_before[product]:
            return "name", _period_name(line)
        return product

    def dose_keys(lines):
        return [(group(line), _period_course(line), _period_dose(line)) for line in lines]

    old, new = dose_keys(before), dose_keys(current)
    before_counts = Counter(key[0] for key in old)
    current_counts = Counter(key[0] for key in new)
    before_doses, current_doses = Counter(old), Counter(new)

    def compatible(i, j):
        pair_before, pair_current = before[i], current[j]
        if not _product_compatible(pair_before, pair_current) or _period(pair_before) != _period(pair_current):
            return False
        previous, proposed = old[i], new[j]
        if before_counts[previous[0]] == current_counts[proposed[0]] == 1:
            return True
        if previous[1] != proposed[1]:
            return False
        if previous[2] == proposed[2]:
            return True
        # A different dose pairs only when neither dose is still matched one-to-one on the other side.
        return (before_doses[previous] > current_doses[previous] and
                current_doses[proposed] > before_doses[proposed])

    matches = [-1] * len(current)

    def attach(before_index, seen):
        for current_index in range(len(current)):
            if current_index in seen or not compatible(before_index, current_index):
                continue
            seen.add(current_index)
            if matches[current_index] == -1 or attach(matches[current_index], seen):
                matches[current_index] = before_index
                return True
        return False

    if not all(attach(index, set()) for index in range(len(before))):
        return False
    if before_instructions or current_instructions:
        pos_map = {current_idx + 1: before_idx + 1 for current_idx, before_idx in enumerate(matches) if before_idx != -1}
        if _schedule_signatures(before_instructions) != _schedule_signatures(current_instructions, pos_map):
            return False
    return True


def _rp_form(record):
    """A record of the rp form: a line with a stored rp number, or a group or mix."""
    return any(line["rp_no"] is not None for line in record["lines"]) or bool(record["prep_groups"] or record["mixes"])


def _supplied(line, field):
    if field in line:
        return True
    # A fixed official frequency is always restored from the validated code in directions.clean.
    if field == "per_day" and isinstance(line.get("direction"), dict):
        entry = pharmacy_usage_master.get(line["direction"].get("code"))
        return bool(entry and entry["per_day"])
    return False


def _matching_products(previous, line):
    """Use the product code across spelling changes and the name to distinguish repeated codes."""
    coded = [item for item in previous if item["drug_code"] and item["drug_code"] == line.get("drug_code")
             and item["code_system"] == line.get("code_system")]
    name = line["drug_name"].strip()
    return [item for item in coded or previous if item["drug_name"] == name] or coded


def _check_line_fields(previous, lines):
    """An empty field on a sibling must never count as a deliberate removal on this line.

    Rp numbers change on a move. When several rows could be the retained drug, require an explicit
    value (including a blank) for every previously used field. Never reassign the old instructions.
    """
    fields = ("times", "route", "administration", "kind_source")
    schedule = ("timings", "per_day", "interval_days")
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("drug_name"), str):
            continue  # The regular field validator reports malformed rows.
        old = _matching_products(previous, line)
        # Legacy kinds can change during transcription. Preparation instructions
        # and comments still belong to the drug, even across that change.
        for item in old:
            for key in ("one_pack", "mixing", "mix_no", "comment", "pack_exclusion", "pack_exclusion_note"):
                if key == "mixing" and line.get("mix_no") is not None:
                    continue  # clean_prep derives the mark from validated membership.
                if item[key] and key not in line:
                    raise ValueError("stale_client")
        same_kind = [item for item in old if item["line_kind"] == line.get("line_kind", item["line_kind"])]
        for item in same_kind:
            # Historical inferences are not instructions to transfer to a transcription.
            relevant = (*fields, *schedule) if item["direction"] else fields
            if any(item[key] and not _supplied(line, key) for key in relevant):
                raise ValueError("stale_client")


def _pack_members(groups):
    return {(group["group_no"], position) for group in groups if group["kind"] == "one_pack"
            for position in group["positions"]}


def _clean_correction(db, before, values, *, actor=None):
    """Only a correction with explicit rows can transfer their one-pack marks."""
    if before.get("unreadable_targets"):
        raise InvalidFields(before["unreadable_targets"])
    _check_carry_over(before, values)
    row, lines, prep = _clean(db, {field: before[field] for field in FIELDS} | values, before=before)
    copy_rows = _bind_instructions(db, values, row["patient_id"], lines, prep, actor=actor, before=before)
    read_sources.check_issue_date(row["issued_on"], before.get("dispensed_on"))
    if row["issued_on"] != before["issued_on"]:
        row["issued_on_basis"] = "corrected"
    elif "issued_on_basis" in before:
        row["issued_on_basis"] = before["issued_on_basis"]
    if "lines" not in values and _pack_members(prep["prep_groups"]) != _pack_members(before["prep_groups"]):
        raise ValueError("stale_client")
    # 見出しだけの訂正も検査済みの行対応を残す。確認用の入力や digest には追加しない。
    return row, lines, prep, copy_rows


def _check_carry_over(before, values, *, copying=False):
    """What an update takes over from before (the table of design 2.8), judged on what was sent.

    Without lines, one-pack membership must stay unchanged. Lines with rp numbers require groups
    and mixes too, never filled from before. Lines without: an old screen, refused once the record has the rp form."""
    if (before.get("instructions") and "instructions" not in values
            and (copying or any(key in values for key in ("lines", "prep_groups", "mixes")))):
        raise ValueError("stale_client")
    # Even during rollout an old editor cannot drop minutes. A header-only edit retains the sealed instructions.
    if (not _prn_minutes_supported(values)
            and instructions.has_prn_interval_minutes(before.get("instructions"))
            and (copying or "instructions" in values
                 or any(key in values for key in ("lines", "prep_groups", "mixes")))):
        raise ValueError("stale_client")
    lines = values.get("lines")
    if (not copying and before.get("paper_origin") and "paper_origin" not in values
            and any(key in values for key in ("lines", "prep_groups", "mixes"))):
        if paper_lifecycle.has_line_dependent_origin(before["paper_origin"]):
            raise ValueError("stale_client")
        if "trace" in before["paper_origin"] and isinstance(lines, list) and 0 < len(lines) <= MAX_LINES:
            # Existing clients can still correct the duration of an unchanged, unambiguous sequence.
            keys = ("code_system", "drug_code", "rp_no", "usage")
            previous = [tuple(row.get(k) for k in keys) for row in before["lines"]]
            current = [tuple(row.get(k) for k in keys) for row in lines if isinstance(row, dict)]
            if previous != current or len({key[:2] for key in previous}) != len(previous):
                raise ValueError("stale_client")
    if not isinstance(lines, list) or not lines or len(lines) > MAX_LINES:
        return  # _clean reports empty rows and the row limit before any previous instructions can be compared.
    unreadable = any(line.get("unreadable_direction") for line in before["lines"])
    if unreadable or any(line["direction"] for line in before["lines"]):
        # An older editor can echo a code or the daily amount while silently dropping the
        # subdivisions or a site. Only explicit blanks can clear a previously used field.
        for group, keys in (("direction", ("form_name", "supplements")),
                            ("dosage", ("portions", "single", "standard_unit", "conversion"))):
            required = {key for line in before["lines"] for key in keys if (line[group] or {}).get(key)}
            if unreadable and group == "direction":
                required.update(keys)
            for line in lines:
                if not isinstance(line, dict):
                    continue  # the normal field check reports this row
                sent = line.get(group)
                if not isinstance(sent, dict) or not sent or required - sent.keys():
                    raise ValueError("stale_client")
    if any(isinstance(line, dict) and line.get("rp_no") is not None for line in lines):
        missing = [key for key in ("prep_groups", "mixes") if key not in values]
        if missing and (not copying or _rp_form(before)):
            raise InvalidFields(missing)
    elif _rp_form(before):
        raise ValueError("stale_client")
    _check_line_fields(before["lines"], lines)


def draft(db, values, *, prescription_id=None, expected_source_version=None, expected_previous_key=None,
          expected_version=UNREVIEWED, read=None, documents=(), registration_choice=registration.OMITTED, ctx=None,
          include_instruction_numbers=False, mix_recheck=topical_recheck.OMITTED):
    """A prescription as a save would write it, through the same checks, with nothing written (no source either).

    ``prescription_id`` names the record being edited: its fields fill what the draft leaves out, as in an update.
    ``source_id`` is the surviving source of the spelling, None without a spelling, and -1 for a spelling no record
    has yet (a save would create it, so no earlier prescription shares it). ``read`` is the checked conditions of a
    registration from a medication-notebook code, as ``create_tx`` takes them: the digest binds them and the
    ``duplicate`` warning, which only such a draft carries."""
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    if read is not None and (prescription_id is not None or values.get("copied_from") is not None):
        raise InvalidFields(["read"])
    selected = registration.choice(registration_choice)
    before = None
    if prescription_id is not None:
        if selected is not None:
            raise InvalidFields(["registration_choice"])
        if "patient_id" in values or "copied_from" in values:
            raise InvalidFields(["values"])
        before = prescription(db, prescription_id, for_review=True)
        if before["voided_at"] is not None:
            raise ValueError("prescription_voided")
        if expected_version is not UNREVIEWED:
            require_same_version(before, expected_version)
        row, lines, prep, copy_rows = _clean_correction(db, before, values)
        _check_copy_source(db, row["patient_id"], values, lines, expected_source_version=expected_source_version,
                           expected_previous_key=expected_previous_key)
        result = _correction_review(
            db, before, values, row, lines, prep, copy_rows, _correction_links(db, before), ctx,
            include_instruction_numbers=include_instruction_numbers)
        if targets := topical_recheck.required(before, lines, prep):
            result["mix_recheck"] = targets
        topical_recheck.check(targets, mix_recheck, saving=False)
    else:
        if mix_recheck is not topical_recheck.OMITTED:
            raise InvalidFields(["mix_recheck"])
        row, lines, prep = _clean_new(db, values, read)
        copied_from, _, fields, shown = _registration(
            db, values, row, lines, prep, read, selected, expected_source_version=expected_source_version,
            expected_previous_key=expected_previous_key, documents=documents,
            include_instruction_numbers=include_instruction_numbers)
        if copied_from is not None:
            shown["copied_from"] = copied_from
        copy_rows = prep.get("copy_row_ids")
        row["issued_on_basis"] = fields["issued_on_basis"] if fields is not None else "manual"
        result = _draft_record(values, row, lines, prep, copy_rows, shown, read=read, origin=fields)
    if "paper_origin" in prep:
        original = (paper_lifecycle.original_paper_origin(db, prescription_id)
                    if prescription_id is not None else prep["paper_origin"])
        result["three_layer"] = paper_lifecycle.three_layer_view(
            original, result, None, creating=prescription_id is None)
    return result


def three_layer_view(db, prescription_id, *, dispensed=None, paper=None):
    """DB保存済みの紙原指示・登録処方・調剤結果を3層分離して返す（R08）。"""
    registered = prescription(db, prescription_id, for_review=True)
    return paper_lifecycle.three_layer_view_for_prescription(
        db, prescription_id, registered, dispensed=dispensed, paper=paper)


def update(db, prescription_id, values, *, expected_version, actor,
           expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED,
           expected_digest=UNREVIEWED, ctx=None):
    """Replace a prescription's fields and lines; it stays with the patient it was recorded for."""
    with transaction(db):
        return update_tx(db, prescription_id, values, expected_version=expected_version, actor=actor,
                         expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version,
                         expected_allergies_digest=expected_allergies_digest, expected_digest=expected_digest, ctx=ctx)


def for_patient(db, patient_id, *, limit=20, offset=0, include_empty_instructions=False, include_instruction_state=False):
    """A patient's prescriptions, newest first, with their lines."""
    get(db, "patient", patient_id)
    return _with_lines(db, db.execute(
        "SELECT * FROM pharmacy_prescriptions WHERE patient_id=? "
        "ORDER BY issued_on DESC, prescription_id DESC LIMIT ? OFFSET ?", (patient_id, limit, offset)),
        for_review=True, include_empty_instructions=include_empty_instructions,
        include_instruction_state=include_instruction_state)


def effective_for_patient(db, patient_id, *, limit=20, offset=0):
    """A patient's prescriptions that count: the voided ones are left out everywhere calculations happen."""
    get(db, "patient", patient_id)
    return _with_lines(db, db.execute(
        f"SELECT * FROM pharmacy_prescriptions WHERE patient_id=? AND {EFFECTIVE} "
        "ORDER BY issued_on DESC, prescription_id DESC LIMIT ? OFFSET ?", (patient_id, limit, offset)), for_review=True)


def history_headers(db, patient_id, *, issued_dates=None, for_matching=False):
    """Every effective prescription header of a patient, oldest first, with the merge-resolved source key.

    Headers only: callers decide which courses to load in full."""
    return headers_by_patient(db, (patient_id,), issued_dates=issued_dates, for_matching=for_matching)[patient_id]


def headers_by_patient(db, patient_ids, *, issued_dates=None, for_matching=False):
    """``history_headers`` of each patient, read in one query for all of them."""
    headers = {patient_id: [] for patient_id in patient_ids}
    if not headers:
        return headers
    marks, args = in_values(tuple(headers))
    dated = ""
    if issued_dates is not None:
        days, extra = in_values(issued_dates)
        dated = f" AND p.issued_on IN ({days})"
        args += extra
    fields = joins = ""
    fallback = None
    if for_matching:
        # Use only the original document, pending or currently linked to this prescription.
        # prescription_changed_tx expires the link on content or line changes, but keeps
        # the reviewed prescription version when only metadata (e.g. a note) changes.
        fields = """,target.name AS merged_institution,p.dispensed_on,p.issued_on_basis,
            EXISTS (SELECT 1 FROM pharmacy_paper_prescriptions pp
                    WHERE pp.prescription_id=p.prescription_id AND pp.patient_id=p.patient_id) AS has_paper,
            CASE WHEN r.read_source_id IS NOT NULL THEN p.read_source_kind END AS read_source_kind,
            CASE WHEN d.state='pending' OR v.prescription_id IS NOT NULL
                 THEN d.source_institution_code END AS source_institution_code"""
        joins = """
            LEFT JOIN pharmacy_rx_sources target ON target.source_id=s.merged_into AND target.merged_into IS NULL
            LEFT JOIN pharmacy_read_prescriptions b ON b.prescription_id=p.prescription_id
                AND p.read_source_kind='techo' AND p.entry_method='read'
            LEFT JOIN pharmacy_read_sources r ON r.read_source_id=b.read_source_id AND r.patient_id=p.patient_id
                AND r.read_key=p.read_key AND r.read_source_kind=p.read_source_kind
                AND r.read_source_version=p.read_source_version AND r.released_at IS NULL
            LEFT JOIN pharmacy_dispensing_sources d ON d.read_source_id=r.read_source_id AND d.patient_id=p.patient_id
                AND d.dispensed_on=p.dispensed_on AND d.source_institution=p.institution
                AND coalesce(d.source_department,'')=coalesce(p.department,'')
            LEFT JOIN pharmacy_dispensing_source_versions v ON d.state='linked' AND v.state='linked'
                AND v.read_source_id=d.read_source_id AND v.version=d.version
                AND v.prescription_id=p.prescription_id AND v.prescription_version<=p.version
            """
        fallback = (",target.name AS merged_institution, NULL AS source_institution_code",
                    "LEFT JOIN pharmacy_rx_sources target ON target.source_id=s.merged_into AND target.merged_into IS NULL ")
    query = ("SELECT p.patient_id, p.prescription_id, p.prescription_kind, p.issued_on, p.institution, p.department, p.version, "
             f"COALESCE(s.merged_into, p.source_id) AS source_key{{fields}} FROM pharmacy_prescriptions p "
             f"LEFT JOIN pharmacy_rx_sources s ON s.source_id=p.source_id {{joins}}"
             f"WHERE p.patient_id IN ({marks}) AND p.{EFFECTIVE}{dated} ORDER BY p.issued_on, p.prescription_id")
    try:
        rows = db.execute(query.format(fields=fields, joins=joins), args)
    except sqlite3.OperationalError:
        if fallback is None:
            raise
        rows = db.execute(query.format(fields=fallback[0], joins=fallback[1]), args)
    for row in rows:
        headers[row["patient_id"]].append(row)
    return headers


def comparison_partners(headers, ids):
    """``prescription_id -> (source key, same-source partner id, last earlier regular header)`` for ``ids``.

    ``headers`` come from ``history_headers``. The partner is the newest earlier non-temporary prescription of
    the same merge-resolved source, the rule pharmacy_copy.select_comparison applies to one prescription; the
    last header lets the caller say why there is no partner. A temporary prescription gets no entry."""
    partners = {}
    latest = {}
    last = None
    for row in headers:
        if row["prescription_kind"] == "temporary":
            continue
        key = row["source_key"]
        if row["prescription_id"] in ids:
            partners[row["prescription_id"]] = (key, latest.get(key), last)
        if key is not None:
            latest[key] = row["prescription_id"]
        last = row
    return partners


def courses_by_id(db, ids, *, positions=False):
    """Full prescriptions for review readers (history, timeline), by id; an unusable direction is flagged, not raised.

    ``positions`` as in ``_with_lines``."""
    if not ids:
        return {}
    marks, args = in_values(sorted(ids))
    rows = db.execute(f"SELECT * FROM pharmacy_prescriptions WHERE prescription_id IN ({marks}) "
                      "ORDER BY issued_on, prescription_id", args)
    return {rx["prescription_id"]: rx for rx in _with_lines(db, rows, for_review=True, positions=positions)}


def effective_history(db, patient_id, limit):
    """Read each effective course and partner once for review, preserving flags on unreadable editions."""
    get(db, "patient", patient_id)
    # The oldest-first headers already determine both the page and its off-page partners.
    headers = history_headers(db, patient_id)
    total = len(headers)
    page = headers[total - limit:] if 0 <= limit < total else headers
    if not page:
        return total, []
    ids = {row["prescription_id"] for row in page}
    partners = comparison_partners(headers, ids)
    ids.update(prior for _, prior, _ in partners.values() if prior is not None)
    marks, args = in_values(sorted(ids))
    rows = db.execute(f"SELECT * FROM pharmacy_prescriptions WHERE patient_id=? AND {EFFECTIVE} "
                      f"AND prescription_id IN ({marks})", (patient_id, *args))
    courses = {rx["prescription_id"]: rx for rx in _with_lines(db, rows, for_review=True)}
    history = []
    for row in reversed(page):
        i = row["prescription_id"]
        key, prior, other = partners.get(i, (None, None, None))
        history.append((courses[i], key, courses.get(prior), other))
    return total, history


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
    before = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                                    voiding=True, positions=True)
    positions = [line.pop("position") for line in before["lines"]]
    if superseded_by is not None:
        if not positive(superseded_by) or superseded_by == prescription_id:
            raise InvalidFields(["superseded_by"])
        other = prescription(db, superseded_by)
        if other["patient_id"] != before["patient_id"] or other["voided_at"] is not None:
            raise InvalidFields(["superseded_by"])
    now = time.time()
    db.execute("UPDATE pharmacy_prescriptions SET voided_at=?,voided_by=?,void_kind=?,void_note=?,superseded_by=?,"
               "version=version+1,updated_at=? WHERE prescription_id=? AND version=?",
               (now, actor, kind, note, superseded_by, now, prescription_id, expected_version))
    read_sources.set_prescription_active_tx(db, prescription_id, active=False, now=now)
    after = prescription(db, prescription_id, for_review=True)
    import pharmacy_dispensing_lifecycle as lifecycle

    lifecycle.prescription_changed_tx(db, after, actor=actor)
    audit(db, actor, "pharmacy.prescription.void", prescription_id, _audit_positions(before, positions),
          _audit_positions(after, positions))
    episodes.settle_prescription_entries(db, prescription_id, actor=actor)
    return after


def void(db, prescription_id, kind, note, *, superseded_by=None, expected_version, actor,
         expected_patient_id=None, expected_patient_version=None):
    """Void a mistaken or superseded prescription: it leaves every calculation but stays readable in the history."""
    with transaction(db):
        return void_tx(db, prescription_id, kind, note, superseded_by=superseded_by,
                       expected_version=expected_version, actor=actor,
                       expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version)


def _audit_positions(record, positions):
    """連番を確認した版と保存番号の分からない旧版を、監査用の写しで区別する。"""
    return dict(record, instruction_positions=positions)


def audit_retained_course(db, actor, action, before, *, reason=None, for_review=False, carryover_review=None):
    """For a metadata-only revision, preserve the same attachment keys in both audit snapshots."""
    key = before["prescription_id"]
    after = prescription(db, key, for_review=for_review, positions=True)
    positions = [line.pop("position") for line in after["lines"]]
    snapshot = _audit_positions(dict(after), positions)
    if reason is not None:
        snapshot["reason"] = reason
    if carryover_review:
        snapshot["carryover_review"] = carryover_review
    audit(db, actor, action, key, _audit_positions(before, positions), snapshot)
    return after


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
    now = time.time()
    read_sources.set_prescription_active_tx(db, prescription_id, active=True, now=now)
    db.execute("UPDATE pharmacy_prescriptions SET voided_at=NULL,voided_by=NULL,void_kind=NULL,void_note='',"
               "superseded_by=NULL,version=version+1,updated_at=? WHERE prescription_id=? AND version=?",
               (now, prescription_id, expected_version))
    after = audit_retained_course(db, actor, "pharmacy.prescription.restore", before, reason=note, for_review=True)
    episodes.settle_prescription_entries(db, prescription_id, actor=actor)
    return after


def restore(db, prescription_id, note, *, expected_version, actor,
            expected_patient_id=None, expected_patient_version=None):
    """Undo a void that was itself a mistake; the prescription counts again."""
    with transaction(db):
        return restore_tx(db, prescription_id, note, expected_version=expected_version, actor=actor,
                          expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version)


def preview_period_review(db, prescription_id, *, ctx, expected_version, expected_patient_id=None,
                          expected_patient_version=None, expected_allergies_digest=UNREVIEWED):
    """保存済みの版だけを対象に、期間の再確認が必要か薬剤師に返す。"""
    from pharmacy_carryover_registration import period_review

    pharmacy_staff.require_pharmacist(db, ctx.staff_id, ctx.registry)
    record = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                                    expected_allergies_digest=expected_allergies_digest)
    return period_review(db, record, ctx)


def confirm_periods_tx(db, prescription_id, *, expected_version, actor, registry,
                       expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED,
                       ctx=None, carryover_review_digest=None):
    """The checked period confirmation inside a caller's transaction; pharmacists only, office staff stop at drafts.

    The version is the one the pharmacist looked at, so periods edited since then are never confirmed unseen."""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    if type(expected_version) is not int:
        raise InvalidFields(["expected_version"])
    pharmacy_staff.require_pharmacist(db, actor, registry)
    before = _reviewed_prescription(db, prescription_id, expected_version, expected_patient_id, expected_patient_version,
                                    expected_allergies_digest=expected_allergies_digest)
    if any(line.get("unreadable_direction") for line in before["lines"]):
        raise directions.UnreadableDirection("invalid_direction")
    missing = [f"lines.{index}.started_on" for index, line in enumerate(before["lines"], 1) if not line["started_on"]]
    if missing:
        raise InvalidFields(missing)
    if before.get("medication_changes"):
        from pharmacy_medication_review import check_period_references
        check_period_references(db, before)
    from pharmacy_carryover_registration import recheck_periods
    if carryover_review_digest is not None and (ctx is None or ctx.staff_id != actor):
        raise InvalidFields(["carryover_review_digest"])
    review = recheck_periods(db, before, ctx, carryover_review_digest)
    now = time.time()
    db.execute("UPDATE pharmacy_prescriptions SET period_confirmed_by=?, period_confirmed_at=?, version=version+1, "
               "updated_at=? WHERE prescription_id=? AND version=?", (actor, now, now, prescription_id, expected_version))
    return audit_retained_course(db, actor, "pharmacy.prescription.confirm-periods", before,
                                 carryover_review=review)


def confirm_periods(db, prescription_id, *, expected_version, actor, registry,
                    expected_patient_id=None, expected_patient_version=None, expected_allergies_digest=UNREVIEWED,
                    ctx=None, carryover_review_digest=None):
    """Confirm the dosing periods of one prescription as checked by a pharmacist."""
    with transaction(db):
        return confirm_periods_tx(db, prescription_id, expected_version=expected_version, actor=actor, registry=registry,
                                  expected_patient_id=expected_patient_id, expected_patient_version=expected_patient_version,
                                  expected_allergies_digest=expected_allergies_digest, ctx=ctx,
                                  carryover_review_digest=carryover_review_digest)
