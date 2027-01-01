"""報告書の共通文と医師・ケアマネ限定の追記を初稿作成前に分ける契約（#2091）。

既存の先頭文は共通入力のままにし、選択した新規文書の宛先行からだけ、その相手への追記を
任意に開ける。薬剤師の明示入力と承認を維持し、薬剤師の署名文をAIで作らない。両者向けの
根拠と相手限定の事実を分け、共通欄に限定情報を提案しない。表示順や「医師」の文字だけで
結ばず、宛先の関係・事業所・連絡先・目的と患者・訪問・確定記録・根拠版の組を照合する。
選択解除・担当先変更で別宛先に自動移動せず、既存・訂正中・移管対象に上書きしない。
作成・全文確認・確定・出力・提供・再連絡は独立。
"""
from __future__ import annotations

# 操作の段階。独立で、作成だけで確定・提供しない。
STAGES = ("create", "review_full", "confirm", "output", "provide", "recontact")


def addendum_entry(recipient_row, *, selected):
    """宛先行を選択したときだけ追記を開ける。共通文だけの例は追加操作0。"""
    if selected is not True:
        return {"available": False, "extra_operations": 0}
    return {"available": True, "extra_operations": 1, "optional": True}  # 任意


def recipient_identity(row):
    """宛先の照合。関係・事業所・連絡先・目的の組。表示順や「医師」の文字だけでは結ばない。"""
    if not isinstance(row, dict):
        return None
    required = ("relation", "organization", "contact", "purpose")
    if not all(row.get(k) for k in required):
        return None
    return tuple(row[k] for k in required)


def version_binding(document):
    """患者・訪問・確定記録・根拠版の組。版のない結合は受理しない。"""
    required = ("patient_id", "visit_id", "record_version", "basis_version")
    if not all(isinstance(document, dict) and document.get(k) for k in required):
        return None
    return tuple(document[k] for k in required)


def limited_facts_never_in_common(fact):
    """相手限定の事実を共通欄に提案しない。"""
    return fact.get("recipient_limited") is True and fact.get("in_common") is True


def auto_move_on_unselect():
    """選択解除・担当先変更で別宛先に自動移動しない明示。"""
    return False


def overwrite_allowed(target):
    """既存・訂正中・移管対象には上書きしない。"""
    if not isinstance(target, dict):
        return True
    if target.get("exists") is True or target.get("correcting") is True or target.get("transferring") is True:
        return False
    return True


def pharmacist_signature_by_ai():
    """薬剤師の署名文をAIで作らない明示。"""
    return False


def stages_are_independent():
    """作成・全文確認・確定・出力・提供・再連絡は独立。"""
    return list(STAGES)


def retry_only_failed(results, current_basis):
    """成功分の再作成を避け、失敗先だけ現行根拠を再確認する。"""
    retry, keep = [], []
    for r in results or ():
        if r.get("succeeded") is True:
            keep.append(r.get("recipient"))  # 成功分は再作成しない
        else:
            retry.append({"recipient": r.get("recipient"), "basis": current_basis})
    return {"retry": retry, "keep": keep}
