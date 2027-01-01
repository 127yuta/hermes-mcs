"""処方の再照合用に、数えた現物、申告、既に使った数量、処方元の見込みを別々に読む。"""
from collections import defaultdict
from contextlib import nullcontext
from decimal import Decimal
import hashlib
import json

import homecare_links
from homecare_records import record_id
from homecare_store import read_snapshot
import pharmacy_expected as expected
import pharmacy_residual_dispensing as dispensing
import pharmacy_home_observations as home
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_allocation as allocation
import pharmacy_residual_counts as counts_reader
import pharmacy_residual_reconciliation as reconciliation
import pharmacy_residual_reservations as reservations
import pharmacy_residuals as residuals
import pharmacy_sources as sources


def _fields(row, *keys):
    return {key: row[key] for key in keys}


def _use_sources(db, patient, counts):
    ids = {use["prescription_id"] for row in counts for use in row["uses"]}
    if not ids:
        return {}
    return {row["prescription_id"]: sources.group_key(row["live_source"], row["institution"], row["department"])
            for row in db.execute("""
                SELECT p.prescription_id, p.institution, p.department, COALESCE(s.merged_into,p.source_id) AS live_source
                FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s USING(source_id)
                WHERE p.patient_id=? AND p.prescription_id IN (SELECT value FROM json_each(?))
                """, (patient, json.dumps(sorted(ids))))}


def _use(row, rx, source, origins):
    ident = row["prescription_id"]
    if ident == rx["prescription_id"]:
        scope = "selected"
    elif ident not in origins:
        scope = "unknown"
    else:
        scope = "same_source" if origins[ident] == source else "other_source"
    fields = _fields(row, "use_id", "version", "prescription_id", "prescription_version", "line_no", "rp_no",
                     "drug_system", "drug_key", "current_version", "content_changed", "voided_at", "used_quantity",
                     "created_at", "created_by", "cancelled_at", "cancelled_by", "used_at")
    return dict(fields, scope=scope)


def _count(row, rx, source, origins):
    matches = residuals.matching_lines(row, rx)
    reasons = []
    if not matches:
        reasons.append("target_changed")
    elif len(matches) > 1:
        reasons.append("multiple_lines")
    if not row["drug_code"]:
        reasons.append("name_only")
    if any(not row["unit"] or row["unit"] != (line.get("quantity_unit") or line.get("total_unit"))
           for line in matches.values()):
        reasons.append("check_unit")
    if row["visit_status"] == "cancelled":
        reasons.append("visit_cancelled")
    reasons.extend(row["count_reasons"])
    if row["removed"]:
        reasons.append("removed")
    if not row["reuse"]:
        reasons.append("reuse_unconfirmed")
    if row["taken_at"]:
        reasons.append("taken_back")
    uses = [_use(u, rx, source, origins) for u in row["uses"]]
    active = [u for u in uses if u["cancelled_at"] is None]
    if active:
        reasons.append("in_use")
    if any(u["scope"] == "other_source" for u in active):
        reasons.append("other_source")
    if any(u["voided_at"] is not None or u["content_changed"] for u in active):
        reasons.append("old_version")
    balance = row["remaining"]
    if row["quantity"] is None:
        reasons.append("cleared" if row["cleared"] else "not_measured")
    elif balance is None and "check_balance" not in reasons:
        reasons.append("check_balance")
    # Arithmetic after a take-back or use is useful for reconciliation, never an authorization for another use.
    if any(key in reasons for key in ("removed", "recounted", "visit_cancelled")):
        balance = None
    item = _fields(row, "item_key", "version", "visit_id", "visit_version", "visit_date", "visit_status",
                   "created_at", "updated_at", "recorded_at", "recorded_by", "drug_name", "code_system", "drug_code", "storage",
                   "quantity", "unit", "reuse", "taken_at", "taken_by", "taken_quantity", "recounted_on", "disposition",
                   "counted_at", "stock_ref", "count_revision", "count_reasons", "related_item_keys", "related_visit_ids",
                   "counted_from", "counted_until", "related_used_quantity", "related_taken_quantity",
                   "available_quantity", "used_quantity", "reserved_quantity", "available_after_reservations")
    return dict(item, remaining=balance, candidate_lines=list(matches), reasons=reasons,
                uses=uses, removals=row.get("removals", []))


def _other_plans(db, patient, prescription, counts):
    """同じ処方の予定を再度引かず、開いている行の再照合にも使える現物別の量を返す。"""
    items = [r for r in counts if r["available_quantity"] is not None and r["drug_code"]]
    uncertain = set()
    reserved = reservations.reserved_quantities(db, patient, items, exclude=prescription, unconfirmed=uncertain)
    for row in items:
        key = row["item_key"]
        if key in uncertain:
            row["other_plans"] = dict(reason="residual_allocation_unconfirmed")
        elif reserved[key] or row["used_quantity"] or row["related_used_quantity"]:
            available = max(Decimal(0), Decimal(str(row["available_quantity"])) - reserved[key])
            used = Decimal(str(row["used_quantity"])) + Decimal(str(row["related_used_quantity"]))
            row["other_plans"] = dict(reserved_elsewhere=float(reserved[key]), available_quantity=float(available),
                                      used_quantity=float(used))


def _places(db, patient, prescription, keys):
    for row in home.history(db, patient, include_old=True):
        targets = [_fields(t, "prescription_id", "prescription_version", "position", "item_key", "item_version", "stale")
                   for t in row["targets"] if t.get("prescription_id") == prescription or t.get("item_key") in keys]
        if row["targets"] and not targets:
            continue
        info = _fields(row, "observation_id", "version", "visit_id", "visit_date", "current_visit_version",
                       "recorded_visit_date", "visit_cancelled", "observed_at", "created_at", "actor_staff_id",
                       "source", "place_kind", "place", "result",
                       "starts_on", "ends_on", "timing", "supersedes", "current", "stale", "witnessed", "cancelled")
        yield dict(info, targets=targets, scope="linked" if targets else "unknown")


def _supply(db, patient, rx, source):
    ident = rx["prescription_id"]
    readings = expected.correctable_many(db, [patient], for_evidence=True)[patient]
    # A source's newest day may consist of several separate prescriptions. The newest ID carries the correction.
    forecast = next((r for r in readings if r["key"] == source and [ident, rx["version"]] in r["issue_versions"]), None)
    versions = dict(forecast["issue_versions"]) if forecast else {ident: rx["version"]}
    ids = json.dumps(sorted(versions))
    observations = [dict(r) for r in db.execute("""
        SELECT o.*,v.visit_date,v.version AS visit_version,v.status AS visit_status
        FROM pharmacy_supply_observations o JOIN visits v USING(patient_id,visit_id)
        WHERE o.patient_id=? AND o.basis_prescription_id IN (SELECT value FROM json_each(?))
        ORDER BY o.observation_id""", (patient, ids))]
    for row in observations:
        row["old_version"] = row["basis_version"] != versions[row["basis_prescription_id"]]
    adjustments = [dict(r) for r in db.execute("""
        SELECT adjustment_id, version, kind, adjusted_on, observation_id, observation_version,
               basis_prescription_id, created_by, created_at, cancelled_by, cancelled_at
        FROM pharmacy_supply_adjustments WHERE patient_id=? AND basis_prescription_id IN (SELECT value FROM json_each(?))
        ORDER BY adjustment_id""", (patient, ids))]
    first = forecast and forecast.get("runout_basis")
    stale = {o["observation_id"] for o in observations if o["old_version"]}
    if forecast:
        for field in ("observed", "waiting"):
            if forecast.get(field, {}).get("observation_id") in stale:
                del forecast[field]
    for adjustment in adjustments:
        kind = adjustment["kind"]
        active = forecast and forecast["dates"][kind]["correction"]
        adjustment["active"] = bool(active and active["adjustment_id"] == adjustment["adjustment_id"])
        if adjustment["active"] and adjustment["observation_id"] in stale:
            active["observation_state"] = "old_version"
        adjustment["period_conflict"] = None
        if adjustment["active"] and kind == "runout" and first and first["recorded"]:
            adjustment["period_conflict"] = adjustment["adjusted_on"] != first["date"]
    return {"scope": "source", "source": source, "observations": observations,
            "adjustments": adjustments, "forecast": forecast}


def _matches_supply(line, use, record, target):
    """処方どおりの期間か、選択した手持ちと今回分で説明できる期間だけを認める。"""
    if not record["days"] or record["days"] + line["active_days"] != line["planned_days"]:
        return False
    choice = line.get("course_decision")
    if not choice:
        return line["planned_days"] == line["effective_days"] == target["days"]
    return (choice["status"] == "selected" and choice["action"] == "residual_first"
            and choice["item_key"] == use["item_key"] and choice["item_version"] == use["item_version"]
            and choice["course"]["days"] == line["planned_days"]
            and choice["supply"]["days"] == record["days"] == line["effective_days"] == target["days"])


def confirmed_breakdowns(rx, data):
    """確定した期間を、保存済みの使用日数と同じ薬の調剤記録で説明できる行だけを返す。"""
    review = data["reconciliation"]
    basis = review["basis"]
    items = {item["item_key"] for item in data["counts"]
             if item["remaining"] == 0 and set(item["reasons"]) == {"in_use"}}
    active = {u["use_id"]: u for u in review["uses"]
              if u["item_key"] in items and u["state"] == "active" and not u["reasons"]}
    records = defaultdict(list)
    for record in basis["dispensing_records"]:
        if record["line_key"]:
            records[record["line_key"]].append(record)
    uncertain = {row["reviewed_position"] for row in basis["stale_unmatched"]}
    source = {line["line_key"]: line for line in basis["original_prescription"]["lines"]}
    for line in review["lines"]:
        key = line["line_key"]
        use = active.get(line["use_id"])
        target = source[key]
        number = target["ordinal"]
        stored = rx["lines"][number - 1]
        if (not use or use["line_key"] != key or use["prescription_version"] != rx["version"]
                or use["line_no"] != number or len(records[key]) != 1
                or line["position"] in uncertain or stored["position"] != line["position"]
                or line["reasons"] or line["zero_delivery_check"] or line["not_dispensed"] or line["delivery_conflict"]
                or not line["active_days"] or not line["planned_days"]):
            continue
        record, = records[key]
        if _matches_supply(line, use, record, target) and dispensing.same_daily_record(stored, record, rx["version"]):
            yield number, use, record


def read(db, patient, prescription, *, actor=None, allowed=None, for_continuation=False):
    """A single patient and prescription version. No inventory allocation and no writes."""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        patient, prescription = record_id(patient), record_id(prescription)
        homecare_links.require_patient_scope(db, patient, allowed)
        return _read(db, patient, prescription, actor, allowed, for_continuation)


def _read(db, patient, prescription, actor, allowed, for_continuation):
    if not db.execute("SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=? "
                      "AND voided_at IS NULL", (patient, prescription)).fetchone():
        raise ValueError("not_found")
    rx = prescriptions.prescription(db, prescription, for_review=True, include_empty_instructions=True)
    source = sources.group_key(sources.key_of(db, rx), rx["institution"], rx["department"])
    items = allocation.related_items(db, patient, prescription)
    residuals.attach_reservations(db, patient, items, prescription=prescription)
    origins = _use_sources(db, patient, items)
    counts = [_count(item, rx, source, origins) for item in items]
    orders = [dict(r) for r in db.execute("""
        SELECT order_id,version,content_version,kind,status,step,created_by,created_at,updated_at FROM pharmacy_dispensing_orders
        WHERE patient_id=? AND prescription_id=? ORDER BY order_id""", (patient, prescription))]
    data = {"patient_id": patient, "prescription_id": prescription, "version": rx["version"],
            "counts": counts, "visits": counts_reader.visits(db, patient), "orders": orders,
            "places": list(_places(db, patient, prescription, {c["item_key"] for c in counts})),
            "supply": _supply(db, patient, rx, source)}
    if actor is not None and (not for_continuation or any(
            u["scope"] == "selected" and not u["cancelled_at"] for item in counts for u in item["uses"])):
        data["reconciliation"] = reconciliation.for_evidence(db, rx, items, actor=actor, allowed=allowed)
        if not for_continuation and not data["reconciliation"].get("unavailable"):
            _other_plans(db, patient, prescription, counts)
    data["revision"] = hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return data
