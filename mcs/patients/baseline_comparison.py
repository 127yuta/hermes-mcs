"""患者ごとの普段の状態からの変化を、観測不足や矛盾と分けて判定する契約（#2056）。

食事・眠気・活動・排泄・服薬・管理者・レスキュー使用・相談頻度の変化を、同一の単位・
観察条件・区間で比較する。未観察を「変化なし」や改善にせず、比較に足りない基準は
比較不能とする。同じ観察を本人・看護師・転載が重ねて述べても1件と数え、古い記録の
後着で見かけの変化を出さない。問い合わせ件数の増加だけを病状の悪化と扱わず、
未承認の臨床閾値や疾患リスク点数を導入しない。診断・兆候の自動検出・順位付けはしない。
"""
from __future__ import annotations

# 比較の判定。変化あり・普段と同じ・比較不可の3つで、比較不可は理由を持つ。
VERDICTS = ("changed", "unchanged", "incomparable")

INCOMPARABLE_REASONS = ("no_baseline", "no_observation", "unit_mismatch", "interval_too_short",
                        "baseline_too_sparse")

# 変化の性質。短期の変化と継続した傾向を分ける。
CHANGE_KINDS = ("short_term", "sustained")


def dedupe_observations(observations):
    """同じ観察を複数の話者が述べた重複を1件にする。根拠（evidence）が同じものは同一の観察。

    話者が違っても根拠が同じなら別の観察にしない。独立した観察（根拠が違う）は残す。
    """
    seen = {}
    for obs in observations or ():
        if not isinstance(obs, dict):
            continue
        key = obs.get("evidence") or id(obs)
        if key not in seen:
            seen[key] = obs
    return list(seen.values())


def _valid(obs):
    """比較に使える観測か。明示のゼロは観測で、未観測（value なし）は観測ではない。"""
    return isinstance(obs, dict) and "value" in obs and isinstance(obs.get("unit"), str) \
        and type(obs.get("at")) in (int, float)


def compare_series(baseline, current, *, unit=None, min_baseline=2, trend_count=3):
    """基準区間と現在区間の観測を比較する。入力は ``{"value", "unit", "at", "evidence",
    "occurred_at", "recorded_at"}`` の列で、欠測は入力に含めず欠測として扱わない。

    - 単位が合わなければ比較不可（unit_mismatch）
    - 基準の観測が足りなければ比較不可（no_baseline / baseline_too_sparse）
    - 現在の観測がなければ比較不可（no_observation）。「変化なし」にはしない
    - 後着（発生から把握まで1日超）の過去記録は現在の変化の根拠にしない
    返り値: ``{"verdict", "reason", "kind", "baseline_count", "current_count",
    "baseline_mean", "current_mean"}``。kind は changed のときだけ。
    """
    base = dedupe_observations([obs for obs in baseline or () if _valid(obs)])
    now = dedupe_observations([obs for obs in current or () if _valid(obs)])
    if unit is not None:
        if any(obs["unit"] != unit for obs in base + now):
            return {"verdict": "incomparable", "reason": "unit_mismatch", "kind": None,
                    "baseline_count": len(base), "current_count": len(now),
                    "baseline_mean": None, "current_mean": None}
    elif base and now and base[0]["unit"] != now[0]["unit"]:
        return {"verdict": "incomparable", "reason": "unit_mismatch", "kind": None,
                "baseline_count": len(base), "current_count": len(now), "baseline_mean": None,
                "current_mean": None}
    if not base:
        return {"verdict": "incomparable", "reason": "no_baseline", "kind": None,
                "baseline_count": 0, "current_count": len(now), "baseline_mean": None, "current_mean": None}
    if len(base) < min_baseline:
        return {"verdict": "incomparable", "reason": "baseline_too_sparse", "kind": None,
                "baseline_count": len(base), "current_count": len(now), "baseline_mean": None,
                "current_mean": None}
    # 後着の過去記録を現在の観測から外す: 発生は基準区間で把握だけが遅れたものは変化の根拠にしない。
    fresh = [obs for obs in now
             if not (type(obs.get("occurred_at")) in (int, float) and type(obs.get("recorded_at")) in (int, float)
                     and obs["recorded_at"] - obs["occurred_at"] > 86400)]
    if not fresh:
        return {"verdict": "incomparable", "reason": "no_observation", "kind": None,
                "baseline_count": len(base), "current_count": 0, "baseline_mean": None, "current_mean": None}
    baseline_mean = sum(obs["value"] for obs in base) / len(base)
    current_mean = sum(obs["value"] for obs in fresh) / len(fresh)
    out = {"baseline_count": len(base), "current_count": len(fresh),
           "baseline_mean": baseline_mean, "current_mean": current_mean}
    if current_mean == baseline_mean:
        return {**out, "verdict": "unchanged", "reason": None, "kind": None}
    kind = "sustained" if len(fresh) >= trend_count and all(
        (obs["value"] - baseline_mean) * (current_mean - baseline_mean) > 0 for obs in fresh) else "short_term"
    return {**out, "verdict": "changed", "reason": None, "kind": kind}


def inquiry_frequency_is_not_deterioration():
    """問い合わせ件数の増加だけを病状の悪化と扱わないことの明示（契約の目印）。

    この層は悪化・改善の臨床判断を返さない。変化の有無とその性質だけを返す。"""
    return True
