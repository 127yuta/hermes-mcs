"""減数後の情報提供と事前照会について、対象に結び付いた確認資料だけを読む。"""
import json

from homecare_records import calendar_date
import pharmacy_report_delivery as report_delivery
import pharmacy_residual_adjustments as adjustments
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
               a.report_id,a.document_id,a.confirmed_version,a.version AS report_version,a.provided_on,
               a.provision_target_date,a.provided_date_state,a.recipient,
               (SELECT MIN(event_id) FROM audit_events e WHERE e.kind='report.provided' AND e.entity_id=a.report_id
                    AND json_valid(e.after_json) AND json_extract(e.after_json,'$.on')=a.provided_on
                    HAVING COUNT(*)=1) AS provision_id
        FROM pharmacy_visit_records r JOIN visits v USING(patient_id,visit_id)
        LEFT JOIN {visit_report.report_rows(db)} a ON a.record_id=r.record_id AND a.patient_id=r.patient_id
            AND a.recipient_kind='physician' AND a.status='confirmed'
        WHERE r.patient_id=? AND r.status='confirmed' AND v.status<>'cancelled' AND (v.visit_date>=? OR a.provision_target_date>=?)
          AND r.visit_id IN (SELECT value FROM json_each(?))
        ORDER BY r.record_id,a.report_id,a.document_id""",
        (rx["patient_id"], rx["issued_on"], rx["issued_on"], json.dumps(sorted(visits)))).fetchall()
    current = report_delivery.current_provisions(db, {r["document_id"]: rx["patient_id"] for r in rows if r["document_id"]})
    records = {}
    for row in rows:
        record = records.setdefault(row["visit_id"], {
            "visit_id": row["visit_id"], "record_id": row["record_id"], "version": row["version"],
            "fields": [k for k in ("guidance", "points", "leftover", "contact_physician") if row[k].strip()],
            "provisions": []})
        if row["document_id"]:
            edition = current.get(row["document_id"])
            if not edition or edition["record_id"] != row["record_id"] or edition["visit_id"] != row["visit_id"]:
                record["provision_unavailable"] = True
                continue
            events = edition["events"]
        elif row["report_id"] and row["provided_date_state"] != report_delivery.UNRECORDED:
            events = [{k: row[k] for k in ("report_id", "document_id", "confirmed_version", "report_version",
                       "provided_on", "provision_id", "provision_target_date", "provided_date_state")}]
        else:
            continue
        for event in events:
            if (event["provided_date_state"] != report_delivery.VALID or not calendar_date(event["provided_on"])
                    or event["provided_on"] < rx["issued_on"] or event["provision_target_date"] < rx["issued_on"]):
                record["provision_date_review"] = True
            elif not event["provision_id"] or not (row["recipient"] or "").strip():
                record["provision_unavailable"] = True
            else:
                record["provisions"].append(dict(event, recipient=row["recipient"]))
    return records


def references(db, rx, basis, items, uses):
    """Visit links are explicit. A patient match, date or drug name alone is insufficient."""
    patient, pid = rx["patient_id"], rx["prescription_id"]
    rows = {r["inquiry_id"]: r for r in adjustments._inquiry_rows(db, patient, pid)
            if r["category"] == "residual"}
    inquiries, uncertain, pending = {}, {}, set()
    for evaluation in basis["inquiries"]["items"]:
        inquiry = rows.get(evaluation["inquiry_id"])
        if not inquiry:
            continue
        if inquiry["status"] in ("reflected", "partial"):
            inquiries[inquiry["inquiry_id"]] = inquiry
        elif evaluation["display_state"] != "answered":
            continue
        if key := inquiry["residual_item_key"]:
            inquiry["targets"] = set(residuals.matching_lines(items[key], rx)) if key in items else set()
        if evaluation["resolution"] != "applied":
            # A matched pair can still establish supply when a different row failed.
            # Keep the record id so only its own verified pair clears this uncertainty.
            targets = adjustments.review_ordinals(db, inquiry, rx, basis["original_prescription"]["lines"])
            if inquiry["status"] == "sent":
                pending.update(targets)
            else:
                for ordinal in targets:
                    uncertain.setdefault(ordinal, set()).add(inquiry["inquiry_id"])
    refs = {"history": _history(db, rx), "inquiries": inquiries, "uncertain": uncertain, "pending": pending}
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
    related, past = set(visits), {}
    for use in uses:
        key = use["line_key"]
        item = items[use["item_key"]]
        if not key:
            continue
        visit = item["visit_id"]
        if visit:
            related.add(visit)
        # 保存版と行がなお照合できる実使用だけを、現行の説明や提供の判定と分けて残す。
        if use["state"] == "cancelled" and not use["reasons"]:
            reason = "use_cancelled"
        elif item["recounted_on"]:
            reason = "recounted"
        elif use["state"] == "recheck":
            reason = "use_unconfirmed"
        else:
            continue
        for linked in visits | ({visit} if visit else set()):
            past.setdefault(key, {}).setdefault(linked, set()).add(reason)
    related.update(i["visit_id"] for i in inquiries.values() if i["kind"] == "inquiry" and i["visit_id"])
    return {**refs, "visits": visits, "records": _records(db, rx, related), "past": past}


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


def matched_inquiry(refs, line, inquiry_id):
    """Check the item and row independently of whether the whole inquiry was applied."""
    inquiry = refs["inquiries"].get(inquiry_id)
    if inquiry and inquiry["residual_item_key"] and line["ordinal"] not in inquiry["targets"]:
        return None
    return inquiry


def review(refs, instruction, eff, *, inquiry, item, delivery, checked, books, comparison, registered, reasons):
    """Report which facts need checking. Never complete or send an inquiry or a report."""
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
        if not checked.get("regimen_unchanged") and not {"regimen_changed", "regimen_unconfirmed"}.intersection(reasons):
            reasons.append("regimen_unconfirmed")
    if comparison["zero_delivery_check"] or instruction == "inquiry" or "regimen_changed" in reasons:
        route = "prior_inquiry"
    elif instruction == "reduce_inform" and not reasons:
        route = "reduce_inform"
    else:
        route = "review"
    result = {"route": route, "reasons": reasons, "prior_inquiry_id": inquiry and inquiry["inquiry_id"]}
    visits = set()
    if instruction == "reduce_inform" and route != "prior_inquiry":
        # A prescription can have many lines. Do not credit work to an untouched
        # line or to a draft solely because another line shares its receipt.
        if registered or delivery or any(b["source"] for b in books) or inquiry:
            visits.update(refs["visits"])
        if inquiry:
            visits.add(inquiry["visit_id"])
        if registered:
            visits.add(item["visit_id"])
        records = [row for key, row in refs["records"].items() if key in visits]
        result["follow_up"] = _followup(records, item, delivery, checked, books, eff["reason"] if inquiry else None)
    prior = refs.get("past", {}).get(eff["line_key"], {})
    changed = set()
    for visit, changes in sorted(prior.items()):
        record = refs["records"].get(visit)
        if not record or not record["provisions"]:
            continue
        # A replacement use can point to the same visit. Render the report only once.
        changed.update(changes)
        if visit not in visits:
            result.setdefault("prior_reports", []).append(record)
    if changed:
        result["provision_changes"] = sorted(changed)
    return result
