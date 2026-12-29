"""処方・照会・調剤の5層と残薬の使用を読み、交付量と服用予定を独立に照合する。"""
from collections import defaultdict
from contextlib import nullcontext
from decimal import Decimal
import re

from homecare_records import InvalidFields, require_same_version
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash, positive
import pharmacy_dosage as dosage
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_allocation as allocation
import pharmacy_residual_dispensing as dispensing
import pharmacy_residual_followup as followup
import pharmacy_residuals as residuals
from pharmacy_staff import require_pharmacist


def _bound(rows, targets, field):
    """Resolve the same saved line identifiers as read_basis, including non-contiguous positions."""
    by_key = {r["line_key"]: r for r in targets}
    by_pos = {r["position"]: r for r in targets}
    result = {}
    for row in rows:
        key, pos = row.get("line_key"), row.get("position")
        if ("line_key" in row and not isinstance(key, str)) or ("position" in row and not positive(pos)):
            raise InvalidFields([field])
        target = by_key.get(key) if key is not None else by_pos.get(pos)
        if not target or pos is not None and pos != target["position"] or target["line_key"] in result:
            raise InvalidFields([field])
        result[target["line_key"]] = {**row, "line_key": target["line_key"], "position": target["position"]}
    return result


def _deliveries(rows):
    # #1797 accepts positive deliveries only. Keep an explicit zero separate from
    # an absent line or unknown quantity. Do not invent a positive placeholder.
    delivered, none = [], []
    for row in rows:
        days, amount = row.get("days"), row.get("amount")
        zero_days = type(days) is int and days == 0
        zero_amount = isinstance(amount, str) and re.fullmatch(r"0+(?:\.0+)?", amount)
        if not zero_days and not zero_amount:
            delivered.append(row)
            continue
        if (row.keys() - {"line_key", "position", "days", "amount", "unit"}
                or "days" in row and not zero_days
                or ("amount" in row or "unit" in row) and not (zero_amount and dosage._unit(row.get("unit")))):
            raise InvalidFields(["explicit_deliveries"])
        none.append(row)
    return delivered, none


def _total(line, daily):
    if line.get("total_quantity") and line.get("total_unit"):
        return Decimal(str(line["total_quantity"])), line["total_unit"]
    if daily and line.get("days"):
        return Decimal(str(line["daily_quantity"])) * line["days"], line["quantity_unit"]
    return None, None


def _delivery(raw, eff, active, draft, delivery, books, daily):
    total, unit = _total(raw, daily)
    use = active or draft
    full = bool(use and total is not None and use["unit"] == unit and Decimal(str(use["used_quantity"])) >= total)
    disp_days = delivery.get("days")
    # The caller has already separated validated positive quantities and explicit zeroes.
    disp_amount = Decimal(dosage._number(delivery["amount"]) or "0") if "amount" in delivery else None
    explicit_zero = disp_days == 0 or disp_amount == 0
    missing = any(b["not_dispensed"] for b in books)
    recorded = any(b["source"] for b in books)
    conflict = (missing and (recorded or bool(delivery) and not explicit_zero)) or (recorded and explicit_zero)
    zero = full or explicit_zero or (missing and not conflict)
    original, effective = eff["original_days"], eff["days"]
    reduced_days = original is not None and any(d is not None and d < original for d in (effective, disp_days))
    reduced_quantity = (total is not None and disp_amount is not None
                        and dosage._unit(delivery["unit"]) == unit and disp_amount < total)
    return {"disp_days": disp_days, "double_reduction_guard": bool(active) or zero or conflict or reduced_days or reduced_quantity,
            "zero_delivery_check": zero, "not_dispensed": explicit_zero or (missing and not conflict),
            "delivery_conflict": conflict}


def _course(rx, raw, eff, active, daily):
    # The count and suggested_end are never course boundaries. A suggested duration
    # may be used for comparison only when the saved dose and unit still prove it.
    days = active and active["suggested_days"]
    if days and (not daily or Decimal(str(raw["daily_quantity"])) * days != Decimal(str(active["used_quantity"]))):
        days = None
    original, effective = eff["original_days"], eff["days"]
    planned, start, end = effective, eff["started_on"], eff["ended_on"]
    confirmed = rx.get("period_confirmed_at") is not None
    if confirmed and raw.get("started_on") and raw.get("ended_on"):
        planned, start, end = raw["days"], raw["started_on"], raw["ended_on"]
    if eff["conflict"] or raw.get("unreadable_direction") or rx.get("unreadable_targets"):
        planned = start = end = None
    return {"line_key": eff["line_key"], "position": eff["position"], "original_days": original,
            "effective_days": effective, "active_days": days,
            "use_id": active and active["use_id"], "planned_days": planned, "started_on": start, "ended_on": end,
            "allocation": None}


def _reconcile(db, rx, items, basis, *, draft_uses=(), checks=(), non_deliveries=()):
    original = basis["original_prescription"]
    registered = allocation.registered(db, rx, original, items)
    drafts = allocation.drafts(db, rx, original, items, draft_uses)
    active = {u["line_key"]: u for u in registered if u["state"] == "active"}
    pending = {u["line_key"]: u for u in drafts}
    by_item = {row["item_key"]: row for row in items}
    entered = {r["line_key"]: r for r in basis["entered_values"]}
    deliveries = {r["line_key"]: r for r in basis["explicit_deliveries"]}
    none = _bound(non_deliveries, original["lines"], "explicit_deliveries")
    if deliveries.keys() & none.keys():
        raise InvalidFields(["explicit_deliveries"])
    deliveries.update(none)
    confirmed = _bound(checks, original["lines"], "checks")
    records = defaultdict(list)
    for book in basis["dispensing_records"]:
        if not book["recheck_required"]:
            records[book["line_key"]].append(book)
    refs = followup.references(db, rx, basis, [by_item[u["item_key"]] for u in active.values()])
    lines = []
    for raw, line, eff, reason in zip(rx["lines"], original["lines"], basis["effective_after_inquiry"]["lines"],
                                      residuals.day_reasons(rx), strict=True):
        key = line["line_key"]
        use, draft, delivery = active.get(key), pending.get(key), deliveries.get(key, {})
        course = _course(rx, raw, eff, use, not reason)
        comparison = _delivery(raw, eff, use, draft, delivery, records[key], not reason)
        item = by_item[(use or draft)["item_key"]] if use or draft else None
        review = followup.review(refs, basis["original_instructions"]["status"], line, eff, item=item,
                                 entered=entered.get(key, {}), delivery=delivery, checked=confirmed.get(key, {}),
                                 books=records[key], comparison=comparison, registered=bool(use))
        lines.append({**course, **comparison, **review})
    uncertain = [row["item_key"] for row in items if row["quantity"] is not None and row["remaining"] is None]
    result = {"basis": basis, "uses": registered, "draft_uses": drafts, "history": refs["history"],
              "non_deliveries": list(none.values()), "check_balance": uncertain, "lines": lines}
    result["revision"] = payload_hash(result)
    return result


def read(db, patient_id, prescription_id, *, actor, allowed, expected_version=None, registry=None,
         entered_values=(), explicit_deliveries=(), draft_uses=(), checks=(), paper_source=None):
    """Read a single edition. Only a pharmacist may preview uses or supply review checks."""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        for name, rows in (("explicit_deliveries", explicit_deliveries), ("draft_uses", draft_uses), ("checks", checks)):
            if not isinstance(rows, (tuple, list)) or not all(isinstance(row, dict) for row in rows):
                raise InvalidFields([name])
        deliveries, none = _deliveries(explicit_deliveries)
        basis = dispensing.read_basis(db, patient_id, prescription_id, actor=actor, allowed=allowed,
                                      expected_version=expected_version, entered_values=entered_values,
                                      explicit_deliveries=deliveries, paper_source=paper_source)
        if draft_uses or checks or none:
            require_same_version(basis["original_prescription"], expected_version)
        if draft_uses or checks:
            if registry is None:
                raise ValueError("pharmacist_required")
            require_pharmacist(db, actor, registry)
        for row in checks:
            flags = row.keys() - {"position", "line_key"}
            if not flags or flags - {"regimen_unchanged", "notebook_used"} or any(type(row[k]) is not bool for k in flags):
                raise InvalidFields(["checks"])
        rx = prescriptions.prescription(db, basis["prescription_id"], for_review=True, include_empty_instructions=True)
        items = allocation.related_items(db, basis["patient_id"], basis["prescription_id"])
        return _reconcile(db, rx, items, basis, draft_uses=draft_uses, checks=checks, non_deliveries=none)


def for_evidence(db, rx, items, *, actor, allowed):
    """Reuse the already scoped evidence snapshot. An unreadable comparison leaves the original evidence available."""
    try:
        basis = dispensing.read_basis(db, rx["patient_id"], rx["prescription_id"], actor=actor, allowed=allowed,
                                      expected_version=rx["version"])
    except (InvalidFields, Conflict):
        return {"unavailable": True, "reason": "recheck_required"}
    return _reconcile(db, rx, items, basis)
