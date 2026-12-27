"""薬の言及と処方の候補。人が選んだ結果だけを既存の候補履歴に残す。"""
from __future__ import annotations

import sqlite3

import homecare_links
import homecare_registry
import homecare_suggestions as suggestions
import homecare_visits
from homecare_records import InvalidFields, get, record_id, unknown_fields
from homecare_store import Conflict, audit, transaction
from mcs_util import payload_hash, valid_hash
import patient_post_matching as matching
import pharmacy_directions
import pharmacy_expected
import pharmacy_prescriptions as prescriptions
from pharmacy_staff import require_pharmacist

_OUTCOMES = {"ledger": "台帳が正しい", "changed": "処方が変わった", "other": "別の人・過去の話"}
_MEDICINE = "pharmacy.medication_mention"


def _publication(ctx, patient, reader, **options):
    read = getattr(ctx.care_events, "patient_read", None)
    if read is None:
        return None
    try:
        return read(patient, reader, **options)
    except (OSError, sqlite3.Error):
        return None


def _course(db, patient):
    """Keep every source with an overlapping course. The most recent issue is the lower bound."""
    today = homecare_visits.site_today()
    headers = [dict(row) for row in prescriptions.history_headers(db, patient) if row["issued_on"] <= today]
    if not headers:
        return [], []
    day = headers[-1]["issued_on"]
    by_id = {h["prescription_id"]: h for h in headers}
    lines = []
    for row in db.execute(
            "SELECT l.prescription_id,l.position,l.drug_name AS name,l.dose,l.drug_code,l.code_system,l.route,"
            "l.line_kind,l.started_on,l.ended_on,l.days,l.direction,l.interval_days "
            "FROM pharmacy_prescription_lines l JOIN pharmacy_prescriptions p USING(prescription_id) "
            f"WHERE p.patient_id=? AND p.{prescriptions.EFFECTIVE} AND p.issued_on<=? "
            "ORDER BY p.issued_on DESC,l.prescription_id DESC,l.position", (patient, day)):
        line = dict(row)
        header = by_id[line["prescription_id"]]
        pharmacy_directions.read_line(line, allow_unreadable=True)
        period = pharmacy_expected.line_period(line, header["issued_on"])
        end = period["end"].isoformat() if period.get("end") else None
        if end and end < day:
            continue
        if header["issued_on"] < day and period["mark"] == "point":
            continue
        line.pop("direction")
        lines.append({**line, "start": period.get("start"), "end": end, "mark": period["mark"],
                      "institution": header["institution"], "issued_on": header["issued_on"],
                      "version": header["version"]})
    return headers, lines


def _decisions(db, patient):
    return {row["dedupe_key"]: row["decision_reason"] for row in db.execute(
        "SELECT dedupe_key,decision_reason FROM suggestions WHERE patient_id=? AND status='adopted' "
        "AND mechanism='pharmacy.matching' AND kind=?", (patient, _MEDICINE))}


def _medications(db, patient, ctx):
    headers, lines = _course(db, patient)
    if not headers:
        return {"state": "no_prescription", "items": []}
    latest = headers[-1]
    result = _publication(ctx, patient, matching.mentions, since_day=latest["issued_on"], lines=lines)
    if result is None:
        return {"state": "missing", "items": []}
    decisions = _decisions(db, patient)
    revision = payload_hash([headers, homecare_links.history_heads(db, patient_id=patient).get(patient)])
    for item in result["items"]:
        item["revision"] = revision
        item["key"] = payload_hash([patient, item])
        item["decision"] = decisions.get(item["key"])
    result["latest"] = latest
    return result


def _read(db, params, ctx):
    patient = record_id(params.get("patient"))
    get(db, "patient", patient)
    result = _medications(db, patient, ctx)
    if "key" in params:
        item = _selected(result, params["key"])
        return {"patient_id": patient, "key": item["key"], "original": _original(ctx, patient, item)}
    return {"patient_id": patient, **result}


def _original(ctx, patient, item):
    post = _publication(ctx, patient, matching.original, item=item)
    if post is None:
        raise Conflict("version_conflict")
    return post


def _selected(result, key):
    for item in result["items"]:
        if item["key"] == key:
            return item
    raise Conflict("version_conflict")


def _save_choice(db, patient, actor, kind, key, evidence, outcome, record):
    choice = suggestions.propose_tx(db, kind, patient, {}, evidence, key, mechanism="pharmacy.matching", actor=actor)
    if choice["reused"]:
        raise Conflict("version_conflict")
    ident = choice["record"]["suggestion_id"]
    suggestions.decide_tx(db, ident, "adopted", expected_version=1, actor=actor, reason=outcome, adopted_record=record)
    audit(db, actor, "pharmacy.matching.review", ident, None, {**record, "outcome": outcome})


def _review(db, body, op, ctx):
    if unknown_fields(body, ("actor", "patient_id", "key", "outcome")) or not valid_hash(body.get("key")):
        raise InvalidFields(["values"])
    patient, outcome = record_id(body.get("patient_id")), body.get("outcome")
    if not isinstance(outcome, str) or outcome not in _OUTCOMES:
        raise InvalidFields(["outcome"])
    with transaction(db):
        require_pharmacist(db, ctx.actor, ctx.registry)
        if ctx.staff_id is not None and ctx.actor != ctx.staff_id:
            raise ValueError("auth_required")
        result = _medications(db, patient, ctx)
        item = _selected(result, body["key"])
        basis = {key: item[key] for key in ("project_id", "post_id", "binding", "artifact", "revision", "reason")}
        basis["prescription_id"] = result["latest"]["prescription_id"]
        basis["version"] = result["latest"]["version"]
        record = {"patient_id": patient, "key": item["key"], "outcome": outcome}
        _save_choice(db, patient, ctx.actor, _MEDICINE, item["key"], basis, outcome, record)
        return {"record": record}


READS = {"matching": homecare_registry.read(_read, subject="patient")}
WRITES = {"matching.review": homecare_registry.write(_review, level="clinical_confirm")}
