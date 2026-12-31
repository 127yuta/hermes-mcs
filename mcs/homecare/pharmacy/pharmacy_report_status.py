"""確定した訪問記録ごとに、新旧の報告と現在の確定版の出力・提供を調べる。"""
from datetime import date, datetime

import homecare_document_delivery as delivery
import homecare_links as links
import homecare_records as records
import homecare_scope
from homecare_visits import CARE_VISITS, SITE_TIME
import pharmacy_records_reports as records_reports
import pharmacy_visit_report as visit_report
from pharmacy_visit_report_set import initial_recipients
from snapshot_access import table_exists


def _period(params):
    start, end = params.get("from"), params.get("to")
    if not records.calendar_date(start) or not records.calendar_date(end) or end < start:
        raise ValueError("bad_request")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    months = (last.year - first.year) * 12 + last.month - first.month
    if months > 1 or (months == 1 and last.day >= first.day):
        raise ValueError("bad_request")
    return start, end


def state(row):
    """報告書の状態と、出力・提供の記録について表示する案内。"""
    if row["status"] is None:
        return "missing", "報告書が見つかりません"
    if row["status"] in ("draft", "correcting"):
        return "draft", "報告書が確定していません"
    if row["report_id"] is not None:
        if row["provided_on"]:
            return "legacy_provided", ""
        if row["recorded_provided_on"]:
            return "legacy_date_check", "日付の確認が必要"
        return "legacy_unrecorded", "旧様式の報告書があります。提供の記録が見つかりません"
    if row["provided_on"]:
        return "provided", "" if row["output_version"] == row["confirmed_version"] else "出力の記録が見つかりません"
    if row["recorded_provided_on"]:
        output = "" if row["output_version"] == row["confirmed_version"] else "出力の記録が見つかりません"
        return "date_check", "日付の確認が必要" + ("。" + output if output else "")
    if row["output_version"] == row["confirmed_version"]:
        return "output", "提供の記録が見つかりません"
    if row["output_version"] and row["output_version"] < row["confirmed_version"]:
        return "previous_output", "訂正後の版の出力の記録と提供の記録が見つかりません"
    return "unrecorded", "出力の記録と提供の記録が見つかりません"


def read(db, params, ctx):
    """1通1行。報告がない訪問も1行残し、要確認の訪問は宛先が複数あっても1件と数える。"""
    start, end = _period(params)
    actor = records.record_id(params["actor"]) if params.get("actor") is not None else None
    patients = links.compose_scope(links.in_scope_patient_ids(db, ctx.allowed),
                                   homecare_scope.visit_filter(db, params.get("scope", "all"), actor=actor))
    scope, args = links.patients_clause(patients, "v.patient_id")
    # Daily and monthly output only count completed visits. A single visit's chart can
    # also contain a legacy report saved before completion. Never offer an unfinished
    # visit's new-form documents to the batch actions in this view.
    condition = "v.status='done'"
    if "patient_id" in params or "visit_id" in params:
        patient = records.record_id(params.get("patient_id"))
        visit = records.record_id(params.get("visit_id"))
        scope += " AND v.patient_id=? AND v.visit_id=?"
        args = (*args, patient, visit)
        condition = "(v.status='done' OR a.report_id IS NOT NULL)"
    copies = table_exists(db, "pharmacy_chart_copies")
    mark = """(SELECT c.created_at FROM pharmacy_chart_copies c
               WHERE c.record_id=r.record_id AND c.patient_id=r.patient_id AND c.record_version=r.version
               AND c.reverses IS NULL
               AND NOT EXISTS (SELECT 1 FROM pharmacy_chart_copies x WHERE x.reverses=c.copy_id)
               ORDER BY c.copy_id DESC LIMIT 1)""" if copies else "NULL"
    reports = table_exists(db, "pharmacy_report_copies")
    report_mark = """(SELECT m.created_at FROM pharmacy_report_copies m
                      WHERE m.document_id=a.document_id AND m.patient_id=r.patient_id
                      AND m.confirmed_version=a.confirmed_version AND m.reverses IS NULL
                      AND NOT EXISTS (SELECT 1 FROM pharmacy_report_copies x WHERE x.reverses=m.copy_id)
                      ORDER BY m.copy_id DESC LIMIT 1)""" if reports else "NULL"
    # Classify the visit once, using its own insurance date. Never apply today's contacts to an earlier visit.
    coverage = """(SELECT c.kind FROM patient_coverages c WHERE c.patient_id=v.patient_id
                   AND c.started_on<=v.visit_date AND (c.ended_on='' OR c.ended_on>=v.visit_date)
                   ORDER BY c.started_on DESC LIMIT 1)""" if table_exists(db, "patient_coverages") else "NULL"
    events = (delivery.PROVISION_EVENTS.format(document="a.document_id", edition="a.confirmed_version")
              if table_exists(db, "document_provisions") else "NULL AS provision_events")
    rows = db.execute(f"""
        SELECT v.visit_id,v.visit_date,v.start_time,v.created_at AS visit_created_at,v.patient_id,p.name AS patient_name,r.record_id,
               v.kind AS visit_kind,{coverage} AS coverage_kind,
               a.report_id,a.document_id,a.recipient_kind,a.recipient,a.organization_id,a.contact_id,
               a.status,a.version,a.confirmed_version,a.digest,a.provided_on,a.recorded_provided_on,
               a.provision_target_date,a.provided_date_state,o.output_version,{mark} AS copied_at,
               {report_mark} AS report_copied_at,{events}
        FROM {CARE_VISITS} v JOIN patients p ON p.patient_id=v.patient_id
        JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id
        LEFT JOIN {visit_report.report_rows(db)} a ON a.record_id=r.record_id AND a.patient_id=v.patient_id
        LEFT JOIN ({delivery.OUTPUT_VERSIONS}) o ON o.document_id=a.document_id AND o.patient_id=v.patient_id
                                                AND o.kind=?
        WHERE r.status='confirmed' AND {condition} AND v.visit_date BETWEEN ? AND ? {scope}
        ORDER BY v.visit_date,v.start_time,v.visit_id,a.organization_id,a.contact_id,a.document_id,a.report_id
    """, (visit_report.KIND, start, end, *args))
    items, missing, visits = [], set(), {}
    for row in rows:
        status, message = state(row)
        if message:
            missing.add(row["visit_id"])
        item = dict(row)
        if "visit_id" not in params:
            del item["visit_created_at"]
        kind, insurance = item.pop("visit_kind"), item.pop("coverage_kind")
        if "visit_id" not in params and visit_report.PHARMACIST in ctx.registry.done_requires.get(kind, ()):
            _, _, _, present = visits.setdefault(item["visit_id"], (len(items), kind, insurance, set()))
            if item["recipient_kind"]:
                present.add(item["recipient_kind"])
        at = item.pop("copied_at")
        item["chart_copied"] = at is not None if copies else None
        item["chart_copied_on"] = datetime.fromtimestamp(at, SITE_TIME).date().isoformat() if at is not None else None
        stamp = item.pop("report_copied_at")
        if reports and item["document_id"] and item["confirmed_version"]:
            item["report_copied_on"] = datetime.fromtimestamp(stamp, SITE_TIME).date().isoformat() if stamp is not None else None
        items.append({**item, "state": status, "message": message})
    # Keep one real row per report. A missing role has no paper, version or proof of delivery of its own.
    for visit, (first, kind, insurance, present) in visits.items():
        expected, reason = initial_recipients(ctx.registry, kind, insurance)
        absent = [role for role in expected if role not in present]
        if absent or not expected:
            items[first]["recipient_check"] = {"reason": reason, "missing": absent}
        if absent:
            missing.add(visit)
    # Only the monthly and daily staff lists display this context. The single-visit document set uses status alone.
    if "visit_id" not in params:
        dates = {(row["patient_id"], row["visit_date"]) for row in items}
        summaries = records_reports.instruction_summaries_for_visits(db, dates, section="report")
        for row in items:
            if summary := summaries.get((row["patient_id"], row["visit_date"])):
                row["instruction_summary"] = summary
    return {"from": start, "to": end, "items": items, "missing_visit_count": len(missing)}
