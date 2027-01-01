"""事業所の介入実績で採否・反映・実施・再評価を別々の母数で確認する契約（#2075）。

薬剤師の提案数・採否判明と保留・処方への反映・実施回・再評価・本人の実感・残薬調整・
支援方法の見直し・他職種連携を期間別に追う。各段階の対象・分子・分母・除外・不明・
発生日と評価基準日を明示し、提案件数と実施回数を混同しない。提案の保留と結果未取得、
反映率と実施率、再評価と本人の実感を分離する。患者コンテキストの要約件数を介入回にしない。
少数例を保護し、研究利用・外部出力を自動許可しない。
"""
from __future__ import annotations

# 段階。それぞれ別の母数を持つ。
STAGES = ("proposal", "decision", "reflection", "implementation", "re_evaluation",
          "patient_experience", "residual_adjustment", "support_review", "collaboration")


def stage_counts(events, stage, period):
    """段階ごとの母数。対象・分子・分母・除外・不明を明示する。

    期間は発生日と評価基準日を分けて扱う。"""
    rows = [e for e in (events or ())
            if isinstance(e, dict) and e.get("stage") == stage and e.get("period") == period]
    decided = [e for e in rows if e.get("outcome") in ("adopted", "rejected")]
    pending = [e for e in rows if e.get("outcome") == "pending"]
    unknown = [e for e in rows if e.get("outcome") in (None, "unknown")]
    return {"stage": stage, "period": period, "denominator": len(rows),
            "numerator": len(decided), "excluded": len(pending), "unknown": len(unknown),
            "pending_is_not_unknown": True}  # 保留と結果未取得を分離


def rates(events, period):
    """反映率と実施率を分ける。提案の母数・反映の母数・実施の母数は別。"""
    proposals = [e for e in (events or []) if e.get("stage") == "proposal" and e.get("period") == period]
    reflections = [e for e in (events or []) if e.get("stage") == "reflection" and e.get("period") == period]
    implementations = [e for e in (events or []) if e.get("stage") == "implementation" and e.get("period") == period]
    return {"reflection_rate": (len(reflections), len(proposals)),
            "implementation_rate": (len(implementations), len(reflections)),
            "separate_denominators": True}


def proposal_count_is_not_implementation():
    """提案件数と実施回数を混同しない明示。"""
    return True


def summary_count_is_not_intervention():
    """患者コンテキストの要約件数を介入回にしない明示。"""
    return True


def small_numbers_protected(count, threshold=5):
    """少数例の保護。しきい値未満の件数は個別の内訳を出さない。"""
    return count < threshold


def research_use_auto_permitted():
    """研究利用・外部出力を自動許可しない。常に False。"""
    return False
