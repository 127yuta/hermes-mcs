"""訪問録音 v2 の Qwen3-ASR 1.7B・5分分割 ForcedAligner・MLX 8bit/軽量候補アダプターを合成データとスタブで検証する。"""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import struct
import sys

import pytest

import homecare_audio_approval as audio_approval
import homecare_audio_asr as asr
import homecare_audio_isolation as isolation
import homecare_inference_contract as contract
from visit_audio_testkit import synthetic_engine


def _tone_pcm(samples: int, amplitude: int = 2000) -> bytes:
    """16kHz mono s16le の合成非ゼロ PCM（交互符号矩形波）を生成する。"""
    hi = struct.pack("<h", amplitude)
    lo = struct.pack("<h", -amplitude)
    pair = hi + lo
    return pair * (samples // 2) + (hi if samples % 2 else b"")


def _silence_pcm(samples: int) -> bytes:
    return b"\x00\x00" * samples


def _noise_pcm(samples: int, amplitude: int = 20) -> bytes:
    """VAD 閾値未満の低振幅な非ゼロ雑音 PCM を生成する。"""
    return _tone_pcm(samples, amplitude=amplitude)


def _write_dict_file(tmp_path: Path, words: list[str], name: str = "ja_align_dict.txt") -> tuple[Path, str]:
    path = tmp_path / name
    data = ("\n".join(words) + "\n").encode("utf-8")
    path.write_bytes(data)
    path.chmod(0o400)
    return path, hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def _clean_isolation_handles():
    isolation.clear_unreleased_handles(force=True, group_alive=lambda _pgid: False)
    yield
    isolation.clear_unreleased_handles(force=True, group_alive=lambda _pgid: False)


# =====================================================================
# VA07 (#1666): Qwen3-ASR 1.7B MLX FP16 ローカル実行アダプター
# =====================================================================


def test_va07_baseline_metadata_and_failure_taxonomy_are_explicit():
    meta = asr.BASELINE_RUNTIME_METADATA
    assert meta["candidate_id"] == asr.BASELINE_CANDIDATE_ID
    assert meta["language"] == "ja"
    assert meta["quantization"] == "fp16"
    assert meta["stopped_pcm_only"] is True
    assert meta["execution_conditions"]["network_allowed"] is False
    assert meta["execution_conditions"]["llm_fallback_allowed"] is False
    assert meta["execution_conditions"]["dictionary_auto_replace"] is False
    # 公開メモリ値は ASR 単体であり M4 16GB 本番保証に使わないこと。
    assert meta["execution_conditions"]["published_memory_is_asr_only"] is True
    assert meta["execution_conditions"]["m4_16gb_production_guaranteed"] is False
    assert meta["license_terms"]["default_enabled"] is False
    assert meta["license_terms"]["legacy_asr_preserved"] is True
    assert len(meta["required_pre_staged_artifacts"]) >= 4
    for code in (
        "streaming_pcm_rejected",
        "nonzero_pcm_empty_response",
        "unapproved_or_unstaged",
        "network_forbidden",
        "llm_fallback_forbidden",
        "dictionary_auto_replace_forbidden",
    ):
        assert code in asr.ASR_FAILURE_REASONS


@pytest.mark.parametrize("bad_state,is_stopped", [
    ("recording", True),
    ("streaming", True),
    ("open", True),
    ("sealed", False),
    ("interrupted", False),
])
def test_va07_rejects_streaming_or_unstopped_pcm(bad_state, is_stopped):
    pcm = _tone_pcm(asr.SAMPLE_RATE)
    with pytest.raises(asr.AudioAsrError) as exc:
        asr.run_asr(
            pcm,
            asr.SAMPLE_RATE,
            audio_state=bad_state,
            is_stopped=is_stopped,
            stage_runner=lambda plan, _b, _s: [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成"}],
        )
    assert exc.value.code == "streaming_pcm_rejected"


def test_va07_enforces_fixed_japanese_no_network_no_llm_fallback_no_auto_replace():
    pcm = _tone_pcm(asr.SAMPLE_RATE)

    def dummy(plan, _b, _s):
        return [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成"}]

    with pytest.raises(ValueError, match="invalid_fields"):
        asr.run_asr(pcm, asr.SAMPLE_RATE, language="en", stage_runner=dummy)

    with pytest.raises(asr.AudioAsrError) as e_net:
        asr.run_asr(pcm, asr.SAMPLE_RATE, allow_network=True, stage_runner=dummy)
    assert e_net.value.code == "network_forbidden"

    with pytest.raises(asr.AudioAsrError) as e_llm:
        asr.run_asr(pcm, asr.SAMPLE_RATE, allow_llm_fallback=True, stage_runner=dummy)
    assert e_llm.value.code == "llm_fallback_forbidden"

    with pytest.raises(asr.AudioAsrError) as e_dict:
        asr.run_asr(pcm, asr.SAMPLE_RATE, dictionary_auto_replace=True, stage_runner=dummy)
    assert e_dict.value.code == "dictionary_auto_replace_forbidden"


def test_va07_long_silence_returns_silent_without_launching_runner():
    # 10 秒の完全無音は子を起動せずに silent=True を返す。
    total = 10 * asr.SAMPLE_RATE
    pcm = _silence_pcm(total)
    called = False

    def runner(_plan, _buf, _spec):
        nonlocal called
        called = True
        return []

    res = asr.run_asr(pcm, total, stage_runner=runner)
    assert res.silent is True
    assert res.segments == ()
    assert res.auxiliary["chunk_count"] == 0
    assert res.auxiliary["skipped_silence_samples"] == total
    assert res.auxiliary["actual_device"] == "unverified"
    assert res.auxiliary["device_verified"] is False
    assert called is False


def test_va07_noise_only_and_empty_response_on_nonzero_pcm_are_rejected():
    # 雑音のみ（低振幅・非ゼロ PCM）に対して空応答が返った場合、無音成功扱いせず失敗とする。
    total = 3 * asr.SAMPLE_RATE
    noise = _noise_pcm(total, amplitude=20)
    calls = []

    def empty_runner(plan, _buf, _spec):
        calls.append(plan)
        return {"segments": [], "actual_device": "mlx_gpu"}

    with pytest.raises(asr.AudioAsrError) as exc:
        asr.run_asr(noise, total, stage_runner=empty_runner)
    assert exc.value.code == "nonzero_pcm_empty_response"
    assert len(calls) >= 1  # 無音スキップで握り潰されず ASR へ渡されたこと。

    # 通常音声に対する空応答も同様に拒否する。
    speech = _tone_pcm(asr.SAMPLE_RATE)
    with pytest.raises(asr.AudioAsrError) as exc2:
        asr.run_asr(speech, asr.SAMPLE_RATE, stage_runner=lambda _p, _b, _s: [])
    assert exc2.value.code == "nonzero_pcm_empty_response"


def test_va07_chunk_silence_skip_preserves_absolute_offsets_and_tail_remainder():
    # 途切れ・長い無音挟み込み・末尾端数（0.15 秒）を含む合成 PCM。
    sr = asr.SAMPLE_RATE
    # [0..2s] 無音, [2..4s] 発話1, [4..7s] 無音, [7..9s] 発話2, [9..11s] 無音, [11..11.15s] 末尾端数
    tail_len = int(0.15 * sr)
    pcm = (
        _silence_pcm(2 * sr)
        + _tone_pcm(2 * sr)
        + _silence_pcm(3 * sr)
        + _tone_pcm(2 * sr)
        + _silence_pcm(2 * sr)
        + _tone_pcm(tail_len)
    )
    total = len(pcm) // 2
    texts = [
        "ロキソプロフェン60mgは飲んでいません",
        "5mg、いや0.5mgです",
        "いいえ",
    ]

    def runner(plan, _buf, _spec):
        idx = plan.chunk_index
        return {
            "actual_device": "mlx_gpu",
            "segments": [{
                "start_sample": 0,
                "end_sample": plan.sample_count,
                "text": texts[idx],
                "device": "mlx_gpu",
            }],
        }

    res = asr.run_asr(pcm, total, stage_runner=runner, audio_state="interrupted")
    assert res.silent is False
    assert len(res.segments) == 3
    # 元の絶対サンプル位置が保持されていること。
    assert res.segments[0]["start_sample"] == 2 * sr
    assert res.segments[0]["end_sample"] == 4 * sr
    assert res.segments[1]["start_sample"] == 7 * sr
    assert res.segments[1]["end_sample"] == 9 * sr
    assert res.segments[2]["start_sample"] == 11 * sr
    assert res.segments[2]["end_sample"] == 11 * sr + tail_len
    # 薬名・数値・用量訂正・短い否定が自動置換されずそのまま残ること。
    assert res.segments[0]["text"] == "ロキソプロフェン60mgは飲んでいません"
    assert res.segments[1]["text"] == "5mg、いや0.5mgです"
    assert res.segments[2]["text"] == "いいえ"
    # 認識結果と候補用補助情報が分離されていること。
    assert res.auxiliary["actual_device"] == "mlx_gpu"
    assert res.auxiliary["device_verified"] is True
    assert res.auxiliary["dictionary_auto_replace"] is False
    assert res.auxiliary["skipped_silence_samples"] == 7 * sr
    for seg in res.segments:
        assert "auxiliary" not in seg
        assert "config_digest" not in seg


def test_va07_boundary_dedup_by_position_never_deletes_repetitions_or_corrections():
    # 連続発話がチャンク上限を超えて重複付き分割されるケース。
    sr = asr.SAMPLE_RATE
    # 5 秒の連続発話に対し max_chunk=3s, overlap=0.5s で 2 チャンクへ分割。
    total = 5 * sr
    pcm = _tone_pcm(total)
    plans, _skipped, nonzero = asr.plan_speech_chunks(
        pcm, total, max_chunk_samples=3 * sr, overlap_samples=sr // 2
    )
    assert nonzero is True
    assert len(plans) == 2
    assert plans[1].start_sample < plans[0].end_sample

    def runner(plan, _buf, _spec):
        if plan.chunk_index == 0:
            return {
                "actual_device": "cpu",
                "segments": [
                    # 同一チャンク内の反復（文面同一だが非重複位置）は絶対に消さない。
                    {"start_sample": 0, "end_sample": int(0.8 * sr), "text": "はい"},
                    {"start_sample": int(0.9 * sr), "end_sample": int(1.6 * sr), "text": "はい"},
                    # チャンク境界の重複域にかかる発話。
                    {"start_sample": int(2.55 * sr), "end_sample": int(2.95 * sr), "text": "いいえ"},
                ],
            }
        # チャンク 1 の開始は plan.start_sample (= 2.5s)。
        ov_shift = plan.start_sample
        return {
            "actual_device": "cpu",
            "segments": [
                # チャンク 0 の最後と絶対位置 [2.55s, 2.95s) が一致する境界重複。
                {"start_sample": int(2.55 * sr) - ov_shift, "end_sample": int(2.95 * sr) - ov_shift, "text": "いいえ"},
                # 境界の外側で同じ文面「いいえ」を繰り返した別発話（絶対位置は非重複なので保持必須）。
                {"start_sample": int(3.1 * sr) - ov_shift, "end_sample": int(3.6 * sr) - ov_shift, "text": "いいえ"},
                # 用量訂正の反復。
                {"start_sample": int(3.7 * sr) - ov_shift, "end_sample": int(4.2 * sr) - ov_shift, "text": "5mg"},
                {"start_sample": int(4.3 * sr) - ov_shift, "end_sample": int(4.9 * sr) - ov_shift, "text": "0.5mg"},
            ],
        }

    res = asr.run_asr(pcm, total, max_chunk_samples=3 * sr, overlap_samples=sr // 2, stage_runner=runner)
    texts = [s["text"] for s in res.segments]
    # 境界重複の「いいえ」1 件だけが位置交差で解消され、反復の「はい」「はい」および後の「いいえ」はすべて残る。
    assert texts == ["はい", "はい", "いいえ", "いいえ", "5mg", "0.5mg"]
    assert res.auxiliary["boundary_dedup_count"] == 1
    assert [s["n"] for s in res.segments] == list(range(len(res.segments)))
    assert res.auxiliary["actual_device"] == "cpu"
    assert res.auxiliary["device_verified"] is True


def test_va07_unverified_device_and_residency_state_recorded_separately():
    sr = asr.SAMPLE_RATE
    pcm = _tone_pcm(sr)

    # デバイス未申告なら unverified を明示する。
    res_unverified = asr.run_asr(
        pcm,
        sr,
        residency_state="cold_before_resident",
        stage_runner=lambda plan, _b, _s: [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成発話"}],
    )
    assert res_unverified.auxiliary["actual_device"] == "unverified"
    assert res_unverified.auxiliary["device_verified"] is False
    assert res_unverified.auxiliary["residency_state"] == "cold_before_resident"

    # 同一 PCM で常駐前・常駐後を区別して記録できること。
    res_warm = asr.run_asr(
        pcm,
        sr,
        residency_state="warm_after_resident",
        stage_runner=lambda plan, _b, _s: {
            "actual_device": "mlx_gpu",
            "segments": [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成発話"}],
        },
    )
    assert res_warm.auxiliary["actual_device"] == "mlx_gpu"
    assert res_warm.auxiliary["device_verified"] is True
    assert res_warm.auxiliary["residency_state"] == "warm_after_resident"
    assert res_unverified.auxiliary["pcm_sha256"] == res_warm.auxiliary["pcm_sha256"]


@pytest.mark.parametrize("minutes", [5, 30, 60])
def test_va07_5_30_60_minute_stub_order_completeness_cancel_and_retry(minutes):
    sr = asr.SAMPLE_RATE
    total_samples = minutes * 60 * sr
    # 1 分ごとに 20 秒の発話を配置し、60 分時は末尾端数も混ぜる。
    spans = [(m * 60 * sr, m * 60 * sr + 20 * sr) for m in range(minutes)]
    if minutes == 60:
        spans[-1] = (59 * 60 * sr, total_samples - 1)  # 末尾端数（60 分直前まで）

    # 1. 正常完走: 順序・欠けなし・重複なしを確認。
    def ok_runner(plan, _buf, _spec):
        return {
            "actual_device": "mlx_gpu",
            "segments": [{
                "start_sample": 0,
                "end_sample": plan.sample_count,
                "text": f"合成発話_{plan.chunk_index}",
            }],
        }

    res = asr.run_asr(
        None,
        total_samples,
        speech_spans=spans,
        max_chunk_samples=30 * sr,
        stage_runner=ok_runner,
    )
    assert res.silent is False
    assert len(res.segments) >= minutes
    assert [s["n"] for s in res.segments] == list(range(len(res.segments)))
    for i in range(1, len(res.segments)):
        assert res.segments[i - 1]["end_sample"] <= res.segments[i]["start_sample"]
    assert res.segments[-1]["end_sample"] == spans[-1][1]

    # 2. 途中取消: 3 チャンク目で current() が False を返したら即中止する。
    seen = 0

    def cancel_after_two() -> bool:
        return seen < 2

    def counting_runner(plan, _buf, _spec):
        nonlocal seen
        seen += 1
        return ok_runner(plan, _buf, _spec)

    with pytest.raises(isolation.AudioStageTimeout) as exc:
        asr.run_asr(
            None,
            total_samples,
            speech_spans=spans,
            max_chunk_samples=30 * sr,
            current=cancel_after_two,
            stage_runner=counting_runner,
        )
    assert exc.value.code == "audio_cancelled"

    # 3. 再試行: 取消後に新規実行すれば欠けなく完走する。
    retry_res = asr.run_asr(
        None,
        total_samples,
        speech_spans=spans,
        max_chunk_samples=30 * sr,
        stage_runner=ok_runner,
    )
    assert len(retry_res.segments) == len(res.segments)


def test_va07_runs_through_isolation_stage_and_rejects_unapproved_production(tmp_path):
    # 未承認・未配置時は require_approved=True で本番起動しない。
    sr = asr.SAMPLE_RATE
    pcm = _tone_pcm(sr)
    with pytest.raises(asr.AudioAsrError) as exc:
        asr.run_asr(
            pcm,
            sr,
            root=tmp_path,
            require_approved=True,
            stage_runner=lambda plan, _b, _s: [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成"}],
        )
    assert exc.value.code == "unapproved_or_unstaged"

    # homecare_audio_isolation.run_stage を実サブプロセススタブ経由で通過できること。
    stub_script = (
        "import json, sys; "
        "raw = sys.stdin.buffer.read().split(b'\\n', 2)[2]; "
        "n = len(raw) // 2; "
        "print(json.dumps([{'n': 0, 'start_sample': 0, 'end_sample': n, 'text': '隔離経由合成', 'device': 'cpu'}]))"
    )
    res = asr.run_asr(
        pcm,
        sr,
        command_for_chunk=lambda _plan, _spec: [sys.executable, "-c", stub_script],
        launch_guard=nullcontext,
        temp_root=tmp_path / "tmp_iso",
    )
    assert res.silent is False
    assert len(res.segments) == 1
    assert res.segments[0]["text"] == "隔離経由合成"
    assert res.auxiliary["actual_device"] == "cpu"
    assert res.auxiliary["device_verified"] is True
    assert res.auxiliary["released"] is True


# =====================================================================
# VA08 (#1667): Qwen3-ForcedAligner-0.6B MLX 日本語時刻補正アダプター
# =====================================================================


def test_va08_window_boundaries_299_300_301_and_60min_remainder():
    sr = asr.SAMPLE_RATE

    # 299 秒 -> 1 窓（<= 300 秒）
    rows_299 = [
        {"n": 0, "start_sample": 0, "end_sample": 150 * sr, "text": "前半"},
        {"n": 1, "start_sample": 150 * sr, "end_sample": 299 * sr, "text": "後半"},
    ]
    w299 = asr.build_align_windows(rows_299, 299 * sr)
    assert len(w299) == 1
    assert w299[0].sample_count == 299 * sr <= asr.ALIGN_WINDOW_MAX_SAMPLES

    # 300 秒ちょうど -> 1 窓（厳密に ALIGN_WINDOW_MAX_SAMPLES）
    rows_300 = [
        {"n": 0, "start_sample": 0, "end_sample": 150 * sr, "text": "前半"},
        {"n": 1, "start_sample": 150 * sr, "end_sample": 300 * sr, "text": "後半"},
    ]
    w300 = asr.build_align_windows(rows_300, 300 * sr)
    assert len(w300) == 1
    assert w300[0].sample_count == asr.ALIGN_WINDOW_MAX_SAMPLES

    # 301 秒 -> 必ず 2 窓以上へ分割され、前後余白込みで全窓 <= 300 秒。
    rows_301 = [
        {"n": 0, "start_sample": 0, "end_sample": 150 * sr, "text": "前半"},
        {"n": 1, "start_sample": 150 * sr, "end_sample": 301 * sr, "text": "後半"},
    ]
    w301 = asr.build_align_windows(rows_301, 301 * sr, pad_before_samples=sr // 2, pad_after_samples=sr // 2)
    assert len(w301) == 2
    assert all(w.sample_count <= asr.ALIGN_WINDOW_MAX_SAMPLES for w in w301)

    # 余白込みで 300 秒を超える 299.8 秒 + 余白 0.5 秒のケースでも 300 秒を超えないこと。
    rows_pad = [
        {"n": 0, "start_sample": sr, "end_sample": 150 * sr, "text": "前半"},
        {"n": 1, "start_sample": 150 * sr, "end_sample": int(300.6 * sr), "text": "後半"},
    ]
    w_pad = asr.build_align_windows(rows_pad, 302 * sr, pad_before_samples=sr // 2, pad_after_samples=sr // 2)
    assert len(w_pad) == 2
    assert all(w.sample_count <= asr.ALIGN_WINDOW_MAX_SAMPLES for w in w_pad)

    # 60 分端数（3599.7 秒 + 0.3 秒端数 = 3600 秒）で全窓 <= 300 秒かつ末尾まで網羅。
    total_60 = 3600 * sr
    rows_60 = [
        {"n": i, "start_sample": i * 180 * sr, "end_sample": (i + 1) * 180 * sr - sr, "text": f"発言{i}"}
        for i in range(19)
    ]
    rows_60.append({"n": 19, "start_sample": 19 * 180 * sr, "end_sample": 3599 * sr + int(0.7 * sr), "text": "終盤"})
    rows_60.append({"n": 20, "start_sample": 3599 * sr + int(0.7 * sr), "end_sample": total_60, "text": "端数"})
    w60 = asr.build_align_windows(rows_60, total_60)
    assert all(w.sample_count <= asr.ALIGN_WINDOW_MAX_SAMPLES for w in w60)
    covered_indices = [idx for w in w60 for idx in w.segment_indices]
    assert covered_indices == list(range(len(rows_60)))
    assert w60[-1].window_end_sample == total_60


def test_va08_requires_asr_release_before_starting(tmp_path):
    sr = asr.SAMPLE_RATE
    pcm = _tone_pcm(2 * sr)
    asr_rows = [{"n": 0, "start_sample": 0, "end_sample": 2 * sr, "text": "合成発話"}]
    dict_path, dict_sha = _write_dict_file(tmp_path, ["合成発話"])
    called = False

    def runner(_w, _b, _toks):
        nonlocal called
        called = True
        return []

    # 未確認フラグでは起動禁止。
    with pytest.raises(asr.AudioAlignError) as exc1:
        asr.run_forced_alignment(
            asr_rows, pcm, 2 * sr, asr_released=False,
            dictionary_path=dict_path, dictionary_sha256=dict_sha, align_runner=runner,
        )
    assert exc1.value.code == "asr_release_unverified"
    assert called is False

    # 未解放 ReleaseReport でも起動禁止。
    with pytest.raises(asr.AudioAlignError) as exc2:
        asr.run_forced_alignment(
            asr_rows, pcm, 2 * sr,
            asr_release_report=isolation.ReleaseReport(released=False, pending_reasons=("process_group_alive",)),
            dictionary_path=dict_path, dictionary_sha256=dict_sha, align_runner=runner,
        )
    assert exc2.value.code == "asr_release_unverified"
    assert called is False

    # 解放確認済みなら起動する。
    res = asr.run_forced_alignment(
        asr_rows, pcm, 2 * sr,
        asr_release_report=isolation.ReleaseReport(released=True),
        dictionary_path=dict_path, dictionary_sha256=dict_sha,
        align_runner=lambda _w, _b, toks: [
            {"segment_n": t["segment_n"], "char_start": t["char_start"], "char_end": t["char_end"],
             "local_start_sample": 0, "local_end_sample": sr}
            for t in toks
        ],
    )
    assert res.report["aligned_words"] == 1


def test_va08_preserves_original_offsets_for_medical_numbers_negation_and_combining_chars(tmp_path):
    sr = asr.SAMPLE_RATE
    # 薬品名、0.5 対 5、単位、漢字かな、繰り返し、句読点、否定、Unicode 結合文字（NFD 濁点・半濁点・異体字）を含む原文。
    text0 = "ロキソフ\u309aロフェン0.5mgは飲んて\u3099いません。はい、はい。"
    text1 = "5mgて\u3099はなく、アムロシ\u3099ヒ\u309aン2.5錠て\u3099す。"
    asr_rows = [
        {"n": 0, "start_sample": 1 * sr, "end_sample": 5 * sr, "text": text0},
        {"n": 1, "start_sample": 8 * sr, "end_sample": 12 * sr, "text": text1},
    ]
    total = 13 * sr
    # [0..1s] 無音, [1..5s] 音声, [5..8s] 無音, [8..12s] 音声, [12..13s] 無音
    pcm = _silence_pcm(sr) + _tone_pcm(4 * sr) + _silence_pcm(3 * sr) + _tone_pcm(4 * sr) + _silence_pcm(sr)
    dict_path, dict_sha = _write_dict_file(tmp_path, ["ロキソフ\u309aロフェン", "アムロシ\u3099ヒ\u309aン"])

    # 既存引用オフセット（結合文字の前後を含む）。
    citations = [
        {"segment_n": 0, "char_start": 0, "char_end": 9, "excerpt": "ロキソフ\u309aロフェン"},
        {"segment_n": 0, "char_start": 9, "char_end": 12, "excerpt": "0.5"},
        {"segment_n": 0, "char_start": 12, "char_end": 14, "excerpt": "mg"},
        {"segment_n": 1, "char_start": 0, "char_end": 1, "excerpt": "5"},
    ]
    assert text0[0:9] == "ロキソフ\u309aロフェン"
    assert text0[9:12] == "0.5"
    assert text1[0:1] == "5"

    def deterministic_aligner(window, _buf, tokens):
        out = []
        # 各トークンを該当セグメントの絶対範囲内（窓相対座標）へ配置する。
        by_seg: dict[int, list[dict]] = {}
        for t in tokens:
            by_seg.setdefault(t["segment_n"], []).append(t)
        for _seg_n, seg_toks in by_seg.items():
            seg_st = seg_toks[0]["segment_start_sample"] - window.window_start_sample
            seg_en = seg_toks[0]["segment_end_sample"] - window.window_start_sample
            step = (seg_en - seg_st) // max(1, len(seg_toks))
            for i, tok in enumerate(seg_toks):
                out.append({
                    "segment_n": tok["segment_n"],
                    "char_start": tok["char_start"],
                    "char_end": tok["char_end"],
                    "local_start_sample": seg_st + i * step,
                    "local_end_sample": seg_st + i * step + max(10, step // 2),
                })
        return out

    # 参照時刻を用意して時刻誤差報告も検証する。
    ref = {(0, 0, 9): (1 * sr + 160, 1 * sr + 800)}
    res = asr.run_forced_alignment(
        asr_rows,
        pcm,
        total,
        asr_released=True,
        dictionary_path=dict_path,
        dictionary_sha256=dict_sha,
        align_runner=deterministic_aligner,
        reference_word_timings=ref,
    )
    # 既存 n・text・引用オフセットが完全に不変であること。
    assert asr.verify_citation_offsets_preserved(asr_rows, res, citations) is True
    # 全トークンの char_start:char_end が原文の正確な部分文字列を指すこと（0.5 と 5 が別トークン）。
    surfaces = [res.segments[w["segment_n"]]["text"][w["char_start"]:w["char_end"]] for w in res.words]
    assert "ロキソフ\u309aロフェン" in surfaces
    assert "0.5" in surfaces
    assert "5" in surfaces
    assert "mg" in surfaces
    assert "2.5" in surfaces
    assert "錠" in surfaces
    assert surfaces.count("はい") == 2
    assert "、" in surfaces and "。" in surfaces
    assert any("飲" in s or "いません" in s for s in surfaces)
    # 無音スキップ後のセグメント 1 の時刻が元の絶対サンプル位置（8 秒以降）へ復元されていること。
    seg1_words = [w for w in res.words if w["segment_n"] == 1 and w["status"] == "aligned"]
    assert seg1_words and seg1_words[0]["start_sample"] >= 8 * sr
    # 時刻誤差と未対応語分母・旧記録再計算不要が報告されること。
    assert res.report["total_words"] == len(res.words)
    assert res.report["timing_error"]["reference_available"] is True
    assert res.report["timing_error"]["evaluated_word_count"] == 1
    assert res.report["requires_legacy_recomputation"] is False


def test_va08_forbids_bridging_across_audio_gaps():
    sr = asr.SAMPLE_RATE
    # 合計 10 秒しかないが、5 秒地点に音声切断（gap_boundaries / has_gap / 別 audio_id）がある。
    rows_gap = [
        {"n": 0, "start_sample": 1 * sr, "end_sample": 4 * sr, "text": "中断前", "has_gap": True},
        {"n": 1, "start_sample": 6 * sr, "end_sample": 9 * sr, "text": "中断後"},
    ]
    windows = asr.build_align_windows(
        rows_gap,
        10 * sr,
        gap_boundaries=[5 * sr],
        pad_before_samples=2 * sr,
        pad_after_samples=2 * sr,
    )
    assert len(windows) == 2
    assert windows[0].segment_indices == (0,)
    assert windows[1].segment_indices == (1,)
    # 余白が 5 秒のギャップ境界を絶対にまたがないこと。
    assert windows[0].window_end_sample <= 4 * sr < 5 * sr
    assert windows[1].window_start_sample >= 6 * sr > 5 * sr

    # 異なる audio_id（録音区間）も同様に連結禁止。
    rows_ids = [
        {"n": 0, "start_sample": 0, "end_sample": 2 * sr, "text": "区間A", "audio_id": "a1"},
        {"n": 1, "start_sample": 2 * sr, "end_sample": 4 * sr, "text": "区間B", "audio_id": "a2"},
    ]
    w_ids = asr.build_align_windows(rows_ids, 4 * sr)
    assert len(w_ids) == 2


def test_va08_abnormal_missing_or_dictionary_missing_marks_unaligned_without_uniform_interpolation(tmp_path):
    sr = asr.SAMPLE_RATE
    asr_rows = [{"n": 0, "start_sample": 0, "end_sample": 4 * sr, "text": "薬を飲みました。"}]
    pcm = _tone_pcm(2 * sr) + _silence_pcm(2 * sr)

    # 1. 辞書不足・SHA 不一致 -> 均等割付せず全語を unaligned にし、誤った音を再生させない。
    res_no_dict = asr.run_forced_alignment(
        asr_rows,
        pcm,
        4 * sr,
        asr_released=True,
        dictionary_path=tmp_path / "missing_dict.txt",
        dictionary_sha256="a" * 64,
    )
    assert res_no_dict.report["dictionary_verified"] is False
    assert res_no_dict.report["aligned_words"] == 0
    assert res_no_dict.report["unaligned_words"] == res_no_dict.report["total_words"] > 0
    assert all(w["status"] == "unaligned" and w["start_sample"] is None and w["end_sample"] is None for w in res_no_dict.words)
    # 承認条件に基づく分離なし発言時刻への復帰判定が発火すること。
    fb = asr.evaluate_alignment_fallback(res_no_dict)
    assert fb["should_fallback_to_segment_timing"] is True
    assert "dictionary_unverified_or_missing" in fb["triggered_conditions"]
    assert fb["preserves_segment_n"] is True
    assert fb["requires_legacy_recomputation"] is False

    # 2. 時刻異常（範囲外・逆転・無音区間・欠測・窓境界曖昧）を混ぜても均等割付せず unaligned にする。
    dict_path, dict_sha = _write_dict_file(tmp_path, ["飲みました"])

    def buggy_aligner(_w, _b, toks):
        assert len(toks) >= 4
        return [
            # 語 0: 正常（非ゼロ区間 [0, 1s)）
            {"segment_n": 0, "char_start": toks[0]["char_start"], "char_end": toks[0]["char_end"],
             "local_start_sample": 0, "local_end_sample": sr},
            # 語 1: 時刻逆転（非単調）
            {"segment_n": 0, "char_start": toks[1]["char_start"], "char_end": toks[1]["char_end"],
             "local_start_sample": sr // 2, "local_end_sample": sr + 100},
            # 語 2: 無音区間（[2s, 3s) は全ゼロ）を指す異常時刻 -> 誤再生防止のため unaligned
            {"segment_n": 0, "char_start": toks[2]["char_start"], "char_end": toks[2]["char_end"],
             "local_start_sample": 2 * sr, "local_end_sample": 3 * sr},
            # 語 3: 窓境界曖昧フラグ -> unaligned
            {"segment_n": 0, "char_start": toks[3]["char_start"], "char_end": toks[3]["char_end"],
             "local_start_sample": sr, "local_end_sample": 2 * sr, "boundary_ambiguous": True},
            # 残りの語は欠測（返さない）
        ]

    res_buggy = asr.run_forced_alignment(
        asr_rows,
        pcm,
        4 * sr,
        asr_released=True,
        dictionary_path=dict_path,
        dictionary_sha256=dict_sha,
        align_runner=buggy_aligner,
    )
    assert res_buggy.words[0]["status"] == "aligned"
    assert res_buggy.words[0]["start_sample"] == 0 and res_buggy.words[0]["end_sample"] == sr
    for w in res_buggy.words[1:]:
        assert w["status"] == "unaligned"
        assert w["start_sample"] is None and w["end_sample"] is None
    assert res_buggy.segments[0]["n"] == 0
    assert res_buggy.segments[0]["text"] == "薬を飲みました。"


# =====================================================================
# VA26 (#1685): MLX 8bit と軽量認識候補の同一条件差替え
# =====================================================================


def test_va26_candidate_specs_separate_quantization_dict_weight_and_reject_unsupported():
    fp16 = asr.resolve_asr_candidate(asr.BASELINE_CANDIDATE_ID)
    int8 = asr.resolve_asr_candidate(asr.EIGHTBIT_CANDIDATE_ID)
    small = asr.resolve_asr_candidate(asr.LIGHTWEIGHT_CANDIDATE_ID)

    # 量子化・重み版・モデル規模ごとに構成指紋が完全に分離されていること。
    assert len({fp16.config_digest(), int8.config_digest(), small.config_digest()}) == 3
    assert fp16.quantization != int8.quantization
    assert fp16.weight_revision != int8.weight_revision != small.weight_revision
    # 辞書 SHA が変われば同一候補でも指紋が変わること。
    assert fp16.config_digest(dictionary_sha256="a" * 64) != fp16.config_digest(dictionary_sha256="b" * 64)

    # 未対応の日本語特化候補（parakeet_ja）は構造化された理由を返し、対応済みと偽らない。
    assert asr.ASR_CANDIDATE_SPECS[asr.UNSUPPORTED_PARAKEET_ID].supported is False
    pub = asr.ASR_CANDIDATE_SPECS[asr.UNSUPPORTED_PARAKEET_ID].public()
    assert pub["supported"] is False
    assert pub["claimed_supported"] is False
    assert "unsupported_runtime_deferred" in pub["reasons"]
    with pytest.raises(asr.AudioCandidateError) as exc:
        asr.resolve_asr_candidate(asr.UNSUPPORTED_PARAKEET_ID)
    assert exc.value.code == "unsupported_runtime_deferred"


def test_va26_same_condition_comparison_fp16_vs_8bit_vs_0_6b():
    sr = asr.SAMPLE_RATE
    pcm = _tone_pcm(3 * sr)

    def make_runner(text: str, shift: int = 0):
        return lambda plan, _b, _s: {
            "actual_device": "mlx_gpu",
            "segments": [{
                "start_sample": shift,
                "end_sample": plan.sample_count,
                "text": text,
                "device": "mlx_gpu",
            }],
        }

    res_fp16 = asr.run_asr(
        pcm, 3 * sr, candidate_id=asr.BASELINE_CANDIDATE_ID,
        residency_state="warm_after_resident",
        stage_runner=make_runner("アムロジピン0.5mgは飲んでいません", shift=0),
    )
    res_8bit = asr.run_asr(
        pcm, 3 * sr, candidate_id=asr.EIGHTBIT_CANDIDATE_ID,
        residency_state="warm_after_resident",
        stage_runner=make_runner("アムロジピン0.5mgは飲んでいません", shift=160),
    )
    res_06b = asr.run_asr(
        pcm, 3 * sr, candidate_id=asr.LIGHTWEIGHT_CANDIDATE_ID,
        residency_state="warm_after_resident",
        stage_runner=make_runner("アムロジピン5mgは飲みました", shift=320),
    )

    cond = asr.ComparisonCondition(
        pcm_sha256=res_fp16.auxiliary["pcm_sha256"],
        chunk_plan_digest=res_fp16.auxiliary["chunk_plan_digest"],
        aligner_digest="1" * 64,
        diarizer_mode="none",
        diarizer_digest="0" * 64,
        device_policy="metal",
        macos_version="15.0",
        arch="arm64",
        residency_state="warm_after_resident",
    )

    rep_8bit = asr.compare_asr_candidates(
        res_fp16, res_8bit,
        baseline_condition=cond,
        candidate_condition=cond,
        candidate_spec=asr.ASR_CANDIDATE_SPECS[asr.EIGHTBIT_CANDIDATE_ID],
        key_terms=("アムロジピン",),
        baseline_perf={"load_ms": 1200, "peak_memory_bytes": 4_000_000_000, "normal_task_delay_ms": 80},
        candidate_perf={"load_ms": 700, "peak_memory_bytes": 2_200_000_000, "normal_task_delay_ms": 35},
    )
    assert rep_8bit.comparable is True
    assert rep_8bit.status == "comparable"
    assert rep_8bit.diffs["negations"]["changed"] is False
    assert rep_8bit.diffs["numbers"]["changed"] is False
    assert rep_8bit.diffs["original_sample_positions"]["max_sample_delta"] == 160
    assert rep_8bit.performance["candidate"]["peak_memory_bytes"] == 2_200_000_000
    assert rep_8bit.recommended_for_production is False
    assert rep_8bit.auto_apply is False

    rep_06b = asr.compare_asr_candidates(
        res_fp16, res_06b,
        baseline_condition=cond,
        candidate_condition=cond,
        candidate_spec=asr.ASR_CANDIDATE_SPECS[asr.LIGHTWEIGHT_CANDIDATE_ID],
        key_terms=("アムロジピン",),
    )
    assert rep_06b.comparable is True
    # 0.6B で否定（「飲んでいません」->「飲みました」）と数値（0.5mg -> 5mg）の差が検出されること。
    assert rep_06b.diffs["negations"]["changed"] is True
    assert rep_06b.diffs["numbers"]["changed"] is True
    assert rep_06b.diffs["original_sample_positions"]["max_sample_delta"] == 320


def test_va26_uncomparable_and_unexecuted_on_quant_layer_device_memory_and_condition_mismatch():
    sr = asr.SAMPLE_RATE
    pcm = _tone_pcm(2 * sr)
    spec_8bit = asr.ASR_CANDIDATE_SPECS[asr.EIGHTBIT_CANDIDATE_ID]

    # 1. ファイル名だけ同じ別量子化（model.safetensors だが中身が fp16）。
    chk_quant = asr.verify_candidate_artifacts(
        spec_8bit,
        staged_metadata={"weight_filename": "model.safetensors", "quantization": "fp16"},
    )
    assert chk_quant.ok is False
    assert chk_quant.status == "uncomparable"
    assert chk_quant.reason == "quantization_mismatch_same_filename"

    # 2. 未対応レイヤー。
    chk_layer = asr.verify_candidate_artifacts(
        spec_8bit,
        staged_metadata={"quantization": "int8_mlx", "unsupported_layers": ["custom_q_proj"]},
    )
    assert chk_layer.ok is False
    assert chk_layer.status == "unexecuted"
    assert chk_layer.reason == "unsupported_layer"

    # 3. メモリ不足。
    chk_mem = asr.verify_candidate_artifacts(spec_8bit, available_memory_bytes=512 * 1024 * 1024)
    assert chk_mem.ok is False
    assert chk_mem.status == "unexecuted"
    assert chk_mem.reason == "insufficient_memory"

    # run_asr でも未対応レイヤー・同名別量子化・メモリ不足を即拒否すること。
    with pytest.raises(asr.AudioCandidateError) as e_mem:
        asr.run_asr(
            pcm, 2 * sr, candidate_id=asr.EIGHTBIT_CANDIDATE_ID,
            available_memory_bytes=512 * 1024 * 1024,
            stage_runner=lambda plan, _b, _s: [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成"}],
        )
    assert e_mem.value.code == "insufficient_memory"

    # 4. 実行デバイス差（FP16 は mlx_gpu、8bit は cpu）-> uncomparable かつ順位付け禁止。
    res_gpu = asr.run_asr(
        pcm, 2 * sr, candidate_id=asr.BASELINE_CANDIDATE_ID,
        stage_runner=lambda plan, _b, _s: {
            "actual_device": "mlx_gpu",
            "segments": [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成"}],
        },
    )
    res_cpu = asr.run_asr(
        pcm, 2 * sr, candidate_id=asr.EIGHTBIT_CANDIDATE_ID,
        stage_runner=lambda plan, _b, _s: {
            "actual_device": "cpu",
            "segments": [{"start_sample": 0, "end_sample": plan.sample_count, "text": "合成"}],
        },
    )
    cond_a = asr.ComparisonCondition(
        pcm_sha256=res_gpu.auxiliary["pcm_sha256"],
        chunk_plan_digest=res_gpu.auxiliary["chunk_plan_digest"],
        aligner_digest="1" * 64,
        diarizer_mode="none",
        diarizer_digest="0" * 64,
        device_policy="metal",
        macos_version="15.0",
        arch="arm64",
    )
    rep_dev = asr.compare_asr_candidates(
        res_gpu, res_cpu, baseline_condition=cond_a, candidate_condition=cond_a, candidate_spec=spec_8bit,
    )
    assert rep_dev.comparable is False
    assert rep_dev.status == "uncomparable"
    assert rep_dev.reason == "device_mismatch"
    assert rep_dev.ranking is None

    # 5. 異条件（OS や話者構成違い）-> uncomparable かつ順位付けなし。
    cond_b = asr.ComparisonCondition(
        pcm_sha256=res_gpu.auxiliary["pcm_sha256"],
        chunk_plan_digest=res_gpu.auxiliary["chunk_plan_digest"],
        aligner_digest="1" * 64,
        diarizer_mode="pyannote_local",
        diarizer_digest="2" * 64,
        device_policy="metal",
        macos_version="15.0",
        arch="arm64",
    )
    rep_cond = asr.compare_asr_candidates(
        res_gpu, res_gpu, baseline_condition=cond_a, candidate_condition=cond_b, candidate_spec=spec_8bit,
    )
    assert rep_cond.comparable is False
    assert rep_cond.status == "uncomparable"
    assert rep_cond.reason == "condition_mismatch"
    assert rep_cond.ranking is None

    # 6. 事前確認失敗（同名別量子化・未対応レイヤー・メモリ不足）でも比較不能/未実施を返す。
    for chk, expected_status in (
        (chk_quant, "uncomparable"),
        (chk_layer, "unexecuted"),
        (chk_mem, "unexecuted"),
    ):
        rep_fail = asr.compare_asr_candidates(
            res_gpu, None, baseline_condition=cond_a, candidate_condition=cond_a,
            candidate_spec=spec_8bit, candidate_artifact_check=chk,
        )
        assert rep_fail.comparable is False
        assert rep_fail.status == expected_status
        assert rep_fail.reason == chk.reason
        assert rep_fail.ranking is None
        assert rep_fail.blocks_baseline_acceptance is False


def test_va26_fp16_approval_and_jobs_not_inherited_and_cache_not_reused_after_asr_change(tmp_path):
    fp16_spec = asr.ASR_CANDIDATE_SPECS[asr.BASELINE_CANDIDATE_ID]
    int8_spec = asr.ASR_CANDIDATE_SPECS[asr.EIGHTBIT_CANDIDATE_ID]
    fp16_digest = fp16_spec.config_digest()
    int8_digest = int8_spec.config_digest()

    # 1. FP16 の承認は 8bit へ引き継がれない。
    ok_inh, reason_inh = asr.can_inherit_approval(fp16_digest, int8_digest)
    assert ok_inh is False and reason_inh == "approval_not_inherited"
    assert asr.can_inherit_approval(fp16_digest, fp16_digest) == (True, "")

    # 2. 既存ジョブの ASR 指紋は別候補へ引き継がれない。
    ok_job, reason_job = asr.can_inherit_job(fp16_digest, int8_digest)
    assert ok_job is False and reason_job == "job_asr_digest_mismatch"

    # 3. 構成台帳の全工程指紋と配置実体・承認を結び付けて照合し、FP16 承認で 8bit 本番ゲートを通さない。
    gen_dir = tmp_path / "data/homecare_transcription/v2/generations/g-fp16"
    gen_dir.mkdir(parents=True, exist_ok=True)
    gen_dir.chmod(0o700)
    weight_file = gen_dir / "asr/weights.bin"
    weight_file.parent.mkdir(parents=True, exist_ok=True)
    weight_file.parent.chmod(0o700)
    weight_bytes = b"synth-qwen3-fp16-weights"
    weight_file.write_bytes(weight_bytes)
    weight_file.chmod(0o400)
    weight_sha = hashlib.sha256(weight_bytes).hexdigest()

    import homecare_audio_registry as reg

    fp16_entry = {
        "entry_id": "fp16-none",
        "display_name": "Qwen3-ASR 1.7B FP16",
        "acquired_at": 1700000000,
        "generation_id": "g-fp16",
        "asr": {
            "method": fp16_spec.candidate_id,
            "runtime_version": fp16_spec.runtime_version,
            "quantization": fp16_spec.quantization,
            "segmentation": {"window_sec": 30},
            "thresholds": {"no_speech": 0.6},
        },
        "aligner": {"method": "none"},
        "diarizer": {"method": "none"},
        "merge_rule": {"rule": "asr_only", "version": "1.0"},
        "device_policy": "metal",
        "artifacts": [synthetic_engine(gen_dir), {
            "role": "asr_weights",
            "relpath": "asr/weights.bin",
            "size": len(weight_bytes),
            "sha256": weight_sha,
        }],
    }
    reg_path = tmp_path / reg.V2_REGISTRY_REL
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path.parent.chmod(0o700)
    reg_path.write_text(json.dumps({"version": 2, "candidates": [fp16_entry]}, ensure_ascii=False), encoding="utf-8")
    reg_path.chmod(0o600)
    inspected = reg.inspect(tmp_path, verify_hashes=True, macos_version="15.0", arch="arm64")
    full_fp16_digest = inspected.candidates[0].config_digest

    level = {
        "corpus": contract.VISIT_SCRIPT,
        "cases": 1,
        "scoring_version": "v2.0",
        "maximum": {k: 0.5 for k in contract.METRICS},
    }
    criteria_path = tmp_path / "criteria.json"
    criteria_path.write_text(json.dumps({audio_approval.CODE_V2: level}), encoding="utf-8")
    report = audio_approval.build_v2_report(
        config_digest=full_fp16_digest,
        diarizer_mode="none",
        corpus=contract.VISIT_SCRIPT,
        criteria_level=level,
        cases=1,
        metrics={k: 0.1 for k in contract.METRICS},
        seconds=1.0,
        audio_pcm_sha256="1" * 64,
        reference_sha256="2" * 64,
        scoring_version="v2.0",
        run_conditions_sha256="3" * 64,
        output_sha256="4" * 64,
    )
    audio_approval.accept_v2_approval(
        tmp_path,
        report,
        confirm_human=True,
        reason="合成 FP16 承認テスト",
        criteria_path=criteria_path,
        activate=True,
        now=1700000100,
        macos_version="15.0",
        arch="arm64",
    )
    assert asr.check_production_asr_gate(
        tmp_path, fp16_spec, config_digest=full_fp16_digest,
        criteria_path=criteria_path, now=1700000105, macos_version="15.0", arch="arm64",
    ) == (True, "")
    assert asr.check_production_asr_gate(
        tmp_path, int8_spec, criteria_path=criteria_path, now=1700000105, macos_version="15.0", arch="arm64",
    ) == (False, "unapproved_or_unstaged")
    # 配置実体が改ざんされたら FP16 でも即座に拒否されること。
    weight_file.chmod(0o600)
    weight_file.write_bytes(b"tampered-weights")
    weight_file.chmod(0o400)
    assert asr.check_production_asr_gate(
        tmp_path, fp16_spec, config_digest=full_fp16_digest,
        criteria_path=criteria_path, now=1700000105, macos_version="15.0", arch="arm64",
    ) == (False, "unapproved_or_unstaged")

    # 4. ASR 変更後に古い認識結果キャッシュを再利用しないこと。
    sr = asr.SAMPLE_RATE
    pcm = _tone_pcm(sr)
    fp16_run = asr.run_asr(
        pcm, sr, candidate_id=asr.BASELINE_CANDIDATE_ID,
        stage_runner=lambda plan, _b, _s: [{"start_sample": 0, "end_sample": plan.sample_count, "text": "旧FP16結果"}],
    )
    old_cache = {
        "cache_key": fp16_run.auxiliary["cache_key"],
        "config_digest": fp16_run.auxiliary["config_digest"],
        "pcm_sha256": fp16_run.auxiliary["pcm_sha256"],
        "segments": fp16_run.segments_list(),
    }
    with pytest.raises(asr.AudioCandidateError) as exc_stale:
        asr.run_asr(
            pcm, sr, candidate_id=asr.EIGHTBIT_CANDIDATE_ID,
            cached_result=old_cache,
            stage_runner=lambda plan, _b, _s: [{"start_sample": 0, "end_sample": plan.sample_count, "text": "新8bit結果"}],
        )
    assert exc_stale.value.code == "stale_asr_cache"


def test_va26_list_asr_candidates_is_self_describing_and_extensible_without_ui_list_change(tmp_path):
    # 旧 v1 ASR manifest を配置しておく（旧 ASR を残したまま候補に現れること）。
    v1_dir = tmp_path / "data/homecare_transcription"
    v1_dir.mkdir(parents=True)
    v1_manifest = v1_dir / "manifest.json"
    v1_manifest.write_text(json.dumps({"engine": "a" * 64, "model": "b" * 64}), encoding="utf-8")
    v1_manifest.chmod(0o600)

    # 動的追加候補（画面固定リストを変えずにそのまま一覧へ出現すること）。
    extra = {
        "qwen3_asr_0_6b_mlx_8bit": asr.AsrCandidateSpec(
            candidate_id="qwen3_asr_0_6b_mlx_8bit",
            display_name="Qwen3-ASR 0.6B (MLX 8bit 拡張候補)",
            role="lightweight_control",
            supported=True,
            runtime="mlx",
            model_family="qwen3_asr",
            parameter_scale="0.6B",
            quantization="int8_mlx",
            weight_revision="qwen3-asr-0.6b-mlx-8bit-r1",
            dictionary_version="ja-align-dict-v1",
        ),
    }

    items = asr.list_asr_candidates(tmp_path, extra_specs=extra, macos_version="15.0", arch="arm64")
    ids = [item["candidate_id"] for item in items]
    assert asr.BASELINE_CANDIDATE_ID in ids
    assert asr.EIGHTBIT_CANDIDATE_ID in ids
    assert asr.LIGHTWEIGHT_CANDIDATE_ID in ids
    assert asr.UNSUPPORTED_PARAKEET_ID in ids
    assert "qwen3_asr_0_6b_mlx_8bit" in ids
    assert "legacy_v1_asr" in ids

    # 実測前に本番推奨・自動適用されないこと、ローカルパスが漏れないこと。
    for item in items:
        assert item["recommended_for_production"] is False
        assert item["auto_apply"] is False
    serialized = json.dumps(items, ensure_ascii=False)
    assert str(tmp_path) not in serialized


def test_sound_without_any_speech_span_is_not_reported_as_silence():
    total = asr.SAMPLE_RATE
    with pytest.raises(asr.AudioAsrError) as exc:
        asr.run_asr(_tone_pcm(total), total, speech_spans=[], stage_runner=lambda _p, _b, _s: [])
    assert exc.value.code == "nonzero_pcm_empty_response"
    # 本当に無音なら、これまでどおり無音として返す。
    assert asr.run_asr(_silence_pcm(total), total, speech_spans=[], stage_runner=lambda _p, _b, _s: []).silent is True


def test_results_made_with_another_chunk_plan_are_not_compared():
    from dataclasses import replace

    total = 3 * asr.SAMPLE_RATE
    baseline, candidate = (
        asr.run_asr(
            _tone_pcm(total), total, candidate_id=candidate_id, residency_state="warm_after_resident",
            stage_runner=lambda plan, _b, _s: {"actual_device": "mlx_gpu", "segments": [{
                "start_sample": 0, "end_sample": plan.sample_count, "text": "合成の発言", "device": "mlx_gpu"}]},
        ) for candidate_id in (asr.BASELINE_CANDIDATE_ID, asr.EIGHTBIT_CANDIDATE_ID))
    condition = asr.ComparisonCondition(
        pcm_sha256=baseline.auxiliary["pcm_sha256"], chunk_plan_digest=baseline.auxiliary["chunk_plan_digest"],
        aligner_digest="1" * 64, diarizer_mode="none", diarizer_digest="0" * 64, device_policy="metal",
        macos_version="15.0", arch="arm64", residency_state="warm_after_resident",
    )

    def _compare(left, right, expected=condition):
        report = asr.compare_asr_candidates(
            left, right, baseline_condition=expected, candidate_condition=expected,
            candidate_spec=asr.ASR_CANDIDATE_SPECS[asr.EIGHTBIT_CANDIDATE_ID])
        return report.comparable, report.reason

    def _other_plan(result, digest):
        return replace(result, auxiliary={**result.auxiliary, "chunk_plan_digest": digest})

    assert _compare(baseline, candidate)[0] is True
    assert _compare(baseline, _other_plan(candidate, "e" * 64)) == (False, "condition_mismatch")
    assert _compare(_other_plan(baseline, "e" * 64), candidate) == (False, "condition_mismatch")
    for digest in ([], {}, None, "a" * 63, "z" * 64):
        left, right = _other_plan(baseline, digest), _other_plan(candidate, digest)
        assert _compare(baseline, right) == (False, "condition_mismatch")
        assert _compare(left, candidate) == (False, "condition_mismatch")
        assert _compare(left, right, replace(condition, chunk_plan_digest=digest)) == (False, "condition_mismatch")
