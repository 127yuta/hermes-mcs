"""訪問録音のホスト排他・競合表・ロック順序・4構成保護・保留解除トークンを検証する。"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

import homecare_audio_locks as locks
import llm_operation


def _healthy_resources(*, swap_bytes: int = 128 * 1024**2,
                       headroom_bytes: int = 4 * 1024**3,
                       pressure: int = 1) -> locks.ResourceSnapshot:
    return locks.ResourceSnapshot(
        pressure=pressure,
        headroom_bytes=headroom_bytes,
        swap_bytes=swap_bytes,
        observed_at=time.monotonic(),
    )


def _make_switch_dir(root: Path) -> Path:
    switch_dir = root / "switch"
    switch_dir.mkdir(mode=0o700)
    os.chmod(switch_dir, 0o700)
    return switch_dir


def _make_admission_db(path: Path, *, state: str = "open", occupied: int = 0,
                       rt_waiting: int = 0) -> Path:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE admission_meta("
            "singleton INTEGER PRIMARY KEY CHECK (singleton=1), "
            "epoch INTEGER NOT NULL, state TEXT NOT NULL, "
            "rt_waiting INTEGER NOT NULL DEFAULT 0, rotated_at REAL, direct_until REAL, opened_at REAL)"
        )
        conn.execute(
            "CREATE TABLE permits("
            "permit_id INTEGER PRIMARY KEY AUTOINCREMENT, epoch INTEGER NOT NULL, "
            "client TEXT NOT NULL, cls TEXT NOT NULL, state TEXT NOT NULL)"
        )
        now = time.time()
        conn.execute(
            "INSERT INTO admission_meta(singleton,epoch,state,rt_waiting,rotated_at,direct_until,opened_at) "
            "VALUES(1, 1, ?, ?, ?, NULL, ?)",
            (state, rt_waiting, now - 10, now - 5),
        )
        for _ in range(occupied):
            conn.execute(
                "INSERT INTO permits(epoch,client,cls,state) VALUES(1, 'mcs.extract', 'BACKLOG', 'sent')"
            )
        conn.commit()
    finally:
        conn.close()
    return path


def _hold_flock_in_subprocess(lock_path: Path):
    """別プロセスで排他 flock を取得して保持する軽量スタブ子プロセス。"""
    script = (
        "import fcntl, os, sys; "
        "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600); "
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); "
        "sys.stdout.write('LOCKED\\n'); sys.stdout.flush(); "
        "sys.stdin.readline()"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    ready = proc.stdout.readline().strip()
    assert ready == "LOCKED"
    return proc


def _release_subprocess(proc) -> None:
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.write("quit\n")
            proc.stdin.flush()
            proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)
    if proc.stdout and not proc.stdout.closed:
        proc.stdout.close()


# ---- 競合マトリクス検証 ----

def test_conflict_matrix_complete_symmetric_and_prioritizes_normal_llm():
    locks.validate_conflict_matrix()
    expected_ops = {
        "audio_job", "audio_compare", "audio_switch",
        "llm_normal", "llm_compare", "llm_switch",
        "ocr", "update_recover",
    }
    assert set(locks.OPERATIONS) == expected_ops
    assert set(locks.CONFLICT_MATRIX.keys()) == expected_ops

    # 重い音声操作は通常 LLM を一律停止せず defer_audio で譲る。
    for audio_op in ("audio_job", "audio_compare", "audio_switch"):
        assert locks.conflict_relation(audio_op, "llm_normal") == locks.RELATION_DEFER_AUDIO
        assert locks.conflict_relation("llm_normal", audio_op) == locks.RELATION_DEFER_AUDIO
        assert locks.conflicts(audio_op, "llm_normal") is False
        for blocker in ("audio_job", "audio_compare", "audio_switch", "llm_compare", "llm_switch", "ocr", "update_recover"):
            assert locks.conflicts(audio_op, blocker) is True

    # 手入力・録音停止・同意取消・期限削除は音声排他の対象外。
    for op in ("manual_input", "recording_stop", "consent_revoke", "retention_delete"):
        assert locks.is_exempt_operation(op) is True


# ---- ロック順序・二重取得拒否・推論中DB非保持 ----

def test_reentry_refused_and_llm_operation_hold_called_once(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    switch_dir = _make_switch_dir(tmp_path)
    hold_calls = []
    real_hold = llm_operation.hold

    def spy_hold(root=None, wait_s=0):
        hold_calls.append(root)
        return real_hold(root, wait_s=wait_s)

    monkeypatch.setattr(llm_operation, "hold", spy_hold)
    with locks.acquire_audio_host_lock(
        "audio_job",
        data_dir=data_dir,
        runtime_home=tmp_path,
        switch_root=switch_dir,
        admission_enabled=False,
        llm_probe=lambda: {"idle": True},
        resource_probe=_healthy_resources,
        update_check=lambda: None,
        restart_check=lambda: False,
    ) as lease:
        assert lease.switch_dir_present is True
        assert hold_calls == [switch_dir]
        # 同じスレッドからの二重取得は llm_operation.hold を再呼出する前に即拒否される。
        with pytest.raises(locks.LockReentryError):
            with locks.acquire_audio_host_lock(
                "audio_job",
                data_dir=data_dir,
                runtime_home=tmp_path,
                switch_root=switch_dir,
                admission_enabled=False,
                llm_probe=lambda: {"idle": True},
                resource_probe=_healthy_resources,
                update_check=lambda: None,
                restart_check=lambda: False,
            ):
                pass
        assert len(hold_calls) == 1


def test_lock_order_host_ledger_short_db_tx_enforced(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    ledger_lock = data_dir / "homecare_transcription.lock"
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE demo(v INT)")
    db.commit()

    # 1. host 未取得のまま ledger を取ろうとすると順序違反。
    with pytest.raises(locks.LockOrderError):
        with locks.acquire_audio_ledger_lock(ledger_lock):
            pass

    # 2. 正しい順序: host -> ledger -> short_db_tx、その後に推論区間（DB 非保持）。
    with locks.acquire_audio_host_lock(
        "audio_job",
        data_dir=data_dir,
        runtime_home=tmp_path,
        switch_root=tmp_path / "no-switch",
        admission_enabled=False,
        llm_probe=lambda: {"idle": True},
        resource_probe=_healthy_resources,
        update_check=lambda: None,
        restart_check=lambda: False,
    ):
        with locks.acquire_audio_ledger_lock(ledger_lock):
            with locks.short_db_tx(db):
                assert locks.held_lock_levels() == ("host", "ledger", "short_db_tx")
                db.execute("INSERT INTO demo VALUES(1)")
                # short_db_tx の中から host や ledger へ逆行は禁止。
                with pytest.raises(locks.LockOrderError):
                    with locks.enter_lock_level("host"):
                        pass
                with pytest.raises(locks.LockOrderError):
                    with locks.enter_lock_level("ledger"):
                        pass
                # short_db_tx の二重取得も禁止。
                with pytest.raises(locks.LockReentryError):
                    with locks.short_db_tx(db):
                        pass
            # 推論区間内は DB 非保持を強制し、short_db_tx の開始を禁止する。
            with locks.inference_phase(db):
                assert db.in_transaction is False
                with pytest.raises(locks.LockOrderError):
                    with locks.short_db_tx(db):
                        pass

    # 3. 既に DB トランザクションが開いている状態での host 取得は順序違反。
    db.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(locks.LockOrderError):
            with locks.acquire_audio_host_lock(
                "audio_job",
                data_dir=data_dir,
                runtime_home=tmp_path,
                switch_root=tmp_path / "no-switch",
                admission_enabled=False,
                llm_probe=lambda: {"idle": True},
                resource_probe=_healthy_resources,
                update_check=lambda: None,
                restart_check=lambda: False,
                db=db,
            ):
                pass
    finally:
        db.rollback()
        db.close()


# ---- 別プロセス同時開始・更新待ち・再起動・残存復旧記録・OCR ----

def test_cross_process_concurrent_start_and_restart_recovery(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    switch_dir = _make_switch_dir(tmp_path)

    # 1. 別プロセスが音声ホストロックを保持中 -> audio_deferred_busy で排他。
    proc_audio = _hold_flock_in_subprocess(data_dir / locks.AUDIO_HOST_LOCK_NAME)
    try:
        with pytest.raises(locks.AudioDeferred) as exc_info:
            with locks.acquire_audio_host_lock(
                "audio_job",
                data_dir=data_dir,
                runtime_home=tmp_path,
                switch_root=switch_dir,
                admission_enabled=False,
                llm_probe=lambda: {"idle": True},
                resource_probe=_healthy_resources,
                update_check=lambda: None,
                restart_check=lambda: False,
            ):
                pass
        assert exc_info.value.code == locks.DEFER_BUSY
    finally:
        _release_subprocess(proc_audio)

    # プロセス終了（再起動後）はロックファイルが残っていても再取得できる。
    with locks.acquire_audio_host_lock(
        "audio_job",
        data_dir=data_dir,
        runtime_home=tmp_path,
        switch_root=switch_dir,
        admission_enabled=False,
        llm_probe=lambda: {"idle": True},
        resource_probe=_healthy_resources,
        update_check=lambda: None,
        restart_check=lambda: False,
    ):
        pass

    # 2. 別プロセスが llm_operation ホストロックを保持中 -> audio_deferred_llm_busy。
    op_lock = switch_dir / "operation"
    op_lock.write_bytes(b"")
    os.chmod(op_lock, 0o600)
    proc_llm = _hold_flock_in_subprocess(op_lock)
    try:
        with pytest.raises(locks.AudioDeferred) as exc_info:
            with locks.acquire_audio_host_lock(
                "audio_job",
                data_dir=data_dir,
                runtime_home=tmp_path,
                switch_root=switch_dir,
                admission_enabled=False,
                llm_probe=lambda: {"idle": True},
                resource_probe=_healthy_resources,
                update_check=lambda: None,
                restart_check=lambda: False,
            ):
                pass
        assert exc_info.value.code == locks.DEFER_LLM_BUSY
        assert exc_info.value.resolution == "wait_llm_capacity"
    finally:
        _release_subprocess(proc_llm)

    # 3. 別プロセスが OCR ロックを保持中 -> audio_deferred_ocr。
    proc_ocr = _hold_flock_in_subprocess(data_dir / locks.OCR_LOCK_NAME)
    try:
        with pytest.raises(locks.AudioDeferred) as exc_info:
            with locks.acquire_audio_host_lock(
                "audio_job",
                data_dir=data_dir,
                runtime_home=tmp_path,
                switch_root=switch_dir,
                admission_enabled=False,
                llm_probe=lambda: {"idle": True},
                resource_probe=_healthy_resources,
                update_check=lambda: None,
                restart_check=lambda: False,
            ):
                pass
        assert exc_info.value.code == locks.DEFER_OCR
        assert exc_info.value.resolution == "wait_ocr_finished"
    finally:
        _release_subprocess(proc_ocr)


def test_update_pending_restart_and_leftover_recovery_records(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    switch_dir = _make_switch_dir(tmp_path)

    # 1. 更新マーカーあり -> audio_deferred_update。
    marker = data_dir / "update_in_progress.marker"
    marker.write_text("1", encoding="utf-8")
    with pytest.raises(locks.AudioDeferred) as exc_info:
        with locks.acquire_audio_host_lock(
            "audio_job",
            data_dir=data_dir,
            runtime_home=tmp_path,
            switch_root=switch_dir,
            admission_enabled=False,
            llm_probe=lambda: {"idle": True},
            resource_probe=_healthy_resources,
        ):
            pass
    assert exc_info.value.code == locks.DEFER_UPDATE
    assert exc_info.value.resolution == "wait_update_settled"
    marker.unlink()

    # 2. ゲートウェイ再起動待ちレシートあり -> audio_deferred_update。
    restart_file = data_dir / "gateway_restart.json"
    restart_file.write_text(json.dumps({"status": "requested", "at": time.time()}), encoding="utf-8")
    with pytest.raises(locks.AudioDeferred) as exc_info:
        with locks.acquire_audio_host_lock(
            "audio_job",
            data_dir=data_dir,
            runtime_home=tmp_path,
            switch_root=switch_dir,
            admission_enabled=False,
            llm_probe=lambda: {"idle": True},
            resource_probe=_healthy_resources,
            update_check=lambda: None,
        ):
            pass
    assert exc_info.value.code == locks.DEFER_UPDATE
    restart_file.unlink()

    # 3. 残存復旧記録（restore.json および pending の壊れたリンク）-> audio_deferred_recovery。
    restore = switch_dir / "restore.json"
    restore.write_text("{}", encoding="utf-8")
    with pytest.raises(locks.AudioDeferred) as exc_info:
        with locks.acquire_audio_host_lock(
            "audio_job",
            data_dir=data_dir,
            runtime_home=tmp_path,
            switch_root=switch_dir,
            admission_enabled=False,
            llm_probe=lambda: {"idle": True},
            resource_probe=_healthy_resources,
            update_check=lambda: None,
            restart_check=lambda: False,
        ):
            pass
    assert exc_info.value.code == locks.DEFER_RECOVERY
    assert exc_info.value.resolution == "complete_llm_recovery"
    restore.unlink()

    os.symlink(tmp_path / "missing-target", switch_dir / "pending")
    with pytest.raises(locks.AudioDeferred) as exc_info2:
        with locks.acquire_audio_host_lock(
            "audio_job",
            data_dir=data_dir,
            runtime_home=tmp_path,
            switch_root=switch_dir,
            admission_enabled=False,
            llm_probe=lambda: {"idle": True},
            resource_probe=_healthy_resources,
            update_check=lambda: None,
            restart_check=lambda: False,
        ):
            pass
    assert exc_info2.value.code == locks.DEFER_RECOVERY


# ---- 資源検査（空きメモリ・swap 増加・観測欠測） ----

@pytest.mark.parametrize("snapshot,baseline,expected_code", [
    (locks.ResourceSnapshot(None, 4 * 1024**3, 0, 1.0), 0, locks.DEFER_UNVERIFIABLE),
    (locks.ResourceSnapshot(1, None, 0, 1.0), 0, locks.DEFER_UNVERIFIABLE),
    (locks.ResourceSnapshot(1, 4 * 1024**3, None, 1.0), 0, locks.DEFER_UNVERIFIABLE),
    (locks.ResourceSnapshot(2, 4 * 1024**3, 0, 1.0), 0, locks.DEFER_MEMORY),
    (locks.ResourceSnapshot(4, 4 * 1024**3, 0, 1.0), 0, locks.DEFER_MEMORY),
    (locks.ResourceSnapshot(1, 512 * 1024**2, 0, 1.0), 0, locks.DEFER_MEMORY),
    (locks.ResourceSnapshot(1, 4 * 1024**3, 600 * 1024**2, 1.0), 100 * 1024**2, locks.DEFER_SWAP),
    (locks.ResourceSnapshot(1, 4 * 1024**3, 200 * 1024**2, 1.0), 100 * 1024**2, None),
])
def test_resource_checks_cover_missing_memory_and_swap_growth(snapshot, baseline, expected_code):
    assert locks.check_resources(snapshot, baseline_swap_bytes=baseline) == expected_code


# ---- Strata 未導入 × admission 無効の 4 通りの組合せ全検証 ----

@pytest.mark.parametrize("has_switch_dir", [True, False])
@pytest.mark.parametrize("admission_enabled", [True, False])
def test_four_combinations_of_switch_dir_and_admission(tmp_path, has_switch_dir, admission_enabled):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    switch_dir = _make_switch_dir(tmp_path) if has_switch_dir else (tmp_path / "absent-switch")
    admission_db = _make_admission_db(data_dir / "admission.db", state="open", occupied=0, rt_waiting=0)

    # 1. 保護条件を満たせば 4 通りすべてで安全に取得できる。
    with locks.acquire_audio_host_lock(
        "audio_job",
        data_dir=data_dir,
        runtime_home=tmp_path,
        switch_root=switch_dir,
        admission_enabled=admission_enabled,
        admission_db_path=admission_db if admission_enabled else None,
        admission_slots=2,
        llm_probe=(lambda: {"idle": True, "total_slots": 2, "occupied_slots": 0}) if not admission_enabled else None,
        resource_probe=_healthy_resources,
        update_check=lambda: None,
        restart_check=lambda: False,
    ) as lease:
        assert lease.switch_dir_present is has_switch_dir
        assert lease.admission_enabled is admission_enabled
        assert lease.protection_mode == locks.protection_mode_label(
            switch_dir_present=has_switch_dir, admission_enabled=admission_enabled,
        )

    # switch_dir が無い構成ではディレクトリも LLM 設定も restore.json も一切自動生成されない。
    if not has_switch_dir:
        assert not switch_dir.exists()
    else:
        assert not (switch_dir / "restore.json").exists()
        assert not (switch_dir / "profile.json").exists()

    # 2. 保護不能（admission 欠測 / probe 欠測）なら重い音声操作のみ audio_deferred_unverifiable で保留。
    with pytest.raises(locks.AudioDeferred) as exc_info:
        with locks.acquire_audio_host_lock(
            "audio_job",
            data_dir=data_dir,
            runtime_home=tmp_path,
            switch_root=switch_dir,
            admission_enabled=admission_enabled,
            admission_db_path=(data_dir / "missing_admission.db") if admission_enabled else None,
            llm_probe=None,
            resource_probe=_healthy_resources,
            update_check=lambda: None,
            restart_check=lambda: False,
        ):
            pass
    assert exc_info.value.code == locks.DEFER_UNVERIFIABLE
    if not has_switch_dir:
        assert not switch_dir.exists()


def test_never_steals_last_normal_llm_slot(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    # 2 枠中 1 枠使用中 -> 残る 1 枠は通常 LLM の最後の枠なので audio_job は保留。
    busy_last_slot = _make_admission_db(data_dir / "adm_last.db", state="open", occupied=1, rt_waiting=0)
    with pytest.raises(locks.AudioDeferred) as exc_info:
        with locks.acquire_audio_host_lock(
            "audio_job",
            data_dir=data_dir,
            runtime_home=tmp_path,
            switch_root=tmp_path / "no-switch",
            admission_enabled=True,
            admission_db_path=busy_last_slot,
            admission_slots=2,
            resource_probe=_healthy_resources,
            update_check=lambda: None,
            restart_check=lambda: False,
        ):
            pass
    assert exc_info.value.code == locks.DEFER_LLM_BUSY

    # RT 待機あり -> 保留。
    rt_wait_db = _make_admission_db(data_dir / "adm_rt.db", state="open", occupied=0, rt_waiting=1)
    with pytest.raises(locks.AudioDeferred) as exc_info2:
        with locks.acquire_audio_host_lock(
            "audio_job",
            data_dir=data_dir,
            runtime_home=tmp_path,
            switch_root=tmp_path / "no-switch",
            admission_enabled=True,
            admission_db_path=rt_wait_db,
            admission_slots=2,
            resource_probe=_healthy_resources,
            update_check=lambda: None,
            restart_check=lambda: False,
        ):
            pass
    assert exc_info2.value.code == locks.DEFER_LLM_BUSY


def test_cancel_retention_delete_recording_stop_and_manual_input_proceed_during_audio(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = tmp_path / "homecare.db"
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.execute("CREATE TABLE ops_log(kind TEXT NOT NULL)")
    conn.commit()
    ledger_lock = data_dir / "homecare_transcription.lock"

    # 重い音声処理が host -> ledger を握り推論区間に入っている最中でも、
    # 手入力・録音停止・同意取消・期限削除の短い DB 更新は妨げられずに完了する。
    with locks.acquire_audio_host_lock(
        "audio_job",
        data_dir=data_dir,
        runtime_home=tmp_path,
        switch_root=tmp_path / "no-switch",
        admission_enabled=False,
        llm_probe=lambda: {"idle": True},
        resource_probe=_healthy_resources,
        update_check=lambda: None,
        restart_check=lambda: False,
    ):
        with locks.acquire_audio_ledger_lock(ledger_lock):
            with locks.inference_phase(conn):
                completed = []

                def run_exempt(kind: str) -> None:
                    assert locks.is_exempt_operation(kind)
                    other = sqlite3.connect(str(db_path), timeout=5.0)
                    try:
                        with locks.short_db_tx(other):
                            other.execute("INSERT INTO ops_log(kind) VALUES(?)", (kind,))
                        completed.append(kind)
                    finally:
                        other.close()

                threads = [
                    threading.Thread(target=run_exempt, args=(kind,))
                    for kind in ("manual_input", "recording_stop", "consent_revoke", "retention_delete")
                ]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=3.0)
                assert sorted(completed) == ["consent_revoke", "manual_input", "recording_stop", "retention_delete"]

    rows = [r[0] for r in conn.execute("SELECT kind FROM ops_log ORDER BY kind").fetchall()]
    assert rows == ["consent_revoke", "manual_input", "recording_stop", "retention_delete"]
    conn.close()


# ---- 保留解除時の重複起動防止トークン管理 ----

def test_deferral_token_registry_prevents_duplicate_resume(tmp_path):
    state_file = tmp_path / "deferrals.json"
    registry = locks.DeferralTokenRegistry(state_path=state_file)
    deferral = locks.make_deferral(locks.DEFER_MEMORY, operation="audio_job")

    token_a = registry.record_deferral("audio:42:v1", deferral)
    # 同じジョブの再保留はトークンを増やさず理由のみ更新する。
    token_b = registry.record_deferral("audio:42:v1", locks.make_deferral(locks.DEFER_SWAP, operation="audio_job"))
    assert token_a == token_b

    # 8 スレッドが同時に保留解除を試みても起動トークンを受け取れるのは 1 つだけ。
    winners: list[str] = []
    barrier = threading.Barrier(8)

    def try_claim():
        barrier.wait()
        claimed = registry.claim_resume("audio:42:v1", defer_token=token_a)
        if claimed is not None:
            winners.append(claimed)

    threads = [threading.Thread(target=try_claim) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=3.0)
    assert len(winners) == 1
    launch_token = winners[0]

    # 再度解除しても None。古いトークンでの再保留も拒否。
    assert registry.claim_resume("audio:42:v1", defer_token=token_a) is None
    assert registry.re_defer("audio:42:v1", "0" * 32, deferral) is None

    # 現行 launch_token での re_defer -> 新トークン発行、古い defer_token は無効。
    new_defer_token = registry.re_defer("audio:42:v1", launch_token, deferral)
    assert new_defer_token is not None and new_defer_token != token_a
    assert registry.claim_resume("audio:42:v1", defer_token=token_a) is None

    # 新トークンで 1 回だけ解除し、complete で閉じる。
    launch_token_2 = registry.claim_resume("audio:42:v1", defer_token=new_defer_token)
    assert launch_token_2 is not None
    assert registry.complete("audio:42:v1", launch_token_2) is True
    assert registry.get("audio:42:v1") is None


def _lock_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True)
    os.chmod(path, 0o700)
    return path


def _probe_check(data_dir: Path, runtime_home: Path, operation: str = "audio_job"):
    import homecare_audio_pipeline as pipeline

    return locks.check_llm_protection(
        operation, switch_dir_present=False, admission_enabled=False,
        llm_probe=lambda: pipeline._probe_llm_slot_locks(data_dir, runtime_home))


@pytest.mark.parametrize("realtime", [False, True])
def test_probe_counts_one_turn_and_defers_while_realtime_runs(tmp_path, monkeypatch, realtime):
    import homecare_audio_pipeline as pipeline
    import llm_slot_schedule as schedule

    monkeypatch.setattr(schedule, "night", lambda: True)
    data_dir = _lock_dir(tmp_path / "data")

    def probe():
        return pipeline._probe_llm_slot_locks(data_dir, tmp_path)

    with schedule.turn(data_dir, realtime=realtime, preferred=1,
                       deadline=time.monotonic() + 2) as slot:
        assert slot is not None
        assert probe()["occupied_slots"] == 1
        assert probe()["reason"] == ("rt_waiting" if realtime else "slots_occupied")
        expected = locks.DEFER_LLM_BUSY if realtime else None
        assert _probe_check(data_dir, tmp_path) == expected
        assert _probe_check(data_dir, tmp_path, "audio_compare") == locks.DEFER_LLM_BUSY
        assert _probe_check(data_dir, tmp_path, "audio_switch") == locks.DEFER_LLM_BUSY
        with schedule.turn(data_dir, realtime=False, preferred=2,
                           deadline=time.monotonic() + 2) as second:
            assert second is not None
            assert _probe_check(data_dir, tmp_path) == locks.DEFER_LLM_BUSY
    assert (probe()["occupied_slots"], probe()["reason"]) == (0, "idle")
    assert _probe_check(data_dir, tmp_path, "audio_compare") is None

    old = _hold_flock_in_subprocess(data_dir / "llm_turn.lock")
    try:
        assert probe()["reason"] == "legacy_exclusive"
        assert _probe_check(data_dir, tmp_path) == locks.DEFER_LLM_BUSY
    finally:
        _release_subprocess(old)


def test_probe_reads_three_slots_waiting_realtime_and_sums_directories(tmp_path):
    import homecare_audio_pipeline as pipeline

    home_data = _lock_dir(tmp_path / "data")
    other = _lock_dir(tmp_path / "other")
    for directory in (home_data, other):
        (directory / "llm_schedule.lock").touch(mode=0o600)
    held = []
    try:
        for directory in (home_data, other):
            held.append(_hold_flock_in_subprocess(directory / "llm_slot_0.lock"))
        probed = pipeline._probe_llm_slot_locks(other, tmp_path)
        assert (probed["occupied_slots"], probed["reason"]) == (2, "slots_occupied")
        for slot in (1, 2):
            held.append(_hold_flock_in_subprocess(home_data / f"llm_slot_{slot}.lock"))
        assert pipeline._probe_llm_slot_locks(home_data, tmp_path)["reason"] == "slots_full"
    finally:
        for proc in held:
            _release_subprocess(proc)

    intent = os.open(home_data / "llm_realtime.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(intent, fcntl.LOCK_SH)
        assert pipeline._probe_llm_slot_locks(home_data, tmp_path)["reason"] == "rt_waiting"
        assert _probe_check(home_data, tmp_path) == locks.DEFER_LLM_BUSY
    finally:
        os.close(intent)


@pytest.mark.parametrize("name, fault", [
    ("llm_slot_0.lock", "mode"),
    ("llm_slot_0.lock", "hardlink"),
    ("llm_schedule.lock", "symlink"),
    ("llm_turn.lock", "symlink"),
])
def test_probe_fails_closed_on_an_untrusted_lock_file(tmp_path, name, fault):
    data_dir = _lock_dir(tmp_path / "data")
    (data_dir / "llm_schedule.lock").touch(mode=0o600)
    target = data_dir / name
    if fault == "symlink":
        real = tmp_path / "real.lock"
        real.touch(mode=0o600)
        target.unlink(missing_ok=True)
        target.symlink_to(real)
    else:
        target.touch(mode=0o600)
        if fault == "mode":
            os.chmod(target, 0o644)
        else:
            os.link(target, tmp_path / "second-link")
    assert _probe_check(data_dir, tmp_path) == locks.DEFER_UNVERIFIABLE


def test_probe_rt_waiting_defers_audio(tmp_path):
    assert locks.check_llm_protection(
        "audio_job", switch_dir_present=False, admission_enabled=False,
        llm_probe=lambda: {"busy": False, "rt_waiting": True},
    ) == locks.DEFER_LLM_BUSY
