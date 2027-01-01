"""服用予定の展開結果を日単位の時点へ射影する（#1820）。

周期の起点・打切り・例外は展開（pharmacy_dose_schedule）だけが決め、ここでは同じ結果形式で返す。
表示期間で切り取っても時点と理由は変わらず、切り取った合計を処方全体の合計として扱わない。
射影は純粋な変換だけを行い、DB・履歴・保存済みの記録は読まない。"""
from __future__ import annotations

from homecare_fields import calendar_date

SLOTS = ("waking", "morning", "noon", "evening", "bedtime")
_SLOT_ORDER = {slot: index for index, slot in enumerate(SLOTS)}

POINT_KINDS = ("dose", "rest", "excluded", "check", "gap")
# 明示休薬・予定なし・不明・競合・打切りは互いに別の状態で、確定した時点とも区別する。
STATES = ("resolved", "rest", "none", "unknown", "conflict", "truncated")
_CONFLICT_REASONS = ("schedule_overlap", "dose_days_conflict", "days_conflict", "days_end_conflict", "end_conflict", "spacing_conflict",
                     "per_day_timings_conflict", "step_overlap", "same_day_timing_reversed", "start_conflict")


def _identity(plan):
    """表示行番号や薬名ではなく、処方元・処方IDと版・保存時の位置または下書き行キー・指示版で照合する。"""
    basis = plan.get("basis") or {}
    return {"institution": basis.get("institution"), "prescription_id": basis.get("prescription_id"),
            "prescription_version": basis.get("prescription_version"), "position": basis.get("position"),
            "line_key": basis.get("line_key"), "instruction_version": plan.get("instruction_version")}


def time_points(plan):
    """1薬の展開結果を、指示が成立する日単位の時点の列へ射影する。

    返す時点は展開の起点そのままで、射影は起点をリセットしない。明示休薬は rest、指示の対象外は
    excluded、確定を待つ時点は check、同じ時点の指示の間は gap として服用の時点と区別する。
    未展開（unresolved）のとき時点は空であって0回の確定値ではない。"""
    if not isinstance(plan, dict) or not isinstance(plan.get("status"), str):
        raise ValueError("invalid schedule plan")
    basis = plan.get("basis") or {}
    evidence = basis.get("days") or {}
    points = []
    for day in plan.get("schedule") or []:
        date, timings = day.get("date"), day.get("timings")
        if not isinstance(date, str) or not calendar_date(date) or not isinstance(timings, list):
            continue
        parts = evidence.get(date) or []
        for timing in timings:
            own = [part for part in parts if part["kind"] == "dose" and timing in part.get("timings", ())]
            source = own[0].get("source") if own else None
            step = own[0].get("step") if own else None
            points.append({"date": date, "timing": timing, "kind": "dose", "source": source, "step": step})
    for date in sorted(evidence):
        if not calendar_date(date):
            continue
        for part in evidence[date]:
            kind = part.get("kind")
            if kind not in ("rest", "excluded", "check", "gap"):
                continue
            for timing in part.get("timings") or ():
                point = {"date": date, "timing": timing, "kind": kind, "source": part.get("source"), "step": part.get("step")}
                if part.get("hold") is not None:
                    point["hold"] = part["hold"]
                points.append(point)
    points.sort(key=lambda point: (point["date"], _SLOT_ORDER.get(point["timing"], len(_SLOT_ORDER)), point["kind"]))
    return {**_identity(plan), "drug_key": plan.get("drug_key"), "status": plan["status"],
            "starts_on": plan.get("starts_on"), "ends_on": plan.get("ends_on"),
            "truncated": bool(plan.get("truncated")), "unresolved_reasons": list(plan.get("unresolved_reasons") or ()),
            "dosing_days": plan.get("dosing_days"), "planned_doses": plan.get("planned_doses"),
            "first_dose": plan.get("first_dose"), "last_dose": plan.get("last_dose"), "points": points}


def state_of(projection, date=None):
    """射影の状態を1つに絞らず、成立した状態の集合で返す。不明・競合・打切りは確定時点の有無と別に立つ。"""
    states = set()
    reasons = projection.get("unresolved_reasons") or ()
    if projection.get("truncated"):
        states.add("truncated")
    if projection.get("status") != "resolved" or reasons:
        states.add("unknown")
    if any(any(reason == conflict or reason.startswith(conflict + ":") or reason.startswith(conflict + "_")
               for conflict in _CONFLICT_REASONS) for reason in reasons):
        states.add("conflict")
    points = projection.get("points") or []
    if date is not None:
        points = [point for point in points if point["date"] == date]
    kinds = {point["kind"] for point in points}
    if kinds & {"dose"}:
        states.add("resolved")
    if kinds & {"rest"}:
        states.add("rest")
    if kinds & {"excluded", "gap"} or (date is not None and not kinds):
        states.add("none")
    return states


def cut_window(projection, start, end):
    """表示期間で切り取る。時点と理由は切り取り前と同じものだけが残り、周期の起点は動かない。

    窓内の服用日数・回数は ``window`` に入れ、処方全体の ``dosing_days``・``planned_doses`` とは混ぜない。"""
    if not isinstance(projection, dict) or not isinstance(projection.get("points"), list):
        raise ValueError("invalid schedule projection")
    for value in (start, end):
        if not isinstance(value, str) or not calendar_date(value):
            raise ValueError("invalid window")
    if end < start:
        raise ValueError("invalid window")
    points = [point for point in projection["points"] if start <= point["date"] <= end]
    doses = [point for point in points if point["kind"] == "dose"]
    cut = dict(projection, points=points)
    cut["window"] = {"from": start, "to": end, "dosing_days": len({point["date"] for point in doses}),
                     "planned_doses": len(doses),
                     "first_dose": {"date": doses[0]["date"], "timing": doses[0]["timing"]} if doses else None,
                     "last_dose": {"date": doses[-1]["date"], "timing": doses[-1]["timing"]} if doses else None}
    return cut
