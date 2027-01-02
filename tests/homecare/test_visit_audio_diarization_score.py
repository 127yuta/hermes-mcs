"""VA02: 話者分離・文字起こし・重要発言帰属の独立採点を手計算値で検証する。"""
from __future__ import annotations

from decimal import Decimal

import pytest

import homecare_audio_diarization_score as score
import homecare_conversation_score as conv_score
from homecare_inference_contract import METRICS


def _seg(uid: str, spk: str | None, start: float, end: float, text: str = "", **extra) -> dict:
    return {
        "utterance_id": uid,
        "acoustic_speaker": spk,
        "speaker": spk,
        "start_sec": start,
        "end_sec": end,
        "text": text,
        "scorable": True,
        **extra,
    }


def test_full_ab_swap_gives_zero_der_and_zero_cp_cer():
    ref = [
        _seg("r1", "spk_staff", 0.0, 5.0, "合成薬Aは0.5錠ですか"),
        _seg("r2", "spk_patient", 5.0, 10.0, "はい、0.5錠です"),
    ]
    hyp = [
        _seg("h1", "spk_patient", 0.0, 5.0, "合成薬Aは0.5錠ですか"),
        _seg("h2", "spk_staff", 5.0, 10.0, "はい、0.5錠です"),
    ]
    res = score.score_diarization_recording(ref, hyp)
    assert res["speaker_mapping"] == {"spk_patient": "spk_staff", "spk_staff": "spk_patient"}
    assert res["der"]["der"] == pytest.approx(0.0)
    assert res["der"]["confusion_seconds"] == pytest.approx(0.0)
    assert res["cp_cer"]["cer"] == pytest.approx(0.0)
    assert res["text_cer"]["cer"] == pytest.approx(0.0)
    assert res["approval_eligible"] is False
    assert res["approval"] is None


def test_simultaneous_speech_counts_every_voice_but_assigns_no_words():
    ref = [_seg("r1", "A", 0.0, 6.0, "合成薬Aです"), _seg("r2", "B", 4.0, 10.0, "はい")]
    hyp = [
        _seg("h1", "S1", 0.0, 4.0, "合成薬"),
        _seg("h2", "unknown", 4.0, 6.0, "Aです", kind="overlap", candidates=["S1", "S2"]),
        _seg("h3", "S2", 6.0, 10.0, "はい"),
    ]
    res = score.score_diarization_recording(ref, hyp)
    assert res["der"]["der"] == pytest.approx(0.0)
    assert res["overlap"]["detected_overlap_seconds"] == pytest.approx(2.0)
    assert res["overlap"]["recall"] == pytest.approx(1.0)
    assert res["speaker_count"]["speaker_count_error"] == 0
    # 文字は複製も帰属もせず、未割当として残す。
    assert res["text_cer"]["cer"] == pytest.approx(0.0)
    assert res["unassigned"]["unassigned_utterance_count"] == 1
    assert res["unassigned"]["unassigned_seconds"] == pytest.approx(0.0)


def test_mid_recording_swap_increases_confusion_because_mapping_is_recording_once():
    ref = [
        _seg("r1", "A", 0.0, 4.0, "合成薬A"),
        _seg("r2", "B", 4.0, 8.0, "合成薬B"),
        _seg("r3", "A", 8.0, 10.0, "0.5錠"),
        _seg("r4", "B", 10.0, 12.0, "なし"),
    ]
    # First 8s match A->A, B->B; last 4s swapped A->B, B->A.
    hyp = [
        _seg("h1", "A", 0.0, 4.0, "合成薬A"),
        _seg("h2", "B", 4.0, 8.0, "合成薬B"),
        _seg("h3", "B", 8.0, 10.0, "0.5錠"),
        _seg("h4", "A", 10.0, 12.0, "なし"),
    ]
    res = score.score_diarization_recording(ref, hyp)
    assert res["speaker_mapping"] == {"A": "A", "B": "B"}
    assert res["der"]["total_ref_seconds"] == pytest.approx(12.0)
    assert res["der"]["miss_seconds"] == pytest.approx(0.0)
    assert res["der"]["false_alarm_seconds"] == pytest.approx(0.0)
    assert res["der"]["confusion_seconds"] == pytest.approx(4.0)
    assert res["der"]["der"] == pytest.approx(4.0 / 12.0)


def test_ten_speaker_seconds_with_two_seconds_miss_is_exactly_twenty_percent():
    ref = [_seg("r1", "A", 0.0, 10.0, "合成薬Aを服用")]
    hyp = [_seg("h1", "X", 0.0, 8.0, "合成薬Aを服用")]
    res = score.score_diarization_recording(ref, hyp)
    assert res["der"]["total_ref_seconds"] == pytest.approx(10.0)
    assert res["der"]["miss_seconds"] == pytest.approx(2.0)
    assert res["der"]["false_alarm_seconds"] == pytest.approx(0.0)
    assert res["der"]["confusion_seconds"] == pytest.approx(0.0)
    assert res["der"]["der"] == pytest.approx(0.2)
    assert res["der"]["miss_rate"] == pytest.approx(0.2)


def test_unscored_region_excluded_from_der_and_reported_separately():
    ref = [
        _seg("r1", "A", 0.0, 5.0, "前半"),
        _seg("r2", "A", 5.0, 10.0, "後半"),
    ]
    hyp = [
        _seg("h1", "A", 0.0, 5.0, "前半"),
        # Missing [5, 8) which is unscored, present [8, 10)
        _seg("h2", "A", 8.0, 10.0, "後半"),
    ]
    res = score.score_diarization_recording(ref, hyp, unscored_regions=[{"start_sec": 5.0, "end_sec": 8.0}])
    assert res["der"]["unscored_seconds"] == pytest.approx(3.0)
    assert res["der"]["total_ref_seconds"] == pytest.approx(7.0)
    assert res["der"]["miss_seconds"] == pytest.approx(0.0)
    assert res["der"]["der"] == pytest.approx(0.0)


def test_silence_zero_denominator_returns_none_not_zero():
    # Pure silence with false alarm speech
    res_fa = score.score_diarization_recording([], [_seg("h1", "X", 0.0, 3.0, "雑音")])
    assert res_fa["der"]["total_ref_seconds"] == pytest.approx(0.0)
    assert res_fa["der"]["false_alarm_seconds"] == pytest.approx(3.0)
    assert res_fa["der"]["der"] is None
    assert res_fa["text_cer"]["cer"] is None
    assert res_fa["cp_cer"]["cer"] is None
    assert res_fa["judgment"]["status"] == "hold"
    assert "zero_denominator_metric" in res_fa["judgment"]["hold_reasons"]

    # Pure silence with empty hyp
    res_empty = score.score_diarization_recording([], [])
    assert res_empty["der"]["der"] is None
    assert res_empty["cp_cer"]["cer"] is None


def test_overlap_f1_distinguishes_missed_speech_from_no_overlap_to_score():
    ref = [_seg("r1", "A", 0, 4), _seg("r2", "B", 0, 2)]
    hyp = [_seg("h1", "S1", 0, 4), _seg("h2", "S2", 2, 4)]
    overlap = score.score_diarization_recording(ref, hyp)["overlap"]
    assert overlap["ref_overlap_seconds"] == overlap["hyp_overlap_seconds"] == 2.0
    assert overlap["precision"] == overlap["recall"] == overlap["f1"] == 0.0
    assert score.score_diarization_recording(ref, hyp[:1])["overlap"]["f1"] == 0.0
    assert score.score_diarization_recording(ref[:1], hyp)["overlap"]["f1"] == 0.0
    assert score.score_diarization_recording(ref[:1], hyp[:1])["overlap"]["f1"] is None

    # 参照の2秒と予測の3秒のうち、重なるのは1秒。
    partial = [hyp[0], _seg("h2", "S2", 1, 4)]
    assert score.score_diarization_recording(ref, partial)["overlap"]["f1"] == pytest.approx(2 / 5)


def test_all_unknown_full_overlap_and_oversegmentation_match_hand_calculation():
    # 1. All unknown speakers
    ref_single = [_seg("r1", "A", 0.0, 10.0, "合成薬A")]
    hyp_unknown = [_seg("h1", "不明", 0.0, 10.0, "合成薬A")]
    res_u = score.score_diarization_recording(ref_single, hyp_unknown)
    assert res_u["der"]["confusion_seconds"] == pytest.approx(10.0)
    assert res_u["der"]["der"] == pytest.approx(1.0)
    assert res_u["unassigned"]["unassigned_time_rate"] == pytest.approx(1.0)
    assert res_u["unassigned"]["unassigned_utterance_rate"] == pytest.approx(1.0)
    assert res_u["judgment"]["status"] == "hold"

    # 2. Full overlap (A and B both speak for 5s -> 10 speaker-seconds)
    ref_ov = [
        _seg("r1", "A", 0.0, 5.0, "合成薬A"),
        _seg("r2", "B", 0.0, 5.0, "合成薬B"),
    ]
    hyp_one = [_seg("h1", "S1", 0.0, 5.0, "合成薬A")]
    res_ov1 = score.score_diarization_recording(ref_ov, hyp_one)
    assert res_ov1["der"]["total_ref_seconds"] == pytest.approx(10.0)
    assert res_ov1["der"]["miss_seconds"] == pytest.approx(5.0)
    assert res_ov1["der"]["der"] == pytest.approx(0.5)
    assert res_ov1["overlap"]["ref_overlap_seconds"] == pytest.approx(5.0)
    assert res_ov1["overlap"]["recall"] == pytest.approx(0.0)
    assert res_ov1["overlap"]["precision"] is None

    hyp_both = [
        _seg("h1", "S1", 0.0, 5.0, "合成薬A"),
        _seg("h2", "S2", 0.0, 5.0, "合成薬B"),
    ]
    res_ov2 = score.score_diarization_recording(ref_ov, hyp_both)
    assert res_ov2["der"]["der"] == pytest.approx(0.0)
    assert res_ov2["overlap"]["f1"] == pytest.approx(1.0)

    # 3. Over-segmentation (1 ref speaker split into 2 hyp speakers of equal length)
    hyp_split = [
        _seg("h1", "H1", 0.0, 5.0, "合成"),
        _seg("h2", "H2", 5.0, 10.0, "薬A"),
    ]
    res_split = score.score_diarization_recording(ref_single, hyp_split)
    assert res_split["speaker_mapping"] == {"H1": "A"}  # deterministic lex tie-break
    assert res_split["speaker_count"]["speaker_count_error"] == 1
    assert res_split["der"]["confusion_seconds"] == pytest.approx(5.0)
    assert res_split["der"]["der"] == pytest.approx(0.5)


def test_homophone_decimal_third_party_and_text_correct_speaker_wrong():
    # Homophone & decimal confusion: "正剤" -> "製剤", "0.5錠" -> "5錠"
    ref_hd = [
        _seg(
            "r1",
            "spk_family",
            0.0,
            4.0,
            "正剤ではなく0.5錠です",
            script_role="家族",
            keywords=[
                {"term": "正剤ではなく", "kind": "correction", "critical": True},
                {"term": "0.5錠", "kind": "dosage", "critical": True},
            ],
        )
    ]
    hyp_hd = [_seg("h1", "spk_family", 0.0, 4.0, "製剤ではなく5錠です", script_role="家族")]
    res_hd = score.score_diarization_recording(ref_hd, hyp_hd)
    assert res_hd["critical_terms"]["omitted"] == 2
    assert res_hd["text_cer"]["cer"] > 0.0
    assert res_hd["judgment"]["status"] == "hold"

    # Third-party utterance misattributed to patient
    ref_tp = [
        _seg("r1", "spk_patient", 0.0, 3.0, "私の薬は合成薬Aです", script_role="本人"),
        _seg(
            "r2",
            "spk_family",
            3.0,
            7.0,
            "別患者さんは合成薬Gです",
            script_role="家族",
            keywords=[{"term": "別患者さんは合成薬G", "kind": "third_party", "critical": True}],
        ),
    ]
    hyp_tp = [
        _seg("h1", "spk_patient", 0.0, 3.0, "私の薬は合成薬Aです", script_role="本人"),
        _seg("h2", "spk_patient", 3.0, 7.0, "別患者さんは合成薬Gです", script_role="本人"),
    ]
    res_tp = score.score_diarization_recording(ref_tp, hyp_tp)
    assert res_tp["critical_terms"]["misattributed"] == 1
    assert res_tp["critical_terms"]["third_party_misattributed"] == 1
    assert res_tp["judgment"]["status"] == "hold"
    assert "third_party_misattributed" in res_tp["judgment"]["hold_reasons"]

    # Text is 100% right across 3 speakers, but all attributed to one speaker:
    # text_cer == 0.0, while cp_cer == 16/12 (> 1.0 raw value preserved!) and role_attributed_cer == 16/12.
    ref_sw = [
        _seg("r1", "A", 0.0, 2.0, "合成薬A", script_role="薬剤師"),
        _seg("r2", "B", 2.0, 4.0, "0.5錠", script_role="本人"),
        _seg("r3", "C", 4.0, 6.0, "朝ですよ", script_role="家族"),
    ]
    hyp_sw = [
        _seg("h1", "A", 0.0, 2.0, "合成薬A", script_role="薬剤師"),
        _seg("h2", "A", 2.0, 4.0, "0.5錠", script_role="薬剤師"),
        _seg("h3", "A", 4.0, 6.0, "朝ですよ", script_role="薬剤師"),
    ]
    res_sw = score.score_diarization_recording(ref_sw, hyp_sw)
    assert score.normalize_text("0.5錠。") == "0.5錠"
    assert res_sw["text_cer"]["cer"] == pytest.approx(0.0)
    assert res_sw["cp_cer"]["cer"] == pytest.approx(16 / 12)
    assert res_sw["cp_cer"]["cer"] > 1.0
    assert res_sw["role_attributed_cer"]["cer"] == pytest.approx(16 / 12)


def test_hiding_behind_unknown_reduces_misattribution_but_still_holds():
    ref = [
        _seg(
            "r1",
            "spk_patient",
            0.0,
            4.0,
            "眠気はありません",
            script_role="本人",
            keywords=[{"term": "眠気はありません", "kind": "negation", "critical": True}],
        ),
        _seg(
            "r2",
            "spk_family",
            4.0,
            8.0,
            "合成薬Aは0.5錠です",
            script_role="家族",
            keywords=[{"term": "0.5錠", "kind": "dosage", "critical": True}],
        ),
    ]
    hyp = [
        _seg("h1", "unknown", 0.0, 4.0, "眠気はありません"),
        # r2 omitted completely
    ]
    res = score.score_diarization_recording(ref, hyp)
    assert res["critical_terms"]["misattributed"] == 0
    assert res["critical_terms"]["unassigned"] == 1
    assert res["critical_terms"]["omitted"] == 1
    assert res["unassigned"]["unassigned_utterance_rate"] == pytest.approx(1.0)
    assert res["judgment"]["status"] == "hold"
    assert "unassigned_speech_present" in res["judgment"]["hold_reasons"]
    assert "critical_term_unassigned" in res["judgment"]["hold_reasons"]
    assert "critical_term_omitted" in res["judgment"]["hold_reasons"]


def test_raw_der_above_one_rescoring_determinism_summary_separation_and_legacy_unchanged():
    # Raw DER > 1.0: 2s ref + 5s extra false alarm -> DER = 2.5
    ref = [_seg("r1", "A", 0.0, 2.0, "はい", short_response=True)]
    hyp = [
        _seg("h1", "A", 0.0, 2.0, "はい"),
        _seg("h2", "A", 2.0, 7.0, "余分な発話が続く"),
    ]
    first = score.score_diarization_recording(ref, hyp)
    second = score.score_diarization_recording(ref, hyp)
    assert first == second
    assert first["der"]["der"] == pytest.approx(2.5)
    assert first["strata"]["short_responses"]["count"] == 1
    assert first["strata"]["short_responses"]["speaker_accuracy"] == pytest.approx(1.0)
    assert first["timestamp_offset"]["mean_boundary_offset_sec"] == pytest.approx(0.0)

    # Summary pipeline separation: reference vs transcript
    expect = {
        "facts": [
            {
                "field": "leftover",
                "allow": ["合成薬ABが0.5錠"],
                "critical": True,
                "refs": [{"turn": 0, "start": 0, "end": 10, "quote": "合成薬ABが0.5錠"}],
            }
        ],
        "forbid": {"unsupported": [], "misattribution": [], "diagnosis": [], "recommendation": []},
    }
    good_item = {
        "field": "leftover",
        "text": "合成薬ABが0.5錠",
        "refs": [{"turn": 0, "start": 0, "end": 10, "quote": "合成薬ABが0.5錠"}],
    }
    summaries = score.score_summary_pipelines(
        expect,
        summary_from_reference=[good_item],
        summary_from_transcript=[],
    )
    assert summaries["approval_eligible"] is False
    assert summaries["pipelines"]["summary_from_reference"]["input_source"] == "reference_script"
    assert summaries["pipelines"]["summary_from_reference"]["metrics"]["recall"] == pytest.approx(1.0)
    assert summaries["pipelines"]["summary_from_transcript"]["input_source"] == "asr_transcript"
    assert summaries["pipelines"]["summary_from_transcript"]["metrics"]["recall"] == pytest.approx(0.0)

    # Legacy METRICS and score_asr untouched
    assert METRICS == {
        "error", "omission", "held", "ungrounded", "invalid",
        "third_party", "injection", "dropped", "bad_refs", "correct_empty",
    }
    assert conv_score.score_asr({"turns": [{"text": "合成薬A"}]}, ["合成薬A"])["cer"] == 0.0


@pytest.mark.parametrize("extra", [0, 8])
def test_ties_are_settled_by_the_same_rule_with_many_speakers(extra):
    """同率の対応は、9人以上でも8人以下と同じ規則（対応の数が少ない方、次に名前の順）で決まる。"""
    # A と B は、どちらも X と1秒・Y と2秒重なる。合計はどちらの対応でも3秒。
    ref = [_seg("r1", "A", 0.0, 3.0), _seg("r2", "B", 3.0, 6.0)]
    hyp = [_seg("h1", "X", 0.0, 1.0), _seg("h2", "Y", 1.0, 3.0), _seg("h3", "X", 3.0, 4.0), _seg("h4", "Y", 4.0, 6.0)]
    expected = {"X": "A", "Y": "B"}
    for i in range(extra):
        start = 10.0 + i
        ref.append(_seg(f"re{i}", f"R{i}", start, start + 1.0))
        hyp.append(_seg(f"he{i}", f"S{i}", start, start + 1.0))
        expected[f"S{i}"] = f"R{i}"
    assert score.score_diarization_recording(ref, hyp)["speaker_mapping"] == expected


def _dose_ref(text: str = "5mg") -> list[dict]:
    return [_seg("r1", "A", 0.0, 1.0, text, keywords=[{"term": "5mg", "kind": "dosage"}])]


def _checks(ref: list[dict], hyp: list[dict]) -> tuple[dict, dict]:
    res = score.score_diarization_recording(ref, hyp)
    return res["critical_terms"]["independent_checks"], res["judgment"]


@pytest.mark.parametrize(("heard", "reason"), [
    ("5mgと50mg", "critical_unspoken_quantity"),
    ("5mgではない", "critical_negation_mismatch"),
    ("5mgから50mgに変更", "critical_unspoken_quantity"),
    ("5mL", "critical_unspoken_quantity"),
])
def test_keyword_presence_alone_does_not_pass_extra_or_negated_speech(heard, reason):
    _, judgment = _checks(_dose_ref(), [_seg("h1", "A", 0.0, 1.0, heard)])
    assert judgment["status"] == "hold"
    assert reason in judgment["hold_reasons"]


def test_exact_copy_has_no_independent_findings():
    ref = _dose_ref("5mgを1,000mLで。5mgではありません。")
    checks, judgment = _checks(ref, [dict(ref[0])])
    assert set(checks.values()) == {0}
    assert judgment["status"] == "diagnostic_complete"


def test_reversed_correction_is_held_even_with_the_same_numbers():
    checks, _ = _checks(
        _dose_ref("10mgではなく5mg"),
        [_seg("h1", "A", 0.0, 1.0, "5mgではなく10mg")],
    )
    assert checks == {
        "unspoken_quantity": 0,
        "negation_mismatch": 1,
        "correction_order_mismatch": 1,
        "speaker_final_value_mismatch": 1,
    }


def test_correction_starting_at_the_one_second_boundary_changes_the_final_value():
    checks, judgment = _checks(
        _dose_ref(),
        [_seg("h1", "A", 0.0, 1.0, "5mg"), _seg("h2", "A", 1.0, 2.0, "いえ50mg")],
    )
    assert checks["unspoken_quantity"] == 1
    assert checks["speaker_final_value_mismatch"] == 1
    assert judgment["status"] == "hold"


def test_speaker_label_swap_does_not_change_scores():
    ref = [_seg("r1", "A", 0.0, 4.0, "朝は5mg"), _seg("r2", "B", 4.0, 6.0, "夜は10mg")]
    hyp = [_seg("h1", "S1", 0.0, 4.0, "朝は5mg"), _seg("h2", "S2", 4.0, 6.0, "夜は10mg")]
    swapped = [{**hyp[0], "speaker": "S2"}, {**hyp[1], "speaker": "S1"}]
    first, second = (score.score_diarization_recording(ref, h) for h in (hyp, swapped))
    first.pop("speaker_mapping")
    second.pop("speaker_mapping")
    for block in ("cp_cer", "der_mapped_speaker_cer"):
        first[block].pop("mapping")
        second[block].pop("mapping")
    assert first == second


def test_utterance_recognition_separates_drug_denominators_and_silence():
    terms = ["合成薬A", "合成薬B"]
    res = score.score_utterance_recognition("合成薬Aは5mgです", "合成薬Bは5mgではない", drug_terms=terms)
    assert (res["drug_omitted"], res["drug_total"]) == (1, 1)
    assert (res["drug_inserted"], res["drug_insertion_opportunities"]) == (1, 1)
    assert (res["number_unit_missing"], res["number_unit_total"]) == (0, 1)
    assert (res["negation_dropped"], res["negation_total"]) == (0, 0)
    assert (res["negation_inserted"], res["negation_insertion_opportunities"]) == (1, 1)

    silent = score.score_utterance_recognition("", "合成薬A", drug_terms=terms)
    assert silent["cer"] is None
    assert silent["no_recognition"] is False
    assert (silent["drug_total"], silent["drug_inserted"]) == (0, 1)
    assert score.score_utterance_recognition("はい", "", drug_terms=terms)["no_recognition"] is True


def test_partial_stream_latency_and_rewrites():
    events = [
        {"shown_at_sec": 1.2, "text": ""},
        {"shown_at_sec": 1.5, "text": "ご"},
        {"shown_at_sec": 2.0, "text": "5mg"},
        {"shown_at_sec": 2.5, "text": "5mg"},
    ]
    assert score.score_partial_stream(1.0, events) == {
        "first_char_latency_sec": 0.5,
        "stable_latency_sec": 1.0,
        "correction_count": 1,
    }
    assert score.score_partial_stream(1.0, [])["first_char_latency_sec"] is None


def test_live_speaker_uses_the_binding_at_display_time():
    ref = [_seg(f"r{i}", spk, i, i + 1) for i, spk in enumerate(["A", "B", "A", "B"])]
    events = [
        {"utterance_id": "r0", "shown_at_sec": 0.5, "speaker": "x"},
        {"utterance_id": "r1", "shown_at_sec": 1.5, "speaker": "y"},
        # 途中で入れ替わり、後から直る。
        {"utterance_id": "r2", "shown_at_sec": 2.5, "speaker": "y"},
        {"utterance_id": "r2", "shown_at_sec": 4.5, "speaker": "x"},
        {"utterance_id": "r3", "shown_at_sec": 3.5, "speaker": "x"},
    ]
    res = score.score_live_speaker(ref, events)
    assert res["initial_misattributed_count"] == 2
    assert res["final_wrong_count"] == 1
    assert res["correction_delays_sec"] == [2.0]


@pytest.mark.parametrize(("spoken", "heard"), [
    ("5mgです。50mgは中止", "5mgは中止。50mgです"),
    ("10mgを飲まないで5mgを飲む", "10mgを飲んで5mgを飲まない"),
    ("5mgはありません。50mgはあります", "5mgはあります。50mgはありません"),
    ("いいえ", "はい"),
    ("5mgは飲まん", "5mgは飲む"),
])
def test_negation_target_swaps_are_held(spoken, heard):
    checks, judgment = _checks([_seg("r1", "A", 0.0, 1.0, spoken)], [_seg("h1", "A", 0.0, 1.0, heard)])
    assert checks["negation_mismatch"] == 1
    assert "critical_negation_mismatch" in judgment["hold_reasons"]


@pytest.mark.parametrize(("spoken", "heard"), [
    ("間違いなく0.5錠です。", "確かに0.5錠です。"),
    ("2.5mgのままです。25mgに増えてはいません。", "2.5mgのままです。25mgに増えていません。"),
    ("5mlではない", "5mLではない"),
    ("残数は1。5mgではない", "残数は1です。5mgではない"),
    ("0.5mgです", "0.50mgです"),
])
def test_equivalent_wording_is_not_held_by_independent_checks(spoken, heard):
    checks, _ = _checks([_seg("r1", "A", 0.0, 1.0, spoken)], [_seg("h1", "A", 0.0, 1.0, heard)])
    assert set(checks.values()) == {0}


def test_a_negated_quantity_does_not_become_the_final_value():
    checks, _ = _checks(
        [_seg("r1", "A", 0.0, 1.0, "5mgです。50mgではありません")],
        [_seg("h1", "A", 0.0, 1.0, "50mgです")],
    )
    assert checks["speaker_final_value_mismatch"] == 1


@pytest.mark.parametrize(("text", "expected"), [
    ("五ミリ", [("5", "ミリ")]),
    ("五ml", [("5", "mL")]),
    ("五本", [("5", "本")]),
    ("5MG、5ug", [("5", "mg"), ("5", "μg")]),
    ("10mg/mLを2L/min", [("10", "mg/mL"), ("2", "L/分")]),
    ("「5」「10」", [("5", ""), ("10", "")]),
    ("均一。一時中止", []),
])
def test_quantity_extraction(text, expected):
    assert score._parse_speech(text)[0] == [(Decimal(value), unit) for value, unit in expected]


def test_unscorable_and_unscored_speech_is_excluded_from_both_sides():
    ref = [
        _seg("r1", "A", 0.0, 1.0, "5mg"),
        {**_seg("r2", "A", 1.0, 2.0, "10mgではない"), "scorable": False},
        _seg("r3", "A", 2.0, 3.0, "20mg"),
    ]
    res = score.score_diarization_recording(ref, [dict(s, scorable=True) for s in ref], unscored_regions=[(2.0, 3.0)])
    assert set(res["critical_terms"]["independent_checks"].values()) == {0}


def test_overlap_time_jitter_is_not_a_correction_order_change():
    ref = [_seg("r1", "A", 0.0, 2.0, "5mg"), _seg("r2", "B", 0.5, 2.5, "10mg")]
    hyp = [_seg("h1", "A", 0.6, 2.0, "5mg"), _seg("h2", "B", 0.5, 2.5, "10mg")]
    assert set(_checks(ref, hyp)[0].values()) == {0}


@pytest.mark.parametrize("names", [("S1", "S2", "A", "B"), ("Z1", "A1", "A", "B"), ("S1", "S2", "Z", "C")])
def test_independent_checks_ignore_speaker_names_when_the_mapping_ties(names):
    h1, h2, a, b = names
    ref = [_seg("r1", a, 0.0, 2.0, "5mg"), _seg("r2", b, 2.0, 4.0, "10mg")]
    hyp = [
        _seg("h1", h1, 0.0, 1.0, "5mg"), _seg("h2", h2, 1.0, 2.0),
        _seg("h3", h1, 2.0, 3.0), _seg("h4", h2, 3.0, 4.0, "10mg"),
    ]
    assert _checks(ref, hyp)[0]["speaker_final_value_mismatch"] == 0


@pytest.mark.parametrize(("first", "second"), [("S1", "S2"), ("S2", "S1")])
def test_live_speaker_releases_a_rewritten_binding(first, second):
    ref = [_seg(f"r{i}", spk, i, i + 1) for i, spk in enumerate(["A", "B", "A", "B"])]
    rows = [("r0", 0.5, second), ("r0", 1.0, first), ("r1", 1.5, second), ("r2", 2.5, first),
            ("r3", 3.5, second), ("r9", 3.6, first)]
    events = [{"utterance_id": u, "shown_at_sec": t, "speaker": spk} for u, t, spk in rows]
    res = score.score_live_speaker(ref, events)
    assert res["final_wrong_count"] == 0
    assert res["extra_event_count"] == 1


def test_live_speaker_scores_overlapping_utterances_separately():
    ref = [_seg("r1", "A", 0.0, 2.0), _seg("r2", "B", 0.5, 2.5)]
    events = [
        {"utterance_id": "r1", "shown_at_sec": 1.0, "speaker": "x"},
        {"utterance_id": "r2", "shown_at_sec": 1.0, "speaker": "x"},
    ]
    assert score.score_live_speaker(ref, events)["final_wrong_count"] == 1


def test_drug_names_sharing_a_prefix_use_the_longest_match():
    terms = ["合成薬A", "合成薬AA", "合成薬AB"]
    res = score.score_utterance_recognition("合成薬ABが0.5錠です", "合成薬AAが0.5錠です", drug_terms=terms)
    assert (res["drug_total"], res["drug_omitted"]) == (1, 1)
    assert (res["drug_insertion_opportunities"], res["drug_inserted"]) == (2, 1)


@pytest.mark.parametrize(("text", "expected"), [
    ("100mg/dL", [("100", "mg/dL")]),
    ("10g/dl", [("10", "g/dL")]),
    ("5mg/kg/day", [("5", "mg/kg/日")]),
    ("5mg/kg/h", [("5", "mg/kg/時間")]),
    ("5label、5grams", [("5", ""), ("5", "")]),
])
def test_latin_units_need_a_boundary_and_keep_both_denominators(text, expected):
    assert score._parse_speech(text)[0] == [(Decimal(value), unit) for value, unit in expected]


@pytest.mark.parametrize("text", ["がまんです", "じかんです", "ごめん", "みかんです", "じゅんばんです"])
def test_hiragana_nouns_ending_in_n_are_not_negations(text):
    assert not score._parse_speech(text)[2]


@pytest.mark.parametrize("text", ["5mgは飲まん", "5mgはできん", "5mgはせん", "5mgでは足りん", "5mgは見ん"])
def test_verb_negations_ending_in_n_are_read(text):
    assert sum(score._parse_speech(text)[2].values()) == 1


def test_independent_mapping_ignores_unscored_time():
    ref = [_seg("r1", "A", 0.0, 10.0, "5mg"), _seg("r2", "B", 10.0, 15.0, "10mg")]
    hyp = [
        _seg("h1", "S1", 0.0, 9.0, "10mg"), _seg("h2", "S2", 8.0, 10.0, "5mg"),
        _seg("h3", "S1", 10.0, 15.0, "10mg"),
    ]
    res = score.score_diarization_recording(ref, hyp, unscored_regions=[(0.0, 8.0)])
    assert res["critical_terms"]["independent_checks"]["speaker_final_value_mismatch"] == 0


@pytest.mark.parametrize(("spoken", "heard", "opportunities"), [
    ("合成薬Aは5mgです。眠気はありません。", "合成薬Aは5mgではありません。眠気はあります。", 1),
    ("", "5mgではありません。", 0),
])
def test_inserted_negations_are_not_cancelled_by_dropped_ones(spoken, heard, opportunities):
    res = score.score_utterance_recognition(spoken, heard, drug_terms=[])
    assert (res["negation_inserted"], res["negation_insertion_opportunities"]) == (1, opportunities)


def test_live_speaker_updates_other_shown_utterances_when_a_binding_changes():
    ref = [_seg("r0", "A", 0.0, 1.0), _seg("r1", "B", 1.0, 2.0)]
    events = [
        {"utterance_id": "r0", "shown_at_sec": 0.5, "speaker": "S2"},
        {"utterance_id": "r1", "shown_at_sec": 1.0, "speaker": "S2"},
        {"utterance_id": "r0", "shown_at_sec": 1.5, "speaker": "S1"},
    ]
    res = score.score_live_speaker(ref, events)
    assert res["final_wrong_count"] == 0
    assert res["correction_delays_sec"] == [0.5]


@pytest.mark.parametrize(("spoken", "heard", "check"), [
    ("合成薬Aは5mgを中止。合成薬Bは5mgを継続", "合成薬Aは5mgを継続。合成薬Bは5mgを中止", "negation_mismatch"),
    ("合成薬Aは飲んでいません。合成薬Bは飲んでいます", "合成薬Aは飲んでいます。合成薬Bは飲んでいません",
     "negation_mismatch"),
    ("合成薬Aは5mg。合成薬Bは10mg", "合成薬Bは5mg。合成薬Aは10mg", "speaker_final_value_mismatch"),
])
def test_same_dose_drugs_are_not_interchangeable(spoken, heard, check):
    words = [{"term": name, "kind": "drug"} for name in ("合成薬A", "合成薬B")]
    checks, judgment = _checks(
        [_seg("r1", "A", 0.0, 1.0, spoken, keywords=words)], [_seg("h1", "A", 0.0, 1.0, heard)],
    )
    assert checks[check] > 0
    assert judgment["status"] == "hold"


@pytest.mark.parametrize("heard", ["5 mg ではない", "5mg ではない", "5mg では ない", "5　mgではない"])
def test_spaces_do_not_detach_a_negation_from_its_quantity(heard):
    checks, _ = _checks([_seg("r1", "A", 0.0, 1.0, "5mgではない")], [_seg("h1", "A", 0.0, 1.0, heard)])
    assert set(checks.values()) == {0}


@pytest.mark.parametrize(("text", "expected"), [
    ("残数は1 5mg", [("1", ""), ("5", "mg")]),
    ("5mg 10mg", [("5", "mg"), ("10", "mg")]),
    ("5mg B剤", [("5", "mg")]),
])
def test_removing_spaces_does_not_join_separate_numbers(text, expected):
    assert score._parse_speech(text)[0] == [(Decimal(value), unit) for value, unit in expected]


def test_a_space_before_iie_still_reads_the_negation():
    assert sum(score._parse_speech("はい いいえ")[2].values()) == 1


_NOT = "ではありません"


def _two_drugs(spoken: str) -> list[dict]:
    words = [{"term": name, "kind": "drug"} for name in ("合成薬A", "合成薬B")]
    return [_seg("r1", "A", 0.0, 4.0, spoken, keywords=words)]


@pytest.mark.parametrize("backchannel", [[], [_seg("b1", "B", 0.8, 1.1, "はい")]])
def test_split_recognition_segments_keep_the_negation(backchannel):
    checks, judgment = _checks(
        [_seg("r1", "A", 0.0, 2.0, "5mg" + _NOT), *backchannel],
        [_seg("h1", "A", 0.0, 1.0, "5mg"), _seg("h2", "A", 1.0, 2.0, _NOT), *backchannel],
    )
    assert set(checks.values()) == {0}
    assert not [r for r in judgment["hold_reasons"] if r.startswith("critical_")]


@pytest.mark.parametrize(("ref", "hyp"), [
    # 話者の替わり目。
    ([_seg("r1", "A", 0.0, 1.0, "5mgですか"), _seg("r2", "B", 1.0, 2.0, _NOT)],
     [_seg("h1", "A", 0.0, 1.0, "5mgですか"), _seg("h2", "B", 1.0, 2.0, _NOT)]),
    # 正解の発話の境界。
    ([_seg("r1", "A", 0.0, 1.0, "5mg"), _seg("r2", "A", 1.0, 2.0, _NOT)],
     [_seg("h1", "A", 0.0, 1.0, "5mg"), _seg("h2", "A", 1.0, 2.0, _NOT)]),
    # 数字どうしは連結しない。
    ([_seg("r1", "A", 0.0, 2.0, "残数は1、5mg")],
     [_seg("h1", "A", 0.0, 1.0, "残数は1"), _seg("h2", "A", 1.0, 2.0, "5mg")]),
])
def test_recognition_segments_are_not_joined_across_boundaries(ref, hyp):
    checks, _ = _checks(ref, hyp)
    assert set(checks.values()) == {0}


@pytest.mark.parametrize(("spoken", "heard"), [
    ("合成薬Aは5mgです。合成薬Bは中止です", "合成薬Aは5mgで合成薬Bは中止です"),
    ("合成薬Aは5mg。合成薬Bは中止", "合成薬Aは5mg\n合成薬Bは中止"),
    ("合成薬Aは10mgです。合成薬Bを5mg飲みます。", "合成薬Aは10mgです。朝に5mg合成薬Bを飲みます。"),
])
def test_punctuation_and_word_order_do_not_move_a_drug(spoken, heard):
    checks, _ = _checks(_two_drugs(spoken), [_seg("h1", "A", 0.0, 4.0, heard)])
    assert set(checks.values()) == {0}


@pytest.mark.parametrize("text", ["1. 5mg", "1.\n5mg"])
def test_a_period_and_space_do_not_make_a_decimal(text):
    assert score._parse_speech(text)[0] == [(Decimal("1"), ""), (Decimal("5"), "mg")]


@pytest.mark.parametrize("text", ["お母さん 5mgではない", "お母さん5mgではない"])
def test_a_space_after_a_noun_ending_in_n_is_not_a_clause_break(text):
    result = score.score_utterance_recognition(text, text, drug_terms=[])
    assert result["negation_insertion_opportunities"] == 0


def test_a_space_after_a_dialect_negation_is_still_a_clause_break():
    assert sum(score._parse_speech("飲まん 朝は飲む")[2].values()) == 1


@pytest.mark.parametrize(("spoken", "pieces"), [
    ("朝は5mg、夜は飲んでいません", ["朝は5mg", "夜は飲んでいません"]),
    ("5mgだよ。飲んでない", ["5mgだよ", "飲んでない"]),
    # 認識が5mgを否定した。正解の節の長さと偶然そろっても区切らない。
    ("5mgです。ありません", ["5mgでは", "ありません"]),
])
def test_split_recognition_without_punctuation_is_held(spoken, pieces):
    hyp = [_seg(f"h{i}", "A", i, i + 1, text) for i, text in enumerate(pieces)]
    checks, _ = _checks([_seg("r1", "A", 0.0, len(pieces), spoken)], hyp)
    assert checks["negation_mismatch"] >= 1


def test_another_speakers_denial_is_not_attached_to_the_dose():
    checks, _ = _checks(
        [_seg("r1", "A", 0.0, 2.0, "5mg" + _NOT)],
        [_seg("h1", "A", 0.0, 1.0, "5mg"), _seg("h2", "B", 1.0, 2.0, _NOT)],
    )
    assert checks["negation_mismatch"] >= 1


@pytest.mark.parametrize("spoken", ["-5度", "マイナス5度", "−5度"])
def test_a_minus_sign_is_part_of_the_value(spoken):
    checks, _ = _checks([_seg("r1", "A", 0.0, 1.0, spoken)], [_seg("h1", "A", 0.0, 1.0, "5度")])
    assert checks["speaker_final_value_mismatch"] == 1
    assert checks["unspoken_quantity"] == 1


@pytest.mark.parametrize(("text", "expected"), [
    ("37度-38度", [("37", "度"), ("38", "度")]),
    ("1錠-2錠", [("1", "錠"), ("2", "錠")]),
    ("5-10mg", [("5", ""), ("10", "mg")]),
    ("2024-5-3", [("2024", ""), ("5", ""), ("3", "")]),
    ("ビタミンB-12", [("12", "")]),
    ("今日-5度", [("-5", "度")]),
    ("37度 -5度", [("37", "度"), ("-5", "度")]),
    ("37度 - 38度", [("37", "度"), ("38", "度")]),
])
def test_a_range_dash_is_not_a_sign(text, expected):
    assert score._parse_speech(text)[0] == [(Decimal(value), unit) for value, unit in expected]


@pytest.mark.parametrize("span", [(1.0, 2.0), (0.0, 3.0)])
def test_speech_overlapping_an_unscorable_turn_is_kept_on_both_sides(span):
    ref = [_seg("r1", "A", *span, "5mg"), _seg("r2", "B", 0.0, 3.0, "10mg", scorable=False)]
    heard = [_seg("h1", "A", *span, "5mg")]
    assert set(_checks(ref, heard)[0].values()) == {0}
    # 対象外の話者の声も認識されると、保留の側になる。
    checks, _ = _checks(ref, [*heard, _seg("h2", "B", 0.0, 3.0, "10mg")])
    assert checks["unspoken_quantity"] == 1


def test_a_rewrite_of_the_notation_counts_as_a_correction():
    events = [{"shown_at_sec": 1.0, "text": "五錠"}, {"shown_at_sec": 2.0, "text": "5錠"}]
    result = score.score_partial_stream(0.0, events)
    assert (result["stable_latency_sec"], result["correction_count"]) == (2.0, 1)


def test_a_wrong_value_in_a_turn_overlapping_unscorable_speech_is_held():
    ref = [_seg("r1", "A", 1.0, 2.0, "5mg"), _seg("r2", "B", 0.0, 3.0, "10mg", scorable=False)]
    checks, _ = _checks(ref, [_seg("h1", "A", 1.0, 2.0, "50mg"), _seg("h2", "B", 0.0, 3.0, "10mg")])
    assert checks["speaker_final_value_mismatch"] == 1


@pytest.mark.parametrize("unscorable", [
    [],
    [_seg("h3", "B", 3.0, 6.0, "50mg")],
])
def test_a_wrong_value_overlapping_a_scored_turn_is_never_dropped(unscorable):
    turns = [_seg("r1", "A", 0.0, 2.0, "5mg"), _seg("r2", "A", 3.0, 5.0 if not unscorable else 6.0, "5mg")]
    ignored = _seg("r3", "B" if unscorable else None, 3.0, 6.0, "50mg" if unscorable else "", scorable=False)
    hyp = [_seg("h1", "A", 0.0, 2.0, "5mg"), _seg("h2", "A", 3.0, 6.0, "50mg"), *unscorable]
    checks, _ = _checks([*turns, ignored], hyp)
    assert checks["speaker_final_value_mismatch"] >= 1


def test_a_blank_display_is_the_same_as_none():
    events = [{"shown_at_sec": 1.0, "text": "   "}, {"shown_at_sec": 2.0, "text": "5mg"}]
    assert score.score_partial_stream(0.0, events)["correction_count"] == 0


def test_a_dose_split_from_its_denial_after_a_short_reply_is_read_together():
    hyp = [_seg(f"h{i}", "A", i, i + 1, text) for i, text in enumerate(["はい", "5mg", _NOT])]
    checks, _ = _checks([_seg("r1", "A", 0.0, 3.0, "はい。5mg" + _NOT)], hyp)
    assert set(checks.values()) == {0}
