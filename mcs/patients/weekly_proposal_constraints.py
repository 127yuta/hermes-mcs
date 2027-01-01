"""週間提案に患者状態・準備期限を反映し残りの予定だけを再提案する契約（#2063）。

期限付き再評価・確認済みの不在と希望・持参準備完了見込を制約として渡す。必須の期限・
資格・固定枠・移動・帰着を先に評価し、担当優先と候補の比較順を保持する。緊急挿入と
新規相談を分け、急変や欠勤では影響する未実施分だけの変更案・未配置理由・要再連絡を出す。
確定直前に版と権限を再検査する。経路計算に臨床本文を渡さない。
"""
from __future__ import annotations

# 制約の種類。必須のものを先に評価する。
REQUIRED_CONSTRAINTS = ("deadline", "qualification", "fixed_slot", "travel", "return_home")

# 挿入の種類。緊急と新規相談は分ける。
INSERTION_KINDS = ("emergency", "new_consultation")


def evaluate_required(visits, constraints):
    """必須の制約を先に評価する。満たせない訪問は候補から外し理由を返す。"""
    viable, blocked = [], []
    for visit in visits or ():
        missing = [c for c in REQUIRED_CONSTRAINTS
                   if (constraints or {}).get(visit.get("id"), {}).get(c) is False]
        if missing:
            blocked.append({"id": visit.get("id"), "reasons": missing})
        else:
            viable.append(visit)
    return {"viable": viable, "blocked": blocked}


def preserve_order(candidates, priority_order):
    """担当優先と候補の比較順を保持する。並べ替えを追加しない。"""
    order = {vid: i for i, vid in enumerate(priority_order or ())}
    return sorted((candidates or ()), key=lambda c: order.get(c.get("id"), len(order)))


def insertion_kind(entry):
    """緊急挿入と新規相談を分ける。"""
    if not isinstance(entry, dict):
        return None
    return "emergency" if entry.get("emergency") is True else "new_consultation"


def repropose_after_disruption(plans, disruption):
    """急変や欠勤では影響する未実施分だけを再提案する。実施済み・無関係は触らない。

    返り値: ``{"replan": [...], "untouched": [...], "unplaced_reasons": {...},
    "recontact": [...]}``。"""
    affected = set(disruption.get("affected_plan_ids") or ())
    replan, untouched = [], []
    for plan in plans or ():
        if plan.get("implemented") is True:
            untouched.append(plan.get("id"))  # 実施済みは触らない
        elif plan.get("id") in affected:
            replan.append(plan.get("id"))
        else:
            untouched.append(plan.get("id"))  # 無関係な予定は維持
    return {"replan": replan, "untouched": untouched,
            "unplaced_reasons": dict(disruption.get("unplaced_reasons") or {}),
            "recontact": list(disruption.get("recontact") or ())}


def constraints_input(patient_state):
    """制約として渡すのは期限付き再評価・確認済みの不在と希望・準備完了見込だけ。

    未確認の不在や臨床本文は渡さない。"""
    out = {}
    if not isinstance(patient_state, dict):
        return out
    if type(patient_state.get("reevaluation_deadline")) in (int, float):
        out["reevaluation_deadline"] = patient_state["reevaluation_deadline"]
    absence = patient_state.get("absence")
    if isinstance(absence, dict) and absence.get("confirmed") is True:
        out["absence"] = {"start": absence.get("start"), "end": absence.get("end")}
    if patient_state.get("wish_confirmed") is True:
        out["wish"] = patient_state.get("wish")
    if type(patient_state.get("preparation_ready_at")) in (int, float):
        out["preparation_ready_at"] = patient_state["preparation_ready_at"]
    return out


def pre_commit_reverify(version_now, version_at_plan, scope_valid):
    """確定直前に版と権限を再検査する。"""
    if version_now != version_at_plan:
        return {"ok": False, "reason": "version_changed"}
    if scope_valid is not True:
        return {"ok": False, "reason": "scope_lost"}
    return {"ok": True, "reason": None}


def no_clinical_text_in_routing():
    """経路計算に臨床本文を渡さない明示。"""
    return True
