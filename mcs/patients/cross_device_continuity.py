"""役割と端末をまたいで前回からの変化・今回の確認・次の対応へ戻れる契約（#2077）。

患者詳細の先頭を現在・前回からの変化・次の対応で構成し、原文・薬の該当時点・実測・
担当者・宛先別残件へ既存面から移り元の条件に戻す。下書きと確定、未確認となしを区別する。
別端末では保存済みだけ復元し未保存を識別する。選択中の患者や権限が変われば旧表示を消す。
候補・保存・業務確定・提供の状態語を分ける。同じ患者・別訪問の判定を混ぜない。
"""
from __future__ import annotations

# 状態語。候補・保存・業務確定・提供を混ぜない。
STATE_WORDS = ("candidate", "saved", "confirmed", "provided")

# 先頭の構成。現在・前回からの変化・次の対応。
LEAD_SECTIONS = ("current", "changes_since_last", "next_actions")


def lead_structure():
    """患者詳細の先頭の構成。"""
    return list(LEAD_SECTIONS)


def distinguish_draft_and_confirmed(entry):
    """下書きと確定、未確認となしを区別する。"""
    if not isinstance(entry, dict):
        return "unconfirmed"
    if entry.get("confirmed") is True:
        return "confirmed"
    if entry.get("value") is None:
        return "unconfirmed"  # 未確認は「なし」にしない
    return "draft"


def restore_on_other_device(saved_entries, unsaved_present):
    """別端末では保存済みだけ復元し、未保存は識別する。"""
    return {"restored": [e for e in (saved_entries or ()) if e.get("saved") is True],
            "unsaved_present": bool(unsaved_present)}


def clear_on_context_change(current_patient, current_scope, view_patient, view_scope):
    """選択中の患者や権限が変われば旧表示を消す。"""
    if current_patient != view_patient:
        return True
    if current_scope != view_scope:
        return True
    return False


def navigation_return(view):
    """既存面から移り元の条件に戻す。フィルタ・行・スクロールを保持する。"""
    if not isinstance(view, dict):
        return None
    return {"filter": view.get("filter"), "row": view.get("row"), "scroll": view.get("scroll")}


def never_mix_visits(judgment_a, judgment_b):
    """同じ患者でも別訪問の判定を混ぜない。visit が違う判定は結合しない。"""
    if not isinstance(judgment_a, dict) or not isinstance(judgment_b, dict):
        return False
    return judgment_a.get("visit_id") == judgment_b.get("visit_id")


def state_word_of(entry):
    """状態語を1つに決める。候補→保存→確定→提供の順で進み、逆戻りしない。"""
    if not isinstance(entry, dict):
        return None
    for word in reversed(STATE_WORDS):
        if entry.get(word) is True:
            return word
    return "candidate" if entry else None
