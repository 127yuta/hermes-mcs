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


def travel_minutes(point_a, point_b, coefficient):
    """直線の距離に係数を掛けた移動の目安（分）。位置が片方でも無ければ None。

    None は「0分」ではなく「目安がない」。係数は直線距離mあたりの秒の係数
    （事業所が決める #455 の設定: 距離×係数=道路の目安時間の秒）。"""
    if not point_a or not point_b:
        return None
    seconds = straight_line_m(point_a, point_b) * coefficient
    return math.ceil(seconds / 60)


def _minutes_of(clock):
    hh, mm = clock.split(":")
    return int(hh) * 60 + int(mm)


def annotate_windows(windows, day_visits, positions, coefficient, minutes, *,
                     patient_point=None, moving_visit_id=None):
    """時間だけの窓に両側の移動を乗せる。

    windows: free_slots の1職員分（date/start/end/minutes の dict の列）
    day_visits: その職員のその日の訪問（start/end/visit_id/patient_id、時刻分）
    positions: patient_id -> 確認済みの位置 dict（無ければ目安なし）
    patient_point: これから訪れる患者の位置（無ければ時間のみ空き）
    moving_visit_id: 再配置の対象（自身の旧枠は隣接として数えない）

    返り値: 窓ごとに feasible・provisional（目安なしの側）・travel_before/after
    （分または None）・fit_minutes・reasons・time_only を付けた dict の列。
    """
    out = []
    visits = [v for v in day_visits if v.get("visit_id") != moving_visit_id]
    visits.sort(key=lambda v: v["start_min"])
    for window in windows:
        w_start, w_end = _minutes_of(window["start"]), _minutes_of(window["end"])
        prev = next((v for v in reversed(visits) if v["end_min"] <= w_start), None)
        nxt = next((v for v in visits if v["start_min"] >= w_end), None)
        reasons = []
        if patient_point is None:
            out.append({**window, "feasible": True, "time_only": True,
                        "travel_before": None, "travel_after": None,
                        "provisional": [], "reasons": [TIME_ONLY],
                        "fit_minutes": w_end - w_start})
            continue
        before = travel_minutes(positions.get(prev["patient_id"]) if prev else None,
                                patient_point, coefficient) if prev else 0
        after = travel_minutes(patient_point,
                               positions.get(nxt["patient_id"]) if nxt else None,
                               coefficient) if nxt else 0
        provisional = []
        if prev and before is None:
            before = 0
            provisional.append("before")
        if nxt and after is None:
            after = 0
            provisional.append("after")
        need = minutes + (before or 0) + (after or 0)
        fit = w_end - w_start
        feasible = fit >= need
        if not feasible:
            reasons.append(TOO_TIGHT)
        if provisional:
            reasons.append(PROVISIONAL)
        out.append({**window, "feasible": feasible, "time_only": False,
                    "travel_before": before, "travel_after": after,
                    "provisional": provisional, "reasons": reasons,
                    "fit_minutes": fit})
    return out


def headroom(window, day_visits, minutes):
    """選んだ枠の次の固定予定までの余裕（分）。次が無ければ None（制約なし）。"""
    w_end = _minutes_of(window["end"])
    starts = [v["start_min"] for v in day_visits if v["start_min"] >= w_end]
    return min(starts) - w_end if starts else None


NOTE = "移動の目安は直線の距離に係数を掛けたもので、道路の経路計算ではありません。"
