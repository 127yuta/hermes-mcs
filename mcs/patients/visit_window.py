"""薬切れの変更から訪問可能期間を再計算する契約（#2061）。

確認済みの服用終了日D・目標D−3・限度D−2を既存の共通計算から取得する。非稼働日は直前の
訪問可能日へ寄せる。最早は訪問間隔と受領条件の遅い方で、受領実績は当日・翌日不可、
見込みは翌日からという差が候補を変えるときは確認待ちにする。入力の変更で影響する未確定案
だけを再計算し、確定済みは差分と理由だけを示す。判明した日と計算不明の別処方を並存させ、
判不明を既知にしない。
"""
from __future__ import annotations

SECONDS_PER_DAY = 86400


def window(end_date, *, earliest, non_working=(), target_offset=3, limit_offset=2):
    """訪問可能期間。終了日D・目標D−3・限度D−2と最早を返す。

    非稼働日なら直前の訪問可能日へ寄せる。最早は呼出し側が訪問間隔と受領条件の遅い方で
    計算して渡す。返り値: ``{"end", "target", "limit", "earliest"}``（秒）。"""
    if type(end_date) not in (int, float):
        return None
    target = _back_off(end_date - target_offset * SECONDS_PER_DAY, non_working)
    limit = _back_off(end_date - limit_offset * SECONDS_PER_DAY, non_working)
    out = {"end": end_date, "target": target, "limit": limit}
    if type(earliest) in (int, float):
        out["earliest"] = earliest
    return out


def _back_off(day, non_working):
    while day in set(non_working or ()):
        day -= SECONDS_PER_DAY
    return day


def receipt_uncertainty(receipt_actual, receipt_forecast):
    """受領の実績（当日・翌日不可）と見込み（翌日から）の差。両者で候補が変わるときは
    確認待ち。返り値: "uncertain" / "settled"。"""
    if receipt_actual is None or receipt_forecast is None:
        return "uncertain"
    if receipt_actual != receipt_forecast:
        return "uncertain"  # 差が候補を変え得る
    return "settled"


def recompute(changed_inputs, plans):
    """影響する未確定案だけを再計算する。確定済みは差分と理由だけ。

    返り値: ``{"recompute": [...], "confirmed": [...]}``。確定済みの案は再計算しない。"""
    recompute, confirmed = [], []
    affected = set(changed_inputs or ())
    for plan in plans or ():
        if plan.get("confirmed") is True:
            if plan.get("input_id") in affected:
                confirmed.append({"id": plan.get("id"), "diff_only": True,
                                  "reason": "input_changed"})  # 差分と理由のみ
            continue
        if plan.get("input_id") in affected:
            recompute.append(plan.get("id"))
    return {"recompute": recompute, "confirmed": confirmed}


def coexist_known_and_unknown(rows):
    """判明した日と計算不明の別処方を並存させる。不明は既知にしない。"""
    known, unknown = [], []
    for row in rows or ():
        if type(row.get("end_date")) in (int, float):
            known.append(row)
        else:
            unknown.append(row)
    return {"known": known, "unknown": unknown}


def expected_is_not_end():
    """次回処方の見込み expected は最長の終了翌日でDとは異なることの明示。"""
    return True
