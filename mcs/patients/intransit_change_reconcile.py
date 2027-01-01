"""監査後・配達途中の変更連絡を所在別に照合する契約（#2085）。

変更元の原典版・処方行・適用初回・指図版・包または明細・現在地・相手・受領状態を照合する。
予告は原文確認、確定指示は既存の再監査・連絡・旧包照合へ案内する。手渡し後の所在不明は
確認待ちとする。未交付分・受領確認待ち・既交付・持帰り・返戻を混ぜない。関係する人の
既存用件だけを差分更新し、連絡済みと実対応済みを分離する。
"""
from __future__ import annotations

# 所在の状態。混ぜない。
LOCATIONS = ("undelivered", "receipt_pending", "delivered", "carried_back", "returned")

# 変更連絡の段階。予告と確定指示は別。
NOTICE_STAGES = ("advance_notice", "confirmed_instruction")


def reconcile_keys(change):
    """照合に必要な鍵。全部そろわない変更は照合不能。"""
    required = ("source_version", "prescription_line", "applied_from", "instruction_version",
                "package_id", "location", "recipient", "receipt_state")
    missing = [k for k in required if not (isinstance(change, dict) and change.get(k))]
    return {"complete": not missing, "missing": missing}


def route_for(notice):
    """予告は原文確認へ、確定指示は既存の再監査・連絡・旧包照合へ案内する。"""
    if not isinstance(notice, dict):
        return None
    if notice.get("stage") == "advance_notice":
        return "original_review"
    if notice.get("stage") == "confirmed_instruction":
        return ["re_audit", "contact", "old_package_reconcile"]
    return None


def location_of(package):
    """所在の状態。手渡し後の所在不明は確認待ち。"""
    if not isinstance(package, dict):
        return "receipt_pending"
    if package.get("delivered") is True and package.get("whereabouts_unknown") is True:
        return "receipt_pending"  # 所在不明は確認待ち
    if package.get("delivered") is True:
        return "delivered"
    if package.get("carried_back") is True:
        return "carried_back"
    if package.get("returned") is True:
        return "returned"
    if package.get("receipt_confirmed") is not True:
        return "receipt_pending"
    return "undelivered"


def affected_matters(matters, change):
    """関係する人の既存用件だけを差分更新する。無関係な用件は新たに作らない。"""
    involved = set(change.get("involved_matter_ids") or ())
    return [m for m in (matters or ()) if m.get("id") in involved]


def contacted_vs_implemented(matter):
    """連絡済みと実対応済みを分離する。連絡だけでは対応済みにしない。"""
    if matter.get("implemented") is True:
        return "implemented"
    if matter.get("contacted") is True:
        return "contacted"
    return "open"
