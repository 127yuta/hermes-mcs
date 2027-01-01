"""Finite, serial pressure probes. Use the synthetic benchmark runner with steady or burst.

One disposable database survives an interpreter restart. Only aggregate measurements leave it.
All times in the schedule are simulated. Latencies and CPU are measured on the host.
"""
import argparse
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_local_recovery_support as fixture
import context_resident_memory as memory
import test_context_local_churn as churn

START = churn.MIDNIGHT + 20 * 3600
LANES = (1, 2, 3)


def latency(values):
    return {"n": len(values), "median_ms": round(statistics.median(values), 2),
            "p95_ms": round(sorted(values)[math.ceil(len(values) * .95) - 1], 2)}


class Night(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(time.time(), tz)


class Pressure(memory.Series):
    def __init__(self):
        import extract_llm_resident as resident
        import llm_slot_schedule

        memory_guard = resident._context_memory_available
        super().__init__()
        # Exercise the original guard; only the host's available reserve is synthetic.
        resident._context_memory_available = memory_guard
        resident.cloud_backlog_pool.memory_headroom = lambda: 1
        llm_slot_schedule.datetime = Night
        self.now = START
        self.reset = False
        self.sent = set()
        self.latencies = []
        self.extraction_ms = []
        self.progress = Counter()
        self.queue = []

    def request(self, url, method, body, timeout, **kwargs):
        if method == "POST" and url == memory.ENDPOINT:
            assert kwargs.get("api_key") is None
            stage, _ = fixture._response(body)
            if stage in ("A", "B"):
                import extract_llm_call_context
                assert body["id_slot"] == extract_llm_call_context._SLOT_OVERRIDE
            if stage != "probe":
                # Compare actual model input, independent of lane assignment. Never emit fingerprints.
                digest = hashlib.sha256(json.dumps([body["model"], body["messages"]], sort_keys=True).encode()).digest()
                if digest in self.sent:
                    self.count["repeat_" + stage] += 1
                self.sent.add(digest)
            if stage == "B" and self.reset:
                self.reset = False
                self.count["http"] += 1
                self.count["B"] += 1
                self.count["reset"] += 1
                raise ConnectionResetError()
        return super().request(url, method, body, timeout, **kwargs)

    @contextmanager
    def observe(self):
        self.measuring_db = True
        try:
            yield
        finally:
            self.measuring_db = False

    def checkpoint(self, led):
        with self.observe():
            states = [churn._observe(led.db, memory.CFG, pid) for (pid,) in
                      led.db.execute("SELECT project_id FROM patients ORDER BY project_id")]
        self.queue.append(sum(not s["complete"] for s in states))
        return states

    def ingest(self, led, post):
        import extract_llm
        if post:
            fixture._ingest(led, [post])
        before = self.count["extract"]
        start = time.perf_counter()
        result = extract_llm.run_pending(led, allow_cloud=False)
        self.extraction_ms.append((time.perf_counter() - start) * 1000)
        assert result["done"] == self.count["extract"] - before == int(bool(post))
        assert result["failed"] == result["left"] == 0 and not led.db.in_transaction

    def step(self, workers, lane):
        import extract_llm_resident as resident
        led = workers[lane]
        resident.extract_llm_call_context._SLOT_OVERRIDE = resident.local_llm.LANES[lane]
        start = time.perf_counter()
        result = resident._background_context_refresh(led, self.initial)
        self.latencies.append((time.perf_counter() - start) * 1000)
        assert result["status"] not in ("off", "error") and not led.db.in_transaction
        if result["status"] == "progressed":
            self.progress[lane] += 1
        return result

    def blocked(self, workers):
        import extract_llm_resident as resident
        led = workers[3]
        self.ingest(led, (1, 1, churn.INITIAL[0]))
        self.checkpoint(led)
        assert self.queue[-1] == 1
        before = self.count["http"]
        with patch.object(resident, "disk_free_mb", return_value=0) as disk:
            assert self.step(workers, 3)["status"] == "deferred"
            disk.assert_called()
        self.now += 60
        with patch.object(resident.cloud_backlog_pool, "memory_headroom", return_value=-1) as pressure:
            assert self.step(workers, 3)["status"] == "deferred"
            pressure.assert_called()
        self.now += 60
        with closing(sqlite3.connect(memory.DB, timeout=0)) as peer:
            peer.execute("BEGIN IMMEDIATE")
            result = self.step(workers, 3)
            assert peer.in_transaction and result["status"] == "deferred"
            assert result.get("reason") == "patient_context_scan_incomplete", result.get("reason")
            peer.rollback()
        self.checkpoint(led)
        assert self.queue[-1] == 1 and self.count["http"] == before
        return dict(refusal_ms=dict(zip(("disk", "memory", "writer"), map(round, self.latencies), strict=True)),
                    sends_during_refusal=self.count["http"] - before, remaining=self.queue[-1])

    def recover_reset(self, workers):
        import patient_context_refresh_state as state
        led = workers[3]
        self.now = START + 180
        self.ingest(led, None)  # the first extraction survived restart
        self.checkpoint(led)
        assert self.queue[-1] == 1
        self.reset = True
        result = self.step(workers, 3)
        assert not self.reset and result["status"] == "failed"
        with self.observe():
            due, cause = led.db.execute(
                "SELECT json_extract(content,'$.next_try'),json_extract(content,'$.same_reason') "
                "FROM artifacts WHERE kind=?", (state.SCAN,)).fetchone()
        assert cause == "local_transport" and due == self.now + 600
        before = self.count["http"]
        self.now = due - 60
        assert self.step(workers, 3)["status"] == "deferred" and self.count["http"] == before
        self.now = due
        self.drain(workers)
        assert self.count["repeat_B"] == 1 and self.count["B"] == 2

    def drain(self, workers):
        for _ in range(18):
            states = self.checkpoint(workers[3])
            if not self.queue[-1]:
                return states
            lane = LANES[len(self.latencies) % len(LANES)]
            result = self.step(workers, lane)
            assert result["status"] in ("progressed", "deferred"), result["status"]
            self.now += 1 if result["status"] == "progressed" else 60
        raise AssertionError("queue not drained")

    def idle_cost(self, workers):
        wal = Path(str(memory.DB) + "-wal")
        size = wal.stat().st_size
        before = self.count.copy()
        cpu = time.process_time()
        for _ in range(4):
            for lane in LANES:
                self.now += 60
                assert self.step(workers, lane)["status"] == "complete"
        delta = self.count - before
        assert not delta["http"]
        return dict(passes=12, cpu_s=round(time.process_time() - cpu, 4), wal_bytes=wal.stat().st_size - size,
                    sql=delta["sql"], commits=delta["commits"], http=delta["http"])

    def load(self, workers, mode):
        led = workers[3]
        self.recover_reset(workers)
        recovery = dict(visits=latency(self.latencies), retry_after_s=600, resends=self.count["repeat_B"],
                        remaining=self.queue[-1], sql=self.count["sql"])
        for post in churn.PEERS:
            self.ingest(led, post)
        self.drain(workers)
        before = self.count.copy()
        self.latencies.clear()
        self.extraction_ms.clear()
        self.progress.clear()
        self.queue.clear()
        # The same nine revisions. One every 61m10s, or all nine within nine seconds.
        for i in range(9):
            pid, revision = i % 3 + 1, i // 3 + 1
            self.now = START + 11520 + i * (3670 if mode == "steady" else 1)
            post = churn.edit(revision) if pid == 1 else (
                pid, pid * 10 + 1, f"合成の居室を第{pid * 10 + revision}棟に変更しました。")
            self.ingest(led, post)
            self.checkpoint(led)
            if mode == "steady":
                self.drain(workers)
        states = self.drain(workers)
        assert len(states) == 3 and all(s["published"] and s["reflected"] == 1 for s in states)
        assert all(s["states"] == ["complete"] * len(s["slots"]) and not any(s["resumes"]) for s in states)
        for s in states:
            assert all(b - a >= churn.INTERVAL for a, b in zip(s["slots"], s["slots"][1:]))
            assert max(Counter(t // churn.DAY for t in s["slots"]).values()) <= 4
        assert all(self.progress[lane] for lane in LANES)
        delta = self.count - before
        assert delta["extract"] == 9 and not any(delta["repeat_" + stage] for stage in ("extract", "A", "B"))
        result = dict(recovery=recovery, revisions=9, work=dict(delta), lane_progress=[self.progress[i] for i in LANES],
                      extraction=latency(self.extraction_ms), visit=latency(self.latencies),
                      peak_queue=max(self.queue), remaining=self.queue[-1], idle=self.idle_cost(workers))
        after = self.checkpoint(led)
        assert states == after
        return result


def worker(mode, phase):
    def forbid(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "subprocess.Popen",
                     "os.system", "os.posix_spawn", "os.fork"}:
            raise SystemExit("unexpected external operation")

    sys.addaudithook(forbid)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401
    from ledger import Ledger

    series = Pressure()
    initial = memory.resources()
    with ExitStack() as stack:
        workers = {lane: stack.enter_context(closing(Ledger(str(memory.DB.resolve()), busy_timeout_ms=10)))
                   for lane in LANES}
        data = series.blocked(workers) if phase == "prepare" else series.load(workers, mode)
        memory.check_locks()
    final = memory.resources()
    assert (initial["fd"], initial["threads"]) == (final["fd"], final["threads"])
    assert not any(final[k] for k in ("dbs", "transactions", "cursors", "outer", "inner", "units", "owned_turn"))
    print(json.dumps(dict(mode=mode, phase=phase, totals=dict(series.count), **data)), flush=True)


def main():
    if (not __debug__ or os.environ.get("MCS_TEST_SANDBOX") != "1"
            or Path.cwd() != (Path.home() / "tmp").resolve()):
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("steady", "burst"))
    parser.add_argument("--worker", choices=("prepare", "resume"))
    args = parser.parse_args()
    if args.worker:
        assert os.environ.get("MCS_ROOT") == str(Path.cwd()) and os.environ.get("MCS_LLM_ADMISSION") == "0"
        return worker(args.mode, args.worker)
    memory.DB.parent.mkdir()
    Path("config.json").write_text(json.dumps(memory.CFG))
    env = dict(HOME=str(Path.home()), MCS_ROOT=str(Path.cwd()), TMPDIR=str(Path.cwd()),
               MCS_TEST_SANDBOX="1", MCS_LLM_ADMISSION="0", TZ="UTC")
    for phase in ("prepare", "resume"):
        subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), args.mode,
                        "--worker", phase], env=env, check=True, timeout=180)


if __name__ == "__main__":
    main()
