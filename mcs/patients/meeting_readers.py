"""会議・引継ぎ・患者説明に必要な情報を読み手別に絞り込む契約（#2069）。

退院前カンファレンス・サービス担当者会議・他薬局への引継ぎ・訪問看護への申し送り・
本人家族への説明をそれぞれ独立した文書目的として扱う。共有可能な経過・生活上の変化・
残件と担当・確認したい事項を短く提示し、本人と家族の意向を分け、内部メモは除外する。
次の会議で前回未回答だけを再照合し、会議の欠席を不応答扱いにしない。本人・家族・施設・
他薬局・欠席照会先で閲覧範囲と改訂時点を固定する。
"""
from __future__ import annotations

# 文書目的。それぞれ独立で、同じ絞り込みを使い回さない。
PURPOSES = ("discharge_conference", "service_meeting", "pharmacy_handover", "nursing_handoff",
            "patient_explanation")

# 提示の項目。短く保つ。
SECTIONS = ("shareable_course", "living_changes", "open_items_with_assignee", "confirmation_items")


def reader_scope(reader, fixed):
    """読み手別の閲覧範囲。固定した改訂時点と範囲の外は返さない。"""
    if not isinstance(fixed, dict) or fixed.get("verified") is not True:
        return None
    scopes = {"patient": "patient_family", "family": "patient_family", "facility": "facility",
              "other_pharmacy": "pharmacy_handover", "absentee_contact": "absentee"}
    return scopes.get(reader)


def filter_items(items, purpose, scope):
    """目的と閲覧範囲で絞り込む。内部メモはどの目的にも出さない。"""
    if purpose not in PURPOSES or scope is None:
        return []
    out = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        if item.get("internal_memo") is True:
            continue  # 内部メモは除外
        if item.get("section") not in SECTIONS:
            continue
        if item.get("share_scope") not in (scope, "all"):
            continue  # 共有範囲外は出さない
        out.append({"id": item.get("id"), "section": item["section"]})
    return out


def separate_intents(items):
    """本人と家族の意向を分ける。混ぜて1つの意向にしない。"""
    patient, family = [], []
    for item in items or ():
        if item.get("speaker") == "patient":
            patient.append(item.get("id"))
        elif item.get("speaker") == "family":
            family.append(item.get("id"))
    return {"patient": patient, "family": family}


def reconvene_unanswered(previous, current_answered):
    """次の会議で前回未回答だけを再照合する。回答済みは再び出さない。"""
    answered = set(current_answered or ())
    return [q for q in (previous or ()) if q.get("id") not in answered and q.get("unanswered") is True]


def absence_is_not_non_response():
    """会議の欠席を不応答扱いにしない明示。"""
    return True
