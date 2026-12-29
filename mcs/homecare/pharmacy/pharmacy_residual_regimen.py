"""残薬の日数換算に使う服用日程と、照会・入力による用法用量の変更を判定する。"""
from decimal import Decimal

import pharmacy_directions
import pharmacy_dispensing as dispensing
import pharmacy_dosage as dosage
import pharmacy_expected as expected
from pharmacy_instruction_fields import FieldValueError, clean_targets
import pharmacy_prescriptions as prescriptions


def confirmed_period(rx, line):
    """Only explicit boundaries on a confirmed edition can override a reduced supply."""
    if rx.get("period_confirmed_at") is not None and line.get("started_on") and line.get("ended_on"):
        return {key: line[key] for key in ("days", "started_on", "ended_on")}
    return None


def dosing_course(line):
    """一包化・粉砕は調剤上の補足。漸減・隔日・用法の続き・部位・1回量は比較に残す。"""
    direction = line.get("direction")
    if direction and direction.get("supplements"):
        dosing = [s for s in direction["supplements"] if s["kind"] not in ("2", "4")]
        line = {**line, "direction": {**direction, "supplements": dosing}}
    return prescriptions._period_course(line)


def _same_daily_dose(line, value):
    """A daily schedule can still prescribe a different number of doses or a different amount."""
    if "per_day" in value and value["per_day"] != line.get("per_day"):
        return False
    dose = value.get("quantity")
    return dose is None or (dose.get("meaning") in ("day", "single") and dispensing.whole_line_quantity(line, dose))


def _outside_course(item, start, end):
    """Exclude an instruction only if its bounds or every specified date rule out overlap."""
    first, last = item.get("starts_on"), item.get("ends_on")
    if (last and start and last < start) or (first and end and first > end):
        return True
    value = item.get("value") or {}
    if value.get("pattern") != "specific_dates" or not value.get("dates"):
        return False
    return all((start and day < start) or (end and day > end) for day in value["dates"])


def day_reason(line, schedules, *, proposed_days=None):
    if line.get("unreadable_direction"):
        return "unconfirmed"
    if line.get("line_kind") != "regular" or not line.get("daily_quantity") or not line.get("quantity_unit"):
        return "quantity"
    supplements = (line.get("direction") or {}).get("supplements", ())
    if any(pharmacy_directions.spacing(line)) or any(item["kind"] == "1" for item in supplements):
        return "schedule"
    # Free-text continuations can specify weekdays or pauses. Do not interpret them as daily.
    if any(item["kind"] == "5" for item in supplements):
        return "unconfirmed"
    if not schedules:
        return ""
    start = line.get("started_on")
    end = line.get("ended_on") or prescriptions.period_end(start, line.get("days"))
    proposed = prescriptions.period_end(start, proposed_days) if proposed_days else end
    through = max(end, proposed) if end and proposed else None
    slots = set(expected.line_timings(line)) if any(item.get("timings") for item in schedules) else set()
    for item in schedules:
        if item.get("status") in ("none", "not_applicable"):
            continue
        timings = item.get("timings")
        if slots and timings and slots.isdisjoint(timings):
            continue
        # An exception outside the course may still fall inside a longer proposed span.
        if _outside_course(item, start, through):
            continue
        if item.get("status") != "confirmed" or not item.get("value"):
            return "unconfirmed"
        first, last = item.get("starts_on"), item.get("ends_on")
        value = item["value"]
        if (value.get("pattern") != "daily" or value.get("start_basis") == "unknown"
                or (first and first != start) or (last and (last != end or not proposed or last < proposed))
                or (timings and set(timings) != slots)
                or any(value[key] != line.get("days") for key in ("calendar_days", "dose_days") if key in value)
                or not _same_daily_dose(line, value)):
            return "schedule"
    return ""


def day_reasons(rx, *, proposed_days=None, blocked=()):
    """One reason per ordered row. Only a completed read of this edition can establish an empty set."""
    lines, instructions = rx["lines"], rx.get("instructions")
    if not isinstance(instructions, list) or rx.get("unreadable_targets"):
        return ["unconfirmed"] * len(lines)
    schedules = [item for item in instructions if item["kind"] == "schedule"]
    for item in schedules:
        try:
            refs = clean_targets(item.get("targets"), lines, (), ())
        except FieldValueError:
            return ["unconfirmed"] * len(lines)
        if refs[0]["scope"] not in ("prescription", "line", "rp"):
            return ["unconfirmed"] * len(lines)
    return [day_reason(line, expected.line_schedules(schedules, pos, line.get("rp_no")), proposed_days=proposed_days)
            or ("unconfirmed" if pos in blocked else "")
            for pos, line in enumerate(lines, 1)]


def _changed(line, eff, entered, checked):
    """An unchanged check cannot override the applied inquiry or the actual entered dose."""
    if eff["regimen_changed"] or checked.get("regimen_unchanged") is False:
        return True
    if line["line_kind"] != "prn" and "times" in entered and eff["times"] != entered["times"]:
        return True
    if "amount" not in entered:
        return False
    # The amount on a topical prescription is a total, not a daily dose.
    return (dosage._unit(entered["unit"]) != line["unit"]
            or line["line_kind"] in ("regular", "prn") and
            (not line["amount"] or Decimal(dosage._number(entered["amount"])) != Decimal(str(line["amount"]))))


def conversion_blocks(lines, effective, *, entered=None, checks=None):
    """An unresolved or incomparable dose blocks conversion without applying the inquiry."""
    entered, checks = entered or {}, checks or {}
    blocked = {}
    for line, eff in zip(lines, effective, strict=True):
        key = line["line_key"]
        reasons = []
        if _changed(line, eff, entered.get(key, {}), checks.get(key, {})):
            reasons.append("regimen_changed")
        if eff["conflict"]:
            reasons.append("inquiry_conflict")
        elif eff["regimen_unconfirmed"]:
            reasons.append("regimen_unconfirmed")
        if reasons:
            blocked[line["ordinal"]] = reasons
    return blocked
