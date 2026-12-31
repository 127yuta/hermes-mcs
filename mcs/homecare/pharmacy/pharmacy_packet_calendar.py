"""調剤時の全期間で日数と時点を照合し、変更薬と同包薬で同じ服用日を用いる。"""
from datetime import date

import pharmacy_expected as expected
from pharmacy_instruction_fields import calendar_span, count_weekdays


def _cycle_calendar(period, value, span):
    """休薬から始まる場合も、指定された全期間と最後の周期の端数を照合する。"""
    on, off = value["on_days"], value["off_days"]
    length = on + off
    if "cycles" in value and span > value["cycles"] * length:
        return None
    start = 0 if value["phase"] == "on" else off
    full, rest = divmod(span, length)
    count = full * on + min(on, max(0, rest - start))
    if value.get("dose_days", count) != count:
        return None
    first = date.fromisoformat(period.start)
    return lambda day: start <= (date.fromisoformat(day) - first).days % length < start + on


def dose_calendar(period, line, slots):
    """中止などで範囲を切る前に、元の指示が対象とする時点と服用日数を照合する。"""
    if not period.complete or period.pending or len(period.rules) > 1:
        return None
    if not period.rules:
        return lambda day: True
    rule, = period.rules
    value = rule["value"]
    pattern = value["pattern"]
    times = rule.get("timings") or slots
    if (value.get("start_basis") == "unknown" or not set(times).issubset(slots)
            or value.get("per_day", len(times)) != len(times)):
        return None
    if pattern == "daily":
        if expected.daily_schedule_period(line, rule) is None:
            return None
        return lambda day: True
    span = calendar_span(period.start, period.end)
    days = value.get("calendar_days", span)
    if pattern == "specific_dates":
        # 指定日の先頭・末尾だけが分かるときは、その外側に休薬日があり得る。
        dates = value["dates"]
        bounded = (rule.get("starts_on") or line.get("started_on")) and (rule.get("ends_on") or line.get("ended_on"))
        if (span > days or (bounded and span != days) or value.get("dose_days", len(dates)) != len(dates)
                or dates[0] < period.start or dates[-1] > period.end):
            return None
        return set(dates).__contains__
    if days != span:
        return None
    if pattern == "weekdays":
        count = count_weekdays(period.start, period.end, value["weekdays"])
        if not count or value.get("dose_days", count) != count:
            return None
        return lambda day: expected.schedule_due(day, period.start, value["weekdays"])
    if pattern == "cycle" and value.get("phase") in ("on", "off"):
        return _cycle_calendar(period, value, span)
    return None
