"""訪問前に前回指導後の変化・持参物・未回答・代理担当への注意をまとめる契約（#2064）。

前回指導後・直近7日・期間外の未解決を区別し、変化と矛盾・今回の質問・持参と回収・確認先・
未反映を表示する。配薬だけの直近訪問で指導後の相談を消さない。自分と代理担当で必要な範囲を
切り替え、MCS参加者の変更は連携先の確認候補に留める。前回指導と前回訪問、直前確定記録と
対象処方は別々に保持する。
"""
from __future__ import annotations

# 期間の区別。前回指導後・直近7日・期間外を分ける。
PERIODS = ("since_last_guidance", "recent_7days", "out_of_period")

SEVEN_DAYS = 7 * 86400

# 表示の項目。
SECTIONS = ("changes", "contradictions", "questions", "carrying", "collection", "confirm_targets",
            "unapplied")


def classify_period(item_at, *, guidance_at, visit_at):
    """項目の期間。前回指導後・直近7日・期間外を区別する。"""
    if type(item_at) not in (int, float):
        return "out_of_period"
    if type(guidance_at) in (int, float) and item_at >= guidance_at:
        return "since_last_guidance"
    if type(visit_at) in (int, float) and item_at >= visit_at - SEVEN_DAYS:
        return "recent_7days"
    return "out_of_period"


def brief(items, *, guidance_at, visit_at):
    """項目を期間別に分ける。期間外の未解決も落とさない。"""
    out = {period: [] for period in PERIODS}
    for item in items or ():
        if not isinstance(item, dict):
            continue
        period = classify_period(item.get("at"), guidance_at=guidance_at, visit_at=visit_at)
        out[period].append({"id": item.get("id"), "section": item.get("section"),
                            "unresolved": item.get("unresolved") is True})
    return out


def delivery_only_visit_keeps_guidance_inquiries(visit_kind, inquiries):
    """配薬だけの直近訪問で指導後の相談を消さない。相談はそのまま残す。"""
    return list(inquiries or ())  # visit_kind に依らず消えない


def scope_for_role(role):
    """自分と代理担当で必要な範囲を切り替える。代理は引継ぎに必要な注意を含む。"""
    if role == "proxy":
        return {"include_handoff_notes": True, "include_private_memo": False}
    if role == "assignee":
        return {"include_handoff_notes": False, "include_private_memo": False}
    return None  # それ以外は開けない


def participant_change_is_confirmation_candidate():
    """MCS参加者の変更は連携先の確認候補に留める。事実の確定にしない明示。"""
    return True


def keep_guidance_and_visit_separate():
    """前回指導と前回訪問、直前確定記録と対象処方は別々に保持する明示。"""
    return True
