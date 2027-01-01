"""入退院・外泊・死亡情報の訂正を原典に結び影響を要確認に留める契約（#2060）。

往診・受診・通所・短期入所・外泊・入院・退院・転院・死亡情報の訂正を原典に結ぶ。
日付なしの言及・予定・実際の入退院・薬の持込返還・再開指示を区別する。未確定の段階は
影響の試算のみで、確認後に休止期間・残薬再確認・退院処方との照合・初回訪問や持参薬の
準備・連携先への再確認を既存の対象行に提示する。入院を理由に全薬を一律休薬扱いにしない。
死亡等の高影響イベントは要確認に留める。撤回後も旧版の指示や日数を自動復活させない。
"""
from __future__ import annotations

# 情報の段階。言及・予定・実績を区別し、入院予定と実績は別。
STAGES = ("mentioned", "scheduled", "actual")

# 出来事の種別。死亡は高影響で要確認に留める。
EVENT_KINDS = ("house_call", "clinic_visit", "day_service", "short_stay", "overnight_stay",
               "admission", "discharge", "transfer", "death")

HIGH_IMPACT = ("death",)


def classify(event):
    """出来事の段階。日付のない言及は mentioned で、予定や実績にしない。"""
    if not isinstance(event, dict) or event.get("kind") not in EVENT_KINDS:
        return None
    if event.get("actual_at") is not None:
        return "actual"
    if event.get("scheduled_at") is not None:
        return "scheduled"
    return "mentioned"


def impact_preview(events):
    """未確定の段階では影響の試算のみ。休薬や取消は起こさない。

    返り値は影響を受け得る対象の列で、変更は一切適用しない。"""
    affected = []
    for event in events or ():
        if not isinstance(event, dict):
            continue
        stage = classify(event)
        if stage in ("mentioned", "scheduled"):
            affected.append({"kind": event.get("kind"), "stage": stage, "preview_only": True})
    return affected


def post_confirmation_actions(event):
    """確認後の提示。休止期間・残薬再確認・退院処方との照合・初回訪問と持参薬の準備・
    連携先への再確認を既存の対象行に提示する。実際の入退院だけが対象。"""
    if classify(event) != "actual":
        return []
    if event.get("kind") == "admission":
        return ["suspension_period", "residual_recheck", "partner_reconfirmation"]
    if event.get("kind") == "discharge":
        return ["discharge_prescription_reconcile", "first_visit_preparation",
                "brought_medication_preparation", "partner_reconfirmation"]
    return []


def blanket_suspension():
    """入院を理由に全薬を一律休薬扱いにしない明示。休止は確認済みの指示ごと。"""
    return False


def death_is_review_only(event):
    """死亡等の高影響イベントは要確認に留める。自動の停止や確定をしない。"""
    return event.get("kind") in HIGH_IMPACT


def revive_on_retraction(retracted):
    """撤回後も旧版の指示や日数を自動復活させない。常に空の復活リスト。"""
    return []


def unchanged_plans_survive(plans, event):
    """変更に無関係な予定は維持する。出来事に関係しない予定はそのまま返す。"""
    related = set(event.get("affected_plan_ids") or ())
    return [p for p in (plans or ()) if p.get("id") not in related]


def correction_link(correction):
    """訂正は原典に結ぶ。原典のない訂正は受理しない。"""
    if not isinstance(correction, dict):
        return None
    if not correction.get("source_id") or not correction.get("source_version"):
        return None
    return (correction["source_id"], correction["source_version"])
