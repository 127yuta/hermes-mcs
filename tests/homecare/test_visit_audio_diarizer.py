"""VA09（pyannote Community-1）と VA10（FluidAudio Offline）のオフライン話者分離アダプターを合成スタブで検証する。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
from typing import Any

import pytest

import homecare_audio_diarizer as diar
import homecare_audio_isolation as iso

SR = diar.SAMPLE_RATE


def _pcm(seconds: float) -> bytes:
    samples = int(round(seconds * SR))
    return b"\x02\x00" * samples


def _silent_pcm(seconds: float) -> bytes:
    samples = int(round(seconds * SR))
    return b"\x00\x00" * samples


def _write_local_file(path: Path, data: bytes, *, mode: int = 0o400) -> tuple[Path, str]:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path, hashlib.sha256(data).hexdigest()


# ---- VA09 (#1668): pyannote Community-1 オフライン話者分離 ----

def test_pyannote_mps_and_cpu_have_distinct_config_digests_and_auto_speakers(tmp_path):
    _weights, w_sha = _write_local_file(tmp_path / "pyannote/weights.bin", b"synth-pyannote-c1")
    mps_cfg = diar.pyannote_mps_config(weights_sha256=w_sha)
    cpu_cfg = diar.pyannote_cpu_config(weights_sha256=w_sha)

    assert mps_cfg.config_name == diar.PYANNOTE_CONFIG_MPS
    assert cpu_cfg.config_name == diar.PYANNOTE_CONFIG_CPU
    assert mps_cfg.num_speakers is None
    assert cpu_cfg.num_speakers is None
    assert mps_cfg.preserve_overlap is True
    assert cpu_cfg.preserve_overlap is True
    assert mps_cfg.config_digest != cpu_cfg.config_digest

    # 同一重みでも構成指紋が異なり、台帳の diarizer ブロックへ変換できる。
    assert mps_cfg.registry_diarizer_block()["method"] == "pyannote_local"
    assert cpu_cfg.registry_diarizer_block()["thresholds"]["device"] == "cpu"


def test_pyannote_one_two_three_speakers_and_independent_numbering_across_recordings(tmp_path):
    weights, w_sha = _write_local_file(tmp_path / "pyannote/weights.bin", b"synth-weights-123")
    cfg = diar.pyannote_cpu_config(weights_sha256=w_sha)
    pcm = _pcm(6.0)
    total = 6 * SR

    # 1人・2人・3人の話者数で正しく匿名番号 S1..Sn が振られる。
    cases = [
        ([{"speaker_label": "SPEAKER_07", "start_sample": 0, "end_sample": 6 * SR}], ["S1"]),
        (
            [
                {"speaker_label": "SPEAKER_02", "start_sample": 0, "end_sample": 3 * SR},
                {"speaker_label": "SPEAKER_00", "start_sample": 3 * SR, "end_sample": 6 * SR},
            ],
            ["S1", "S2"],
        ),
        (
            [
                {"speaker_label": "SPEAKER_09", "start_sample": 0, "end_sample": 2 * SR},
                {"speaker_label": "SPEAKER_03", "start_sample": 2 * SR, "end_sample": 4 * SR},
                {"speaker_label": "SPEAKER_01", "start_sample": 4 * SR, "end_sample": 6 * SR},
            ],
            ["S1", "S2", "S3"],
        ),
    ]
    for raw_rows, expected_labels in cases:
        adapter = diar.PyannoteDiarizerAdapter(
            cfg,
            weights_path=weights,
            temp_root=tmp_path / "work",
            worker=lambda _rows=raw_rows, **_kw: {
                "device_actual": "cpu",
                "load_seconds": 0.12,
                "run_seconds": 0.34,
                "release_seconds": 0.02,
                "speaker_diarization": _rows,
            },
        )
        out = adapter.diarize(pcm, total)
        assert out.status == "ok"
        assert [s.speaker_label for s in out.segments] == expected_labels
        assert out.speaker_count == len(expected_labels)
        assert out.has_overlap is False
        assert out.device_actual == "cpu"
        assert out.fallback_occurred is False
        assert out.load_seconds == pytest.approx(0.12)
        assert out.run_seconds == pytest.approx(0.34)
        assert out.release_seconds == pytest.approx(0.02)
        assert iso.validate_diarize(out.to_v2_rows(), total) == out.to_v2_rows()

    # 別録音区間では話者番号が独立しており、前回録音の SPEAKER_09 を引き継がない。
    rec2_adapter = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "cpu",
            "load_seconds": 0.1,
            "run_seconds": 0.2,
            "speaker_diarization": [
                {"speaker_label": "SPEAKER_01", "start_sample": 0, "end_sample": 3 * SR},
                {"speaker_label": "SPEAKER_09", "start_sample": 3 * SR, "end_sample": 6 * SR},
            ],
        },
    )
    out2 = rec2_adapter.diarize(pcm, total)
    assert [s.speaker_label for s in out2.segments] == ["S1", "S2"]


def test_pyannote_reappearance_ten_min_turn_and_interrupted_recording(tmp_path):
    weights, w_sha = _write_local_file(tmp_path / "pyannote/weights.bin", b"synth-weights-long")
    cfg = diar.pyannote_mps_config(weights_sha256=w_sha)

    # 12 分相当の PCM をチャンク読取りで供給（巨大バイト列を一括生成しない）。
    total_12m = 12 * 60 * SR

    def read_chunk(_offset: int, count: int) -> bytes:
        return b"\x01\x00" * count

    # 開始直後 S1、5 分後 S2、10 分後に S1 が再登場し、10 分 10 秒で話者交代。
    rows_12m = [
        {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 60 * SR},
        {"speaker_label": "SPEAKER_01", "start_sample": 300 * SR, "end_sample": 360 * SR},
        {"speaker_label": "SPEAKER_00", "start_sample": 600 * SR, "end_sample": 610 * SR},
        {"speaker_label": "SPEAKER_01", "start_sample": 610 * SR, "end_sample": 720 * SR},
    ]
    adapter = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "mps",
            "load_seconds": 0.5,
            "run_seconds": 4.2,
            "speaker_diarization": rows_12m,
        },
    )
    out = adapter.diarize(None, total_12m, read_samples=read_chunk)
    assert out.status == "ok"
    assert out.device_actual == "mps"
    assert [(s.speaker_label, s.start_sample // SR, s.end_sample // SR) for s in out.segments] == [
        ("S1", 0, 60),
        ("S2", 300, 360),
        ("S1", 600, 610),
        ("S2", 610, 720),
    ]

    # 区間中断（interrupted=True）でも総サンプル以内で正常保持。
    interrupted_total = 35 * SR
    int_adapter = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        worker=lambda **kw: {
            "device_actual": "mps",
            "load_seconds": 0.1,
            "run_seconds": 0.3,
            "speaker_diarization": [
                {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 20 * SR},
                {"speaker_label": "SPEAKER_01", "start_sample": 20 * SR, "end_sample": kw["total_samples"]},
            ],
        },
    )
    out_int = int_adapter.diarize(None, interrupted_total, read_samples=read_chunk, interrupted=True)
    assert out_int.status == "ok"
    assert out_int.interrupted is True
    assert out_int.segments[-1].end_sample == interrupted_total


def test_pyannote_preserves_speaker_diarization_overlap_and_rejects_exclusive_only(tmp_path):
    weights, w_sha = _write_local_file(tmp_path / "pyannote/weights.bin", b"synth-weights-ov")
    cfg = diar.pyannote_cpu_config(weights_sha256=w_sha)
    pcm = _pcm(4.0)
    total = 4 * SR

    # speaker_diarization と exclusive が両方返る場合でも、重複を保つ speaker_diarization を採用する。
    adapter = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "cpu",
            "load_seconds": 0.1,
            "run_seconds": 0.2,
            "speaker_diarization": [
                {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 3 * SR},
                {"speaker_label": "SPEAKER_01", "start_sample": 1 * SR, "end_sample": 4 * SR},
            ],
            "exclusive": [
                {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 2 * SR},
                {"speaker_label": "SPEAKER_01", "start_sample": 2 * SR, "end_sample": 4 * SR},
            ],
        },
    )
    out = adapter.diarize(pcm, total)
    assert out.status == "ok"
    assert out.has_overlap is True
    assert len(out.segments) == 2
    assert all(seg.overlap is True for seg in out.segments)
    assert (out.segments[0].start_sample, out.segments[0].end_sample) == (0, 3 * SR)
    assert (out.segments[1].start_sample, out.segments[1].end_sample) == (1 * SR, 4 * SR)

    # exclusive のみを返すワーカーは拒否し、exclusive 出力を正解扱いしない。
    excl_adapter = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "cpu",
            "output_track": "exclusive",
            "exclusive": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 4 * SR}],
        },
    )
    bad_out = excl_adapter.diarize(pcm, total)
    assert bad_out.status == "failed"
    assert bad_out.unavailable_reason == "exclusive_only_not_allowed"
    assert bad_out.segments == ()


def test_pyannote_failure_classifications_and_forbids_unapproved_cpu_fallback(tmp_path):
    weights, w_sha = _write_local_file(tmp_path / "pyannote/weights.bin", b"synth-weights-fail")
    mps_cfg = diar.pyannote_mps_config(weights_sha256=w_sha)
    pcm = _pcm(2.0)
    total = 2 * SR

    # 1. 重み欠損
    missing = diar.PyannoteDiarizerAdapter(mps_cfg, weights_path=tmp_path / "missing.bin").diarize(pcm, total)
    assert missing.status == "unavailable"
    assert missing.unavailable_reason == "weights_missing"

    # 2. 利用条件未同意
    unack_cfg = diar.pyannote_mps_config(weights_sha256=w_sha, license_acknowledged=False)
    unack = diar.PyannoteDiarizerAdapter(unack_cfg, weights_path=weights).diarize(pcm, total)
    assert unack.status == "unavailable"
    assert unack.unavailable_reason == "license_terms_unacknowledged"

    # 3. 外部接続が必要な環境を拒否
    net_req = diar.PyannoteDiarizerAdapter(
        mps_cfg, weights_path=weights, network_required=True,
    ).diarize(pcm, total)
    assert net_req.status == "unavailable"
    assert net_req.unavailable_reason == "network_required_environment"

    net_worker = diar.PyannoteDiarizerAdapter(
        mps_cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {"error": "offline_download_blocked"},
    ).diarize(pcm, total)
    assert net_worker.status == "unavailable"
    assert net_worker.unavailable_reason == "network_required_environment"

    # 4. MPS 不可時に未承認 CPU へ勝手にフォールバックしない（事前判定）
    called = []
    no_mps = diar.PyannoteDiarizerAdapter(
        mps_cfg,
        weights_path=weights,
        mps_available=False,
        worker=lambda **kw: called.append(kw) or {},
    ).diarize(pcm, total)
    assert no_mps.status == "unavailable"
    assert no_mps.unavailable_reason == "mps_unavailable_no_unapproved_fallback"
    assert called == []

    # 5. ワーカーが勝手に CPU へフォールバックして結果を返しても必ず拒否する。
    silent_fb = diar.PyannoteDiarizerAdapter(
        mps_cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "cpu",
            "fallback_occurred": True,
            "load_seconds": 0.1,
            "run_seconds": 0.2,
            "speaker_diarization": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
    ).diarize(pcm, total)
    assert silent_fb.status == "unavailable"
    assert silent_fb.unavailable_reason == "mps_unavailable_no_unapproved_fallback"
    assert silent_fb.fallback_occurred is True
    assert silent_fb.segments == ()

    # 6. 途中キャンセル
    cancelled = diar.PyannoteDiarizerAdapter(
        mps_cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {"error": "cancelled"},
    ).diarize(pcm, total)
    assert cancelled.status == "cancelled"
    assert cancelled.unavailable_reason == "cancelled"

    # 7. 解放失敗
    rel_fail = diar.PyannoteDiarizerAdapter(
        mps_cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        release_hook=lambda _wd: False,
        worker=lambda **_kw: {
            "device_actual": "mps",
            "load_seconds": 0.1,
            "run_seconds": 0.2,
            "speaker_diarization": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
    ).diarize(pcm, total)
    assert rel_fail.status == "failed"
    assert rel_fail.unavailable_reason == "release_failed"
    assert rel_fail.cleanup_verified is False
    assert rel_fail.segments == ()


def test_pyannote_strips_tokens_disables_telemetry_drops_embeddings_and_allows_no_diarization(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("HF_TOKEN", "hf_synthetic_secret_token_do_not_pass")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    weights, w_sha = _write_local_file(tmp_path / "pyannote/weights.bin", b"synth-weights-sec")
    cfg = diar.pyannote_mps_config(weights_sha256=w_sha)
    pcm = _pcm(2.0)
    total = 2 * SR

    captured_env: dict[str, str] = {}
    captured_wd: list[Path] = []

    def worker(**kw):
        captured_env.update(kw["env"])
        captured_wd.append(kw["workdir"])
        assert kw["request"]["persist_embeddings"] is False
        # 仮にワーカーが埋め込みや余分キーを返しても永続保存・証跡混入しない。
        return {
            "device_actual": "mps",
            "load_seconds": 0.05,
            "run_seconds": 0.15,
            "embeddings": [[0.11, 0.22, 0.33]],
            "speaker_diarization": [
                {
                    "speaker_label": "SPEAKER_00",
                    "start_sample": 0,
                    "end_sample": total,
                    "embedding": [0.9, 0.8],
                },
            ],
        }

    out = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        worker=worker,
    ).diarize(pcm, total)
    assert out.status == "ok"
    assert "HF_TOKEN" not in captured_env
    assert "HTTPS_PROXY" not in captured_env
    assert captured_env["HF_HUB_OFFLINE"] == "1"
    assert captured_env["TRANSFORMERS_OFFLINE"] == "1"
    assert captured_env["HF_HUB_DISABLE_TELEMETRY"] == "1"
    assert captured_env["DO_NOT_TRACK"] == "1"
    assert captured_env["PYANNOTE_METRICS_ENABLED"] == "0"
    assert captured_env["PYTORCH_ENABLE_MPS_FALLBACK"] == "0"
    assert captured_env["NO_PROXY"] == "*"
    assert not captured_wd[0].exists()

    ev = out.evidence()
    assert diar.contains_forbidden_evidence(ev) is False
    assert "hf_synthetic" not in str(ev)
    assert str(tmp_path) not in str(ev)
    assert "embedding" not in str(ev)

    # build_offline_diarizer_env 単体でもトークン・プロキシ注入を遮断する。
    safe_env = diar.build_offline_diarizer_env(
        tmp_path,
        device="mps",
        extra_env={"HF_TOKEN": "hf_bad", "MY_SECRET": "x", "HTTP_PROXY": "http://bad"},
    )
    assert "HF_TOKEN" not in safe_env
    assert "MY_SECRET" not in safe_env
    assert "HTTP_PROXY" not in safe_env

    # 実名・職種ラベルは拒否される。
    bad_name = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        mps_available=True,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "mps",
            "speaker_diarization": [{"speaker_label": "本人", "start_sample": 0, "end_sample": total}],
        },
    ).diarize(pcm, total)
    assert bad_name.status == "failed"
    assert bad_name.unavailable_reason == "non_anonymous_speaker_rejected"

    # 利用不能でも分離なし試験を実行可能。
    no_diar = diar.run_without_diarization(total)
    assert no_diar.status == "not_run"
    assert no_diar.adapter == "none"
    assert no_diar.segments == ()
    assert diar.contains_forbidden_evidence(no_diar.evidence()) is False

    # 無音 PCM はワーカー起動なしで silent を返す。
    silent_called = []
    silent_out = diar.PyannoteDiarizerAdapter(
        cfg,
        weights_path=weights,
        mps_available=True,
        worker=lambda **kw: silent_called.append(kw) or {},
    ).diarize(_silent_pcm(2.0), total)
    assert silent_out.status == "silent"
    assert silent_out.segments == ()
    assert silent_called == []


# ---- VA10 (#1669): FluidAudio Offline（Swift/Core ML） ----

def _fluidaudio_assets(tmp_path: Path) -> tuple[Path, str, Path, str]:
    binary, bin_sha = _write_local_file(tmp_path / "fluidaudio/bin/fluidaudio-offline", b"#!/bin/sh\n", mode=0o500)
    model, mod_sha = _write_local_file(tmp_path / "fluidaudio/model/community1.mlmodelc.bin", b"synth-coreml-model")
    return binary, bin_sha, model, mod_sha


def test_fluidaudio_presets_distinct_hashes_independent_and_same_schema(tmp_path):
    binary, bin_sha, model, mod_sha = _fluidaudio_assets(tmp_path)
    std_cfg = diar.fluidaudio_standard_config(build_sha256=bin_sha, model_sha256=mod_sha)
    short_cfg = diar.fluidaudio_short_turn_config(build_sha256=bin_sha, model_sha256=mod_sha)

    assert std_cfg.config_name == diar.FLUIDAUDIO_CONFIG_STANDARD
    assert (std_cfg.step_ratio, std_cfg.min_duration_s, std_cfg.preserve_overlap) == (0.2, 1.0, True)
    assert short_cfg.config_name == diar.FLUIDAUDIO_CONFIG_SHORT_TURN
    assert (short_cfg.step_ratio, short_cfg.min_duration_s, short_cfg.preserve_overlap) == (0.1, 0.0, True)
    assert std_cfg.config_digest != short_cfg.config_digest

    # ストリーミング方式は明確に区別し拒否する。
    stream_cfg = diar.FluidAudioConfig(
        config_name="fluidaudio_streaming_bad",
        build_sha256=bin_sha,
        model_sha256=mod_sha,
        step_ratio=0.2,
        min_duration_s=1.0,
        preserve_overlap=True,
        mode="streaming",
    )
    stream_out = diar.FluidAudioOfflineAdapter(
        stream_cfg, binary_path=binary, model_path=model,
    ).diarize(_pcm(1.0), SR)
    assert stream_out.status == "unavailable"
    assert stream_out.unavailable_reason == "streaming_mode_not_supported"

    # pyannote に一切依存せず同一の DiarizationOutput スキーマを返す。
    out = diar.FluidAudioOfflineAdapter(
        std_cfg,
        binary_path=binary,
        model_path=model,
        temp_root=tmp_path / "work",
        worker=lambda **kw: {
            "device_actual": "cpu",
            "load_seconds": 0.08,
            "run_seconds": 0.19,
            "applied_config": {
                "mode": "offline",
                "step_ratio": kw["request"]["step_ratio"],
                "min_duration_s": kw["request"]["min_duration_s"],
                "preserve_overlap": True,
            },
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": SR}],
        },
    ).diarize(_pcm(1.0), SR)
    assert isinstance(out, diar.DiarizationOutput)
    assert out.status == "ok"
    assert out.segments[0].speaker_label == "S1"
    assert set(out.evidence().keys()) == set(diar.run_without_diarization(SR).evidence().keys())


def test_fluidaudio_compares_03_09_10s_turns_silence_overlap_and_tail_on_same_pcm(tmp_path):
    binary, bin_sha, model, mod_sha = _fluidaudio_assets(tmp_path)
    std_cfg = diar.fluidaudio_standard_config(build_sha256=bin_sha, model_sha256=mod_sha)
    short_cfg = diar.fluidaudio_short_turn_config(build_sha256=bin_sha, model_sha256=mod_sha)

    # 同一 10 秒 PCM 上の合成発話:
    # - [0.0, 0.3) 0.3秒応答 (S1)
    # - [1.0, 1.9) 0.9秒応答 (S2)
    # - [2.5, 3.5) 1.0秒応答 (S1)
    # - [3.5, 5.0) 沈黙
    # - [5.0, 7.0) S1 と [5.5, 7.5) S2 の重なり
    # - [9.2, 10.0) 終端 0.8秒応答 (S2)
    pcm = _pcm(10.0)
    total = 10 * SR
    raw_truth = [
        ("SPEAKER_00", 0.0, 0.3),
        ("SPEAKER_01", 1.0, 1.9),
        ("SPEAKER_00", 2.5, 3.5),
        ("SPEAKER_00", 5.0, 7.0),
        ("SPEAKER_01", 5.5, 7.5),
        ("SPEAKER_01", 9.2, 10.0),
    ]

    def sim_worker(**kw):
        req = kw["request"]
        step = req["step_ratio"]
        min_d = req["min_duration_s"]
        out_segs = []
        for spk, s_sec, e_sec in raw_truth:
            if (e_sec - s_sec) + 1e-9 < min_d:
                continue
            # stepRatio によるフレーム時刻丸めを再現（終端は total_samples を超えない）。
            rs = int(round(round(s_sec / step) * step * SR))
            re_ = min(total, int(round(round(e_sec / step) * step * SR)))
            if re_ > rs:
                out_segs.append({"speaker_label": spk, "start_sample": rs, "end_sample": re_})
        return {
            "device_actual": "unknown",
            "load_seconds": 0.1,
            "run_seconds": 0.25,
            "applied_config": {
                "mode": "offline",
                "step_ratio": step,
                "min_duration_s": min_d,
                "preserve_overlap": req["preserve_overlap"],
            },
            "segments": out_segs,
        }

    std_out = diar.FluidAudioOfflineAdapter(
        std_cfg, binary_path=binary, model_path=model, temp_root=tmp_path / "work", worker=sim_worker,
    ).diarize(pcm, total)
    short_out = diar.FluidAudioOfflineAdapter(
        short_cfg, binary_path=binary, model_path=model, temp_root=tmp_path / "work", worker=sim_worker,
    ).diarize(pcm, total)

    assert std_out.status == "ok" and short_out.status == "ok"
    assert std_out.config_digest != short_out.config_digest
    # 標準設定（min_duration_s=1.0）では 0.3s/0.9s/0.8s 終端が見逃され 3 区間のみ残る。
    assert len(std_out.segments) == 3
    # 短発話設定（min_duration_s=0.0, step_ratio=0.1）では 0.3s/0.9s/1.0s/重なり/終端の 6 区間すべて拾える。
    assert len(short_out.segments) == 6
    assert short_out.segments[0].start_sample == 0
    assert short_out.segments[0].end_sample == int(round(0.3 * SR))
    assert short_out.segments[-1].end_sample == total
    # 1.0 秒発話（2.5s..3.5s）の境界丸め差も比較できる（stepRatio 0.2 と 0.1）。
    assert std_out.segments[0].start_sample != short_out.segments[2].start_sample
    assert short_out.segments[2].start_sample == int(round(2.5 * SR))
    assert short_out.segments[2].end_sample == int(round(3.5 * SR))
    # 両設定とも重複を保持し、沈黙区間 [3.5s, 5.0s) に誤発話を作らない。
    assert std_out.has_overlap is True
    assert short_out.has_overlap is True
    for seg in short_out.segments:
        assert not (seg.start_sample >= int(3.5 * SR) and seg.end_sample <= int(5.0 * SR))


def test_fluidaudio_rejects_cache_error_missing_model_overlap_change_implicit_defaults_and_cancel(tmp_path):
    binary, bin_sha, model, mod_sha = _fluidaudio_assets(tmp_path)
    short_cfg = diar.fluidaudio_short_turn_config(build_sha256=bin_sha, model_sha256=mod_sha)
    pcm = _pcm(2.0)
    total = 2 * SR

    # 1. モデル不足 -> その候補のみ unavailable
    missing = diar.FluidAudioOfflineAdapter(
        short_cfg, binary_path=binary, model_path=tmp_path / "missing.mlmodelc",
    ).diarize(pcm, total)
    assert missing.status == "unavailable"
    assert missing.unavailable_reason == "model_missing"

    # 2. 初回キャッシュ不可
    cache_fail = diar.FluidAudioOfflineAdapter(
        short_cfg,
        binary_path=binary,
        model_path=model,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {"error": "initial_cache_unavailable"},
    ).diarize(pcm, total)
    assert cache_fail.status == "unavailable"
    assert cache_fail.unavailable_reason == "initial_cache_unavailable"

    # 3. 重複出力の既定変更（preserve_overlap=False へ変わっていた場合）を拒否
    ov_changed = diar.FluidAudioOfflineAdapter(
        short_cfg,
        binary_path=binary,
        model_path=model,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "cpu",
            "applied_config": {
                "mode": "offline",
                "step_ratio": 0.1,
                "min_duration_s": 0.0,
                "preserve_overlap": False,
            },
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
    ).diarize(pcm, total)
    assert ov_changed.status == "unavailable"
    assert ov_changed.unavailable_reason == "overlap_default_changed"
    assert ov_changed.segments == ()

    # 4. 旧 SDK の暗黙既定混入（step_ratio が 0.1 ではなく旧既定 0.2 で動いた／applied_config 欠落）を拒否
    for bad_reply in (
        {
            "device_actual": "cpu",
            "used_sdk_implicit_defaults": True,
            "applied_config": {"mode": "offline", "step_ratio": 0.1, "min_duration_s": 0.0, "preserve_overlap": True},
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
        {
            "device_actual": "cpu",
            "applied_config": {"mode": "offline", "step_ratio": 0.2, "min_duration_s": 1.0, "preserve_overlap": True},
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
        {
            "device_actual": "cpu",
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
    ):
        rej = diar.FluidAudioOfflineAdapter(
            short_cfg,
            binary_path=binary,
            model_path=model,
            temp_root=tmp_path / "work",
            worker=lambda _r=bad_reply, **_kw: _r,
        ).diarize(pcm, total)
        assert rej.status == "unavailable"
        assert rej.unavailable_reason == "implicit_sdk_default_rejected"
        assert rej.segments == ()

    # 5. 中止
    cancelled = diar.FluidAudioOfflineAdapter(
        short_cfg,
        binary_path=binary,
        model_path=model,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {"error": "cancelled"},
    ).diarize(pcm, total)
    assert cancelled.status == "cancelled"
    assert cancelled.unavailable_reason == "cancelled"


def test_fluidaudio_never_infers_ane_and_unmeasured_device_metrics_are_none(tmp_path):
    binary, bin_sha, model, mod_sha = _fluidaudio_assets(tmp_path)
    cfg = diar.fluidaudio_standard_config(build_sha256=bin_sha, model_sha256=mod_sha)
    pcm = _pcm(2.0)
    total = 2 * SR

    # 1. 未計測の機器別実績を 0 と表示しない（None を維持する）。
    unmeasured = diar.FluidAudioOfflineAdapter(
        cfg,
        binary_path=binary,
        model_path=model,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "applied_config": {"mode": "offline", "step_ratio": 0.2, "min_duration_s": 1.0, "preserve_overlap": True},
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
    ).diarize(pcm, total)
    assert unmeasured.status == "ok"
    assert unmeasured.load_seconds is None
    obs = unmeasured.device_observability
    assert obs is not None
    assert obs.cpu_seconds is None
    assert obs.gpu_seconds is None
    assert obs.ane_seconds is None
    assert obs.ane_confirmed is False
    assert obs.observability_level == "unmeasured"

    # 2. ANE 使用を推定だけで報告されても断定しない（device_actual は unknown、ane_seconds は None）。
    inferred_ane = diar.FluidAudioOfflineAdapter(
        cfg,
        binary_path=binary,
        model_path=model,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "ane",
            "applied_config": {"mode": "offline", "step_ratio": 0.2, "min_duration_s": 1.0, "preserve_overlap": True},
            "device_observability": {
                "compiled_locally": True,
                "ane_observed": False,
                "ane_inferred": True,
                "ane_seconds": 0.5,
            },
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
    ).diarize(pcm, total)
    assert inferred_ane.status == "ok"
    assert inferred_ane.device_actual == "unknown"
    assert inferred_ane.device_observability is not None
    assert inferred_ane.device_observability.ane_confirmed is False
    assert inferred_ane.device_observability.ane_seconds is None
    assert inferred_ane.device_observability.compiled_locally is True

    # 3. 直接のハードウェア観測があるときだけ ANE を確定記録し、未計測の CPU/GPU は None のまま保つ。
    verified_ane = diar.FluidAudioOfflineAdapter(
        cfg,
        binary_path=binary,
        model_path=model,
        temp_root=tmp_path / "work",
        worker=lambda **_kw: {
            "device_actual": "ane",
            "applied_config": {"mode": "offline", "step_ratio": 0.2, "min_duration_s": 1.0, "preserve_overlap": True},
            "device_observability": {
                "compiled_locally": True,
                "ane_observed": True,
                "ane_inferred": False,
                "ane_seconds": 0.31,
            },
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        },
    ).diarize(pcm, total)
    assert verified_ane.device_actual == "ane"
    assert verified_ane.device_observability is not None
    assert verified_ane.device_observability.ane_confirmed is True
    assert verified_ane.device_observability.ane_seconds == pytest.approx(0.31)
    assert verified_ane.device_observability.cpu_seconds is None
    assert verified_ane.device_observability.gpu_seconds is None


def test_fluidaudio_mmap_isolated_0700_and_cleanup_verified(tmp_path):
    binary, bin_sha, model, mod_sha = _fluidaudio_assets(tmp_path)
    work_root = tmp_path / "isolated_work"
    pcm = _pcm(2.0)
    total = 2 * SR

    # 1. mmap なし既定では追加の平文音声ファイルを作らない。
    no_mmap_cfg = diar.fluidaudio_standard_config(build_sha256=bin_sha, model_sha256=mod_sha, use_mmap_input=False)
    seen_no_mmap: list[Any] = []
    out_nommap = diar.FluidAudioOfflineAdapter(
        no_mmap_cfg,
        binary_path=binary,
        model_path=model,
        temp_root=work_root,
        worker=lambda **kw: (
            seen_no_mmap.append((kw["mmap_path"], list(kw["workdir"].iterdir()))),
            {
                "device_actual": "cpu",
                "applied_config": {"mode": "offline", "step_ratio": 0.2, "min_duration_s": 1.0, "preserve_overlap": True},
                "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
            },
        )[1],
    ).diarize(pcm, total)
    assert out_nommap.status == "ok"
    assert seen_no_mmap == [(None, [])]
    assert list(work_root.iterdir()) == []

    # 2. mmap 必須時は 0700 隔離ディレクトリ内のみに 0600 一時ファイルを作成し、終了時に完全削除する。
    mmap_cfg = diar.fluidaudio_standard_config(build_sha256=bin_sha, model_sha256=mod_sha, use_mmap_input=True)
    observed_paths: list[tuple[Path, int, int]] = []

    def mmap_worker(**kw):
        mp = kw["mmap_path"]
        wd = kw["workdir"]
        assert mp is not None and mp.parent == wd
        assert mp.read_bytes() == pcm
        wd_mode = stat.S_IMODE(os.lstat(wd).st_mode)
        mp_mode = stat.S_IMODE(os.lstat(mp).st_mode)
        observed_paths.append((mp, wd_mode, mp_mode))
        return {
            "device_actual": "cpu",
            "applied_config": {"mode": "offline", "step_ratio": 0.2, "min_duration_s": 1.0, "preserve_overlap": True},
            "segments": [{"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": total}],
        }

    out_mmap = diar.FluidAudioOfflineAdapter(
        mmap_cfg, binary_path=binary, model_path=model, temp_root=work_root, worker=mmap_worker,
    ).diarize(pcm, total)
    assert out_mmap.status == "ok"
    assert out_mmap.cleanup_verified is True
    assert observed_paths[0][1] == 0o700
    assert observed_paths[0][2] == 0o600
    assert not observed_paths[0][0].exists()
    assert list(work_root.iterdir()) == []
    assert diar.contains_forbidden_evidence(out_mmap.evidence()) is False

    # 3. 掃除失敗時は候補を unavailable にし、部分結果を返さない。
    out_dirty = diar.FluidAudioOfflineAdapter(
        mmap_cfg,
        binary_path=binary,
        model_path=model,
        temp_root=work_root,
        cleanup_hook=lambda _wd: False,
        worker=mmap_worker,
    ).diarize(pcm, total)
    assert out_dirty.status == "unavailable"
    assert out_dirty.unavailable_reason == "mmap_cleanup_failed"
    assert out_dirty.cleanup_verified is False
    assert out_dirty.segments == ()
