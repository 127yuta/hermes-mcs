"""次回処方の見込み日と、見込みと実際の差（#624 の読取りと #714）。

見込み日は、取消しと臨時を除いた直近の処方の服用が終わる翌日。区別が未入力の処方は従来どおり計算する。
差は過去の見込みと実際の処方日を患者ごとに数え、中央値を「幅」として添える。
決まった計算だけで行い、推論は使わない。"""
from collections import Counter
from dataclasses import dataclass
from functools import partial
import datetime
import statistics

import pharmacy_directions
import pharmacy_dosage
from pharmacy_instruction_fields import WEEKDAYS, calendar_span, count_weekdays
import pharmacy_instruction_store as instruction_store
from pharmacy_instructions import positions as instruction_positions
from pharmacy_prescriptions import EFFECTIVE
import pharmacy_sources as sources
import pharmacy_usage
import pharmacy_usage_master as usage

# Only regular oral lines can set the expectation. A non-daily schedule needs a known end.
# A line whose kind is not recorded yet ('') still counts, as before kinds existed.
_COUNTED_KINDS = ("regular", "")
FORECAST = f"{EFFECTIVE} AND prescription_kind <> 'temporary'"


def _interval_without_end(line):
    """An interval or a 181 alternate-day instruction is not a count of consecutive calendar days."""
    return not line["ended_on"] and any(pharmacy_directions.spacing(line))


def _period_end(started, days):
    if not started or type(days) is not int or days < 1:
        return None
    return datetime.date.fromisoformat(started) + datetime.timedelta(days=days - 1)


def _line_end(line, start, *, substituted=False):
    """Only the caller for an ordinary course may supply the issue date as its start."""
    if line["ended_on"]:
        return {"end": datetime.date.fromisoformat(line["ended_on"]), "derivation": "entered_end", "days": line["days"]}
    if _interval_without_end(line):
        return None
    end = _period_end(start, line["days"])
    if end is None:
        return None
    return {"end": end, "derivation": "issue_day_substituted" if substituted else "started_days", "days": line["days"]}


def _expected_after_detail(lines, issued_on):
    """The day after the longest counted dosing period ends, with the derivation of that longest line."""
    ends = _counted_ends(lines, issued_on)
    if not ends:
        return None, None
    longest = max(ends, key=lambda item: item["end"])
    return longest["end"] + datetime.timedelta(days=1), longest


def _expected_after(lines, issued_on):
    """The day after the longest counted dosing period of one prescription's lines ends, or None."""
    expected, _detail = _expected_after_detail(lines, issued_on)
    return expected


# A line that cannot be counted either stops its whole prescription (an instruction may have been lost, or a
# date is out of range: a shorter line from the same day must never stand in) or is only skipped by itself.
WHOLE_UNKNOWN = frozenset({"unreadable", "out_of_range"})
# Keep the existing public keys for ordinary courses. A skipped line has exactly one reason.
_SKIPPED_FIELDS = {"no_days": "counted_without_days", "spacing": "interval_without_end",
                   "schedule_unconfirmed": "schedule_unconfirmed", "schedule_uncertain": "schedule_uncertain"}


def has_skipped_lines(basis):
    """Whether the forecast omits lines whose dosing period still needs clarification."""
    return any(basis.get(field) for field in _SKIPPED_FIELDS.values())


def instructions_by_prescription(db, patient_id, *, through=None):
    """Read the sealed instructions for the same effective courses as the timeline or medication comparison."""
    rows = [dict(row) for row in db.execute(
        "SELECT prescription_id,patient_id,version,instruction_version FROM pharmacy_prescriptions "
        f"WHERE patient_id=? AND {EFFECTIVE} AND instruction_version IS NOT NULL AND issued_on<=?",
        (patient_id, through or datetime.date.max.isoformat()))]
    instruction_store.attach(db, "prescription", rows)
    return {row["prescription_id"]: row.get("instructions") or [] for row in rows}


def line_schedules(instructions, position, rp_no):
    """Return schedule-kind additional instructions targeting this line."""
    matched = []
    for item in instructions or ():
        if not isinstance(item, dict) or item.get("kind") != "schedule":
            continue
        for target in item.get("targets") or ():
            scope = target.get("scope")
            if scope == "prescription":
                matched.append(item)
                break
            if scope == "rp" and rp_no is not None and target.get("number") == rp_no:
                matched.append(item)
                break
            if scope == "line" and position is not None and target.get("number") == position:
                matched.append(item)
                break
    return matched


def scheduled_line(line, instructions, *, position=None):
    """Bind instructions without adding internal fields to the draft, saved line or matching reply."""
    # Editors and fully assembled courses use ordered rows. Raw period queries use the stored key.
    target = position if position is not None else line.get("position")
    schedules = line_schedules(instructions, target, line.get("rp_no"))
    return {**line, "schedule_instructions": schedules} if schedules else line


def read_period_line(row):
    """Decode the same direction and timing fields for the forecast, timeline and comparison."""
    line = dict(row)
    pharmacy_directions.read_line(line, allow_unreadable=True)
    return line


def line_timings(line):
    """Use the line's explicit timings or the exact current usage entry, never a guess from free text."""
    return resolve_line_timings(line) or []


def resolve_line_timings(line):
    """時点の指定がない行は []、明細や用法から時点を安全に読み取れない行は None を返す。"""
    if line.get("unreadable_direction"):
        return None
    direction = line.get("direction") or {}
    slots = line.get("timings")
    if slots and not direction and line.get("usage_read", "manual") != "manual":
        return None
    code = direction.get("code")
    if not slots and isinstance(code, str) and code != usage.DUMMY_CODE:
        entry = usage.direction_masters([line]).get(code)
        if not entry or entry["forms"] and direction["form"] not in entry["forms"]:
            return None
        slots = entry["timings"]
        if slots and entry["per_day"] != len(slots):
            return None
    if not slots:
        return []
    count = line.get("per_day")
    if (not all(isinstance(s, str) and s in pharmacy_usage.TIMING_WORDS for s in slots)
            or len(set(slots)) != len(slots) or count is not None and (type(count) is not int or count != len(slots))):
        return None
    return list(slots)


def checked_line_timings(line, lines):
    """同じ版の剤で補足を共有していたかを確かめ、全時点の回数と用量を照合する。"""
    slots = resolve_line_timings(line)
    if slots is not None and line.get("direction"):
        shared = sum(other.get("rp_no") == line.get("rp_no") for other in lines) > 1
        if not line.get("dosage") or not pharmacy_directions.timing_count_matches(line, slots, shared=shared):
            return None
    return slots


def _schedule_start(line, inst):
    """An explicitly unknown start cannot inherit the date of another timing on this line."""
    if inst["value"].get("start_basis") == "unknown":
        return None
    return inst.get("starts_on") or line.get("started_on")


def _schedule_dates(line, inst):
    """Resolve one instruction without using the issue date or treating dose days as calendar days."""
    value = inst["value"]
    pattern = value["pattern"]
    start = _schedule_start(line, inst)
    end = inst.get("ends_on") or line.get("ended_on")
    days = value.get("calendar_days")
    derivation = "schedule_end" if inst.get("ends_on") else "entered_end"
    if pattern == "specific_dates" and value.get("dates"):
        dates = value["dates"]
        start = start or min(dates)
        if not end:
            end, derivation, days = max(dates), "schedule_specific_dates", len(dates)
    elif pattern == "titration" and value.get("steps") and value.get("start_basis") != "unknown":
        steps = value["steps"]
        if not start and all(step.get("starts_on") for step in steps):
            start = min(step["starts_on"] for step in steps)
        if not end and all(step.get("ends_on") for step in steps):
            end, derivation = max(step["ends_on"] for step in steps), "schedule_titration_end"
    if end:
        return start, {"end": datetime.date.fromisoformat(end), "derivation": derivation, "days": days or line.get("days")}
    if start:
        if calendar_end := _period_end(start, days):
            return start, {"end": calendar_end, "derivation": "schedule_calendar_days", "days": days}
        if pattern == "daily":
            return start, _line_end(line, start)
    return start, None


# On the same last day a recorded date outranks a calculation, even when its start is unknown.
_RECORDED_ENDS = ("schedule_titration_end", "schedule_specific_dates", "entered_end", "schedule_end")
_END_EVIDENCE = ("started_days", "schedule_calendar_days", *_RECORDED_ENDS)


def _schedule_span(resolved):
    """The start of continuous coverage, and the first end if the timings cover different dates."""
    spans = {(item["start"], item["end"]) for item in resolved}
    if len(spans) == 1:
        return resolved[0]["start"], None
    first_end = min(end for _, end in spans)
    if not all(start for start, _ in spans):
        return None, first_end
    ordered = sorted(spans)
    start, covered = ordered[0]
    for following, end in ordered[1:]:
        if (datetime.date.fromisoformat(following) - covered).days > 1:
            return None, first_end
        covered = max(covered, end)
    return start, first_end


def _schedule_period(line, issued_on, schedules, *, purpose):
    """Resolve dosing period from X03 schedule instructions without inferring uncertain dates."""
    slots = set(line_timings(line)) if any(inst.get("timings") for inst in schedules) else set()
    uncovered = slots.copy()
    active = []
    unresolved = None
    for inst in schedules:
        timings = inst.get("timings")
        if slots and timings and slots.isdisjoint(timings):
            continue
        status = inst.get("status")
        if status in ("none", "not_applicable"):
            continue
        uncovered.difference_update(timings or slots)
        if status != "confirmed":
            unresolved = "schedule_unconfirmed"
        elif not isinstance(inst.get("value"), dict) or not inst["value"].get("pattern"):
            unresolved = unresolved or "schedule_uncertain"
        else:
            active.append(inst)
    if unresolved and purpose != "supply":
        return {"mark": "unknown", "reason": unresolved}
    if not active and not unresolved:
        return None

    periods = [_schedule_dates(line, inst) for inst in active]
    if uncovered:
        # All uncovered timings share the line's own dates. Never borrow a sibling's start or the issue day.
        start = line.get("started_on")
        periods.append((start, _line_end(line, start)))
    resolved = [{"start": start, **detail} for start, detail in periods
                if detail and (not start or detail["end"] >= datetime.date.fromisoformat(start))]
    if not unresolved and any(inst["value"]["pattern"] == "prn_conditional" for inst in active):
        # A conditional dose is never a continuous course. Only a common recorded end bounds the whole line.
        if not slots and any(inst.get("timings") for inst in active):
            return {"mark": "point", "start": issued_on}
        start = periods[0][0] if len({s for s, _ in periods}) == 1 else None
        point = {"mark": "point", "start": start or issued_on}
        if (len(resolved) == len(periods) and all(item["derivation"] in _RECORDED_ENDS for item in resolved)
                and len({item["end"] for item in resolved}) == 1):
            point["recorded_end"] = resolved[0]["end"]
        return point
    if unresolved or len(resolved) != len(periods):
        # A dated timing cannot replace an undated one, but it can still rule out a later runout.
        unknown = {"mark": "unknown", "reason": unresolved or "schedule_uncertain"}
        if not unresolved and len(periods) == 1 and periods[0][0]:
            unknown["start"] = periods[0][0]
        if purpose == "supply" and resolved:
            unknown["mixed_schedule_first_end"] = min(item["end"] for item in resolved)
        return unknown
    # The evidence for the last day belongs to one instruction. Coverage belongs to all of them.
    longest = max(resolved, key=lambda item: (item["end"], _END_EVIDENCE.index(item["derivation"]),
                                             item["start"] or "", item["days"] or 0))
    if longest["end"] == datetime.date.max:
        return {"mark": "unknown", "reason": "out_of_range"}
    start, first_end = _schedule_span(resolved)
    if not start and purpose != "forecast":
        # A missing start or a break prevents one continuous bar. Keep an entered end as a boundary.
        period = {"mark": "unknown", "reason": "schedule_uncertain"}
        if longest["derivation"] in _RECORDED_ENDS:
            period["recorded_end"] = longest["end"]
        elif purpose == "bounds":
            # A known outer limit can exclude a later day, but is not an entered date or a continuous course.
            period["calculated_end"] = longest["end"]
        elif purpose == "course" and any(not item["start"] for item in resolved):
            return period
    else:
        period = {"mark": "period", **longest, "start": start}
        if any(inst["value"]["pattern"] != "daily" for inst in active):
            period["non_daily"] = True
    if first_end and purpose != "forecast":
        period["mixed_schedule_first_end"] = first_end
    return period


def line_period(line, issued_on, *, for_forecast=False):
    """One line's period, or its recorded end alone when forecasting the next issue.

    ``mark`` is ``period`` for a counted line with a computable end, ``point`` for a line whose period is not
    counted (as-needed, topical, injection, other: shown on its issue day), and ``unknown`` with a ``reason``
    otherwise. The reasons in ``WHOLE_UNKNOWN`` make the whole prescription uncountable; ``no_days``,
    ``spacing`` (an interval without an entered end), and ``schedule_unconfirmed`` / ``schedule_uncertain``
    only skip the line. A schedule with a recorded end but no start can give a forecast. For other callers
    it stays unknown with ``recorded_end`` as a boundary, never a period for consumption or comparison.
    ``mixed_schedule_first_end`` means timings have different spans. Even continuous coverage then cannot
    be counted as a single daily supply, but its earliest end can rule out a later runout."""
    return _line_period(line, issued_on, purpose="forecast" if for_forecast else "course")


@dataclass(frozen=True, slots=True)
class TimingPeriod:
    """服用時点ごとに根拠のある境界を残す。処方全体の期間確定とは区別する。"""
    timing: str | None
    start: str | None
    end: str | None
    complete: bool
    pending: tuple
    rules: tuple[dict, ...]


def timing_schedules(rx, position, slots):
    """薬品行に適用する確定指示と未確認の区間を、服用時点ごとに分ける。"""
    line = rx["lines"][position - 1]
    rules = line_schedules(rx.get("instructions"), position, line.get("rp_no"))
    yield from split_timing_schedules(rules, slots)


def split_timing_schedules(rules, slots):
    """対象薬を照合済みの指示を、時点ごとに確定分と要確認分に分ける。"""
    # A morning exception must not replace the evening's own dates. Inside
    # each slot only its applicable instructions cover the whole selection.
    split = slots and any(rule.get("timings") for rule in rules)
    for timing in slots if split else (None,):
        selected = [rule for rule in rules if not timing or not rule.get("timings") or timing in rule["timings"]]
        pending = tuple((r.get("starts_on"), r.get("ends_on")) for r in selected
                        if r["status"] not in ("none", "not_applicable", "confirmed"))
        # An unconfirmed exception is a separate check for its effective
        # interval. It does not erase the underlying course's boundaries.
        yield timing, pending, tuple(r for r in selected if r["status"] == "confirmed")


def same_schedule_dose(line, rule, targets, *, lines, instructions):
    """時点の指定範囲で回数と量を比べる。複数薬の合計を各薬に割り振らない。"""
    value = rule["value"]
    resolved = checked_line_timings(line, lines)
    if resolved is None:
        return False
    slots = set(resolved)
    scope = set(rule.get("timings") or slots)
    if value.get("steps") or not scope <= slots or value.get("per_day", len(scope)) != len(scope):
        return False
    dose = value.get("quantity")
    if not dose:
        return True
    if len(targets) != 1:
        return False
    # 全時点に同じ1回量が明記されていれば合計を1日量と比べられる。
    # 一部の時点だけの指定からほかの時点の量は補わない。
    if dose["meaning"] == "single" and scope != slots and value["pattern"] == "daily":
        for other in instructions:
            if other["kind"] != "schedule" or other["status"] != "confirmed":
                continue
            peer = other["value"]
            quantity = peer.get("quantity")
            timings = other.get("timings") or slots
            # 同じ版で指定を解決し、各1回量を同じ薬品行の1日量・回数と分数で照合する。
            if (peer["pattern"] == "daily" and quantity and quantity["meaning"] == "single"
                    and peer.get("per_day", len(timings)) == len(timings)
                    and instruction_positions(other["targets"], lines, ()) == targets
                    and pharmacy_dosage.quantity_matches(line, quantity, len(slots), whole=True)):
                scope.update(timings)
    return pharmacy_dosage.quantity_matches(line, dose, len(slots), whole=scope == slots)


def daily_schedule_period(line, rule):
    """薬品行と連日指示から期間を求め、暦日数と服用日数を照合する。"""
    if rule["kind"] != "schedule" or rule["status"] != "confirmed":
        return None
    value = rule["value"]
    if value["pattern"] != "daily" or value.get("start_basis") == "unknown":
        return None
    try:
        start, detail = _schedule_dates(line, _scoped_schedule(rule, line=line))
    except OverflowError:
        return None
    end = detail["end"].isoformat() if detail else None
    days = calendar_span(start, end) if start and end else value.get("calendar_days")
    if ((days is not None and days < 1) or value.get("calendar_days", days) != days
            or value.get("dose_days") not in (None, days)):
        return None
    return start, end, days, None if start else value.get("start_basis")


def same_daily_schedule(line, rule, targets, *, lines, instructions):
    """同量と確認できる連日指示だけを通常の包装とみなす。"""
    period = daily_schedule_period(line, rule)
    if period is None:
        return False
    matching = (other for other in instructions if daily_schedule_period(line, other) == period)
    return same_schedule_dose(line, rule, targets, lines=lines, instructions=matching)


def _calendar_boundary(start, end, days):
    """指示の片端と暦日数で反対側の境界を求める。"""
    anchor = datetime.date.fromisoformat(start or end)
    span = datetime.timedelta(days=days - 1)
    try:
        other = anchor + span if start else anchor - span
    except OverflowError:
        other = datetime.date.max if start else datetime.date.min
    return other.isoformat()


def _calendar_schedule(rule, *, line=None):
    """選択済みの時点で照合するため、原指示を変えずに暦日数から適用期間を補う。"""
    scoped = dict(rule, timings=[])
    value = rule.get("value") or {}
    dates, days = value.get("dates"), value.get("calendar_days")
    start, end = rule.get("starts_on"), rule.get("ends_on")
    # 暦日数の起点は指示に明記された片端だけ。服用日や薬品行の日付からは数えない。
    if not days or bool(start) == bool(end):
        return scoped
    if not dates and value["pattern"] not in ("daily", "every_other_day", "weekdays"):
        # 周期の開始相や初回の量が不明でも、指示の期限と暦日数から照合範囲だけは分かる。
        # 薬品行の服用開始や周期の起点には使わない。漸減は段階の記載も合わせて調べる。
        if line is not None or value["pattern"] not in ("cycle", "alternating", "prn_conditional"):
            return scoped
    other = _calendar_boundary(start, end, days)
    # 指示単独の照合では、暦日数と矛盾していても指定された服用日を外さない。
    # 薬品行の確定期間を調べるときは、補った側の境界が行の記載を越えないようにする。
    if start:
        last = max(dates[-1], other) if dates else other
        scoped["ends_on"] = min(last, line["ended_on"]) if line and line.get("ended_on") else last
    else:
        first = min(dates[0], other) if dates else other
        scoped["starts_on"] = max(first, line["started_on"]) if line and line.get("started_on") else first
    return scoped


def _scoped_schedule(rule, *, line=None):
    """開始根拠が不明な指示に、暦日数から求めた服用開始日を与えない。"""
    value = rule.get("value") or {}
    if value.get("start_basis") == "unknown" and not value.get("dates"):
        return dict(rule, timings=[])
    return _calendar_schedule(rule, line=line)


def schedule_bounds(line, issued_on, rule):
    """追加指示自体の範囲を求める。薬品行全体の日数・終了日で指示を延長しない。"""
    if rule["status"] != "confirmed":
        return rule.get("starts_on"), rule.get("ends_on")
    rule = _scoped_schedule(rule)
    start, end = rule.get("starts_on"), rule.get("ends_on")
    if dates := rule["value"].get("dates"):
        return start or dates[0], end or dates[-1]
    scoped = dict(line, days=None, ended_on=None, schedule_instructions=[rule])
    period, last = course_bounds(scoped, issued_on)
    if period["mark"] == "point":
        # 頓服を表示する処方日と、指示から照合できる期間を分ける。
        # 日別表示と同じく、起点不明の暦日数からは終了日を作らない。
        try:
            first, detail = _schedule_dates(scoped, rule)
        except (ValueError, OverflowError):
            return _schedule_start(scoped, rule), end
        return first, detail["end"].isoformat() if detail else end
    return period.get("start") or start, last.isoformat() if last else end


def schedule_due(day, start, weekdays=(), interval=None, dates=()):
    """適用期間内の指定日・曜日・起点からの間隔を照合する。"""
    if dates:
        return day in dates
    if weekdays:
        return WEEKDAYS[datetime.date.fromisoformat(day).weekday()] in weekdays
    if interval:
        return (datetime.date.fromisoformat(day) - datetime.date.fromisoformat(start)).days % interval == 0
    return True


def _titration_interval(line, rule, start, end):
    """保留範囲だけを求め、薬品行より前後にある段階の記載を落とさない。"""
    value = rule["value"]
    end = rule.get("ends_on") or line.get("ended_on") or end
    anchored = value.get("start_basis") != "unknown"
    if anchored and (days := value.get("calendar_days")):
        if rule.get("ends_on") and not rule.get("starts_on"):
            start = _calendar_boundary(None, end, days)
        elif start and not rule.get("ends_on"):
            limit = _calendar_boundary(start, None, days)
            end = max(end or limit, limit)

    # 日付がある段階は照合の対象。欠けた段階の服用日や量は補わず、未知の端も確定しない。
    for step in value.get("steps", ()):
        first, last = step.get("starts_on"), step.get("ends_on")
        if anchored and (span := step.get("days")) and bool(first) != bool(last):
            boundary = _calendar_boundary(first, last, span)
            first, last = first or boundary, last or boundary
        if start and (first or last):
            start = min(start, first or last)
        if end and (last or first):
            end = max(end, last or first)
    return start, end


def schedule_interval(line, issued_on, rule, *, slots=None, fallback_start=None):
    """包装と重複で共通の指示期間と曜日を返す。重複の照合では指示の終端がなければ行の期間も調べる。"""
    start, end = schedule_bounds(line, issued_on, rule)
    if rule["status"] != "confirmed":
        return start, end, ()
    if slots is not None and not end:
        start, end, _ = timing_bounds(line, issued_on, slots, (rule,))
    value = rule["value"]
    if value["pattern"] == "titration":
        # 対象を絞る側が使う下限にも、先行する段階を反映する。服用開始の根拠にはしない。
        start, end = _titration_interval(line, rule, start or fallback_start, end)
    weekdays = tuple(value.get("weekdays", ()))
    if weekdays:
        # 開始根拠が不明でも、指示と薬品行が許す暦の範囲で曜日を検査する。
        calendar = _calendar_schedule(rule, line=line)
        first = calendar.get("starts_on") or start or line.get("started_on")
        last = calendar.get("ends_on") or end or line.get("ended_on")
        if first and last and count_weekdays(first, last, weekdays) < value.get("dose_days", 1):
            # 両端を明記すれば受理できない指示。補った日付も曜日も範囲を絞る根拠にしない。
            return rule.get("starts_on") or line.get("started_on"), rule.get("ends_on") or line.get("ended_on"), ()
    return start, end, weekdays


def timing_bounds(line, issued_on, slots, rules):
    """同じ時点の指示を照合する。発行日で代用した開始日から終了を確定しない。"""
    if not slots and any(r.get("timings") for r in rules):
        # The remaining timings cannot be identified. A single dated
        # exception is not the period of the entire medicine.
        return None, None, False
    scoped = dict(line, schedule_instructions=[_scoped_schedule(r, line=line) for r in rules])
    period = line_period(scoped, issued_on)
    start = period.get("start") if period["mark"] != "point" else None
    end = period.get("end") or period.get("recorded_end")
    if period.get("start_substituted"):
        start = None
        if period.get("derivation") != "entered_end":
            end = None
    elif period.get("reason") in ("no_days", "spacing") and not rules:
        start = line.get("started_on") or None
    complete = bool(period["mark"] == "period" and start and end)
    return start, end.isoformat() if end else None, complete


def timing_periods(rx, position, slots):
    """期間の確定には、同じ時点に適用するすべての指示をまとめて使う。"""
    line = rx["lines"][position - 1]
    for timing, pending, known in timing_schedules(rx, position, slots):
        bounds = timing_bounds(line, rx["issued_on"], slots, known)
        yield TimingPeriod(timing, *bounds, pending, known)


def course_bounds(line, issued_on):
    """Return the display period and the last possible day for overlap checks only."""
    period = _line_period(line, issued_on, purpose="bounds")
    return period, period.get("end") or period.get("recorded_end") or period.get("calculated_end")


def supply_period(line, issued_on):
    """Preserve an earlier runout bound even when no course date can be displayed."""
    return _line_period(line, issued_on, purpose="supply")


def _line_period(line, issued_on, *, purpose):
    if (line["line_kind"] or "") not in _COUNTED_KINDS:
        return {"mark": "point", "start": issued_on}
    # The user-entered end is evidence for the next issue, even if the direction is lost.
    # It cannot reconstruct a course for the timeline or justify drawing a gap.
    if line.get("unreadable_direction") and not (purpose == "forecast" and line["ended_on"]):
        return {"mark": "unknown", "reason": "unreadable"}
    schedules = line.get("schedule_instructions")
    if schedules:
        try:
            scheduled = _schedule_period(line, issued_on, schedules, purpose=purpose)
        except (ValueError, OverflowError):
            return {"mark": "unknown", "reason": "out_of_range"}
        if scheduled is not None:
            return scheduled
    start = line["started_on"] or issued_on
    substituted = not line["started_on"]
    try:
        found = _line_end(line, start, substituted=substituted)
    except (ValueError, OverflowError):
        return {"mark": "unknown", "reason": "out_of_range"}
    if found is None:
        return {"mark": "unknown", "reason": "spacing" if _interval_without_end(line) else "no_days"}
    if found["end"] == datetime.date.max:
        # Neither date can be inferred safely if a counted period or its following day is out of range.
        return {"mark": "unknown", "reason": "out_of_range"}
    return {"mark": "period", "start": start, "start_substituted": substituted, **found}


def _counted_ends(lines, issued_on, *, skipped=None):
    """Collect ends and, when requested, count exclusions from the same forecast decision."""
    ends = []
    for line in lines:
        found = line_period(line, issued_on, for_forecast=True)
        if found["mark"] == "point":
            continue
        if found["mark"] == "unknown":
            if found["reason"] in WHOLE_UNKNOWN:
                return None
            if skipped is not None:
                skipped[_SKIPPED_FIELDS[found["reason"]]] += 1
            continue
        ends.append({"end": found["end"], "derivation": found["derivation"], "days": found["days"],
                     "drug_name": line.get("drug_name") or "", "position": line.get("position")})
    return ends


def _first_runout(ends):
    """The first day any counted line's supply can be out: a short line must not sink under the longest one.

    The date is the day after the earliest end, same reading as the next-prescription expectation, but it is a
    physical supply fact — the patient's pickup trend never adjusts it."""
    first, owner = min(ends, key=lambda pair: pair[0]["end"])
    return {"date": (first["end"] + datetime.timedelta(days=1)).isoformat(), "end": first["end"].isoformat(),
            "derivation": first["derivation"], "drug_name": first["drug_name"], "position": first["position"],
            "prescription_id": owner["prescription_id"], "institution": owner.get("institution") or ""}


def _forecast_rows(db, scope, args):
    """Read the same effective prescriptions and directions for a whole history or one issue day."""
    where = f"{scope} AND {FORECAST}"
    prescriptions = [dict(row, lines=[]) for row in db.execute(
        "SELECT prescription_id,patient_id,issued_on,institution,department,source_id,period_confirmed_by,"
        "version,entry_method,instruction_version "
        f"FROM pharmacy_prescriptions p WHERE {where} "
        "ORDER BY patient_id, issued_on, prescription_id", args)]
    instruction_store.attach(db, "prescription", prescriptions)
    by_id = {row["prescription_id"]: row for row in prescriptions}
    for line in db.execute(
            "SELECT l.prescription_id,l.position,l.rp_no,l.drug_name,l.started_on,l.days,l.ended_on,l.line_kind,"
            "l.interval_days,l.direction,l.timings,l.usage,l.usage_read,l.per_day "
            "FROM pharmacy_prescription_lines l "
            f"JOIN pharmacy_prescriptions p USING(prescription_id) WHERE {where}", args):
        item = read_period_line(line)
        owner = by_id[item["prescription_id"]]
        owner["lines"].append(scheduled_line(item, owner.get("instructions")))
    return prescriptions


def _effective_many(db, patient_ids):
    """The forecasting history of many patients in a constant number of reads: one of prescriptions, one of
    their lines, however many patients are asked for. A temporary issue is not a refill."""
    ids = sorted({int(patient_id) for patient_id in patient_ids})
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    prescriptions = _forecast_rows(db, f"p.patient_id IN ({marks})", ids)
    # Source merges resolve once for every patient: the grouping key follows one hop like key_of does.
    merges = {row["source_id"]: row["merged_into"] for row in db.execute(
        "SELECT source_id,merged_into FROM pharmacy_rx_sources WHERE merged_into IS NOT NULL")}
    by_patient = {patient_id: [] for patient_id in ids}
    for row in prescriptions:
        source_id = row["source_id"]
        row["_source_key"] = merges.get(source_id) or source_id if source_id is not None else None
        by_patient[row["patient_id"]].append(row)
    return by_patient


def series_many(db, patient_ids):
    """Each patient's forecasting history by source key, oldest first; the last row is the source's newest."""
    return {patient_id: dict(_source_groups(rows)) for patient_id, rows in _effective_many(db, patient_ids).items()}


def expected_after(lines, issued_on, *, instructions=None):
    """The expected next date (ISO) after one prescription's own lines, by the rule ``expected_next`` uses."""
    if instructions:
        lines = (scheduled_line(line, instructions, position=pos) for pos, line in enumerate(lines, 1))
    expected = _expected_after(lines, issued_on)
    return expected.isoformat() if expected else None


def expectation_periods_many(db, patient_ids):
    """The office report's current end-of-dosing expectations for many patients.

    Every returned entry is one effective, non-temporary prescription of the patient's latest issue day.
    ``end_date`` is the inclusive last dosing day of that document; ``patient_end_date`` is the one day the
    patient's reading uses (the longest counted end of the whole issue day). Old versions, temporary issues and
    voided rows are not entries. A latest issue day one of whose prescriptions cannot be read, or whose counted
    lines are all without a computable end, is listed under ``uncomputable`` instead of being silently measured
    as zero; a prescription with only uncounted kinds is simply no current expectation.
    """
    histories = _effective_many(db, patient_ids)
    answer = {"entries": [], "uncomputable": []}
    for patient_id, rows in histories.items():
        if not rows:
            continue
        latest = rows[-1]
        latest_rows = [row for row in rows if row["issued_on"] == latest["issued_on"]]
        expected, basis = _next_detail(rows)
        documents = []
        unreadable_rows = []
        for row in latest_rows:
            skipped = Counter()
            counted = _counted_ends(row["lines"], row["issued_on"], skipped=skipped)
            if counted is None:
                unreadable_rows.append(row)
                continue
            if not counted:
                # A counted kind whose end is only unclear is a current target the report cannot measure;
                # a prescription of points alone simply has no current expectation.
                if any(skipped.values()):
                    unreadable_rows.append(row)
                continue
            end = max(item["end"] for item in counted).isoformat()
            documents.append({"patient_id": patient_id, "target_id": row["prescription_id"],
                              "version": row["version"], "base_date": row["issued_on"], "end_date": end,
                              "patient_end_date": basis["end"] if basis else end})
        if expected is not None and documents:
            answer["entries"].extend(documents)
        if unreadable_rows:
            answer["uncomputable"].extend(
                {"patient_id": patient_id, "target_id": row["prescription_id"],
                 "version": row["version"], "base_date": row["issued_on"]}
                for row in unreadable_rows)
    return answer


def expected_next(db, patient_id):
    """The day after the last countable end on the latest non-voided, non-temporary issue day.

    Lines without a period, and as-needed, topical or injection lines, don't count. No expectation without a
    computable line."""
    # Pick the day from headers, before checking lines. An unreadable or empty last day must
    # never fall back to an older supply. All hospitals on the selected day count together.
    patient = int(patient_id)
    if patient != patient_id:
        return None
    scope = ("p.patient_id=:patient AND p.issued_on=("
             f"SELECT max(issued_on) FROM pharmacy_prescriptions WHERE patient_id=:patient AND {FORECAST})")
    return _next(_forecast_rows(db, scope, {"patient": patient}))


def _next_detail(prescriptions):
    """The expectation and its provenance: which prescription and which derivation the day comes from.

    The meta items answer how the number was counted and how much it can be leaned on: the derivation, whether
    a pharmacist confirmed the periods, and how many lines were skipped for each reason."""
    if not prescriptions:
        return None, None
    latest = prescriptions[-1]
    latest_issued = latest["issued_on"]
    latest_rows = [row for row in prescriptions if row["issued_on"] == latest_issued]
    # Two prescriptions can share one issue day (two hospitals the same day): the expectation reads
    # every line of that day, but the provenance belongs to the prescription the longest line came from —
    # never the day's other prescription wearing an end date it did not write.
    ends = []
    skipped = Counter(counted_without_days=0)
    for row in latest_rows:
        counted = _counted_ends(row["lines"], latest_issued, skipped=skipped)
        if counted is None:
            return None, None
        ends.extend((item, row) for item in counted)
    if not ends:
        return None, None
    longest, owner = max(ends, key=lambda pair: pair[0]["end"])
    expected = longest["end"] + datetime.timedelta(days=1)
    basis = {"prescription_id": owner["prescription_id"], "issued_on": latest["issued_on"],
             "institution": owner.get("institution") or "", "end": longest["end"].isoformat(),
             "derivation": longest["derivation"], "days": longest["days"],
             "period_confirmed": owner.get("period_confirmed_by") is not None,
             "first_runout": _first_runout(ends), **skipped}
    return expected.isoformat(), basis


def _by_source(prescriptions):
    """The same readings grouped by prescription source: each source's own next expectation and first runout.

    The key is the merge-resolved source record; rows whose source was never linked group under their entered
    spelling, marked so the reader can tell a confirmed link from a bare text."""
    out = []
    for key, rows in _source_groups(prescriptions):
        expected, basis = _next_detail(rows)
        if expected is None:
            continue
        out.append({"key": key, "linked": rows[-1]["_source_key"] is not None,
                    "institution": rows[-1].get("institution") or "",
                    "expected": expected, "basis": basis})
    return out


def _next(prescriptions):
    expected, _basis = _next_detail(prescriptions)
    return expected


def _variance(prescriptions):
    """The median gap in days between expected and actual prescription dates of the past, per patient.

    Pair consecutive issue days. As for the current expectation, the longest counted line
    of the entire earlier day sets its expectation. Needs at least two pairs to say anything."""
    by_day = {}
    for row in prescriptions:  # already ordered by issue day
        by_day.setdefault(row["issued_on"], []).extend(row["lines"])
    gaps = []
    days = list(by_day)
    for previous, current in zip(days, days[1:]):
        expected = _expected_after(by_day[previous], previous)
        if expected is None:
            continue
        try:
            actual = datetime.date.fromisoformat(current)
        except ValueError:
            continue
        gaps.append((actual - expected).days)
    if len(gaps) < 2:
        return None
    median = statistics.median(gaps)
    return {"pairs": len(gaps), "median_gap": median,
            "label": "早く来ることが多い" if median < -1 else "遅く来ることが多い" if median > 1 else "だいたい見込みどおり"}


def _source_groups(prescriptions):
    groups = {}
    for row in prescriptions:
        groups.setdefault(_source_group_key(row), []).append(row)
    return sorted(groups.items())


def _source_group_key(row):
    return sources.group_key(row["_source_key"], row["institution"], row.get("department"))


def _live_adjustments(adjustment_rows, prescriptions):
    """The adjustments that still apply: the basis prescription is the newest effective, non-temporary one of
    its source. A newer prescription does not rewrite anything — the row simply stops applying at read time.
    The source is re-resolved from the live prescriptions rather than the stored ``source_id``: when two
    institutions merge, their prescriptions become one series, and a newer prescription of the merged
    series then ends the correction — the stored key documents where the correction was written.
    Each row carries that live series as ``source_key``, the ``key`` of the same source in ``by_source``."""
    by_id = {row["prescription_id"]: row for row in prescriptions}
    newest = {}
    for row in prescriptions:  # ordered ascending — the last of each group is its newest
        newest[_source_group_key(row)] = row["prescription_id"]
    live = []
    for adjustment in adjustment_rows:
        basis = by_id.get(adjustment["basis_prescription_id"])
        if basis is None or newest.get(_source_group_key(basis)) != adjustment["basis_prescription_id"]:
            continue
        # An edit may have removed the last countable line. A different source's
        # calculable supply must not revive a correction with no basis of its own.
        if expected_after(basis["lines"], basis["issued_on"]) is not None:
            live.append({**dict(adjustment), "source_key": _source_group_key(basis)})
    return live


def _apply_adjustments(result, adjustments):
    """A pharmacist's correction leads the patient's reading while it is live.

    Live means its basis prescription is still the newest of its own source — a correction about one hospital's
    supply never detaches because another hospital's prescription arrived, and always detaches when its own
    source moves on. Of several live corrections of a kind the earliest date leads, because that is the first
    need the office must act on. The calculation it replaces stays visible next to it — the human's date never
    pretends to be a calculation, and the pickup trend never bends the pharmacist's own word."""
    if not adjustments or result is None:
        return result
    for kind in ("next", "runout"):
        live = sorted((a for a in adjustments if a["kind"] == kind), key=lambda a: a["adjusted_on"])
        if not live:
            continue
        adjustment = live[0]
        correction = {"adjustment_id": adjustment["adjustment_id"], "kind": adjustment["kind"],
                      "reason": adjustment["reason"], "basis_prescription_id": adjustment["basis_prescription_id"],
                      "source_key": adjustment["source_key"]}
        if kind == "next":
            correction["calculated"] = result["expected"]
            result["expected"] = adjustment["adjusted_on"]
            result["human_adjustment"] = correction
            for key in ("adjusted", "median_gap", "pairs", "label"):
                result.pop(key, None)
        else:
            # The correction answers the patient's first runout as a whole — it names no drug. The
            # calculated line's identity stays with the calculation it replaces, inside the correction,
            # so the corrected date never stands next to a drug it says nothing about (a correction
            # written from one hospital's supply must not read as another hospital's drug running out).
            correction["calculated"] = result["first_runout"]
            result["first_runout"] = {"date": adjustment["adjusted_on"], "human_adjustment": correction}
    return result


def _with_width(prescriptions, adjustments=(), *, split=True):
    """Keep live corrections even when the newest supply has no computable end."""
    expected, basis = _next_detail(prescriptions)
    live = _live_adjustments(adjustments, prescriptions) if adjustments else []
    if expected is None and not live:
        return None
    stats = _variance(prescriptions) if expected is not None else None
    result = {"expected": expected, "basis": basis, "first_runout": basis["first_runout"] if basis else None,
              "by_source": _by_source(prescriptions) if split else []}
    if stats:
        try:
            day = datetime.date.fromisoformat(expected) + datetime.timedelta(days=int(stats["median_gap"]))
        except OverflowError:
            pass  # The unadjusted date and any live pharmacist's correction are still valid.
        else:
            result.update({"adjusted": day.isoformat(), **stats})
    return _apply_adjustments(result, live)


def expected_with_width(db, patient_id):
    """The expected next date with the width from the patient's own history (#714)."""
    return expected_with_width_many(db, [patient_id]).get(patient_id)


def expected_with_width_many(db, patient_ids):
    """The same reading for many patients in a constant number of queries, however many are asked for (#624)."""
    return _read_many(db, patient_ids, _with_width)


def _read_many(db, patient_ids, calculate, *more):
    """``more`` holds further rows by patient that only this calculation needs, already read in one query."""
    import pharmacy_supply  # deferred: adjustment writes use expected_after
    histories = _effective_many(db, patient_ids)
    adjustments = pharmacy_supply.uncancelled(db, histories)
    return {patient_id: calculate(rows, adjustments.get(patient_id, ()),
                                  *(part.get(patient_id, ()) for part in more))
            for patient_id, rows in histories.items()}


def _correction(row, observed):
    """A live correction as shown. ``observation_state`` says that the count it was taken from is no longer the one
    in use: ``recounted`` when another count or version is, ``withdrawn`` when none is. The date itself never moves."""
    if row is None:
        return None
    shown = {field: row[field] for field in ("adjustment_id", "version", "adjusted_on", "reason")}
    taken = row["observation_id"], row["observation_version"]
    if taken[0] is not None and (observed is None or taken != (observed["observation_id"], observed["version"])):
        shown["observation_state"] = "recounted" if observed else "withdrawn"
    return shown


def _correctable(prescriptions, adjustments, observations, *, for_evidence=False):
    import pharmacy_supply_observations  # deferred: it counts with this module's rules
    live = {(row["basis_prescription_id"], row["kind"]): row for row in _live_adjustments(adjustments, prescriptions)}
    out = []
    for key, rows in _source_groups(prescriptions):
        newest = rows[-1]
        # Corrections require a countable last paper. Observations belong to the source's entire last day,
        # even when the last paper alone only contains as-needed drugs. _live_adjustments still checks eligibility.
        if not for_evidence and expected_after(newest["lines"], newest["issued_on"]) is None:
            continue
        reading = _with_width(rows, split=False)
        calculated = {"next": reading["expected"], "runout": reading["first_runout"]["date"]} if reading else {}
        source = {field: newest[field] for field in
                  ("prescription_id", "version", "issued_on", "institution", "department")}
        counted = pharmacy_supply_observations.reading(rows, observations)
        dates = {kind: {"calculated": calculated.get(kind),
                        "correction": _correction(live.get((newest["prescription_id"], kind)), counted.get("observed"))}
                 for kind in ("next", "runout")}
        if for_evidence:
            # Reconciliation needs the very same day's first counted line, which can belong to a sibling paper.
            first = reading and reading["first_runout"]
            if first:
                source["runout_basis"] = {**first, "recorded": first["derivation"] in _RECORDED_ENDS}
            source["issue_versions"] = [[r["prescription_id"], r["version"]] for r in rows
                                        if r["issued_on"] == newest["issued_on"]]
        out.append({"key": key, **source, "dates": dates, **counted})
    return out


def correctable(db, patient_id):
    """Each source's newest prescription a pharmacist may correct a date of, the calculated dates, and the live corrections.

    The patient-wide reading names one correction per kind. A second source's own one is listed here, so that it can
    be taken back; the versions are what ``pharmacy_supply`` compares."""
    return correctable_many(db, [patient_id])[patient_id]


def forecast_details(db, patient_id):
    """Share the same issue history across the patient, individual sources and pharmacist corrections."""
    import pharmacy_supply_observations

    def assemble(rows, adjustments, observations):
        # Match newest_comparable even when no supply correction is possible.
        basis = {key: rows[-1][key] for key in ("prescription_id", "version")} if rows else None
        return {"expected": _with_width(rows, adjustments), "comparison_basis": basis,
                "correctable": _correctable(rows, adjustments, observations),
                "earliest_runout": earliest_runout(_source_readings(rows, adjustments))}

    observations = pharmacy_supply_observations.done_many(db, [patient_id])
    return _read_many(db, [patient_id], assemble, observations)[patient_id]


def correctable_many(db, patient_ids, *, for_evidence=False):
    """The same for many patients in a constant number of queries.

    Only this reading carries the days counted at a visit (#638), beside the calculated dates and never in them:
    until a pharmacist corrects a date from them, no list, notice, calendar mark or route suggestion can see them."""
    import pharmacy_supply_observations
    return _read_many(db, patient_ids, partial(_correctable, for_evidence=for_evidence),
                      pharmacy_supply_observations.done_many(db, patient_ids))


def leading_date(expectation):
    """The one date the screens lead with: the trend-adjusted day when the history gives one, else the calculation."""
    return expectation.get("adjusted") or expectation["expected"]


def source_key(reading):
    """The series key of one reading from ``_source_readings``."""
    source = reading["source"]
    return sources.group_key(source["effective_source_id"], source["institution"], source["department"])


def _source_readings(prescriptions, adjustments, *, for_arrivals=False):
    """Calculate each source with only its own trend and corrections; a source without a date is absent.

    ``expected`` is None where a corrected runout is the only date of the source."""
    readings = []
    by_id = {row["prescription_id"]: row for row in prescriptions}
    by_source = {}
    for adjustment in adjustments:
        if row := by_id.get(adjustment["basis_prescription_id"]):
            by_source.setdefault(_source_group_key(row), []).append(adjustment)
    for key, rows in _source_groups(prescriptions):
        reading = _with_width(rows, by_source.get(key, ()), split=False)
        if not reading:
            continue
        # Arrival and runout can have different owners on the same issue day.
        correction = reading.get("human_adjustment") or (
            None if reading["basis"] else reading["first_runout"]["human_adjustment"])
        owner = by_id[correction["basis_prescription_id"] if correction else reading["basis"]["prescription_id"]]
        reading["source"] = {field: owner[field] for field in
                             ("prescription_id", "version", "issued_on", "institution", "department")}
        reading["source"]["effective_source_id"] = owner["_source_key"]
        if for_arrivals:
            if owner["entry_method"] == "import":
                reading["source"]["imported"] = True
            if first := reading["first_runout"]:
                adjusted = first.get("human_adjustment")
                basis = by_id[adjusted["basis_prescription_id"] if adjusted else first["prescription_id"]]
                reading["runout_source"] = {field: basis[field] for field in ("prescription_id", "version", "institution", "department")}
        readings.append(reading)
    return readings


def standing_dates(readings, kind):
    """One patient's ``next`` or ``runout`` dates that still count, one per source, from ``_source_readings``.

    A correction replaces the date of its own source alone. A course already over by the newest issue day is followed
    by that prescription, not overdue; only a prescription with a computable date follows one, and a corrected date
    always stands. ``calculated`` is the day before the correction or the trend, None when it cannot be counted."""
    newest = max((reading["basis"]["issued_on"] for reading in readings if reading["basis"]), default="")
    out = []
    for reading in readings:
        if kind == "next":
            date, calculated, correction = leading_date(reading), reading["expected"], reading.get("human_adjustment")
        else:
            first = reading["first_runout"] or {}
            date, calculated, correction = first.get("date"), first.get("date"), first.get("human_adjustment")
        if correction:
            calculated = correction["calculated"]
            if kind == "runout" and calculated:
                calculated = calculated["date"]
        if date and (correction or reading["basis"]["issued_on"] == newest or calculated > newest):
            out.append({"date": date, "calculated": calculated, "corrected": bool(correction), "reading": reading})
    return out


def earliest_runout(readings):
    """The first date in ``standing_dates`` a supply of the patient can be out, with its source, or None."""
    first = min(standing_dates(readings, "runout"), key=lambda item: item["date"], default=None)
    return first and {"date": first["date"],
                      **{field: first["reading"]["source"][field] or "" for field in ("institution", "department")}}


def _reception(prescriptions, adjustments):
    """Keep the patient-wide reading intact beside the readings of each source.

    The readings carry each runout's own owner too: arrival and runout can have different owners on the
    same issue day, and a reference that names the arrival's owner for a runout day points at a prescription
    the day was never counted from."""
    return _with_width(prescriptions, adjustments, split=False), _source_readings(prescriptions, adjustments, for_arrivals=True)


def _cycles(prescriptions, adjustments):
    """Each source's reading now, and as it stood before that source's newest issue day."""
    newest = {_source_group_key(row): row["issued_on"] for row in prescriptions}  # ordered by issue day
    earlier = [row for row in prescriptions if row["issued_on"] < newest[_source_group_key(row)]]
    return tuple([reading for reading in _source_readings(rows, adjustments, for_arrivals=True) if reading["expected"]]
                 for rows in (prescriptions, earlier))


def reception_many(db, patient_ids):
    """The patient-wide reading and every source's own from one batch, for the lists, the calendar and the routes.

    A patient whose latest source has no date is included."""
    return _read_many(db, patient_ids, _reception)


def cycles_many(db, patient_ids):
    """The current and the previous reading of every source, for the notices about the next prescription (#627)."""
    return _read_many(db, patient_ids, _cycles)
