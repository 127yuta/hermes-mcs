"""One synthetic resident, one ledger, one series. Run once per mode, with and without --trace.

MCS_TEST_PYTHON=python3.14 sandbox-exec -p '(version 1) (allow default) (deny network*)' \
  scripts/run_tests.sh --synthetic-benchmark "$PWD/tests/patients/context_resident_memory.py" unavailable
JSON lines on stdout contain aggregates only. Never store model bodies or expanded SQL.
"""
import argparse
from collections import Counter
import ctypes
import fcntl
import gc
import json
import os
from pathlib import Path
import resource
import sqlite3
import sys
import threading
import time
import tracemalloc
from types import GeneratorType

BATCH = {"unchanged": 72, "display": 180, "unavailable": 20, "mixed": 4, "corrections": 4}
ENDPOINT = "http://127.0.0.1:1/v1/chat/completions"
DB = Path("data/ledger.db")
CFG = {"local_llm": {"url": ENDPOINT, "model": "synthetic"}, "cloud_llm": {"mode": "off"},
       "semantic": {"mode": "off", "judge": "local"},
       "extract": {"patient_context": {"enabled": True, "publication": True}}}


def isolate():
    if (not __debug__ or os.environ.get("MCS_TEST_SANDBOX") != "1"
            or Path.cwd() != (Path.home() / "tmp").resolve() or DB.exists()):
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark in a fresh sandbox")
    os.environ.update(MCS_ROOT=str(Path.cwd()), MCS_LLM_ADMISSION="0")
    DB.parent.mkdir()
    Path("config.json").write_text(json.dumps(CFG))
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

    def forbid(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "subprocess.Popen",
                     "os.system", "os.posix_spawn", "os.fork"}:
            raise SystemExit("non-synthetic operation")

    sys.addaudithook(forbid)


class Series:
    def __init__(self):
        import bounded_http
        import context_local_recovery_support as fixture
        import extract_llm_resident as resident
        import local_llm
        import writer_lock

        self.count = Counter()
        self.fault = None
        self.revision = 0
        self.now = fixture.BASE
        mono = time.monotonic
        time.time = lambda: self.now
        time.monotonic = lambda: mono() + (self.now - fixture.BASE)
        bounded_http.bounded_http_request = self.request
        resident.disk_free_mb = lambda db: 100000
        resident._context_memory_available = lambda: True
        resident.extract_llm_call_context._SLOT_OVERRIDE = local_llm.LANES[3]
        os.environ[local_llm.TURN_LOCK_ENV] = str(DB.parent / "turn.lock")
        self.initial = writer_lock.updater_state()
        connect = sqlite3.connect

        def opened(*args, **kwargs):
            db = connect(*args, **kwargs)
            self.count["connections"] += 1
            db.set_trace_callback(self.sql)
            return db

        sqlite3.connect = opened

    def sql(self, statement):
        if not self.measuring_db:
            self.count["sql"] += 1
            if statement[:6].upper() == "COMMIT":
                self.count["commits"] += 1

    measuring_db = False

    def request(self, url, method, body, timeout, *, api_key=None, **kwargs):
        import context_local_recovery_support as fixture
        import local_llm
        self.count["http"] += 1
        if api_key is not None:
            raise SystemExit("unexpected credentials")
        if method == "GET" and url == local_llm.probe_urls(ENDPOINT)[0]:
            return 200, {}, b'{"data":[{"id":"synthetic"}]}'
        if method == "GET" and url == local_llm.probe_urls(ENDPOINT)[1]:
            return 200, {}, json.dumps([{"id": i, "is_processing": False} for i in range(3)]).encode()
        if (url, method) != (ENDPOINT, "POST"):
            raise SystemExit("unexpected destination")
        stage, answer = fixture._response(body)
        self.count[stage] += 1
        if stage == "B" and self.fault:
            self.count[str(self.fault)] += 1
            return self.fault, {}, b"{}"
        return 200, {}, json.dumps({"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(answer)}}]}).encode()

    def seed(self, led):
        import context_local_recovery_support as fixture
        import extract_llm
        self.now += 86400
        self.revision += 1
        fixture._ingest(led, [(1, 1, f"合成の生活記録{self.revision:03d}。")])
        result = extract_llm.run_pending(led, allow_cloud=False)
        assert result["done"] == 1

    def visit(self, led, fault=None):
        import cloud_backlog_codes
        import extract_llm_resident as resident
        self.fault = fault
        before = self.count["B"]
        outcome = resident._background_context_refresh(led, self.initial)
        self.fault = None
        assert not led.db.in_transaction
        status, lane, reason = (outcome.get(k) for k in ("status", "lane", "reason"))
        if fault:
            assert self.count["B"] == before + 1 and lane == "B", (status, lane, reason)
            if fault == 503:
                assert (status, reason) == ("deferred", "patient_context_endpoint_unavailable")
            else:
                assert (status, reason) == ("failed", "patient_context_incomplete_response")
        # Advance both clocks between visits, including the resident's pause. No bypass
        # of readiness or clearing of retry state. One simulated minute per idle poll.
        self.now += max(60, cloud_backlog_codes._context_retry_delay(outcome))
        return status, lane, reason

    def display(self, led):
        import patient_context_view
        view = patient_context_view.evidence(led.db, 1, cfg=CFG)
        assert view["summary"] and not led.db.in_transaction
        self.count["display"] += 1
        self.now += 1

    def idle(self, led):
        before = self.count["http"]
        outcome = self.visit(led)
        assert outcome[0] == "complete", outcome
        assert self.count["http"] == before
        self.count["unchanged"] += 1

    def recover(self, led):
        import patient_context_refresh_state as state
        self.visit(led, 500)
        self.measuring_db = True
        due, attempts = led.db.execute(
            "SELECT json_extract(content,'$.next_try'),json_extract(content,'$.attempts') "
            "FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1", (state.SCAN,)).fetchone()
        self.measuring_db = False
        assert attempts == 1 and due == self.now - 60 + 600
        self.now = due
        self.publish(led)

    def publish(self, led):
        for expected in "BCA":
            outcome = self.visit(led)
            assert outcome[:2] == ("progressed", expected), outcome
        self.idle(led)
        self.display(led)

    def cycle(self, led, mode):
        if mode == "unchanged":
            self.idle(led)
        elif mode == "display":
            self.display(led)
        elif mode == "unavailable":
            self.visit(led, 503)
        else:
            self.seed(led)
            if mode == "mixed":
                self.visit(led, 503)
                self.recover(led)
            else:
                self.publish(led)


def memory():
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        # proc_taskinfo starts with virtual and resident size, both in bytes.
        info = (ctypes.c_uint64 * 12)()
        size = ctypes.sizeof(info)
        assert _proc_pidinfo(os.getpid(), 4, 0, info, size) == size
        return {"rss": info[1], "peak_rss": peak}
    pages = int(Path("/proc/self/statm").read_text().split()[1])
    return {"rss": pages * os.sysconf("SC_PAGE_SIZE"), "peak_rss": peak * 1024}


if sys.platform == "darwin":
    _proc_pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo


def descriptors():
    count = 0
    for fd in os.listdir("/dev/fd"):
        try:
            os.fstat(int(fd))
        except OSError:  # directory handle already closed
            continue
        count += 1
    return count


def check_locks():
    for path in DB.parent.glob("*.lock"):
        with path.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def resources():
    import local_llm
    import patient_context_refresh as refresh
    import patient_context_refresh_unit as unit

    dbs = tx = cursors = outer = inner = units = 0
    objects = gc.get_objects()
    for obj in objects:
        if isinstance(obj, sqlite3.Connection):
            try:
                tx += obj.in_transaction
                dbs += 1
            except sqlite3.ProgrammingError:
                pass  # closed, even if the ledger is still reachable
        elif isinstance(obj, sqlite3.Cursor):
            cursors += 1
        elif isinstance(obj, GeneratorType) and obj.gi_suspended:
            outer += obj.gi_code is refresh._run_due.__code__
            inner += obj.gi_code is refresh._run_one_unit.__code__
        elif isinstance(obj, unit._Unit):
            units += 1
    return dict(objects=len(objects), dbs=dbs, transactions=tx, cursors=cursors,
                outer=outer, inner=inner, units=units, fd=descriptors(), threads=threading.active_count(),
                owned_turn=local_llm._OWNED_TURN.get() is not None, garbage=len(gc.garbage))


def history(series, led):
    series.measuring_db = True
    try:
        rows, size, quota, billed = led.db.execute(
            "SELECT count(*),sum(length(CAST(content AS BLOB))+ifnull(length(CAST(meta AS BLOB)),0)),"
            "sum(kind='patient_context_generation_v1'),sum(kind GLOB 'cloud_usage_*') FROM artifacts"
        ).fetchone()
    finally:
        series.measuring_db = False
    return dict(artifact_rows=rows, artifact_bytes=size, generations=quota, cloud_usage=billed,
                child_waits=len(getattr(led, "_patient_context_child_wait", {})),
                history_waits=len(getattr(led, "_patient_context_history_wait", {})),
                preferred=hasattr(led, "_patient_context_prefer"))


def allocations():
    # Trace only allocations since warm-up. No per-call mocks, snapshot history or
    # growing lists of samples are kept in the process being measured.
    current, peak = tracemalloc.get_traced_memory()
    stats = tracemalloc.take_snapshot().statistics("lineno")
    top = []
    own = product = 0
    for stat in stats:
        frame = stat.traceback[0]
        if frame.filename in (__file__, tracemalloc.__file__):
            own += stat.size
            continue
        if "/mcs/" in frame.filename:
            product += stat.size
        if len(top) < 10:
            top.append([os.path.basename(frame.filename), frame.lineno, stat.size, stat.count])
    return dict(traced=current, peak_traced=peak, observer=own, product=product, top=top)


def sample(series, led, phase, cycles, baseline, elapsed=0, cpu=0):
    pre = resources()
    collected = gc.collect()
    live = resources()
    check_locks()
    wal = Path(str(DB) + "-wal")
    row = dict(phase=phase, cycles=cycles, elapsed=elapsed, cpu=cpu, **memory(), **live,
               before_gc=pre, collected=collected, totals=dict(series.count),
               db_bytes=DB.stat().st_size if DB.exists() else 0,
               wal=wal.stat().st_size if wal.exists() else 0)
    if led is not None:
        row.update(history(series, led))
    if tracemalloc.is_tracing():
        row.update(allocations())
        tracemalloc.reset_peak()
    print(json.dumps(row), flush=True)
    for values in (pre, live):
        assert values["dbs"] == int(led is not None) and not values["transactions"]
        assert not any(values[k] for k in ("outer", "inner", "cursors", "units", "owned_turn", "garbage"))
        assert values["threads"] == baseline["threads"]
        assert values["fd"] == baseline["fd"]
    return row.get("generations"), row.get("cloud_usage")


def carry(series, led):
    """Hold a completed scan across two waits, resume once, then close a second suspended scan."""
    from unittest.mock import patch
    import patient_context_refresh_state as state

    def sleep(seconds):
        series.now += seconds

    # Exercise the separate read-only SQLite connection before comparing FD counts.
    series.seed(led)
    series.publish(led)
    for resume in (True, False):
        series.seed(led)
        baseline = resources()
        sent = series.count["B"]
        with patch.object(state, "acquire_run_lock", lambda: None), patch.object(time, "sleep", sleep):
            for _ in range(2):
                assert series.visit(led)[2] == "run_lock"
                snap = resources()
                check_locks()
                assert snap["outer"] == snap["inner"] == snap["units"] == 1
                assert snap["dbs"] == 1 and snap["fd"] == baseline["fd"], (baseline, snap)
                assert not (snap["transactions"] or snap["cursors"] or snap["owned_turn"])
                print(json.dumps(dict(phase="suspended", **snap)), flush=True)
        unit = led._patient_context_completed
        if resume:
            assert series.visit(led)[:2] == ("progressed", "B")
        else:
            before = series.count["sql"]
            led.close()
            assert series.count["sql"] == before
        assert unit.gi_frame is None and not hasattr(led, "_patient_context_completed")
        assert series.count["B"] == sent + 1


def caches(series, led):
    """Separate, direct helper probes: a burst of waits and changing local model settings."""
    import local_llm
    import patient_context_quality_controller as controller
    import patient_context_refresh as refresh

    def probe(index, busy):
        def request(url, method, body, timeout, deadline):
            if method == "GET" and busy:
                return 200, {}, b'[{"id":0,"is_processing":true}]'
            return series.request(url, method, body, timeout)

        local_llm.probe_format_cached(
            ENDPOINT, f"synthetic-{busy}-{index}", {}, memory=controller._FORMAT_MODES,
            client_route="mcs.patient_context", request_fn=request)

    def report(phase, n):
        gc.collect()
        row = dict(phase=phase, cycles=n, formats=len(controller._FORMAT_MODES),
                   deferred=len(local_llm._probe_defer_since),
                   children=len(refresh._child_waits(led, "local_takeover")),
                   history=len(refresh._history_waits(led)))
        if tracemalloc.is_tracing():
            row.update(allocations())
        print(json.dumps(row), flush=True)

    probe(0, False)
    probe(0, True)
    report("baseline", 0)
    for _ in range(256):
        probe(0, False)
        probe(0, True)
    report("same_settings", 256)
    for i in range(1, 257):
        refresh._remember_patient(led, i, {"reason": refresh.CHILD_WAIT_REASON})
        refresh._remember_patient(led, i, {"reason": "patient_context_cloud_not_sent",
                                           "cloud_refusal": "repeat_success"})
        probe(i, False)
        probe(i, True)
        if i % 64 == 0:
            report("burst", i)
    series.now += 86400
    probe(257, False)
    report("next_day", 257)
    led.close()
    report("closed", 257)
    # Diagnostic teardown only, after the normal close measurement in this disposable process.
    controller._FORMAT_MODES.clear()
    local_llm._probe_defer_since.clear()
    report("cleared_by_benchmark", 257)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=(*BATCH, "carry", "caches"))
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--batches", type=int, default=5,
                        help="Run more batches on the same connection after the standard warm-up.")
    args = parser.parse_args()
    if args.batches < 1 or (args.mode in ("carry", "caches") and args.batches != 5):
        parser.error("Choose a positive batch count for one of the repeatable workloads.")
    isolate()
    series = Series()
    from ledger import Ledger
    start = resources()
    led = Ledger(str(DB.resolve()))
    if args.mode in ("carry", "caches"):
        if args.trace:
            tracemalloc.start()
        try:
            if args.mode == "carry":
                carry(series, led)
            else:
                caches(series, led)
        finally:
            led.close()
        sample(series, None, "released", 2 if args.mode == "carry" else 257, start)
        return
    try:
        if args.mode in ("unchanged", "display", "unavailable"):
            series.seed(led)
            if args.mode != "unavailable":
                series.publish(led)
        for _ in range(3):
            series.cycle(led, args.mode)
        series.count.clear()
        gc.collect()
        baseline = resources()
        print(json.dumps(dict(mode=args.mode, trace=args.trace, python=sys.version.split()[0],
                              batch=BATCH[args.mode], initial=start)), flush=True)
        if args.trace:
            tracemalloc.start()
        fixed = sample(series, led, "warm", 0, baseline)
        n = 0
        for _ in range(args.batches):
            wall, cpu = time.perf_counter(), time.process_time()
            for _ in range(BATCH[args.mode]):
                series.cycle(led, args.mode)
                n += 1
            counts = sample(series, led, "batch", n, baseline, time.perf_counter()-wall, time.process_time()-cpu)
            if args.mode in ("unchanged", "display"):
                assert fixed == counts and not series.count["http"]
        if args.mode == "unavailable":
            assert series.count["503"] == n
            series.recover(led)
            sample(series, led, "recovered", n, baseline)
    finally:
        led.close()
    del led
    sample(series, None, "closed", n, start)


if __name__ == "__main__":
    main()
