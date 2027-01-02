"""Collection and durable drain slots wait for each other (stubbed children and clock)."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcs_standalone import runtime, service

SLOT = 600                            # minute 10: both jobs are due
CHECK = ("mcs_check", [{"Minute": m} for m in range(0, 60, 10)])
DEEP = ("mcs_deep", [{"Minute": 10}, {"Minute": 40}])


class Child:
    def __init__(self, argv=(), **kw):
        self.pid, self.code = 1001, None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15

    def kill(self):
        self.code = -9


@pytest.fixture
def world(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    started, events = [], []

    def spawn(argv, **kw):
        started.append(Path(argv[-1]).stem)
        return Child()

    monkeypatch.setattr(runtime.subprocess, "Popen", spawn)
    monkeypatch.setattr(runtime, "BACKGROUND", {})
    monkeypatch.setattr(runtime, "COMMANDS", {})     # no periodic cmd_int pass
    monkeypatch.setattr(runtime, "log", lambda event, **f: events.append((event, f)))
    monkeypatch.setattr(runtime.time, "localtime", lambda stamp:
                        SimpleNamespace(tm_hour=12, tm_min=int(stamp // 60) % 60))
    monkeypatch.setattr(runtime.Runtime, "_start_identity", lambda self: None)

    def host():
        made = runtime.Runtime(tmp_path, {"runtime_mode": "standalone"})
        made.schedules = [CHECK, DEEP]
        made.started_at = SLOT        # the stubbed clock, also for inherited jobs
        return made

    return SimpleNamespace(host=host, started=started, events=events, data=tmp_path / "data")


def _saved(world):
    return json.loads((world.data / runtime.SCHEDULE_FILE).read_text())


@pytest.mark.parametrize("code", [0, 3])
@pytest.mark.parametrize("history", [{}, {"mcs_check": 0, "mcs_deep": -1200}])
def test_drain_starts_once_after_the_collection_ends(world, code, history):
    host = world.host()
    host.fired = dict(history)
    for now in (SLOT, SLOT + 1, SLOT + 200):   # also past the slot's own minute
        host.tick(now)
    assert world.started == ["mcs_check"]
    # not recorded as run while it has not started
    assert _saved(world)["fired"]["mcs_deep"] < SLOT and "mcs_deep" not in host.inflight
    assert [f for e, f in world.events if e == "slot_deferred"] == [
        {"job": "mcs_deep", "slot": SLOT, "reason": "mcs_check"}]
    host.children["mcs_check"]["process"].code = code
    host.tick(SLOT + 201)
    assert world.started == ["mcs_check", "mcs_deep"] and host.fired["mcs_deep"] == SLOT
    host.children["mcs_deep"]["process"].code = 0
    for now in (SLOT + 202, SLOT + 300):
        host.tick(now)
    assert world.started == ["mcs_check", "mcs_deep"]


def test_drain_starts_at_its_slot_when_no_collection_is_running(world):
    host = world.host()
    host.schedules = [DEEP]
    host.tick(SLOT)
    assert world.started == ["mcs_deep"]


def test_overrunning_collection_catches_up_before_the_drain(world):
    host = world.host()
    host.tick(SLOT)
    host.tick(SLOT + 600)             # minute 20: minute 10's collection still runs
    host.children["mcs_check"]["process"].code = 0
    host.tick(SLOT + 630)
    assert world.started == ["mcs_check", "mcs_check"]
    host.children["mcs_check"]["process"].code = 0
    host.tick(SLOT + 700)
    assert world.started == ["mcs_check", "mcs_check", "mcs_deep"]


@pytest.mark.parametrize("orphan", [False, True])
def test_deferred_slot_survives_a_host_change(world, orphan):
    host = world.host()
    host.tick(SLOT)
    if not orphan:
        host.children["mcs_check"]["process"].code = 0
        host.restarting = True        # the drain of a requested restart starts nothing
        assert host.tick(SLOT + 30) is True
    assert world.started == ["mcs_check"]
    later = world.host()
    if orphan:
        later.orphan_candidates["mcs_check"] = 4002
    later.recover_inflight()
    later.tick(SLOT + 90)
    if orphan:
        assert world.started == ["mcs_check"]     # the surviving collection is waited for
        del later.orphan_candidates["mcs_check"]
        later.children["mcs_check"] = {"process": Child(), "kind": "core", "pending": None,
                                       "adopted": True, "stopping_at": None}
        later.tick(SLOT + 91)
        assert world.started == ["mcs_check"]
        later.children["mcs_check"]["process"].code = 0
        later.tick(SLOT + 92)
    assert world.started == ["mcs_check", "mcs_deep"]
    later.children["mcs_deep"]["process"].code = 0
    later.tick(SLOT + 95)
    later.tick(SLOT + 150)
    assert world.started == ["mcs_check", "mcs_deep"]


def test_deferred_slot_waits_out_an_update(world):
    host = world.host()
    host.tick(SLOT)
    marker = world.data / runtime.UPDATE_MARKER_NAME
    marker.write_text("synthetic")
    host.children["mcs_check"]["process"].code = 0
    host.tick(SLOT + 30)
    assert world.started == ["mcs_check"]
    assert "mcs_deep" not in json.loads((world.data / service.STATUS_FILE).read_text())["exits"]
    marker.unlink()
    host.tick(SLOT + 31)
    assert world.started == ["mcs_check", "mcs_deep"]


def _late_drain(world):
    """Minute 10's collection ran 400 s, so the drain is still running at minute 20."""
    host = world.host()
    host.tick(SLOT)
    host.children["mcs_check"]["process"].code = 0
    host.tick(SLOT + 400)
    assert world.started == ["mcs_check", "mcs_deep"]
    return host


def test_the_holds_cover_the_lock_wait_and_run_cap():
    """The host cannot import run_check; the bounds restated there must match it."""
    import run_check
    import run_stage_budget
    run = run_check.LOCK_WAIT_S + run_stage_budget.RUN_DEADLINE_S
    assert runtime.HOLD_S == {"mcs_check": run, "mcs_deep": run + run_check.LOCK_WAIT_S}


@pytest.mark.parametrize("code", [0, 1, 3])
def test_collection_slot_waits_for_a_late_drain_and_runs_once(world, code):
    host = _late_drain(world)
    for now in (SLOT + 600, SLOT + 601, SLOT + 700):
        host.tick(now)
    assert world.started == ["mcs_check", "mcs_deep"]
    assert _saved(world)["fired"]["mcs_check"] == SLOT      # minute 20 is not recorded as run
    assert {"job": "mcs_check", "slot": SLOT + 600, "reason": "mcs_deep"} in [
        f for e, f in world.events if e == "slot_deferred"]
    host.children["mcs_deep"]["process"].code = code
    host.tick(SLOT + 701)
    assert world.started == ["mcs_check", "mcs_deep", "mcs_check"]
    host.children["mcs_check"]["process"].code = 0
    for now in (SLOT + 760, SLOT + 1100):
        host.tick(now)
    assert world.started == ["mcs_check", "mcs_deep", "mcs_check"]


def test_collection_starts_on_time_when_the_drain_has_ended(world):
    host = _late_drain(world)
    host.children["mcs_deep"]["process"].code = 0
    host.tick(SLOT + 599)
    host.tick(SLOT + 600)
    assert world.started == ["mcs_check", "mcs_deep", "mcs_check"]


def test_a_wedged_drain_holds_the_collection_only_for_its_own_limits(world):
    host = _late_drain(world)
    host.tick(SLOT + 400 + runtime.HOLD_S["mcs_check"] - 1)
    assert world.started == ["mcs_check", "mcs_deep"]
    host.tick(SLOT + 400 + runtime.HOLD_S["mcs_check"])
    assert world.started == ["mcs_check", "mcs_deep", "mcs_check"]


@pytest.mark.parametrize("minutes", [range(0, 60, 10), range(0, 60, 15)])
def test_collection_goes_first_when_both_are_pending(world, minutes):
    host = world.host()
    host.schedules = [DEEP, ("mcs_check", [{"Minute": m} for m in minutes])]
    host.fired = {"mcs_check": 0, "mcs_deep": 0}
    host.tick(47 * 60)                # the host was down over slots of both
    assert world.started == ["mcs_check"]
    host.children["mcs_check"]["process"].code = 0
    host.tick(47 * 60 + 30)
    assert world.started == ["mcs_check", "mcs_deep"]


@pytest.mark.parametrize("adopted", [False, True])
def test_first_start_keeps_the_collection_slot_held_by_a_surviving_drain(world, adopted):
    host = world.host()
    host.started_at = SLOT + 590
    if adopted:
        host.children["mcs_deep"] = {"process": Child(), "kind": "core", "pending": None,
                                     "adopted": True, "stopping_at": None}
    else:
        host.orphan_candidates["mcs_deep"] = 4003
    host.tick(SLOT + 600)
    host.tick(SLOT + 700)             # past the slot's own minute
    assert world.started == []
    # no start time is known for it: bounded from this host's start
    host.tick(SLOT + 590 + runtime.HOLD_S["mcs_check"])
    assert world.started == ["mcs_check"]


def test_restart_that_stops_the_drain_runs_the_collection_then_the_drain(world):
    host = _late_drain(world)
    host.tick(SLOT + 600)
    host.restarting = True
    host.tick(SLOT + 610)
    host.tick(SLOT + 610 + runtime.DRAIN_CAP_S)     # the drain is stopped, its slot restored
    assert host.tick(SLOT + 611 + runtime.DRAIN_CAP_S) is True
    later = world.host()
    later.recover_inflight()
    later.tick(SLOT + 1260)
    assert world.started == ["mcs_check", "mcs_deep", "mcs_check"]
    later.children["mcs_check"]["process"].code = 0
    later.tick(SLOT + 1300)
    assert world.started == ["mcs_check", "mcs_deep", "mcs_check", "mcs_deep"]


def test_held_collection_slot_waits_out_an_update(world):
    host = _late_drain(world)
    host.tick(SLOT + 600)
    marker = world.data / runtime.UPDATE_MARKER_NAME
    marker.write_text("synthetic")
    host.children["mcs_deep"]["process"].code = 0
    host.tick(SLOT + 620)
    assert world.started == ["mcs_check", "mcs_deep"]
    marker.unlink()
    host.tick(SLOT + 640)
    host.tick(SLOT + 650)
    assert world.started == ["mcs_check", "mcs_deep", "mcs_check"]


def _end(host, job, now, code=0):
    host.children[job]["process"].code = code
    host.tick(now)


def test_drain_goes_next_once_a_later_collection_has_overtaken_it(world):
    host = world.host()
    host.tick(SLOT)
    _end(host, "mcs_check", SLOT + 700)       # minute 20 is due: the collection goes first
    assert world.started == ["mcs_check", "mcs_check"]
    _end(host, "mcs_check", SLOT + 1400)      # minute 30 is due too: now the drain
    assert world.started == ["mcs_check", "mcs_check", "mcs_deep"]
    _end(host, "mcs_deep", SLOT + 1700)
    assert world.started == ["mcs_check", "mcs_check", "mcs_deep", "mcs_check"]
    _end(host, "mcs_check", SLOT + 1760)
    host.tick(SLOT + 1800)                    # minute 40: the collection leads again
    assert world.started[4:] == ["mcs_check"]


def test_overtaken_drain_goes_next_after_a_restart(world):
    host = world.host()
    host.tick(SLOT)
    _end(host, "mcs_check", SLOT + 700)
    host.children["mcs_check"]["process"].code = 0
    host.restarting = True
    assert host.tick(SLOT + 1190) is True
    later = world.host()
    later.recover_inflight()
    later.tick(SLOT + 1230)                   # minute 30's collection is due as well
    assert world.started == ["mcs_check", "mcs_check", "mcs_deep"]


def test_a_newer_drain_slot_does_not_restart_its_wait(world):
    host = world.host()
    host.schedules = [("mcs_check", [{"Minute": m} for m in range(0, 60, 15)]), DEEP]
    host.fired = {"mcs_check": -900, "mcs_deep": -1200}
    host.tick(890)                            # minute 0's slot, started late
    _end(host, "mcs_check", 1660)             # minute 15's
    host.tick(2401)
    _end(host, "mcs_check", 2430)             # minute 40 replaced minute 10 as the drain's slot
    assert world.started == ["mcs_check", "mcs_check", "mcs_deep"]
    # one record per slot that was held
    assert [f["slot"] for e, f in world.events
            if e == "slot_deferred" and f["job"] == "mcs_deep"] == [600, 2400]


def test_a_wedged_collection_holds_the_drain_only_for_its_limit(world):
    host = world.host()
    host.tick(SLOT)
    limit = runtime.HOLD_S["mcs_deep"]
    host.tick(SLOT + limit - 1)
    assert world.started == ["mcs_check"]
    host.tick(SLOT + limit)
    assert world.started == ["mcs_check", "mcs_deep"]
    _end(host, "mcs_deep", SLOT + limit + 150, code=3)
    # the refused run stays a counted failure and its slot is not retried
    assert host.exits["mcs_deep"]["failures"] == 1 and host.exits["mcs_deep"]["last_exit"] == 3
    host.tick(SLOT + limit + 200)
    assert world.started == ["mcs_check", "mcs_deep"]


@pytest.mark.parametrize("running, waiting", [("mcs_check", "mcs_deep"), ("mcs_deep", "mcs_check")])
def test_a_clock_set_back_ends_the_hold(world, running, waiting):
    host = world.host()
    host.fired = {running: SLOT, waiting: SLOT - 1}
    host.children[running] = {"process": Child(), "kind": "core", "stopping_at": None,
                              "pending": None, "started_at": SLOT + 50}
    host.tick(SLOT + 55)
    assert world.started == []
    host.tick(SLOT + 40)                      # no elapsed time to judge by: the lock decides
    assert world.started == [waiting]


def test_overtaking_is_read_from_the_saved_marks_after_the_drain_slot_moved_on(world):
    host = world.host()
    host.fired = {"mcs_check": 0, "mcs_deep": -1200}
    host.tick(1190)                           # minute 10's slots, caught up at 19:50
    _end(host, "mcs_check", 1820)             # minute 30's collection overtakes the drain
    host.children["mcs_check"]["process"].code = 0
    host.restarting = True
    assert host.tick(2449) is True
    later = world.host()
    later.recover_inflight()
    later.tick(2450)                          # 40:50: both have a slot at minute 40 now
    assert world.started == ["mcs_check", "mcs_check", "mcs_deep"]


HEALTH = ("mcs_health", [{"Minute": m} for m in range(0, 60, 5)])
OCR = ("mcs_ocr", [{}])


@pytest.mark.parametrize("overtaken", [False, True])
def test_only_the_two_rivals_change_places(world, monkeypatch, overtaken):
    host = world.host()
    host.schedules = [CHECK, HEALTH, DEEP, OCR]
    host.fired = {"mcs_check": 1800 if overtaken else 0, "mcs_deep": 0, "mcs_health": 0, "mcs_ocr": 0}
    monkeypatch.setattr(host, "_held_by", lambda job, now: None)     # the order alone
    host.tick(2400)
    rivals = ["mcs_deep", "mcs_check"] if overtaken else ["mcs_check", "mcs_deep"]
    assert world.started == [rivals[0], "mcs_health", rivals[1], "mcs_ocr"]


@pytest.mark.parametrize("schedules, before_failure", [
    ([OCR, CHECK, DEEP], []), ([CHECK, OCR, DEEP], ["mcs_check"])])
def test_first_slot_survives_another_jobs_failed_start(world, monkeypatch, schedules, before_failure):
    host = world.host()
    host.schedules = schedules
    spawn = runtime.subprocess.Popen

    def failing(argv, **kw):
        if "mcs_ocr" in argv[-1]:
            raise OSError("synthetic")
        return spawn(argv, **kw)

    monkeypatch.setattr(runtime.subprocess, "Popen", failing)
    host.tick(SLOT)
    assert host.restarting and world.started == before_failure
    for row in host.children.values():
        row["process"].code = 0
    assert host.tick(SLOT + 5) is True
    later = world.host()                      # back after the slot's own minute
    later.recover_inflight()
    later.tick(SLOT + 90)
    assert world.started == ["mcs_check"] + (["mcs_deep"] if before_failure else [])
    for row in later.children.values():
        row["process"].code = 0
    later.tick(SLOT + 120)
    later.tick(SLOT + 150)
    assert world.started == ["mcs_check", "mcs_deep"]


def test_a_slot_skipped_for_its_own_run_still_records_its_deferral_once(world):
    host = world.host()
    host.fired = {"mcs_check": 1800, "mcs_deep": 600}
    host.children["mcs_deep"] = {"process": Child(), "kind": "core", "stopping_at": None,
                                 "pending": None, "started_at": 2000}
    for now in (2400, 2401):
        host.tick(now)
    _end(host, "mcs_deep", 2410)
    host.tick(2411)
    assert world.started == ["mcs_check"]
    rows = [(e, f["job"], f["slot"]) for e, f in world.events if e.startswith("slot_") and f["job"] in
            ("mcs_check", "mcs_deep") and e != "slot_catchup"]
    assert sorted(rows) == [("slot_deferred", "mcs_check", 2400), ("slot_deferred", "mcs_deep", 2400),
                            ("slot_skipped_running", "mcs_deep", 2400)]


@pytest.mark.parametrize("job", ["mcs_check", "mcs_deep"])
def test_without_saved_marks_a_surviving_run_is_not_repeated(world, job):
    host = world.host()
    host.schedules = [row for row in host.schedules if row[0] == job]
    host.children[job] = {"process": Child(), "kind": "core", "pending": None,
                          "adopted": True, "stopping_at": None}
    host.tick(SLOT)
    host.tick(SLOT + 61)
    _end(host, job, SLOT + 90)
    assert world.started == [] and host.fired[job] == SLOT


@pytest.mark.parametrize("interrupted", [False, True])
def test_pending_first_collection_does_not_count_as_overtaking_the_drain(world, interrupted):
    host = world.host()
    host.children["mcs_check"] = {"process": Child(), "kind": "core", "pending": None,
                                  "adopted": True, "stopping_at": None}
    host.tick(SLOT)
    assert not world.started and _saved(world)["fired"] == {"mcs_deep": SLOT - 1}

    # No tick between the inherited run at minute 10 and the next slot at minute 20.
    _end(host, "mcs_check", SLOT + 600)
    assert world.started == ["mcs_check"]
    if interrupted:
        host = world.host()
        host.recover_inflight()
        assert host.fired["mcs_check"] == SLOT + 600 - 1
        host.tick(SLOT + 660)
        assert world.started == ["mcs_check", "mcs_check"]

    # Now a later collection really ran. At minute 30 the drain goes first.
    _end(host, "mcs_check", SLOT + 1200)
    assert world.started == ["mcs_check"] * (2 if interrupted else 1) + ["mcs_deep"]


@pytest.mark.parametrize("stamp", [-1e20, -60 * 10**18])
@pytest.mark.parametrize("clock_error", [OverflowError, OSError, ValueError])
def test_out_of_range_saved_clock_keeps_both_jobs_runnable(world, monkeypatch, clock_error, stamp):
    localtime = runtime.time.localtime

    def bounded_clock(stamp):
        if stamp < -1e10:
            raise clock_error()
        return localtime(stamp)

    monkeypatch.setattr(runtime.time, "localtime", bounded_clock)
    first = world.host()
    first.fired = {"mcs_check": stamp, "mcs_deep": 0}
    first._save_fired()
    host = world.host()
    assert host.fired == first.fired
    host.tick(SLOT)
    assert world.started == ["mcs_check"]
    host.children["mcs_check"]["process"].code = 0
    host.tick(SLOT + 15)
    host.tick(SLOT + 16)
    assert world.started == ["mcs_check", "mcs_deep"]
