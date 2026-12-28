"""聞き取りの使い道を一件ずつ選び、現在の欄・宛先と保存結果を比較する。"""
import json
from contextlib import nullcontext

import homecare_document_context as context
import homecare_documents as documents
import homecare_links as links
import homecare_profiles as profiles
import homecare_records as records
import pharmacy_hearing_spans as spans
import pharmacy_hearings as hearings
import pharmacy_record_fields as fields
import pharmacy_reuse_writes as writes
import pharmacy_reuse_impacts as impacts
import pharmacy_visit_report as report
import pharmacy_wishes as wishes
from homecare_auth import require_level
from homecare_store import Conflict, read_snapshot, transaction
from homecare_visits import site_today
from mcs_util import payload_hash
from pharmacy_hearing_evidence import RELATIONS, applicable, confirmed_ranges, permitted_ranges
from pharmacy_staff import PHARMACIST

_RECIPIENT = ("recipient_organization_id", "recipient_contact_id", "recipient_relation")
_PLAN = {"policy": "方針", "management": "管理の内容", "guidance": "指導の内容"}
_PROFILE = {"supplies": "必要物品・配慮", "pending": "確認待ちの内容", "request": "依頼内容"}
_RECORD = {k: fields.LABELS[k] for k in ("consultation", "support", "points", "guidance", "condition_change", "adherence")}
_REPORT = {"key_message": report.LABELS["key_message"]}
_HISTORY_FIELDS = {
    "record": _RECORD, "profile": _PROFILE, "plan": _PLAN, "carryover": {"body": "本文"},
    **{purpose: _REPORT for purpose in RELATIONS.values()},
}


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
    portions = {}
    uses = {p: wish for p in fact["purposes"] if (not purpose or p == purpose) and p != "organize"
            and (clinical or p not in (*RELATIONS.values(), "plan"))
            for wish in wishes.permissions(db, patient, p, [fact], portions=portions).values()}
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
    # A carryover has no booked destination. Its window starts at the source visit and remains open.
    first_day = max(fact["visit_date"], fact["starts_on"] or fact["visit_date"])
    label = "次回確認"
    period = ""
    if first_day > fact["visit_date"]:
        period = f"{first_day}から{fact['ends_on'] + 'まで' if fact['ends_on'] else ''}適用"
        label += f"（{period}）"
    yield from targets("carryover", visit, fact["current_visit_version"], {"body": label}, {"body": period}, day=first_day)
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
    if fact["source_kind"] == "transcript":
        # Raw transcript facts must never flow directly to external reports through pharmacy_reuse;
        # external sharing requires confirmed-record manual reselection (VA39/VA45).
        return
    entry = db.execute("SELECT * FROM visits WHERE visit_id=? AND patient_id=?", (visit, patient)).fetchone()
    ranges = confirmed_ranges(db, fact, record)
    if not ranges or report.visit_problem(db, entry):
        return
    for doc in _documents(db, ctx, patient, visit, actor):
        p = RELATIONS[doc["recipient_relation"]]
        permitted = permitted_ranges(ranges, portions, p, fact["fact_id"])
        if not permitted:
            continue
        for item in targets(p, doc["document_id"], doc["version"], _REPORT,
                            documents.draft_values(doc), ranges=permitted, office=doc["office"], contact=doc["contact"],
                            record_version=record["version"]):
            yield item | {k: doc[k] for k in _RECIPIENT}


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    session = ctx.actor_context or {}
    actor = session.get("staff_id")
    if (session.get("auth_method") != "session" or type(actor) is not int
            or "actor" in params and records.record_id(params["actor"]) != actor):
        raise ValueError("auth_required")
    with nullcontext() if db.in_transaction else read_snapshot(db):
        clinical = _actor(db, actor, patient, ctx.allowed)
        if params.get("impact") == "1":
            if not clinical:
                raise ValueError("not_qualified")
            return impacts.read(db, patient, params, ctx)
        visit = records.record_id(params.get("visit"))
        ident = records.record_id(params.get("id"))
        entry = hearings._visit(db, patient, visit)
        links.require_row_patient_scope(db, "pharmacy_hearing_facts", "fact_id", ident, ctx.allowed)
        if "operation_id" in params:
            record = writes.lookup(db, actor, patient, visit, ident, params["operation_id"], clinical)
            result = {"patient_id": patient, "visit": entry, "fact_id": ident, "record": record,
                      "status": record["status"] if record else "unknown"}
            # lookup rejects another actor's receipt and restricted destinations. Only a missing
            # receipt reaches this check, including for staff allowed to edit internal drafts.
            if record is None and "version" in params and "actor" in params:
                requested = records.record_id(params["version"])
                # The receipt and visit are from one snapshot. After the visit advances, write() can no
                # longer accept a delayed request for the old version. Absence alone proves nothing.
                if requested < entry["version"]:
                    require_level("clinical_confirm")
                    fact = _fact(db, patient, visit, ident, actor_context=ctx.actor_context, allowed=ctx.allowed)
                    result.update(status="not_applied", operation_id=params["operation_id"],
                                  requested_version=requested, version=fact["version"])
            return result
        fact = _fact(db, patient, visit, ident, actor_context=ctx.actor_context, allowed=ctx.allowed)
        history = [{k: v for k, v in writes.receipt(r).items() if k != "operation_id"} for r in db.execute(
            "SELECT * FROM pharmacy_hearing_uses WHERE patient_id=? AND fact_id=? AND visit_id=? ORDER BY use_id DESC",
            (patient, ident, visit)) if clinical or r["purpose"] not in (*RELATIONS.values(), "plan")]
        removed = removed_uses(db, history)
        for row in history:
            row["label"] = _HISTORY_FIELDS.get(row["purpose"], {}).get(row["field"])
            if row["use_id"] in removed:
                row["removed"] = True
        targets = list(_targets(db, ctx, fact, actor, clinical))
        for target in targets:
            if not target.get("link"):
                target["token"] = _token(fact, actor, target)
        return {"patient_id": patient, "visit": entry, "fact_id": ident, "version": fact["version"],
                "targets": targets, "history": history}


def _token(fact, actor, target):
    return payload_hash([fact["patient_id"], fact["visit_id"], fact["current_visit_version"], fact["fact_id"],
                         fact["version"], fact["link_generation"], actor, target])


def write(db, body, op, ctx):
    """An operation key covers exactly one source range and destination, including the actor's addition."""
    if (type(ctx.staff_id) is not int or ctx.staff_id != ctx.actor or type(body.get("actor")) is not int
            or body["actor"] != ctx.actor):
        raise ValueError("actor_required")
    require_level("clinical_confirm")
    if records.unknown_fields(body, ("patient", "visit", "id", "actor", "expected_version", "expected_visit_version",
                                     "target", "operation_id", "start", "end", "addition", "decision")):
        raise records.InvalidFields(["values"])
    patient, visit, ident = (records.record_id(body.get(k)) for k in ("patient", "visit", "id"))
    if (type(body.get("start")) is not int or type(body.get("end")) is not int
            or not 0 <= body["start"] < body["end"] <= 1000000 or type(body.get("target")) is not str):
        raise records.InvalidFields(["start", "end", "target"])
    with transaction(db):
        clinical = _actor(db, ctx.actor, patient, ctx.allowed)
        entry = hearings._visit(db, patient, visit)
        previous = writes.lookup(db, ctx.actor, patient, visit, ident, body.get("operation_id"), clinical, body=body)
        if previous:
            return {"record": previous}
        records.require_same_version(entry, body.get("expected_visit_version"))
        fact = _fact(db, patient, visit, ident, actor_context=ctx.actor_context, allowed=ctx.allowed)
        records.require_same_version(fact, body.get("expected_version"))
        for target in _targets(db, ctx, fact, ctx.actor, clinical):
            if target.get("link") or _token(fact, ctx.actor, target) != body.get("target"):
                continue
            if already_saved(db, patient, ident, target, body):
                raise Conflict("version_conflict")
            return {"record": writes.apply(db, ctx, body, fact, target)}
        raise Conflict("version_conflict")


def removed_uses(db, rows):
    record = [u for u in rows if u["purpose"] == "record" and u["status"] == "saved"]
    docs = [u for u in rows if u["purpose"] in RELATIONS.values() and u["status"] == "saved"]
    return {u["use_id"] for u in spans.current(db, record) + spans.current(db, docs, document=True) if u.get("removed")}


def already_saved(db, patient, ident, target, body):
    # A second tab can choose a new key. Never append the same range twice to the same field.
    uses = db.execute(
        "SELECT * FROM pharmacy_hearing_uses WHERE patient_id=? AND fact_id=? AND purpose=? AND field=? AND start=? "
        "AND end=? AND status='saved' AND (purpose='carryover' OR target_id=?)",
        (patient, ident, target["purpose"], target["field"], body.get("start"), body.get("end"), target["target_id"])
    ).fetchall()
    return len(uses) != len(removed_uses(db, uses))


def _fact(db, patient, visit, ident, *, actor_context=None, allowed=None):
    row = hearings.live_fact(db, patient, ident)
    if row["visit_id"] != visit:
        raise Conflict("version_conflict")
    if row["source_kind"] == "transcript":
        import pharmacy_transcript_sources as transcript_sources
        if not transcript_sources.hearing_fact_reusable(
            db, row, actor_context=actor_context, allowed=allowed,
        ):
            raise ValueError("copy_not_allowed")
    row["link_generation"] = links.history_heads(db, patient_id=patient).get(patient)
    return row


def document_reasons(db, patient, document_ids, *, history=False, allowed=None):
    """Scoped document-only comparison shared with prescription reviews."""
    return impacts.document_reasons(db, patient, document_ids, history=history, allowed=allowed)
