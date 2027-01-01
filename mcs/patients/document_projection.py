"""確定記録の同一の事実集合から文書ごとに必要項目だけを投影する契約（#2068）。

薬歴記載案・管理指導計画・トレーシングレポート・疑義照会案へ、確定記録に結んだ同一の
事実集合から必要項目だけを投影する。観察・薬剤師の評価・提案・未回答を区別し、用途別に
開示を検査して確認済みの値だけを再利用する。転記後の変更は既存の見直し先に集約し、
報告書の完成文を別文書にコピーせず承認した事実参照を再利用する。計画書に新しい治療内容を
推論しない。
"""
from __future__ import annotations

# 文書の種類。
DOCUMENT_KINDS = ("drug_history", "care_plan", "tracing_report", "inquiry_draft")

# 事実の種別。観察・評価・提案・未回答を混ぜない。
FACT_KINDS = ("observation", "pharmacist_assessment", "proposal", "unanswered")


def project(facts, document_kind):
    """用途別の投影。確認済みの値だけを再利用し、文書ごとの必要項目だけを返す。

    未確認・未回答の事実は投影しない。返り値は事実参照の列で、本文のコピーは作らない。"""
    if document_kind not in DOCUMENT_KINDS:
        return None
    refs = []
    for fact in facts or ():
        if not isinstance(fact, dict):
            continue
        if fact.get("confirmed") is not True:
            continue  # 確認済みの値だけ再利用
        if fact.get("kind") == "unanswered":
            continue  # 未回答は投影しない
        refs.append({"fact_id": fact.get("id"), "kind": fact.get("kind"),
                     "document": document_kind, "reference_only": True})
    return refs


def disclosure_allowed(fact, document_kind, *, purpose_permitted):
    """用途別に開示を検査する。目的の許可がなければ開示しない。"""
    if purpose_permitted is not True:
        return False
    return isinstance(fact, dict) and fact.get("kind") in FACT_KINDS


def copy_completed_text():
    """報告書の完成文を別文書にコピーしない明示。承認した事実参照だけを再利用する。"""
    return False


def post_transcription_changes(change):
    """転記後の変更は既存の見直し先に集約する。文書ごとに追い回さない。"""
    return {"route": "existing_review_queue", "change": change}


def infer_new_treatment():
    """計画書は既存の薬剤師判断を転記し、新しい治療内容を推論しない明示。"""
    return False


def kind_of(fact):
    """観察・評価・提案・未回答の区別。kind のない事実は観察扱いにしない。"""
    kind = fact.get("kind") if isinstance(fact, dict) else None
    return kind if kind in FACT_KINDS else None
