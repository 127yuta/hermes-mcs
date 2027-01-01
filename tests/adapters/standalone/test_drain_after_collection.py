"""The durable drain's slot waits for a running collection (stubbed children and clock)."""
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
    monkeypatch.setattr(runtime, "log", lambda event, **f: events.append((event, f)))
    monkeypatch.setattr(runtime.time, "localtime", lambda stamp:
                        SimpleNamespace(tm_hour=12, tm_min=int(stamp // 60) % 60))
    monkeypatch.setattr(runtime.Runtime, "_start_identity", lambda self: None)

    def host():
        made = runtime.Runtime(tmp_path, {"runtime_mode": "standalone"})
        made.schedules = [CHECK, DEEP]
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
