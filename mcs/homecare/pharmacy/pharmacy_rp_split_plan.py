"""残薬の交付案と照会後の処方日数を分け、元の薬に戻れる剤分離案を組み立てる。"""
from copy import deepcopy
from datetime import datetime
from fractions import Fraction

from homecare_records import InvalidFields
from mcs_util import positive
from pharmacy_directions import check_supplements
from pharmacy_dose_schedule import fits_calendar_days
import pharmacy_expected as expected
from pharmacy_instruction_complex import COMPLEX_KINDS, clean_complex
import pharmacy_instructions as instructions
from pharmacy_paper_lifecycle import clean_paper_origin
from pharmacy_prescriptions import LINE_FIELDS, MAX_LINES, period_end
from pharmacy_residuals import day_reasons
import pharmacy_rp as rp


def _require(condition, field):
    if not condition:
        raise InvalidFields([field])


def _matches(record, rx, **extra):
    keys = dict(patient_id=rx["patient_id"], prescription_id=rx["prescription_id"], **extra)
    return all(positive(value) and positive(record[k]) and record[k] == value for k, value in keys.items())


def _recorded(value):
    try:
        return bool(isinstance(value, str) and len(value) >= 16 and value[10] == "T" and datetime.fromisoformat(value))
    except ValueError:
        return False


def _days(rx, edits, answer):
    if answer is None:
        return {}
    _require(positive(answer["inquiry_id"]) and answer["status"] == "sent" and _recorded(answer["answered_at"])
             and _matches(answer, rx, version=answer["expected_version"], sent_prescription_version=rx["version"]), "answer")
    days = answer["days_by_line"]
    _require(isinstance(days, dict) and days, "answer.targets")
    changed = {}
    for pos, size in days.items():
        _require(positive(pos) and pos <= len(rx["lines"]), "answer.targets")
        line = rx["lines"][pos - 1]
        _require(line["line_kind"] == "regular" and positive(line["days"])
                 and positive(size) and size <= line["days"] <= 999, f"lines.{pos}.days")
        if size != line["days"]:
            _require(pos in edits, "answer.targets")
            changed[pos] = size
    return changed


# 指示のない行でも、用法と備考の自由文まで暦日の照合にかけるための連日指示。
_DAILY = {"status": "confirmed", "value": {"pattern": "daily"}}


def _daily_course(rx, pos, supply):
    """元の期間と今回分の期間の両方で、間隔・周期・未転記の日程がない連日の定期か。"""
    line = dict(rx["lines"][pos - 1], **supply)
    lines = [line if n == pos else row for n, row in enumerate(rx["lines"], 1)]
    return (not day_reasons(rx)[pos - 1] and not day_reasons(dict(rx, lines=lines))[pos - 1]
            and fits_calendar_days(line, [_DAILY], expected.line_timings(line), supply["days"]))


def _supplies(rx, edits, changed):
    """薬剤師が指定した今回分の期間。開始を保つ短縮か、終了を保つ開始の後ろ倒しだけを受け付ける。"""
    periods = {}
    for pos, edit in edits.items():
        if "supply" not in edit:
            continue
        supply, line, field = edit["supply"], rx["lines"][pos - 1], f"adjustments.{pos}.supply"
        _require(pos in changed and isinstance(supply, dict)
                 and supply.keys() == {"started_on", "ended_on", "days"}
                 and positive(supply["days"]) and supply["days"] == changed[pos], field)
        start, end = supply["started_on"], supply["ended_on"]
        _require(end is not None and end == period_end(start, supply["days"]), field)
        old_start, old_end = line.get("started_on"), line.get("ended_on")
        _require(old_end is not None and old_end == period_end(old_start, line["days"]), field)
        _require(start == old_start or end == old_end, field)
        _require(_daily_course(rx, pos, supply), field)
        periods[pos] = (start, end)
    return periods


def _amount(raw, rx, pos, daily):
    if raw is None:
        return None
    quantity, unit = raw["quantity"], raw["unit"]
    _require(isinstance(unit, str) and (quantity is None or
             (type(quantity) in (int, float) and 0 <= quantity < float("inf"))), "quantity")
    line, days = rx["lines"][pos - 1], None
    dose = line.get("daily_quantity")
    if (daily and type(dose) in (int, float) and 0 < dose < float("inf")
            and quantity is not None and unit and unit == line.get("quantity_unit")):
        ratio = Fraction(str(quantity)) / Fraction(str(dose))
        if ratio.denominator == 1 and ratio <= 9999 and not day_reasons(rx, proposed_days=int(ratio))[pos - 1]:
            days = int(ratio)
    return dict(quantity=quantity, unit=unit, days=days)


def _uses(rx, counts, line, key):
    # A use on another row or another count can still block the same product. Legacy uses keep the name.
    product = (line["code_system"] or "", line["drug_code"] or line["drug_name"])
    fields = ("use_id", "version", "prescription_id", "prescription_version", "line_no")
    return [dict(item_key=count["item_key"], **{k: use[k] for k in fields})
            for count in counts for use in count["uses"]
            if use["prescription_id"] == rx["prescription_id"] and use["cancelled_at"] is None
            and (count["item_key"] == key or (use["drug_system"], use["drug_key"]) in (product, ("", line["drug_name"])))]


def _display(rx, counts, deliveries, pos, edit, new_pos, after):
    _require(not edit.keys() - {"item_key", "proposal", "use_planned", "supply"}, f"adjustments.{pos}")
    line, flags = rx["lines"][pos - 1], rx.get("residual_day_reasons")
    daily = (isinstance(flags, list) and len(flags) == len(rx["lines"]) and flags[pos - 1] == ""
             and line["line_kind"] == "regular" and line.get("interval_days") in (None, 1))
    key, hand, reasons = edit.get("item_key"), None, []
    refs = _uses(rx, counts, line, key)
    if key is not None:
        matches = [c for c in counts if c["item_key"] == key]
        _require(positive(key) and len(matches) == 1, "counts")
        count, = matches
        reasons = list(count["reasons"])
        if pos in count["candidate_lines"]:
            hand = _amount(dict(quantity=count["remaining"], unit=count["unit"]), rx, pos, daily and not reasons)
        else:
            _require(any(u["item_key"] == key for u in refs), "counts")
    proposal = _amount(edit.get("proposal"), rx, pos, daily)
    state = "交付案" if proposal and proposal["quantity"] is not None else "入力中"
    if any(u["line_no"] == pos and u["prescription_version"] == rx["version"] for u in refs):
        state = "使用記録あり"
    elif not refs and edit.get("use_planned") is True and hand and hand["quantity"] and not reasons:
        state = "使用予定"
    if any(_matches(d, rx, prescription_version=rx["version"], line_no=pos)
           and positive(d["delivery_id"]) and _recorded(d["delivered_at"]) and d["cancelled_at"] is None
           for d in deliveries):
        state = "交付済"
    days, per_day = after.get("days"), line.get("per_day")
    return dict(old_line=pos, line_no=new_pos, rp_no=after["rp_no"], state=state,
                original_days=line.get("days"), prescribed_days=days,
                total_quantity=line.get("total_quantity"), total_unit=line.get("total_unit"), times=line.get("times"),
                planned_doses=days * per_day if daily and positive(days) and positive(per_day) else None,
                proposal=proposal, on_hand=hand, reasons=reasons, existing_uses=refs,
                use_action="review_existing" if refs else None)


def _partition(lines, changed, periods):
    # Never join different original Rps, even when all shared fields now agree.
    # Drugs given different supply periods (or none) cannot share an Rp.
    buckets = {}
    for pos, line in enumerate(lines, 1):
        if pos in changed:
            line.update(days=changed[pos], ended_on=None)
        if pos in periods:
            line["started_on"], line["ended_on"] = periods[pos]
        buckets.setdefault((line["rp_no"], line.get("days"), periods.get(pos)), []).append(pos)
    _require(len(buckets) <= rp.MAX_RP, "rp_limit")
    result, numbers, children = [], {}, {}
    for number, ((old, *_), members) in enumerate(buckets.items(), 1):
        children.setdefault(old, []).append(number)
        for pos in members:
            result.append(dict(lines[pos - 1], rp_no=number))
            numbers[pos] = len(result)
    return result, numbers, children


def _trace(rx, numbers, lines, review):
    paper = rx.get("paper_origin")
    origins = range(1, len(lines) + 1) if paper is None else clean_paper_origin(paper).get("trace", {}).get("row_ids", [])
    _require(len(origins) == len(lines), "paper_origin")
    copies = rx.get("copy_row_ids", [None] * len(lines))
    _require(isinstance(copies, list) and len(copies) == len(lines), "copy_row_ids")
    known = [p for p in copies if p is not None]
    _require(all(positive(p) and p <= MAX_LINES for p in known) and len(set(known)) == len(known), "copy_row_ids")
    once = rx.get("once_only", [])
    _require(all(positive(p) and p in numbers for p in once), "once_only")
    trace = []
    for pos, old in enumerate(rx["lines"], 1):
        new, source, copy = numbers[pos], origins[pos - 1], copies[pos - 1]
        origin = paper["lines"][source - 1] if paper and source else old
        _require(positive(origin.get("rp_no")), "paper_origin")
        checks = {"copy_row_id": copy or rx.get("copied_from"), "once_only": pos in once, "origin": source is None}
        review.extend(f"lines.{new}.{key}" for key, needed in checks.items() if needed)
        trace.append(dict(original_rp=origin["rp_no"] if source else None, original_line=source,
                          old_rp=old["rp_no"], old_line=pos, rp_no=lines[new - 1]["rp_no"], line_no=new,
                          copy_row_id=copy, once_only=pos in once))
    return trace


def _instructions(rx, lines, groups, numbers, children):
    # Return links back to the original instructions, never an old decision or a confirmation to save.
    pending, items = [], rx["instructions"]
    _require(isinstance(items, list) and len(items) <= instructions.MAX_INSTRUCTIONS, "instructions")
    for index, raw in enumerate(items, 1):
        try:
            refs = instructions.clean_targets(raw.get("targets"), rx["lines"], rx["prep_groups"], rx["mixes"])
            old = instructions.positions(refs, rx["lines"], rx["prep_groups"])
            value = raw.get("value", {})
            parts = (*value.get("components", ()), value.get("diluent", {}))
            _require(all(positive(p["line_no"]) and p["line_no"] in old for p in parts if "line_no" in p), "targets")
            item, = instructions.ordered_targets([dict(raw, targets=refs)], numbers)
            targets, scope = item["targets"], refs[0]["scope"]
            if scope == "rp":
                targets = [dict(scope=scope, number=n) for t in refs for n in children[t["number"]]]
            selected = instructions.positions(targets, lines, groups)
            _require(selected == {numbers[p] for p in old}, "targets")
            if item["kind"] in COMPLEX_KINDS and ("value" in item or item.get("status") == "confirmed"):
                period = item.keys() & {"starts_on", "ends_on", "timings"}
                value = clean_complex(item["kind"], item.get("value"), scope, selected, lines, groups, targets, period=period)
                mixed = {c["line_no"] for c in value.get("components", ()) if not c.get("separate_pack")}
                if item["kind"] == "mixing" and "components" not in value:
                    mixed = selected
                destinations = {lines[n - 1]["rp_no"] for n in mixed}
                _require(all(len(destinations.intersection(rps)) <= 1 for rps in children.values()), "targets")
        except ValueError:
            raise InvalidFields([f"instructions.{index}.targets"]) from None
        pending.append(dict(instruction_no=index, kind=item["kind"], targets=targets, positions=sorted(selected)))
    return pending


def _build(rx, edits, evidence, allowed, expected_version, answer, deliveries):
    _require(allowed is True, "permission")
    _require(positive(expected_version) and expected_version == rx["version"] and rx.get("voided_at") is None
             and _matches(evidence, rx, version=rx["version"]), "prescription_version")
    before = rx["lines"]
    _require(rp.is_rp_form(before) and not rx.get("unreadable_targets"), "lines")
    for pos, row in enumerate(before, 1):
        _require(row["rp_no"] > 0 and not row.get("unreadable_direction")
                 and (row.get("mix_no") is None or positive(row["mix_no"])), f"lines.{pos}")
    _require(not rp.rp_errors(before), "lines")
    _require(isinstance(edits, dict) and all(positive(p) and p <= len(before) for p in edits), "adjustments")
    changed = _days(rx, edits, answer)
    periods = _supplies(rx, edits, changed)
    fields = (*LINE_FIELDS, "portion_codes")
    lines = [dict(mix_no=None, pack_exclusion="") | {k: deepcopy(row[k]) for k in fields if k in row} for row in before]
    bad = []
    groups, mixes = rp.clean_prep(rx["prep_groups"], rx["mixes"], lines, bad)
    if bad:
        raise InvalidFields([bad[0]])
    lines, numbers, children = _partition(lines, changed, periods)
    _require(len(lines) <= MAX_LINES, "lines")
    review = [f"lines.{numbers[p]}.period" for p in changed]
    for group in groups:
        group["positions"] = sorted(numbers[p] for p in group["positions"])
    for mix in mixes:
        members = [p for p, row in enumerate(before, 1) if row.get("mix_no") == mix["mix_no"]]
        destinations = {lines[numbers[p] - 1]["rp_no"] for p in members}
        _require(len(destinations) == 1, f"mixes.{mix['mix_no']}.rp_no")
        mix["rp_no"], = destinations
        if changed.keys() & set(members):
            mix["ratio_text"] = ""
            review.append(f"mixes.{mix['mix_no']}.ratio_text")
    bad = rp.rp_errors(lines)
    check_supplements(lines, bad)
    rp.clean_prep(groups, mixes, lines, bad)
    if bad:
        raise InvalidFields([bad[0]])
    trace = _trace(rx, numbers, lines, review)
    pending = _instructions(rx, lines, groups, numbers, children)
    rows = [_display(rx, evidence["counts"], deliveries, p, edits[p], numbers[p], lines[numbers[p] - 1])
            for p in sorted(edits)]
    return dict(lines=lines, prep_groups=groups, mixes=mixes, trace=trace, adjustments=rows,
                review=review, review_instructions=pending)


def plan(rx, adjustments, evidence, *, allowed, expected_version, answer=None, deliveries=()):
    """Preview an ordered, normalized prescription. A failure never exposes a partial candidate."""
    try:
        return {"error": None, "plan": _build(rx, adjustments, evidence, allowed, expected_version, answer, deliveries)}
    except InvalidFields as blocked:
        return {"error": blocked.fields[0], "plan": None}
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return {"error": "unrepresentable", "plan": None}
