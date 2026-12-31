"""残薬の日数換算に使う服用日程と、照会・入力による用法用量の変更を判定する。"""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import json

from homecare_records import InvalidFields
import pharmacy_directions
import pharmacy_dispensing as dispensing
import pharmacy_dosage as dosage
import pharmacy_expected as expected
from pharmacy_instruction_fields import FieldValueError, clean_targets
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_schedule_text as schedule_text


def effective_start(before, after):
    """The same pair has the same start, whichever prescription is open."""
    return after.get("started_on") or before.get("started_on")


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


def _exceptions(raw, period, proposed_days=None):
    """Use the same applicable instructions for dose comparison and conversion on either edition."""
    line = dict(raw)
    schedules = line.pop("schedule_instructions", ())
    if not schedules:
        return
    start = line.get("started_on") or period.get("started_on")
    end = line.get("ended_on") or prescriptions.period_end(start, line.get("days"))
    windows = [(start, end)]
    if period.get("started_on") and period.get("ended_on"):
        windows.append((period["started_on"], period["ended_on"]))
    proposed = prescriptions.period_end(start, proposed_days) if proposed_days else end
    if proposed_days:
        windows.append((start, proposed))
        if (other := period.get("started_on")) and other != start:
            windows.append((other, prescriptions.period_end(other, proposed_days)))
    slots = set(expected.line_timings(line)) if any(item.get("timings") for item in schedules) else set()
    for item in schedules:
        if item.get("status") in ("none", "not_applicable"):
            continue
        timings = item.get("timings")
        if slots and timings and slots.isdisjoint(timings):
            continue
        if all(_outside_course(item, *window) for window in windows):
            continue
        if item.get("status") != "confirmed" or not item.get("value"):
            yield item, "unconfirmed"
            continue
        first, last = item.get("starts_on"), item.get("ends_on")
        value = item["value"]
        if (value.get("pattern") != "daily" or value.get("start_basis") == "unknown"
                or (first and first != start) or (last and (last != end or not proposed or last < proposed))
                or (timings and set(timings) != slots)
                or any(value[key] != line.get("days") for key in ("calendar_days", "dose_days") if key in value)
                or not _same_daily_dose(line, value)):
            yield item, "schedule"


def _schedule_dose(line, item, period):
    """A whole alternate-day course retains its interval and dose when fewer doses are supplied."""
    fields = {key: item.get(key) for key in ("status", "starts_on", "ends_on", "timings", "value")}
    value = fields["value"] or {}
    count = line.get("days")
    if (fields["status"] == "confirmed" and value.get("pattern") == "every_other_day"
            and value.get("start_basis") != "unknown" and count):
        start = fields["starts_on"] or line.get("started_on") or period.get("started_on")
        spans = (2 * count - 1, 2 * count)
        if (value.get("dose_days", count) == count and value.get("calendar_days", spans[0]) in spans
                and (not fields["ends_on"] or fields["ends_on"] in {prescriptions.period_end(start, n) for n in spans})):
            fields["starts_on"] = start
            fields["ends_on"] = None
            fields["value"] = {k: v for k, v in value.items() if k not in ("dose_days", "calendar_days")}
            quantity = value.get("quantity") or {}
            if quantity.get("meaning") == "total" and dispensing.whole_line_quantity(
                    {**line, "schedule_instructions": ()}, quantity):
                fields["value"]["quantity"] = {k: v for k, v in quantity.items() if k != "amount"}
    return json.dumps(fields, sort_keys=True, ensure_ascii=False)


def signature(meta, period):
    """Compare clinical instructions independently of the number supplied and dispensing supplements."""
    line = meta["raw_line"]
    schedule = sorted(_schedule_dose(line, item, period) for item, _ in _exceptions(line, period))
    return (meta["course"], prescriptions._period_dose(line), schedule,
            line.get("interval_days"), line.get("portion_codes"), line.get("route"), line.get("administration"))


def readable_schedules(rx):
    """Only a completed read of this edition can establish an empty set."""
    lines, instructions = rx["lines"], rx.get("instructions")
    if not isinstance(instructions, list) or rx.get("unreadable_targets"):
        return False
    schedules = [item for item in instructions if item["kind"] == "schedule"]
    for item in schedules:
        try:
            refs = clean_targets(item.get("targets"), lines, (), ())
        except FieldValueError:
            return False
        if refs[0]["scope"] not in ("prescription", "line", "rp"):
            return False
    return True


def scheduled_lines(rx):
    """Bind paper and schedule targets by ordered row, independently of stored position gaps."""
    lines = rx["lines"]
    rps = rx.get("rp_numbers") or prescriptions.rp.rp_numbers(lines)
    readable = readable_schedules(rx)
    origin = rx.get("paper_origin")
    try:
        targets = paper._paper_targets(origin, lines) if origin else [None] * len(lines)
    except InvalidFields:
        readable = False
        targets = [None] * len(lines)
    instructions = rx.get("instructions") if readable else ()
    for idx, (line, rp_no, target) in enumerate(zip(lines, rps, targets, strict=True), 1):
        raw = expected.scheduled_line({**line, "rp_no": line.get("rp_no") or rp_no}, instructions, position=idx)
        if target:
            raw["paper_target"] = target
        if not readable:
            raw["unreadable_targets"] = True
        yield raw


def _course_limits(line, period, proposed_days):
    """手持ち分と今回分は全期間の内訳。短縮時は変更後の行で改めて照合する。"""
    end = line.get("ended_on") or period.get("ended_on")
    if end:
        yield end
    if rules := line.get("schedule_instructions"):
        # 薬品行に記載した日が同じでも、適用する指示が最終日を変えることがある。
        limits = []
        for _, _, confirmed in expected.split_timing_schedules(rules, expected.line_timings(line)):
            limits.extend(rule.get("ends_on") or end for rule in confirmed)
            if not confirmed:
                limits.append(end)
        yield max(limits) if limits and all(limits) else None
    elif not end:
        yield None
    if proposed_days:
        start = line.get("started_on") or period.get("started_on")
        proposed = prescriptions.period_end(start, proposed_days)
        if proposed and end and proposed > end:
            yield proposed
        elif not proposed and proposed_days > (line.get("days") or 0):
            yield None


def line_day_reason(line, period, proposed_days=None):
    """Check transcription against the same applicable non-daily rules used for conversion."""
    if line.get("unreadable_targets"):
        return "unconfirmed"
    exceptions = list(_exceptions(line, period, proposed_days))
    target = line.get("paper_target")
    comment = line.get("comment")
    if target or comment:
        ends = tuple(_course_limits(line, period, proposed_days))
        slots = expected.resolve_line_timings(line)
        if target and paper.has_untranscribed_special_schedule(target, line, [item for item, _ in exceptions],
                                                              slots=slots, ends=ends):
            return paper.PAPER_SCHEDULE_UNTRANSCRIBED
        if isinstance(comment, str) and schedule_text.daily_note_conflict(line, ends, slots=slots):
            return "schedule"
    if line.get("unreadable_direction"):
        return "unconfirmed"
    if line.get("line_kind") != "regular" or not line.get("daily_quantity") or not line.get("quantity_unit"):
        return "quantity"
    supplements = (line.get("direction") or {}).get("supplements", ())
    if any(pharmacy_directions.spacing(line)) or any(item["kind"] == "1" for item in supplements):
        return "schedule"
    if any(item["kind"] == "5" for item in supplements):
        return "unconfirmed"
    return exceptions[0][1] if exceptions else ""


@dataclass
class Course:
    """The matched editions are private to this read. Never add their raw lines to the response."""

    refs: dict[tuple[int, int], str]
    lines: tuple[dict, ...]
    effective: dict
    confirmed: dict | None
    reasons: list[str] = field(default_factory=list)
    course_decision: dict | None = None
    quantity_unconfirmed: bool = False

    def day_reason(self, proposed_days=None):
        if self.reasons:
            return "unconfirmed"
        # An out-of-course instruction may itself have a calculated end.
        # Only an independently confirmed end can extend the window here.
        start = effective_start(self.lines[0], self.lines[-1])
        chosen = self.course_decision and self.course_decision["course"]
        period = chosen or self.confirmed or {"started_on": start}
        for line in self.lines:
            if reason := line_day_reason(line, period, proposed_days):
                return reason
        return ""

    def use_start(self, item, days, start):
        """手持ちを使う日付を、訂正後の処方分の開始日から逆算しない。"""
        choice = self.course_decision
        if not choice:
            return start
        if choice["action"] != "residual_first" or self.reasons:
            return None
        chosen_days = choice["course"]["days"] - choice["supply"]["days"]
        if (days == chosen_days and item["item_key"] == choice["item_key"]
                and item["version"] == choice["item_version"]):
            return choice["course"]["started_on"]
        return None

    def planned_period(self):
        if ("medication_change" in self.reasons or "inquiry_conflict" in self.reasons
                or any(line.get("unreadable_direction") or line.get("unreadable_targets") for line in self.lines)):
            return None, None, None
        if self.course_decision:
            period = self.course_decision["course"]
            if not period:
                return None, None, None
        else:
            period = self.confirmed or self.effective
        return period["days"], period["started_on"], period["ended_on"]

    def use_limit(self):
        """確定した服用全体または残薬先行の割当で充てられる数量。比較できないときは None。

        返り値の数量はDecimalで保持し、日数へ丸めたり上限へ入力を寄せたりしない。
        """
        if self.reasons:
            return None
        choice = self.course_decision
        if self.quantity_unconfirmed and not (choice and choice["status"] == "selected"):
            return None
        days, _start, _end = self.planned_period()
        if type(days) is not int or days < 1:
            return None
        basis = "course"
        if choice and choice["status"] == "selected" and choice["action"] == "residual_first":
            course, supply = choice["course"], choice["supply"]
            if (not course or not supply or type(course.get("days")) is not int or type(supply.get("days")) is not int
                    or course["days"] != days or not 0 < course["days"] - supply["days"] <= days):
                return None
            days = course["days"] - supply["days"]
            basis = "residual_allocation"
        elif (not choice or choice["status"] == "review" and choice["reason"] == "course_unselected"
              and choice["original_position"] is None) and self.effective.get("supply_inquiry_id"):
            original, supplied = self.effective.get("original_days"), self.effective.get("days")
            if type(original) is not int or type(supplied) is not int or not original > supplied:
                return None
            # 期間選択を持たない旧い照会では、短くなった今回分と元の服用全体の差だけを残薬の割当にする。
            days = original - supplied
            basis = "residual_allocation"
        line = self.lines[-1]
        daily, unit = line.get("daily_quantity"), line.get("quantity_unit")
        if line.get("line_kind") != "regular" or not daily or not unit or self.day_reason(days):
            return None
        return {"days": days, "quantity": Decimal(str(daily)) * days, "unit": unit, "basis": basis}


def check_holds(db, patient, courses):
    """Check the full intended course before any draft, preview or registration converts days."""
    from pharmacy_medication_review import blocked_courses

    windows = {}
    for course in courses:
        _, start, end = course.planned_period()
        for ref, issued in course.refs.items():
            first, last = start or issued, end or date.max.isoformat()
            if ref in windows:
                first, last = min(first, windows[ref][0]), max(last, windows[ref][1])
            windows[ref] = first, last
    blocked = blocked_courses(db, patient, windows)
    for course in courses:
        if not blocked.isdisjoint(course.refs):
            course.reasons.insert(0, "medication_change")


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


def check_regimen(courses, lines, *, entered=None, checks=None):
    """An unresolved or incomparable dose blocks conversion without applying the inquiry."""
    entered, checks = entered or {}, checks or {}
    for course, line in zip(courses, lines, strict=True):
        eff = course.effective
        key = line["line_key"]
        if _changed(line, eff, entered.get(key, {}), checks.get(key, {})):
            course.reasons.append("regimen_changed")
        if eff["conflict"]:
            course.reasons.append("inquiry_conflict")
        elif eff["regimen_unconfirmed"]:
            course.reasons.append("regimen_unconfirmed")
