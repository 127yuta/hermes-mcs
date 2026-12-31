"""処方・照会・調剤の5層と残薬の使用を読み、交付量と服用予定を独立に照合する。"""
from collections import defaultdict
from contextlib import nullcontext
from decimal import Decimal
import json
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


def _quantity_per_count(line, eff, count_field):
    """Convert delivery days or PRN counts only when the effective total still proves the dose."""
    amount = line.get("amount")
    if not amount:
        return None
    try:
        written = Decimal(str(amount))
        ratios = []
        for total, count in ((eff.get("total_quantity"), eff.get(count_field)),
                             (eff.get("original_total_quantity"), eff.get("original_" + count_field))):
            if total and type(count) is int and count > 0:
                ratios.append(Decimal(total) / count)
            else:
                ratios.append(None)
    except (TypeError, ValueError, ArithmeticError):
        return None
    current, original = ratios
    if eff.get("regimen_changed"):
        return current
    if current is not None and original is not None and current != original:
        return None
    dose = current if current is not None else original
    return dose if dose == written else None


def _count_quantity(row, line, eff, count_field):
    count = row.get(count_field) if count_field else None
    if type(count) is int and count > 0:
        dose = _quantity_per_count(line, eff, count_field)
        return (dose * count, "") if dose is not None else (None, count_field)
    return None, "missing"


def _source_quantity(source, line):
    """Use the quantity actually recorded in a dispensing book, including its amount basis."""
    if not isinstance(source, dict):
        return None
    if {"quantity", "amount", "amount_basis", "unit"}.intersection(source.get("unknown_reasons") or ()):
        return None
    number = dosage._number(source.get("amount", ""))
    if not number or dosage._unit(source.get("unit")) != line["unit"]:
        return None
    amount = Decimal(number)
    quantity = source.get("quantity")
    if type(quantity) is not int or quantity <= 0:
        return None
    basis = source.get("amount_basis")
    unit = source.get("quantity_unit")
    if basis == "daily" and unit == "日分" or basis == "single" and unit == "回分":
        return amount * quantity
    if basis == "total" and unit == "調剤" and quantity == 1:
        return amount
    return None


def _row_quantity(row, line, eff, *, explicit=False):
    """Read a positive delivery as the same product quantity, never from an incompatible unit."""
    count_field = {"regular": "days", "prn": "times"}.get(line.get("line_kind"))
    count_quantity, count_reason = _count_quantity(row, line, eff, count_field)
    if explicit and "amount" in row:
        if dosage._unit(row.get("unit")) != line["unit"]:
            return None, "unit"
        number = dosage._number(row["amount"])
        if not number:
            return None, "amount"
        amount = Decimal(number)
        if count_quantity is not None and count_quantity != amount:
            return None, "inconsistent"
        return amount, ""
    if not explicit:
        source = row.get("source")
        recorded = _source_quantity(source, line)
        if recorded is not None:
            return recorded, ""
        if isinstance(source, dict) and "amount_basis" in source:
            return None, "missing"
    return (count_quantity, "") if count_quantity is not None else (None, count_reason)


def _identity_value(value):
    if isinstance(value, str):
        text = value.strip(" 　")
        number = dosage._number(text)
        if number:
            return Decimal(number)
        return " ".join(text.split())
    if type(value) in (int, float):
        return Decimal(str(value))
    return value


def _in_recorded_period(date, line, eff):
    """Exclude only a fill dated after every written or effective course could have ended."""
    if not isinstance(date, str) or not date:
        return True
    ends = [end for end in (line.get("ended_on"), eff.get("ended_on")) if end]
    return not ends or date <= max(ends)


def _book_identities(book):
    source = book.get("source") or {}
    if not isinstance(source, dict):
        source = {}
    try:
        exact_source = json.dumps(source, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        exact_source = repr(sorted(source.items()))
    product = tuple(_identity_value(source.get(key))
                    for key in ("code_type", "drug_code", "drug_name", "strength", "form", "potency"))
    measure = tuple(_identity_value(source.get(key))
                    for key in ("quantity", "quantity_unit", "amount", "unit", "amount_basis", "usage"))
    exact = (book.get("dispensed_on"), book.get("source_position"), book.get("days"), exact_source)
    physical = (book.get("dispensed_on"), book.get("days"), product, measure)
    return exact, physical


def _quantity_review(line, eff, use, delivery, books, *, comparable, required, explicit_zero):
    """Compare residual use and positive delivery without counting one confirmed delivery twice."""
    empty = {"delivery_quantity_state": None, "delivery_quantity_detail": None}
    if not use or not comparable:
        return empty, False
    try:
        used = Decimal(str(use["used_quantity"]))
    except (TypeError, ValueError, ArithmeticError):
        return {**empty, "delivery_quantity_state": "unconfirmed", "delivery_quantity_detail": "missing"}, False

    def text(value):
        return None if value is None else format(value.normalize(), "f")

    def outcome(state, detail, delivered=None, total=None):
        return {**empty, "delivery_quantity_state": state, "delivery_quantity_detail": detail,
                "delivery_quantity": {"used": text(used), "delivered": text(delivered),
                                      "required": text(required), "unit": line["unit"], "total": text(total)}}
    if required is None:
        positive = bool(delivery and not explicit_zero) or any(
            book.get("source") and _in_recorded_period(book.get("dispensed_on"), line, eff) for book in books)
        return (outcome("unconfirmed", "missing"), False) if positive else (empty, False)
    positive_books, seen_exact, seen_physical = [], set(), set()
    unknown_book = duplicate_unclear = book_evidence = False
    for book in books:
        if not book.get("source") or not _in_recorded_period(book.get("dispensed_on"), line, eff):
            continue
        book_evidence = True
        exact, physical = _book_identities(book)
        if exact in seen_exact:
            continue
        if physical in seen_physical:
            duplicate_unclear = True
            continue
        seen_exact.add(exact)
        seen_physical.add(physical)
        quantity, _reason = _row_quantity(book, line, eff)
        if quantity is None:
            unknown_book = True
        elif quantity > 0:
            positive_books.append({"quantity": quantity, "days": book.get("days"), "times": book.get("times")})
    explicit_quantity = None
    explicit_reason = ""
    if delivery and not explicit_zero:
        explicit_quantity, explicit_reason = _row_quantity(delivery, line, eff, explicit=True)
    states, delivered = [], None
    conflict = False
    details = []
    if unknown_book:
        states.append("unconfirmed")
        details.append("missing")
    if duplicate_unclear:
        states.append("unconfirmed")
        details.append("ambiguous")
    if delivery and not explicit_zero:
        if explicit_quantity is None:
            states.append("unconfirmed")
            details.append("unit" if explicit_reason == "unit" else
                           "inconsistent" if explicit_reason == "inconsistent" else "missing")
        else:
            # A positive entry normally describes the current split. When its count and
            # quantity are indistinguishable from a saved fact, do not silently decide
            # whether it is a re-read of that fact or another identical split.
            duplicate = any(fact["quantity"] == explicit_quantity
                            and fact.get("days") == delivery.get("days") and fact.get("times") == delivery.get("times")
                            for fact in positive_books)
            if duplicate:
                duplicate_unclear = True
                states.append("unconfirmed")
                details.append("ambiguous")
            else:
                positive_books.append({"quantity": explicit_quantity, "days": delivery.get("days"),
                                       "times": delivery.get("times")})
    if positive_books and not unknown_book:
        delivered = sum((fact["quantity"] for fact in positive_books), Decimal(0))
    if explicit_zero and delivery:
        delivered = (delivered or Decimal(0))
    positive_evidence = bool(delivery and not explicit_zero) or book_evidence
    if use["unit"] != line["unit"]:
        if positive_evidence:
            return outcome("unconfirmed", "unit"), False
        return empty, False
    detail = next((name for name in ("unit", "inconsistent", "missing", "ambiguous") if name in details), None)
    if delivered is None and not (used >= required and positive_evidence):
        return (outcome("unconfirmed", detail), False) if states else (empty, False)
    total = used + (delivered or Decimal(0))
    if used >= required and positive_evidence:
        states.append("overlap")
        conflict = True
    elif "unconfirmed" not in states and total > required:
        states.append("excess")
        conflict = True
    elif "unconfirmed" not in states and total < required:
        states.append("split_incomplete" if len(positive_books) > 1 else "shortage")
    state = next((name for name in ("overlap", "unconfirmed", "excess", "split_incomplete", "shortage")
                  if name in states), "matched")
    return outcome(state, detail, delivered, total), conflict


def _delivery(line, eff, active, draft, delivery, books, *, reasons, supply_item, uncertain, pending_answer,
              registered_guard=False, historical_match=False):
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
    full = bool(comparable and (not reduced_supply or matched_item) and required is not None
                and use["unit"] == line["unit"] and Decimal(str(use["used_quantity"])) >= required)
    # A smaller supply alone cannot prove which stock was already counted.
    if (pending_answer or registered_guard and (uncertain or reduced_supply and not historical_match)
            or comparable and (uncertain or reduced_supply and not matched_item)):
        reasons.append("residual_item_unconfirmed")
        full = False
    # An unidentified use or unanswered supply question is evidence, but it is not
    # a comparable allocation of this line. Never subtract it from the delivery.
    quantity_comparable = bool(comparable and (not reduced_supply or matched_item)
                               and "residual_item_unconfirmed" not in reasons)
    disp_days = delivery.get("days")
    # The caller has already separated validated positive quantities and explicit zeroes.
    disp_amount = Decimal(dosage._number(delivery["amount"]) or "0") if "amount" in delivery else None
    explicit_zero = disp_days == 0 or disp_amount == 0
    period_books = [b for b in books if _in_recorded_period(b.get("dispensed_on"), line, eff)]
    missing = any(b["not_dispensed"] for b in period_books)
    recorded = any(b["source"] for b in period_books)
    quantity, quantity_conflict = _quantity_review(
        line, eff, use, delivery, period_books, comparable=quantity_comparable,
        required=required, explicit_zero=explicit_zero)
    zero_positive = explicit_zero and recorded
    conflict = ((missing and (recorded or bool(delivery) and not explicit_zero)) or zero_positive
                or quantity_conflict)
    zero = (full or explicit_zero or (missing and not conflict)) and not conflict
    reduced = (_reduced(eff["original_days"], eff["days"], disp_days)
               or _reduced(eff["original_times"], eff["times"], delivery.get("times"))
               or _reduced(original, total, disp_amount if dosage._unit(delivery.get("unit")) == line["unit"] else None))
    return {"disp_days": disp_days, "double_reduction_guard": bool(active) or registered_guard or zero or conflict or reduced
            or "residual_item_unconfirmed" in reasons,
            "zero_delivery_check": zero, "not_dispensed": explicit_zero and not conflict or (missing and not conflict),
            "delivery_conflict": conflict, "zero_positive_conflict": zero_positive, **quantity}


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
    return {"line_key": eff["line_key"], "position": eff["position"], "original_days": eff["original_days"],
            "effective_days": eff["days"], "active_days": days,
            "use_id": active and active["use_id"], "planned_days": planned, "started_on": start, "ended_on": end,
            **({"course_decision": assessment.course_decision} if assessment.course_decision else {}),
            "allocation": None}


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
    registered, origins = allocation.registered(db, rx, original, items, courses=courses)
    by_item = {row["item_key"]: row for row in items}
    drafts = allocation.drafts(db, rx, original, items, draft_uses, courses=courses)
    active = {}
    for row in registered:
        if row["state"] != "active":
            continue
        current = active.get(row["line_key"])
        if current is None or (current["prescription_id"] != rx["prescription_id"] and row["prescription_id"] == rx["prescription_id"]):
            active[row["line_key"]] = row
    pending = {u["line_key"]: u for u in drafts if u["state"] == "draft"}
    guards = _recheck_guards(registered, original["lines"])
    recheck_reasons = defaultdict(set)
    for use in (*registered, *drafts):
        if use["state"] == "recheck":
            key = use.get("linked_line_key") or use["line_key"]
            recheck_reasons[key].update({"name_only", "check_unit", "linked_use_conflict"} & set(use["reasons"]))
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
    supplies, candidates = _historical_reductions(rx, original, courses, guards, active, refs)
    historical = allocation.historical_targets(db, rx, original, origins, candidates)
    lines = []
    for raw, line, assessment in zip(rx["lines"], original["lines"], courses, strict=True):
        eff = assessment.effective
        key = line["line_key"]
        use, draft, delivery = active.get(key), pending.get(key), deliveries.get(key, {})
        if use and draft and use["prescription_id"] != rx["prescription_id"] and use["item_key"] != draft["item_key"]:
            use = None
        checked = confirmed.get(key, {})
        reasons = [reason for reason in ("name_only", "check_unit", "linked_use_conflict") if reason in recheck_reasons[key]]
        guarded = guards.get(key, ())
        if any("name_only" in u["reasons"] for u in guarded) and "name_only" not in reasons:
            reasons.insert(0, "name_only")
        reasons += assessment.reasons
        course = _course(raw, eff, use, assessment, reasons)
        item = by_item[(use or draft)["item_key"]] if use or draft else None
        linked_inquiry = use and use.get("linked_inquiry_id")
        supply = supplies[key] or (linked_inquiry and followup.matched_inquiry(refs, line, linked_inquiry))
        supply_item = supply and supply["residual_item_key"]
        inquiry = supply if (supply and supply["kind"] == "inquiry"
                             and supply["inquiry_id"] in {eff["applied_inquiry_id"], linked_inquiry}
                             and (not supply_item or not item or supply_item == item["item_key"])) else None
        uncertain = refs["uncertain"].get(line["ordinal"], set()) - {eff.get("supply_inquiry_id"), linked_inquiry}
        # 照会と元の明細が一致しても、旧版の使用は今回の日数や全量残の計算に使わない。
        prior = historical.get(key)
        pending_answer = line["ordinal"] in refs["pending"]
        matched = prior is not None
        if matched:
            prior["resolved_line_key"] = key
        comparison = _delivery(line, eff, use, draft, delivery, records[key],
                               reasons=reasons, supply_item=supply_item, uncertain=uncertain,
                               pending_answer=pending_answer, registered_guard=bool(guarded), historical_match=matched)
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
