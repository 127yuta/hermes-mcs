"""訪問予定から発注・調剤・監査・持参と受取の準備期限を逆算する契約（#2062）。

訪問候補・確定、受領、在庫の確認状態、発注締切・納期、休日、調剤方法、監査可否、配達経路を
参照し、必要な準備を逆算する。未確認条件・間に合わない工程・担当・持参と旧包回収を表示する。
発注情報の未連携時は欠品と断定しない。処方差替えで旧指図と再監査要否を既存工程へ戻す。
予定を作れない場合も準備不足の理由は読める。期限窓→準備の可否→配置→再検証の一方向で循環しない。
"""
from __future__ import annotations

# 逆算する工程。
STEPS = ("ordering", "dispensing", "audit", "delivery", "carrying", "collection")


def backcalculate(visit_at, steps):
    """訪問時刻から各工程の期限を逆算する。steps は {工程: 所要秒数}。

    返り値: 工程ごとの期限（訪問時刻−累積所要）。所要の不明な工程は期限を出さない。"""
    if type(visit_at) not in (int, float):
        return None
    deadlines = {}
    remaining = visit_at
    for step, duration in (steps or {}).items():
        if type(duration) not in (int, float):
            deadlines[step] = None  # 不明は既知にしない
            continue
        remaining -= duration
        deadlines[step] = remaining
    return deadlines


def feasibility(deadlines, now, unavailable=()):
    """間に合わない工程を判定する。期限が現在より前なら間に合わない。休日は不可の日。"""
    late, ok = [], []
    for step, deadline in (deadlines or {}).items():
        if deadline is None:
            ok.append(step)  # 不明は間に合わないと断定しない
        elif deadline in set(unavailable or ()):
            late.append(step)
        elif deadline < now:
            late.append(step)
        else:
            ok.append(step)
    return {"late": sorted(late), "ok": sorted(ok)}


def stock_unknown_is_not_out_of_stock(ordering_linked):
    """発注情報の未連携時は欠品と断定しない明示。"""
    if ordering_linked is not True:
        return "unknown"  # 欠品ではない
    return "linked"


def prescription_replacement(old_instruction):
    """処方差替えで旧指図と再監査要否を既存工程へ戻す。新しい工程を作らない。"""
    if not isinstance(old_instruction, dict):
        return None
    return {"return_to": "existing_pipeline", "instruction": old_instruction.get("id"),
            "audit_needed": old_instruction.get("audited") is True}


def preparation_shortage_readable(deadlines):
    """予定を作れない場合も準備不足の理由は読める。期限の出ない工程を理由として返す。"""
    return sorted(step for step, deadline in (deadlines or {}).items() if deadline is None)


def unconfirmed_conditions(rows):
    """未確認条件の表示。確認状態のない条件は確認済みにしない。"""
    return sorted(r.get("condition") for r in (rows or ())
                  if isinstance(r, dict) and r.get("confirmed") is not True)
