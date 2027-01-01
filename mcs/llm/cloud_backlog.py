"""Run bounded cloud-only backlog workers under the existing resident lifecycle."""
from __future__ import annotations

from contextlib import contextmanager, closing
import fcntl
import json
import os
from pathlib import Path
import random
import sqlite3
import sys
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import _mcs_path  # noqa: F401

import cloud_backlog_pool
from cloud_backlog_codes import (
    _DEFER_REASONS, _FALLBACK_CODES, _PASS_MS_LIMIT, _REFILL_STOP_CODES, _WAIT_CODES, _context_empty_scan_delay,
    _context_pass_observation, _exception_observation, _pass_timing_observation)
from cloud_backlog_locks import _lock, _open_lock_file
import cloud_send_admission

_parent = None


def _event(event, **values):
    print(json.dumps({"event": event, "pid": os.getpid(), "ts": time.time(), **values}), flush=True)


@contextmanager
def _phase_progress(phase):
    started = time.monotonic()
    stopped = threading.Event()

    def report():
        while not stopped.wait(60):
            try:
                _event("cloud_backlog_progress", phase=phase,
                       elapsed_s=round(time.monotonic() - started, 3))
            except OSError:
                return

    _event("cloud_backlog_phase", phase=phase)
    reporter = threading.Thread(target=report, daemon=True)
    reporter.start()
    try:
        yield
    finally:
        stopped.set()
        reporter.join(timeout=0.1)


def owner_alive():
    return _parent is None or os.getppid() == _parent


# Patient-context worker roles. Every context child holds ROLE_CLOUD, and every local lane
# serving patient context holds ROLE_LOCAL. Only the recorder holds the additional status role.
# A worker never probes a role it holds: flock would see itself.
ROLE_CLOUD = "context_workers.lock"
ROLE_LOCAL = "context_local_workers.lock"
_ROLE_PROBE_TRIES = 100   # 5 ms apart: about half a second


def status_worker_role():
    """Lock leaf for the child counting work states, independent of inference settings."""
    return "context_status_worker.lock"


def _check_role(name):
    if name not in (ROLE_CLOUD, ROLE_LOCAL, status_worker_role()):
        raise ValueError("context_role_invalid")


@contextmanager
def _role_probe(directory, name):
    """Serialise holders and probers of one role, so that two probers never see each other.

    Each holds the mutex for microseconds; one that is not free within the tries is unavailable."""
    fd = _open_lock_file(directory / (name + ".probe"))
    try:
        for attempt in range(_ROLE_PROBE_TRIES):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if attempt == _ROLE_PROBE_TRIES - 1:
                    raise
                time.sleep(0.005)
        yield
    finally:
        os.close(fd)


def _role_directory(root):
    directory = Path(root) / "data" / "cloud_locks"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def hold_role(root, name):
    """Announce this process in one role; the fd holds it until closed. None when not held now,
    which the caller retries on its next pass."""
    _check_role(name)
    try:
        directory = _role_directory(root)
        with _role_probe(directory, name):
            fd = _open_lock_file(directory / name)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BaseException:
                os.close(fd)
                raise
            return fd
    except (OSError, ValueError):
        return None


def role_alive(root, name):
    """True while any process holds the role, False when none does, None when unobservable.

    Never call it for a role this process holds itself."""
    _check_role(name)
    try:
        directory = _role_directory(root)
        with _role_probe(directory, name):
            fd = _open_lock_file(directory / name)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            finally:
                os.close(fd)   # closing also drops the probe's own exclusive lock
            return False
    except (OSError, ValueError):
        return None


@contextmanager
def request_slot(root, capacity):
    """Bound in-flight cloud units across every process and release crashed owners."""
    if type(capacity) is not int or not 1 <= capacity <= 32:
        raise ValueError("cloud_capacity_invalid")
    directory = Path(root) / "data" / "cloud_locks"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    admission = _lock(directory / "admission.lock")
    until = time.monotonic() + 0.1
    while admission is None and time.monotonic() < until:
        time.sleep(0.005)
        admission = _lock(directory / "admission.lock")
    free, slot = [], None
    try:
        if admission is not None:
            for index in range(32):
                fd = _lock(directory / f"{index}.lock")
                if fd is not None:
                    free.append(fd)
            if 32 - len(free) < capacity:
                slot = free.pop(0)
    finally:
        for fd in free:
            os.close(fd)
        if admission is not None:
            os.close(admission)
    try:
        yield slot is not None
    finally:
        if slot is not None:
            os.close(slot)


def _defer(waiting, code):
    """Wait one fixed interval; a persistent hold emits a heartbeat, not one event per retry."""
    if code != waiting["code"] or time.monotonic() - waiting["at"] >= 60:
        waiting.update(code=code, at=time.monotonic())
        _event("cloud_backlog_deferred", reason=code)
    time.sleep(10)


def _note_provider(seen, settings):
    """One fixed event when the selected provider changes between this worker's reads."""
    provider = settings.get("provider")
    if seen["provider"] is not None and provider != seen["provider"]:
        _event("cloud_provider_changed", previous=seen["provider"], provider=provider)
    seen["provider"] = provider


# Each semantic lock try polls at the shared RUN_LOCK_POLL_S for this long
# (three tries before yielding to the extract turn). Patient-context scans
# win the same lock because they wait in one continuous window of up to 60s;
# the cloud semantic turn gets a comparable contiguous window instead of
# three short ones separated by minute-long extract work, during which every
# released gap is taken by other contenders.
_SEMANTIC_LOCK_TRY_S = 30.0
# A pass that saved nothing waits before the next one, doubling from the first
# wait up to the cap (the resident lane's idle cap), so an idle or all-deferred
# worker stops re-running selection every few seconds; any saved work or carried
# result resets it. The worker holds no lock while it waits. Passes that find
# only rows already waiting out a send stop wait longer (_idle_step).
_IDLE_FIRST_S = 2.0
_IDLE_MAX_S = 30.0


def _only_held_left(result):
    """Whether a completed selection found nothing to serve but rows this lane holds for a
    send stop that waiting does not lift. A refused row alone proves nothing about the rest."""
    return (result.get("selected") == 0 and bool(result.get("cloud_held"))
            and not any(result.get(key) for key in
                        ("done", "failed", "deferred", "cloud_selection_incomplete")))


def _idle_step(idle_s, result, held_elsewhere=False):
    """This wait after a pass that saved nothing, and the next one.

    Only a pass left with nothing but held rows raises the cap to five minutes. One that
    deferred a row returns to the ordinary cap. One that found no work keeps its wait only
    when the pass completed just before it was the other turn's and was left with held rows
    (``held_elsewhere``): the two turns share this wait. With no held row on either turn, or
    once the other turn no longer runs, it returns to the ordinary cap."""
    if _only_held_left(result):
        cap = 300.0
    elif (result.get("deferred") or result.get("failed") or result.get("cloud_selection_incomplete")
          or not held_elsewhere):
        cap = _IDLE_MAX_S
    else:
        cap = max(_IDLE_MAX_S, idle_s)
    wait = min(idle_s, cap)
    return wait, min(cap, wait * 2)


def _known_counts(counts, allowed):
    """Positive integer counts of the fixed codes only; other keys and values are dropped."""
    return {key: count for key, count in counts.items()
            if key in allowed and type(count) is int and count > 0}


def _backlog_pass_observation(result, *, extract, exit_settle):
    """The bounded fields of one cloud_backlog_pass record after its fixed head.

    Only counts, fixed codes and measured seconds pass; ``exit_settle`` False marks a
    single pass whose ``done`` is reported as saved (``updated``)."""
    record = _pass_timing_observation(result)
    if not exit_settle:
        done = result.get("done")
        record["done"] = done if type(done) is int and done >= 0 else 0
        record["updated"] = True
    record.update({key: result[key] for key in
        ("selected", "deferred", "context_blocked", "skipped", "lock_lost", "slow_deferred",
         "failed", "held_prior", "carried")
        if type(result.get(key)) is int and result[key] >= 0})
    reasons = result.get("defer_reasons")
    total = record.get("deferred")
    if type(total) is int and total > 0:
        reasons = _known_counts(reasons, _DEFER_REASONS) if isinstance(reasons, dict) else {}
        if sum(reasons.values()) != total:
            reasons = {"unclassified": total}
        record["defer_reasons"] = reasons
    codes = result.get("fallback_codes")
    codes = _known_counts(codes, _FALLBACK_CODES) if isinstance(codes, dict) else {}
    if codes:
        record["fallback_codes"] = codes
    # the pool admitted this pass; these are the send check's own reasons for refusing it
    stops = result.get("send_stops")
    stops = _known_counts(stops, cloud_send_admission.pre_send_verdicts()) if isinstance(stops, dict) else {}
    if stops:
        record["send_stops"] = stops
    for key in ("stops_held", "cloud_held"):
        if type(result.get(key)) is int and result[key] > 0:
            record[key] = result[key]
    refilled = result.get("refilled")
    if type(refilled) is int and 0 <= refilled <= 64:   # the extract pass's finite lookahead
        record["refilled"] = refilled
    if result.get("refill_stopped") is True:
        # a failed replacement preparation stopped refilling: never silent
        code = result.get("refill_stop_error")
        record["refill_stopped"] = True
        record["refill_stop_error"] = (code if type(code) is str and code in _REFILL_STOP_CODES
                                        else "unclassified")
    if type(result.get("disk_low")) is bool:
        record["disk_low"] = result["disk_low"]
    calls = result.get("llm_calls")
    if isinstance(calls, dict):
        # a pass that only replayed saved chunks before its refusal reports no call count
        counts = {key: calls[key] for key in ("calls", "checkpoint_reuses")
                  if type(calls.get(key)) is int and calls[key] >= 0}
        if counts:
            record["llm_calls"] = counts
    if result.get("cloud_selection_incomplete") is True:
        record["cloud_selection_incomplete"] = True
        record["reason"] = {
            "deadline": "cloud_selection_deadline",
            "active_transaction": "cloud_selection_active_transaction",
            "reader_unavailable": "cloud_selection_reader_unavailable",
            "reader_changed": "cloud_selection_reader_changed",
            "reader_close_failed": "cloud_selection_reader_close_failed",
            "memory": "cloud_selection_memory",
            "selection_busy": "cloud_selection_busy",
            "run_lock_lost": "cloud_selection_run_lock_lost",
        }.get(result.get("cloud_selection_reason"), "cloud_selection_incomplete")
    elif not extract and result.get("budget_exhausted") is True:
        record["reason"] = "jev_backlog_budget_reserved"
        record["jev_effect"] = "skipped_if_eligible"
    return record


def worker(parent, *, index=None, context_only=False):
    """Alternate guarded cloud extraction and semantic jobs with an independent ledger."""
    global _parent
    _parent = parent
    import cloud_inference
    import cloud_history_scope
    import extract_llm
    import patient_context_refresh
    import semantic_drain
    import semantic_runtime
    import writer_lock
    from writer_lock import acquire_run_lock
    from ledger import Ledger
    from mcs_util import DB, CONF_PATH, HOME, ProviderSettingsUnreadable, load_config, payload_hash
    initial = writer_lock.updater_state()
    semantic_first = False
    ocr_turn = True
    digests = extract_llm._LOADED_SOURCE_DIGESTS
    _event("cloud_worker_started", parent=parent,
           source_digest=payload_hash(digests), source_count=len(digests))
    while os.getppid() == parent and writer_lock.updater_state() == initial and not initial[0]:
        if not extract_llm._context_memory_available():
            return
        startup_lock = acquire_run_lock()
        if startup_lock is not None:
            break
        time.sleep(1)
    else:
        return
    try:
        if writer_lock.updater_state() != initial or not owner_alive():
            return
        ledger = Ledger(DB)
    finally:
        os.close(startup_lock)
    with closing(ledger):
        if context_only:
            _context_worker(ledger, initial, index)
            return
        carry = []
        allow_exit_settle = True
        waiting = {"code": None, "at": 0.0}
        provider_seen = {"provider": None}
        carry_failures = 0
        semantic_lock_failures = 0
        idle_s = _IDLE_FIRST_S
        idle_until = 0.0
        idle_policy = None
        last_held_route = None  # last completed selection, only if it saw held work alone
        capacity_checked = float("-inf")

        def wait(code):
            _defer(waiting, code)

        def policy(row, config, resolved):
            # Timing only. The real selectors still verify control, receipts and admission.
            try:
                return routes, payload_hash((tuple(row) if row else None, resolved, config.get("semantic")))
            except (TypeError, ValueError, RecursionError):
                return None

        def observe_selection(row, config, resolved):
            nonlocal selected_policy
            selected_policy = policy(row, config, resolved)

        def settle_carry(trigger):
            deadline = time.monotonic() + 3.0
            held = len(carry)
            settled = extract_llm._settle_carry(
                ledger, carry, final=False, fence=initial,
                lock_context=extract_llm._write_lock(True, wait_s=1, deadline=deadline),
                preserve_on_fence_loss=True, deadline=deadline, report=False)[0]
            if any(type(settled.get(key)) is int and settled[key] > 0 for key in ("done", "held_prior", "deferred")):
                # A pass's `done` counts only what that run_pending call saved; work carried
                # out of it is saved (done) or released (deferred) here, so it is reported here.
                reasons = _known_counts(settled.get("defer_reasons") or {}, _DEFER_REASONS)
                _event("cloud_carry_settled", carried=held, kept=len(carry), done=settled["done"],
                       done_unit="messages", held_prior=settled["held_prior"],
                       deferred=settled["deferred"], defer_reasons=reasons, trigger=trigger)

        try:
            while os.getppid() == parent and writer_lock.updater_state() == initial and not initial[0]:
                if carry:
                    try:
                        settle_carry("loop")
                    except writer_lock.RunLockLost:
                        return
                    except Exception as error:
                        carry_failures += 1
                        # Jitter keeps sibling workers' settle retries from
                        # landing on the same contended second (thundering herd).
                        delay = min(60, 2 ** min(carry_failures, 6) * random.uniform(0.5, 1.5))
                        _event("cloud_carry_settle_error", **_exception_observation(error),
                               retry_s=delay, failures=carry_failures)
                        time.sleep(delay)
                        continue
                    carry_failures = 0
                    if writer_lock.updater_state() != initial or not extract_llm._writer_current(full=True):
                        return
                    if carry:
                        if not extract_llm._context_memory_available():
                            return
                        time.sleep(2)
                        continue
                if not extract_llm._context_memory_available():
                    return
                try:
                    cfg = load_config()
                except ProviderSettingsUnreadable:
                    wait("provider_settings_unreadable")
                    continue
                settings = cloud_inference.resolve_cloud_settings(cfg)
                _note_provider(provider_seen, settings)
                routes = cloud_backlog_pool.backlog_routes(cfg, settings, worker=True, root=HOME)
                if last_held_route not in routes:
                    last_held_route = None
                if index is not None:
                    reason = ("cloud_mode_off" if settings["mode"] != "on"
                              else "cloud_route_closed" if not routes
                              else "capacity_reduced" if index >= settings["max_concurrency"] else None)
                    if reason is None and time.monotonic() - capacity_checked >= 60:
                        capacity_checked = time.monotonic()
                        # Patient context comes first in the shared target: workers started
                        # while it was off give back the places its share now takes.
                        reserved = (cloud_backlog_pool.context_workers(settings["max_concurrency"], True)
                                    if patient_context_refresh.options(cfg)["enabled"] else 0)
                        if cloud_backlog_pool.capacity_reduced(index, settings["max_concurrency"], reserved):
                            reason = "capacity_reduced"
                        elif not cloud_backlog_pool.backlog_admits(HOME, cfg, settings, ledger):
                            # The pool would not start this worker now (a spend hold, no key or
                            # profile): its paid carry is settled above, so it gives its place in
                            # the shared target back, and the pool starts it again once it admits.
                            reason = "cloud_blocked"
                    if reason is not None:
                        _event("cloud_worker_retired", reason=reason)
                        return
                if settings["mode"] != "on":
                    wait("cloud_mode_off")
                    continue
                if not routes:
                    wait("cloud_route_closed")
                    continue
                if idle_policy is not None and time.monotonic() < idle_until:
                    # An expired wait goes straight to admission. Only the selector reads
                    # history then, and its own observation is compared below.
                    try:
                        current = policy(cloud_history_scope.selection_row(ledger.db), cfg, settings)
                    except sqlite3.Error:
                        current = None
                    if current != idle_policy:
                        idle_policy = last_held_route = None
                        idle_s = _IDLE_MAX_S
                    else:
                        remaining = idle_until - time.monotonic()
                        if remaining > 0:
                            time.sleep(min(_IDLE_MAX_S, remaining))
                    continue  # repeat the parent and update guards after a potentially slow read
                route, resume_ids, blocked = cloud_backlog_pool.backlog_turn(
                    HOME, cfg, settings, ledger, routes, semantic_first=semantic_first)
                if blocked:
                    if blocked.startswith("config:") or blocked == "cloud_profile_unavailable":
                        wait("cloud_profile_unavailable")
                    else:
                        wait(blocked if blocked in _WAIT_CODES else "cloud_blocked")
                    continue
                extract = route == "reextract"
                phase = "extract" if extract else "semantic"
                # Include the last short pass (16 s) so its hold can cross to the other route.
                selected_policy = None
                ledger._observe_backlog_scope = observe_selection if idle_s * 2 > _IDLE_MAX_S else None
                started = time.monotonic()
                try:
                    if extract:
                        semantic_lock_failures = 0
                        waiting["code"] = None
                        with _phase_progress("extract"):
                            result = None
                            try_ocr, ocr_turn = ocr_turn, not ocr_turn
                            # Attachment pages never reopen for a new send; this pass only
                            # revisits units a prior reservation still owns, so their paid
                            # answers reach recovery instead of being stranded.
                            if (try_ocr and resume_ids is None and not carry
                                    and isinstance(cfg.get('attachment_ocr'), dict)
                                    and cfg['attachment_ocr'].get('enabled') is True):
                                import attachment_inference
                                ocr = attachment_inference.run_pending(ledger, cfg, stage='cloud',
                                    deadline=time.monotonic() + 120, limit=1)
                                if ocr['done'] or ocr['deferred']:
                                    result = {**ocr, 'attachment_pages': True}
                            if result is None:
                                admitted = extract_llm.cloud_backlog_admissions(ledger, cfg)
                                if resume_ids is not None:
                                    admitted = resume_ids if admitted is None else admitted & resume_ids
                                result = extract_llm.run_pending(ledger, limit=1, budget_s=900,
                                    per_write_lock=True, workers=1, background=True,
                                    cloud_only=True, prioritize_patients=True,
                                    admitted_ids=admitted, carry=carry)
                        carry = result.get("carry", carry)
                        if result.get("updated"):
                            allow_exit_settle = False
                    else:
                        # Without a job to run, the turn passes on and never queues for the run lock.
                        result = semantic_drain.idle_cloud_pass(ledger, cfg)
                        if result is not None:
                            semantic_lock_failures = 0
                            waiting["code"] = None
                        else:
                            # The deadline bounds the elapsed time. The fence walks the source
                            # tree, so it keeps poll_run_lock's default cadence: it only ends a
                            # wait early, and the checks after the lock is won stay authoritative.
                            lock, _ = writer_lock.poll_run_lock(
                                _SEMANTIC_LOCK_TRY_S, clock=time,
                                deadline=time.monotonic() + _SEMANTIC_LOCK_TRY_S,
                                fence=lambda: os.getppid() == parent and writer_lock.updater_state() == initial)
                            if lock is None:
                                # Give a brief lock contention time to clear, but
                                # do not indefinitely starve the extract turn.
                                if (waiting["code"] != "writer_lock_busy"
                                        or time.monotonic() - waiting["at"] >= 60):
                                    waiting.update(code="writer_lock_busy", at=time.monotonic())
                                    _event("cloud_backlog_deferred", reason="writer_lock_busy", phase="semantic")
                                semantic_lock_failures += 1
                                time.sleep(1)
                                if semantic_lock_failures >= 3:
                                    semantic_lock_failures = 0
                                    semantic_first = False
                                    # A job may wait behind the lock: held rows of the extract turn
                                    # must not keep the long wait meanwhile.
                                    idle_s = min(idle_s, _IDLE_MAX_S)
                                    _event("cloud_backlog_deferred", reason="writer_lock_yield", phase="semantic")
                                continue
                            semantic_lock_failures = 0
                            waiting["code"] = None
                            try:
                                # The loop guards ran before the lock wait: a
                                # parent exit or update generation change in that
                                # window must not enter run_due holding the run
                                # lock.
                                if (os.getppid() != parent
                                        or writer_lock.updater_state() != initial
                                        or initial[0]):
                                    return
                                scfg = semantic_drain.runtime_config(cfg)[0]
                                with _phase_progress("semantic"):
                                    result = semantic_drain.run_due(ledger, cfg, {"errors": []},
                                        time.monotonic() + scfg["job_budget_seconds"] + 30,
                                        max_jobs=1, cfg_path=CONF_PATH, run_lock_fd=lock,
                                        lane="backlog", cloud_only=True)
                            finally:
                                os.close(lock)
                    record = {"event": "cloud_backlog_pass", "pid": os.getpid(),
                        "phase": phase, "done": result.get("done", 0),
                        "done_unit": ("pages" if result.get('attachment_pages')
                                      else "messages" if extract else "jobs"),
                        "completion_basis": "saved_work_units_not_patient_clinical_or_delivery_completion",
                        "elapsed_s": round(time.monotonic() - started, 3), "ts": time.time()}
                    record.update(_backlog_pass_observation(
                        result, extract=extract, exit_settle=allow_exit_settle))
                    print(json.dumps(record), flush=True)
                    if not allow_exit_settle:
                        return
                    # Admission and lock contention can skip turns. Only the last completed
                    # selection on the other active route can carry its longer wait forward.
                    if idle_s > _IDLE_MAX_S and (idle_policy is None or selected_policy != idle_policy):
                        idle_s = _IDLE_MAX_S
                        last_held_route = None
                    idle_policy = None
                    held_elsewhere = last_held_route is not None and last_held_route != route
                    last_held_route = route if _only_held_left(result) else None
                    if result.get("done"):
                        idle_s = _IDLE_FIRST_S
                    elif carry:
                        # a finished result waits for its save: the loop head retries it soon
                        idle_s = _IDLE_FIRST_S
                        time.sleep(idle_s)
                    else:
                        pause, idle_s = _idle_step(idle_s, result, held_elsewhere)
                        if idle_s > _IDLE_MAX_S:
                            if selected_policy is None:
                                idle_s = _IDLE_MAX_S
                                last_held_route = None
                            else:
                                idle_policy = selected_policy
                                idle_until = time.monotonic() + pause
                        time.sleep(min(_IDLE_MAX_S, pause))
                except writer_lock.RunLockLost:
                    return
                except semantic_runtime.RuntimeGuardError:
                    idle_s = min(idle_s, _IDLE_MAX_S)   # what is left was not observed
                    time.sleep(2)
                except Exception as error:
                    _event("cloud_backlog_error", **_exception_observation(error), phase=phase)
                    if not allow_exit_settle:
                        return
                    idle_s = min(idle_s, _IDLE_MAX_S)
                    time.sleep(10)
                semantic_first = extract
        finally:
            if (carry and allow_exit_settle and owner_alive()
                    and writer_lock.updater_state() == initial
                    and extract_llm._writer_current(full=True)):
                try:
                    settle_carry("exit")
                except Exception as error:
                    _event("cloud_carry_settle_error", **_exception_observation(error))


def _context_worker(ledger, initial, index):
    import cloud_inference
    import extract_llm_resident
    import local_llm
    import patient_context_refresh
    import writer_lock
    from mcs_util import HOME, ProviderSettingsUnreadable, load_config

    capacity_checked = float("-inf")
    waiting = {"code": None, "at": 0.0}
    provider_seen = {"provider": None}
    empty_streak = 0
    last_cfg_sig = None
    role = None   # this child's ROLE_CLOUD hold; local lanes see the cloud lane served through it
    records_status = index in (None, 0)
    status_role = None

    def release_status():
        nonlocal status_role
        if status_role is not None:
            fd, status_role = status_role, None
            os.close(fd)

    def _check_continue():
        """Shared guard for loop head and sleep slices: returns (continue, cfg_sig, unreadable)."""
        nonlocal capacity_checked
        if not (owner_alive() and writer_lock.updater_state() == initial and not initial[0]):
            return False, None, False
        try:
            cfg = load_config()
        except ProviderSettingsUnreadable:
            release_status()
            _defer(waiting, "provider_settings_unreadable")
            return True, None, True
        waiting["code"] = None
        settings = cloud_inference.resolve_cloud_settings(cfg)
        _note_provider(provider_seen, settings)
        # Patient context switched off frees this child's place in the shared target.
        if (settings["mode"] != "on" or index is not None and index >= settings["max_concurrency"]
                or not patient_context_refresh.options(cfg)["enabled"]
                or not extract_llm_resident._context_memory_available()):
            return False, None, False
        if index is not None and time.monotonic() - capacity_checked >= 60:
            capacity_checked = time.monotonic()
            # Past the share a stored-message window that opened after this child started
            # leaves it (checked only for a child it can retire).
            limit = settings["max_concurrency"]
            if (cloud_backlog_pool.capacity_reduced(index, limit)
                    or index >= cloud_backlog_pool.context_workers(limit, True)
                    and cloud_backlog_pool._backlog_open(HOME, cfg, settings, ledger)):
                _event("cloud_worker_retired", reason="capacity_reduced")
                return False, None, False
        sig = (settings["mode"], settings["max_concurrency"], settings.get("provider"),
               bool(patient_context_refresh.options(cfg)["enabled"]))
        return True, sig, False

    def _sleep_checked(seconds, cfg_sig):
        """Sleep in <=10s slices while re-checking exit, memory, capacity and config changes."""
        until = time.monotonic() + max(0.0, float(seconds))
        while True:
            remaining = until - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(10.0, remaining))
            if until - time.monotonic() <= 0:
                return True
            keep, new_sig, unreadable = _check_continue()
            if not keep:
                return False
            if not unreadable and cfg_sig is not None and new_sig != cfg_sig:
                return True

    try:
        with local_llm.scheduling_scope(os.path.join(HOME, "data")):
            while True:
                keep, cfg_sig, unreadable = _check_continue()
                if not keep:
                    return
                if unreadable:
                    continue
                if last_cfg_sig is not None and cfg_sig != last_cfg_sig:
                    empty_streak = 0
                last_cfg_sig = cfg_sig
                if role is None:
                    # A hold that failed is retried on every pass, so a live child never stays hidden.
                    role = hold_role(HOME, ROLE_CLOUD)
                # Advertise before the first slice, then only between slices of a live count.
                if (records_status and role is not None and status_role is None
                        and patient_context_refresh.status_count_ready(ledger)):
                    status_role = hold_role(HOME, status_worker_role())
                pass_started = time.monotonic()
                with writer_lock.capture_writer_refusal() as diagnostic:
                    result = extract_llm_resident._background_context_refresh(
                        ledger, initial, cloud_worker=True,
                        record_status_enabled=records_status)
                if status_role is not None and (result.get("status") == "error"
                                                or not patient_context_refresh.status_count_active(ledger)):
                    release_status()
                pass_s = max(0.0, time.monotonic() - pass_started)
                record = _context_pass_observation(result)
                # The whole pass as this child saw it, the time outside the unit included.
                record["pass_ms"] = min(_PASS_MS_LIMIT, int(pass_s * 1000))
                if diagnostic["writer_reason"] != "writer_refusal_unclassified":
                    record.update(writer_reason=diagnostic["writer_reason"], writer_stage=diagnostic["writer_stage"])
                _event("patient_context_pass", **record)
                if result.get("run_lock_lost") == "updated":
                    return
                delay, empty_streak = _context_empty_scan_delay(
                    result, pass_s,
                    has_completed=getattr(ledger, "__dict__", {}).get("_patient_context_completed") is not None,
                    consecutive_empty=empty_streak)
                if not _sleep_checked(delay, cfg_sig):
                    return
    finally:
        try:
            release_status()
        finally:
            if role is not None:
                os.close(role)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=int, required=True)
    parser.add_argument("--index", type=int, choices=range(32))
    parser.add_argument("--context-only", action="store_true")
    args = parser.parse_args()
    if args.parent != os.getppid():
        return 2
    worker(args.parent, index=args.index, context_only=args.context_only)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
