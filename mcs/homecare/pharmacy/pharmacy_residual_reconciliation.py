"""処方・照会・調剤の5層と残薬の使用を読み、交付量と服用予定を独立に照合する。"""
from collections import defaultdict
from contextlib import nullcontext
from datetime import date
from decimal import Decimal
import re

from homecare_records import InvalidFields, require_same_version
from homecare_store import Conflict, read_snapshot
from mcs_util import payload_hash, positive
import pharmacy_dosage as dosage
from pharmacy_medication_changes import load_courses
import pharmacy_medication_review as medication
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_allocation as allocation
import pharmacy_residual_dispensing as dispensing
import pharmacy_residual_followup as followup
import pharmacy_residual_regimen as regimen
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


def _reduced(original, effective, delivered):
    baseline = effective if effective is not None else original
    return (original is not None and effective is not None and effective < original
            or baseline is not None and delivered is not None and delivered < baseline)


def _delivery(line, eff, active, draft, delivery, books, *, held, inquiry):
    original = Decimal(eff["original_total_quantity"]) if eff["original_total_quantity"] else None
    total = Decimal(eff["total_quantity"]) if eff["total_quantity"] else None
    use = active or draft
    # A reduction for this very item already counts it towards the original
    # course. A changed dose, in contrast, defines a new quantity to cover.
    required = total
    if (inquiry and inquiry["residual_item_key"] and not eff["regimen_changed"]
            and original is not None and total is not None and total < original):
        required = original
    full = bool(use and not held and not eff["conflict"] and not eff["regimen_unconfirmed"]
                and required is not None and use["unit"] == line["unit"] and Decimal(str(use["used_quantity"])) >= required)
    disp_days = delivery.get("days")
    # The caller has already separated validated positive quantities and explicit zeroes.
    disp_amount = Decimal(dosage._number(delivery["amount"]) or "0") if "amount" in delivery else None
    explicit_zero = disp_days == 0 or disp_amount == 0
    missing = any(b["not_dispensed"] for b in books)
    recorded = any(b["source"] for b in books)
    conflict = (missing and (recorded or bool(delivery) and not explicit_zero)) or (recorded and explicit_zero)
    zero = full or explicit_zero or (missing and not conflict)
    reduced = (_reduced(eff["original_days"], eff["days"], disp_days)
               or _reduced(eff["original_times"], eff["times"], delivery.get("times"))
               or _reduced(original, total, disp_amount if dosage._unit(delivery.get("unit")) == line["unit"] else None))
    return {"disp_days": disp_days, "double_reduction_guard": bool(active) or zero or conflict or reduced,
            "zero_delivery_check": zero, "not_dispensed": explicit_zero or (missing and not conflict),
            "delivery_conflict": conflict}


def _planned_period(courses, refs, eff):
    """Keep the source's confirmed course through a reduction, then consider the reflected course."""
    if eff["conflict"]:
        return None, None, None
    # An in-place correction only has one current row. Its sent edition can still
    # establish the period, while holds must be checked against the current row.
    confirmed = eff["sent_period"]
    for pid, ordinal in refs:
        rx = courses[pid]
        raw = rx["lines"][ordinal - 1]
        if raw.get("unreadable_direction") or rx.get("unreadable_targets"):
            return None, None, None
        confirmed = confirmed or regimen.confirmed_period(rx, raw)
    period = confirmed or eff
    return period["days"], period["started_on"], period["ended_on"]


def _periods(db, rx, effective):
    """Check both ends of the inquiry regardless of which prescription is selected."""
    pairs = {eff["line_key"]: ((eff["source_prescription_id"], eff["source_ordinal"]),
                               (eff["effective_prescription_id"], eff["effective_ordinal"]))
             for eff in effective}
    related = {pid for pair in pairs.values() for pid, _ in pair} - {rx["prescription_id"]}
    courses = load_courses(db, rx["patient_id"], related)
    courses[rx["prescription_id"]] = rx
    periods, targets, windows = {}, {}, {}
    for eff in effective:
        key = eff["line_key"]
        periods[key] = _planned_period(courses, pairs[key], eff)
        _, start, end = periods[key]
        for ref in pairs[key]:
            targets[ref] = key
            windows[ref] = start or courses[ref[0]]["issued_on"], end or date.max.isoformat()
    held = {targets[ref] for ref in medication.blocked_courses(db, rx["patient_id"], windows)}
    return periods, held


def _course(raw, eff, active, daily, period):
    # The count and suggested_end are never course boundaries. A suggested duration
    # may be used for comparison only when the saved dose and unit still prove it.
    days = active and active["suggested_days"]
    if days and (not daily or Decimal(str(raw["daily_quantity"])) * days != Decimal(str(active["used_quantity"]))):
        days = None
    planned, start, end = period
    return {"line_key": eff["line_key"], "position": eff["position"], "original_days": eff["original_days"],
            "effective_days": eff["days"], "active_days": days,
            "use_id": active and active["use_id"], "planned_days": planned, "started_on": start, "ended_on": end,
            "allocation": None}


def _reconcile(db, rx, items, basis, *, draft_uses=(), checks=(), non_deliveries=()):
    original = basis["original_prescription"]
    effective = basis["effective_after_inquiry"]["lines"]
    entered = {r["line_key"]: r for r in basis["entered_values"]}
    confirmed = _bound(checks, original["lines"], "checks")
    blocked = regimen.conversion_blocks(original["lines"], effective, entered=entered, checks=confirmed)
    registered = allocation.registered(db, rx, original, items)
    drafts = allocation.drafts(db, rx, original, items, draft_uses, blocked=blocked)
    active = {u["line_key"]: u for u in registered if u["state"] == "active"}
    pending = {u["line_key"]: u for u in drafts if u["state"] == "draft"}
    check_units = {u["line_key"] for u in (*registered, *drafts) if u["state"] == "recheck" and "check_unit" in u["reasons"]}
    by_item = {row["item_key"]: row for row in items}
    deliveries = {r["line_key"]: r for r in basis["explicit_deliveries"]}
    none = _bound(non_deliveries, original["lines"], "explicit_deliveries")
    if deliveries.keys() & none.keys():
        raise InvalidFields(["explicit_deliveries"])
    deliveries.update(none)
    records = defaultdict(list)
    for book in basis["dispensing_records"]:
        if not book["recheck_required"]:
            records[book["line_key"]].append(book)
    refs = followup.references(db, rx, basis, by_item, active.values())
    periods, held = _periods(db, rx, effective)
    lines = []
    for raw, line, eff, reason in zip(rx["lines"], original["lines"], effective, residuals.day_reasons(rx), strict=True):
        key = line["line_key"]
        use, draft, delivery = active.get(key), pending.get(key), deliveries.get(key, {})
        checked = confirmed.get(key, {})
        reasons = []
        if key in check_units:
            reasons.append("check_unit")
        if key in held:
            reasons.append("medication_change")
        reasons.extend(blocked.get(line["ordinal"], ()))
        course = _course(raw, eff, use, not (reason or reasons),
                         (None, None, None) if key in held else periods[key])
        item = by_item[(use or draft)["item_key"]] if use or draft else None
        inquiry = followup.matched_inquiry(refs, line, eff, item)
        comparison = _delivery(line, eff, use, draft, delivery, records[key], held=key in held, inquiry=inquiry)
        review = followup.review(refs, basis["original_instructions"]["status"], eff, inquiry=inquiry, item=item,
                                 delivery=delivery, checked=checked, books=records[key], comparison=comparison,
                                 registered=bool(use), reasons=reasons)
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
