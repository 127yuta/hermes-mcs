"""新規の依頼の電話で、既存の予定へ入れられる条件を読み取り専用で試算する（#1163）。

患者・予定・位置台帳・連絡を一切作らず、仮の地点も保存しない。希望の条件と頻度から、適格な職員の空きへ
同じ曜日が週ごとに入るかを照合し、「初回の候補」「継続できない日」「確認が必要な条件」の順で返す。
結果は電話の回答を考えるための比較資料で、受入の決定・登録・連絡は人が既存の操作で行う。
台帳の予定が変われば結果は失効する。他患者の名前・住所は返さない。"""
from datetime import date, timedelta

import homecare_availability as availability
import homecare_records as records
import homecare_schedule as schedule
import homecare_store as store
import homecare_visit_map as visit_map
import homecare_visits as visits

HORIZON_WEEKS = 4
FREQUENCIES = {"once": 0, "weekly": 1, "biweekly": 2}
FIELDS = {"actor", "module", "date", "minutes", "buffer", "frequency", "weekdays", "start", "end", "position_known"}


def _minutes_of(text):
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def _validate(db, body, ctx, now):
    if set(body) - FIELDS:
        raise ValueError("bad_request")
    actor, name, day = body.get("actor"), body.get("module"), body.get("date")
    visit_map.require_access(db, ctx.registry, actor)
    if not isinstance(name, str) or not isinstance(day, str) or not records.calendar_date(day):
        raise ValueError("bad_request")
    if day < now.date().isoformat():
        raise ValueError("bad_request")
    provider = getattr(ctx.registry.module(name).api, "route_rules", None)
    if provider is None:
        raise ValueError("module_disabled")
    minutes, buffer = body.get("minutes"), body.get("buffer", 0)
    if type(minutes) is not int or not 1 <= minutes <= 600 or type(buffer) is not int or not 0 <= buffer <= 60:
        raise ValueError("bad_request")
    frequency = body.get("frequency", "once")
    if frequency not in FREQUENCIES:
        raise ValueError("bad_request")
    weekdays = body.get("weekdays", [])
    if (not isinstance(weekdays, list) or len(weekdays) > 7
            or not all(type(d) is int and 0 <= d <= 6 for d in weekdays)):
        raise ValueError("bad_request")
    start, end = body.get("start"), body.get("end")
    for value in (start, end):
        if value is not None and not records.clock_time(value):
            raise ValueError("bad_request")
    if (start is None) != (end is None) or start is not None and not start < end:
        raise ValueError("bad_request")
    return provider(), frequency, weekdays, (start, end) if start else (None, None), minutes + buffer


def _fits(window, need, wish):
    """A window fits when at least ``need`` minutes of it fall inside the wished span."""
    if wish[0] is None:
        return window["minutes"] >= need
    opening, closing = _minutes_of(window["start"]), _minutes_of(window["end"])
    overlap = min(closing, _minutes_of(wish[1])) - max(opening, _minutes_of(wish[0]))
    return overlap >= need


def _chains(windows, first, step, wish, need, weekdays):
    """Per staff member, the recurring same-weekday chains that hold for the whole horizon.

    Returns the first occurrence of each feasible chain, and the first occurrences whose
    chain breaks later, with the date it breaks on."""
    feasible, broken = [], []
    # A recurring visit repeats the weekday, so every distinct chain starts inside the first week.
    span = 7 if step else 7 * HORIZON_WEEKS
    last = first + timedelta(days=span - 1)
    open_days = {}
    for staff_id, rows in windows.items():
        open_days[staff_id] = {row["date"] for row in rows if _fits(row, need, wish)}
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        if weekdays and day.weekday() not in weekdays:
            continue
        text = day.isoformat()
        for staff_id, days in open_days.items():
            if text not in days:
                continue
            if not step:
                feasible.append({"date": text, "staff_id": staff_id})
                continue
            chain, gap = [text], None
            for week in range(1, HORIZON_WEEKS):
                later = (day + timedelta(weeks=week * step)).isoformat()
                if later in days:
                    chain.append(later)
                elif gap is None:
                    gap = later
            if gap is None:
                feasible.append({"date": text, "staff_id": staff_id, "chain": chain})
            else:
                broken.append({"date": text, "staff_id": staff_id, "breaks_on": gap, "held": chain})
    return feasible, broken


def handle(db, body, op, ctx):
    """A read-only comparison in one snapshot. Nothing is created, changed or sent."""
    now = visits.site_now()
    with store.read_snapshot(db):
        rules, frequency, weekdays, wish, need = _validate(db, body, ctx, now)
        kind = rules["regular"]
        needed = set()
        for module in ctx.registry.modules:
            needed.update(module.done_requires.get(kind, ()))
        hours = availability.working_hours(db, None, needed)
        first = date.fromisoformat(body["date"])
        step = FREQUENCIES[frequency]
        horizon_days = 7 if not step else 7
        windows = {}
        weeks_needed = (HORIZON_WEEKS - 1) * step + 1 if step else HORIZON_WEEKS
        for week in range(weeks_needed):
            start = first + timedelta(weeks=week)
            found = schedule.free_slots(db, ctx.registry, start.isoformat(), need, kind=kind,
                                        horizon_days=horizon_days)["staff"]
            for staff_id, rows in found.items():
                windows.setdefault(staff_id, []).extend(rows)
        # The trial answers for the data seen now; a newer plan invalidates it.
        version = visit_map.version((windows, sorted(hours), body["date"], need, frequency, weekdays, wish))
        conditions = []
        if not hours:
            conditions.append({"code": "no_qualified_staff", "text": "この訪問を担当できる資格の職員がいません。"})
        conditions.append({"code": "travel_not_included",
                           "text": "空き時間だけの比較で、移動時間は含めていません。"})
        if not step:
            conditions.append({"code": "once_only", "text": "単発の比較です。継続できるかは頻度を変えて試算してください。"})
        feasible, broken = _chains(windows, first, step, wish, need, set(weekdays))
        impossible = []
        if step:
            seen = set()
            for row in sorted(broken, key=lambda r: r["date"]):
                if row["date"] in seen:
                    continue
                seen.add(row["date"])
                impossible.append({"date": row["date"], "breaks_on": row["breaks_on"],
                                   "reason": "continuity_breaks"})
        candidates_out = []
        seen = set()
        for row in sorted(feasible, key=lambda r: r["date"]):
            key = row["date"]
            if key in seen:
                continue
            seen.add(key)
            candidates_out.append({"date": row["date"], "weekday": date.fromisoformat(row["date"]).weekday()})
        # 計算不能（位置が不確か・適格な職員なし）と、計算できたうえでの候補なしを分ける。
        uncomputable = []
        if body.get("position_known") is not True:
            uncomputable.append({"code": "position_uncertain",
                                  "text": "訪問先の位置が確かではないため試算できません。位置を確認してからもう一度試算してください。"})
        if not hours:
            uncomputable.append({"code": "no_qualified_staff",
                                  "text": "この訪問を担当できる資格の職員がいないため試算できません。"})
        if uncomputable:
            return {"first_candidates": [], "impossible_days": [], "conditions": conditions,
                    "frequency": frequency, "inputs_version": version,
                    "uncomputable": uncomputable}
        return {"first_candidates": candidates_out[:5], "impossible_days": impossible[:10],
                "conditions": conditions, "frequency": frequency, "inputs_version": version,
                "uncomputable": []}
