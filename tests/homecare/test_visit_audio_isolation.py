"""訪問録音の工程別隔離プロトコルv2・チャンク読取り・解放確認を合成データとスタブで検証する。"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import io
import math
import os
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

import homecare_audio_isolation as iso
import homecare_audio_probe as probe
import homecare_transcription_engine as engine

ASR_ROW = {"n": 0, "start_sample": 100, "end_sample": 1000, "text": "合成の発言です。"}
ALIGN_ROW = {
    "word_index": 0,
    "segment_n": 0,
    "char_start": 0,
    "char_end": 2,
    "start_sample": 100,
    "end_sample": 400,
    "status": "aligned",
}
DIARIZE_ROW = {"speaker_label": "SPEAKER_00", "start_sample": 100, "end_sample": 1000, "confidence": 0.9}


def _nonzero_pcm(samples: int = 16000) -> bytes:
    return b"\x01\x00" * samples


def _python_stub(script: str) -> list[str]:
    return [sys.executable, "-c", script]


@pytest.fixture(autouse=True)
def _clean_unreleased():
    iso.clear_unreleased_handles(force=True, group_alive=lambda _pgid: False)
    yield
    iso.clear_unreleased_handles(force=True, group_alive=lambda _pgid: False)


# ---- v1 互換性と v2 スキーマ・境界検証 ----

def test_v1_protocol_preserved_and_rejects_extra_keys():
    v1 = engine.Protocol.digest()
    v2 = iso.ProtocolV3.digest()
    assert iso.v1_digest() == v1
    assert v2 != v1
    # v1 の validate は余計なキーや重複区間を引き続き拒否する。
    for bad in (
        [{"n": 0, "start_sample": 0, "end_sample": 100, "text": "合成", "device": "cpu"}],
        [{"n": 0, "start_sample": 0, "end_sample": 100, "text": "合成", "speaker_label": "SPEAKER_00"}],
        [
            {"n": 0, "start_sample": 0, "end_sample": 500, "text": "合成A"},
            {"n": 1, "start_sample": 400, "end_sample": 800, "text": "合成B"},
        ],
    ):
        with pytest.raises(ValueError, match="invalid_fields"):
            engine.validate(bad, 16000)


def test_stage_and_total_limits_do_not_multiply_v1_unconditionally():
    assert iso.TOTAL_TIMEOUT == engine.TIMEOUT
    assert iso.TOTAL_TIMEOUT < engine.TIMEOUT * len(iso.STAGES)
    assert iso.TOTAL_OUTPUT_LIMIT < engine.OUTPUT_LIMIT * len(iso.STAGES)
    for stage in iso.STAGES:
        limit = iso.STAGE_LIMITS[stage]
        assert 0 < limit.timeout_s <= iso.TOTAL_TIMEOUT
        assert 0 < limit.output_limit_bytes <= engine.OUTPUT_LIMIT
        assert limit.max_rows > 0


def test_validate_asr_accepts_optional_fields_and_tail_boundary():
    rows = [
        {"n": 0, "start_sample": 0, "end_sample": 8000, "text": "前半", "device": "cpu", "chunk_index": 0},
        {"n": 1, "start_sample": 8000, "end_sample": 16000, "text": "後半", "chunk_index": 1},
    ]
    assert iso.validate_asr(rows, 16000) == rows


@pytest.mark.parametrize("bad", [
    [],  # 非ゼロ PCM の空出力はエラー
    [{**ASR_ROW, "extra": 1}],
    [{**ASR_ROW, "n": 1}],
    [{**ASR_ROW, "n": True}],
    [{**ASR_ROW, "start_sample": -1}],
    [{**ASR_ROW, "start_sample": 1000, "end_sample": 1000}],
    [{**ASR_ROW, "start_sample": 1200, "end_sample": 1000}],  # 時刻逆転
    [{**ASR_ROW, "end_sample": 16001}],  # 末尾境界超過
    [{**ASR_ROW, "text": "   "}],
    [{**ASR_ROW, "text": "合成\x00文字"}],
    [{**ASR_ROW, "device": "bad device with spaces"}],
    [{**ASR_ROW, "chunk_index": -1}],
    [{**ASR_ROW, "chunk_index": True}],
    [
        {"n": 0, "start_sample": 100, "end_sample": 1000, "text": "重なりA"},
        {"n": 1, "start_sample": 999, "end_sample": 2000, "text": "重なりB"},
    ],
])
def test_validate_asr_rejects_invalid_and_overlapping(bad):
    with pytest.raises(ValueError, match="invalid_fields"):
        iso.validate_asr(bad, 16000)


def test_validate_align_allows_unaligned_none_and_rejects_fake_timestamps():
    asr_rows = [{"n": 0, "start_sample": 100, "end_sample": 1000, "text": "合成薬AA"}]
    valid = [
        {**ALIGN_ROW, "word_index": 0, "char_start": 0, "char_end": 2, "start_sample": 100, "end_sample": 500, "status": "aligned"},
        {**ALIGN_ROW, "word_index": 1, "char_start": 2, "char_end": 5, "start_sample": None, "end_sample": None, "status": "unaligned"},
    ]
    assert iso.validate_align(valid, 16000, asr_rows=asr_rows) == valid

    # unaligned なのに時刻を偽装している場合は必ず拒否。
    for forged in (
        [{**ALIGN_ROW, "status": "unaligned", "start_sample": 100, "end_sample": 200}],
        [{**ALIGN_ROW, "status": "unaligned", "start_sample": 0, "end_sample": None}],
        [{**ALIGN_ROW, "status": "unaligned", "start_sample": None, "end_sample": 0}],
        [{**ALIGN_ROW, "status": "aligned", "start_sample": None, "end_sample": 400}],
        # align での重複区間・時刻逆転も拒否。
        [
            {**ALIGN_ROW, "word_index": 0, "char_start": 0, "char_end": 2, "start_sample": 100, "end_sample": 500},
            {**ALIGN_ROW, "word_index": 1, "char_start": 2, "char_end": 4, "start_sample": 450, "end_sample": 700},
        ],
        [{**ALIGN_ROW, "char_end": 99}],
        [{**ALIGN_ROW, "end_sample": 16001}],
        [{**ALIGN_ROW, "extra": True}],
    ):
        with pytest.raises(ValueError, match="invalid_fields"):
            iso.validate_align(forged, 16000, asr_rows=asr_rows)


def test_validate_diarize_only_allows_overlap_and_anonymous_ids():
    # 重複話者区間（SPEAKER_00 と SPEAKER_01 が [500, 1000) で重なる）は diarize のみ許可。
    overlapping = [
        {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 1000, "confidence": 0.95},
        {"speaker_label": "SPEAKER_01", "start_sample": 500, "end_sample": 1500, "confidence": 0.8},
        {"speaker_label": "spk_2", "start_sample": 1500, "end_sample": 16000},
    ]
    assert iso.validate_diarize(overlapping, 16000) == overlapping

    for bad in (
        [],
        [{**DIARIZE_ROW, "speaker_label": "本人"}],
        [{**DIARIZE_ROW, "speaker_label": "山田太郎"}],
        [{**DIARIZE_ROW, "speaker_label": "Alice"}],
        [{**DIARIZE_ROW, "start_sample": 1000, "end_sample": 1000}],
        [{**DIARIZE_ROW, "start_sample": 1200, "end_sample": 1000}],  # 時刻逆転
        [
            {"speaker_label": "SPEAKER_00", "start_sample": 1000, "end_sample": 2000},
            {"speaker_label": "SPEAKER_01", "start_sample": 500, "end_sample": 1500},  # 開始時刻逆転
        ],
        [{**DIARIZE_ROW, "end_sample": 16001}],  # 末尾境界超過
        [{**DIARIZE_ROW, "confidence": 1.1}],
        [{**DIARIZE_ROW, "confidence": math.nan}],
        [{**DIARIZE_ROW, "confidence": True}],
        [{**DIARIZE_ROW, "extra": "x"}],
    ):
        with pytest.raises(ValueError, match="invalid_fields"):
            iso.validate_diarize(bad, 16000)


# ---- チャンク読取り（60分 PCM を複製しない） ----

def test_iter_pcm_chunks_streams_without_full_copy(tmp_path):
    pcm = _nonzero_pcm(2000)
    # 1. memoryview スライス（コピーなし）
    chunks = list(iso.iter_pcm_chunks(pcm, total_samples=2000, chunk_bytes=1024))
    assert all(isinstance(c, memoryview) for c in chunks)
    assert [len(c) for c in chunks] == [1024, 1024, 1024, 928]
    assert b"".join(bytes(c) for c in chunks) == pcm

    # 2. read_samples コールバック（60分相当の全体を一括ロードせず要求単位で読む）
    calls = []

    def reader(start: int, count: int) -> bytes:
        calls.append((start, count))
        return b"\x02\x00" * count

    streamed = list(iso.iter_pcm_chunks(None, total_samples=5000, chunk_bytes=2000, read_samples=reader))
    assert calls == [(0, 1000), (1000, 1000), (2000, 1000), (3000, 1000), (4000, 1000)]
    assert sum(len(c) for c in streamed) == 10000

    # 3. ファイル読取り（シンボリックリンクと奇数バイトは拒否）
    pcm_file = tmp_path / "audio.pcm"
    pcm_file.write_bytes(pcm)
    assert b"".join(iso.iter_pcm_chunks(pcm_file, total_samples=2000, chunk_bytes=1024)) == pcm
    link = tmp_path / "link.pcm"
    os.symlink(pcm_file, link)
    with pytest.raises(OSError):
        list(iso.iter_pcm_chunks(link, total_samples=2000, chunk_bytes=1024))
    odd = tmp_path / "odd.pcm"
    odd.write_bytes(b"\x01\x00\x01")
    with pytest.raises(ValueError, match="invalid_fields"):
        list(iso.iter_pcm_chunks(odd, chunk_bytes=1024))

    # 4. バイナリストリーム（複数工程で先頭から再利用可能）
    bio = io.BytesIO(pcm)
    assert b"".join(bytes(c) for c in iso.iter_pcm_chunks(bio, total_samples=2000, chunk_bytes=1024)) == pcm
    assert b"".join(bytes(c) for c in iso.iter_pcm_chunks(bio, total_samples=2000, chunk_bytes=1024)) == pcm


# ---- 実体再照合とサンドボックスコマンド ----

def test_verify_stage_artifact_and_command_refuse_tampering(tmp_path):
    sandbox = tmp_path / "sandbox-exec"
    sandbox.write_text("#!/bin/sh\n", encoding="utf-8")
    sandbox.chmod(0o755)
    folder = tmp_path / "data/homecare_transcription"
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    eng = folder / "asr_engine"
    mod = folder / "asr_model"
    eng.write_bytes(b"synthetic-engine")
    mod.write_bytes(b"synthetic-model")
    eng.chmod(0o600)
    mod.chmod(0o600)
    manifest = {
        "engine": hashlib.sha256(eng.read_bytes()).hexdigest(),
        "model": hashlib.sha256(mod.read_bytes()).hexdigest(),
    }
    argv = iso.stage_command(tmp_path, "asr", manifest, sandbox=str(sandbox), platform="darwin")
    assert argv[0] == str(sandbox) and argv[1] == "-p" and "(deny default)(deny network*)" in argv[2]
    assert argv[-4:] == ["--protocol", "3", "--stage", "asr"]

    # ハッシュ改ざんは audio_entity_changed で拒否。
    eng.write_bytes(b"tampered")
    with pytest.raises(iso.AudioIsolationError) as exc_info:
        iso.verify_stage_artifact(folder, "asr", manifest)
    assert exc_info.value.code == "audio_entity_changed"


def test_every_audio_profile_reads_the_root_directory_itself_and_nothing_below_it(tmp_path, monkeypatch):
    """"/" は literal の1行だけで許し、配下や全体の読取りは文面に入れない。"""
    root = tmp_path.resolve()
    sandbox = root / "sandbox-exec"
    sandbox.write_text("#!/bin/sh\n", encoding="utf-8")
    sandbox.chmod(0o755)
    monkeypatch.setattr(engine, "SANDBOX", str(sandbox))
    monkeypatch.setattr(engine.sys, "platform", "darwin")
    folder = root / "data/homecare_transcription"
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    for name in ("engine", "model", "asr_engine", "asr_model"):
        (folder / name).write_bytes(b"synthetic")
        (folder / name).chmod(0o600)
    manifest = dict.fromkeys(("engine", "model"), hashlib.sha256(b"synthetic").hexdigest())
    executable = root / "probe-engine"
    executable.write_bytes(b"synthetic")
    executable.chmod(0o700)
    workdir = root / "work"
    workdir.mkdir(mode=0o700)

    profiles = (
        probe.build_sandbox_profile(str(executable), (str(folder / "model"),), workdir),
        engine.command(root, manifest)[2],
        iso.stage_command(root, "asr", manifest, sandbox=str(sandbox), platform="darwin")[2],
    )

    for profile in profiles:
        assert profile.count('(allow file-read* (literal "/"))') == 1
        assert '(subpath "/")' not in profile
        assert "(allow file-read*)" not in profile and "(allow file*" not in profile
        assert "(allow default)" not in profile and "(deny network*)" in profile


# ---- 隔離子プロセスの異常系・境界・中断・解放確認 ----

def test_one_way_stall_handled_and_deadline_kills_child():
    # stdout を先に書きつつ stdin を遅れて読む片方向圧迫でもデッドロックしない。
    pcm = _nonzero_pcm(80000)  # 160 KiB (> 標準パイプバッファ)
    good_script = (
        "import json, sys; "
        "sys.stdout.write(json.dumps([{'n':0,'start_sample':0,'end_sample':80000,'text':'合成応答'}])); "
        "sys.stdout.flush(); "
        "data = sys.stdin.buffer.read(); "
        "assert len(data.split(b'\\n', 2)[2]) == 160000"
    )
    rows, out_bytes = iso.run_stage(
        "asr", pcm, 80000, _python_stub(good_script),
        deadline=time.monotonic() + 10.0,
        current=lambda: True,
        launch_guard=nullcontext,
        check_interval_s=0.05,
    )
    assert len(rows) == 1 and out_bytes > 0

    # stdin を一切読まずに居座る片方向詰まりは期限超過で確実に強制終了・解放される。
    stall_script = "import time; time.sleep(30)"
    with pytest.raises(TimeoutError) as exc_info:
        iso.run_stage(
            "asr", pcm, 80000, _python_stub(stall_script),
            deadline=time.monotonic() + 0.3,
            current=lambda: True,
            launch_guard=nullcontext,
            check_interval_s=0.05,
        )
    assert getattr(exc_info.value, "code", None) == "audio_deadline_exceeded"


def test_mid_stream_eof_on_stdin_and_stdout_rejected():
    pcm = _nonzero_pcm(80000)
    # 途中 EOF（stdin を読まずに閉じて終了）
    early_stdin_close = "import sys; sys.stdin.buffer.close(); sys.stdout.write('[]'); sys.stdout.flush()"
    with pytest.raises(iso.AudioIsolationError) as exc_info:
        iso.run_stage(
            "asr", pcm, 80000, _python_stub(early_stdin_close),
            deadline=time.monotonic() + 5.0,
            current=lambda: True,
            launch_guard=nullcontext,
            check_interval_s=0.05,
        )
    assert exc_info.value.code == "audio_stage_eof"

    # 途中 EOF（stdout が壊れた JSON のまま終了）
    truncated_stdout = "import sys; sys.stdin.buffer.read(); sys.stdout.write('[{\"n\":0')"
    with pytest.raises(iso.AudioIsolationError) as exc_info2:
        iso.run_stage(
            "asr", _nonzero_pcm(1000), 1000, _python_stub(truncated_stdout),
            deadline=time.monotonic() + 5.0,
            current=lambda: True,
            launch_guard=nullcontext,
            check_interval_s=0.05,
        )
    assert exc_info2.value.code == "audio_stage_eof"


@pytest.mark.parametrize("changed", [{"char_start": 1}, {"char_end": 3}, {"segment_n": 1}])
def test_align_response_must_match_a_requested_token(changed):
    # いずれも元の発言の範囲内だが、この組で時刻を求めてはいない。
    returned = {**ALIGN_ROW, **changed}
    script = f"import json, sys; sys.stdin.buffer.read(); print(json.dumps([{returned!r}]))"
    requested = [{"segment_n": 0, "char_start": 0, "char_end": 2}]
    with pytest.raises(ValueError, match="invalid_fields"):
        iso.run_stage(
            "align", _nonzero_pcm(), 16000, _python_stub(script),
            deadline=time.monotonic() + 5, current=lambda: True, launch_guard=nullcontext,
            asr_rows=[ASR_ROW, {**ASR_ROW, "n": 1, "start_sample": 1000, "end_sample": 2000}],
            align_input={"tokens": requested},
        )


def test_output_limit_exceeded_aborts_immediately_and_stderr_never_leaks():
    pcm = _nonzero_pcm(1000)
    noisy = (
        "import sys; sys.stdin.buffer.read(); "
        "sys.stderr.write('SENSITIVE_PATIENT_SECRET_LINE\\n'); sys.stderr.flush(); "
        "sys.stdout.write('x' * 4096); sys.stdout.flush()"
    )
    with pytest.raises(iso.AudioIsolationError) as exc_info:
        iso.run_stage(
            "asr", pcm, 1000, _python_stub(noisy),
            deadline=time.monotonic() + 5.0,
            current=lambda: True,
            launch_guard=nullcontext,
            output_limit=128,
            check_interval_s=0.05,
        )
    assert exc_info.value.code == "audio_output_limit_exceeded"
    assert "SENSITIVE_PATIENT_SECRET_LINE" not in str(exc_info.value)


def test_silence_skips_launch_and_silent_span_in_asr_is_rejected(monkeypatch):
    # 完全無音は子プロセスを起動せずに silent=True を返す。
    monkeypatch.setattr(iso.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected launch"))
    result = iso.run_pipeline(
        iso.STAGES,
        bytes(32000),
        16000,
        command_for_stage=lambda _s: pytest.fail("unexpected command"),
        current=lambda: True,
        launch_guard=nullcontext,
    )
    assert result.silent is True
    assert result.stages == {"asr": [], "align": [], "diarize": []}

    # 前半無音・後半有音の PCM で、無音区間 [0, 500) に発話を主張した ASR 出力は拒否される。
    monkeypatch.undo()
    mixed_pcm = bytes(1000) + _nonzero_pcm(500)
    bad_asr = (
        "import json, sys; sys.stdin.buffer.read(); "
        "print(json.dumps([{'n':0,'start_sample':0,'end_sample':500,'text':'無音への誤認識'}]))"
    )
    with pytest.raises(ValueError, match="invalid_fields"):
        iso.run_stage(
            "asr", mixed_pcm, 1000, _python_stub(bad_asr),
            deadline=time.monotonic() + 5.0,
            current=lambda: True,
            launch_guard=nullcontext,
            check_interval_s=0.05,
        )


def test_cancel_and_entity_recheck_prevent_partial_success():
    pcm = _nonzero_pcm(2000)
    asr_ok = (
        "import json, sys; sys.stdin.buffer.read(); "
        "print(json.dumps([{'n':0,'start_sample':0,'end_sample':2000,'text':'合成発話'}]))"
    )
    align_slow = "import time; time.sleep(30)"

    # 1. align 実行中に取消が発生すると中止され、部分結果で成功にならない。
    active = {"ok": True}
    calls = []

    def cmd(stage: str) -> list[str]:
        calls.append(stage)
        if stage == "asr":
            return _python_stub(asr_ok)
        return _python_stub(align_slow)

    def current() -> bool:
        if "align" in calls:
            active["ok"] = False
        return active["ok"]

    with pytest.raises(TimeoutError) as exc_info:
        iso.run_pipeline(
            ("asr", "align", "diarize"),
            pcm,
            2000,
            command_for_stage=cmd,
            current=current,
            launch_guard=nullcontext,
            check_interval_s=0.05,
        )
    assert getattr(exc_info.value, "code", None) == "audio_cancelled"
    assert calls == ["asr", "align"]

    # 2. 次工程直前の実体再照合で改ざん検出されたら即中止し、diarize を起動しない。
    checked = []

    def verify_entity(stage: str) -> None:
        checked.append(stage)
        if stage == "align":
            raise iso.AudioIsolationError("audio_entity_changed", stage=stage)

    with pytest.raises(iso.AudioIsolationError) as exc_info2:
        iso.run_pipeline(
            ("asr", "align", "diarize"),
            pcm,
            2000,
            command_for_stage=lambda _s: _python_stub(asr_ok),
            verify_entity=verify_entity,
            current=lambda: True,
            launch_guard=nullcontext,
            check_interval_s=0.05,
        )
    assert exc_info2.value.code == "audio_entity_changed"
    assert checked == ["asr", "align"]


def test_unreleased_child_blocks_next_stage_with_audio_release_pending():
    pcm = _nonzero_pcm(2000)
    asr_ok = (
        "import json, sys; sys.stdin.buffer.read(); "
        "print(json.dumps([{'n':0,'start_sample':0,'end_sample':2000,'text':'合成発話'}]))"
    )
    launched = []

    def cmd(stage: str) -> list[str]:
        launched.append(stage)
        return _python_stub(asr_ok)

    # 解放確認でプロセス群が生き続けていると判定された場合、audio_release_pending で保留し次工程を起動しない。
    with pytest.raises(iso.AudioReleasePending) as exc_info:
        iso.run_pipeline(
            ("asr", "diarize"),
            pcm,
            2000,
            command_for_stage=cmd,
            current=lambda: True,
            launch_guard=nullcontext,
            release_poll_timeout_s=0.0,
            group_alive=lambda _pgid: True,
            started_at_fn=lambda _pid: None,
            check_interval_s=0.05,
        )
    assert exc_info.value.code == "audio_release_pending"
    assert "process_group_alive" in exc_info.value.pending_reasons
    assert launched == ["asr"]

    # 未解放ハンドルが残っている間は後続の単発起動も audio_release_pending で拒否される。
    with pytest.raises(iso.AudioReleasePending) as exc_info2:
        iso.run_stage(
            "diarize", pcm, 2000, _python_stub(asr_ok),
            deadline=time.monotonic() + 5.0,
            current=lambda: True,
            launch_guard=nullcontext,
            group_alive=lambda _pgid: True,
            started_at_fn=lambda _pid: None,
        )
    assert exc_info2.value.code == "audio_release_pending"


def test_parent_exit_cleanup_kills_active_process_group():
    # 親終了時のクリーンアップ関数が独立セッションの子プロセス群を終了させることを検証する。
    child = subprocess.Popen(
        _python_stub("import time; time.sleep(30)"),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    handle = iso.StageProcessHandle(
        stage="asr", child=child, pgid=child.pid, pipes=(child.stdin, child.stdout),
    )
    with iso._ACTIVE_LOCK:
        iso._UNRELEASED_HANDLES.append(handle)
    iso._cleanup_active_children()
    report = iso.verify_released(handle, poll_timeout_s=1.0)
    assert report.released is True
    assert child.poll() is not None


def test_single_heavy_child_and_no_db_transaction_during_child_execution():
    # 1. 子実行中に DB トランザクションを保持していないことを検証する。
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t(x INT)")
    db.commit()
    observed_in_tx = []

    @contextmanager
    def short_launch_guard():
        db.execute("BEGIN IMMEDIATE")
        try:
            observed_in_tx.append(("inside_guard", db.in_transaction))
            yield
        finally:
            db.rollback()
            observed_in_tx.append(("after_guard", db.in_transaction))

    asr_ok = (
        "import json, sys; sys.stdin.buffer.read(); "
        "print(json.dumps([{'n':0,'start_sample':0,'end_sample':1000,'text':'合成発話'}]))"
    )
    rows, _ = iso.run_stage(
        "asr", _nonzero_pcm(1000), 1000, _python_stub(asr_ok),
        deadline=time.monotonic() + 5.0,
        current=lambda: True,
        launch_guard=short_launch_guard,
        db=db,
        check_interval_s=0.05,
    )
    assert len(rows) == 1
    assert observed_in_tx == [("inside_guard", True), ("after_guard", False)]
    assert db.in_transaction is False

    # 誤って DB トランザクションを握ったまま子実行へ進むと即座に拒否・終了する。
    db.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(RuntimeError, match="child_inside_db_transaction"):
            iso.run_stage(
                "asr", _nonzero_pcm(1000), 1000, _python_stub("import time; time.sleep(10)"),
                deadline=time.monotonic() + 5.0,
                current=lambda: True,
                launch_guard=nullcontext,
                db=db,
                check_interval_s=0.05,
            )
    finally:
        db.rollback()
        db.close()

    # 2. 同時に 2 本目の重い子プロセスは起動できない。
    started = threading.Event()
    release = threading.Event()
    second_error = []

    def slow_current():
        return not release.is_set()

    def worker():
        with pytest.raises(TimeoutError):
            iso.run_stage(
                "asr", _nonzero_pcm(1000), 1000, _python_stub("import time; time.sleep(10)"),
                deadline=time.monotonic() + 5.0,
                current=slow_current,
                launch_guard=nullcontext,
                # 実体の照合は枠を取った後に呼ばれる。枠を取る前に 2 本目を始めさせない。
                verify_entity=lambda _stage: started.set(),
                check_interval_s=0.05,
            )

    t = threading.Thread(target=worker)
    t.start()
    try:
        assert started.wait(timeout=3.0)
        # 子プロセスがスロットを占有している間に 2 本目を試す。
        for _ in range(40):
            try:
                iso.run_stage(
                    "diarize", _nonzero_pcm(1000), 1000, _python_stub(asr_ok),
                    deadline=time.monotonic() + 5.0,
                    current=lambda: True,
                    launch_guard=nullcontext,
                    check_interval_s=0.05,
                )
            except iso.AudioIsolationError as exc:
                second_error.append(exc.code)
                break
            time.sleep(0.02)
        assert second_error == ["audio_stage_busy"]
    finally:
        release.set()
        t.join(timeout=5.0)


def test_full_v2_pipeline_three_stages_success(tmp_path):
    pcm = _nonzero_pcm(16000)
    scripts = {
        "asr": (
            "import json, sys; sys.stdin.buffer.read(); "
            "print(json.dumps([{'n':0,'start_sample':100,'end_sample':4000,'text':'合成薬AA','device':'cpu'}]))"
        ),
        "align": (
            "import json, sys; sys.stdin.buffer.read(); "
            "print(json.dumps(["
            "{'word_index':0,'segment_n':0,'char_start':0,'char_end':3,'start_sample':100,'end_sample':2000,'status':'aligned'},"
            "{'word_index':1,'segment_n':0,'char_start':3,'char_end':5,'start_sample':None,'end_sample':None,'status':'unaligned'}"
            "]))"
        ),
        "diarize": (
            "import json, sys; sys.stdin.buffer.read(); "
            "print(json.dumps(["
            "{'speaker_label':'SPEAKER_00','start_sample':100,'end_sample':2500,'confidence':0.9},"
            "{'speaker_label':'SPEAKER_01','start_sample':2000,'end_sample':4000,'confidence':0.85}"
            "]))"
        ),
    }
    temp_root = tmp_path / "stage_tmp"
    result = iso.run_pipeline(
        iso.STAGES,
        pcm,
        16000,
        command_for_stage=lambda s: _python_stub(scripts[s]),
        current=lambda: True,
        launch_guard=nullcontext,
        temp_root=temp_root,
        check_interval_s=0.05,
    )
    assert result.silent is False
    assert set(result.stages.keys()) == {"asr", "align", "diarize"}
    assert len(result.stages["diarize"]) == 2
    assert result.total_output_bytes > 0
    assert result.protocol_digest == iso.ProtocolV3.digest()
    # 全工程終了後に一時ディレクトリが残っていないこと。
    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize("probe", [False, True])
def test_each_child_gets_a_private_offline_cache_that_is_removed(tmp_path, monkeypatch, probe):
    parent = tmp_path.resolve() / "scratch"
    monkeypatch.setattr(iso.tempfile, "gettempdir", lambda: str(parent))
    monkeypatch.setenv("SYNTHETIC_PARENT_ONLY", "not-for-child")
    workdirs = []

    def command(workdir):
        assert workdir.parent == parent and workdir.stat().st_mode & 0o777 == 0o700
        assert not any(workdir.iterdir())
        workdirs.append(workdir)
        return [*_python_stub("""
import os, sys
from pathlib import Path
sys.stdin.buffer.read()
wd = Path(sys.argv[1])
assert all(os.environ[key] == str(wd) for key in ("TMPDIR", "HOME", "XDG_CACHE_HOME"))
assert os.environ["HF_HUB_OFFLINE"] == os.environ["TRANSFORMERS_OFFLINE"] == "1"
assert os.environ["NO_PROXY"] == "*" and "SYNTHETIC_PARENT_ONLY" not in os.environ
(wd / "cache").write_bytes(b"synthetic")
print('[{"n":0,"start_sample":0,"end_sample":1000,"text":"synthetic"}]')
"""), str(workdir)]

    budget = iso.StageBudget.start(timeout_s=10)
    for _ in range(2):
        before = budget.output_left
        rows, size = iso.run_stage(
            "asr", _nonzero_pcm(1000), 1000, command, deadline=budget.deadline, budget=budget,
            current=lambda: True, launch_guard=nullcontext, temp_root=None if probe else parent)
        assert rows[0]["text"] == "synthetic" and budget.output_left == before - size
        assert not workdirs[-1].exists()
    assert len(set(workdirs)) == 2


def test_a_refused_sandbox_is_cleaned_up_before_launch(tmp_path, monkeypatch):
    def refuse(workdir):
        (workdir / "partial").write_bytes(b"synthetic")
        raise ValueError("invalid_fields")

    monkeypatch.setattr(iso.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("unexpected launch"))
    with pytest.raises(ValueError, match="invalid_fields"):
        iso.run_stage(
            "asr", _nonzero_pcm(1000), 1000, refuse, deadline=time.monotonic() + 5,
            current=lambda: True, launch_guard=nullcontext, temp_root=tmp_path)
    assert not any(tmp_path.iterdir()) and iso.clear_unreleased_handles().released


def test_the_child_process_group_is_reported_until_its_release_is_confirmed():
    script = (
        "import json, sys; sys.stdin.buffer.read(); "
        "print(json.dumps([{'n':0,'start_sample':0,'end_sample':1000,'text':'合成発話'}]))"
    )
    reported: list[int | None] = []

    def _run(**kwargs):
        reported.clear()
        return iso.run_stage(
            "asr", _nonzero_pcm(1000), 1000, _python_stub(script), deadline=time.monotonic() + 5.0,
            current=lambda: True, launch_guard=nullcontext, on_child=reported.append, check_interval_s=0.05, **kwargs)

    _run()
    assert type(reported[0]) is int and reported[1:] == [None]
    # 解放を確かめられないときは、番号を残したままにする。
    with pytest.raises(iso.AudioReleasePending):
        _run(release_poll_timeout_s=0.0, group_alive=lambda _pgid: True, started_at_fn=lambda _pid: None)
    assert len(reported) == 1 and type(reported[0]) is int
