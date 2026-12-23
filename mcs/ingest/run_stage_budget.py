"""収集実行の段ごとの時間予算・計測・持ち越しと、段の間で開いたトランザクションの検出を扱う。"""
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar

import collection_diagnostics
import sql_deadline
import writer_lock

RUN_DEADLINE_S = 480          # whole-run cap; per-request timeouts are not enough
_in_stage = ContextVar("in_stage", default=False)


class TickTransactionOpen(RuntimeError):
    """A tick stage left a transaction open that later stages must not commit."""


def _require_closed_transaction(ledger, result):
    if ledger.db.in_transaction:
        if "tick: transaction_open" not in result["errors"]:
            result["errors"].append("tick: transaction_open")
        raise TickTransactionOpen("tick_transaction_open")


def _defer_stage(result, name):
    deferred = result.setdefault("deferred_stages", [])
    deferred.append(name)
    # Skipped work is recorded as a 'deferred' error; a run with nothing
    # else wrong still finishes 'ok' (run_check._finish_run).
    # One compact entry so later errors survive the runs.error [:8] cut.
    errors = result.setdefault("errors", [])
    prev = "deadline_deferred:" + ",".join(deferred[:-1])
    entry = "deadline_deferred:" + ",".join(deferred)
    if prev in errors:
        errors[errors.index(prev)] = entry
    else:
        errors.append(entry)


@contextmanager
def _stage_timer(result, name, deadline, started=None):
    """Record one stage's elapsed seconds and the run summary on exit.

    ``stage_elapsed_s`` holds stages and their substages side by side, so its sum
    counts substages twice; ``stage_total_s`` adds up the outermost stages only."""
    if started is None:
        started = time.monotonic()
    outermost = not _in_stage.get()
    token = _in_stage.set(True)
    try:
        yield
    finally:
        _in_stage.reset(token)
        finished = time.monotonic()
        if outermost:
            result["stage_total_s"] = round(
                result.get("stage_total_s", 0.0) + max(0, finished - started), 3)
        durations = result.setdefault("stage_elapsed_s", {})
        durations[name] = round(max(0, finished - started), 3)
        result["run"] = {
            "elapsed_s": round(max(0, finished - (deadline - RUN_DEADLINE_S)), 3),
            "overshoot_s": round(max(0, finished - deadline), 3),
            "slowest_stage": max(durations, key=durations.get),
        }


def _run_stage(result, name, deadline, function, *args, required=False, stop_sql=None, **kwargs):
    """Measure a stage and defer optional work once the run budget is spent.

    With ``stop_sql`` (a SQLite connection) the stage's statements on it stop
    at the deadline too, and that interrupt defers the stage like a late start."""
    started = time.monotonic()
    if started >= deadline and not required:
        _defer_stage(result, name)
        return None
    if stop_sql is not None:
        sql_deadline.stop_at(stop_sql, deadline, clock=time.monotonic)
    with _stage_timer(result, name, deadline, started):
        try:
            return function(*args, **kwargs)
        except sqlite3.OperationalError as e:
            if (stop_sql is not None and time.monotonic() >= deadline
                    and getattr(e, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT):
                _defer_stage(result, name)
                return None
            collection_diagnostics.mark_stage(e, name)
            raise
        except BaseException as e:
            collection_diagnostics.mark_stage(e, name)
            raise
        finally:
            if stop_sql is not None:
                sql_deadline.release(stop_sql)


# ---------- how long the run held the run lock ----------


def _lock_record(result):
    return result.setdefault("run_lock", {
        "hold_sum_s": 0.0, "hold_max_s": 0.0, "hold_count": 0, "released_s": 0.0,
        "yields": 0, "yield_reacquire_s": 0.0})


def _note_hold(result, deadline, until, released_s=0.0):
    """Close the segment held up to ``until``, then skip ``released_s`` unlocked seconds.

    Held and released seconds follow each other from the run's start without a gap,
    so their sum is where the open segment began. Seconds only, for the run log."""
    record = _lock_record(result)
    held_since = deadline - RUN_DEADLINE_S + record["hold_sum_s"] + record["released_s"]
    hold = max(0.0, until - held_since)
    record["hold_sum_s"] = round(record["hold_sum_s"] + hold, 3)
    record["hold_max_s"] = round(max(record["hold_max_s"], hold), 3)
    record["hold_count"] += 1
    record["released_s"] = round(record["released_s"] + max(0.0, released_s), 3)


@contextmanager
def _lock_window(result, run_deadline, db, lock_fd, deadline=None, *, voluntary=False):
    """``writer_lock.unlocked_transport`` with its window recorded in ``result["run_lock"]``.

    ``voluntary`` marks a yield to other writers, counted apart from model calls."""
    released = time.monotonic()
    ended = None
    try:
        with writer_lock.unlocked_transport(db, lock_fd, deadline=deadline):
            try:
                yield
            finally:
                ended = time.monotonic()
    finally:
        if ended is not None:
            retaken = time.monotonic()
            _note_hold(result, run_deadline, released, retaken - released)
            if voluntary:
                record = _lock_record(result)
                record["yields"] += 1
                record["yield_reacquire_s"] = round(
                    record["yield_reacquire_s"] + max(0.0, retaken - ended), 3)


def _note_semantic_holds(result, deadline, started):
    """Add the segments a semantic drain measured itself; ``started`` is when it was called.

    The segment open at the call is closed there, so the longest hold can miss the
    drain's own work before its first model call; the sums are complete."""
    drained = result.get("semantic") or {}
    holds, transport = drained.get("lock_hold"), drained.get("transport")
    released = sum(transport.values()) if transport else 0.0
    if not holds or released <= 0:
        return                      # never released: the open segment just goes on
    _note_hold(result, deadline, started, released)
    record = _lock_record(result)
    record["hold_sum_s"] = round(record["hold_sum_s"] + holds["hold_sum_s"], 3)
    record["hold_max_s"] = round(max(record["hold_max_s"], holds["hold_max_s"]), 3)
    record["hold_count"] += holds["hold_count"]


def _note_snapshot_window(result, deadline, gate_state):
    """Add the finish snapshot's unlocked verification window, when its gate opened one."""
    if gate_state and deadline is not None and {"released_at", "verify_window_s", "reacquire_s"} <= gate_state.keys():
        _note_hold(result, deadline, gate_state["released_at"],
                   gate_state["verify_window_s"] + gate_state["reacquire_s"])
