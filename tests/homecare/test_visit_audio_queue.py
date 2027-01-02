"""訪問録音の文字起こしキューの喚起・引取り順・回収の合成試験（#2114）。"""
# ruff: noqa: F811  (隣の試験の env fixture を引数名で受け取る)
from __future__ import annotations

from contextlib import contextmanager
import math
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_approval as approval
import homecare_audio_locks as locks
import homecare_audio_pipeline as pipeline
import homecare_audio_retention as retention
import homecare_inference_contract as contract
import homecare_transcription as transcription
import local_chat_homecare as hc
from test_visit_audio_pipeline import (
    _ENQUEUE,
    NOW_BASE,
    REGISTRY,
    TAG,
    _new_visit,
    _record_audio,
    _standard_stage_runner,
    env,  # noqa: F401  (pytest fixture)
)


def _queue(env, visit_id: int, index: int) -> int:
    """index の順に停止して受け付けた録音。受付時刻が後ろほど新しい。"""
    start = NOW_BASE + index * 10
    audio_id = _record_audio(env["db"], env["actor"], visit_id, now=start)
    assert pipeline.enqueue_v2(
        env["db"], audio_id, root=env["root"], now=start + 5, criteria_path=env["criteria_path"],
    ) is True
    return audio_id


@contextmanager
def _busy_host():
    raise locks.AudioDeferred(locks.DEFER_LLM_BUSY, operation="audio_job")
    yield


def _busy(env, now: float):
    return pipeline.run_one_v2(
        env["db"], root=env["root"], host_lock_ctx=_busy_host, now_fn=lambda: now,
        criteria_path=env["criteria_path"],
    )


def _run(env, now: float):
    return pipeline.run_one_v2(
        env["db"], root=env["root"], stage_runner=_standard_stage_runner(), now_fn=lambda: now,
        criteria_path=env["criteria_path"],
    )


def _states(db) -> dict:
    return {row[0]: row[1] for row in db.execute("SELECT audio_id,state FROM visit_transcripts")}


def _worker(env, monkeypatch):
    db_path = Path(env["db"].execute("PRAGMA database_list").fetchone()["file"])
    monkeypatch.setattr(transcription.store, "default_path", lambda root: db_path)
    return transcription.Worker(db_path, REGISTRY), db_path


def _real_pipeline(env, monkeypatch) -> list[int]:
    """Worker の実行を合成の工程へ向ける。戻り値は同時に動いた実行数の記録。"""
    real = pipeline.run_one_v2
    guard, active, seen = threading.Lock(), [0], []

    def run_one_v2(db, *, root, stopped):
        with guard:
            active[0] += 1
            seen.append(active[0])
        try:
            return real(
                db, root=env["root"], stopped=stopped, stage_runner=_standard_stage_runner(),
                now_fn=lambda: NOW_BASE + 100, criteria_path=env["criteria_path"],
            )
        finally:
            with guard:
                active[0] -= 1

    monkeypatch.setattr(pipeline, "run_one_v2", run_one_v2)
    return seen


def _service(monkeypatch, db_path, worker):
    """巡回の通知と削除を数えるだけにした常駐サーバー。"""
    patrols: list[str] = []
    monkeypatch.setattr(hc, "sync_notifications", lambda *a, **kw: patrols.append("notify"))
    monkeypatch.setattr(retention, "purge", lambda *a, **kw: patrols.append("purge"))
    monkeypatch.setattr(hc, "_BG_SYNC_NEXT", {})
    server = SimpleNamespace(
        homecare=db_path, homecare_registry=REGISTRY, transcription=worker,
        snapshot=None, allowed=None, read_only=False,
    )
    return server, patrols


def _count_service_connects(monkeypatch) -> list:
    """常駐の周回（このスレッド）が開いた接続を数える。実行スレッドの接続は含めない。"""
    opened, real, me = [], hc.homecare_store.connect, threading.get_ident()

    def connect(*args, **kwargs):
        if threading.get_ident() == me:
            opened.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(hc.homecare_store, "connect", connect)
    return opened


def _real_intake(env, monkeypatch) -> None:
    """受け口の書込みから本物の受付まで通す（合成の構成と固定した時計）。"""
    root = env["root"]
    clock = SimpleNamespace(time=lambda: NOW_BASE + 10, monotonic=time.monotonic)
    for module in (approval, audio, pipeline, homecare_api):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(contract, "CRITERIA", env["criteria_path"])
    monkeypatch.setattr(transcription, "enqueue", lambda *a, **kw: _ENQUEUE(*a, root=root, **kw))
    prepare = pipeline.prepare_intake
    monkeypatch.setattr(pipeline, "prepare_intake", lambda conn: prepare(conn, root=root))


def test_four_stops_run_one_by_one_without_waiting_for_the_patrol(env, monkeypatch):
    db = env["db"]
    visit_id = _new_visit(db, env["actor"], env["patient"])
    ids = [_queue(env, visit_id, index) for index in range(4)]
    worker, db_path = _worker(env, monkeypatch)
    running = _real_pipeline(env, monkeypatch)
    server, patrols = _service(monkeypatch, db_path, worker)
    # 巡回が直前に済んだ状態で固定する。以後は喚起だけが処理を進められる。
    hc._BG_SYNC_NEXT[str(db_path.resolve())] = math.inf
    try:
        assert hc.background_sync(server) is False
        assert worker.thread is None
        worker.wake()
        worker.wake()
        assert hc.background_sync(server) is False
        first = worker.thread
        assert first is not None
        first.join(timeout=30)
        assert not first.is_alive()
        assert _states(db) == {audio_id: "ready" for audio_id in ids}
        assert running and max(running) == 1
        assert patrols == []

        # 二重の通知だけが残っても、仕事が無ければ新しい実行は始めない。
        worker.wake()
        assert hc.background_sync(server) is False
        assert worker.thread is first and not worker.due()
    finally:
        worker.close()


def test_the_patrol_recovers_a_lost_wake_after_a_restart(env, monkeypatch):
    db = env["db"]
    visit_id = _new_visit(db, env["actor"], env["patient"])
    orphan, waiting = _queue(env, visit_id, 0), _queue(env, visit_id, 1)
    # 処理中にプロセスが落ちた状態。合図は残らず、工程の一時領域が残る。
    db.execute("UPDATE visit_transcripts SET state='running' WHERE audio_id=?", (orphan,))
    db.execute("UPDATE visit_transcript_jobs SET stage='asr' WHERE audio_id=?", (orphan,))
    leftover = audio.root_for(db).parent / pipeline.V2_TMP_DIR_NAME / f"job_{orphan}_1_synthetic"
    leftover.mkdir(parents=True)
    (leftover / "part.bin").write_bytes(b"synthetic")

    worker, db_path = _worker(env, monkeypatch)
    _real_pipeline(env, monkeypatch)
    server, patrols = _service(monkeypatch, db_path, worker)
    try:
        assert not worker.due()
        assert hc.background_sync(server) is True
        worker.thread.join(timeout=30)
        assert not worker.thread.is_alive()
        assert _states(db) == {orphan: "failed", waiting: "ready"}
        assert not leftover.exists()
        assert patrols == ["notify", "purge"]
    finally:
        worker.close()


@pytest.mark.parametrize("statuses", [
    ["deferred"],
    ["stale"],
    [None],
    ["ready", "silent", "failed", "deferred"],
])
def test_only_a_job_that_left_the_queue_continues_at_once(env, monkeypatch, statuses):
    db = env["db"]
    _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    calls: list = []

    def run_one_v2(db, **kwargs):
        calls.append(statuses[min(len(calls), len(statuses) - 1)])
        return None if calls[-1] is None else {"status": calls[-1]}

    monkeypatch.setattr(pipeline, "run_one_v2", run_one_v2)
    worker, _db_path = _worker(env, monkeypatch)
    try:
        worker.tick(db)
        worker.thread.join(timeout=10)
        assert not worker.thread.is_alive()
        assert calls == statuses
    finally:
        worker.close()


def test_a_wake_during_a_run_is_kept_for_the_next_pass(env, monkeypatch):
    db = env["db"]
    _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    runs, release = [], threading.Event()

    def run_one(db, **kwargs):
        runs.append(1)
        release.wait(10)
        return False

    monkeypatch.setattr(transcription, "run_one", run_one)
    worker, _db_path = _worker(env, monkeypatch)
    try:
        worker.tick(db)
        first = worker.thread
        worker.wake()
        worker.tick(db)  # 実行中は重ねて始めない
        assert worker.thread is first and worker.due()
        release.set()
        first.join(timeout=10)
        assert worker.due()
        worker.tick(db)
        worker.thread.join(timeout=10)
        assert runs == [1, 1] and not worker.due()
    finally:
        release.set()
        worker.close()


def test_a_wake_during_a_run_opens_no_database_until_the_run_ends(env, monkeypatch):
    db = env["db"]
    _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    runs, entered, release = [], threading.Event(), threading.Event()

    def run_one(db, **kwargs):
        runs.append(1)
        entered.set()
        release.wait(10)
        return False

    monkeypatch.setattr(transcription, "run_one", run_one)
    worker, db_path = _worker(env, monkeypatch)
    server, _patrols = _service(monkeypatch, db_path, worker)
    hc._BG_SYNC_NEXT[str(db_path.resolve())] = math.inf
    opened = _count_service_connects(monkeypatch)
    try:
        worker.wake()
        assert hc.background_sync(server) is False
        first = worker.thread
        assert entered.wait(10)
        worker.wake()
        for _ in range(5):
            assert hc.background_sync(server) is False
        assert len(opened) == 1 and worker.thread is first and worker.due()
        release.set()
        first.join(timeout=10)
        # 残した合図は、終わった後の周回で取りこぼさず処理する。
        assert hc.background_sync(server) is False
        assert len(opened) == 2 and worker.thread is not first
        worker.thread.join(timeout=10)
        assert runs == [1, 1] and not worker.due()
    finally:
        release.set()
        worker.close()


def test_a_long_llm_run_follows_the_backoff_without_spinning(env, monkeypatch):
    db = env["db"]
    audio_id = _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    start = NOW_BASE + 100
    now = [start]
    clock = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
    for module in (hc, transcription, pipeline):
        monkeypatch.setattr(module, "time", clock)
    real, runs = pipeline.run_one_v2, []

    def run_one_v2(db, *, root, stopped):
        runs.append(now[0] - start)
        return real(
            db, root=env["root"], stopped=stopped, host_lock_ctx=_busy_host, now_fn=lambda: now[0],
            criteria_path=env["criteria_path"],
        )

    monkeypatch.setattr(pipeline, "run_one_v2", run_one_v2)
    worker, db_path = _worker(env, monkeypatch)
    server, _patrols = _service(monkeypatch, db_path, worker)
    opened = _count_service_connects(monkeypatch)
    try:
        # 常駐の1秒周回を211回。20秒の巡回はそのまま動かす。
        for second in range(211):
            now[0] = start + second
            hc.background_sync(server)
            if worker.thread is not None:
                worker.thread.join(timeout=10)
                assert not worker.thread.is_alive()
        assert runs == [0, 30, 90, 210]
        # 巡回11回と、期限に起こした3回だけ。
        assert len(opened) == 14
        assert tuple(db.execute(
            "SELECT stage,defer_count,failure_count,next_attempt_at FROM visit_transcript_jobs WHERE audio_id=?",
            (audio_id,),
        ).fetchone()) == ("deferred", 4, 0, start + 450)
    finally:
        worker.close()


def test_a_deferred_job_wakes_the_worker_at_its_deadline(env, monkeypatch):
    db = env["db"]
    _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    deadline = _busy(env, time.time() + 3600)["next_attempt_at"]
    worker, _db_path = _worker(env, monkeypatch)
    assert not worker.due()
    worker.tick(db)
    assert worker.thread is None
    assert not worker.due(deadline - 1)
    assert worker.due(deadline)


def test_the_longest_waiting_due_job_is_taken_first(env):
    db = env["db"]
    visit_id = _new_visit(db, env["actor"], env["patient"])
    first, second = _queue(env, visit_id, 0), _queue(env, visit_id, 1)
    t = NOW_BASE + 100
    assert _busy(env, t)["audio_id"] == first
    # 期限前の保留は引かず、次の対象を保留する。
    assert _busy(env, t + 1)["audio_id"] == second
    third = _queue(env, visit_id, 2)
    # 期限が来た後は、未保留の新着より初回受付が古い録音が先。
    again = _busy(env, t + 40)
    assert (again["audio_id"], again["defer_count"]) == (first, 2)

    recovered = again["next_attempt_at"]
    order = [_run(env, recovered)["audio_id"]]
    fourth = _queue(env, visit_id, 3)  # 回復中も新着が続く
    order += [_run(env, recovered)["audio_id"] for _ in range(3)]
    assert order == [first, second, third, fourth]
    assert set(_states(db).values()) == {"ready"}


def test_the_same_intake_time_and_deadline_fall_back_to_the_recording_number(env):
    db = env["db"]
    visit_id = _new_visit(db, env["actor"], env["patient"])
    first = _record_audio(db, env["actor"], visit_id, now=NOW_BASE)
    second = _record_audio(db, env["actor"], visit_id, now=NOW_BASE + 10)
    assert first < second
    for audio_id in (second, first):  # 受付の呼出し順には依らない
        assert pipeline.enqueue_v2(
            db, audio_id, root=env["root"], now=NOW_BASE + 20, criteria_path=env["criteria_path"],
        ) is True
    t = NOW_BASE + 100
    assert [_busy(env, t)["audio_id"] for _ in range(2)] == [first, second]
    deadline = t + pipeline.DEFER_BASE_SECONDS
    assert [row[0] for row in db.execute("SELECT next_attempt_at FROM visit_transcript_jobs")] == [deadline] * 2
    assert [_run(env, deadline)["audio_id"] for _ in range(2)] == [first, second]


def test_resource_waits_alone_take_12330_seconds_and_keep_the_recording(env):
    db = env["db"]
    assert sum(
        pipeline.compute_next_defer_at(count, 0.0) for count in range(1, pipeline.MAX_DEFER_COUNT + 1)
    ) == 12330.0
    audio_id = _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    start = now = NOW_BASE + 100
    result = _busy(env, now)
    for _ in range(pipeline.MAX_DEFER_COUNT):
        assert result["status"] == "deferred"
        assert _busy(env, result["next_attempt_at"] - 1) is None  # 期限前は回数も増えない
        now = result["next_attempt_at"]
        result = _busy(env, now)
    assert now - start == 12330.0
    assert (result["status"], result["defer_count"], result["failure_count"]) == ("failed", 25, 0)

    job = db.execute(
        "SELECT stage,deferred_reason,next_attempt_at FROM visit_transcript_jobs WHERE audio_id=?", (audio_id,),
    ).fetchone()
    assert tuple(job) == ("failed", locks.DEFER_LLM_BUSY, None)
    assert db.execute("SELECT state FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()[0] == "sealed"
    assert pipeline.retryable_v2(
        db, audio_id, root=env["root"], now=now, criteria_path=env["criteria_path"],
    )


def test_an_orphan_is_recovered_while_the_host_stays_busy(env):
    db = env["db"]
    audio_id = _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    db.execute("UPDATE visit_transcripts SET state='running' WHERE audio_id=?", (audio_id,))
    db.execute("UPDATE visit_transcript_jobs SET stage='asr' WHERE audio_id=?", (audio_id,))
    assert _busy(env, NOW_BASE + 100) is None
    assert _states(db) == {audio_id: "failed"}
    assert not pipeline.has_runnable_v2(db, now=NOW_BASE + 100)


def test_leftover_work_folders_are_removed_only_under_the_ledger_lock(env, tmp_path):
    db = env["db"]
    base = audio.root_for(db).parent / pipeline.V2_TMP_DIR_NAME

    def leftover() -> Path:
        folder = base / "job_1_1_synthetic"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "part.bin").write_bytes(b"synthetic")
        return folder

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"synthetic")
    folder = leftover()
    (base / "job_link").symlink_to(outside)
    # 台帳ロックを持たない呼出しは、実行中かもしれない領域に触れない。
    assert pipeline.claim_next_v2(
        db, root=env["root"], now=NOW_BASE + 100, criteria_path=env["criteria_path"],
    ) is None
    assert folder.exists()
    assert _busy(env, NOW_BASE + 100) is None
    assert not folder.exists()
    assert (outside / "keep").exists()

    _queue(env, _new_visit(db, env["actor"], env["patient"]), 0)
    folder = leftover()
    assert _run(env, NOW_BASE + 100)["status"] == "ready"
    assert not folder.exists()


@pytest.mark.parametrize("stop_tag,closed,has_gap", [
    (TAG, "sealed", 0),
    ("c" * 32, "interrupted", 1),  # 始めたサインインと違う停止は欠けありで閉じる
])
def test_a_committed_stop_starts_the_text_without_the_patrol(env, monkeypatch, stop_tag, closed, has_gap):
    db, actor = env["db"], env["actor"]
    visit_id = _new_visit(db, actor, env["patient"])
    audio_id = _record_audio(db, actor, visit_id, stop_reason=None)
    _real_intake(env, monkeypatch)
    worker, db_path = _worker(env, monkeypatch)
    _real_pipeline(env, monkeypatch)
    server, patrols = _service(monkeypatch, db_path, worker)
    server.tailnet_host, server.route_settings = "synthetic.example", None
    hc._BG_SYNC_NEXT[str(db_path.resolve())] = math.inf
    seen, wake = [], worker.wake

    def observed_wake():
        # 別の接続から停止と受付が読める＝確定した後に合図している。
        seen.append(tuple(db.execute(
            "SELECT a.state,a.has_gap,t.state FROM visit_audio a JOIN visit_transcripts t USING(audio_id) "
            "WHERE a.audio_id=?", (audio_id,)).fetchone()))
        wake()

    monkeypatch.setattr(worker, "wake", observed_wake)
    try:
        hc.answer(
            server, "POST", "audio.stop",
            body={"actor": actor, "visit": visit_id, "audio": audio_id, "last_seq": 1, "reason": "stopped"},
            session_member=actor, session_tag=stop_tag,
        )
        assert seen == [(closed, has_gap, "queued")]
        assert worker.thread is None  # 要求は認識を始めず、待たない
        assert hc.background_sync(server) is False
        worker.thread.join(timeout=30)
        assert not worker.thread.is_alive()
        assert _states(db) == {audio_id: "ready"}
        assert db.execute(
            "SELECT has_gap FROM visit_transcript_jobs WHERE audio_id=?", (audio_id,),
        ).fetchone()[0] == has_gap
        assert patrols == []
    finally:
        worker.close()


def test_a_committed_retry_request_wakes_the_worker(env, monkeypatch):
    db, actor = env["db"], env["actor"]
    visit_id = _new_visit(db, actor, env["patient"])
    audio_id = _queue(env, visit_id, 0)
    db.execute("UPDATE visit_transcripts SET state='failed' WHERE audio_id=?", (audio_id,))
    db.execute("UPDATE visit_transcript_jobs SET stage='failed' WHERE audio_id=?", (audio_id,))
    version = db.execute("SELECT version FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0]
    _real_intake(env, monkeypatch)
    seen: list[tuple] = []

    def wake():
        seen.append(tuple(db.execute(
            "SELECT t.state,j.stage,j.attempt FROM visit_transcripts t "
            "JOIN visit_transcript_jobs j USING(audio_id) WHERE t.audio_id=?", (audio_id,)).fetchone()))

    server = SimpleNamespace(
        homecare=Path(db.execute("PRAGMA database_list").fetchone()["file"]), homecare_registry=REGISTRY,
        snapshot=None, allowed=None, tailnet_host="synthetic.example", route_settings=None,
        transcription=SimpleNamespace(wake=wake),
    )
    hc.answer(
        server, "POST", "audio.transcribe",
        body={"actor": actor, "visit": visit_id, "audio": audio_id, "expected_version": version},
        session_member=actor, session_tag=TAG,
    )
    assert seen == [("queued", "queued", 2)]
