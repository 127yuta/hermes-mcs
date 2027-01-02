"""空きの検索に前後の移動・帰着を乗せる規則（#694 の契約層）。

`free_slots` が返す時間だけの窓に、前の予定の終わりからの移動と次の固定予定までの
移動・帰着を両側で検査した結果を付ける。位置は保存済みの確認点だけを使い、
読取りでは辞書検索も外のサービスも呼ばない。

決めごと:
- 距離は保存点どうしの直線に事業所の係数（#455）を掛けて分にする。単位と根拠を
  結果に残す（メートル・秒）。
- 位置がない側は「移動の目安なし」。窓から引かず、暫定の空きとして印を付ける。
  移動不明を0分として扱わない。
- 再配置のときだけ対象自身の旧枠を一度解放するのは `free_slots` の moving_visit。
  ここでは改めて解放しない。
- 患者・位置が未確定の窓は「時間のみ空き」で、移動を含めた結果と区別する。
- 目安（直線×係数）と道路計算は別物。ここは目安だけを出し、経路計算はしない。
"""
import math

EARTH_RADIUS_M = 6_371_000

PROVISIONAL = "移動の目安なし"
TIME_ONLY = "時間のみ空き"
TOO_TIGHT = "前後の移動と帰着が入りません"


def straight_line_m(point_a, point_b):
    """2点（lat, lon の dict）の直線の距離メートル。"""
    lat1, lon1 = math.radians(point_a["lat"]), math.radians(point_a["lon"])
    lat2, lon2 = math.radians(point_b["lat"]), math.radians(point_b["lon"])
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def travel_estimate(point_a, point_b, coefficient):
    """直線の距離・秒・分の目安。位置が片方でも無ければ None。

    None は「0分」ではなく「目安がない」。係数は直線距離mあたりの秒の係数
    （事業所が決める #455 の設定: 距離×係数=道路の目安時間の秒）。"""
    if not point_a or not point_b:
        return None
    metres = straight_line_m(point_a, point_b)
    seconds = math.ceil(metres * coefficient)
    return {"metres": math.ceil(metres), "seconds": seconds, "minutes": math.ceil(seconds / 60)}


def travel_minutes(point_a, point_b, coefficient):
    """直線の距離に係数を掛けた移動の目安（分）。位置が片方でも無ければ None。"""
    estimate = travel_estimate(point_a, point_b, coefficient)
    return estimate and estimate["minutes"]


def _minutes_of(clock):
    hh, mm = clock.split(":")
    return int(hh) * 60 + int(mm)


def _surrounding(day_visits, start_min, end_min):
    """The nearest fixed items completely before and after one span."""
    visits = sorted(day_visits, key=lambda row: row["start_min"])
    prev = next((row for row in reversed(visits) if row["end_min"] <= start_min), None)
    nxt = next((row for row in visits if row["start_min"] >= end_min), None)
    return prev, nxt


def slot_travel_fit(start_min, end_min, day_visits, positions, coefficient, *,
                    patient_point, office_point, work_start, work_end):
    """Whether one exact span leaves the estimated travel before and after it.

    ``before_ok``/``after_ok`` are None while either saved point is missing: unknown
    travel is not failure and is never zero minutes. No patient identity leaves this rule."""
    prev, nxt = _surrounding(day_visits, start_min, end_min)
    origin = positions.get(prev["patient_id"]) if prev else office_point
    destination = positions.get(nxt["patient_id"]) if nxt else office_point
    before = travel_estimate(origin, patient_point, coefficient)
    after = travel_estimate(patient_point, destination, coefficient)
    before_from = prev["end_min"] if prev else work_start
    after_until = nxt["start_min"] if nxt else work_end
    return {"before": before, "after": after, "before_from": before_from, "after_until": after_until,
            "before_ok": None if before is None else before_from + before["minutes"] <= start_min,
            "after_ok": None if after is None else end_min + after["minutes"] <= after_until}


def annotate_windows(windows, day_visits, positions, coefficient, minutes, *,
                     patient_point=None, moving_visit_id=None, office_point=None):
    """時間だけの窓に両側の移動を乗せ、訪問自体に使える範囲へ狭める。

    windows: free_slots の1職員分（date/start/end/minutes の dict の列）
    day_visits: その職員のその日の訪問と場所の分からない固定予定
        （start_min/end_min/visit_id/patient_id、時刻分）
    positions: patient_id -> 確認済みの位置 dict（無ければ目安なし）
    patient_point: これから訪れる患者の位置（無ければ時間のみ空き）
    moving_visit_id: 再配置の対象（自身の旧枠は隣接として数えない）
    office_point: 一日の最初の出発と最後の帰着に使う事業所の位置

    返り値: 窓ごとに feasible・provisional（目安なしの側）・travel_before/after
    （分または None）・fit_minutes・reasons・time_only を付けた dict の列。
    start/end は移動を除いて訪問自体に使える範囲、original_start/original_end は
    もとの時間だけの窓。目安の無い側は0分に直さず、その側を狭めずに暫定とする。
    """
    out = []
    visits = [v for v in day_visits if v.get("visit_id") != moving_visit_id]
    for window in windows:
        w_start, w_end = _minutes_of(window["start"]), _minutes_of(window["end"])
        prev, nxt = _surrounding(visits, w_start, w_end)
        reasons = []
        if patient_point is None:
            out.append({**window, "feasible": True, "time_only": True,
                        "travel_before": None, "travel_after": None,
                        "provisional": [], "reasons": [TIME_ONLY],
                        "travel_before_seconds": None, "travel_after_seconds": None,
                        "distance_before_m": None, "distance_after_m": None,
                        "headroom_minutes": None,
                        "fit_minutes": w_end - w_start,
                        "original_start": window["start"], "original_end": window["end"]})
            continue
        origin = positions.get(prev["patient_id"]) if prev else office_point
        destination = positions.get(nxt["patient_id"]) if nxt else office_point
        before = travel_estimate(origin, patient_point, coefficient)
        after = travel_estimate(patient_point, destination, coefficient)
        before_minutes = before and before["minutes"]
        after_minutes = after and after["minutes"]
        provisional = []
        if before_minutes is None:
            provisional.append("before")
        if after_minutes is None:
            provisional.append("after")
        usable_start = min(w_start + (before_minutes or 0), w_end)
        usable_end = max(usable_start, w_end - (after_minutes or 0))
        fit = usable_end - usable_start
        feasible = fit >= minutes
        if not feasible:
            reasons.append(TOO_TIGHT)
        if provisional:
            reasons.append(PROVISIONAL)
        out.append({**window, "start": _clock(usable_start), "end": _clock(usable_end),
                    "minutes": fit, "feasible": feasible, "time_only": False,
                    "travel_before": before_minutes, "travel_after": after_minutes,
                    "travel_before_seconds": before and before["seconds"],
                    "travel_after_seconds": after and after["seconds"],
                    "distance_before_m": before and before["metres"],
                    "distance_after_m": after and after["metres"],
                    "headroom_minutes": None if nxt is None else max(0, fit - minutes),
                    "provisional": provisional, "reasons": reasons,
                    "fit_minutes": fit,
                    "original_start": window["start"], "original_end": window["end"]})
    return out


def _clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def headroom(window, day_visits, minutes):
    """選んだ枠の次の固定予定までの余裕（分）。次が無ければ None（制約なし）。"""
    w_end = _minutes_of(window["end"])
    starts = [v["start_min"] for v in day_visits if v["start_min"] >= w_end]
    return min(starts) - w_end if starts else None


NOTE = "移動の目安は直線の距離に係数を掛けたもので、道路の経路計算ではありません。"
