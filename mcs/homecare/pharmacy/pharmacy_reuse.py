"""聞き取りの使い道を一件ずつ選び、現在の欄・宛先と保存結果を比較する。"""
import json

from mcs_util import payload_hash
from contextlib import nullcontext

import homecare_document_context as context
import homecare_documents as documents
import homecare_links as links
import homecare_profiles as profiles
import homecare_records as records
import pharmacy_hearings as hearings
import pharmacy_record_fields as fields
import pharmacy_visit_report as report
import pharmacy_wishes as wishes
from homecare_auth import require_level
from homecare_store import Conflict, read_snapshot
from homecare_visits import site_today
from pharmacy_hearing_evidence import RELATIONS, applicable, confirmed_ranges
from pharmacy_staff import PHARMACIST

_RECIPIENT = ("recipient_organization_id", "recipient_contact_id", "recipient_relation")
_PLAN = {"policy": "方針", "management": "管理の内容", "guidance": "指導の内容"}
_PROFILE = {"supplies": "必要物品・配慮", "pending": "確認待ちの内容", "request": "依頼内容"}
_RECORD = {k: fields.LABELS[k] for k in ("consultation", "support", "points", "guidance", "condition_change", "adherence")}


def decisions(db, patient, fact_ids):
    """One batch for the optional organizer. No draft, rejected text or destination values are exposed."""
    result = {key: [] for key in fact_ids}
    if result:
        for key, operation, state in db.execute(
                "SELECT fact_id,operation_id,status FROM pharmacy_hearing_uses WHERE patient_id=? AND fact_id IN "
                "(SELECT value FROM json_each(?)) ORDER BY use_id", (patient, json.dumps(list(result)))):
            result[key].append((operation, state))
    return result


def _actor(db, actor, patient, allowed):
    require_level("clinical_draft")
    links.require_patient_scope(db, patient, allowed)
    records.require_actor(db, actor)
    roles = records.qualifications(db, actor)
    if not roles:
        raise ValueError("not_qualified")
    return PHARMACIST in roles


def _documents(db, ctx, patient, visit, actor):
    for doc in db.execute(
            "SELECT d.*,o.name AS office,c.name AS contact FROM documents d "
            "JOIN organizations o ON o.organization_id=d.recipient_organization_id "
            "LEFT JOIN organization_contacts c ON c.contact_id=d.recipient_contact_id AND c.organization_id=o.organization_id "
            "WHERE d.patient_id=? AND d.visit_id=? AND d.kind=? AND d.status IN ('draft','correcting') "
            "AND d.binding_json IS NOT NULL ORDER BY d.document_id", (patient, visit, report.KIND)):
        if doc["recipient_relation"] not in RELATIONS:
            continue
        try:
            context.validate_request(db, ctx.registry.document_contract, documents.request_of(doc),
                                     actor=actor, allowed=ctx.allowed)
            if documents.binding_problems(db, ctx.registry, doc, actor=actor, allowed=ctx.allowed):
                continue
        except context.ContextError:
            continue
        yield doc


def _targets(db, ctx, fact, actor, clinical, purpose=None):
    patient, visit = fact["patient_id"], fact["visit_id"]
    uses = {p: wish for p in fact["purposes"] if (not purpose or p == purpose) and p != "organize"
            and (clinical or p not in (*RELATIONS.values(), "plan"))
            for wish in wishes.permissions(db, patient, p, [fact]).values()}
    whole = [[0, len(fact["quote"])]]

    def targets(p, key, version, labels, values, *, day=None, ranges=None, **extra):
        if p in uses and applicable(fact, day or fact["visit_date"]):
            for field, label in labels.items():
                yield dict(purpose=p, target_id=key, target_version=version, field=field, label=label,
                           value=values.get(field) or "", wish_id=uses[p], ranges=ranges or whole,
                           **{name: None for name in _RECIPIENT}, **extra)

    if "profile" in uses:
        yield from targets("profile", patient, records.get(db, "patient", patient)["version"], _PROFILE,
                           profiles.for_patient(db, patient), day=site_today())
    if "plan" in uses:
        for plan in db.execute("SELECT * FROM pharmacy_care_plans WHERE patient_id=? AND status='draft' ORDER BY plan_id",
                               (patient,)):
            yield from targets("plan", plan["plan_id"], plan["version"], _PLAN, dict(plan),
                               day=plan["valid_from"] or site_today(), valid_from=plan["valid_from"])
    yield from targets("carryover", visit, fact["current_visit_version"], {"body": "次回確認"}, {})
    for route in ("schedule", "dispensing"):
        if route in uses and applicable(fact, fact["visit_date"]):
            yield {"purpose": route, "link": True}
    if not uses.keys() & {"record", *RELATIONS.values()}:
        return
    record = db.execute("SELECT * FROM pharmacy_visit_records WHERE patient_id=? AND visit_id=?", (patient, visit)).fetchone()
    if not record or record["status"] == "draft":
        if fact["source_kind"] != "record":
            yield from targets("record", record["record_id"] if record else 0, record["version"] if record else 0,
                               _RECORD, dict(record) if record else {})
        return
    if not uses.keys() & set(RELATIONS.values()):
        return
    entry = db.execute("SELECT * FROM visits WHERE visit_id=? AND patient_id=?", (visit, patient)).fetchone()
    ranges = confirmed_ranges(db, fact, record)
    if not ranges or report.visit_problem(db, entry):
        return
    for doc in _documents(db, ctx, patient, visit, actor):
        p = RELATIONS[doc["recipient_relation"]]
        for item in targets(p, doc["document_id"], doc["version"], {"key_message": report.LABELS["key_message"]},
                            documents.draft_values(doc), ranges=ranges, office=doc["office"], contact=doc["contact"],
                            record_version=record["version"]):
            yield item | {k: doc[k] for k in _RECIPIENT}


def read(db, params, ctx):
    patient, visit = (records.record_id(params.get(k)) for k in ("patient", "visit"))
    session = ctx.actor_context or {}
    actor = session.get("staff_id")
    if session.get("auth_method") != "session" or type(actor) is not int:
        raise ValueError("auth_required")
    with nullcontext() if db.in_transaction else read_snapshot(db):
        clinical = _actor(db, actor, patient, ctx.allowed)
        ident = records.record_id(params.get("id"))
        entry = hearings._visit(db, patient, visit)
        fact = next((row for row in hearings.read(db, {"patient": patient, "id": ident}, ctx)["items"]
                     if row["visit_id"] == visit), None)
        if not fact:
            raise Conflict("version_conflict")
        targets = list(_targets(db, ctx, fact, actor, clinical))
        for target in targets:
            if not target.get("link"):
                target["token"] = _token(fact, actor, target)
        return {"patient_id": patient, "visit": entry, "fact_id": ident, "version": fact["version"], "targets": targets}


def _token(fact, actor, target):
    return payload_hash([fact["patient_id"], fact["visit_id"], fact["current_visit_version"], fact["fact_id"],
                         fact["version"], actor, target])
