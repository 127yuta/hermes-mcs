"""前回非交付で今回行のない薬を、同一の処方群と元行に対して照合し、薬剤師の操作だけを追記する。"""
from contextlib import nullcontext
import json
import sqlite3
import time

import homecare_links
from homecare_records import InvalidFields, calendar_date, record_id, text_field, unknown_fields
from homecare_store import Conflict, audit, read_snapshot
from mcs_util import payload_hash, positive, search_fold
import pharmacy_inquiries as inquiries
import pharmacy_sources as sources
from pharmacy_staff import require_pharmacist
import pharmacy_zero_dispense_evidence as evidence
import pharmacy_zero_dispense_followups as followups

_IDS = ("patient_id", "prescription_id", "prescription_version", *followups._SOURCE)
_FIELDS = (*_IDS, "revision", "action", "reason", "inquiry_id", "inquiry_version")
_INPUTS = ("prescriptions", "adjustments", "decisions", "confirmations", "inquiries")
_INCOMPLETE = (sqlite3.DatabaseError, KeyError, TypeError, ValueError, IndexError)


def inputs(db, patient, draft, *, allowed=None):
    """未保存案の比較用。対象の案は呼出元で加える。実版を要求する確認・照会の保存には使わない。"""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        patient = record_id(patient)
        homecare_links.require_patient_scope(db, patient, allowed)
        if draft.get("patient_id") != patient or not calendar_date(draft.get("issued_on")):
            raise InvalidFields(["patient_id", "issued_on"])
        try:
            source = sources.find(db, draft.get("institution") or "", draft.get("department") or "")
            data, _, _ = evidence.collect(db, patient, dict(draft, source_key=source), draft=True)
            return data
        except _INCOMPLETE:
            return dict.fromkeys(_INPUTS)


def _empty(status, prescription):
    return dict(status=status, current_id=prescription, issue_versions=[], candidates=[], confirmed=[],
                references=[], excluded=[], unresolved=[])


def _snapshot(db, patient, prescription, version):
    row = db.execute("""
        SELECT p.prescription_id,p.version,p.issued_on,p.institution,p.department,p.voided_at,
               coalesce(s.merged_into,p.source_id) AS source_key
        FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s USING(source_id)
        WHERE p.patient_id=? AND p.prescription_id=? AND p.void_kind IS NOT 'wrong_patient'""",
        (patient, prescription)).fetchone()
    if not row:
        raise ValueError("not_found")
    if row["voided_at"] is not None or version is not None and row["version"] != version:
        return _empty("expired", prescription), {}, {}
    try:
        current = dict(row)
        data, reviews, facts = evidence.collect(db, patient, current)
        courses = {r["prescription_id"]: r for r in data["prescriptions"] if "lines" in r}
        # 入口だけが異なる同一発行日の処方群には、共通の版照合値を使う。
        group = min(i for i, rx in courses.items() if rx["issued_on"] == current["issued_on"]
                    and rx["voided_at"] is None and followups._series(rx) == followups._series(current))
        result = followups.evaluate(patient, group, **data, for_display=True)
        if result["status"] != "ok":
            return _empty("failed", prescription), {}, {}
        result["current_id"] = prescription
        result.setdefault("confirmed", [])
        bases = {}
        for candidate in result["candidates"] + result["confirmed"]:
            key = followups._key(candidate)
            review = reviews.get(key)
            candidate["review"] = ({k: review[k] for k in ("review_id", "action", "reason", "created_by", "created_at")}
                                   if review else None)
            bases[key] = dict(candidate_revision=candidate["revision"], issue_versions=result["issue_versions"],
                              evidence=candidate["evidence"], actuals=[facts[e["adjustment_id"]] for e in candidate["evidence"]])
            candidate["revision"] = payload_hash([candidate["revision"], review and review["review_id"], candidate["inquiry"]])
        return result, bases, courses
    except _INCOMPLETE:
        return _empty("failed", prescription), {}, {}


def read(db, patient, prescription, *, version=None, allowed=None):
    """登録済みの対象だけを一括で読む。閲覧・引継ぎで確認済みにはしない。"""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        patient, prescription = record_id(patient), record_id(prescription)
        homecare_links.require_patient_scope(db, patient, allowed)
        return _snapshot(db, patient, prescription, None if version is None else record_id(version))[0]


def _link(db, values, item, courses, result):
    """送信時の処方と対象薬を両方確認する。行のない今回の別薬や名前だけが似た照会に結び付けない。"""
    ident, version = values.get("inquiry_id"), values.get("inquiry_version")
    if not positive(ident) or not positive(version):
        raise InvalidFields(["inquiry_id", "inquiry_version"])
    row = inquiries.for_review(db, values["patient_id"], {ident}).get(ident)
    if not row or row["version"] != version:
        raise Conflict("version_conflict")
    source = courses[item["source_prescription_id"]]
    target = row["prescription_id"]
    drug = search_fold(row["target_drug"])
    if (row["category"] != "residual" or row["status"] != "sent" or row["target_voided_at"] is not None
            or target not in {source["prescription_id"], *(i for i, _ in result["issue_versions"])}
            or row["sent_prescription_version"] != courses[target]["version"]
            or followups._series(courses[target]) != followups._series(source)
            or drug != search_fold(item["source_info"]["drug_name"])
            or sum(search_fold(line["drug_name"]) == drug for line in source["lines"]) != 1
            or sum(search_fold(c["source_info"]["drug_name"]) == drug for c in
                   result["candidates"] + result["confirmed"]) != 1):
        raise InvalidFields(["inquiry_id"])
    if db.execute("SELECT 1 FROM pharmacy_zero_dispense_reviews WHERE inquiry_id=?", (ident,)).fetchone():
        raise Conflict("version_conflict")
    return row


def save_tx(db, values, *, actor, registry, allowed=None):
    """APIの受付と同じ取引で全根拠を再取得し、対象の操作だけを監査付きで追記する。"""
    if not db.in_transaction:
        raise RuntimeError("zero-dispense review outside transaction")
    require_pharmacist(db, actor, registry)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = unknown_fields(values, _FIELDS)
    bad.extend(k for k in _IDS if not positive(values.get(k)))
    action = values.get("action")
    if action not in ("inquire", "confirm", "withdraw"):
        bad.append("action")
    if action != "inquire" and ("inquiry_id" in values or "inquiry_version" in values):
        bad.append("inquiry_id")
    reason = text_field(values, bad, "reason", 200, required=action != "inquire")
    if bad:
        raise InvalidFields(bad)
    patient = record_id(values["patient_id"])
    homecare_links.require_patient_scope(db, patient, allowed)
    result, bases, courses = _snapshot(db, patient, record_id(values["prescription_id"]), values["prescription_version"])
    key = followups._key(values)
    item = next((r for r in result["candidates"] + result["confirmed"] if followups._key(r) == key), None)
    if not item or item["revision"] != values.get("revision"):
        raise Conflict("version_conflict")
    inquiry = item["inquiry"]
    if action == "withdraw":
        if item["state"] == "pending":
            raise Conflict("bad_transition")
    elif action == "inquire":
        if item["state"] != "pending":
            raise Conflict("bad_transition")
        inquiry = _link(db, values, item, courses, result)
    elif item["state"] not in ("pending", "answered"):
        raise Conflict("bad_transition")

    record = {k: values[k] for k in _IDS}
    record.update(issued_on=result["display_context"]["issued_on"], revision=item["revision"],
                  action=action, reason=reason, inquiry_id=inquiry and inquiry["inquiry_id"],
                  inquiry_version=inquiry and inquiry["version"], basis_json=json.dumps(bases[key], ensure_ascii=False),
                  created_by=actor, created_at=time.time())
    record["review_id"] = db.execute("""
        INSERT INTO pharmacy_zero_dispense_reviews(
            patient_id,issued_on,prescription_id,prescription_version,source_prescription_id,
            source_prescription_version,source_position,action,reason,inquiry_id,inquiry_version,
            revision,basis_json,created_by,created_at)
        VALUES (:patient_id,:issued_on,:prescription_id,:prescription_version,:source_prescription_id,
                :source_prescription_version,:source_position,:action,:reason,:inquiry_id,:inquiry_version,
                :revision,:basis_json,:created_by,:created_at)""", record).lastrowid
    record["basis"] = json.loads(record.pop("basis_json"))
    audit(db, actor, "pharmacy.zero-dispense.review", record["review_id"], None, record)
    return record
