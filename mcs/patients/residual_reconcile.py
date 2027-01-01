"""実測残薬と理論残薬の差を照合し見直し先を候補に留める契約（#2058）。

処方元・薬・規格・単位・用法時点・保管先・実測回を揃え、申告／実測／理論／充当済み／
回収済みを照合する。差の説明候補（中断・支援者変更・未回収旧包・外泊・飲み忘れ）は
根拠つきで提示するだけで自動選択しない。一包化・粉砕・混合・保管方法・支援者の見直しは
候補に留め、薬切れ計算には確認済みの数量だけを一度だけ渡す。調整済みの手持ちを再加算
しない。数量計算の複製はしない。
"""
from __future__ import annotations

# 照合する残薬の軸。残薬・調整した交付量・服用予定・実使用は別の軸で、混ぜない。
AXES = ("reported", "measured", "theoretical", "allocated", "collected")

# 差の説明候補。提示だけで、根拠のない自動選択はしない。
GAP_EXPLANATIONS = ("interruption", "supporter_change", "uncollected_old_package", "overnight_stay",
                    "missed_dose")

# 見直しの候補。候補に留め、自動決定しない。
REVIEW_CANDIDATES = ("unit_packaging", "crushing", "mixing", "storage_method", "supporter")


def normalize_row(row):
    """照合の行。処方元・薬・規格・単位・用法時点・保管先・実測回が揃わない行は比較不能。

    揃っていなければ None。欠けたまま理論値と比較して差を出さない。"""
    if not isinstance(row, dict):
        return None
    required = ("prescriber", "drug", "spec", "unit", "usage_time", "storage", "measurement_round")
    if not all(isinstance(row.get(f), str) and row.get(f) for f in required):
        return None
    return {f: row[f] for f in required}


def reconcile(rows):
    """実測と理論の差を行ごとに求める。充当済み・回収済みは別軸で差し引かずに示す。

    返り値: 行ごとに ``{"drug", "measured", "theoretical", "gap", "allocated",
    "collected"}``。measured/theoretical は数量、gap は measured - theoretical。
    数量の欠けた行は飛ばす（未取得を0にしない）。"""
    out = []
    for row in rows or ():
        key = normalize_row(row)
        if key is None:
            continue
        measured, theoretical = row.get("measured"), row.get("theoretical")
        if type(measured) not in (int, float) or type(theoretical) not in (int, float):
            continue
        out.append({"drug": key["drug"], "measured": measured, "theoretical": theoretical,
                    "gap": measured - theoretical,
                    "allocated": row.get("allocated"), "collected": row.get("collected"),
                    "unit": key["unit"]})
    return out


def explanation_candidates(row, evidence):
    """差の説明候補を根拠つきで並べる。根拠のある候補だけを返し、優先順位や自動選択はしない。"""
    out = []
    for candidate in GAP_EXPLANATIONS:
        basis = (evidence or {}).get(candidate)
        if basis:
            out.append({"candidate": candidate, "basis": basis})
    return out


def review_candidates():
    """見直しの候補。提示だけで選択しない。"""
    return list(REVIEW_CANDIDATES)


def supply_input(rows):
    """薬切れ計算に渡す数量。確認済みの実測だけを一度だけ渡す。

    理論値や申告は渡さず、調整済みの手持ちを再加算しない。同じ行を二度渡さない。"""
    out = []
    seen = set()
    for row in rows or ():
        key = normalize_row(row)
        if key is None or row.get("confirmed") is not True:
            continue
        if type(row.get("measured")) not in (int, float):
            continue
        dedupe = (key["drug"], key["spec"], key["measurement_round"])
        if dedupe in seen:
            continue
        seen.add(dedupe)
        out.append({"drug": key["drug"], "spec": key["spec"], "quantity": row["measured"],
                    "unit": key["unit"]})
    return out


def no_auto_support_selection():
    """根拠のない支援方法の自動選択をしない明示。"""
    return True
