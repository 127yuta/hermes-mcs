"""Allocate MCS's three physical local slots with realtime priority and JST night borrowing."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import stat
import time

import safe_io
from mcs_values import loads_dict
from stats_math import finite_number
from site_time import JST

wait_observer = ContextVar("slot_wait_observer", default=None)
SLOTS = (0, 1, 2)
POLL_S = 0.05
# A slot that stays busy after its request died (never confirmed idle)
# is skipped for COOL_S once it has done so STUCK_TRIP times running; an
# answered request clears it. One slot's failure must not cost every
# call that lands on it a full timeout and an attempt.
STUCK_TRIP = 2
COOL_S = 120.0
# How long an observer waits for an allocation in progress before it gives up.
OBSERVE_WAIT_S = 0.25


def night() -> bool:
    hour = datetime.now(JST).hour
    return hour >= 20 or hour < 8


def seconds_until_day() -> float:
    """Seconds left before 08:00 JST at night; 0 by day."""
    now = datetime.now(JST)
    if 8 <= now.hour < 20:
        return 0.0
    day = now.replace(hour=8, minute=0, second=0, microsecond=0)
    if now.hour >= 20:
        day += timedelta(days=1)
    return (day - now).total_seconds()


def _open(directory, name):
    fd = safe_io.open_lock_file(Path(directory) / name)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
            raise OSError("llm_slot_lock_untrusted")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _try(fd) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _available(directory):
    free = {}
    try:
        for slot in SLOTS:
            fd = _open(directory, f"llm_slot_{slot}.lock")
            try:
                if _try(fd):
                    free[slot] = fd
            finally:
                if slot not in free:
                    os.close(fd)
        return free
    except BaseException:
        for fd in free.values():
            os.close(fd)
        raise


def _health_path(directory, slot):
    return Path(directory) / f"llm_slot_{slot}.health"


def _health(path):
    try:
        state = loads_dict(path.read_text()) or {}
    except (OSError, UnicodeError):
        return 0, None
    streak = state.get("streak")
    if type(streak) is not int or not finite_number(streak) or streak < 0:
        return 0, None
    return streak, state.get("until")


def mark_stuck(directory, slot) -> None:
    """Count one request that died on *slot* without the slot coming idle."""
    path = _health_path(directory, slot)
    streak, _ = _health(path)
    streak += 1
    payload = json.dumps({"streak": streak, "until": time.time() + COOL_S})
    # shortcut: a lost concurrent update only delays the skip by one failure
    try:
        safe_io.atomic_write(str(path), lambda f: f.write(payload))
    except OSError:
        pass


def clear_stuck(directory, slot) -> None:
    """An answered request proves *slot* usable again."""
    try:
        _health_path(directory, slot).unlink()
    except OSError:
        pass


def _cooling(directory) -> set:
    """Slots currently skipped; unreadable or out-of-range state skips
    nothing. ``until`` beyond now+COOL_S (corruption or clock rollback)
    frees the slot rather than holding it past the documented bound."""
    now = time.time()
    out = set()
    for slot in SLOTS:
        streak, until = _health(_health_path(directory, slot))
        if streak >= STUCK_TRIP and finite_number(until) and now < until <= now + COOL_S:
            out.add(slot)
    return out


@contextmanager
def _observing(path, operation):
    """Try *operation* on an existing lock file without creating or writing it.

    Yields True when another holder blocks it. A missing file yields False;
    an untrusted one raises ``OSError``.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        yield False
        return
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise OSError("llm_slot_lock_untrusted")
        try:
            fcntl.flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            yield True
        else:
            yield False
    finally:
        os.close(fd)


def _held(path, operation) -> bool:
    with _observing(path, operation) as held:
        return held


def observe(directory) -> dict:
    """Read one lock directory for a caller that must not take capacity.

    Returns ``legacy_exclusive`` (an old worker owns the whole turn; the
    other values are then not read), ``occupied`` (held or cooling slots)
    and ``rt_waiting``. Reads follow ``turn``'s order under the allocation
    gate, so ``turn`` never mistakes a probe for a holder; without a gate
    file no slot or realtime lock is touched. Anything undecidable raises
    ``OSError``. ``rt_waiting`` is also true while an RT runs, because
    another one waiting behind it cannot be told apart.
    """
    root = Path(directory)
    # Current turns share this lock; only an old worker holds it exclusively.
    if _held(root / "llm_turn.lock", fcntl.LOCK_SH):
        return {"legacy_exclusive": True, "occupied": frozenset(), "rt_waiting": False}
    gate = root / "llm_schedule.lock"
    if not os.path.lexists(gate):
        # turn() creates the gate first, so other lock files without it mean
        # the directory cannot be read without racing an allocation.
        names = ("llm_realtime_active.lock", "llm_realtime.lock",
                 *(f"llm_slot_{slot}.lock" for slot in SLOTS))
        if any(os.path.lexists(root / name) for name in names):
            raise OSError("llm_slot_observation_inconsistent")
        return {"legacy_exclusive": False, "occupied": frozenset(_cooling(root)),
                "rt_waiting": False}
    deadline = time.monotonic() + OBSERVE_WAIT_S
    while True:
        with _observing(gate, fcntl.LOCK_EX) as allocating:
            if not allocating:
                occupied = {slot for slot in SLOTS
                            if _held(root / f"llm_slot_{slot}.lock", fcntl.LOCK_SH)}
                active = _held(root / "llm_realtime_active.lock", fcntl.LOCK_SH)
                intent = _held(root / "llm_realtime.lock", fcntl.LOCK_EX)
                # An active RT always owns a slot and its intent.
                if active and not (occupied and intent):
                    raise OSError("llm_slot_observation_inconsistent")
                break
        if time.monotonic() >= deadline:
            raise OSError("llm_slot_observation_contended")
        time.sleep(0.01)
    # Health files are read after the gate is released.
    return {"legacy_exclusive": False, "occupied": frozenset(occupied | _cooling(root)),
            "rt_waiting": intent}


@contextmanager
def turn(directory, *, realtime, preferred, deadline=None, min_s=0.0, held_slots=None,
         legacy_path=None, reserve_realtime=False):
    """Hold one physical slot until the existing transport finishes its turn.

    Waiting RT holds a shared intent lock. Under the short allocation lock,
    backlog yields the next free slot; an active RT leaves two slots available.
    This preserves the legacy transport's timeout handling. Completion-unknown
    protection, when enabled, remains owned by the admission broker.
    """
    observer = wait_observer.get()
    if observer is not None:
        started = time.monotonic()
    gate = _open(directory, "llm_schedule.lock")
    intent = active = legacy = slot_fd = None
    chosen = None
    try:
        intent = _open(directory, "llm_realtime.lock")
        active = _open(directory, "llm_realtime_active.lock")
        path = Path(legacy_path) if legacy_path else Path(directory) / "llm_turn.lock"
        legacy = _open(path.parent, path.name)
        if realtime:
            fcntl.flock(intent, fcntl.LOCK_SH)
        while deadline is None or time.monotonic() + min_s < deadline:
            try:
                # Drain an old worker's exclusive turn; new physical turns coexist.
                fcntl.flock(legacy, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                time.sleep(POLL_S)
                continue
            if _try(gate):
                free = {}
                try:
                    free = _available(directory)
                    # The broker takes a write lock. Only physical capacity is
                    # stable across that wait, not cooldowns or the time of day.
                    can_fit = len(free) > (1 if reserve_realtime else 0)
                    unavailable = {*(held_slots() if can_fit and held_slots is not None else ()),
                                   *_cooling(directory)}
                    rt_active = not _try(active)
                    rt_waiting = False
                    if not realtime:
                        rt_waiting = not _try(intent)
                        if not rt_waiting:
                            fcntl.flock(intent, fcntl.LOCK_UN)
                    allowed = SLOTS if realtime or (night() and not reserve_realtime) else (1, 2)
                    ready = not rt_active if realtime else not rt_waiting or rt_active
                    order = (0, 1, 2) if realtime else tuple(
                        dict.fromkeys((preferred, 1, 2, 0)))
                    # A night borrower may already hold slot zero. Leave another slot for arrivals.
                    if reserve_realtime and len(free.keys() - unavailable) <= 1:
                        ready = False
                    if ready:
                        chosen = next((slot for slot in order
                                       if slot in allowed and slot in free and slot not in unavailable), None)
                    if chosen is not None:
                        slot_fd = free.pop(chosen)
                finally:
                    if not realtime or chosen is None:
                        fcntl.flock(active, fcntl.LOCK_UN)
                    for unused in free.values():
                        os.close(unused)
                    fcntl.flock(gate, fcntl.LOCK_UN)
                if chosen is not None:
                    break
            time.sleep(POLL_S if deadline is None else min(
                POLL_S, max(0.0, deadline - time.monotonic())))
        if observer is not None:
            observer(time.monotonic() - started)
        if chosen is None:
            yield None
            return
        # Recheck after allocation; an expired caller never sends.
        yield chosen if deadline is None or time.monotonic() + min_s < deadline else None
    finally:
        # Drop active RT before freeing its slot. Waiting RT intent remains
        # held, so BG cannot mistake the newly free slot for an active RT's spare.
        if active is not None:
            os.close(active)
        if slot_fd is not None:
            os.close(slot_fd)
        if legacy is not None:
            os.close(legacy)
        if intent is not None:
            os.close(intent)
        os.close(gate)
