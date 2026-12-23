"""The run record separates held from released run-lock seconds and does not count substages twice."""
from contextlib import contextmanager

import pytest

import run_stage_budget
import writer_lock


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(run_stage_budget.time, "monotonic", lambda: now[0])
    return now


def test_held_and_released_seconds_cover_the_run_across_every_kind_of_window(clock, monkeypatch):
    @contextmanager
    def two_second_retake(db, lock_fd, wait_s=None, deadline=None):
        try:
            yield
        finally:                             # the real window retakes the lock on a failed call too
            clock[0] += 2

    monkeypatch.setattr(writer_lock, "unlocked_transport", two_second_retake)
    deadline = clock[0] + run_stage_budget.RUN_DEADLINE_S
    result = {}

    clock[0] += 100
    with run_stage_budget._lock_window(result, deadline, None, 3, voluntary=True):
        clock[0] += 5
    assert result["run_lock"] == {"hold_sum_s": 100, "hold_max_s": 100, "hold_count": 1,
                                  "released_s": 7, "yields": 1, "yield_reacquire_s": 2}

    clock[0] += 50
    with pytest.raises(ValueError):          # a model call that fails still counts as released
        with run_stage_budget._lock_window(result, deadline, None, 3, wait_s=60, deadline=deadline):
            clock[0] += 38
            raise ValueError("synthetic")
    assert result["run_lock"]["hold_sum_s"] == 150 and result["run_lock"]["released_s"] == 47

    clock[0] += 173
    gate = {"released_at": clock[0], "verify_window_s": 10.0, "reacquire_s": 1.0}
    clock[0] += 11
    run_stage_budget._note_snapshot_window(result, deadline, gate)
    with run_stage_budget._final_hold(result, deadline):
        clock[0] += 9
    assert result["run_lock"] == {"hold_sum_s": 332, "hold_max_s": 173, "hold_count": 4,
                                  "released_s": 58, "yields": 1, "yield_reacquire_s": 2}
    assert 332 + 58 == clock[0] - 1000


@pytest.mark.parametrize("error, gate, count", [
    (writer_lock.RunLockLost(held=False), None, 0),
    (writer_lock.RunLockLost(held=True), None, 1),
    (RuntimeError("synthetic"), {"reason": "run_lock_timeout"}, 0),
    (RuntimeError("synthetic"), {"reason": "run_lock_held"}, 1)])
def test_a_lock_that_was_never_retaken_adds_no_last_segment(clock, error, gate, count):
    result = {"snapshot_gate": gate}
    with pytest.raises(type(error)):
        with run_stage_budget._final_hold(result, clock[0] + 480):
            raise error
    assert result.get("run_lock", {}).get("hold_count", 0) == count


@pytest.mark.parametrize("gate", [None, {"allowed": True, "attempted": False}])
def test_a_finish_without_an_unlocked_window_records_none(clock, gate):
    result = {}
    run_stage_budget._note_snapshot_window(result, clock[0] + 480, gate)
    assert result == {}


def test_the_stage_total_counts_only_the_outermost_stages(clock):
    result = {}

    def derive():
        with run_stage_budget._stage_timer(result, "derive_signals", 1480):
            clock[0] += 4
        clock[0] += 1

    run_stage_budget._run_stage(result, "derive", 1480, derive)
    run_stage_budget._run_stage(result, "deliver", 1480, lambda: clock.__setitem__(0, clock[0] + 2))
    assert result["stage_elapsed_s"] == {"derive_signals": 4, "derive": 5, "deliver": 2}
    assert result["stage_total_s"] == 7
