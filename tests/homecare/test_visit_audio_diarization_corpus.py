"""VA01: 3話者合成コーパスの音声検査・実サンプル時刻表・上限・作業音声削除を検証する。"""
from __future__ import annotations

from copy import deepcopy
import errno
import hashlib
import struct
import subprocess
from pathlib import Path

import pytest

import homecare_audio_bench as legacy_bench
import homecare_audio_diarization_corpus as corpus
from homecare_inference_contract import VISIT_SCRIPT


def _tone_pcm(samples: int, amplitude: int = 1000) -> bytes:
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


def _stub_voice_assignment():
    res = corpus.validate_three_voices(
        {"薬剤師": "VoiceStaff", "本人": "VoicePatient", "家族": "VoiceFamily"},
        installed_voices=["VoiceStaff", "VoicePatient", "VoiceFamily"],
        voice_versions={"VoiceStaff": "1.0", "VoicePatient": "1.0", "VoiceFamily": "1.0"},
    )
    assert res["ok"] is True
    return res


def test_legacy_two_voice_bench_and_visit_script_remain_unchanged(monkeypatch):
    raw = legacy_bench._SCRIPT.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == VISIT_SCRIPT
    monkeypatch.setattr(
        legacy_bench.subprocess,
        "check_output",
        lambda *a, **kw: "V1  ja_JP #\nV2  ja_JP #\n",
    )
    assert legacy_bench._voices(["V1", "V2"]) == {"薬剤師": "V1", "本人": "V2", "家族": "V2"}

    data, digest = corpus.load_diarization_corpus()
    assert digest != VISIT_SCRIPT
    assert data["corpus_kind"] == "diarization_diagnostic"
    assert data["approval_eligible"] is False
    assert data["synthetic"] is True


def test_corpus_json_covers_all_required_three_speaker_phenomena():
    data, _ = corpus.load_diarization_corpus()
    tags = {tag for case in data["cases"] for tag in case["tags"]}
    for required in (
        "short_response",
        "decimal_dose",
        "negation_correction",
        "overlap",
        "absence_return",
        "missing_segment",
        "third_party_conflict",
        "silence",
    ):
        assert required in tags
    texts = [t["text"] for case in data["cases"] for t in case["turns"] if t.get("kind") == "speech"]
    assert any("0.5" in text and "5" in text for text in texts)
    assert any("合成薬A" in text for text in texts)


@pytest.mark.parametrize(
    "voice_spec, installed, expected_reason",
    [
        (["V1", "V2", "V2"], ["V1", "V2", "V3"], "duplicate_voice_assignment"),
        ({"薬剤師": "V1", "本人": "V2", "家族": "V2"}, ["V1", "V2", "V3"], "duplicate_voice_assignment"),
        ({"薬剤師": "Kyoko", "本人": "Kyoko (Enhanced)", "家族": "Otoya"}, ["Kyoko", "Kyoko (Enhanced)", "Otoya", "Hattori"], "same_voice_different_role"),
        (["V1", "V2", "V3"], ["V1", "V2"], "insufficient_installed_voices"),
        (["V1", "V2"], ["V1", "V2", "V3"], "missing_role_assignment"),
        ({"薬剤師": "V1", "本人": "V2", "家族": "V4"}, ["V1", "V2", "V3"], "voice_not_installed"),
        ({"薬剤師": "V1", "本人": "V2", "家族": "V3", "医師": "V4"}, ["V1", "V2", "V3", "V4"], "unexpected_role_assignment"),
    ],
)
def test_three_voice_validation_rejects_duplicate_insufficient_and_same_name_roles(
    voice_spec, installed, expected_reason,
):
    result = corpus.validate_three_voices(voice_spec, installed_voices=installed)
    assert result["ok"] is False
    assert result["status"] == "unexecuted"
    assert result["qualified_three_speaker"] is False
    assert result["reason"] == expected_reason
    assert result["reason"] in corpus.UNEXECUTED_REASONS


def test_known_length_stub_checks_overlap_silence_dropout_and_recomputed_stats():
    assignment = _stub_voice_assignment()
    rate = 100  # 100 Hz stub rate for exact hand-calculation (10 ms = 1 sample)
    case = {
        "id": "stub-overlap",
        "leading_silence_ms": 100,   # 10 samples [0, 10)
        "trailing_silence_ms": 200,  # 20 samples at end
        "turns": [
            {
                "utterance_id": "u1",
                "kind": "speech",
                "script_role": "薬剤師",
                "acoustic_speaker": "spk_staff",
                "text": "t1",
                "gap_before_ms": 0,
                "overlap_ms": 0,
                "scorable": True,
                "keywords": [{"term": "合成薬A", "kind": "drug", "critical": True}],
            },
            {
                "utterance_id": "u2",
                "kind": "speech",
                "script_role": "本人",
                "acoustic_speaker": "spk_patient",
                "text": "t2",
                "gap_before_ms": 0,
                "overlap_ms": 200,   # overlaps u1 by 20 samples
                "scorable": True,
                "keywords": [],
            },
            {
                "utterance_id": "u3",
                "kind": "dropout",
                "script_role": "欠損",
                "acoustic_speaker": None,
                "text": "",
                "duration_ms": 300,  # 30 samples unscored
                "scorable": False,
                "unscored_reason": "audio_dropout",
            },
            {
                "utterance_id": "u4",
                "kind": "speech",
                "script_role": "家族",
                "acoustic_speaker": "spk_family",
                "text": "t4",
                "gap_before_ms": 100,  # 10 samples gap
                "overlap_ms": 0,
                "scorable": True,
                "keywords": [],
            },
        ],
    }

    # u1: 50 samples [10, 60), u2: 40 samples [40, 80) -> overlap [40, 60) = 20 samples
    # dropout u3: 30 samples [80, 110)
    # gap: 10 samples [110, 120), u4: 30 samples [120, 150)
    # trailing silence: 20 samples [150, 170) -> total = 170 samples
    lengths = {"t1": 50, "t2": 40, "t4": 30}
    amplitudes = {"t1": 1000, "t2": 2000, "t4": 500}

    def stub_render(voice: str, text: str) -> bytes:
        return _tone_pcm(lengths[text], amplitudes[text])

    session = corpus.assemble_session([case], assignment, stub_render, sample_rate=rate)
    manifest = session["manifest"]
    utts = manifest["utterances"]

    assert manifest["total_samples"] == 170
    assert len(session["pcm"]) == 170 * 2
    assert [(u["utterance_id"], u["start_sample"], u["end_sample"]) for u in utts] == [
        ("u1", 10, 60),
        ("u2", 40, 80),
        ("u4", 120, 150),
    ]
    assert manifest["overlaps"][0]["start_sample"] == 40
    assert manifest["overlaps"][0]["end_sample"] == 60
    assert manifest["overlaps"][0]["duration_samples"] == 20
    assert manifest["unscored_regions"][0]["start_sample"] == 80
    assert manifest["unscored_regions"][0]["end_sample"] == 110

    # Verify mixed PCM amplitude in overlap region [40, 60) equals 1000 + 2000 = 3000.
    ov_sample = struct.unpack("<h", session["pcm"][40 * 2 : 41 * 2])[0]
    assert ov_sample == 3000

    # Recompute strictly from ground-truth timetable and verify exact totals.
    recomputed = corpus.recompute_ground_truth_stats(
        utts,
        manifest["total_samples"],
        sample_rate=rate,
        unscored_regions=manifest["unscored_regions"],
    )
    assert recomputed["per_acoustic_speaker_samples"] == {
        "spk_staff": 50,
        "spk_patient": 40,
        "spk_family": 30,
    }
    assert recomputed["overlap_samples"] == 20
    assert recomputed["unscored_samples"] == 30
    assert recomputed["speech_union_samples"] == 100  # [10,80)=70 + [120,150)=30
    assert recomputed["silence_samples"] == 40        # 170 - 100 - 30 = 40 (lead 10 + gap 10 + trail 20)


def test_repeat_for_duration_does_not_inflate_unique_cases_and_enforces_60min_limit():
    assignment = _stub_voice_assignment()
    rate = 10  # 10 samples/sec
    case = {
        "id": "stub-long",
        "leading_silence_ms": 0,
        "trailing_silence_ms": 0,
        "turns": [
            {
                "utterance_id": "u1",
                "kind": "speech",
                "script_role": "薬剤師",
                "acoustic_speaker": "spk_staff",
                "text": "t",
                "gap_before_ms": 0,
                "overlap_ms": 0,
                "scorable": True,
                "keywords": [],
            }
        ],
    }

    # Each render is 600s (6000 samples at 10Hz). Target 1800s (30min) -> 3 cycles, still 1 unique case.
    session = corpus.assemble_session(
        [case],
        assignment,
        lambda v, t: _tone_pcm(6000, 100),
        sample_rate=rate,
        target_duration_seconds=1800,
        repeat_for_duration=True,
    )
    manifest = session["manifest"]
    assert manifest["duration_seconds"] == 1800.0
    assert manifest["unique_case_count"] == 1
    assert manifest["effective_case_count"] == 1
    assert manifest["inflated_case_count"] is False
    assert manifest["playback_segment_count"] == 3
    assert manifest["repeat_cycles"] == 2
    assert manifest["utterances"][0]["is_repeated_source"] is False
    assert manifest["utterances"][1]["is_repeated_source"] is True

    # Exceeding 60-minute limit (3600s) must fail.
    with pytest.raises(ValueError, match="duration_limit_exceeded"):
        corpus.assemble_session(
            [case],
            assignment,
            lambda v, t: _tone_pcm(100, 100),
            sample_rate=rate,
            target_duration_seconds=3601,
            repeat_for_duration=True,
        )

    # Exceeding actual rendered samples past 3600s must fail.
    with pytest.raises(ValueError, match="duration_limit_exceeded"):
        corpus.assemble_session(
            [case],
            assignment,
            lambda v, t: _tone_pcm(36010, 100),
            sample_rate=rate,
        )


def _stub_manifest(amplitude=100, *, assignment=None, speed=corpus.DEFAULT_SPEED):
    if assignment is None:
        assignment = _stub_voice_assignment()
    case = {
        "id": "stub-fp",
        "leading_silence_ms": 0,
        "trailing_silence_ms": 0,
        "turns": [
            {
                "utterance_id": "u1",
                "kind": "speech",
                "script_role": "薬剤師",
                "acoustic_speaker": "spk_staff",
                "text": "合成薬A",
                "gap_before_ms": 0,
                "overlap_ms": 0,
                "scorable": True,
                "keywords": [],
            }
        ],
    }
    return corpus.assemble_session([case], assignment, lambda v, t: _tone_pcm(160, amplitude), speed=speed)["manifest"]


def test_different_pcm_manifests_are_not_comparable():
    a = _stub_manifest(100)
    b = _stub_manifest(200)
    same = corpus.check_comparable_manifests(a, a)
    diff = corpus.check_comparable_manifests(a, b)
    assert same["comparable"] is True
    assert diff["comparable"] is False
    assert "pcm_sha256_mismatch" in diff["reasons"]


def test_distinct_valid_manifest_conditions_keep_existing_mismatch_reasons():
    base = _stub_manifest()
    faster = _stub_manifest(speed=corpus.DEFAULT_SPEED + 1)
    assignment = _stub_voice_assignment()
    assignment["voice_versions"]["VoiceStaff"] = "2.0"
    newer = _stub_manifest(assignment=assignment)
    assert corpus.check_comparable_manifests(base, faster)["reasons"] == ["generation_config_sha256_mismatch"]
    assert corpus.check_comparable_manifests(base, newer)["reasons"] == ["voice_versions_sha256_mismatch"]
    unknown_versions = corpus.validate_three_voices(
        {"薬剤師": "VoiceStaff", "本人": "VoicePatient", "家族": "VoiceFamily"},
        installed_voices=["VoiceStaff", "VoicePatient", "VoiceFamily"],
    )
    unknown = _stub_manifest(assignment=unknown_versions)
    assert set(unknown["voice_assignment"]["voice_versions"].values()) == {"unknown"}
    assert corpus.check_comparable_manifests(unknown, unknown)["comparable"] is True


@pytest.mark.parametrize("key", [
    "script_sha256", "pcm_sha256", "voice_versions_sha256",
    "generation_config_sha256", "condition_fingerprint",
])
@pytest.mark.parametrize("invalid", [None, "", "not-a-digest", "A" * 64, 123])
def test_identical_invalid_fingerprints_are_not_comparable(key, invalid):
    manifest = _stub_manifest()
    if invalid is None:
        del manifest["fingerprints"][key]
    else:
        manifest["fingerprints"][key] = invalid
    result = corpus.check_comparable_manifests(manifest, manifest)
    assert result["comparable"] is False
    assert f"{key}_invalid:a" in result["reasons"]
    assert f"{key}_invalid:b" in result["reasons"]


def test_valid_format_condition_fingerprint_must_match_components():
    base = _stub_manifest()
    stale = deepcopy(base)
    stale["fingerprints"]["condition_fingerprint"] = "0" * 64
    result = corpus.check_comparable_manifests(base, stale)
    assert result["comparable"] is False
    assert "condition_fingerprint_mismatch:b" in result["reasons"]
    assert corpus.check_comparable_manifests(stale, stale)["comparable"] is False
    assert corpus.check_comparable_manifests(base, base)["comparable"] is True


@pytest.mark.parametrize("metadata,reason", [
    ("generation_config", "generation_config_sha256_mismatch:b"),
    ("voice_versions", "voice_versions_sha256_mismatch:b"),
])
def test_stale_embedded_metadata_cannot_reuse_fingerprints(metadata, reason):
    base = _stub_manifest()
    stale = deepcopy(base)
    if metadata == "generation_config":
        stale["generation_config"]["speed"] += 1
    else:
        stale["voice_assignment"]["voice_versions"]["VoiceStaff"] = "2.0"
    result = corpus.check_comparable_manifests(base, stale)
    assert result["comparable"] is False
    assert reason in result["reasons"]
    assert corpus.check_comparable_manifests(base, base)["comparable"] is True


@pytest.mark.parametrize("metadata,reason", [
    ("generation_config", "generation_config_invalid:b"),
    ("voice_versions", "voice_versions_invalid:b"),
    ("voice_assignment", "voice_versions_invalid:b"),
    ("fingerprints", "script_sha256_invalid:b"),
])
@pytest.mark.parametrize("malformed", [None, "unavailable"])
def test_missing_or_malformed_manifest_metadata_is_not_comparable(metadata, reason, malformed):
    base = _stub_manifest()
    stale = deepcopy(base)
    fields = stale["voice_assignment"] if metadata == "voice_versions" else stale
    if malformed is None:
        del fields[metadata]
    else:
        fields[metadata] = malformed
    result = corpus.check_comparable_manifests(base, stale)
    assert result["comparable"] is False
    assert reason in result["reasons"]


@pytest.mark.parametrize(
    "exc",
    [
        KeyboardInterrupt("cancelled"),
        OSError(errno.ENOSPC, "No space left on device"),
        RuntimeError("unexpected_failure"),
    ],
)
def test_working_audio_always_deleted_on_cancel_enospc_or_exception(tmp_path, exc):
    assignment = _stub_voice_assignment()
    case = {
        "id": "stub-clean",
        "leading_silence_ms": 0,
        "trailing_silence_ms": 0,
        "turns": [
            {
                "utterance_id": "u1",
                "kind": "speech",
                "script_role": "薬剤師",
                "acoustic_speaker": "spk_staff",
                "text": "合成薬A",
                "gap_before_ms": 0,
                "overlap_ms": 0,
                "scorable": True,
                "keywords": [],
            }
        ],
    }

    seen_dirs: list[Path] = []

    def fail_on_ready(folder: Path, manifest: dict):
        seen_dirs.append(folder)
        assert (folder / "session.wav").exists()
        assert (folder / "manifest.json").exists()
        assert (folder.stat().st_mode & 0o777) == 0o700
        raise exc

    with pytest.raises(type(exc)):
        corpus.write_working_session(
            [case],
            assignment,
            lambda v, t: _tone_pcm(160, 100),
            work_root=tmp_path,
            on_ready=fail_on_ready,
        )

    assert len(seen_dirs) == 1
    assert not seen_dirs[0].exists()
    assert list(tmp_path.iterdir()) == []


def test_ci_never_invokes_system_say(monkeypatch, tmp_path):
    def forbid_say(*args, **kwargs):
        raise AssertionError("CI/test must never invoke /usr/bin/say")

    monkeypatch.setattr(subprocess, "run", forbid_say)
    monkeypatch.setattr(subprocess, "check_output", forbid_say)

    # Without installed_voices/list_voices_fn, validate_three_voices returns unexecuted without calling say.
    unexec = corpus.validate_three_voices(["V1", "V2", "V3"])
    assert unexec["ok"] is False
    assert unexec["reason"] == "voice_list_unavailable"

    # Full synthesis with stub render completes without touching /usr/bin/say.
    data, digest = corpus.load_diarization_corpus()
    assignment = _stub_voice_assignment()
    res = corpus.write_working_session(
        data["cases"][:2],
        assignment,
        lambda v, t: _tone_pcm(1600, 300),
        work_root=tmp_path,
        script_sha256=digest,
    )
    assert res["manifest"]["corpus_kind"] == "diarization_diagnostic"
    assert res["manifest"]["approval_eligible"] is False
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("target_seconds, count", [(1800, 2), (3600, 5)])
def test_the_last_cycle_that_does_not_fit_is_padded_to_the_target_length(target_seconds, count):
    case = {
        "id": "stub-uneven", "leading_silence_ms": 0, "trailing_silence_ms": 0,
        "turns": [{
            "utterance_id": "u1", "kind": "speech", "script_role": "薬剤師", "acoustic_speaker": "spk_staff",
            "text": "t", "gap_before_ms": 0, "overlap_ms": 0, "scorable": True, "keywords": [],
        }],
    }
    # 700秒の症例は30分に2回、60分に5回入る。最後の1件は途中で切らない。
    session = corpus.assemble_session(
        [case], _stub_voice_assignment(), lambda _v, _t: _tone_pcm(7000, 100), sample_rate=10,
        target_duration_seconds=target_seconds, repeat_for_duration=True,
    )
    manifest = session["manifest"]
    assert manifest["duration_seconds"] == target_seconds
    assert len(session["pcm"]) == target_seconds * 10 * 2
    assert manifest["playback_segment_count"] == count
    assert manifest["repeat_cycles"] == count - 1
    assert [u["end_sample"] for u in manifest["utterances"]] == [7000 * i for i in range(1, count + 1)]
    assert manifest["silences"][-1]["kind"] == "target_padding"
    assert session["pcm"][7000 * count * 2:] == bytes((target_seconds * 10 - 7000 * count) * 2)


def test_every_reference_quote_matches_its_position_in_the_script():
    data, _digest = corpus.load_diarization_corpus()
    refs = [(case, ref) for case in data["cases"] for fact in case.get("facts", []) for ref in fact["refs"]]
    assert refs
    for case, ref in refs:
        assert case["turns"][ref["turn"]]["text"][ref["start"]:ref["end"]] == ref["quote"], case["id"]


def _record_case(case_id: str, split: str, speaker: str, script: str) -> dict:
    return {
        "case_id": case_id,
        "split": split,
        "speaker_ids": [speaker],
        "script_sha256": script * 64,
        "pcm_sha256": "c" * 64,
        "ground_truth_sha256": "d" * 64,
    }


def _record(cases: list[dict]) -> dict:
    return corpus.build_evaluation_record(
        cases=cases, seed=1, critical_terms=["5mg"], drug_terms=["合成薬A"], exclusions=[],
        denominators={"cer": "ref_chars"}, tolerances={"critical_error_count_max": None},
    )


def test_evaluation_record_separates_splits_and_keys_each_contrast():
    tuning = _record_case("t1", "tuning", "spk1", "a")
    for clash in (_record_case("h1", "heldout", "spk1", "b"), _record_case("h1", "heldout", "spk2", "a")):
        with pytest.raises(ValueError, match="split_overlap"):
            _record([tuning, clash])
    record = _record([tuning, _record_case("h1", "heldout", "spk2", "b")])
    fixed = {"case_id": "h1", "engine": "engine_x", "beam": 1, "vad": "v1",
             "weights_sha256": "e" * 64, "settings_sha256": "f" * 64}
    keys = {corpus.compute_contrast_key(record, variant=v, **fixed) for v in corpus.CONTRAST_VARIANTS}
    assert len(keys) == len(corpus.CONTRAST_VARIANTS)
    with pytest.raises(ValueError, match="invalid_evaluation_record"):
        corpus.compute_contrast_key({**record, "seed": 2}, variant="no_interim", **fixed)


@pytest.mark.parametrize("broken", [{"speaker_ids": "spk1"}, {"script_sha256": ""}, {"case_id": ""}])
def test_evaluation_record_rejects_malformed_cases(broken):
    with pytest.raises(ValueError, match="invalid_evaluation_record"):
        _record([{**_record_case("t1", "tuning", "spk1", "a"), **broken}])


@pytest.mark.parametrize("broken", [{"beam": True}, {"vad": ""}, {"weights_sha256": ""}])
def test_contrast_key_rejects_missing_conditions(broken):
    record = _record([_record_case("t1", "tuning", "spk1", "a")])
    fixed = {"case_id": "t1", "variant": "no_interim", "engine": "engine_x", "beam": 1, "vad": "v1",
             "weights_sha256": "e" * 64, "settings_sha256": "f" * 64}
    with pytest.raises(ValueError, match="invalid_contrast_condition"):
        corpus.compute_contrast_key(record, **{**fixed, **broken})
