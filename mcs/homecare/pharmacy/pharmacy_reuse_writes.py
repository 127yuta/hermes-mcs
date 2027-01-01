"""選んだ一欄の通常保存と、本文を持たない結果の記録を一つの取引にする。"""
import re
import time
from typing import NamedTuple

import homecare_carryovers
import homecare_documents as documents
import homecare_profiles as profiles
import homecare_records as records
import pharmacy_care_plans as plans
import pharmacy_records_reports as reports
from homecare_store import Conflict, audit
from mcs_util import payload_hash
from pharmacy_hearing_evidence import HEARING, RELATIONS, digest
from pharmacy_record_fields import RECORD_FIELDS
from pharmacy_staff import require_pharmacist

_RECEIPT = ("operation_id", "patient_id", "visit_id", "visit_version", "fact_id", "fact_version", "purpose",
            "target_id", "target_version", "field", "recipient_organization_id", "recipient_contact_id",
            "recipient_relation", "start", "end", "status", "use_id", "created_at")


class AppendedText(NamedTuple):
    """保存先の欄全体と追記位置。元の発言で選んだ範囲とは別に扱う。"""

    value: str
    offset: int

    @property
    def inserted(self):
        return self.value[self.offset:]

    def saved_as(self, value):
        # 基本情報と次回確認は欄全体の前後の空白を除く。既存の文と区切りは変えない。
        if value != self.value and (value != self.value.strip() or not value.startswith(self.value[:self.offset])):
            raise Conflict("version_conflict")
        return AppendedText(value, self.offset)


def append_text(previous, inserted):
    prefix = previous + "\n" if previous else ""
    return AppendedText(prefix + inserted, len(prefix))


def receipt(row):
    return {k: row[k] for k in _RECEIPT}


def lookup(db, actor, patient, visit, ident, operation, clinical, *, body=None):
    if type(operation) is not str or not re.fullmatch("[a-zA-Z0-9_-]{16,80}", operation):
        raise records.InvalidFields(["operation_id"])
    prior = db.execute("SELECT * FROM pharmacy_hearing_uses WHERE operation_id=?", (operation,)).fetchone()
    if prior is None:
        return None
    if (prior["actor"] != actor or prior["patient_id"] != patient or prior["visit_id"] != visit
            or prior["fact_id"] != ident or not clinical and prior["purpose"] in (*RELATIONS.values(), "plan")
            or body is not None and prior["request_digest"] != payload_hash(body)):
        raise Conflict("version_conflict")
    return receipt(prior)


def _store(db, ctx, target, item, value):
    key, version, purpose = target["target_id"], target["target_version"], target["purpose"]
    patient, visit = item["patient_id"], item["visit_id"]
    params = {"actor": ctx.actor, "expected_version": version}
    values = {target["field"]: value}
    if purpose == "record":
        if not key:
            record = reports.create_tx(db, dict(values, patient_id=patient, visit_id=visit), actor=ctx.actor,
                                       expected_visit_version=item["visit_version"])
        else:
            current = db.execute("SELECT * FROM pharmacy_visit_records WHERE record_id=? AND patient_id=? AND visit_id=?",
                                 (key, patient, visit)).fetchone()
            fields = {field: current[field] for field in (*RECORD_FIELDS, "leftover_none")}
            record = reports.update_tx(db, key, fields | values, **params, expected_visit_version=item["visit_version"])
        return record["record_id"], record["version"], record[target["field"]]
    if purpose == "carryover":
        row = homecare_carryovers.add(db, visit, {"body": value, "expected_visit_version": item["visit_version"]},
                                      actor=ctx.actor)
        return row["carryover_id"], 1, row["body"]
    if purpose == "profile":
        row = records.update_tx(db, "patient", patient, {"profile": values}, **params, registry=ctx.registry)
        saved = profiles.for_patient(db, patient, registry=ctx.registry).get(target["field"], "")
    elif purpose == "plan":
        row = plans.update_tx(db, key, values, reviewed_fields=[target["field"]], **params)
        saved = row[target["field"]]
    elif purpose in RELATIONS.values():
        row = documents.save_draft_tx(db, ctx.registry, key, values, **params, allowed=ctx.allowed)
        saved = row["values"][target["field"]]
    else:
        raise records.InvalidFields(["purpose"])
    return key, row["version"], saved


def apply(db, ctx, body, fact, target):
    start, end = body.get("start"), body.get("end")
    addition, decision = body.get("addition", ""), body.get("decision")
    if (type(start) is not int or type(end) is not int or not any(a <= start < end <= b for a, b in target["ranges"])
            or not fact["quote"][start:end].strip() or type(addition) is not str or len(addition) > 500
            or decision not in ("saved", "rejected") or (decision == "rejected" and addition)):
        raise records.InvalidFields(["start", "end", "decision", "addition"])
    if target["purpose"] in (*RELATIONS.values(), "plan"):
        require_pharmacist(db, ctx.actor, ctx.registry)
    item = {k: target[k] for k in ("purpose", "field", "wish_id", "target_id", "target_version", "recipient_organization_id",
                                     "recipient_contact_id", "recipient_relation")}
    item.update(patient_id=fact["patient_id"], visit_id=fact["visit_id"], visit_version=fact["current_visit_version"],
                fact_id=fact["fact_id"], fact_version=fact["version"], actor=ctx.actor, operation_id=body["operation_id"],
                request_digest=payload_hash(body), start=start, end=end, status=decision, created_at=time.time())
    inserted = "\n".join(filter(None, (fact["quote"][start:end], addition.strip())))
    text = append_text(target["value"], inserted)
    if decision == "saved":
        if item["purpose"] in RELATIONS.values():
            import pharmacy_transcript_sources as transcript_sources
            if not transcript_sources.report_excerpt_allowed(db, fact, start, end, inserted=inserted):
                raise ValueError("copy_not_allowed")
        item["target_id"], item["target_version"], saved = _store(db, ctx, target, item, text.value)
        text = text.saved_as(saved)
    item.update(offset=text.offset, length=len(text.inserted), inserted_digest=digest(text.inserted), field_digest=digest(text.value))
    key = db.execute(f"INSERT INTO pharmacy_hearing_uses ({','.join(item)}) VALUES ({','.join('?' for _ in item)})",
                     tuple(item.values())).lastrowid
    if decision == "saved" and item["purpose"] in RELATIONS.values():
        documents.pin_manual_tx(db, ctx.registry, item["target_id"], item["field"], HEARING, key,
                                actor=ctx.actor, allowed=ctx.allowed)
    item["use_id"] = key
    audit(db, ctx.actor, "pharmacy.hearing.use", key, None, receipt(item))
    return receipt(item)
