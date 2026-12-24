"""確定した訪問記録ごとに、新旧の報告と現在の確定版の出力・提供を調べる。"""
from datetime import date

import homecare_document_delivery as delivery
import homecare_links as links
import homecare_records as records
from homecare_visits import CARE_VISITS
import pharmacy_visit_report as visit_report


def _period(params):
    start, end = params.get("from"), params.get("to")
    if not records.calendar_date(start) or not records.calendar_date(end) or end < start:
        raise ValueError("bad_request")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    months = (last.year - first.year) * 12 + last.month - first.month
    if months > 1 or (months == 1 and last.day >= first.day):
        raise ValueError("bad_request")
    return start, end


def _state(row):
    if row["status"] is None:
        return "missing", "報告書が見つかりません"
    if row["status"] in ("draft", "correcting"):
        return "draft", "報告書が確定していません"
    if row["report_id"] is not None:
        if row["provided_on"]:
            return "legacy_provided", ""
        return "legacy_unrecorded", "旧様式の報告書があります。提供の記録が見つかりません"
    if row["provided_on"]:
        return "provided", ""
    if row["output_version"] == row["confirmed_version"]:
        return "output", ""
    if row["output_version"] and row["output_version"] < row["confirmed_version"]:
        return "previous_output", "訂正後の版の出力の記録が見つかりません"
    return "unrecorded", "出力の記録が見つかりません"


def read(db, params, ctx):
    """1通1行。報告がない訪問も1行残し、要確認の訪問は宛先が複数あっても1件と数える。"""
    start, end = _period(params)
    scope, args = links.scope_clause(db, ctx.allowed, "v.patient_id")
    rows = db.execute(f"""
        SELECT v.visit_id,v.visit_date,v.start_time,v.patient_id,p.name AS patient_name,r.record_id,
               a.report_id,a.document_id,a.recipient_kind,a.recipient,a.organization_id,a.contact_id,
               a.status,a.version,a.confirmed_version,a.digest,a.provided_on,o.output_version
        FROM {CARE_VISITS} v JOIN patients p ON p.patient_id=v.patient_id
        JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id
        LEFT JOIN {visit_report.report_rows(db)} a ON a.record_id=r.record_id AND a.patient_id=v.patient_id
        LEFT JOIN ({delivery.OUTPUT_VERSIONS}) o ON o.document_id=a.document_id AND o.patient_id=v.patient_id
                                                AND o.kind=?
        WHERE r.status='confirmed' AND v.status='done' AND v.visit_date BETWEEN ? AND ? {scope}
        ORDER BY v.visit_date,v.start_time,v.visit_id,a.organization_id,a.contact_id,a.document_id,a.report_id
    """, (visit_report.KIND, start, end, *args))
    items, missing = [], set()
    for row in rows:
        state, message = _state(row)
        if message:
            missing.add(row["visit_id"])
        items.append({**dict(row), "state": state, "message": message})
    return {"from": start, "to": end, "items": items, "missing_visit_count": len(missing)}
