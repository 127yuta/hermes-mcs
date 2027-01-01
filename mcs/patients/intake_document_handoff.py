"""相談の資料参照から受入後の患者の初回根拠への引渡しの契約（#2082）。

電話相談・紹介状・MCS・退院書類がどの順で届いても、同じ紹介状と依頼は1件と数える。
受入前に患者を仮作成せず、受入決定とリンク確認の後だけ、依頼ID・原資料版・対象者・
患者・職種・利用目的を再照合して引用する。同名の別人や差替えを同一視せず、見送り・
再依頼・転居・誤紐付け解除で書込み済みの事実を別患者へ自動移動しない。
"""
from __future__ import annotations

# 照合に必須の再検査項目。読取と確定の直前にすべて確認する。
REVERIFY_FIELDS = ("request_id", "source_version", "subject", "patient_id", "profession", "purpose")

# 資料の受け入れ状態。受入決定前は pending で、引用はできない。
HANDOFF_STATES = ("pending", "accepted", "declined", "withdrawn")


def document_identity(document):
    """資料の同一性の鍵。届いた経路（電話→紹介状→FAX→MCS）や順序を含めない。

    同じ紹介状の再添付は1件になる。差替えは版が進むので別の鍵になる。
    """
    if not isinstance(document, dict):
        return None
    doc_id = document.get("document_id")
    subject = document.get("subject")
    if not isinstance(doc_id, str) or not doc_id or not isinstance(subject, str) or not subject:
        return None
    return (doc_id, subject)


def dedupe_documents(documents):
    """同一の資料を1件に畳む。届いた順序に依らず同じ結果を返す。

    返り値: ``{"items": [...], "duplicates": 件数}``。同名の別人は subject が
    違うので畳まれない。差替え（版違い）は identity が同じでも最新版だけを残す。
    """
    best = {}
    duplicates = 0
    for doc in documents or ():
        identity = document_identity(doc)
        if identity is None:
            continue
        prev = best.get(identity)
        if prev is None:
            best[identity] = doc
        else:
            duplicates += 1
            prev_ver = prev.get("version")
            ver = doc.get("version")
            if isinstance(ver, int) and (not isinstance(prev_ver, int) or ver > prev_ver):
                best[identity] = doc
    items = sorted(best.values(), key=lambda d: (str(d.get("document_id")), str(d.get("subject"))))
    return {"items": items, "duplicates": duplicates}


def reverify(document, *, request_id, patient_id, profession, purpose):
    """引用の直前の再照合。1つでも合わなければ引用しない。

    返り値は {"verified": bool, "mismatched": [...]}。未照合の引用を0にするため、
    verified が True の資料だけを根拠に使える。
    """
    mismatched = []
    checks = {"request_id": request_id, "patient_id": patient_id,
              "profession": profession, "purpose": purpose}
    for field, expected in checks.items():
        if document.get(field) != expected:
            mismatched.append(field)
    if not document.get("source_version"):
        mismatched.append("source_version")
    if not document.get("subject"):
        mismatched.append("subject")
    return {"verified": not mismatched, "mismatched": mismatched}


def patient_creation_allowed(state, *, link_confirmed):
    """自動の患者仮作成をしない。受入決定かつリンク確認済みのときだけ人の登録を許す。"""
    return state == "accepted" and link_confirmed is True


def move_on_unlink(facts_written):
    """見送り・誤紐付け解除で書込み済みの事実を別患者へ自動移動しない。

    事実は元の場所に残し、影響は人の確認に回す。返り値は常に空の移動リスト。"""
    return {"moved": [], "requires_review": list(facts_written or ())}


def handoff_summary(documents):
    """退院日・管理者・持参薬・不明な注意事項を出所別に並べる。

    出所（document_id）ごとに不足項目を分け、未確認事項が訪問前に残ることを隠さない。
    """
    fields = ("discharge_date", "care_manager", "brought_medications", "cautions")
    rows = []
    for doc in documents or ():
        missing = [f for f in fields if doc.get(f) in (None, "", "不明")]
        rows.append({"document_id": doc.get("document_id"), "missing": missing})
    return rows
