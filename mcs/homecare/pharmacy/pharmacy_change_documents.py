"""処方と明示的に結ばれた報告書の欄、確定版、宛先ごとの提供履歴をまとめて照合する。"""
from __future__ import annotations

from dataclasses import replace
import json

import homecare_document_context as context
import homecare_document_delivery as delivery
import homecare_documents as documents
import pharmacy_chart_copy
import pharmacy_report_delivery
import pharmacy_report_status
import pharmacy_visit_report as reports
from homecare_store import Conflict

_RECIPIENT = ("recipient_organization_id", "recipient_contact_id", "recipient_relation")
_TARGET = ("patient_id", "document_id", "version", "confirmed_version", *_RECIPIENT)


def editions(db, allowed, document_ids, history):
    """Resolve the patient before reading bindings. A correction has a draft and a separate delivered edition."""
    where, args = ["d.kind=?", "d.status!='discarded'"], [reports.KIND]
    for column, ids in (("patient_id", allowed), ("document_id", document_ids)):
        if ids is not None:
            if not ids:
                return
            where.append(f"d.{column} IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(sorted(ids)))
    scope = " AND ".join(where)
    columns = ("d.document_id,d.version,d.patient_id,d.visit_id,d.period_start,d.period_end,d.kind,d.recipient_organization_id,"
               "d.recipient_contact_id,d.recipient_relation,d.status,d.confirmed_version AS latest")
    drafts = db.execute(
        f"SELECT {columns},d.schema_version,d.binding_json,d.draft_json,d.updated_at AS at,d.document_id AS id,"
        "NULL AS confirmed_version,NULL AS provided_on,NULL AS provision_days,NULL AS provision_events,"
        "o.name AS office,c.name AS contact "
        "FROM documents d LEFT JOIN organizations o ON o.organization_id=d.recipient_organization_id "
        "LEFT JOIN organization_contacts c ON c.contact_id=d.recipient_contact_id AND c.organization_id=o.organization_id "
        f"WHERE {scope} AND d.status IN ('draft','correcting') ORDER BY d.document_id", args)
    for row in drafts:
        yield _with_provision_date_state(db, row)
    latest = "" if history else " AND d.status='confirmed' AND v.confirmed_version=d.confirmed_version"
    confirmed = db.execute(
        f"SELECT {columns},v.schema_version,v.binding_json,v.confirmed_at AS at,v.version_id AS id,v.confirmed_version,"
        "v.values_json,v.header_json,v.digest,v.reason,"
        "(SELECT MIN(p.provided_on) FROM document_provisions p WHERE p.document_id=d.document_id "
        "AND p.confirmed_version=v.confirmed_version AND p.reverses IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM document_provisions r WHERE r.reverses=p.provision_id)) AS provided_on, "
        "(SELECT json_group_array(p.provided_on) FROM document_provisions p WHERE p.document_id=d.document_id "
        "AND p.confirmed_version=v.confirmed_version AND p.reverses IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM document_provisions r WHERE r.reverses=p.provision_id)) AS provision_days, "
        f"{delivery.PROVISION_EVENTS.format(document='d.document_id', edition='v.confirmed_version')} "
        f"FROM documents d JOIN document_versions v USING(document_id) WHERE {scope}{latest} ORDER BY v.version_id", args)
    for row in confirmed:
        yield _with_provision_date_state(db, row)


def verified_binding(row):
    """同じ患者・訪問・宛先で固定された根拠を読み、別の用途へ移された場合は拒む。"""
    session, evidence = documents.load_binding(row["binding_json"])
    request = documents.request_of(row)
    if any(getattr(session, field) != getattr(request, field)
           for field in ("patient_id", "kind", "version", "visit_id", "period", "recipient")):
        raise context.ContextError("invalid_binding")
    return session, evidence


def _bindings(db, allowed, document_ids, history, key, gaps):
    for row in editions(db, allowed, document_ids, history):
        try:
            session, evidence = verified_binding(row)
            if row["confirmed_version"]:
                documents.verified_values(row)
        except context.ContextError:
            gaps.add("document")
            continue
        if not evidence or not any(refs for refs in evidence.values()):
            gaps.add("document")
            continue
        for pin in session.pins:
            if pin.source != reports.PRESCRIPTION.code or (key is not None and key != pin.row_id):
                continue
            fields = [field for field, refs in evidence.items() if [pin.source, pin.row_id] in refs]
            if fields:
                yield row, pin, fields


def _with_provision_date_state(db, row):
    """提供日の事実を残したまま、有効な証拠になる日付だけを provided_on に残す。"""
    item = dict(row)
    raw = item["recorded_provided_on"] if "recorded_provided_on" in item else item["provided_on"]
    target = pharmacy_report_delivery.document_target_date(db, item) if item["confirmed_version"] and raw else None
    days = []
    if isinstance(item.get("provision_days"), str):
        try:
            parsed = json.loads(item["provision_days"])
            days = [day for day in parsed if isinstance(day, str)] if isinstance(parsed, list) else []
        except ValueError:
            days = []
    valid = sorted(day for day in days
                   if pharmacy_report_delivery.state(target, day) == pharmacy_report_delivery.VALID)
    state = pharmacy_report_delivery.VALID if valid else pharmacy_report_delivery.state(target, raw)
    return {**item, "recorded_provided_on": raw, "provision_target_date": target,
            "provided_date_state": state, "provided_on": valid[0] if valid else None}


def _compare(db, allowed, *, document_ids=None, history=False, key=None, gaps=None):
    bound = list(_bindings(db, allowed, document_ids, history, key, gaps if gaps is not None else set()))
    if not bound:
        return
    ids = {pin.row_id for _, pin, _ in bound}
    owners = {row["patient_id"] for row, _, _ in bound}
    versions = {r[0]: (r[1], r[2]) for r in db.execute(
        "SELECT prescription_id,patient_id,version FROM pharmacy_prescriptions "
        "WHERE patient_id IN (SELECT value FROM json_each(?)) AND prescription_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(owners)), json.dumps(sorted(ids))))}
    # A report pins the content, not the prescription edition. The reader's fixed 1 is never an edition number.
    contents = reports.prescription_contents(db, versions)
    source = replace(reports.PRESCRIPTION, read=lambda _db, ident: contents.get(ident))
    seen = {}
    for row, pin, fields in bound:
        patient, version = versions.get(pin.row_id, (None, None))
        if patient != row["patient_id"]:
            if gaps is not None:
                gaps.add("document")
            continue
        check = (pin.row_id, pin.version, pin.status)
        if check not in seen:
            seen[check] = context.revalidate_pin(db, source, pin)
        yield row, fields, seen[check], pin.row_id, version


def _reasons(db, allowed, document_ids=None, *, history=False, gaps=None):
    for row, fields, state, key, version in _compare(db, allowed, document_ids=document_ids, history=history, gaps=gaps):
        if state == context.PIN_CORRECTED:
            for field in fields:
                yield {k: row[k] for k in (*_TARGET, "provided_on", "recorded_provided_on", "provision_target_date",
                                        "provided_date_state", "provision_events", "visit_id")} | {
                    "field": field, "prescription_id": key, "prescription_version": None,
                    "current_version": version, "reason": "処方の内容が変わりました"}


def document_reasons(db, patient, document_ids, *, history=False):
    """文書の版・欄・宛先ごとに、見直しが必要な処方の理由を返す。旧版は明示指定時のみ。"""
    return list(_reasons(db, {patient}, document_ids, history=history))


def stale_documents(db, allowed, *, gaps=None):
    """G1の許可済み患者集合に対し、最新の下書きまたは確定版の処方根拠を一括で照合する。"""
    return list(_reasons(db, allowed, gaps=gaps))


def _outputs(db, patient, ids):
    return {(row[0], row[1]): row[2] for row in db.execute(
        "SELECT json_extract(scope_json,'$.document_id'),json_extract(scope_json,'$.confirmed_version'),max(at) "
        "FROM output_events WHERE report='document' AND CASE WHEN json_valid(scope_json) THEN "
        "json_extract(scope_json,'$.patient_id')=? AND json_extract(scope_json,'$.kind')=? "
        "AND json_extract(scope_json,'$.document_id') IN (SELECT value FROM json_each(?)) "
        "AND json_type(scope_json,'$.confirmed_version')='integer' END GROUP BY 1,2",
        (patient, reports.KIND, json.dumps(sorted(ids))))}


def impacts(db, patient, key, gaps):
    """履歴も含め、提供版ごとに1行。本文と当時の見出しは詳細で正本から取得する。"""
    found = list(_compare(db, {patient}, key=key, history=True, gaps=gaps))
    if not found:
        return
    outputs = _outputs(db, patient, {row["document_id"] for row, *_ in found})
    for row, fields, state, _, _ in found:
        number = row["confirmed_version"]
        output = outputs.get((row["document_id"], number))
        status, message = pharmacy_report_status.state({
            "status": "confirmed" if number else row["status"], "report_id": None, "confirmed_version": number,
            "provided_on": row["provided_on"], "recorded_provided_on": row["recorded_provided_on"],
            "provision_target_date": row["provision_target_date"], "provided_date_state": row["provided_date_state"],
            "output_version": number if output else None})
        if number:
            recipient = json.loads(row["header_json"]).get("recipient") or {}
            office, contact = recipient.get("organization"), recipient.get("contact")
        else:
            office, contact = row["office"], row["contact"]
        group, reason = {context.PIN_CORRECTED: ("review", "changed"), context.PIN_UNCHANGED: ("history", "same")
                         }.get(state, ("unknown", "missing"))
        yield {k: row[k] for k in (*_TARGET, "id", "at", "provided_on", "recorded_provided_on", "provision_target_date",
                                 "provided_date_state", "latest")} | {
            "kind": "document" if number else "draft", "fields": {field: reports.LABELS.get(field, field) for field in fields},
            "recipient": "　".join(filter(None, [office, contact])), "output_at": output, "status": status, "message": message,
            "saved_version": None, "group": group, "reasons": [reason]}


def combine(rows, reasons):
    """同じ文書版・宛先の聞き取りの訂正を欄ごとに束ねる。他の欄の理由は混ぜない。"""
    by_edition = {tuple(r[k] for k in _TARGET): r for r in rows}
    for reason in reasons:
        row = by_edition.get(tuple(reason[k] for k in _TARGET))
        if not row:
            continue
        field = reason["field"]
        fields = row.setdefault("hearing_fields", {})
        messages = fields.setdefault(field, [])
        if reason["reason"] not in messages:
            messages.append(reason["reason"])
        if row["group"] == "history":
            row["group"] = "review"


def detail(db, row, ctx):
    """確定版の内容、提供の打ち消し、明示された訪問記録の転記状態だけを返す。"""
    key, number = row["document_id"], row["confirmed_version"]
    record = (documents.version(db, ctx.registry, key, number, allowed=ctx.allowed) if number else
              documents.get(db, ctx.registry, key, allowed=ctx.allowed))
    if record["patient_id"] != row["patient_id"] or record["version"] != row["version"]:
        raise Conflict("version_conflict")
    result = {"document": record, "provisions": [], "charts": []}
    if number:
        result["provisions"] = [p for p in delivery.provisions(db, key, allowed=ctx.allowed, registry=ctx.registry)
                                if p["confirmed_version"] == number]
    links = {ident for refs in (record.get("evidence") or {}).values() for code, ident in refs
             if code == reports.VISIT_RECORD.code}
    for ident in sorted(links):
        if db.execute("SELECT 1 FROM pharmacy_visit_records WHERE patient_id=? AND record_id=? AND visit_id=?",
                      (record["patient_id"], ident, record["visit_id"])).fetchone():
            chart = pharmacy_chart_copy.state(db, ident)
            result["charts"].append({k: chart[k] for k in ("record_id", "version", "status", "changed", "mark")})
    return result
