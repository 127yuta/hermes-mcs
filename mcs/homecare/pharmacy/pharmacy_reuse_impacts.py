"""採った原文の版と範囲から、実際に残した欄と宛先別の版だけをたどる。"""
import json
from collections import defaultdict

import homecare_document_context as context
import homecare_documents as documents
import homecare_profiles as profiles
import homecare_records as records
import pharmacy_change_documents as changes
import pharmacy_hearing_evidence as evidence_checks
import pharmacy_hearing_spans as spans
import pharmacy_hearings as hearings
import pharmacy_plan_hearings as plan_hearings
import pharmacy_report_delivery
import pharmacy_state_review as state
import pharmacy_visit_report as reports
import pharmacy_wishes as wishes
from homecare_store import Conflict
from pharmacy_hearing_evidence import HEARING, RELATIONS, adopted, digest
from pharmacy_record_fields import LABELS

_RECIPIENT = ("recipient_organization_id", "recipient_contact_id", "recipient_relation")
_TARGET = ("document_id", "version", "confirmed_version", "field", *_RECIPIENT)
_FIELDS = {"key_message": "一番伝えたいこと", "body": "次回確認", "policy": "方針", "management": "管理の内容",
           "supplies": "必要物品・配慮", "pending": "確認待ちの内容", "request": "依頼内容"}


def _uses(db, patient, *, visit=None, ids=None):
    clause, args = "", [patient]
    if visit is not None:
        clause = " AND u.visit_id=?"
        args.append(visit)
    if ids is not None:
        clause += " AND u.purpose IN ('doctor','care_manager') AND u.target_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(sorted(ids)))
    return {r["use_id"]: dict(r) for r in db.execute(
        "SELECT u.*,f.source_kind,f.source_id,f.source_version,f.field AS source_field,f.start AS origin,f.visit_date,"
        "n.withdrawn AS cancelled,n.fact_id AS successor FROM pharmacy_hearing_uses u "
        "JOIN pharmacy_hearing_facts f ON f.fact_id=u.fact_id AND f.patient_id=u.patient_id AND f.visit_id=u.visit_id "
        "LEFT JOIN pharmacy_hearing_facts n ON n.supersedes=f.fact_id WHERE u.patient_id=? AND u.status='saved'"
        + clause + " ORDER BY u.use_id", args)}


def _source(use):
    return {k: use[k] for k in ("fact_id", "fact_version", "source_kind", "source_id", "source_version", "use_id",
                                 "target_version", "visit_id", "visit_date")} | {
        "start": use["origin"] + use["start"], "end": use["origin"] + use["end"], "field": use["source_field"]}


def _reason(use):
    if use["cancelled"]:
        return "発言が撤回されました"
    if use["successor"]:
        return "発言の内容か使い道が訂正されました"
    return "元の記録の版、引用範囲、利用許可を再確認してください"


def _record_keys(db, patient, visit=None):
    # A fact may have been registered after a report was delivered. Keep withdrawn entries too.
    return {r[0]: r[1] for r in db.execute(
        "SELECT DISTINCT r.record_id,r.visit_id FROM pharmacy_hearing_facts f "
        "JOIN pharmacy_visit_records r ON r.patient_id=f.patient_id AND r.visit_id=f.visit_id "
        "WHERE f.patient_id=? AND (f.source_kind='memo' OR (f.source_kind='record' AND f.source_id=r.record_id))"
        + (" AND r.visit_id=?" if visit else ""),
        (patient, visit) if visit else (patient,))}


def _automatic(db, key, values, target, cache, source_version=None):
    relation = target["recipient_relation"]
    facts = evidence_checks.disclosure_impacts(db, key, target["patient_id"], relation, values,
                                               cache=cache, source_version=source_version)
    for fact in facts:
        reason = ""
        if fact["uncertain"]:
            reason = "元の発言の範囲を特定できません。訪問記録と報告書を照合してください。"
        elif fact["restricted"]:
            reason = "この宛先への共有許可を確認できません。"
        source = {k: fact[k] for k in ("fact_id", "fact_version", "source_kind", "source_id", "source_version",
                                      "visit_id", "visit_date", "start", "end", "restricted", "uncertain")}
        yield dict(target, automatic=True, purpose=RELATIONS[relation], field=fact["field"],
                   edited=False, reason=reason), dict(source, field=fact["source_field"])


def _legacy(db, patient, keys, cache):
    for row in db.execute(
            "SELECT * FROM pharmacy_reports WHERE patient_id=? AND record_id IN "
            "(SELECT value FROM json_each(?)) ORDER BY report_id", (patient, json.dumps(sorted(keys)))):
        raw = row["provided_on"]
        target_date = pharmacy_report_delivery.legacy_target_date(db, row)
        date_state = pharmacy_report_delivery.state(target_date, raw)
        target = {k: row[k] for k in ("patient_id", "report_id", "version", "status", "provided_on", "recipient")}
        target.update(target_id=row["report_id"], recipient_relation=row["recipient_kind"],
                      recorded_provided_on=raw, provision_target_date=target_date, provided_date_state=date_state,
                      provided_on=raw if date_state == pharmacy_report_delivery.VALID else None)
        yield from _automatic(db, row["record_id"], json.loads(row["snapshot_json"]), target, cache)


def _documents(db, patient, ids, uses, *, history, allowed=None, keys=None, cache=None, selected=None):
    """Match the actual receipt in each edition, never infer its use from a later document version."""
    if not ids:
        return
    if keys is None:
        keys = _record_keys(db, patient)
    if not uses and not keys:
        return
    if cache is None:
        cache = {}
    reader = HEARING.batch(db, patient, uses.values(), allowed=allowed)
    states = {}
    for row in changes.editions(db, {patient}, ids, history):
        if not row["binding_json"] or (selected is not None and row["confirmed_version"] != selected["confirmed_version"]):
            continue
        session, evidence = changes.verified_binding(row)
        pins = {p.row_id: p for p in session.pins if p.source == HEARING.code and p.row_id in uses}
        records_used = [p for p in session.pins if p.source == reports.VISIT_RECORD.code
                        and p.row_id in keys and keys[p.row_id] == row["visit_id"]]
        if not pins and not records_used:
            continue
        if row["confirmed_version"]:
            values = documents.verified_values(row)
            recipient = json.loads(row["header_json"]).get("recipient") or {}
            office, contact = recipient.get("organization"), recipient.get("contact")
        else:
            values = documents.draft_values(row)
            office, contact = row["office"], row["contact"]
        target = {k: row[k] for k in ("patient_id", "document_id", "version", "confirmed_version",
                                      "provided_on", "provision_events", *_RECIPIENT)}
        target.update(recipient="　".join(filter(None, (office, contact))), target_id=row["document_id"], latest=row["latest"])
        for pin in records_used:
            yield from _automatic(db, pin.row_id, values, target, cache, pin.version)
        for key, pin in pins.items():
            use = uses[key]
            if (use["target_id"] != row["document_id"] or use["visit_id"] != row["visit_id"]
                    or any(use[k] != row[k] for k in _RECIPIENT)
                    or [pin.source, key] not in evidence.get(use["field"], ())):
                raise context.ContextError("invalid_binding")
            signature = (key, pin.version, pin.status)
            if signature not in states:
                states[signature] = context.revalidate_pin(db, reader, pin, allowed=allowed)
            value = values.get(use["field"]) or ""
            item = dict(target, field=use["field"], purpose=use["purpose"], target_version=use["target_version"],
                        value=value, edited=digest(value) != use["field_digest"],
                        reason="" if states[signature] == context.PIN_UNCHANGED else _reason(use))
            yield item, use


def document_reasons(db, patient, document_ids, *, history=False, allowed=None):
    """K2 receives identifiers and causes only. It never sees the text of the hearing or the destination."""
    ids = set(document_ids)
    uses = _uses(db, patient, ids=ids) if ids else {}
    return [{k: item[k] for k in (*_TARGET, "patient_id", "provided_on", "reason")} |
            {"fact_id": use["fact_id"], "fact_version": use["fact_version"]}
            for item, use in _documents(db, patient, ids, uses, history=history, allowed=allowed) if item["reason"]]


def _premises(db, patient, ctx, uses):
    result = defaultdict(list)
    if any(use["source_kind"] == "observation" for use in uses.values()):
        for check in state.summary(db, patient, ctx)["reviews"]:
            for source in check["sources"]:
                if source["kind"] == "observation":
                    result[source["source_id"], source["revision"]].append(check["reason"])
    return result


def _internal(db, patient, visit, uses):
    groups = defaultdict(list)
    for use in uses.values():
        if use["purpose"] not in RELATIONS.values():
            groups[use["purpose"]].append(use)
    if not groups:
        return
    targets = {}
    if "record" in groups:
        groups["record"] = spans.current(db, groups["record"])
        for row in db.execute(
                "SELECT r.*,(SELECT record_version FROM pharmacy_chart_copies m WHERE m.record_id=r.record_id "
                "AND m.reverses IS NULL AND NOT EXISTS (SELECT 1 FROM pharmacy_chart_copies n WHERE n.reverses=m.copy_id) "
                "ORDER BY m.copy_id DESC LIMIT 1) AS copied_version FROM pharmacy_visit_records r "
                "WHERE patient_id=? AND visit_id=?", (patient, visit)):
            targets["record", row["record_id"]] = dict(row)
    if "profile" in groups:
        targets["profile", patient] = dict(profiles.for_patient(db, patient),
                                            version=records.get(db, "patient", patient)["version"])
    removed = set()
    if "plan" in groups:
        plan_ids = [u["target_id"] for u in groups["plan"]]
        removed = plan_hearings.removals(db, plan_ids)
        for row in db.execute("SELECT * FROM pharmacy_care_plans WHERE patient_id=? AND plan_id IN "
                              "(SELECT value FROM json_each(?))", (patient, json.dumps(plan_ids))):
            targets["plan", row["plan_id"]] = dict(row)
    if "carryover" in groups:
        for row in db.execute("SELECT * FROM visit_carryovers WHERE patient_id=? AND from_visit_id=?", (patient, visit)):
            targets["carryover", row["carryover_id"]] = dict(row, version=1)
    facts = hearings.adopted_facts(db, patient, {u["fact_id"] for rows in groups.values() for u in rows})
    for purpose, rows in groups.items():
        allowed = wishes.permissions(db, patient, purpose, facts)
        for use in rows:
            target = targets.get((purpose, use["target_id"]), {})
            if use.get("removed") or (purpose == "plan" and (use["target_id"], use["use_id"]) in removed):
                yield dict(patient_id=patient, purpose=purpose, target_id=use["target_id"], field=use["field"],
                           target_version=use["target_version"], status="removed", edited=False, value="",
                           reason="見直しで引用を外しました。"), use
                continue
            value = target.get(use["field"]) or ""
            reason = "" if allowed.get(use["fact_id"]) == use["wish_id"] else _reason(use)
            if not adopted(use, value) and not reason:
                reason = "手編集した欄と採用時の範囲を再確認してください"
            yield dict(patient_id=patient, purpose=purpose, target_id=use["target_id"], field=use["field"],
                       target_version=use["target_version"], version=target.get("version"), status=target.get("status"),
                       value=value, edited=digest(value) != use["field_digest"], reason=reason,
                       copied_version=target.get("copied_version")), use


def _group(entries, premises, rx):
    groups = {}
    for item, use in entries:
        key = (item["purpose"], item["target_id"], *(item.get(k) for k in _TARGET))
        if item.get("status") == "removed":
            key += ("removed",)
        reason = item.pop("reason")
        row = groups.setdefault(key, dict(item, sources=[], reasons=[], premises=[], prescriptions=[],
                                          label=_FIELDS.get(item["field"]) or LABELS.get(item["field"], item["field"])))
        source = use if item.get("automatic") else _source(use)
        if (not item.get("automatic") and item["purpose"] in ("record", *RELATIONS.values()) and not item.get("confirmed_version")
                and item.get("status") != "removed"):
            if adopted(use, item["value"]):
                source.update(offset=use["offset"], length=spans.width(use))
            else:
                source["rewritten"] = spans.rewritten(use, item["value"])
                reason = reason or "手編集した欄と採用時の範囲を再確認してください"
        source["reason"] = reason
        row["sources"].append(source)
        if reason and reason not in row["reasons"]:
            row["reasons"].append(reason)
        if use["source_kind"] == "observation" and item.get("status") != "removed":
            row["premises"] = sorted(set(row["premises"] + premises[use["source_id"], use["source_version"]]))
        row["edited"] |= item["edited"]
    for reason in rx:
        key = (RELATIONS.get(reason["recipient_relation"]), reason["document_id"], *(reason[k] for k in _TARGET))
        if key not in groups:
            groups[key] = dict(reason, target_id=reason["document_id"], purpose=key[0], label=LABELS.get(
                reason["field"], "処方"), reasons=[], sources=[], premises=[], prescriptions=[])
        row = groups[key]
        if reason["reason"] not in row["reasons"]:
            row["reasons"].append(reason["reason"])
        row["prescriptions"].append({k: reason[k] for k in ("prescription_id", "current_version")})
    return list(groups.values())


def read(db, patient, params, ctx):
    if "document" in params:
        ident = records.record_id(params["document"])
        row = documents.row(db, ident)
        if row["patient_id"] != patient or row["kind"] != "pharmacy.visit_report":
            raise ValueError("not_found")
        records.require_same_version(row, records.record_id(params.get("version")))
        number = records.record_id(params["confirmed_version"]) if "confirmed_version" in params else None
        if number is None and row["status"] not in documents.EDITABLE:
            raise Conflict("version_conflict")
        if number and documents.confirmed_row(db, row, number) is None:
            raise Conflict("version_conflict")
        uses = _uses(db, patient, ids={ident})
        result = dict(patient_id=patient, document_id=ident, version=row["version"], confirmed_version=number)
        ids = {ident}
        entries = list(_documents(db, patient, ids, uses, history=True, allowed=ctx.allowed, selected=result))
    else:
        visit = records.record_id(params.get("visit"))
        entry = hearings._visit(db, patient, visit)
        records.require_same_version(entry, records.record_id(params.get("version")))
        result = dict(patient_id=patient, visit=entry)
        uses = _uses(db, patient, visit=visit)
        ids = {u["target_id"] for u in uses.values() if u["purpose"] in RELATIONS.values()}
        keys = _record_keys(db, patient, visit)
        cache = {}
        candidates = ids.copy()
        if keys:
            candidates.update(r[0] for r in db.execute(
                "SELECT document_id FROM documents WHERE patient_id=? AND visit_id=? AND kind=? AND status!='discarded'",
                (patient, visit, reports.KIND)))
        entries = list(_internal(db, patient, visit, uses))
        entries.extend(_documents(db, patient, candidates, uses, history=True, allowed=ctx.allowed, keys=keys, cache=cache))
        if keys:
            entries.extend(_legacy(db, patient, keys, cache))
            ids.update(item["document_id"] for item, _ in entries if item.get("document_id"))
    rx = [reason for reason in changes.document_reasons(db, patient, ids, history=True)
          if "document" not in params or reason["confirmed_version"] == result["confirmed_version"]] if ids else []
    receipts = [u for item, u in entries if item.get("document_id") and not item.get("confirmed_version") and "use_id" in u]
    drafts = spans.current(db, receipts, document=True)
    by_id = {u["use_id"]: u for u in drafts}
    entries = [(item, by_id.get(use.get("use_id"), use) if not item.get("confirmed_version") else use) for item, use in entries]
    result["items"] = _group(entries, _premises(db, patient, ctx, uses), rx)
    return result
