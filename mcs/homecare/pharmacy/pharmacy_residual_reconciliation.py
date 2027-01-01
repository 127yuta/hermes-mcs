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
import pharmacy_zero_dispense_adjustments as zero_adjustments
from pharmacy_staff import require_pharmacist


_ALLOCATION_BLOCKERS = frozenset({"residual_overallocated", "residual_duplicate", "residual_allocation_unconfirmed",
                                  "residual_reserved"})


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
              registered_guard=False, historical_match=False, effective_unit=None, choice=None, period=None,
              saved_zero=()):
    original = Decimal(eff["original_total_quantity"]) if eff["original_total_quantity"] else None
    total = Decimal(eff["total_quantity"]) if eff["total_quantity"] else None
    use = draft or active
    effective_unit = effective_unit or line["unit"]
    # A reduction for this very item already counts it towards the original
    # course. A changed dose, in contrast, defines a new quantity to cover.
    reduced_supply = (not eff["regimen_changed"] and original is not None
                      and total is not None and total < original)
    matched_item = use and use["item_key"] == supply_item
    if choice and choice.get("status") == "selected":
        reduced_supply = choice["action"] == "residual_first"
        # 再計数で明細が変わった場合は、予約と現物を照合済みの有効な使用だけを認める。
        applied = (eff.get("residual_allocation") or {}).get("use_id")
        # 期間の選択は照会の残薬明細の代わりにならない。照会に明細がなければ照合を保留する。
        matched_item = bool(use and supply_item) and (choice["item_key"] == use["item_key"]
                                                     or applied is not None and not draft and applied == use["use_id"])
    required = original if reduced_supply and matched_item else total
    comparable = (not eff["conflict"] and not eff["regimen_unconfirmed"]
                  and not _ALLOCATION_BLOCKERS.intersection(reasons)
                  and not {"medication_change", "check_unit"}.intersection(reasons)
                  and (not use or use["unit"] == effective_unit))
    # A smaller supply alone cannot prove which stock was already counted.
    if (pending_answer or registered_guard and (uncertain or reduced_supply and not historical_match)
            or use and comparable and (uncertain or reduced_supply and not matched_item)):
        reasons.append("residual_item_unconfirmed")
        comparable = False
    full = bool(use and comparable and required is not None and Decimal(str(use["used_quantity"])) >= required)
    disp_days = delivery.get("days")
    # The caller has already separated validated positive quantities and explicit zeroes.
    disp_amount = Decimal(dosage._number(delivery["amount"]) or "0") if "amount" in delivery else None
    explicit_zero = disp_days == 0 or disp_amount == 0 or bool(saved_zero)
    balance = dispensing.delivery_balance(eff, use, delivery, books, required=required, unit=effective_unit,
                                          full=full, explicit_zero=explicit_zero, comparable=comparable,
                                          period=period if comparable else None)
    if saved_zero:
        balance["non_delivery_records"] = saved_zero
        if delivery and disp_days != 0 and disp_amount != 0:
            balance["delivery_reasons"] = sorted({*balance["delivery_reasons"], "zero_and_delivery"})
            balance["delivery_conflict"] = True
    reasons.extend(balance["delivery_reasons"])
    conflict = balance["delivery_conflict"]
    zero = (explicit_zero or full) and not conflict
    reduced = (_reduced(eff["original_days"], eff["days"], disp_days)
               or _reduced(eff["original_times"], eff["times"], delivery.get("times"))
               or _reduced(original, total, disp_amount if dosage._unit(delivery.get("unit")) == line["unit"] else None))
    return {"disp_days": disp_days, "double_reduction_guard": bool(active) or registered_guard or zero or conflict or reduced
            or "residual_item_unconfirmed" in reasons or bool(balance["delivery_reasons"] and use),
            "zero_delivery_check": zero, "not_dispensed": explicit_zero and not conflict, **balance}


def _line_product(line):
    return line["code_system"] or "", line["drug_code"] or line["drug_name"]


def _use_matches_line(use, line):
    """Use the duplicate-registration identity: a coded product exactly, a legacy key also by name."""
    return ((use["drug_system"], use["drug_key"]) == _line_product(line)
            or use["drug_system"] == "" and use["drug_key"] == line["drug_name"])


def _recheck_guards(registered, lines):
    """訂正前の行順を現在の行順とはみなさず、同じ製品の重複使用を防ぐ。"""
    guards = defaultdict(list)
    for use in registered:
        if use["state"] != "recheck":
            continue
        if use["line_key"] is not None:
            guards[use["line_key"]].append(use)
        else:
            for line in lines:
                if _use_matches_line(use, line):
                    guards[line["line_key"]].append(use)
    return guards


def _course(raw, eff, active, assessment, reasons):
    # The count and suggested_end are never course boundaries. A suggested duration
    # may be used for comparison only when the saved dose and unit still prove it.
    days = active and active["suggested_days"]
    if days and (reasons or assessment.day_reason(days)
                 or Decimal(str(raw["daily_quantity"])) * days != Decimal(str(active["used_quantity"]))):
        days = None
    planned, start, end = assessment.planned_period()
    if _ALLOCATION_BLOCKERS.intersection(reasons):
        planned, start, end = None, None, None
    return {"line_key": eff["line_key"], "position": eff["position"], "original_days": eff["original_days"],
            "effective_days": eff["days"], "active_days": days,
            "use_id": active and active["use_id"], "planned_days": planned, "started_on": start, "ended_on": end,
            **({"course_decision": assessment.course_decision} if assessment.course_decision else {}),
            "allocation": assessment.effective.get("residual_allocation")}


def _historical_reductions(rx, original, courses, guards, active, refs):
    """同じ処方の同じ残薬明細を根拠に、使用量と同じだけ減った薬を履歴の照合に回す。"""
    supplies, candidates = {}, {}
    for line, assessment in zip(original["lines"], courses, strict=True):
        key, eff = line["line_key"], assessment.effective
        supply = followup.matched_inquiry(refs, line, eff.get("supply_inquiry_id"))
        supplies[key] = supply
        guarded = guards.get(key, ())
        if (not supply or key in active or len(guarded) != 1 or line["ordinal"] in refs["pending"]
                or refs["uncertain"].get(line["ordinal"], set()) - {eff.get("supply_inquiry_id")}
                or eff["conflict"] or eff["regimen_changed"] or eff["regimen_unconfirmed"]):
            continue
        use = guarded[0]
        sent = supply["sent_prescription_version"]
        if (use["reasons"] != ["target_changed"] or supply["residual_item_key"] != use["item_key"]
                or not (supply["prescription_id"] == supply["reflected_prescription_id"] == rx["prescription_id"])
                or not positive(sent) or sent >= rx["version"] or not positive(use["prescription_version"])
                or use["prescription_version"] >= rx["version"]):
            continue
        if eff["original_total_quantity"] and eff["total_quantity"]:
            total = Decimal(eff["original_total_quantity"])
            reduction = total - Decimal(eff["total_quantity"])
            if 0 < reduction < total and Decimal(str(use["used_quantity"])) == reduction:
                candidates[key] = use, sent, total
    return supplies, candidates


def _reconcile(db, rx, items, basis, courses, *, draft_uses=(), checks=(), non_deliveries=()):
    original = basis["original_prescription"]
    entered = {r["line_key"]: r for r in basis["entered_values"]}
    confirmed = _bound(checks, original["lines"], "checks")
    regimen.check_regimen(courses, original["lines"], entered=entered, checks=confirmed)
    regimen.check_holds(db, rx["patient_id"], courses)
    drafts = allocation.drafts(db, rx, original, items, draft_uses, courses=courses)
    registered, origins = allocation.registered(db, rx, original, items, courses=courses)
    by_item = {row["item_key"]: row for row in items}
    active = {u["line_key"]: u for u in registered if u["state"] == "active"}
    pending = {u["line_key"]: u for u in drafts if u["state"] == "draft"}
    guards = _recheck_guards(registered, original["lines"])
    recheck_reasons = defaultdict(set)
    for use in (*registered, *drafts):
        if use["state"] == "recheck":
            recheck_reasons[use["line_key"]].update({"name_only", "check_unit"} & set(use["reasons"]))
    deliveries = {r["line_key"]: r for r in basis["explicit_deliveries"]}
    none = _bound(non_deliveries, original["lines"], "explicit_deliveries")
    if deliveries.keys() & none.keys():
        raise InvalidFields(["explicit_deliveries"])
    deliveries.update(none)
    saved_zero = zero_adjustments.saved_non_deliveries(db, rx, original["lines"])
    records = defaultdict(list)
    for book in basis["dispensing_records"]:
        records[book["line_key"]].append(book)
    refs = followup.references(db, rx, basis, by_item, registered)
    supplies, candidates = _historical_reductions(rx, original, courses, guards, active, refs)
    historical = allocation.historical_targets(db, rx, original, origins, candidates)
    lines = []
    for raw, line, assessment in zip(rx["lines"], original["lines"], courses, strict=True):
        eff = assessment.effective
        key = line["line_key"]
        use, draft, delivery = active.get(key), pending.get(key), deliveries.get(key, {})
        checked = confirmed.get(key, {})
        reasons = [reason for reason in ("name_only", "check_unit") if reason in recheck_reasons[key]]
        guarded = guards.get(key, ())
        if any("name_only" in u["reasons"] for u in guarded) and "name_only" not in reasons:
            reasons.insert(0, "name_only")
        reasons += assessment.reasons
        course = _course(raw, eff, use, assessment, reasons)
        item = by_item[(draft or use)["item_key"]] if use or draft else None
        supply = supplies[key]
        supply_item = supply and supply["residual_item_key"]
        inquiry = supply if (supply and supply["kind"] == "inquiry" and supply["inquiry_id"] == eff["applied_inquiry_id"]
                             and (not supply_item or not item or supply_item == item["item_key"])) else None
        uncertain = refs["uncertain"].get(line["ordinal"], set()) - {eff.get("supply_inquiry_id")}
        # 照会と元の明細が一致しても、旧版の使用は今回の日数や全量残の計算に使わない。
        prior = historical.get(key)
        pending_answer = line["ordinal"] in refs["pending"]
        matched = prior is not None
        if matched:
            prior["resolved_line_key"] = key
        actual = assessment.lines[-1]
        unit = (actual.get("dosage") or {}).get("unit") or actual.get("quantity_unit") or actual.get("total_unit")
        period = None
        if "delivery_periods" in delivery and not assessment.day_reason():
            choice = assessment.course_decision
            if not choice or choice["status"] == "selected":
                period = choice["supply"] if choice else eff
        comparison = _delivery(line, eff, use, draft, delivery, records[key], period=period,
                               effective_unit=unit, choice=assessment.course_decision, saved_zero=saved_zero.get(key),
                               reasons=reasons, supply_item=supply_item, uncertain=uncertain,
                               pending_answer=pending_answer, registered_guard=bool(guarded), historical_match=matched)
        review = followup.review(refs, basis["original_instructions"]["status"], eff, inquiry=inquiry, item=item,
                                 delivery=delivery, checked=checked, books=[b for b in records[key] if not b["recheck_required"]],
                                 comparison=comparison,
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
