"""#2056 普段の状態からの変化の比較の検証。合成の観測だけを使う。"""
import baseline_comparison as bc


def obs(value, at, *, unit="meals", evidence=None, occurred=None, recorded=None):
    return {"value": value, "unit": unit, "at": at, "evidence": evidence or f"e{at}",
            "occurred_at": occurred, "recorded_at": recorded}


def test_changed_unchanged_and_incomparable_are_separate_verdicts():
    base = [obs(1.0, 1), obs(1.0, 2), obs(1.0, 3)]
    assert bc.compare_series(base, [obs(1.0, 10)])["verdict"] == "unchanged"
    out = bc.compare_series(base, [obs(0.3, 10)])
    assert out["verdict"] == "changed" and out["kind"] == "short_term"
    assert bc.compare_series([], [obs(1.0, 10)])["reason"] == "no_baseline"
    assert bc.compare_series([obs(1.0, 1)], [obs(1.0, 10)])["reason"] == "baseline_too_sparse"
    assert bc.compare_series(base, [])["reason"] == "no_observation"


def test_unobserved_is_never_unchanged_or_improved():
    # 現在の観測がないことを「変化なし」にしない
    base = [obs(1.0, 1), obs(1.0, 2)]
    out = bc.compare_series(base, [])
    assert out["verdict"] == "incomparable" and out["reason"] == "no_observation"


def test_explicit_zero_is_an_observation():
    base = [obs(1.0, 1), obs(1.0, 2)]
    out = bc.compare_series(base, [obs(0, 10)])
    assert out["verdict"] == "changed"  # 明示ゼロは観測で、欠測ではない


def test_same_observation_cited_by_three_speakers_counts_once():
    base = [obs(1.0, 1), obs(1.0, 2)]
    shared = "evidence-x"
    citations = [obs(0.5, 10, evidence=shared), obs(0.5, 10, evidence=shared), obs(0.5, 11, evidence="other")]
    deduped = bc.dedupe_observations(citations)
    assert len(deduped) == 2  # 本人・看護師・転載の重複は1件


def test_late_arriving_old_records_create_no_apparent_change():
    base = [obs(1.0, 1), obs(1.0, 2)]
    # 発生は基準区間だが把握が遅れた記録は、現在の変化の根拠にしない
    late = [obs(0.2, 10, occurred=1.5, recorded=1.5 + 90000)]
    out = bc.compare_series(base, late)
    assert out["verdict"] == "incomparable" and out["reason"] == "no_observation"


def test_unit_mismatch_is_incomparable():
    base = [obs(1.0, 1), obs(1.0, 2)]
    now = [obs(500.0, 10, unit="grams")]
    assert bc.compare_series(base, now)["reason"] == "unit_mismatch"
    assert bc.compare_series(base, now, unit="meals")["reason"] == "unit_mismatch"


def test_sustained_trend_is_separate_from_short_term_change():
    base = [obs(1.0, 1), obs(1.0, 2)]
    sustained = [obs(0.4, 10), obs(0.3, 11), obs(0.2, 12)]
    out = bc.compare_series(base, sustained)
    assert out["verdict"] == "changed" and out["kind"] == "sustained"
    mixed = [obs(0.4, 10), obs(1.2, 11), obs(0.2, 12)]  # 一貫しない
    assert bc.compare_series(base, mixed)["kind"] == "short_term"


def test_inquiry_count_alone_is_not_deterioration():
    assert bc.inquiry_frequency_is_not_deterioration() is True
