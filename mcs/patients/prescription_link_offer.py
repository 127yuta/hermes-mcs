"""比較済みの特定版の処方を人の選択で受取へ結ぶ契約（#2088）。

受取を起点に比較を開いたときだけ「この処方に結ぶ」を提示する。患者・受取IDと版・処方ID
と版・交付日・処方元・原本識別・分割別紙の区別を既存の確認に渡す。比較を開いただけでは
未選択で、日付・名称の一致で自動選択しない。保存時に両方の版を同一取引内で再照合し、
差替え・取消・権限変更・先行登録時は新規処方に切り替えず差分へ戻す。未保存の入力を
黙って破棄せず、応答消失時は受取の現行リンクを照会し、取り込まれた別処方に結び直さない。
"""
from __future__ import annotations

# 既存の確認に渡す項目。
CONFIRM_FIELDS = ("patient_id", "receipt_id", "receipt_version", "prescription_id",
                  "prescription_version", "dispensed_date", "prescriber", "original_identity",
                  "division")


def offer_available(entry_point):
    """受取を起点に比較を開いたときだけ提示する。履歴の再選択や一覧からは出さない。"""
    return entry_point == "receipt_comparison"


def auto_select(comparison):
    """日付・名称の一致で自動選択しない。常に未選択。"""
    return None


def confirm_payload(receipt, prescription):
    """既存の確認に渡す両方の版つきの情報。"""
    if not isinstance(receipt, dict) or not isinstance(prescription, dict):
        return None
    return {"patient_id": receipt.get("patient_id"),
            "receipt_id": receipt.get("receipt_id"), "receipt_version": receipt.get("version"),
            "prescription_id": prescription.get("prescription_id"),
            "prescription_version": prescription.get("version"),
            "dispensed_date": prescription.get("dispensed_date"),
            "prescriber": prescription.get("prescriber"),
            "original_identity": receipt.get("original_identity"),
            "division": receipt.get("division")}


def save_reverify(receipt, prescription, *, receipt_version_now, prescription_version_now,
                  scope_valid=True, prior_link_exists=False):
    """保存時に同一取引内で両方の版を再照合する。版の不一致では書かない。

    差替え・取消・権限変更・別担当による先行登録では新規処方に切り替えず差分へ戻す。"""
    if receipt.get("cancelled") is True or prescription.get("cancelled") is True:
        return {"write": False, "reason": "cancelled"}
    if receipt_version_now != receipt.get("version"):
        return {"write": False, "reason": "receipt_version_changed"}
    if prescription_version_now != prescription.get("version"):
        return {"write": False, "reason": "prescription_version_changed"}
    if scope_valid is not True:
        return {"write": False, "reason": "scope_lost"}
    if prior_link_exists is True:
        return {"write": False, "reason": "prior_link"}  # 先行登録は差分へ
    if receipt.get("patient_id") != prescription.get("patient_id"):
        return {"write": False, "reason": "wrong_patient"}  # 誤紐付け0
    return {"write": True, "reason": None}


def discard_unsaved_input():
    """未保存の入力を黙って破棄しない明示。"""
    return False


def after_response_loss(receipt_current):
    """応答消失時は受取の現行リンクを照会する。別処方への結び直しはしない。"""
    if not isinstance(receipt_current, dict):
        return {"action": "query", "rebind": False}
    if receipt_current.get("linked_prescription_id"):
        return {"action": "already_linked", "rebind": False,
                "prescription_id": receipt_current["linked_prescription_id"]}
    return {"action": "retry_explicit", "rebind": False}  # 明示の再操作だけ。自動で別に結ばない


def duplicate_receipt_guard(existing):
    """二重受付をしない。同じ受取の再送は1件のまま。"""
    return existing is not None
