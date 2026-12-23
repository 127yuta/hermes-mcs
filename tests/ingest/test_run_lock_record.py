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
    def two_second_retake(db, lock_fd, deadline=None):
        yield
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
    started = clock[0]
    clock[0] += 70
    result["semantic"] = {
        "lock_hold": {"hold_sum_s": 30.0, "hold_max_s": 20.0, "hold_count": 3},
        "transport": {"llm_transport_s": 38.0, "llm_reacquire_s": 2.0}}
    run_stage_budget._note_semantic_holds(result, deadline, started)
    assert result["run_lock"]["hold_sum_s"] == 180 and result["run_lock"]["released_s"] == 47

    clock[0] += 173
    gate = {"released_at": clock[0], "verify_window_s": 10.0, "reacquire_s": 1.0}
    clock[0] += 11
    run_stage_budget._note_snapshot_window(result, deadline, gate)
    clock[0] += 9
    run_stage_budget._note_hold(result, deadline, clock[0])
    assert result["run_lock"] == {"hold_sum_s": 362, "hold_max_s": 173, "hold_count": 7,
                                  "released_s": 58, "yields": 1, "yield_reacquire_s": 2}
    assert 362 + 58 == clock[0] - 1000


@pytest.mark.parametrize("semantic", [
    None, {"skipped": "slot_busy"},
    {"lock_hold": {"hold_sum_s": 4.0, "hold_max_s": 4.0, "hold_count": 1}}])
def test_a_drain_that_never_released_leaves_the_open_segment_alone(clock, semantic):
    result = {"semantic": semantic}
    run_stage_budget._note_semantic_holds(result, clock[0] + 480, clock[0])
    assert "run_lock" not in result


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
