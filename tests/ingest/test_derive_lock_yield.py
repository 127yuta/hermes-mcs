"""Derive lets waiting writers in between its substages without losing the tick's own guarantees."""
import calendar
import os
import sqlite3
import time
from contextlib import closing

import pytest

import drug_map
import extract
import followup_items
import mcs_signals
import rollup
import rollup_scan
import run_check
import run_derive
import run_stage_budget
import scheduled_jobs
import writer_lock
from extract_testkit import _ledger

CFG = {"signals": {}}
DRAIN_MAY_WAIT = run_derive._drain_may_wait


@pytest.fixture
def derive(tmp_path, monkeypatch):
    """stage_derive over inert substages, a real lock file and a window hook in place of the pause."""
    monkeypatch.setattr(writer_lock, "code_stamp", lambda: 1)
    monkeypatch.setattr(writer_lock, "HOME", str(tmp_path))
    (tmp_path / "data").mkdir(exist_ok=True)
    # the real wall clock must not decide whether a window opens
    monkeypatch.setattr(run_derive, "_drain_may_wait", lambda now: False)
    path = str(tmp_path / "run.lock")
    fd = writer_lock.acquire_run_lock(path)
    seen = []

    def step(name, value):
        def run(*args, **kwargs):
            seen.append(name)
            return value() if callable(value) else dict(value)
        return run

    monkeypatch.setattr(extract, "run_pending", step("rules", {"done": 0, "pids": []}))
    monkeypatch.setattr(run_derive, "_derive_realtime_llm", step("llm", {}))
    monkeypatch.setattr(drug_map, "configured", lambda cfg: (None, None))
    monkeypatch.setattr(drug_map, "derive", step("medications", {"done": 0, "pids": [], "status": "unavailable"}))
    monkeypatch.setattr(rollup_scan, "scan_fair_dirty_projects",
                        step("rollup", lambda: rollup_scan.RollupScan((), (), False)))
    monkeypatch.setattr(rollup, "rebuild_many", lambda *a, **k: 0)
    signals = mcs_signals.evaluate
    monkeypatch.setattr(mcs_signals, "evaluate", step("signals", {"errors": []}))
    monkeypatch.setattr(followup_items, "sync", step("followup_items", {}))

    with closing(_ledger(tmp_path)) as ledger:
        class Case:
            db_path = ledger.db.execute("PRAGMA database_list").fetchone()[2]

            def __init__(self):
                self.ledger, self.path, self.fd, self.seen = ledger, path, fd, seen
                self.marker = tmp_path / "data" / writer_lock.UPDATE_MARKER_NAME
                self.result = None

            def use_real_signals(self):
                monkeypatch.setattr(mcs_signals, "evaluate", signals)

            def run(self, window=lambda index: None, *, elapsed=200.0, lock_fd=fd):
                """One derive stage ``elapsed`` seconds into its run; returns its result."""
                real_sleep = time.sleep
                windows = []

                def pause(seconds):
                    if seconds != run_derive.lock_yield_s:          # the reacquire poll
                        return real_sleep(seconds)
                    seen.append("window")
                    windows.append(1)
                    window(len(windows) - 1)

                seen.clear()
                self.result = {"errors": [], "snapshot_reserve": "released"}
                deadline = time.monotonic() + run_stage_budget.RUN_DEADLINE_S - elapsed
                with monkeypatch.context() as patch:
                    patch.setattr(run_derive.time, "sleep", pause)
                    run_derive.stage_derive(ledger, self.result, deadline, CFG,
                                            llm_budget_cap=0, run_lock_fd=lock_fd)
                return self.result

            def save_elsewhere(self, project_id):
                """A derive input written by another process's connection."""
                with closing(sqlite3.connect(self.db_path)) as other, other:
                    other.execute("INSERT INTO patients(project_id,is_archived,created_at,last_seen) "
                                  "VALUES (?,0,1,1)", (project_id,))

        yield Case()
    os.close(fd)


ORDER = ["rules", "window", "llm", "medications", "window", "rollup", "window", "signals", "window",
         "followup_items"]


def test_another_writer_gets_the_lock_between_substages(derive):
    def window(index):
        other = writer_lock.acquire_run_lock(derive.path)
        assert other is not None
        os.close(other)

    result = derive.run(window)
    assert derive.seen == ORDER
    assert result["errors"] == []
    assert writer_lock.acquire_run_lock(derive.path) is None     # held again afterwards


@pytest.mark.parametrize("index", range(4))
def test_an_update_in_a_window_stops_every_later_substage(derive, index):
    changes = []

    def window(at):
        if at == index:
            derive.marker.write_text("synthetic")
            changes.append(derive.ledger.db.total_changes)

    with pytest.raises(writer_lock.RunLockLost) as lost:
        derive.run(window)
    assert lost.value.held is True
    stop = [i for i, name in enumerate(ORDER) if name == "window"][index]
    assert derive.seen == ORDER[:stop + 1]
    assert derive.ledger.db.total_changes == changes[0]


@pytest.mark.parametrize("index", range(4))
def test_a_lock_that_cannot_be_retaken_stops_every_later_substage(derive, monkeypatch, index):
    monkeypatch.setattr(writer_lock, "RUN_LOCK_REACQUIRE_S", 0.05)
    monkeypatch.setattr(writer_lock, "RUN_LOCK_POLL_S", 0.01)
    holder, changes = [], []

    def window(at):
        if at == index:
            holder.append(writer_lock.acquire_run_lock(derive.path))
            changes.append(derive.ledger.db.total_changes)

    try:
        with pytest.raises(writer_lock.RunLockLost) as lost:
            derive.run(window)
        assert lost.value.held is False
        stop = [i for i, name in enumerate(ORDER) if name == "window"][index]
        assert derive.seen == ORDER[:stop + 1]
        assert derive.ledger.db.total_changes == changes[0]
    finally:
        for fd in holder:
            os.close(fd)


def test_signals_evaluate_inputs_saved_in_the_windows_before_them(derive):
    derive.use_real_signals()
    derive.run(lock_fd=None)
    settled = derive.run(lock_fd=None)["signals"]
    assert settled["input_changed"] is False

    changed = derive.run(lambda index: derive.save_elsewhere(91) if index == 2 else None)["signals"]
    assert changed["input_changed"] is True and changed["detectors_skipped"] == []
    # The stored fingerprint names the inputs that were read, so nothing is evaluated twice.
    assert derive.run(lock_fd=None)["signals"]["input_changed"] is False


def test_an_input_saved_after_signals_is_evaluated_by_the_next_run(derive):
    derive.use_real_signals()
    derive.run(lock_fd=None)
    late = derive.run(lambda index: derive.save_elsewhere(92) if index == 3 else None)["signals"]
    assert late["input_changed"] is False
    following = derive.run(lock_fd=None)["signals"]
    assert following["input_changed"] is True and following["detectors_skipped"] == []


@pytest.mark.parametrize("case", ["drain_may_still_wait", "reacquire_would_not_fit", "no_lock"])
def test_the_lock_is_kept_when_a_window_could_cost_the_run(derive, monkeypatch, case):
    if case == "drain_may_still_wait":
        monkeypatch.setattr(run_derive, "_drain_may_wait", lambda now: True)
    options = {"drain_may_still_wait": {},
               "reacquire_would_not_fit": {"elapsed": 330.0},
               "no_lock": {"lock_fd": None}}[case]
    derive.run(**options)
    assert derive.seen == [name for name in ORDER if name != "window"]
    assert writer_lock.acquire_run_lock(derive.path) is None


def test_windows_open_early_in_a_run_that_no_drain_started_with(derive):
    derive.run(elapsed=20.0)
    assert derive.seen == ORDER


@pytest.mark.parametrize("elapsed, opens", [(100.0, False), (200.0, True)])
def test_an_unreadable_drain_schedule_falls_back_to_the_runs_own_start(derive, monkeypatch, elapsed, opens):
    monkeypatch.setattr(run_derive, "_drain_may_wait", DRAIN_MAY_WAIT)
    monkeypatch.setattr(scheduled_jobs, "CRON_JOBS", [("MCS durable drain", "@hourly", "mcs_deep.sh")])
    derive.run(elapsed=elapsed)
    assert ("window" in derive.seen) is opens


def _utc(hour, minute, second):
    return calendar.timegm((2026, 10, 19, hour, minute, second))


@pytest.mark.parametrize("schedule, now, waits", [
    ("10,40 * * * *", _utc(5, 9, 59), False),
    ("10,40 * * * *", _utc(5, 10, 0), True),
    ("10,40 * * * *", _utc(5, 12, 40), True),
    ("10,40 * * * *", _utc(5, 12, 41), False),
    ("10,40 * * * *", _utc(5, 25, 0), False),
    ("10,40 * * * *", _utc(5, 40, 0), True),
    ("59 * * * *", _utc(6, 1, 30), True),              # across the hour
    ("10 5 * * *", _utc(6, 10, 30), False),            # another hour's slot
])
def test_a_drain_may_wait_only_right_after_its_slot(monkeypatch, schedule, now, waits):
    monkeypatch.setattr(scheduled_jobs, "CRON_JOBS", [
        ("MCS unread check", "* * * * *", "mcs_check.sh"), ("MCS durable drain", schedule, "mcs_deep.sh")])
    assert run_derive._drain_may_wait(now, time.gmtime) is waits


@pytest.mark.parametrize("jobs", [
    [], [("MCS durable drain", "10-40 * * * *", "mcs_deep.sh")], [("MCS durable drain", "75 * * * *", "mcs_deep.sh")],
    [("MCS durable drain", "10 * * * 1", "mcs_deep.sh")]])
def test_a_schedule_that_cannot_be_placed_on_the_clock_is_refused(monkeypatch, jobs):
    monkeypatch.setattr(scheduled_jobs, "CRON_JOBS", jobs)
    with pytest.raises(ValueError):
        run_derive._drain_may_wait(_utc(5, 25, 0), time.gmtime)


def test_the_shipped_drain_schedule_is_readable():
    assert run_derive._drain_may_wait(time.time()) in (True, False)


def test_the_rival_bound_covers_the_wait_of_a_run_started_together():
    """run_derive cannot import run_check; the bound restated there must outlast its lock wait."""
    assert run_derive.rival_start_s > run_check.LOCK_WAIT_S


def test_the_run_record_counts_the_windows_and_names_the_rollup_time(derive):
    result = derive.run()
    lock = result["run_lock"]
    assert (lock["yields"], lock["hold_count"]) == (4, 4)
    assert 200 <= lock["hold_max_s"] <= lock["hold_sum_s"]
    assert 0 <= lock["yield_reacquire_s"] <= lock["released_s"]
    assert {"derive_rules", "derive_llm", "derive_medications", "derive_rollup_selection",
            "derive_rollup", "derive_signals"} <= set(result["stage_elapsed_s"])
    assert "run_lock" not in derive.run(lock_fd=None)
