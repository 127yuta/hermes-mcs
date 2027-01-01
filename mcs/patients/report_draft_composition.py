"""確定記録から医師・ケアマネ向け初稿を再構成する契約（#2067）。

患者背景・処方差・他職種の報告・訪問所見を対象訪問に固定し、欄に採用済みの事実と許可された
処方だけで初稿を提示する。不足・除外理由は本文と分離する。医師には処方経過と確認事項、
ケアマネには生活・支援の要点。生成候補は原典と日付・数値・否定・主語を照合し、検証不能なら
定型文または空欄にする。作成・確定・提供を別操作に保つ。report=done は存在する文書の確定
状態で、全宛先提供とは別。
"""
from __future__ import annotations

# 宛先別の構成。医師とケアマネで出す内容を分ける。
RECIPIENT_SECTIONS = {"physician": ("prescription_course", "confirmation_items"),
                      "care_manager": ("living_points", "support_points")}

# 操作の段階。作成・確定・提供は別。
STAGES = ("draft", "confirmed", "provided")


def fix_visit(facts, visit_id):
    """対象訪問に固定する。ほかの訪問の事実は混ぜない。"""
    return [f for f in (facts or ()) if isinstance(f, dict) and f.get("visit_id") == visit_id]


def admissible_facts(facts):
    """採用済みの事実と許可された処方だけ。未採用・不許可は除外し理由を分離する。"""
    adopted, excluded = [], []
    for fact in facts or ():
        if fact.get("adopted") is True and fact.get("permitted") is not False:
            adopted.append(fact)
        else:
            reason = "not_adopted" if fact.get("adopted") is not True else "not_permitted"
            excluded.append({"id": fact.get("id"), "reason": reason})
    return {"adopted": adopted, "excluded": excluded}  # 除外理由は本文と分離


def draft_for(recipient, facts):
    """宛先別の初稿。医師は処方経過と確認事項、ケアマネは生活と支援の要点。"""
    sections = RECIPIENT_SECTIONS.get(recipient)
    if sections is None:
        return None
    usable = admissible_facts(facts)
    body = {section: [f for f in usable["adopted"] if f.get("section") == section]
            for section in sections}
    return {"recipient": recipient, "body": body, "excluded": usable["excluded"]}


def verify_against_source(candidate, source):
    """生成候補を原典と照合する。日付・数値・否定・主語の違いは検証不能。

    検証不能なら定型文または空欄にし、照合の取れない生成文は出さない。"""
    if not isinstance(candidate, dict) or not isinstance(source, dict):
        return {"usable": False, "fallback": "empty"}
    for key in ("date", "quantity", "negation", "subject"):
        if key in candidate and candidate.get(key) != source.get(key):
            return {"usable": False, "fallback": "template"}
    return {"usable": True, "fallback": None}


def stage_transitions():
    """作成・確定・提供を別操作に保つ。作成だけで確定・提供しない。"""
    return {"draft": ["confirmed"], "confirmed": ["provided"], "provided": []}


def report_done_is_not_full_provision():
    """report=done は存在する文書の確定状態で、全宛先提供とは別の明示。"""
    return True


def missing_is_separate_from_body():
    """不足・除外理由は本文と分離する明示。"""
    return True
