"""Synthetic physical-slot scheduling, with no model or network access."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
import fcntl
import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

import llm_admission
import llm_slot_schedule as schedule
import local_llm


def turn(root, *, realtime=False, preferred=1, seconds=0.5, **kwargs):
    return schedule.turn(root, realtime=realtime, preferred=preferred,
                         deadline=time.monotonic() + seconds, **kwargs)


@pytest.mark.parametrize("utc_hour,utc_minute,expected", [
    (22, 59, True), (23, 0, False), (10, 59, False), (11, 0, True),
])
def test_schedule_uses_jst_boundaries(monkeypatch, utc_hour, utc_minute, expected):
    instant = datetime(2026, 11, 7, utc_hour, utc_minute, tzinfo=timezone.utc)

    class Clock:
        @staticmethod
        def now(zone):
            return instant.astimezone(zone)

    monkeypatch.setattr(schedule, "datetime", Clock)
    assert schedule.night() is expected


@pytest.mark.parametrize("jst,expected", [
    ("07:59:30", 30), ("12:00:00", 0), ("08:00:00", 0), ("19:59:59", 0),
    ("20:00:00", 43200), ("23:30:00", 30600), ("00:00:00", 28800),
])
def test_seconds_until_day(monkeypatch, jst, expected):
    instant = datetime.fromisoformat(f"2026-11-07T{jst}+09:00")

    class Clock:
        @staticmethod
        def now(zone):
            return instant.astimezone(zone)

    monkeypatch.setattr(schedule, "datetime", Clock)
    assert schedule.seconds_until_day() == expected


def test_day_has_two_background_slots_and_active_rt_allows_both(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: False)
    with turn(tmp_path) as bg1, turn(tmp_path) as bg2:
        assert {bg1, bg2} == {1, 2}
        with turn(tmp_path, seconds=0.02) as blocked:
            assert blocked is None
        with turn(tmp_path, realtime=True) as rt:
            assert rt == 0
    # An active RT must not globally exclude BACKLOG.
    with turn(tmp_path, realtime=True) as rt, turn(tmp_path) as bg1, turn(tmp_path) as bg2:
        assert {rt, bg1, bg2} == {0, 1, 2}


@pytest.mark.parametrize("night,reserve,occupied", [
    (False, False, (0, 1, 2)), (True, False, (0, 1, 2)), (True, True, (0, 1)),
])
def test_full_slots_skip_broker_then_recheck_when_capacity_returns(
        tmp_path, monkeypatch, night, reserve, occupied):
    monkeypatch.setattr(schedule, "night", lambda: night)
    events = []
    clock = [1000.0]
    with ExitStack() as holders:
        for slot in occupied:
            assert holders.enter_context(turn(tmp_path, realtime=slot == 0, preferred=slot)) == slot

        def release(seconds):
            events.append("wait")
            clock[0] += seconds
            holders.close()

        def held():
            events.append("broker")
            return {1}  # An unconfirmed request still holds the preferred slot.

        monkeypatch.setattr(schedule, "time", SimpleNamespace(
            monotonic=lambda: clock[0], sleep=release, time=lambda: 1000.0))
        with schedule.turn(tmp_path, realtime=False, preferred=1, reserve_realtime=reserve,
                           held_slots=held, deadline=1001.0) as selected:
            assert selected == 2
            assert events == ["wait", "broker"]


@pytest.mark.parametrize("change,expected", [("cooldown", 2), ("nightfall", 0), ("restored_clock", None), ("rollback", 2)])
def test_broker_wait_rechecks_time_dependent_slots(tmp_path, monkeypatch, change, expected):
    clock = [1000.0]

    def advance(seconds):
        clock[0] += seconds

    monkeypatch.setattr(schedule, "time", SimpleNamespace(
        time=lambda: 2000 - clock[0] if change == "rollback" else clock[0],
        monotonic=lambda: clock[0], sleep=advance))
    monkeypatch.setattr(schedule, "night", lambda: change == "nightfall" and clock[0] >= 1000.01)
    if change != "nightfall":
        until = 1000.01 + (schedule.COOL_S if change == "restored_clock" else 0)
        if change == "rollback":
            until = 1000 + schedule.COOL_S
        monkeypatch.setattr(schedule, "_health", lambda path: (schedule.STUCK_TRIP, until))

    def held():
        advance(0.020)
        return {1, 2} if change == "nightfall" else {1}

    with ExitStack() as locks:
        if change == "nightfall":
            for slot in (1, 2):
                locks.enter_context(schedule.turn(tmp_path, realtime=False, preferred=slot, deadline=1000.021))
        with schedule.turn(tmp_path, realtime=False, preferred=1, held_slots=held, deadline=1000.021) as chosen:
            assert chosen == expected


@pytest.mark.parametrize("evening", [True, False])
def test_day_boundary_during_realtime_lock_check(tmp_path, monkeypatch, evening):
    clock = [1000.0]
    broker_checked = False
    real_try = schedule._try

    def held():
        nonlocal broker_checked
        broker_checked = True
        return {1, 2}

    def try_lock(fd):
        if broker_checked:
            clock[0] = max(clock[0], 1000.020)
        return real_try(fd)

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(schedule, "_try", try_lock)
    monkeypatch.setattr(schedule, "night", lambda: (clock[0] >= 1000.01) == evening)
    monkeypatch.setattr(schedule, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=sleep, time=lambda: 1000.0))
    with schedule.turn(tmp_path, realtime=False, preferred=0, held_slots=held, deadline=1000.021) as chosen:
        assert chosen == (0 if evening else None)


def test_broker_wait_cannot_borrow_slot_zero_after_daybreak(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: True)
    clock = [1000.0]

    def held():
        monkeypatch.setattr(schedule, "night", lambda: False)
        return {1, 2}

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(schedule, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=sleep, time=lambda: 1000.0))
    with schedule.turn(tmp_path, realtime=False, preferred=0, held_slots=held, deadline=1001.0) as slot:
        assert slot is None


def test_night_borrows_three_slots_and_waiting_rt_gets_next_free(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: True)
    rt_started, release_rt, bg_started = threading.Event(), threading.Event(), threading.Event()
    entered = []
    original_open = schedule._open
    intent_opened = threading.Event()

    def opened(directory, name):
        fd = original_open(directory, name)
        if name == "llm_realtime_active.lock" and threading.current_thread().name.startswith("rt"):
            intent_opened.set()
        return fd

    monkeypatch.setattr(schedule, "_open", opened)

    def realtime():
        with turn(tmp_path, realtime=True, seconds=3) as slot:
            entered.append(("rt", slot))
            rt_started.set()
            assert release_rt.wait(3)

    def background():
        with turn(tmp_path, seconds=3) as slot:
            entered.append(("bg", slot))
            bg_started.set()

    holders = [turn(tmp_path, preferred=slot) for slot in (0, 1, 2)]
    assert [holder.__enter__() for holder in holders] == [0, 1, 2]
    rt = threading.Thread(target=realtime, name="rt-intent")
    bg = threading.Thread(target=background)
    try:
        rt.start()
        assert intent_opened.wait(1)
        # Observe the actual shared intent lock before releasing a physical slot.
        with os.fdopen(original_open(tmp_path, "llm_realtime.lock"), "w") as probe:
            until = time.monotonic() + 1
            while schedule._try(probe.fileno()):
                fcntl.flock(probe.fileno(), fcntl.LOCK_UN)
                assert time.monotonic() < until
                time.sleep(0.005)
        bg.start()
        holders[1].__exit__(None, None, None)
        holders[1] = None
        assert rt_started.wait(1) and entered == [("rt", 1)]
        # While RT is active another completed BG slot can be refilled.
        holders[2].__exit__(None, None, None)
        holders[2] = None
        assert bg_started.wait(1) and entered == [("rt", 1), ("bg", 2)]
    finally:
        release_rt.set()
        for holder in holders:
            if holder is not None:
                holder.__exit__(None, None, None)
        rt.join(4)
        if bg.ident is not None:
            bg.join(4)
    assert not rt.is_alive() and not bg.is_alive()


def test_rt_cleanup_keeps_next_free_slot_for_waiting_realtime(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: True)
    with turn(tmp_path, preferred=1) as bg1, turn(tmp_path, preferred=2) as bg2:
        assert {bg1, bg2} == {1, 2}
        physical = []
        original_open, original_close = schedule._open, os.close

        def opened(directory, name):
            fd = original_open(directory, name)
            if name == "llm_slot_0.lock":
                physical.append(fd)
            return fd

        with monkeypatch.context() as capture:
            capture.setattr(schedule, "_open", opened)
            current = turn(tmp_path, realtime=True)
            assert current.__enter__() == 0
        # Register the next RT's actual waiting intent, but do not let its
        # allocator run until BG has tried the exact cleanup interleaving.
        waiting = original_open(tmp_path, "llm_realtime.lock")
        fcntl.flock(waiting, fcntl.LOCK_SH)
        attempted = []

        def closed(fd):
            original_close(fd)
            if fd == physical[0] and not attempted:
                attempted.append("interrupted")
                with turn(tmp_path, seconds=0.02) as background:
                    attempted[0] = background

        try:
            with monkeypatch.context() as interruption:
                interruption.setattr(schedule.os, "close", closed)
                current.__exit__(None, None, None)
            assert attempted == [None]
            with turn(tmp_path, realtime=True) as next_rt:
                assert next_rt == 0
        finally:
            original_close(waiting)


def test_legacy_exclusive_turn_drains_before_new_physical_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: True)
    fd = schedule._open(tmp_path, "llm_turn.lock")
    try:
        assert schedule._try(fd)
        with turn(tmp_path, seconds=0.02) as slot:
            assert slot is None
    finally:
        os.close(fd)
    with turn(tmp_path) as slot:
        assert slot in schedule.SLOTS


def test_interruption_releases_only_owned_slots_and_intent(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: True)
    with turn(tmp_path, preferred=2) as other:
        with pytest.raises(KeyboardInterrupt):
            with turn(tmp_path, realtime=True) as rt:
                assert rt == 0
                raise KeyboardInterrupt
        with turn(tmp_path, realtime=True) as next_rt, turn(tmp_path) as bg:
            assert {other, next_rt, bg} == {0, 1, 2}


def test_slot_symlink_is_not_followed(tmp_path):
    target = tmp_path / "unrelated"
    target.write_text("untouched")
    (tmp_path / "llm_slot_0.lock").symlink_to(target)
    with pytest.raises(OSError):
        with turn(tmp_path):
            pytest.fail("untrusted slot admitted")
    assert target.read_text() == "untouched"


def test_actual_transport_never_sends_two_requests_to_one_physical_slot(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: True)
    monkeypatch.setenv(local_llm.SCHEDULE_ENV, str(tmp_path))
    monkeypatch.setenv(local_llm.WORK_CLASS_ENV, "BACKLOG")
    active, maximum, all_slots = set(), [0], set()
    lock = threading.Lock()
    first_three = threading.Barrier(3)
    count = [0]

    def post(_url, method, body, _timeout, _deadline):
        assert method == "POST"
        slot = body["id_slot"]
        with lock:
            assert slot not in active
            active.add(slot)
            all_slots.add(slot)
            maximum[0] = max(maximum[0], len(active))
            count[0] += 1
            ordinal = count[0]
        if ordinal <= 3:
            first_three.wait(2)
        with lock:
            active.remove(slot)
        return 200, {}, json.dumps({"choices": [{"message": {"content": "synthetic"},
                                               "finish_reason": "stop"}]}).encode()

    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(lambda _: local_llm.chat(
            "synthetic", timeout=3, request_fn=post), range(6)))
    assert all(response["status"] == 200 for response in responses)
    assert maximum == [3] and all_slots == {0, 1, 2} and count == [6]


@pytest.fixture
def broker(tmp_path):
    value = llm_admission.Broker(str(tmp_path / "admission.db"), slots=3)
    value.open_epoch(lambda: True)
    yield value
    value.close()


def test_bound_permits_mix_classes_without_reusing_an_unknown_slot(broker):
    rt = broker.acquire("mcs.realtime", "RT", physical_slot=0)
    bg = broker.acquire("mcs.extract", "BACKLOG", physical_slot=1)
    bg2 = broker.acquire("mcs.semantic", "BACKLOG", physical_slot=2)
    for permit in (rt, bg, bg2):
        assert permit["admitted"] and broker.sent(permit["permit_id"])["sent"]
    assert not broker.overlap() and not broker.status()["overlap"]
    broker.mark_unknown(bg["permit_id"], "synthetic transport timeout")
    broker.terminal(rt["permit_id"], "done")
    broker.terminal(bg2["permit_id"], "done")
    assert broker.held_slots() == {1}
    assert broker.acquire("mcs.extract", "BACKLOG", physical_slot=1)["reason"] == "slot_occupied"
    assert broker.acquire("mcs.realtime", "RT", physical_slot=0)["admitted"]
    assert broker._permit(bg["permit_id"])["state"] == "unknown"


def test_legacy_unknown_holds_all_slots_until_existing_terminal_proof(broker):
    old = broker.acquire("mcs.extract", "BACKLOG")
    broker.sent(old["permit_id"])
    broker.mark_unknown(old["permit_id"], "synthetic")
    assert broker.held_slots() == {0, 1, 2}
    assert broker.acquire("mcs.realtime", "RT", physical_slot=0)["reason"] == "legacy_inflight"
    broker.terminal(old["permit_id"], "done", proof="synthetic_backend_receipt")
    assert broker.acquire("mcs.realtime", "RT", physical_slot=0)["admitted"]


@pytest.mark.parametrize("route,work_class", [("mcs.extract", "BACKLOG"), ("mcs.realtime", "RT")])
def test_bound_work_prevents_legacy_same_class_admission(broker, route, work_class):
    bound = broker.acquire(route, work_class, physical_slot=0)
    assert bound["admitted"] and broker.sent(bound["permit_id"])["sent"]
    legacy = broker.acquire(route, work_class)
    assert legacy["reason"] == "physical_inflight" and not legacy["admitted"]
    broker.mark_unknown(bound["permit_id"], "synthetic")
    assert broker.acquire(route, work_class)["reason"] == "physical_inflight"
    broker.terminal(bound["permit_id"], "done", proof="synthetic_backend_receipt")
    legacy = broker.acquire(route, work_class)
    assert legacy["admitted"] and broker.sent(legacy["permit_id"])["sent"]


def test_legacy_rt_waiting_drains_all_bound_work_before_promotion(broker):
    rt = broker.acquire("mcs.realtime", "RT", physical_slot=0)
    bg = broker.acquire("mcs.extract", "BACKLOG", physical_slot=1)
    assert broker.sent(rt["permit_id"])["sent"] and broker.sent(bg["permit_id"])["sent"]
    waiting = broker.acquire("hermes.interactive", "RT")
    assert waiting["reason"] == "waiting" and broker.held_slots() == {0, 1, 2}
    broker.terminal(bg["permit_id"], "done")
    assert broker.poll(waiting["permit_id"])["state"] == "waiting"
    assert broker.sent(waiting["permit_id"])["reason"] == "state_waiting"
    broker.terminal(rt["permit_id"], "done")
    assert broker.poll(waiting["permit_id"])["state"] == "admitted"
    assert broker.sent(waiting["permit_id"])["sent"]


@pytest.mark.parametrize("route,work_class", [("mcs.extract", "BACKLOG"), ("mcs.realtime", "RT")])
def test_legacy_send_rechecks_bound_permits_after_admission(broker, route, work_class):
    legacy = broker.acquire(route, work_class)
    # Simulate a row from an older or interrupted writer between admission
    # and send; even this mixed state must never mint a legacy backend token.
    with broker._write_tx():
        bound = broker._admit(broker.epoch(), route, work_class, None, None, physical_slot=0)
    assert broker.sent(legacy["permit_id"])["reason"] == "physical_inflight"
    assert broker._permit(legacy["permit_id"])["token"] is None
    assert broker.sent(bound["permit_id"])["reason"] == "physical_slot_conflict"


@pytest.mark.parametrize("work_class,route,slot", [("RT", "mcs.realtime", 0),
                                                  ("BACKLOG", "mcs.extract", 1)])
def test_scheduled_transport_binds_route_permit_and_wire_slot(
        tmp_path, monkeypatch, broker, work_class, route, slot):
    monkeypatch.setenv(local_llm.SCHEDULE_ENV, str(tmp_path))
    monkeypatch.setenv(local_llm.WORK_CLASS_ENV, work_class)
    monkeypatch.setattr(local_llm, "_broker", lambda _: broker)
    wire = []

    def post(_url, _method, body, _timeout, _deadline):
        token = body["admission_token"]
        valid = broker.token_valid(token, work_class)
        assert valid["ok"]
        permit = broker._permit(valid["permit_id"])
        assert permit["physical_slot"] == body["id_slot"]
        wire.append((permit["client"], body["id_slot"]))
        return 200, {}, b'{"choices":[{"message":{"content":"synthetic"},"finish_reason":"stop"}]}'

    result = local_llm.admitted_chat("mcs.extract", "synthetic", request_fn=post, timeout=1)
    assert result["status"] == 200 and wire == [(route, slot)]
    assert broker.held_slots() == set()
    denied = local_llm.admitted_chat("mcs.unregistered", "synthetic", request_fn=post, timeout=1)
    assert denied["admission"] == "unknown_client" and len(wire) == 1


@pytest.mark.parametrize("spent", [0, 2])
def test_scheduled_admission_keeps_minimum_budget_after_slot_wait(tmp_path, monkeypatch, broker, spent):
    import patient_context_refresh_state
    monkeypatch.setenv(local_llm.SCHEDULE_ENV, str(tmp_path))
    monkeypatch.setenv(local_llm.WORK_CLASS_ENV, "BACKLOG")
    monkeypatch.setattr(schedule, "night", lambda: False)
    monkeypatch.setattr(local_llm, "_broker", lambda _: broker)
    required = patient_context_refresh_state.CALL_SECONDS + patient_context_refresh_state.COMMIT_MARGIN
    clock, waits, posted = [1000.0, 1_800_000_000.0], [], []
    deadline = clock[0] + required + 1
    with ExitStack() as holders:
        for preferred in (1, 2):
            assert holders.enter_context(schedule.turn(tmp_path, realtime=False, preferred=preferred)) == preferred

        def sleep(seconds):
            waits.append(seconds)
            clock[0] += spent
            holders.close()

        fake_time = SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep,
                                    time=lambda: clock[1])
        monkeypatch.setattr(schedule, "time", fake_time)
        monkeypatch.setattr(local_llm, "time", fake_time)

        def post(_url, _method, _body, _timeout, absolute_deadline):
            assert absolute_deadline == deadline
            posted.append(True)
            return 200, {}, b'{"choices":[{"message":{"content":"synthetic"},"finish_reason":"stop"}]}'

        result = local_llm.admitted_chat("mcs.extract", "synthetic", timeout=required,
            turn_min_s=required, deadline=deadline, request_fn=post)
    assert waits
    if spent:
        assert result["admission"] == "slot_busy" and not posted
        assert broker.db.execute("SELECT COUNT(*) FROM permits").fetchone()[0] == 0
    else:
        assert result["status"] == 200 and posted == [True]
    assert broker.held_slots() == set()


def test_scheduled_realtime_reaches_intent_instead_of_early_busy_skip(tmp_path, monkeypatch):
    import extract_llm_provider
    monkeypatch.setattr(local_llm, "admission_enabled", lambda: False)
    monkeypatch.setattr(extract_llm_provider, "_slots_busy", lambda *a: pytest.fail("idle probe"))
    with local_llm.scheduling_scope(tmp_path, realtime=True):
        assert not extract_llm_provider.pinned_slot_busy(time.monotonic() + 1)
        assert os.environ[local_llm.WORK_CLASS_ENV] == "RT"


def test_bound_unknown_defers_scheduled_send_without_retiring_or_posting(tmp_path, monkeypatch, broker):
    monkeypatch.setattr(schedule, "night", lambda: False)
    monkeypatch.setenv(local_llm.SCHEDULE_ENV, str(tmp_path))
    monkeypatch.setenv(local_llm.WORK_CLASS_ENV, "BACKLOG")
    monkeypatch.setattr(local_llm, "_broker", lambda _: broker)
    ids = []
    for slot in (1, 2):
        permit = broker.acquire("mcs.extract", "BACKLOG", physical_slot=slot)
        ids.append(permit["permit_id"])
        broker.sent(ids[-1])
        broker.mark_unknown(ids[-1], "synthetic")
    result = local_llm.admitted_chat("mcs.extract", "synthetic", timeout=0.02,
                                    request_fn=lambda *a: pytest.fail("unknown slot reused"))
    assert result["admission"] == "completion_unproven"
    assert [broker._permit(pid)["state"] for pid in ids] == ["unknown", "unknown"]


def test_disabled_schedule_keeps_legacy_turn_and_route_behavior(tmp_path, monkeypatch):
    monkeypatch.delenv(local_llm.SCHEDULE_ENV, raising=False)
    monkeypatch.setenv(local_llm.TURN_LOCK_ENV, str(tmp_path / "legacy"))
    with ExitStack() as stack:
        stack.enter_context(local_llm._turn(None))
        errors = {}
        assert local_llm.chat("synthetic", deadline=time.monotonic() + .01,
                              error_out=errors, request_fn=lambda *a: pytest.fail("legacy lock bypassed")) is None
        assert errors == {"kind": "busy"}

def _slot_json(processing):
    return json.dumps([{"id": 0, "is_processing": True},
                       {"id": 1, "is_processing": processing}]).encode()


def _health_streak(root, slot):
    try:
        return json.loads(schedule._health_path(root, slot).read_text())["streak"]
    except (OSError, ValueError, KeyError):
        return 0


def test_slot_that_never_returns_is_skipped_until_answered(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: False)
    schedule.mark_stuck(tmp_path, 1)
    with turn(tmp_path, preferred=1) as chosen:      # one miss: still used
        assert chosen == 1
    schedule.mark_stuck(tmp_path, 1)
    with turn(tmp_path, preferred=1) as chosen:      # tripped: the other slot
        assert chosen == 2
    with turn(tmp_path, preferred=1) as first, turn(tmp_path, seconds=0.02) as second:
        assert (first, second) == (2, None)          # no wait on the skipped slot
    schedule.clear_stuck(tmp_path, 1)
    with turn(tmp_path, preferred=1) as chosen:
        assert chosen == 1


def test_skipped_slot_is_tried_again_after_the_cooldown(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: False)
    monkeypatch.setattr(schedule, "COOL_S", -1.0)
    schedule.mark_stuck(tmp_path, 1)
    schedule.mark_stuck(tmp_path, 1)
    with turn(tmp_path, preferred=1) as chosen:
        assert chosen == 1


def _chat_send(queues, state):
    """POST pops the next sample queue and raises a transport timeout;
    GET serves that call's samples for pinned slot 1."""
    def send(endpoint, method, body, timeout, deadline):
        if method == "POST":
            state["call"] += 1
            state["gets"] = 0
            raise TimeoutError("http worker timeout")
        state["gets"] += 1
        samples = queues[state["call"]]
        sample = samples[min(state["gets"] - 1, len(samples) - 1)]
        return 200, {}, _slot_json(sample)
    return send


def _scheduling(tmp_path, monkeypatch):
    monkeypatch.setenv(local_llm.SCHEDULE_ENV, str(tmp_path))
    monkeypatch.setattr(schedule, "night", lambda: False)
    monkeypatch.setattr(local_llm, "SLOT_WAIT_MAX_S", 0.05)
    monkeypatch.setattr(local_llm, "SLOT_WAIT_POLL_S", 0.01)


def test_confirmed_idle_breaks_the_failure_streak(tmp_path, monkeypatch):
    # unconfirmed -> confirmed -> unconfirmed is not consecutive failures:
    # the confirmed idle resets the count, so two fresh misses are needed
    _scheduling(tmp_path, monkeypatch)
    state = {"call": -1, "gets": 0}
    send = _chat_send([[True], [False, False], [True], [True]], state)

    def call():
        return local_llm.chat("p", request_fn=send,
                              extra_payload={"id_slot": 1})

    assert call() is None and _health_streak(tmp_path, 1) == 1
    assert call() is None and _health_streak(tmp_path, 1) == 0   # cleared
    assert call() is None and _health_streak(tmp_path, 1) == 1
    assert 1 not in schedule._cooling(tmp_path)
    assert call() is None and _health_streak(tmp_path, 1) == 2
    assert 1 in schedule._cooling(tmp_path)


def test_invalid_streak_does_not_break_the_next_failure_record(tmp_path):
    path = schedule._health_path(tmp_path, 1)
    for raw in ('{"streak":' + '9' * 4300 + '}', '[' * 1500 + ']' * 1500):
        path.write_text(raw)
        assert 1 not in schedule._cooling(tmp_path)
        schedule.mark_stuck(tmp_path, 1)
        assert _health_streak(tmp_path, 1) == 1
        assert 1 not in schedule._cooling(tmp_path)


def test_cooling_rejects_out_of_range_health_state(tmp_path, monkeypatch):
    # a valid record excludes the slot only until now+COOL_S; corrupt or
    # out-of-range values must leave the slot selectable
    monkeypatch.setattr(schedule, "night", lambda: False)
    schedule.mark_stuck(tmp_path, 1)
    schedule.mark_stuck(tmp_path, 1)
    assert 1 in schedule._cooling(tmp_path)
    with turn(tmp_path, preferred=1) as chosen:
        assert chosen == 2
    path = schedule._health_path(tmp_path, 1)
    now = time.time()
    for bad in (
            {"streak": 2, "until": 1e309},                    # infinity
            {"streak": 2, "until": now + schedule.COOL_S + 60},  # far future
            {"streak": 2, "until": now - 1},                  # already past
            {"streak": 2.0, "until": now + 60},               # non-int streak
            {"streak": True, "until": now + 60},
            {"streak": -3, "until": now + 60},
            {"streak": 2, "until": "soon"},
            {"streak": 2, "until": None},
            {"streak": 2, "until": float("nan")},
            {"until": now + 60},                             # missing streak
            {"streak": 2},                                   # missing until
            ["not", "a", "dict"],
    ):
        path.write_text(json.dumps(bad))
        assert 1 not in schedule._cooling(tmp_path), bad
        with turn(tmp_path, preferred=1) as chosen:
            assert chosen == 1, bad
    # boundary: pin the wall clock _cooling reads so exactly 0 s left,
    # COOL_S left and COOL_S+eps left are checked directly
    fixed = time.time()
    monkeypatch.setattr(time, "time", lambda: fixed)
    path.write_text(json.dumps({"streak": 2, "until": fixed}))
    assert 1 not in schedule._cooling(tmp_path)
    with turn(tmp_path, preferred=1) as chosen:
        assert chosen == 1
    path.write_text(json.dumps({"streak": 2, "until": fixed + schedule.COOL_S}))
    assert 1 in schedule._cooling(tmp_path)
    with turn(tmp_path, preferred=1) as chosen:
        assert chosen == 2
    path.write_text(json.dumps({"streak": 2, "until": fixed + schedule.COOL_S + 0.001}))
    assert 1 not in schedule._cooling(tmp_path)
    with turn(tmp_path, preferred=1) as chosen:
        assert chosen == 1


def test_slot_health_updates_hold_the_slot_lock(tmp_path, monkeypatch):
    # mark/clear must run while the turn still holds llm_slot_<n>.lock, so
    # a success release cannot reach forward and erase a later call's mark
    _scheduling(tmp_path, monkeypatch)
    ok = json.dumps({"choices": [{"message": {"content": "{}"},
                                  "finish_reason": "stop"}]}).encode()
    # per call: (post result, GET samples for pinned slot 1)
    plan = [("ok", None), ("timeout", [True]),
            ("timeout", [False, False]), ("timeout", [True])]
    state = {"call": -1, "gets": 0}
    seen = []
    real_mark, real_clear = schedule.mark_stuck, schedule.clear_stuck

    def lock_held(directory, slot):
        fd = os.open(tmp_path / f"llm_slot_{slot}.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True
        finally:
            os.close(fd)

    def mark(directory, slot):
        seen.append(("mark", slot, lock_held(directory, slot)))
        return real_mark(directory, slot)

    def clear(directory, slot):
        seen.append(("clear", slot, lock_held(directory, slot)))
        return real_clear(directory, slot)

    monkeypatch.setattr(schedule, "mark_stuck", mark)
    monkeypatch.setattr(schedule, "clear_stuck", clear)

    def send(endpoint, method, body, timeout, deadline):
        if method == "POST":
            state["call"] += 1
            state["gets"] = 0
            action, _samples = plan[state["call"]]
            if action == "ok":
                return 200, {}, ok
            raise TimeoutError("http worker timeout")
        state["gets"] += 1
        samples = plan[state["call"]][1]
        sample = samples[min(state["gets"] - 1, len(samples) - 1)]
        return 200, {}, _slot_json(sample)

    def call():
        return local_llm.chat("p", request_fn=send,
                              extra_payload={"id_slot": 1})

    assert call() is not None                     # 200: clear under the lock
    assert call() is None and _health_streak(tmp_path, 1) == 1
    assert call() is None and _health_streak(tmp_path, 1) == 0
    assert call() is None and _health_streak(tmp_path, 1) == 1
    assert seen == [("clear", 1, True), ("mark", 1, True),
                    ("clear", 1, True), ("mark", 1, True)]


def test_chat_marks_an_unconfirmed_slot_and_clears_it_on_an_answer(tmp_path, monkeypatch):
    _scheduling(tmp_path, monkeypatch)
    monkeypatch.setattr(local_llm, "SLOT_WAIT_MAX_S", 0.05)
    monkeypatch.setattr(local_llm, "SLOT_WAIT_GRACE_S", 0.0)
    monkeypatch.setattr(local_llm, "SLOT_WAIT_POLL_S", 0.01)
    busy = json.dumps([{"id": i, "is_processing": True} for i in range(3)]).encode()
    ok = json.dumps({"choices": [{"message": {"content": "{}"},
                                  "finish_reason": "stop"}]}).encode()
    answer = {"post": None}

    def send(endpoint, method, body, timeout, deadline):
        if method == "GET":
            return 200, {}, busy
        if answer["post"] is None:
            raise TimeoutError("http worker timeout")
        return 200, {}, answer["post"]

    def call():
        return local_llm.chat("p", request_fn=send, extra_payload={"id_slot": 1})

    for _ in range(schedule.STUCK_TRIP):
        assert call() is None
    assert 1 in schedule._cooling(tmp_path)
    answer["post"] = ok
    monkeypatch.setattr(schedule, "COOL_S", -1.0)    # cooldown over: slot 1 is tried again
    schedule.mark_stuck(tmp_path, 1)                 # (renews with an expired window)
    assert schedule._cooling(tmp_path) == set()
    assert schedule._health_path(tmp_path, 1).exists()
    assert call() is not None
    assert not schedule._health_path(tmp_path, 1).exists()


def test_homecare_leaves_realtime_capacity_even_at_night(tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "night", lambda: True)
    monkeypatch.delenv(local_llm.TURN_LOCK_ENV, raising=False)
    monkeypatch.setenv("MCS_LLM_RESERVE_REALTIME", "1")
    with local_llm.scheduling_scope(tmp_path):
        with os.fdopen(schedule._open(tmp_path, "llm_realtime.lock"), "w") as intent:
            fcntl.flock(intent.fileno(), fcntl.LOCK_SH)
            with local_llm._request_turn(time.monotonic() + 0.02, 0, 1) as blocked:
                assert blocked is None
        with local_llm._request_turn(time.monotonic() + 1, 0, 0) as available:
            assert available in (1, 2)
        with turn(tmp_path, preferred=0) as borrowed, turn(tmp_path) as other:
            assert borrowed == 0 and other == 1
            with local_llm._request_turn(time.monotonic() + 0.02, 0, 2) as blocked:
                assert blocked is None
            with turn(tmp_path, realtime=True) as realtime:
                assert realtime == 2
        with turn(tmp_path) as one, turn(tmp_path) as two:
            assert {one, two} == {1, 2}
            with local_llm._request_turn(time.monotonic() + 0.02, 0, 0) as blocked:
                assert blocked is None


@pytest.mark.parametrize("realtime", [False, True])
def test_observe_counts_a_shared_turn_as_one_slot(tmp_path, monkeypatch, realtime):
    monkeypatch.setattr(schedule, "night", lambda: True)
    with turn(tmp_path, realtime=realtime) as slot:
        state = schedule.observe(tmp_path)
        # A running RT may hide another one waiting, so it counts as waiting.
        assert state == {"legacy_exclusive": False, "occupied": frozenset({slot}),
                         "rt_waiting": realtime}
    assert schedule.observe(tmp_path)["occupied"] == frozenset()


def test_observe_tells_waiting_realtime_and_old_exclusive_worker_apart(tmp_path):
    # A waiting RT holds the intent lock and no active lock yet.
    os.close(schedule._open(tmp_path, "llm_schedule.lock"))
    intent = schedule._open(tmp_path, "llm_realtime.lock")
    try:
        fcntl.flock(intent, fcntl.LOCK_SH)
        assert schedule.observe(tmp_path) == {
            "legacy_exclusive": False, "occupied": frozenset(), "rt_waiting": True}
    finally:
        os.close(intent)

    fd = schedule._open(tmp_path, "llm_turn.lock")
    try:
        assert schedule._try(fd)
        assert schedule.observe(tmp_path)["legacy_exclusive"]
    finally:
        os.close(fd)


def test_observe_is_read_only_and_undecidable_when_allocation_is_held(tmp_path, monkeypatch):
    root = tmp_path / "locks"
    root.mkdir()
    assert schedule.observe(root) == {
        "legacy_exclusive": False, "occupied": frozenset(), "rt_waiting": False}
    assert list(root.iterdir()) == []
    monkeypatch.setattr(schedule, "OBSERVE_WAIT_S", 0.02)
    gate = schedule._open(root, "llm_schedule.lock")
    try:
        assert schedule._try(gate)
        with pytest.raises(OSError):
            schedule.observe(root)
    finally:
        os.close(gate)


@pytest.mark.parametrize("name", ["llm_slot_0.lock", "llm_realtime_active.lock", "llm_realtime.lock"])
def test_observe_without_a_gate_never_locks_the_other_files(tmp_path, monkeypatch, name):
    os.close(schedule._open(tmp_path, name))

    def refuse(*_args):
        pytest.fail("locked without the allocation gate")

    monkeypatch.setattr(schedule.fcntl, "flock", refuse)
    with pytest.raises(OSError):
        schedule.observe(tmp_path)


def test_observe_counts_cooling_slots_and_rejects_an_orphan_active_lock(tmp_path):
    schedule.mark_stuck(tmp_path, 1)
    schedule.mark_stuck(tmp_path, 1)
    assert schedule.observe(tmp_path)["occupied"] == frozenset({1})
    os.close(schedule._open(tmp_path, "llm_schedule.lock"))
    assert schedule.observe(tmp_path)["occupied"] == frozenset({1})

    active = schedule._open(tmp_path, "llm_realtime_active.lock")
    try:
        assert schedule._try(active)
        with pytest.raises(OSError):
            schedule.observe(tmp_path)
    finally:
        os.close(active)
