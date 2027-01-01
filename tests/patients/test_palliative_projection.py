"""#2072 緩和ケアの投影の検証。合成の記録だけを使う。"""
import palliative_projection as pp


def use(at, evidence=None, speaker="nurse"):
    return {"track": "rescue_use", "at": at, "speaker": speaker, "value": "使用",
            "evidence": evidence}


def test_same_time_axis_ordering_and_speakers_kept():
    entries = [
        {"track": "patient_wish", "at": 2.0, "speaker": "patient", "value": "自宅で"},
        {"track": "pain_scale", "at": 1.0, "speaker": "nurse", "value": 5},
        {"track": "family_wish", "at": 3.0, "speaker": "family", "value": "負担"},
    ]
    out = pp.project(entries)
    assert [e["track"] for e in out] == ["pain_scale", "patient_wish", "family_wish"]
    assert out[1]["speaker"] == "patient" and out[2]["speaker"] == "family"  # 引用元別


def test_same_use_reported_via_mcs_and_memo_counts_once():
    entries = [use(1.0, evidence="ev-1", speaker="family"), use(1.5, evidence="ev-1", speaker="nurse")]
    out = pp.use_count(entries)
    assert out["confirmed"] == 1 and out["unidentified_reports"] == 0  # 二重計上0


def test_unidentified_reports_are_never_summed():
    entries = [use(1.0), use(2.0)]  # 根拠なしの別々の報告
    out = pp.use_count(entries)
    assert out["confirmed"] == 0 and out["unidentified_reports"] == 2  # 機械的な合算0


def test_unused_and_unrecorded_are_distinct():
    assert pp.unused_vs_unrecorded({"used": False, "confirmed": True}) == "unused"
    assert pp.unused_vs_unrecorded({}) == "unrecorded"
    assert pp.unused_vs_unrecorded({"used": False}) == "unrecorded"  # 確認なしは未記録


def test_unevaluated_stays_unevaluated_and_pending_remains():
    assert pp.unevaluated_is_never_improved(None) is None  # 評価なしを改善にしない
    entries = [use(1.0, evidence="ev-1"), use(2.0, evidence="ev-2"),
               {"track": "response_before_after", "at": 1.5, "use_evidence": "ev-1"}]
    pending = pp.reevaluation_pending(entries)
    assert len(pending) == 1 and pending[0]["evidence"] == "ev-2"  # 再評価未実施は残る


def test_family_wish_never_overwrites_and_no_efficacy_claims():
    assert pp.overwrite_patient_wish({"value": "家族の希望"}) is False
    assert pp.no_efficacy_or_dose_suggestion() is True
