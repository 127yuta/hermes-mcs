"""VA18: 同一合成PCMによる段階別・全工程の音声逐次ベンチマーク実行器とCLI入口を検証する。"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import stat
import struct
import subprocess
import sys

import pytest

import homecare_audio_diarization_corpus as corpus
import homecare_audio_series_bench as bench
from mcs_util import payload_hash

REPO = Path(__file__).resolve().parents[2]
CLI_SCRIPT = REPO / "scripts" / "evaluation" / "compare_audio_backends.py"


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("compare_audio_backends_mod", CLI_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stub_render_clip(voice: str, text: str) -> bytes:
    """決定的な短尺 16kHz mono s16le PCM クリップを生成する（/usr/bin/say 非使用）。"""
    amp = 800 if "Staff" in voice else (1200 if "Patient" in voice else 1600)
    samples = max(1600, min(6400, len(text) * 200))
    return struct.pack(f"<{samples}h", *([amp] * samples))


def _make_fixed_pcm_synthesizer(*, duration_seconds: float = 10.0, salt: str = "v1"):
    """合成回数を数えつつ、固定合成台本から決定的な 16kHz PCM と正解時刻表を返す。"""
    calls: list[dict] = []

    def _synth(corpus_data, corpus_digest, voice_assignment, synth_opts):
        calls.append({
            "corpus_digest": corpus_digest,
            "voice_assignment": voice_assignment,
            "synth_opts": synth_opts,
        })
        sample_rate = corpus.SAMPLE_RATE
        total_samples = int(round(duration_seconds * sample_rate))
        amp = 500 + (sum(salt.encode("utf-8")) % 500)
        pcm = struct.pack(f"<{total_samples}h", *([amp] * total_samples))
        pcm_sha = hashlib.sha256(pcm).hexdigest()

        # 固定合成台本の先頭症例から実サンプル時刻表を組み立てる（会話本文は台本由来）。
        first_case = corpus_data["cases"][0]
        speech_turns = [t for t in first_case["turns"] if t.get("kind", "speech") == "speech"]
        utterances = []
        cursor = 8000  # 0.5s
        step = 16000   # 1.0s
        for idx, turn in enumerate(speech_turns):
            start_s = cursor
            end_s = min(total_samples - 1600, cursor + step)
            if end_s <= start_s:
                break
            utterances.append({
                "utterance_id": turn["utterance_id"],
                "case_id": first_case["id"],
                "turn_index": idx,
                "script_role": turn["script_role"],
                "acoustic_speaker": turn["acoustic_speaker"],
                "text": turn["text"],
                "start_sample": start_s,
                "end_sample": end_s,
                "duration_samples": end_s - start_s,
                "start_sec": start_s / sample_rate,
                "end_sec": end_s / sample_rate,
                "keywords": list(turn.get("keywords", [])),
                "short_response": bool(turn.get("short_response", False)),
                "has_overlap": False,
                "scorable": True,
            })
            cursor = end_s + 4000

        stats = corpus.recompute_ground_truth_stats(utterances, total_samples, sample_rate=sample_rate)
        manifest = {
            "corpus_kind": corpus.CORPUS_KIND,
            "corpus_version": corpus.CORPUS_VERSION,
            "approval_eligible": False,
            "synthetic": True,
            "sample_rate": sample_rate,
            "sample_width": corpus.SAMPLE_WIDTH,
            "channels": corpus.CHANNELS,
            "total_samples": total_samples,
            "duration_seconds": total_samples / sample_rate,
            "unique_case_ids": [first_case["id"]],
            "unique_case_count": 1,
            "fingerprints": {
                "script_sha256": corpus_digest,
                "pcm_sha256": pcm_sha,
                "condition_fingerprint": payload_hash({"script": corpus_digest, "pcm": pcm_sha, "salt": salt}),
            },
            "utterances": utterances,
            "unscored_regions": [],
            "recomputed_stats": stats,
        }
        return {"pcm": pcm, "manifest": manifest}

    return _synth, calls


def _default_plan(*, candidates=None, warm_repeats: int = 3, min_free_bytes: int = 1024, **extra) -> dict:
    return bench.build_series_plan(
        candidates=candidates if candidates is not None else bench.default_series_candidates(),
        device_profile={"arch": "arm64", "macos": "15.0", "memory_gb": 16, "device_policy": "auto_local"},
        chunking_version="chunk_v1",
        merge_version="turn_boundary_v1",
        warm_repeats=warm_repeats,
        min_free_bytes=min_free_bytes,
        **extra,
    )


def _ok_load_observer(*, latency_ms: float | None = 14.5, swap_bytes: int | None = 64 * 1024 * 1024):
    def _obs():
        return {
            "pressure": 1,
            "headroom_bytes": 4 * 1024**3,
            "swap_bytes": swap_bytes,
            "peak_rss_bytes": 256 * 1024**2,
            "normal_business_latency_ms": latency_ms,
            "llm_busy": False,
            "ocr_busy": False,
            "update_pending": False,
        }
    return _obs


def _hyp_from_baseline(baseline_asr_output: dict | None, diarizer_profile: str) -> list[dict]:
    if baseline_asr_output is not None:
        base_segs = baseline_asr_output["asr_segments"]
    else:
        base_segs = [
            {"utterance_id": "u1", "start_sec": 0.5, "end_sec": 1.5, "text": "合成薬Aは朝に0.5錠で続けられていますか。", "acoustic_speaker": "spk_staff"},
            {"utterance_id": "u2", "start_sec": 1.75, "end_sec": 2.75, "text": "はい。", "acoustic_speaker": "spk_patient"},
            {"utterance_id": "u3", "start_sec": 3.0, "end_sec": 4.0, "text": "朝の0.5錠は毎日見ています。5錠ではありません。", "acoustic_speaker": "spk_family"},
            {"utterance_id": "u4", "start_sec": 4.25, "end_sec": 5.25, "text": "ええ。", "acoustic_speaker": "spk_patient"},
        ]
    out = []
    for seg in base_segs:
        spk = "SPEAKER_00" if diarizer_profile == "none" else seg.get("acoustic_speaker", "SPEAKER_00")
        out.append({
            "start_sec": seg["start_sec"],
            "end_sec": seg["end_sec"],
            "speaker": spk,
            "text": seg["text"],
        })
    return out


def _make_baseline_asr_runner(*, fail: bool = False):
    calls: list[dict] = []

    def _run(ctx):
        calls.append({"pcm_sha256": ctx["pcm_sha256"], "duration_seconds": ctx["duration_seconds"]})
        if fail:
            return {"ok": False, "error_code": "audio_stage_failed"}
        return {
            "ok": True,
            "asr_segments": [
                {"utterance_id": "u1", "start_sec": 0.5, "end_sec": 1.5, "text": "合成薬Aは朝に0.5錠で続けられていますか。", "acoustic_speaker": "spk_staff"},
                {"utterance_id": "u2", "start_sec": 1.75, "end_sec": 2.75, "text": "はい。", "acoustic_speaker": "spk_patient"},
                {"utterance_id": "u3", "start_sec": 3.0, "end_sec": 4.0, "text": "朝の0.5錠は毎日見ています。5錠ではありません。", "acoustic_speaker": "spk_family"},
                {"utterance_id": "u4", "start_sec": 4.25, "end_sec": 5.25, "text": "ええ。", "acoustic_speaker": "spk_patient"},
            ],
            "aligned_words": [{"word": "合成薬A", "start_sec": 0.5, "end_sec": 0.9}],
            "elapsed_seconds": 0.75,
            "stage_timings_seconds": {"asr": 0.55, "align": 0.20},
        }

    return _run, calls


def test_single_pcm_synthesis_canonical_order_and_mode_separation(tmp_path):
    """同一入力を1度だけ合成し、規定順・段階別(ASR再利用)と全工程(非再利用)を分離実行する。"""
    # 意図的にシャッフルした候補順で計画を作成し、規定順へ整列されることを確かめる。
    default_cands = bench.default_series_candidates()
    shuffled = [
        default_cands[5],  # full_combination
        default_cands[2],  # fluidaudio_standard
        default_cands[4],  # asr_swap
        default_cands[0],  # none
        default_cands[3],  # fluidaudio_short_turn
        default_cands[1],  # pyannote_community_1
    ]
    plan = _default_plan(candidates=shuffled, warm_repeats=3)
    assert [c["candidate_id"] for c in plan["candidates"]] == [
        "none",
        "pyannote_community_1",
        "fluidaudio_standard",
        "fluidaudio_short_turn",
        "asr_swap_qwen3",
        "full_combo_qwen3_fluidaudio",
    ]

    synth, synth_calls = _make_fixed_pcm_synthesizer(duration_seconds=10.0)
    base_runner, base_calls = _make_baseline_asr_runner(fail=False)
    seen_runs: list[tuple[str, str, str, int, bool, str]] = []

    def _cand_runner(ctx):
        cand = ctx["candidate"]
        has_base = ctx["baseline_asr_output"] is not None
        seen_runs.append((
            cand["candidate_id"],
            ctx["mode"],
            ctx["trial_kind"],
            ctx["repeat_index"],
            has_base,
            ctx["pcm_sha256"],
        ))
        # diarization_stage のみ基準 ASR を再利用し、end_to_end は再利用しない。
        if ctx["mode"] == bench.MODE_DIARIZATION_STAGE:
            assert has_base is True
            timings = {"asr": None, "align": None, "diarize": 0.4, "merge": 0.1}
        else:
            assert has_base is False
            timings = {"asr": 0.6, "align": 0.2, "diarize": 0.3, "merge": 0.1}
        elapsed = 2.0 if ctx["trial_kind"] == "cold" else [1.0, 3.0, 2.0][ctx["repeat_index"] - 1]
        return {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], cand["diarizer_profile"]),
            "elapsed_seconds": elapsed,
            "stage_timings_seconds": timings,
            "host_load": {"peak_rss_bytes": 300 * 1024**2, "normal_business_latency_ms": 12.0},
        }

    result = bench.run_series(
        tmp_path,
        "run-order-001",
        plan,
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=_cand_runner,
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
        release_verifier=lambda: (True, None),
    )

    state = result["state"]
    summary = result["summary"]
    assert state["succeeded"] is True
    assert state["outcome"] == "completed"
    assert state["recovery_verified"] is True
    assert state["summary_saved"] is True
    assert state["diagnostic_only"] is True
    assert state["approval_eligible"] is False
    assert state["approval"] is None

    # 1 実行につき 1 回だけ合成、基準 ASR も 1 回だけ実行。
    assert len(synth_calls) == 1
    assert state["synthesis"]["synthesis_count"] == 1
    assert len(base_calls) == 1

    # 全 6 候補 × (cold 1 + warm 3) = 24 試行がすべて同一 PCM SHA-256 で規定順に実行された。
    assert len(seen_runs) == 24
    pcm_hashes = {row[5] for row in seen_runs}
    assert len(pcm_hashes) == 1
    assert base_calls[0]["pcm_sha256"] in pcm_hashes
    exec_order = []
    for row in seen_runs:
        if not exec_order or exec_order[-1] != row[0]:
            exec_order.append(row[0])
    assert exec_order == [
        "none",
        "pyannote_community_1",
        "fluidaudio_standard",
        "fluidaudio_short_turn",
        "asr_swap_qwen3",
        "full_combo_qwen3_fluidaudio",
    ]

    # 段階別と全工程のモード分離を確認。
    assert summary["modes"][bench.MODE_DIARIZATION_STAGE] == [
        "none",
        "pyannote_community_1",
        "fluidaudio_standard",
        "fluidaudio_short_turn",
    ]
    assert summary["modes"][bench.MODE_END_TO_END] == [
        "asr_swap_qwen3",
        "full_combo_qwen3_fluidaudio",
    ]
    for csum in summary["candidates"]:
        if csum["comparison_axis"]["mode"] == bench.MODE_DIARIZATION_STAGE:
            assert csum["comparison_axis"]["reuses_baseline_asr"] is True
            assert csum["baseline_asr_output_sha256"] == state["baseline_asr"]["output_sha256"]
            assert csum["warm_repeats"]["stage_timings_seconds"]["asr"]["median"] is None
        else:
            assert csum["comparison_axis"]["reuses_baseline_asr"] is False
            assert csum["baseline_asr_output_sha256"] is None
            assert csum["warm_repeats"]["stage_timings_seconds"]["asr"]["median"] == pytest.approx(0.6)

    # state.json / summary.json / plan.json の権限が 0600、作業ディレクトリは削除済み。
    run_dir = bench.run_dir_for(tmp_path, "run-order-001")
    for name in (bench.STATE_FILENAME, bench.PLAN_FILENAME, bench.SUMMARY_FILENAME):
        mode = stat.S_IMODE((run_dir / name).stat().st_mode)
        assert mode == 0o600
    assert not (run_dir / bench.WORK_DIRNAME).exists()


def test_render_fn_path_synthesizes_corpus_once_without_system_say(tmp_path):
    """render_fn 経路でも固定台本の各発話を1回ずつ合成して全候補で共有する。"""
    corpus_data, _ = corpus.load_diarization_corpus()
    expected_speech_turns = sum(
        1 for case in corpus_data["cases"] for t in case["turns"] if t.get("kind", "speech") == "speech"
    )
    render_calls = 0

    def _counting_render(voice: str, text: str) -> bytes:
        nonlocal render_calls
        render_calls += 1
        return _stub_render_clip(voice, text)

    cands = [bench.default_series_candidates()[0], bench.default_series_candidates()[4]]
    plan = _default_plan(
        candidates=cands,
        warm_repeats=1,
        voice_spec={"薬剤師": "VoiceStaff", "本人": "VoicePatient", "家族": "VoiceFamily"},
    )
    base_runner, _ = _make_baseline_asr_runner()

    result = bench.run_series(
        tmp_path,
        "run-render-once",
        plan,
        render_fn=_counting_render,
        installed_voices=["VoiceStaff", "VoicePatient", "VoiceFamily"],
        voice_versions={"VoiceStaff": "1.0", "VoicePatient": "1.0", "VoiceFamily": "1.0"},
        allow_system_say=False,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 1.0,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    assert result["state"]["succeeded"] is True
    assert result["state"]["synthesis"]["synthesis_count"] == 1
    assert render_calls == expected_speech_turns


def test_baseline_asr_failure_auto_excludes_dependent_diarization_candidates(tmp_path):
    """基準ASR失敗時、依存する分離比較候補は baseline_asr_failed で自動除外され、全工程候補のみ実行される。"""
    plan = _default_plan(warm_repeats=1)
    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, base_calls = _make_baseline_asr_runner(fail=True)
    executed_ids: list[str] = []

    def _cand_runner(ctx):
        executed_ids.append(ctx["candidate"]["candidate_id"])
        assert ctx["mode"] == bench.MODE_END_TO_END
        assert ctx["baseline_asr_output"] is None
        return {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(None, ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 1.5,
        }

    result = bench.run_series(
        tmp_path,
        "run-base-fail",
        plan,
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=_cand_runner,
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    state = result["state"]
    assert len(base_calls) == 1
    assert state["baseline_asr"]["status"] == "failed"
    assert state["outcome"] == "partial_failed"
    assert state["succeeded"] is False
    assert state["recovery_verified"] is True
    assert state["summary_saved"] is True

    by_id = {c["candidate_id"]: c for c in state["candidates"]}
    for dep_id in ("none", "pyannote_community_1", "fluidaudio_standard", "fluidaudio_short_turn"):
        assert by_id[dep_id]["status"] == "excluded"
        assert by_id[dep_id]["excluded_reason"] == "baseline_asr_failed"
    assert set(executed_ids) == {"asr_swap_qwen3", "full_combo_qwen3_fluidaudio"}
    assert by_id["asr_swap_qwen3"]["status"] == "completed"
    assert by_id["full_combo_qwen3_fluidaudio"]["status"] == "completed"


def test_unmeasurable_candidate_is_skipped_and_arbitrary_audio_input_rejected(tmp_path):
    """実測不可候補は除外し、任意音声ファイルパス指定は計画検査で必ず拒否する。"""
    with pytest.raises(ValueError, match="bad_plan"):
        bench.normalize_plan({
            "device_profile": {"arch": "arm64"},
            "audio_path": "/tmp/custom.wav",
            "candidates": bench.default_series_candidates()[:1],
        })
    with pytest.raises(ValueError, match="bad_plan"):
        bench.normalize_plan({
            "device_profile": {"arch": "arm64"},
            "corpus_path": "/tmp/other.json",
            "candidates": bench.default_series_candidates()[:1],
        })

    cands = [
        {**bench.default_series_candidates()[0], "measurable": True},
        {**bench.default_series_candidates()[1], "measurable": False, "unmeasurable_reason": "platform_unsupported"},
    ]
    plan = _default_plan(candidates=cands, warm_repeats=1)
    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, _ = _make_baseline_asr_runner()
    called: list[str] = []

    res = bench.run_series(
        tmp_path,
        "run-unmeasurable",
        plan,
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: (
            called.append(ctx["candidate"]["candidate_id"])
            or {"ok": True, "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "none"), "elapsed_seconds": 0.5}
        ),
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    assert called == ["none", "none"]
    by_id = {c["candidate_id"]: c for c in res["state"]["candidates"]}
    assert by_id["pyannote_community_1"]["status"] == "excluded"
    assert by_id["pyannote_community_1"]["excluded_reason"] == "platform_unsupported"
    assert res["state"]["succeeded"] is True


def test_midrun_failures_disk_full_pcm_mismatch_settings_change_and_summary_failure(tmp_path):
    """途中失敗・空き容量不足・PCM不一致・設定変更・集計書込のみ失敗・再起動で履歴が混ざらず未完が成功扱いにならない。"""
    synth, _ = _make_fixed_pcm_synthesizer(duration_seconds=10.0)
    base_runner, _ = _make_baseline_asr_runner()
    two_cands = [bench.default_series_candidates()[0], bench.default_series_candidates()[1]]

    # 0. 先行の正常完了ラン（以降の失敗ランや再起動でこの履歴が壊れないことを後で照合する）
    plan_ok = _default_plan(candidates=two_cands, warm_repeats=2)
    ok_res = bench.run_series(
        tmp_path,
        "run-good-baseline",
        plan_ok,
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 1.0,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    assert ok_res["state"]["succeeded"] is True
    good_summary_bytes = (bench.run_dir_for(tmp_path, "run-good-baseline") / bench.SUMMARY_FILENAME).read_bytes()

    # 1. 途中失敗（2候補目の warm 2回目で失敗）
    def _fail_midway(ctx):
        if ctx["candidate"]["candidate_id"] == "pyannote_community_1" and ctx["repeat_index"] == 2:
            return {"ok": False, "error_code": "audio_stage_failed"}
        return {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 1.0,
        }

    r_partial = bench.run_series(
        tmp_path,
        "run-mid-fail",
        _default_plan(candidates=two_cands, warm_repeats=3),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=_fail_midway,
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    assert r_partial["state"]["succeeded"] is False
    assert r_partial["state"]["outcome"] == "partial_failed"
    assert r_partial["state"]["recovery_verified"] is True
    assert r_partial["state"]["summary_saved"] is True
    py_sum = next(c for c in r_partial["summary"]["candidates"] if c["comparison_axis"]["candidate_id"] == "pyannote_community_1")
    assert py_sum["status"] == "failed"
    assert py_sum["warm_repeats"]["completed_count"] == 1
    assert py_sum["warm_repeats"]["unmeasured_count"] == 2

    # 2. 空き容量不足（2回目のチェック以降で disk_full）
    disk_checks = {"n": 0}

    def _disk_runs_low(_p):
        disk_checks["n"] += 1
        return 10 * 1024**3 if disk_checks["n"] <= 3 else 100

    r_disk = bench.run_series(
        tmp_path,
        "run-disk-low",
        _default_plan(candidates=two_cands, warm_repeats=2, min_free_bytes=1024 * 1024),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 1.0,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=_disk_runs_low,
    )
    assert r_disk["state"]["succeeded"] is False
    assert r_disk["state"]["outcome"] == "failed"
    assert r_disk["state"]["error_code"] == "disk_full"
    assert r_disk["state"]["recovery_verified"] is True

    # 3. PCM 不一致（試行途中で作業 PCM が改変された場合）
    def _tamper_pcm(cand, trial_kind, repeat_index, work_dir):
        if cand["candidate_id"] == "pyannote_community_1" and trial_kind == "cold":
            (work_dir / bench.PCM_FILENAME).write_bytes(b"\x01\x02" * 100)

    r_pcm = bench.run_series(
        tmp_path,
        "run-pcm-mismatch",
        _default_plan(candidates=two_cands, warm_repeats=1),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 1.0,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
        before_trial_hook=_tamper_pcm,
    )
    assert r_pcm["state"]["succeeded"] is False
    assert r_pcm["state"]["outcome"] == "aborted"
    assert r_pcm["state"]["error_code"] == "audio_entity_changed"
    assert r_pcm["state"]["recovery_verified"] is True

    # 4. 実行中の設定変更
    settings_checks = {"n": 0}

    def _settings_changed(_digest):
        settings_checks["n"] += 1
        return settings_checks["n"] <= 3

    r_cfg = bench.run_series(
        tmp_path,
        "run-settings-changed",
        _default_plan(candidates=two_cands, warm_repeats=1),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 1.0,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
        settings_verifier=_settings_changed,
    )
    assert r_cfg["state"]["succeeded"] is False
    assert r_cfg["state"]["outcome"] == "aborted"
    assert r_cfg["state"]["error_code"] == "settings_changed"

    # 5. 集計書込のみ失敗（recovery_verified=True と summary_saved=False を明確に分離記録）
    def _failing_summary_writer(_path, _payload):
        raise OSError("simulated summary write failure")

    r_sum_fail = bench.run_series(
        tmp_path,
        "run-summary-fail",
        _default_plan(candidates=two_cands[:1], warm_repeats=1),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "none"),
            "elapsed_seconds": 1.0,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
        summary_writer=_failing_summary_writer,
    )
    assert r_sum_fail["state"]["recovery_verified"] is True
    assert r_sum_fail["state"]["summary_saved"] is False
    assert r_sum_fail["state"]["summary_error_code"] == "llm_run_write_failed"
    assert r_sum_fail["state"]["outcome"] == "summary_write_failed"
    assert r_sum_fail["state"]["succeeded"] is False
    assert r_sum_fail["summary"] is None

    # 6. 比較終了後の再起動を模擬しても先行履歴が壊れず、完了済み run_id の再実行は拒否される。
    st_after = bench.get_run_status(tmp_path, "run-good-baseline", reconcile=True)
    assert st_after["succeeded"] is True
    assert st_after["outcome"] == "completed"
    assert (bench.run_dir_for(tmp_path, "run-good-baseline") / bench.SUMMARY_FILENAME).read_bytes() == good_summary_bytes
    with pytest.raises(ValueError, match="bad_phase"):
        bench.run_series(
            tmp_path,
            "run-good-baseline",
            plan_ok,
            pcm_synthesizer=synth,
            baseline_asr_runner=base_runner,
            candidate_runner=lambda ctx: {"ok": True, "hyp_segments": [], "elapsed_seconds": 1.0},
            load_observer=_ok_load_observer(),
            disk_free_fn=lambda _p: 10 * 1024**3,
        )


def test_production_active_and_approval_dirs_are_byte_identical(tmp_path):
    """比較実行中に本番 active.json と承認用 pending/・reports/・receipts/ が 1 バイトも変わらない。"""
    inf_root = tmp_path / "data" / "homecare_inference"
    v2_root = inf_root / "audio_v2"
    pending_dir = inf_root / "pending"
    reports_dir = v2_root / "reports"
    receipts_dir = v2_root / "receipts"
    for d in (pending_dir, reports_dir, receipts_dir):
        d.mkdir(parents=True, exist_ok=True)

    active_path = v2_root / "active.json"
    pending_file = pending_dir / "pending_item.json"
    report_file = reports_dir / ("a" * 64 + ".json")
    receipt_file = receipts_dir / ("a" * 64 + ".json")

    seeded = {
        active_path: b'{"contract":"core.visit_transcription_v2","sentinel":"active-untouched"}',
        pending_file: b'{"pending_id":"p-001","sentinel":"pending-untouched"}',
        report_file: b'{"report":"r-001","sentinel":"report-untouched"}',
        receipt_file: b'{"receipt":"rc-001","sentinel":"receipt-untouched"}',
    }
    for path, content in seeded.items():
        path.write_bytes(content)
        path.chmod(0o600)

    def _snapshot_tree(base: Path) -> dict[str, bytes]:
        return {
            p.relative_to(base).as_posix(): p.read_bytes()
            for p in sorted(base.rglob("*"))
            if p.is_file()
        }

    before = _snapshot_tree(inf_root)

    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, _ = _make_baseline_asr_runner()
    res = bench.run_series(
        tmp_path,
        "run-no-prod-mutation",
        _default_plan(warm_repeats=1),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 0.8,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    assert res["state"]["succeeded"] is True
    assert res["state"]["diagnostic_only"] is True
    assert res["state"]["approval_eligible"] is False
    assert res["summary"]["diagnostic_only"] is True
    assert res["summary"]["approval_eligible"] is False

    after = _snapshot_tree(inf_root)
    assert after == before


def test_crash_recovery_reconciles_own_orphans_without_deleting_other_run_work(tmp_path):
    """強制終了時の作業残りを起動時に照合・掃除し、別 run_id の作業物は 1 バイトも消さない。"""
    # 1. 強制終了された run-crashed を模擬（phase="running", ロック非保持, work/ に残存ファイルあり）
    crashed_dir = bench.run_dir_for(tmp_path, "run-crashed")
    crashed_work = crashed_dir / bench.WORK_DIRNAME
    crashed_work.mkdir(parents=True, mode=0o700)
    (crashed_work / bench.WORK_MANIFEST_FILENAME).write_text(
        json.dumps({"run_id": "run-crashed", "pid": 999999, "created_at": 1.0}),
        encoding="utf-8",
    )
    (crashed_work / bench.WORK_MANIFEST_FILENAME).chmod(0o600)
    (crashed_work / bench.PCM_FILENAME).write_bytes(b"\x00\x01" * 64)
    (crashed_work / "leftover.tmp").write_bytes(b"orphan")

    plan = _default_plan(candidates=bench.default_series_candidates()[:2], warm_repeats=1)
    bench.write_plan(tmp_path, "run-crashed", plan)
    crashed_state = bench._build_initial_state("run-crashed", plan, 100.0)
    crashed_state["phase"] = "running"
    crashed_state["candidates"][0]["status"] = "running"
    state_path = crashed_dir / bench.STATE_FILENAME
    state_path.write_text(json.dumps(crashed_state), encoding="utf-8")
    state_path.chmod(0o600)

    # 2. 別 run_id (run-other) の作業物を配置
    other_dir = bench.run_dir_for(tmp_path, "run-other")
    other_work = other_dir / bench.WORK_DIRNAME
    other_work.mkdir(parents=True, mode=0o700)
    other_manifest = other_work / bench.WORK_MANIFEST_FILENAME
    other_pcm = other_work / bench.PCM_FILENAME
    other_manifest_bytes = json.dumps({"run_id": "run-other", "pid": 888888, "created_at": 2.0}).encode("utf-8")
    other_pcm_bytes = b"\x05\x06" * 128
    other_manifest.write_bytes(other_manifest_bytes)
    other_manifest.chmod(0o600)
    other_pcm.write_bytes(other_pcm_bytes)
    other_pcm.chmod(0o600)

    # 3. 起動時復元を実行（run-crashed のみ対象）
    recovered = bench.reconcile_run(tmp_path, "run-crashed", release_verifier=lambda: (True, None))
    assert recovered["phase"] == "finished"
    assert recovered["outcome"] == "interrupted"
    assert recovered["interrupted"] is True
    assert recovered["succeeded"] is False
    assert recovered["recovery_verified"] is True
    assert recovered["orphan_cleanup_performed"] is True
    assert recovered["cleaned_artifacts_count"] >= 3
    assert recovered["candidates"][0]["status"] == "interrupted"
    assert not crashed_work.exists()

    # 別 run_id の作業物は完全に無傷
    assert other_work.exists()
    assert other_manifest.read_bytes() == other_manifest_bytes
    assert other_pcm.read_bytes() == other_pcm_bytes

    # 4. 新規 run_id を起動しても run-other の作業物は一切消されない
    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, _ = _make_baseline_asr_runner()
    new_res = bench.run_series(
        tmp_path,
        "run-fresh-sibling",
        _default_plan(candidates=bench.default_series_candidates()[:1], warm_repeats=1),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "none"),
            "elapsed_seconds": 0.5,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    assert new_res["state"]["succeeded"] is True
    assert other_pcm.read_bytes() == other_pcm_bytes

    # 5. work_manifest の run_id が別 ID を指している場合は誤削除を拒否し recovery_verified=False にする
    mismatch_dir = bench.run_dir_for(tmp_path, "run-mismatch-manifest")
    mismatch_work = mismatch_dir / bench.WORK_DIRNAME
    mismatch_work.mkdir(parents=True, mode=0o700)
    (mismatch_work / bench.WORK_MANIFEST_FILENAME).write_text(
        json.dumps({"run_id": "foreign-run-id", "pid": 123, "created_at": 1.0}),
        encoding="utf-8",
    )
    (mismatch_work / bench.WORK_MANIFEST_FILENAME).chmod(0o600)
    mismatch_state = bench._build_initial_state("run-mismatch-manifest", plan, 100.0)
    mismatch_state["phase"] = "running"
    (mismatch_dir / bench.STATE_FILENAME).write_text(json.dumps(mismatch_state), encoding="utf-8")
    (mismatch_dir / bench.STATE_FILENAME).chmod(0o600)

    bad_rec = bench.reconcile_run(tmp_path, "run-mismatch-manifest", release_verifier=lambda: (True, None))
    assert bad_rec["recovery_verified"] is False
    assert bad_rec["recovery_required"] is True
    assert bad_rec["succeeded"] is False
    assert mismatch_work.exists()


def test_cold_warm_median_max_rtf_missing_none_and_condition_key_matching(tmp_path):
    """初回+反復3回の中央値/最大・実RTF・欠測None(0に丸めない)・同一条件キー一致/不一致を検証する。"""
    synth, _ = _make_fixed_pcm_synthesizer(duration_seconds=10.0)
    base_runner, _ = _make_baseline_asr_runner()
    plan = _default_plan(candidates=bench.default_series_candidates()[:2], warm_repeats=3)

    # none は確定値、pyannote_community_1 は欠測（elapsed_seconds=None, latency=None, swap=None）を返す。
    def _runner(ctx):
        cid = ctx["candidate"]["candidate_id"]
        if cid == "none":
            el = 2.5 if ctx["trial_kind"] == "cold" else [1.0, 4.0, 2.0][ctx["repeat_index"] - 1]
            lat = 20.0 if ctx["trial_kind"] == "cold" else [10.0, 30.0, 15.0][ctx["repeat_index"] - 1]
            return {
                "ok": True,
                "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "none"),
                "elapsed_seconds": el,
                "stage_timings_seconds": {"asr": None, "align": None, "diarize": el * 0.5, "merge": 0.1},
                "host_load": {"peak_rss_bytes": 200 * 1024**2, "normal_business_latency_ms": lat},
            }
        return {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "pyannote_community_1"),
            "elapsed_seconds": None,
            "stage_timings_seconds": {"asr": None, "align": None, "diarize": None, "merge": None},
            "host_load": {"peak_rss_bytes": None, "normal_business_latency_ms": None},
        }

    def _missing_load_observer():
        return {
            "pressure": None,
            "headroom_bytes": None,
            "swap_bytes": None,
            "peak_rss_bytes": None,
            "normal_business_latency_ms": None,
        }

    res = bench.run_series(
        tmp_path,
        "run-metrics-001",
        plan,
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=_runner,
        load_observer=_missing_load_observer,
        disk_free_fn=lambda _p: 10 * 1024**3,
        strict_resource_guard=False,
    )
    summary = res["summary"]
    assert res["state"]["succeeded"] is True

    none_sum = summary["candidates"][0]
    assert none_sum["cold"]["elapsed_seconds"] == pytest.approx(2.5)
    assert none_sum["cold"]["real_rtf"] == pytest.approx(0.25)
    assert none_sum["warm_repeats"]["planned_count"] == 3
    assert none_sum["warm_repeats"]["completed_count"] == 3
    assert none_sum["warm_repeats"]["elapsed_seconds"]["median"] == pytest.approx(2.0)
    assert none_sum["warm_repeats"]["elapsed_seconds"]["max"] == pytest.approx(4.0)
    assert none_sum["warm_repeats"]["real_rtf"]["median"] == pytest.approx(0.2)
    assert none_sum["warm_repeats"]["real_rtf"]["max"] == pytest.approx(0.4)
    assert none_sum["warm_repeats"]["stage_timings_seconds"]["diarize"]["median"] == pytest.approx(1.0)
    assert none_sum["warm_repeats"]["stage_timings_seconds"]["diarize"]["max"] == pytest.approx(2.0)
    assert none_sum["warm_repeats"]["stage_timings_seconds"]["asr"]["median"] is None
    assert none_sum["warm_repeats"]["host_load"]["normal_business_latency_ms"]["median"] == pytest.approx(15.0)
    assert none_sum["warm_repeats"]["host_load"]["normal_business_latency_ms"]["max"] == pytest.approx(30.0)
    assert none_sum["warm_repeats"]["host_load"]["swap_growth_bytes_max"] is None

    # 欠測は 0 や 0.0 に丸められず None のまま保持される。
    miss_sum = summary["candidates"][1]
    assert miss_sum["cold"]["elapsed_seconds"] is None
    assert miss_sum["cold"]["real_rtf"] is None
    assert miss_sum["warm_repeats"]["elapsed_seconds"]["median"] is None
    assert miss_sum["warm_repeats"]["elapsed_seconds"]["max"] is None
    assert miss_sum["warm_repeats"]["real_rtf"]["median"] is None
    assert miss_sum["warm_repeats"]["real_rtf"]["max"] is None
    assert miss_sum["warm_repeats"]["stage_timings_seconds"]["diarize"]["median"] is None
    assert miss_sum["warm_repeats"]["host_load"]["memory_pressure_max"] is None
    assert miss_sum["warm_repeats"]["host_load"]["peak_rss_bytes_max"] is None
    assert miss_sum["warm_repeats"]["host_load"]["normal_business_latency_ms"]["median"] is None
    assert miss_sum["duration_basis"]["projected_30m_seconds_warm_median"] is None

    # 同一条件キーの一致・不一致検証（6軸すべてを個別に検証）
    fixed = summary["fixed_conditions"]
    ck_cold = bench.compute_condition_key(
        pcm_sha256=fixed["pcm_sha256"],
        ground_truth_sha256=fixed["ground_truth_sha256"],
        chunking_version=fixed["chunking_version"],
        merge_version=fixed["merge_version"],
        device_profile=fixed["device_profile"],
        trial_kind="cold",
    )
    ck_warm = bench.compute_condition_key(
        pcm_sha256=fixed["pcm_sha256"],
        ground_truth_sha256=fixed["ground_truth_sha256"],
        chunking_version=fixed["chunking_version"],
        merge_version=fixed["merge_version"],
        device_profile=fixed["device_profile"],
        trial_kind="warm",
    )
    assert ck_cold == none_sum["condition_keys"]["cold"]
    assert ck_warm == none_sum["condition_keys"]["warm"]
    assert ck_cold != ck_warm

    # 同条件は一致
    compat_same = bench.check_condition_compatibility(fixed, dict(fixed), trial_kind_a="warm", trial_kind_b="warm")
    assert compat_same["comparable"] is True
    assert compat_same["mismatches"] == []

    # 各軸 1 項目でも異なれば不一致
    for field, alt in (
        ("pcm_sha256", "0" * 64),
        ("ground_truth_sha256", "1" * 64),
        ("chunking_version", "chunk_v2"),
        ("merge_version", "turn_boundary_v2"),
        ("device_profile", {**fixed["device_profile"], "memory_gb": 32}),
    ):
        altered = {**fixed, field: alt}
        compat_diff = bench.check_condition_compatibility(fixed, altered, trial_kind_a="warm", trial_kind_b="warm")
        assert compat_diff["comparable"] is False
        assert field in compat_diff["mismatches"]
        assert compat_diff["condition_key_a"] != compat_diff["condition_key_b"]

    compat_trial = bench.check_condition_compatibility(fixed, dict(fixed), trial_kind_a="cold", trial_kind_b="warm")
    assert compat_trial["comparable"] is False
    assert compat_trial["mismatches"] == ["trial_kind"]


def test_cancel_and_precheck_deferrals(tmp_path):
    """実行中の cancel 要求・ホスト負荷超過・前工程未解放が安全に停止・保留される。"""
    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, _ = _make_baseline_asr_runner()
    cands = bench.default_series_candidates()[:2]

    # 1. cancel マーカーによる途中停止
    def _cancel_on_second(cand, trial_kind, repeat_index, _work_dir):
        if cand["candidate_id"] == "pyannote_community_1" and trial_kind == "cold":
            bench.request_cancel(tmp_path, "run-cancel-mid")

    r_cancel = bench.run_series(
        tmp_path,
        "run-cancel-mid",
        _default_plan(candidates=cands, warm_repeats=1),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
            "elapsed_seconds": 0.5,
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
        before_trial_hook=_cancel_on_second,
    )
    assert r_cancel["state"]["outcome"] == "cancelled"
    assert r_cancel["state"]["cancel_requested"] is True
    assert r_cancel["state"]["error_code"] == "audio_cancelled"
    assert r_cancel["state"]["succeeded"] is False
    assert r_cancel["state"]["recovery_verified"] is True

    # 2. 前工程未解放時は次工程へ進まず recovery_verified=False
    r_rel = bench.run_series(
        tmp_path,
        "run-release-pending",
        _default_plan(candidates=cands[:1], warm_repeats=1),
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {"ok": True, "hyp_segments": [], "elapsed_seconds": 0.5},
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
        release_verifier=lambda: (False, "audio_release_pending"),
    )
    assert r_rel["state"]["outcome"] == "deferred"
    assert r_rel["state"]["error_code"] == "audio_release_pending"
    assert r_rel["state"]["recovery_verified"] is False
    assert r_rel["state"]["recovery_required"] is True
    assert r_rel["state"]["succeeded"] is False


def test_cli_entrypoint_contract_and_no_path_or_transcript_leak(tmp_path, capsys):
    """compare_audio_backends.py の series / status / cancel 契約と出力非漏洩を検証する。"""
    cli = _load_cli_module()
    plan = _default_plan(candidates=bench.default_series_candidates()[:2], warm_repeats=1)
    plan_file = tmp_path / "series_plan.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    plan_file.chmod(0o600)

    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, _ = _make_baseline_asr_runner()

    rc = cli.main(
        ["series", "cli-run-01", "--root", str(tmp_path), "--plan", str(plan_file)],
        runner_overrides={
            "pcm_synthesizer": synth,
            "baseline_asr_runner": base_runner,
            "candidate_runner": lambda ctx: {
                "ok": True,
                "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
                "elapsed_seconds": 0.5,
            },
            "load_observer": _ok_load_observer(),
            "disk_free_fn": lambda _p: 10 * 1024**3,
        },
    )
    captured = capsys.readouterr()
    assert rc == cli.EXIT_OK
    assert str(tmp_path) not in captured.out
    assert str(tmp_path) not in captured.err
    assert "合成薬A" not in captured.out
    assert "合成薬A" not in captured.err
    out_doc = json.loads(captured.out)
    assert out_doc["ok"] is True
    assert out_doc["run_id"] == "cli-run-01"
    assert out_doc["diagnostic_only"] is True
    assert out_doc["approval_eligible"] is False
    assert out_doc["recovery_verified"] is True
    assert out_doc["summary_saved"] is True

    # 別プロセス subprocess 起動で status / cancel / 不正オーディオ引数拒否を検証する。
    st_proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "status", "cli-run-01", "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert st_proc.returncode == cli.EXIT_OK
    assert str(tmp_path) not in st_proc.stdout
    assert str(tmp_path) not in st_proc.stderr
    assert "合成薬A" not in st_proc.stdout
    st_doc = json.loads(st_proc.stdout)
    assert st_doc["ok"] is True
    assert st_doc["succeeded"] is True

    cn_proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "cancel", "cli-run-01", "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert cn_proc.returncode == cli.EXIT_OK
    assert str(tmp_path) not in cn_proc.stdout
    assert str(tmp_path) not in cn_proc.stderr
    cn_doc = json.loads(cn_proc.stdout)
    assert cn_doc["ok"] is True
    assert cn_doc["cancel_requested"] is True

    # 任意音声ファイルパス引数は受け付けず、パス文字列もエラー出力へ漏らさない。
    bad_proc = subprocess.run(
        [sys.executable, str(CLI_SCRIPT), "series", "cli-run-02", "--root", str(tmp_path), "--audio", "/tmp/evil.wav"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert bad_proc.returncode == cli.EXIT_REFUSED
    assert "/tmp/evil.wav" not in bad_proc.stderr
    assert str(tmp_path) not in bad_proc.stderr
    err_doc = json.loads(bad_proc.stderr)
    assert err_doc["ok"] is False
    assert err_doc["error_code"] == "bad_arguments"


def test_host_lock_exclusion_recovery_recheck_and_public_sanitization(tmp_path):
    """ホスト排他・復元待ち再評価・エラー/表示名/機器情報の公開サニタイズを検証する。"""
    import fcntl
    import homecare_audio_locks as audio_locks

    # 1. 表示名や機器情報にパス・秘密値を含む計画は拒否される。
    bad_cands = bench.default_series_candidates()[:1]
    bad_cands[0]["display_name"] = "候補 /Users/secret/model.bin"
    with pytest.raises(ValueError, match="bad_plan"):
        _default_plan(candidates=bad_cands, warm_repeats=0)
    with pytest.raises(ValueError, match="bad_plan"):
        bench.build_series_plan(
            candidates=bench.default_series_candidates()[:1],
            device_profile={"host": "/Users/secret/path"},
            warm_repeats=0,
        )

    # 2. 別 run がホスト排他を保持している間は別 run_id でも保留される。
    plan = _default_plan(candidates=bench.default_series_candidates()[:1], warm_repeats=0)
    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, _ = _make_baseline_asr_runner()
    host_lock_path = tmp_path / "data" / audio_locks.AUDIO_HOST_LOCK_NAME
    host_lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(host_lock_path, "wb") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            res_busy = bench.run_series(
                tmp_path,
                "run-host-busy",
                plan,
                pcm_synthesizer=synth,
                baseline_asr_runner=base_runner,
                candidate_runner=lambda ctx: {
                    "ok": True,
                    "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
                },
                load_observer=_ok_load_observer(),
                disk_free_fn=lambda _p: 10 * 1024**3,
            )
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    assert res_busy["state"]["outcome"] == "deferred"
    assert res_busy["state"]["error_code"] == audio_locks.DEFER_BUSY
    assert res_busy["state"]["succeeded"] is False

    # 3. ランナーが秘密値・パス混入の error_code を返しても公開状態には既知コードのみ出す。
    res_leak = bench.run_series(
        tmp_path,
        "run-sanitize-err",
        plan,
        pcm_synthesizer=synth,
        baseline_asr_runner=lambda _ctx: {"ok": False, "error_code": "/Users/secret/hf_1234567890 failed"},
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
    )
    pub = bench.public_status_view(res_leak["state"])
    serialized = json.dumps(pub, ensure_ascii=False)
    assert "/Users/secret" not in serialized
    assert "hf_1234567890" not in serialized
    assert pub["baseline_asr"]["error_code"] == "audio_stage_failed"

    # 4. finished + recovery_required=True の run を reconcile_run で再評価して復旧できる。
    res_unrel = bench.run_series(
        tmp_path,
        "run-recheck-recovery",
        plan,
        pcm_synthesizer=synth,
        baseline_asr_runner=base_runner,
        candidate_runner=lambda ctx: {
            "ok": True,
            "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], ctx["candidate"]["diarizer_profile"]),
        },
        load_observer=_ok_load_observer(),
        disk_free_fn=lambda _p: 10 * 1024**3,
        release_verifier=lambda: (False, "audio_release_pending"),
    )
    assert res_unrel["state"]["phase"] == "finished"
    assert res_unrel["state"]["recovery_required"] is True
    assert res_unrel["state"]["recovery_verified"] is False
    rechecked = bench.reconcile_run(tmp_path, "run-recheck-recovery", release_verifier=lambda: (True, None))
    assert rechecked["recovery_verified"] is True
    assert rechecked["recovery_required"] is False
    assert rechecked["succeeded"] is False


def test_default_benchmarks_and_baseline_use_registered_asr_and_aligner(tmp_path, monkeypatch):
    import homecare_audio_asr as asr
    import homecare_audio_pipeline as pipeline
    import homecare_audio_registry as registry
    from test_visit_audio_registry import _make_entry, _write_registry

    method = asr.BASELINE_CANDIDATE_ID
    aligner = asr.ALIGNER_FIXED_SPEC["aligner_id"]

    def entry(name, *, recognize=method, align=aligner, diarize="none"):
        return _make_entry(tmp_path, entry_id=name, generation_id=name, asr_method=recognize,
                           quantization="fp16", weights_bytes=b"synth-asr-weights-fp16",
                           aligner_method=align, diarizer_method=diarize)

    short = entry("short", diarize="fluidaudio_diarizer")
    short["diarizer"]["thresholds"] = {"step_ratio": 0.1, "min_duration_s": 0.0}
    _write_registry(tmp_path, [
        entry("wrong-aligner", align="none"), entry("wrong-asr", recognize="mlx_whisper"),
        entry("matching"), short,
    ])
    installed = registry.inspect(tmp_path, macos_version="15.0", arch="arm64")
    assert all(c.status == registry.STATUS_AVAILABLE for c in installed.candidates)
    monkeypatch.setattr(registry, "inspect", lambda *_args, **_kwargs: installed)
    used = []

    def run_stage(_root, stage, cand, *, total_samples, **kwargs):
        used.append((cand.generation_id, stage))
        bounds = {"start_sample": 0, "end_sample": total_samples}
        if stage == "asr":
            return pipeline.StageOutput([{"n": 0, "text": "合成", **bounds}])
        if stage == "align":
            assert kwargs["asr_rows"][0]["text"] == "合成"
            return pipeline.StageOutput([{"word_index": 0, "segment_n": 0, "char_start": 0, "char_end": 2,
                                         "status": "aligned", **bounds}])
        return pipeline.StageOutput([{"speaker_label": "S1", **bounds}])

    monkeypatch.setattr(pipeline, "run_candidate_stage", run_stage)
    baseline, measure = bench.build_default_runners(tmp_path)
    ctx = {"pcm_bytes": b"\x05\x00" * 16000, "sample_rate": 16000, "work_dir": tmp_path}
    profiles = {"asr_profile": method, "aligner_profile": aligner}
    plan = _default_plan(baseline_asr=profiles)
    assert baseline({**ctx, "baseline_asr": plan["baseline_asr"]})["ok"]
    assert used == [("matching", "asr"), ("matching", "align")]
    used.clear()
    missing = {**profiles, "aligner_profile": "ctc_aligner"}
    assert baseline({**ctx, "baseline_asr": missing}) == {"ok": False, "error_code": "not_available"}
    assert used == []

    swap, combo = [c for c in plan["candidates"] if c["mode"] == bench.MODE_END_TO_END]
    for candidate, generation, stages in (
        (swap, "matching", ["asr", "align"]), (combo, "short", ["asr", "align", "diarize"]),
    ):
        used.clear()
        assert measure({**ctx, "candidate": candidate, "mode": bench.MODE_END_TO_END})["ok"]
        assert used == [(generation, stage) for stage in stages]
    # 指紋があっても、計画に明記した時刻補正を持たない構成は使わない。
    used.clear()
    conflict = {**swap, "config_digest": installed.candidates[0].config_digest}
    assert measure({**ctx, "candidate": conflict, "mode": bench.MODE_END_TO_END})["error_code"] == "not_available"
    assert used == []

    # 過去の台帳が利用可とした構成でも、方式名と設定の矛盾を指紋で見逃さない。
    matching, short_turn = installed.candidates[2:]
    for bad in ({"mode": "streaming"}, {"preserve_overlap": False}):
        with monkeypatch.context() as patch:
            thresholds = short_turn.diarizer["thresholds"]
            patch.setitem(short_turn.diarizer, "thresholds", {**thresholds, **bad})
            custom = {**combo, "config_digest": short_turn.config_digest, "diarizer_profile": "fluidaudio_diarizer"}
            for invalid in (combo, custom):
                assert measure({**ctx, "candidate": invalid, "mode": bench.MODE_END_TO_END})["error_code"] == "not_available"
    for candidate in (matching, short_turn):
        monkeypatch.setitem(candidate.asr, "quantization", "q4")
    assert baseline({**ctx, "baseline_asr": profiles}) == {"ok": False, "error_code": "not_available"}
    for invalid in (swap, {**swap, "config_digest": matching.config_digest}):
        assert measure({**ctx, "candidate": invalid, "mode": bench.MODE_END_TO_END})["error_code"] == "not_available"
    assert used == []


def test_default_runner_measures_only_the_planned_configuration(tmp_path, monkeypatch):
    import types

    import homecare_audio_isolation as isolation
    import homecare_audio_pipeline as pipeline
    import homecare_audio_registry as registry

    def _entry(digest, diarizer, thresholds=None):
        return types.SimpleNamespace(
            config_digest=digest * 64, status=registry.STATUS_AVAILABLE,
            asr={"method": "mlx_whisper"}, aligner={"method": "none"},
            diarizer={"method": diarizer, "thresholds": thresholds or {}},
            merge_rule={"rule": "overlap_weighted", "version": "1.0", "params": {}}, device_policy="metal",
        )

    installed = [
        _entry("a", "pyannote_local"),
        _entry("b", "fluidaudio_diarizer", {"step_ratio": 0.2, "min_duration_s": 1.0}),
    ]
    monkeypatch.setattr(registry, "inspect", lambda *_args, **_kwargs: types.SimpleNamespace(
        registry_broken=False, registry_present=True, candidates=tuple(installed)))
    monkeypatch.setattr(pipeline, "_generation_stage_command", lambda _root, _stage, cand: [cand.config_digest])
    used = []

    def _run_stage(_stage, _pcm, total_samples, argv, **_kwargs):
        used.append(argv[0][0])
        return [{"start_sample": 0, "end_sample": total_samples, "speaker_label": "S1"}], 0

    monkeypatch.setattr(isolation, "run_stage", _run_stage)
    _baseline, run_candidate = bench.build_default_runners(tmp_path)

    def _measure(profile, digest=None):
        used.clear()
        raw = {"candidate_id": profile, "mode": bench.MODE_DIARIZATION_STAGE, "diarizer_profile": profile}
        if digest is not None:
            raw["config_digest"] = digest * 64
        result = run_candidate({
            "candidate": bench._normalize_candidate(raw), "mode": bench.MODE_DIARIZATION_STAGE,
            "pcm_bytes": b"\x00\x00" * 16000, "sample_rate": 16000, "work_dir": tmp_path,
            "baseline_asr_output": {"asr_segments": [{"n": 0, "start_sec": 0.0, "end_sec": 1.0, "text": "合成"}]},
        })
        return result["ok"], result.get("error_code"), list(used)

    unavailable = (False, "not_available", [])
    assert _measure("fluidaudio_standard", "b") == (True, None, ["b"])
    assert _measure("fluidaudio_short_turn", "b") == unavailable
    assert _measure("none", "b") == unavailable
    # 指定した構成が台帳に無いときは、同じ方式の別の構成でも代わりに測定しない。
    assert _measure("pyannote_community_1", "c") == unavailable
    # 識別値の指定が無いときは、方式と設定値が一致する構成が1つだけのときに測定する。
    assert _measure("pyannote_community_1") == (True, None, ["a"])
    assert _measure("fluidaudio_standard") == (True, None, ["b"])
    assert _measure("fluidaudio_short_turn") == unavailable
    installed.append(_entry("d", "pyannote_local"))
    assert _measure("pyannote_community_1") == unavailable

    # 同時に話した2人は、「overlap」という別の1人ではなく、2人として採点へ渡す。
    monkeypatch.setattr(isolation, "run_stage", lambda _stage, _pcm, total, _argv, **_kw: (
        [{"start_sample": 0, "end_sample": total, "speaker_label": label} for label in ("S1", "S2")], 0))
    raw = {"candidate_id": "both", "mode": bench.MODE_DIARIZATION_STAGE, "diarizer_profile": "fluidaudio_standard"}
    result = run_candidate({
        "candidate": bench._normalize_candidate(raw), "mode": bench.MODE_DIARIZATION_STAGE,
        "pcm_bytes": b"\x00\x00" * 16000, "sample_rate": 16000, "work_dir": tmp_path,
        "baseline_asr_output": {"asr_segments": [{"n": 0, "start_sec": 0.0, "end_sec": 1.0, "text": "合成"}]},
    })
    ref = [{"speaker": who, "start_sec": 0.0, "end_sec": 1.0, "text": text} for who, text in (("A", "合成"), ("B", ""))]
    scored = bench.diar_score.score_diarization_recording(ref, result["hyp_segments"])
    assert scored["der"]["der"] == 0.0
    assert scored["overlap"]["recall"] == 1.0
    assert scored["speaker_count"]["hyp_speaker_count"] == 2


def _run_one_candidate(root, run_id, candidate_runner):
    synth, _ = _make_fixed_pcm_synthesizer()
    base_runner, _ = _make_baseline_asr_runner()
    return bench.run_series(
        root, run_id, _default_plan(candidates=bench.default_series_candidates()[:1], warm_repeats=0),
        pcm_synthesizer=synth, baseline_asr_runner=base_runner, candidate_runner=candidate_runner,
        load_observer=_ok_load_observer(), disk_free_fn=lambda _p: 10 * 1024**3,
    )


def test_the_work_area_stays_until_the_recorded_child_is_gone(tmp_path, monkeypatch):
    child = 987654
    alive = {child}
    monkeypatch.setattr(bench, "_is_pgid_alive", lambda pgid: pgid in alive)

    def _leave_a_child(ctx):
        ctx["on_child"](child)
        return {"ok": True, "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "none")}

    state = _run_one_candidate(tmp_path, "run-left-child", _leave_a_child)["state"]
    manifest = bench.run_dir_for(tmp_path, "run-left-child") / bench.WORK_DIRNAME / bench.WORK_MANIFEST_FILENAME
    assert json.loads(manifest.read_text(encoding="utf-8"))["child_pgid"] == child
    assert (state["recovery_verified"], state["recovery_required"]) == (False, True)
    # 残っている間は、何度確かめても作業領域を消さず、復帰済みにしない。
    assert bench.reconcile_run(tmp_path, "run-left-child")["recovery_verified"] is False
    assert manifest.exists()
    alive.clear()
    assert bench.reconcile_run(tmp_path, "run-left-child")["recovery_verified"] is True
    assert not manifest.exists()


def test_a_failure_of_the_first_state_save_releases_the_locks(tmp_path, monkeypatch):
    original = bench._write_private_json_atomic

    def _fail_state(path, *args, **kwargs):
        if Path(path).name == bench.STATE_FILENAME:
            raise OSError("synthetic save failure")
        return original(path, *args, **kwargs)

    def _measure(ctx):
        return {"ok": True, "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "none")}

    with monkeypatch.context() as patched:
        patched.setattr(bench, "_write_private_json_atomic", _fail_state)
        with pytest.raises(OSError, match="synthetic save failure"):
            _run_one_candidate(tmp_path, "run-first-save", _measure)
    assert _run_one_candidate(tmp_path, "run-first-save", _measure)["state"]["succeeded"] is True


def test_engine_candidates_run_the_full_pipeline_without_baseline_reuse():
    plan = bench.build_series_plan(
        candidates=bench.engine_series_candidates("engine_x", diarizer_profiles=("none", "fluidaudio_short_turn")),
        device_profile="synthetic_ci",
    )
    assert [c["candidate_id"] for c in plan["candidates"]] == [
        "e2e:engine_x:none", "e2e:engine_x:fluidaudio_short_turn",
    ]
    assert all(c["asr_profile"] == "engine_x" for c in plan["candidates"])
    assert not any(c["depends_on_baseline_asr"] or c["reuses_baseline_asr"] for c in plan["candidates"])
    for engine in ("baseline_asr", "", "a b"):
        with pytest.raises(ValueError, match="bad_plan"):
            bench.engine_series_candidates(engine)


def test_engine_candidates_reject_empty_profiles_and_oversized_names():
    for engine, profiles in (("engine_x", ()), ("e" * 60, ("none",))):
        with pytest.raises(ValueError, match="bad_plan"):
            bench.engine_series_candidates(engine, diarizer_profiles=profiles)


def test_summary_records_asr_source_and_independent_checks(tmp_path):
    def _measure(ctx):
        return {"ok": True, "hyp_segments": _hyp_from_baseline(ctx["baseline_asr_output"], "none")}

    _run_one_candidate(tmp_path, "run-asr-source", _measure)
    cand = bench.read_summary(tmp_path, "run-asr-source")["candidates"][0]
    assert cand["asr_source"] == "baseline_reused"
    assert set(cand["representative_score"]["critical_terms"]["independent_checks"]) == {
        "unspoken_quantity", "negation_mismatch", "correction_order_mismatch", "speaker_final_value_mismatch",
    }
