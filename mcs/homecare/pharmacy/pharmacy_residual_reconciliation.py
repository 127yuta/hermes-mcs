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
import pharmacy_residual_regimen as regimen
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


def _delivery(line, eff, active, draft, delivery, books, *, reasons, supply_item, uncertain, pending_answer,
              registered_guard=False):
    original = Decimal(eff["original_total_quantity"]) if eff["original_total_quantity"] else None
    total = Decimal(eff["total_quantity"]) if eff["total_quantity"] else None
    use = active or draft
    # A reduction for this very item already counts it towards the original
    # course. A changed dose, in contrast, defines a new quantity to cover.
    reduced_supply = (not eff["regimen_changed"] and original is not None
                      and total is not None and total < original)
    matched_item = use and use["item_key"] == supply_item
    required = original if reduced_supply and matched_item else total
    comparable = use and not eff["conflict"] and not eff["regimen_unconfirmed"] and "medication_change" not in reasons
    full = bool(comparable and required is not None and use["unit"] == line["unit"] and Decimal(str(use["used_quantity"])) >= required)
    # A smaller supply alone cannot prove which stock was already counted.
    if (pending_answer or registered_guard and (uncertain or reduced_supply)
            or comparable and (uncertain or reduced_supply and not matched_item)):
        reasons.append("residual_item_unconfirmed")
        full = False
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
    return {"disp_days": disp_days, "double_reduction_guard": bool(active) or registered_guard or zero or conflict or reduced
            or "residual_item_unconfirmed" in reasons,
            "zero_delivery_check": zero, "not_dispensed": explicit_zero or (missing and not conflict),
            "delivery_conflict": conflict}


def _line_product(line):
    return line["code_system"] or "", line["drug_code"] or line["drug_name"]


def _use_matches_line(use, line):
    """Use the duplicate-registration identity: a coded product exactly, a legacy key also by name."""
    return ((use["drug_system"], use["drug_key"]) == _line_product(line)
            or use["drug_system"] == "" and use["drug_key"] == line["drug_name"])


def _coded_use_matches_line(use, line):
    return bool(line["drug_code"] and use["drug_system"] == line["code_system"] and use["drug_key"] == line["drug_code"])


def _rebind_use(use, target, item):
    # This payload exposes the resolved allocation. The stored use keeps its original edition and digest.
    use.update(line_key=target["line_key"], line_no=target["ordinal"], rp_no=target["rp_no"])
    reasons = [reason for reason in use["reasons"] if reason not in {"target_changed", "check_unit"}]
    if use["unit"] != item["unit"] or not target["unit"] or target["unit"] != item["unit"]:
        index = reasons.index("check_balance") if "check_balance" in reasons else len(reasons)
        reasons.insert(index, "check_unit")
    use["reasons"] = reasons
    use["state"] = "recheck" if reasons else "active"


def _reallocate_product_uses(registered, lines, items):
    """Rebind a coded use only when the corrected edition has one matching product line."""
    occupied = {use["line_key"] for use in registered if use["cancelled_at"] is None and use["line_key"]}
    valid = {use["line_key"] for use in registered if use["state"] == "active" and use["line_key"]}
    movable, unresolved, wanted = [], set(), defaultdict(list)
    for use in registered:
        if (use["cancelled_at"] is not None or use["line_key"] is not None or "target_changed" not in use["reasons"]
                or {"name_only", "item_version_unknown"} & set(use["reasons"])):
            continue
        matches = [line for line in lines if _coded_use_matches_line(use, line)]
        if matches:
            movable.append((use, matches))
    for use, matches in movable:
        if len(matches) == 1:
            wanted[matches[0]["line_key"]].append((use, matches[0]))
        else:
            unresolved.update(line["line_key"] for line in matches)
    for key, pairs in wanted.items():
        if len(pairs) == 1 and key not in occupied:
            use, target = pairs[0]
            _rebind_use(use, target, items[use["item_key"]])
        else:
            unresolved.add(key)
    return unresolved - valid


def _name_only_guards(registered, lines):
    """Keep the duplicate-use guard after an edit, without moving the recorded quantity."""
    keys, unresolved = set(), []
    for use in registered:
        if use["cancelled_at"] is not None or "name_only" not in use["reasons"]:
            continue
        if use["line_key"] is not None:
            keys.add(use["line_key"])
        else:
            unresolved.append(use)
    # Match the product (or a legacy uncoded name) exactly as in residuals._plan.
    # A corrected line can move, and its old ordinal can now belong to a different drug.
    for line in lines:
        if any(_use_matches_line(use, line) for use in unresolved):
            keys.add(line["line_key"])
    return keys


def _course(raw, eff, active, assessment, reasons):
    # The count and suggested_end are never course boundaries. A suggested duration
    # may be used for comparison only when the saved dose and unit still prove it.
    days = active and active["suggested_days"]
    if days and (reasons or assessment.day_reason(days)
                 or Decimal(str(raw["daily_quantity"])) * days != Decimal(str(active["used_quantity"]))):
        days = None
    planned, start, end = assessment.planned_period()
    return {"line_key": eff["line_key"], "position": eff["position"], "original_days": eff["original_days"],
            "effective_days": eff["days"], "active_days": days,
            "use_id": active and active["use_id"], "planned_days": planned, "started_on": start, "ended_on": end,
            "allocation": None}


def _reconcile(db, rx, items, basis, courses, *, draft_uses=(), checks=(), non_deliveries=()):
    original = basis["original_prescription"]
    entered = {r["line_key"]: r for r in basis["entered_values"]}
    confirmed = _bound(checks, original["lines"], "checks")
    regimen.check_regimen(courses, original["lines"], entered=entered, checks=confirmed)
    regimen.check_holds(db, rx["patient_id"], courses)
    registered = allocation.registered(db, rx, original, items)
    by_item = {row["item_key"]: row for row in items}
    unresolved_product = _reallocate_product_uses(registered, original["lines"], by_item)
    drafts = allocation.drafts(db, rx, original, items, draft_uses, courses=courses)
    active = {u["line_key"]: u for u in registered if u["state"] == "active"}
    pending = {u["line_key"]: u for u in drafts if u["state"] == "draft"}
    name_only_keys = _name_only_guards(registered, original["lines"])
    recheck_reasons = defaultdict(set)
    for use in (*registered, *drafts):
        if use["state"] == "recheck":
            recheck_reasons[use["line_key"]].update({"name_only", "check_unit"} & set(use["reasons"]))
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
    lines = []
    for raw, line, assessment in zip(rx["lines"], original["lines"], courses, strict=True):
        eff = assessment.effective
        key = line["line_key"]
        use, draft, delivery = active.get(key), pending.get(key), deliveries.get(key, {})
        checked = confirmed.get(key, {})
        reasons = [reason for reason in ("name_only", "check_unit") if reason in recheck_reasons[key]]
        name_only_guard = key in name_only_keys
        if name_only_guard and "name_only" not in reasons:
            reasons.insert(0, "name_only")
        reasons += assessment.reasons
        course = _course(raw, eff, use, assessment, reasons)
        item = by_item[(use or draft)["item_key"]] if use or draft else None
        supply = followup.matched_inquiry(refs, line, eff.get("supply_inquiry_id"))
        supply_item = supply and supply["residual_item_key"]
        inquiry = supply if (supply and supply["kind"] == "inquiry" and supply["inquiry_id"] == eff["applied_inquiry_id"]
                             and (not supply_item or not item or supply_item == item["item_key"])) else None
        uncertain = refs["uncertain"].get(line["ordinal"], set()) - {eff.get("supply_inquiry_id")}
        comparison = _delivery(line, eff, use, draft, delivery, records[key],
                               reasons=reasons, supply_item=supply_item, uncertain=uncertain,
                               pending_answer=line["ordinal"] in refs["pending"],
                               registered_guard=name_only_guard or key in unresolved_product)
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
        basis, courses = dispensing.read_with_courses(
            db, patient_id, prescription_id, actor=actor, allowed=allowed, expected_version=expected_version,
            entered_values=entered_values, explicit_deliveries=deliveries, paper_source=paper_source)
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
        return _reconcile(db, rx, items, basis, courses, draft_uses=draft_uses, checks=checks, non_deliveries=none)


def for_evidence(db, rx, items, *, actor, allowed):
    """Reuse the already scoped evidence snapshot. An unreadable comparison leaves the original evidence available."""
    try:
        basis, courses = dispensing.read_with_courses(
            db, rx["patient_id"], rx["prescription_id"], actor=actor, allowed=allowed, expected_version=rx["version"])
    except (InvalidFields, Conflict):
        return {"unavailable": True, "reason": "recheck_required"}
    return _reconcile(db, rx, items, basis, courses)
