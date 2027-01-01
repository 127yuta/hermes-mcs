"""対応期限・急ぎ・状態変化・薬切れ・未回答・報告残件を担当別に集約する契約（#2059）。

理由・最終更新・未取得・次の一手を表示し、既存の緊急通知を束ねて遅らせない。期限不明を
無視せず、未割当も権限内で確認可能にする。情報を見た・依頼を受けた・対応を実施した・
報告を提供したは別の段階で、行のクリックは業務完了にしない。重症度を推論せず診断や
自動トリアージをしない。新規タスクとして複写しない。
"""
from __future__ import annotations

# 集約の種別。期限と明示された至急を使い、重症度の推論はしない。
BUCKETS = ("deadline", "explicit_urgent", "state_change", "supply_exhaustion", "unanswered",
           "report_leftover")

# 段階。見た・受けた・実施した・報告したは別で、閲覧は対応にしない。
STAGES = ("seen", "accepted", "implemented", "reported")


def bucket_of(item):
    """行を種別へ対応付ける。明示の至急だけを急ぎとし、重症度は推論しない。"""
    if not isinstance(item, dict):
        return None
    if item.get("explicit_urgent") is True:
        return "explicit_urgent"
    for key, bucket in (("deadline", "deadline"), ("state_change", "state_change"),
                        ("supply_exhaustion", "supply_exhaustion"), ("unanswered", "unanswered"),
                        ("report_leftover", "report_leftover")):
        if item.get(key) is True:
            return bucket
    return None


def aggregate(items, *, viewer_scope):
    """担当別の集約。権限内の行だけを数え、件数と明細の母数を一致させる。

    未割当の行は assignee None で権限内なら残す。期限不明（deadline None）の行も
    落とさない。権限外の行は件数にも出ない。返り値: assignee ごとに
    ``{"rows": [...], "count": 件数}`` と未取得の有無。"""
    out = {}
    missing = False
    for item in items or ():
        if not isinstance(item, dict):
            continue
        if item.get("fetch_failed") is True:
            missing = True  # 取得失敗と有効な0件を区別する
            continue
        if item.get("scope") != viewer_scope:
            continue  # 権限外は件数にも出さない
        bucket = bucket_of(item)
        if bucket is None:
            continue
        assignee = item.get("assignee")  # 未割当は None のまま保持
        entry = out.setdefault(assignee, {"rows": [], "count": 0})
        entry["rows"].append({"id": item.get("id"), "bucket": bucket,
                              "reason": item.get("reason"), "updated_at": item.get("updated_at"),
                              "deadline": item.get("deadline"),  # 期限不明は None のまま
                              "next_action": item.get("next_action"),
                              "stage": item.get("stage")})
        entry["count"] += 1
    return {"by_assignee": out, "fetch_missing": missing}


def urgent_not_delayed(item):
    """既存の緊急通知を束ねて遅らせない。明示の至急は集約を待たず即時扱い。"""
    return item.get("explicit_urgent") is True


def click_is_not_completion(stage_before, clicked):
    """行のクリックは業務完了にしない。閲覧で段階は進めない。"""
    if not clicked:
        return stage_before
    return stage_before  # seen へさえ自動で進めない。段階の変化は明示操作だけ


def restore_point(view):
    """患者を開いたあとの復帰先。元のフィルタ・行・スクロールをそのまま返す。"""
    if not isinstance(view, dict):
        return None
    return {"filter": view.get("filter"), "row": view.get("row"), "scroll": view.get("scroll")}


def no_severity_inference():
    """重症度の推論・診断・自動トリアージをしない明示。"""
    return True
