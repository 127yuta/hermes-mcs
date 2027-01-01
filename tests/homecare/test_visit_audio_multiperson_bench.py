"""VA49 (#1708): 多人数（1/2/3人対照・4/6/10人）訪問録音診断ベンチの検証。

完全合成データのみを使用し、全入替・途中交代・最少発話者脱落・同じ役割の区別・
話者数のみ正しい誤割当・無音・声不足UIのみフォールバック・声使い回し拒否・
auto/known分離測定・非対応時フォールバック・会議録音非有効化を検証する。
"""
from __future__ import annotations

import pytest

import homecare_audio_multiperson_bench as mp


def _case_by_count(corpus: dict, count: int) -> dict:
    return next(c for c in corpus["cases"] if c["speaker_count"] == count)


def _perfect_hyp_from_case(case: dict, *, prefix: str = "H", include_role: bool = False) -> list[dict]:
    ref_segs, _, _ = mp.build_reference_segments(case)
    speaker_map = {
        p["acoustic_speaker"]: f"{prefix}{idx + 1}"
        for idx, p in enumerate(case["participants"])
    }
    hyps = []
    for seg in ref_segs:
        item = {
            "utterance_id": f"hyp-{seg['utterance_id']}",
            "speaker": speaker_map[seg["acoustic_speaker"]],
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "text": seg["text"],
        }
        if include_role:
            item["script_role"] = seg["script_role"]
        hyps.append(item)
    return hyps


def test_multiperson_corpus_structure_tags_and_disabled_flags():
    corpus, digest = mp.load_multiperson_corpus()
    assert len(digest) == 64
    assert corpus["synthetic"] is True
    assert corpus["corpus_kind"] == "multiperson_diagnostic"
    assert corpus["meeting_recording_enabled"] is False
    assert corpus["approval_eligible"] is False
    assert corpus["voiceprint_matching_enabled"] is False
    assert corpus["cross_recording_matching_enabled"] is False
    assert mp.MEETING_RECORDING_ENABLED is False
    assert mp.APPROVAL_ELIGIBLE is False
    assert mp.VOICEPRINT_MATCHING_ENABLED is False
    assert mp.CROSS_RECORDING_MATCHING_ENABLED is False

    counts = [c["speaker_count"] for c in corpus["cases"]]
    assert counts == [1, 2, 3, 4, 6, 10]

    all_tags = {tag for case in corpus["cases"] for tag in case["tags"]}
    for required_tag in (
        "short_response",
        "same_role_two_people",
        "absence_return",
        "overlap",
        "correction",
        "skewed_talk_ratio",
        "recording_interruption",
        "silence",
    ):
        assert required_tag in all_tags


def test_full_speaker_swap_acoustic_invariance_and_role_swap_detection():
    corpus, _ = mp.load_multiperson_corpus()
    case = _case_by_count(corpus, 3)
    ref_segs, _, _ = mp.build_reference_segments(case)

    # 全入替: 音響ラベルを循環入替しても、最適1対1対応により DER=0・cpCER=0。
    ring = {
        "spk_pharm_1": "S3",
        "spk_patient": "S1",
        "spk_family_1": "S2",
    }
    role_swap = {
        "薬剤師": "家族",
        "本人": "薬剤師",
        "家族": "本人",
    }
    hyps_acoustic_only = [
        {
            "utterance_id": f"swap-{s['utterance_id']}",
            "speaker": ring[s["acoustic_speaker"]],
            "start_sec": s["start_sec"],
            "end_sec": s["end_sec"],
            "text": s["text"],
        }
        for s in ref_segs
    ]
    res_acoustic = mp.score_multiperson_case(case, hyps_acoustic_only, num_speakers_mode="auto")
    assert res_acoustic["der"] == pytest.approx(0.0)
    assert res_acoustic["cp_cer"] == pytest.approx(0.0)
    assert res_acoustic["diagnostics"]["speaker_confusion_count"] == 0

    # 一方、役割ラベルを全入替した場合は role_attributed_cer と role_mismatch_count で確実に検出する。
    hyps_wrong_role = [
        {**h, "script_role": role_swap[s["script_role"]]}
        for h, s in zip(hyps_acoustic_only, ref_segs)
    ]
    res_role = mp.score_multiperson_case(case, hyps_wrong_role, num_speakers_mode="known")
    assert res_role["role_attributed_cer"] is not None and res_role["role_attributed_cer"] > 0.5
    assert res_role["diagnostics"]["role_mismatch_count"] == len(ref_segs)


def test_mid_recording_speaker_switch_detected_as_confusion_and_manual_ops():
    corpus, _ = mp.load_multiperson_corpus()
    case = _case_by_count(corpus, 4)
    ref_segs, _, _ = mp.build_reference_segments(case)

    # 前半は正しく割当し、後半で薬剤師と看護師1を途中交代させる。
    base_map = {
        "spk_pharm_1": "S1",
        "spk_patient": "S2",
        "spk_nurse_1": "S3",
        "spk_nurse_2": "S4",
    }
    hyps = []
    for idx, seg in enumerate(ref_segs):
        spk = base_map[seg["acoustic_speaker"]]
        if idx >= 3:
            if spk == "S1":
                spk = "S3"
            elif spk == "S3":
                spk = "S1"
        hyps.append({
            "utterance_id": f"mid-{seg['utterance_id']}",
            "speaker": spk,
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "text": seg["text"],
        })

    scored = mp.score_multiperson_case(case, hyps, num_speakers_mode="auto")
    assert scored["der"] is not None and scored["der"] > 0.0
    assert scored["cp_cer"] is not None and scored["cp_cer"] > 0.0
    assert scored["diagnostics"]["speaker_confusion_count"] >= 2
    assert scored["diagnostics"]["split_ops"] >= 1
    assert scored["diagnostics"]["reassign_ops"] >= 2


def test_minimal_speaker_dropout_detected_explicitly():
    corpus, _ = mp.load_multiperson_corpus()
    case = _case_by_count(corpus, 10)
    ref_segs, _, _ = mp.build_reference_segments(case)

    # 最少発話者（spk_nurse_1 復帰短発話ではなく全体秒数最少の spk_patient: 1.1秒）を他話者へ吸収・脱落させる。
    speaker_map = {
        p["acoustic_speaker"]: f"S{idx + 1}"
        for idx, p in enumerate(case["participants"])
    }
    hyps = []
    for seg in ref_segs:
        spk = speaker_map[seg["acoustic_speaker"]]
        if seg["acoustic_speaker"] == "spk_patient":
            # 最少発話者（本人）が医師クラスタへ吸収されて脱落
            spk = speaker_map["spk_doctor_1"]
        hyps.append({
            "utterance_id": f"drop-{seg['utterance_id']}",
            "speaker": spk,
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "text": seg["text"],
        })

    scored = mp.score_multiperson_case(case, hyps, num_speakers_mode="auto")
    diag = scored["diagnostics"]
    assert "spk_patient" in diag["minimal_speakers"]
    assert diag["minimal_speaker_dropped"] is True
    assert "spk_patient" in diag["dropped_speakers"]
    assert diag["under_segmentation_speakers"] == 1
    assert scored["critical_terms"]["misattributed"] >= 1


def test_same_role_two_people_distinction_and_collapse_detection():
    corpus, _ = mp.load_multiperson_corpus()
    case = _case_by_count(corpus, 4)  # 看護師1 (spk_nurse_1) と 看護師2 (spk_nurse_2)
    ref_segs, _, _ = mp.build_reference_segments(case)

    # 正常に区別できている場合
    perfect = _perfect_hyp_from_case(case)
    ok = mp.score_multiperson_case(case, perfect, num_speakers_mode="known")
    assert ok["diagnostics"]["same_role_groups"] == {"看護師": ["spk_nurse_1", "spk_nurse_2"]}
    assert ok["diagnostics"]["same_role_distinguished"] is True
    assert ok["diagnostics"]["same_role_merged_speakers"] == {}
    assert ok["diagnostics"]["same_role_confusion_count"] == 0

    # 看護師1と看護師2を同一クラスタ（S3）へ潰した場合
    collapsed = []
    for seg in ref_segs:
        spk = {
            "spk_pharm_1": "S1",
            "spk_patient": "S2",
            "spk_nurse_1": "S3",
            "spk_nurse_2": "S3",
        }[seg["acoustic_speaker"]]
        collapsed.append({
            "utterance_id": f"col-{seg['utterance_id']}",
            "speaker": spk,
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "text": seg["text"],
        })
    bad = mp.score_multiperson_case(case, collapsed, num_speakers_mode="auto")
    assert bad["diagnostics"]["same_role_distinguished"] is False
    assert "看護師" in bad["diagnostics"]["same_role_merged_speakers"]
    assert bad["diagnostics"]["same_role_confusion_count"] >= 1


def test_right_speaker_count_but_wrong_attribution_is_caught():
    corpus, _ = mp.load_multiperson_corpus()
    case = _case_by_count(corpus, 4)
    ref_segs, _, _ = mp.build_reference_segments(case)

    # 話者数は参照と同じ4人のままだが、看護師2の発言を薬剤師へ、薬剤師の末尾発言を看護師2へ誤割当する。
    speaker_map = {
        "spk_pharm_1": "S1",
        "spk_patient": "S2",
        "spk_nurse_1": "S3",
        "spk_nurse_2": "S4",
    }
    hyps = []
    for seg in ref_segs:
        spk = speaker_map[seg["acoustic_speaker"]]
        if seg["utterance_id"] == "mp04-u03":
            spk = "S1"
        elif seg["utterance_id"] == "mp04-u07":
            spk = "S4"
        hyps.append({
            "utterance_id": f"mis-{seg['utterance_id']}",
            "speaker": spk,
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "text": seg["text"],
        })

    scored = mp.score_multiperson_case(case, hyps, num_speakers_mode="known")
    assert scored["speaker_count_detail"]["ref_speaker_count"] == 4
    assert scored["speaker_count_detail"]["hyp_speaker_count"] == 4
    assert scored["speaker_count_detail"]["speaker_count_error"] == 0
    assert scored["diagnostics"]["count_only_correct_misattribution"] is True
    assert scored["der"] is not None and scored["der"] > 0.0
    assert scored["cp_cer"] is not None and scored["cp_cer"] > 0.0


def test_silence_only_case_never_coerces_zero_denominator_to_pass():
    silence_case = {
        "id": "mp-silence-only",
        "speaker_count": 0,
        "group": "control",
        "leading_silence_ms": 1000,
        "trailing_silence_ms": 1000,
        "participants": [],
        "turns": [
            {
                "utterance_id": "sil-u01",
                "kind": "silence",
                "script_role": "無音",
                "acoustic_speaker": None,
                "text": "",
                "duration_ms": 3000,
                "scorable": True,
            },
        ],
    }

    # 無音に対し無発話予測: 分母0なので DER/cpCER は None（0や合格に丸めない）
    quiet = mp.score_multiperson_case(silence_case, [], num_speakers_mode="auto")
    assert quiet["der"] is None
    assert quiet["cp_cer"] is None
    assert quiet["der_detail"]["false_alarm_seconds"] == pytest.approx(0.0)
    assert quiet["judgment"]["status"] == "hold"
    assert "zero_denominator_metric" in quiet["judgment"]["hold_reasons"]

    # 無音に対し幻覚発話を出した場合: false_alarm_seconds > 0 が明示記録される
    hallucinated = mp.score_multiperson_case(
        silence_case,
        [{"utterance_id": "sil-h01", "speaker": "S1", "start_sec": 1.0, "end_sec": 2.5, "text": "はい"}],
        num_speakers_mode="auto",
    )
    assert hallucinated["der"] is None
    assert hallucinated["der_detail"]["false_alarm_seconds"] == pytest.approx(1.5)


def test_voice_reuse_rejected_both_exact_and_canonical_variants():
    speakers = ["spk_pharm_1", "spk_patient", "spk_nurse_1", "spk_nurse_2"]
    installed = ["VoiceA", "VoiceB", "VoiceC", "VoiceC (Enhanced)", "VoiceD"]

    # 同一声の直接使い回しを拒否
    dup = mp.allocate_unique_voices(
        speakers,
        voice_spec=["VoiceA", "VoiceB", "VoiceC", "VoiceC"],
        installed_voices=installed,
    )
    assert dup["ok"] is False
    assert dup["audio_eval_status"] == "unexecuted"
    assert dup["ui_fixture_only"] is True
    assert dup["voice_reuse_rejected"] is True
    assert dup["reason"] == "duplicate_voice_reuse_rejected"

    # 派生名による同一話者系の使い回しを拒否
    canon = mp.allocate_unique_voices(
        speakers,
        voice_spec={
            "spk_pharm_1": "VoiceA",
            "spk_patient": "VoiceB",
            "spk_nurse_1": "VoiceC",
            "spk_nurse_2": "VoiceC (Enhanced)",
        },
        installed_voices=installed,
    )
    assert canon["ok"] is False
    assert canon["audio_eval_status"] == "unexecuted"
    assert canon["ui_fixture_only"] is True
    assert canon["voice_reuse_rejected"] is True
    assert canon["reason"] == "same_voice_canonical_reuse_rejected"


def test_insufficient_voices_ui_fixture_only_and_normal_visit_unaffected():
    corpus, _ = mp.load_multiperson_corpus()
    # ローカルに3声しかない環境: 1/2/3人対照は音響評価実行、4/6/10人は声不足で unexecuted + ui_fixture_only
    three_voices = ["Voice1", "Voice2", "Voice3"]
    called_cases: list[tuple[str, str]] = []

    def fake_runner(case: dict, voice_alloc: dict, *, num_speakers_mode: str) -> dict:
        called_cases.append((case["id"], num_speakers_mode))
        assert len(set(voice_alloc["speaker_voices"].values())) == case["speaker_count"]
        return {
            "supported": True,
            "hyp_segments": _perfect_hyp_from_case(case),
            "peak_memory_mb": 420.0 + case["speaker_count"] * 30.0,
            "manual_fix_seconds": 5.0 if num_speakers_mode == "known" else 9.0,
            "fallback_no_diarization_ok": True,
            "fallback_manual_review_ok": True,
        }

    report = mp.run_multiperson_benchmark(
        corpus["cases"],
        installed_voices=three_voices,
        runner=fake_runner,
    )

    assert report["meeting_recording_enabled"] is False
    assert report["approval_eligible"] is False
    assert report["voiceprint_matching_enabled"] is False
    assert report["cross_recording_matching_enabled"] is False

    # 1/2/3人のみランナーが auto/known 両方で呼ばれ、4/6/10人は音響未実施・UI fixture のみ
    assert len(called_cases) == 6  # 3 control cases x 2 modes
    for cnt in ("1", "2", "3"):
        for mode in ("auto", "known"):
            bucket = report["by_speaker_count"][cnt][mode]
            assert bucket["audio_eval_status"] == "executed"
            assert bucket["ui_fixture_only"] is False
            assert bucket["der_mean"] == pytest.approx(0.0)
            assert bucket["cp_cer_mean"] == pytest.approx(0.0)
            assert bucket["peak_memory_mb_max"] is not None

    for cnt in ("4", "6", "10"):
        for mode in ("auto", "known"):
            bucket = report["by_speaker_count"][cnt][mode]
            assert bucket["audio_eval_status"] == "unexecuted"
            assert bucket["ui_fixture_only"] is True
            assert bucket["unexecuted_reasons"] == ["insufficient_unique_voices"]
            assert bucket["der_mean"] is None
            assert bucket["cp_cer_mean"] is None
            assert bucket["is_product_speaker_limit"] is False
            assert bucket["missing_treated_as_pass"] is False
            assert bucket["fallback_no_diarization_all_ok"] is True
            assert bucket["fallback_manual_review_all_ok"] is True

    # 大人数の声不足は通常訪問受入を止めない
    boundary = report["normal_visit_acceptance_boundary"]
    assert boundary["blocks_normal_visit_acceptance"] is False
    assert boundary["normal_visit_control_executed_count"] == 6
    assert boundary["multiperson_unexecuted_count"] == 6
    assert boundary["missing_or_unsupported_treated_as_pass"] is False
    assert boundary["missing_or_unsupported_treated_as_limit"] is False


def test_auto_vs_known_separate_measurement_and_unsupported_fallback():
    corpus, _ = mp.load_multiperson_corpus()
    ten_voices = [f"SynthVoice{i:02d}" for i in range(1, 11)]

    def mixed_runner(case: dict, _voice_alloc: dict, *, num_speakers_mode: str) -> dict:
        # 10人ケースは評価エンジン非対応としてフォールバック可否を記録（合格にも上限にもしない）
        if case["speaker_count"] == 10:
            return {
                "supported": False,
                "reason": "unsupported_speaker_count",
                "peak_memory_mb": 1450.0,
                "fallback_no_diarization_ok": True,
                "fallback_manual_review_ok": True,
            }
        # auto は手動修正 fixture の誤りを含む結果、known は完全一致を返して差を確認する
        hyps = (
            case["manual_fix_fixture"]["hyp_segments"]
            if num_speakers_mode == "auto"
            else _perfect_hyp_from_case(case)
        )
        return {
            "supported": True,
            "hyp_segments": hyps,
            "peak_memory_mb": 500.0 + case["speaker_count"] * 60.0,
            "manual_fix_seconds": 30.0 if num_speakers_mode == "auto" else 6.0,
            "fallback_no_diarization_ok": True,
            "fallback_manual_review_ok": True,
        }

    report = mp.run_multiperson_benchmark(
        corpus["cases"],
        installed_voices=ten_voices,
        runner=mixed_runner,
    )

    # 6人ケースで auto と known が別々に集計されていること
    auto_6 = report["by_speaker_count"]["6"]["auto"]
    known_6 = report["by_speaker_count"]["6"]["known"]
    assert auto_6["audio_eval_status"] == "executed"
    assert known_6["audio_eval_status"] == "executed"
    assert auto_6["der_mean"] is not None and auto_6["der_mean"] > known_6["der_mean"]
    assert auto_6["manual_fix_seconds_median"] == pytest.approx(30.0)
    assert known_6["manual_fix_seconds_median"] == pytest.approx(6.0)
    assert auto_6["over_segmentation_total"] is not None
    assert auto_6["merge_ops_total"] is not None
    assert auto_6["split_ops_total"] is not None

    # 10人ケースは unsupported として記録され、フォールバック可否を保持しつつ合格/上限と混同しない
    for mode in ("auto", "known"):
        bucket_10 = report["by_speaker_count"]["10"][mode]
        assert bucket_10["audio_eval_status"] == "unsupported"
        assert bucket_10["der_mean"] is None
        assert bucket_10["cp_cer_mean"] is None
        assert bucket_10["peak_memory_mb_max"] == pytest.approx(1450.0)
        assert bucket_10["fallback_no_diarization_all_ok"] is True
        assert bucket_10["fallback_manual_review_all_ok"] is True
        assert bucket_10["is_product_speaker_limit"] is False
        assert bucket_10["missing_treated_as_pass"] is False


def test_a_perfect_result_with_simultaneous_speech_needs_no_manual_fix():
    case = {"id": "stub-overlap", "speaker_count": 2, "group": "control"}
    ref = [
        {"utterance_id": "u1", "acoustic_speaker": "spk_a", "script_role": "本人", "start_sec": 0.0, "end_sec": 4.0,
         "text": "合成の発言です", "scorable": True},
        {"utterance_id": "u2", "acoustic_speaker": "spk_b", "script_role": "家族", "start_sec": 1.0, "end_sec": 3.0,
         "text": "はい", "scorable": True},
    ]

    def _diagnostics(speakers):
        hyp = [
            {"utterance_id": f"h{i}", "speaker": speaker, "start_sec": seg["start_sec"], "end_sec": seg["end_sec"],
             "text": seg["text"]}
            for i, (seg, speaker) in enumerate(zip(ref, speakers))
        ]
        return mp.score_multiperson_case(case, hyp, ref_segments=ref, unscored_regions=[])["diagnostics"]

    perfect = _diagnostics(("H1", "H2"))
    assert perfect["total_manual_ops"] == 0
    assert perfect["speaker_confusion_count"] == 0
    # 2人を1人にまとめた誤りは、これまでどおり修正が要る。
    assert _diagnostics(("H1", "H1"))["total_manual_ops"] > 0
