"""減数後の情報提供と事前照会について、対象に結び付いた確認資料だけを読む。"""
from decimal import Decimal
import json

from homecare_records import calendar_date
import pharmacy_dosage as dosage
import pharmacy_residuals as residuals
import pharmacy_visit_report as visit_report


def _history(db, rx):
    # A later prescription, the selected issue and its own chart cannot establish prior history.
    prior = db.execute("""
        SELECT EXISTS(SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=:patient
            AND prescription_id<>:pid AND issued_on<:day AND voided_at IS NULL) AS previous_prescription,
            EXISTS(SELECT 1 FROM pharmacy_visit_records r JOIN visits v USING(patient_id,visit_id)
            WHERE r.patient_id=:patient AND v.status<>'cancelled' AND v.visit_date<:day
            AND r.status='confirmed') AS confirmed_history""",
        {"patient": rx["patient_id"], "pid": rx["prescription_id"], "day": rx["issued_on"]}).fetchone()
    return {key: bool(prior[key]) for key in prior.keys()}


def _records(db, rx, visits):
    if not visits:
        return {}
    rows = db.execute(f"""
        SELECT r.visit_id,r.record_id,r.version,r.guidance,r.points,r.leftover,r.contact_physician,
               a.report_id,a.document_id,a.confirmed_version,a.version AS report_version,a.provided_on
        FROM pharmacy_visit_records r JOIN visits v USING(patient_id,visit_id)
        LEFT JOIN {visit_report.report_rows(db)} a ON a.record_id=r.record_id AND a.patient_id=r.patient_id
            AND a.recipient_kind='physician' AND a.status='confirmed'
        WHERE r.patient_id=? AND r.status='confirmed' AND v.status<>'cancelled' AND v.visit_date>=?
          AND r.visit_id IN (SELECT value FROM json_each(?))
        ORDER BY r.record_id,a.report_id,a.document_id""",
        (rx["patient_id"], rx["issued_on"], json.dumps(sorted(visits))))
    records = {}
    for row in rows:
        record = records.setdefault(row["visit_id"], {
            "visit_id": row["visit_id"], "record_id": row["record_id"], "version": row["version"],
            "fields": [k for k in ("guidance", "points", "leftover", "contact_physician") if row[k].strip()],
            "provisions": []})
        if calendar_date(row["provided_on"]) and row["provided_on"] >= rx["issued_on"]:
            record["provisions"].append({k: row[k] for k in (
                "report_id", "document_id", "confirmed_version", "report_version", "provided_on")})
    return records


def references(db, rx, basis, items, active):
    """Visit links are explicit. A patient match, date or drug name alone is insufficient."""
    patient, pid = rx["patient_id"], rx["prescription_id"]
    inquiries = {r["inquiry_id"]: dict(r) for r in db.execute("""
        SELECT inquiry_id,visit_id,residual_item_key FROM pharmacy_inquiries
        WHERE patient_id=? AND (prescription_id=? OR reflected_prescription_id=?)
          AND kind='inquiry' AND category='residual' AND status IN ('reflected','partial')""", (patient, pid, pid))}
    for inquiry in inquiries.values():
        if key := inquiry["residual_item_key"]:
            inquiry["targets"] = set(residuals.matching_lines(items[key], rx)) if key in items else set()
    refs = {"history": _history(db, rx), "inquiries": inquiries}
    if basis["original_instructions"]["status"] != "reduce_inform":
        return refs
    visits = {r[0] for r in db.execute("""
        SELECT visit_id FROM pharmacy_rx_receipts WHERE patient_id=? AND prescription_id=?
            AND cancelled_at IS NULL AND visit_id IS NOT NULL
        UNION SELECT e.visit_id FROM pharmacy_dispensing_orders o
            JOIN pharmacy_visit_episodes e USING(patient_id,episode_id)
            WHERE o.patient_id=? AND o.prescription_id=? AND o.status<>'cancelled'
                AND o.content_digest=? AND e.phase<>'cancelled'""",
        (patient, pid, patient, pid, basis["original_prescription"]["content_digest"]))}
    related = visits | {visit for use in active if (visit := items[use["item_key"]]["visit_id"])}
    related.update(i["visit_id"] for i in inquiries.values() if i["visit_id"])
    return {**refs, "visits": visits, "records": _records(db, rx, related)}


def regimen_changed(line, eff, entered, checked):
    """An unchanged check cannot override the applied inquiry or the actual entered dose."""
    if eff["regimen_changed"] or checked.get("regimen_unchanged") is False:
        return True
    if "times" in entered and eff["times"] != entered["times"]:
        return True
    if "amount" not in entered:
        return False
    # The amount on a topical prescription is a total, not a daily dose.
    return (dosage._unit(entered["unit"]) != line["unit"]
            or line["line_kind"] in ("regular", "prn") and
            (not line["amount"] or Decimal(dosage._number(entered["amount"])) != Decimal(str(line["amount"]))))


def _followup(records, item, delivery, checked, books, reason):
    # These are references for the pharmacist. The presence of free text or a notebook
    # cannot establish what was explained, requested or written.
    def fields(name):
        return [r["record_id"] for r in records if name in r["fields"]]

    return {"reason": reason or (item or {}).get("reason") or None, "delivery": delivery or None,
            "records": records, "explanation_records": fields("guidance"), "next_visit_prompt_records": fields("points"),
            "notebook_used": checked.get("notebook_used"),
            "notebook_sources": sorted({b["read_source_id"] for b in books if b["source"]}),
            "provision_recorded": any(r["provisions"] for r in records),
            "deadline_rule": "next_business_day", "due_on": None}


def review(refs, instruction, line, eff, *, item, delivery, checked, books, comparison, registered, reasons):
    """Report which facts need checking. Never complete or send an inquiry or a report."""
    inquiry = refs["inquiries"].get(eff["applied_inquiry_id"])
    if inquiry and inquiry["residual_item_key"] and (
            line["ordinal"] not in inquiry["targets"] or item and inquiry["residual_item_key"] != item["item_key"]):
        inquiry = None
    reasons = list(reasons)
    if comparison["zero_delivery_check"]:
        reasons.append("zero_delivery")
    if comparison["delivery_conflict"]:
        reasons.append("delivery_conflict")
    if instruction == "reduce_inform" and not comparison["zero_delivery_check"]:
        if not any(refs["history"].values()):
            reasons.append("medication_history_unconfirmed")
        if not item or not item["reuse"] or item["removed"] or item["taken_at"] or item["visit_status"] == "cancelled":
            reasons.append("residual_condition_unconfirmed")
        for field in ("storage", "appearance"):
            if not item or not item[field].strip():
                reasons.append(field + "_unconfirmed")
        if "regimen_changed" not in reasons and not checked.get("regimen_unchanged"):
            reasons.append("regimen_unconfirmed")
    if eff["conflict"]:
        reasons.append("inquiry_conflict")
    if comparison["zero_delivery_check"] or instruction == "inquiry" or "regimen_changed" in reasons:
        route = "prior_inquiry"
    elif instruction == "reduce_inform" and not reasons:
        route = "reduce_inform"
    else:
        route = "review"
    result = {"route": route, "reasons": reasons, "prior_inquiry_id": inquiry and inquiry["inquiry_id"]}
    if instruction == "reduce_inform" and route != "prior_inquiry":
        # A prescription can have many lines. Do not credit work to an untouched
        # line or to a draft solely because another line shares its receipt.
        visits = set(refs["visits"]) if registered or delivery or books or inquiry else set()
        if inquiry:
            visits.add(inquiry["visit_id"])
        if registered:
            visits.add(item["visit_id"])
        records = [row for key, row in refs["records"].items() if key in visits]
        result["follow_up"] = _followup(records, item, delivery, checked, books, eff["reason"] if inquiry else None)
    return result
