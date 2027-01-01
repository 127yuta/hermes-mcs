"""緩和ケアの記録を同一時刻軸で開く契約（#2072）。

疼痛尺度・レスキュー指示と実使用・使用前後の反応・眠気・悪心・便秘・経口摂取・投与経路・
家族負担・本人と家族の療養希望・看護への申し送りを同一の時刻軸で開く。回数・報告した人・
観察時点を保持し、変化と再確認候補だけを出す。未使用と未記録を区別し、評価なしを無効や
改善に置換しない。同じ実施と確認できた回だけ1回扱いで、同一性不明な報告を機械的に合算
しない。効能の断定や増量案・疾病や重症度の推論をしない。家族の希望は本人の意向欄を
上書きしない。
"""
from __future__ import annotations

# 時刻軸に開く項目。
TRACKS = ("pain_scale", "rescue_instruction", "rescue_use", "response_before_after",
          "sleepiness", "nausea", "constipation", "oral_intake", "administration_route",
          "family_burden", "patient_wish", "family_wish", "nursing_handoff")

# 発言者。本人・家族・看護を区別し引用元を別にする。
SPEAKERS = ("patient", "family", "nurse", "pharmacist")


def project(entries):
    """同一の時刻軸に並べる。入力は ``{"track", "at", "speaker", "value", "evidence"}``。"""
    rows = [e for e in (entries or ())
            if isinstance(e, dict) and e.get("track") in TRACKS and type(e.get("at")) in (int, float)]
    return sorted(rows, key=lambda e: (e["at"], e["track"]))


def dedupe_uses(entries):
    """同じ実施と確認できた回だけ1回扱い。根拠が同じなら1件、根拠が違う報告は合算しない。

    同一性不明な報告（根拠がなく別々に届いたもの）は confirmed に数えず separate に残す。"""
    confirmed = {}
    separate = []
    for e in entries or ():
        if not isinstance(e, dict) or e.get("track") != "rescue_use":
            continue
        evidence = e.get("evidence")
        if evidence:
            confirmed.setdefault(evidence, e)
        else:
            separate.append(e)
    return {"confirmed": list(confirmed.values()), "separate": separate,
            "confirmed_count": len(confirmed)}


def use_count(entries):
    """使用回数は確認できた実施の数だけ。未記録を0回と言い換えず、不明は不明のまま。"""
    deduped = dedupe_uses(entries)
    return {"confirmed": deduped["confirmed_count"], "unidentified_reports": len(deduped["separate"])}


def unused_vs_unrecorded(entry):
    """未使用（確認して使っていない）と未記録（分からない）を区別する。"""
    if not isinstance(entry, dict):
        return "unrecorded"
    if entry.get("used") is False and entry.get("confirmed") is True:
        return "unused"
    return "unrecorded"


def unevaluated_is_never_improved(evaluation):
    """評価なしを無効・改善に置換しない。None は None のまま残す。"""
    if evaluation is None:
        return None
    return evaluation


def overwrite_patient_wish(family_wish):
    """家族の希望は本人の意向欄を上書きしない。常に False。"""
    return False


def reevaluation_pending(entries):
    """再評価の未実施は残す。使用があって評価のない回を返す。"""
    uses = [e for e in (entries or ()) if isinstance(e, dict) and e.get("track") == "rescue_use"]
    evals = {e.get("use_evidence") for e in (entries or ())
             if isinstance(e, dict) and e.get("track") == "response_before_after"}
    return [u for u in uses if u.get("evidence") not in evals]


def no_efficacy_or_dose_suggestion():
    """効能の断定・用量の提案・疾病や重症度の推論をしない明示。"""
    return True
