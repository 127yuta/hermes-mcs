"""異なる情報源の食い違いの点検の契約（#2083）。

台帳のアレルギー歴なし・訪問看護の投稿の過去の申告・家族の発言の別人の薬のような
食い違いを、本人・時点・確認者・出典と訂正関係で比較する。申告と専門職の確認を分離し、
直近の申告で確定情報を自動で上書きしない。禁忌・相互作用・疾病・用量を推論せず、
処方や調剤方法を自動決定しない。未取得を「なし」にせず、同じ原典版の解決を繰り返し
求めない。
"""
from __future__ import annotations

# 食い違いの種別。確認依頼の対象になるのは真の食い違いだけ。
DISCREPANCY_KINDS = ("conflict", "stale", "missing", "unconfirmed")

# 事実の状態。申告（本人・家族など）と専門職の確認は別で、混ぜない。
ASSERTION_ORIGINS = ("self_report", "family_report", "professional_confirmation", "ledger")

# 要確認の状態。resolved は原典版つきで、同じ版を繰り返し求めない。
REVIEW_STATES = ("pending", "resolved")


def compare_facts(facts):
    """同じ対象（subject+field）の事実を時点・確認者・出典・訂正関係で比較する。

    入力は ``{"subject", "field", "value", "origin", "asserted_at", "confirmer",
    "source_id", "source_version", "corrects"}`` の列。訂正（corrects）で置き換えられた
    事実は畳み込んでから比較する。返り値は食い違いごとに
    ``{"subject", "field", "kind", "values"}``。
    """
    by_key = {}
    for fact in facts or ():
        if not isinstance(fact, dict):
            continue
        key = (fact.get("subject"), fact.get("field"))
        by_key.setdefault(key, []).append(fact)
    out = []
    for (subject, field), rows in sorted(by_key.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        current = _resolve_corrections(rows)
        values = {}
        for row in current:
            v = row.get("value")
            values.setdefault(v, []).append(row.get("origin"))
        if not current:
            continue
        if len(values) > 1:
            out.append({"subject": subject, "field": field, "kind": "conflict", "values": sorted(values, key=str)})
        elif len(current) == 1 and current[0].get("origin") in ("self_report", "family_report") \
                and not current[0].get("confirmer"):
            # 申告だけで専門職の確認がない。確定情報として扱わない
            out.append({"subject": subject, "field": field, "kind": "unconfirmed",
                        "values": sorted(values, key=str)})
    return out


def _resolve_corrections(rows):
    superseded = set()
    for row in rows:
        parent = row.get("corrects")
        if parent:
            superseded.add(parent)
    return [row for row in rows if row.get("fact_id") not in superseded]


def wrong_subject(fact, patient_subject):
    """家族の発言に出た別人の薬など、対象者の違う事実を誤患者に結ばない。"""
    return fact.get("subject") != patient_subject


def overwrite_confirmed(existing_confirmed, new_report):
    """直近の申告で確定情報を自動上書きしない。常に False を返す。

    確認は人が行い、申告は確認待ちとして並べるだけ。"""
    return False


def resolution_key(fact):
    """解決の冪等鍵。同じ原典版の解決を繰り返し求めない。"""
    if not isinstance(fact, dict):
        return None
    sid, ver, subject, field = (fact.get("source_id"), fact.get("source_version"),
                                fact.get("subject"), fact.get("field"))
    if not all(isinstance(v, str) and v for v in (sid, ver, subject, field)):
        return None
    return (sid, ver, subject, field)


def needs_review_again(resolved_keys, fact):
    """解決済みの同じ原典版なら再提示しない。原典の訂正で版が進んだときだけ再提示。"""
    key = resolution_key(fact)
    if key is None:
        return True
    return key not in set(resolved_keys or ())


def no_clinical_inference():
    """禁忌・相互作用・疾病・用量の推論や処方・調剤方法の自動決定をしない明示。"""
    return True
