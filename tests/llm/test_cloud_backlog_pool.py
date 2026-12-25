"""Synthetic checks of how the cloud backlog pools start, keep and stop their child processes."""
import extract_llm_resident
import os
import json
from pathlib import Path
import subprocess
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import cloud_backlog as backlog
import cloud_backlog_pool
import run_log_install
# Individual cloud routes are closed; worker pass mechanics below are dormant-path.
from test_cloud_response_recovery import legacy_cloud_routes
from cloud_backlog_testkit import _CONTEXT_ONLY_WINDOW
from cloud_backlog_testkit import _single_semantic_lock_poll as _single_semantic_lock_poll  # noqa: F401
from cloud_backlog_testkit import installed_pool_log_helper as installed_pool_log_helper  # noqa: F401


@pytest.mark.parametrize("context_only", [False, True])
def test_pool_owns_one_group_and_only_stops_its_children(tmp_path, monkeypatch, context_only):
    import extract_llm
    (tmp_path / "data").mkdir()
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 4}}
    monkeypatch.setattr(extract_llm.cloud_policy, "api_key", lambda *a: "synthetic-key")
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: min(2, limit))
    children = []

    class Child:
        def __init__(self, command, **kw):
            helper = cloud_backlog_pool.helper_path(tmp_path, require_installed=True)
            assert command[:7] == [sys.executable, "-I", helper, "exec", "--data-dir", str(tmp_path / "data"), "--"]
            assert command[7:11] == [sys.executable, str(Path(backlog.__file__).resolve()), "--parent", str(os.getpid())]
            assert command[11:] == ["--index", str(len(children) % 2),
                                    *(["--context-only"] if context_only else [])]
            assert kw["stdin"] == subprocess.DEVNULL and kw["close_fds"]
            assert kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
            self.stopped = False
            children.append(self)

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout=None):
            assert self.stopped
            return 0

    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    first, second = (cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=context_only) for _ in range(2))
    try:
        # Individual cloud routes are closed; spawn mechanics are dormant-path.
        with nullcontext() if context_only else legacy_cloud_routes():
            first.sync(cfg)
            assert len(children) == 2
            second.sync(cfg)
            assert not second.children
            first.last_sync -= 11
            first.sync(cfg)
            assert len(children) == 2
            first.last_sync -= 11
            first.sync({"cloud_llm": {"mode": "off"}})
            assert not any(p.stopped for p in children)
        first.close()
        assert all(p.stopped for p in children)
        second.last_sync -= 11
        with nullcontext() if context_only else legacy_cloud_routes():
            second.sync(cfg)
            assert len(second.children) == 2
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("blocked", ["key", "profile", "accounting", "budget"])
def test_context_pool_defers_cloud_decisions_to_engine(tmp_path, monkeypatch, blocked):
    import cloud_policy
    import cloud_profile_contract
    (tmp_path / "data").mkdir()
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 1}}
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda _: 1)
    monkeypatch.setattr(cloud_policy, "api_key", lambda *_: None if blocked == "key" else "synthetic-key")
    if blocked == "profile":
        monkeypatch.setattr(cloud_profile_contract, "resolve_profile", lambda *a, **kw: (None, ["profile_invalid"]))
    monkeypatch.setattr(cloud_policy, "global_block_reason",
                        lambda *a, **kw: "pricing_unverified" if blocked == "accounting" else None)
    monkeypatch.setattr(cloud_policy, "budget_block_reason",
                        lambda *a, **kw: "daily_cap" if blocked == "budget" else None)
    children = []

    class Child:
        def __init__(self, command, **kwargs):
            assert command[-1] == "--context-only"
            children.append(self)

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, **kwargs):
            return 0

    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    legacy, context = cloud_backlog_pool.CloudBacklogPool(tmp_path), cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        with legacy_cloud_routes():
            legacy.sync(cfg, ledger=object())
        assert not children and not legacy.children
        context.sync(cfg, ledger=object())
        assert len(children) == len(context.children) == 1
    finally:
        legacy.close()
        context.close()


@pytest.mark.parametrize("blocked", ["off", "disabled", "memory"])
def test_context_pool_keeps_enable_mode_and_memory_gates(tmp_path, monkeypatch, blocked):
    (tmp_path / "data").mkdir()
    cfg = {"cloud_llm": {"mode": "off" if blocked == "off" else "on", "project_ids": [1]},
           "extract": {"patient_context": {"enabled": blocked != "disabled"}}}
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda _: 0 if blocked == "memory" else 1)
    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", lambda *a, **kw: pytest.fail("context child started"))
    pool = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        pool.sync(cfg)
        assert not pool.children
    finally:
        pool.close()


def test_the_backlog_workers_spawn_only_while_the_stored_message_backlog_is_reopened(tmp_path, monkeypatch):
    import extract_llm
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(extract_llm.cloud_policy, "api_key", lambda *a: "synthetic-key")
    # Room for both pools: the context children and the stored-message workers share it.
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: min(4, limit))
    spawned = []

    class Child:
        def __init__(self, command, **kw):
            self.context_only = "--context-only" in command
            # only the stored-message workers may make the reopened sends
            assert kw["env"][extract_llm.cloud_policy.BACKLOG_WORKER_ENV] == ("0" if self.context_only else "1")
            self.stopped = False
            spawned.append(self)

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout=None):
            return 0

    def kinds():
        return [child.context_only for child in spawned]

    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    closed = {"cloud_llm": {"mode": "on", "project_ids": [1], "provider": "anthropic", "max_concurrency": 4}}
    # The semantic backlog stays stopped, so ending the stored-message window closes both.
    reopened = {"cloud_llm": {**closed["cloud_llm"], "window_start": "2026-11-01T00:00:00+09:00",
                              "window_budget_usd": 60, "reextract_backlog_until": "2999-01-01T00:00:00+09:00",
                              "semantic_backlog_until": None}}
    ended = {"cloud_llm": {**reopened["cloud_llm"], "reextract_backlog_until": "2026-11-02T00:00:00+09:00"}}
    # the resident owns one context pool; the stored-message workers hang off it
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        for cfg in (closed, ended):
            owner.sync(cfg)
            assert kinds() == [True, True]            # patient-context children only
            owner.last_sync -= 11
            owner.backlog.last_sync -= 11
        owner.sync(reopened)
        assert kinds() == [True, True, False, False]
    finally:
        owner.close()
    assert all(child.stopped for child in spawned)


class _PoolChild:
    """A synthetic child that stays alive until stopped."""
    spawned = None

    def __init__(self, command, **kw):
        self.context_only = "--context-only" in command
        self.stopped = False
        type(self).spawned.append(self)

    def poll(self):
        return 0 if self.stopped else None

    def terminate(self):
        self.stopped = True

    def wait(self, timeout=None):
        return 0


def _reopened_cfg(limit):
    return {"cloud_llm": {"mode": "on", "project_ids": [1], "provider": "anthropic", "max_concurrency": limit,
                          "window_start": "2026-11-01T00:00:00+09:00", "window_budget_usd": 60,
                          "reextract_backlog_until": "2999-01-01T00:00:00+09:00"}}


def _decide_again(owner):
    owner.last_sync -= 11
    if owner.backlog is not None:
        owner.backlog.last_sync -= 11


@pytest.fixture
def pool_children(tmp_path, monkeypatch):
    import extract_llm
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(extract_llm.cloud_policy, "api_key", lambda *a: "synthetic-key")
    monkeypatch.setattr(cloud_backlog_pool, "helper_path", lambda *a, **kw: "/synthetic/helper")
    spawned = []
    monkeypatch.setattr(_PoolChild, "spawned", spawned)
    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", _PoolChild)
    return spawned


def test_context_pool_keeps_at_most_two_children(tmp_path, monkeypatch, pool_children):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: limit)
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 8}}
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        for _ in range(4):
            owner.sync(cfg)
            _decide_again(owner)
        assert len(owner.children) == cloud_backlog_pool.CONTEXT_WORKERS_MAX == 2
        assert all(child.context_only for child in pool_children)
    finally:
        owner.close()


def test_context_pool_refills_its_second_child_with_room_for_two(tmp_path, monkeypatch, pool_children):
    # One child of two with room for exactly two is not a borderline sample to hold.
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: min(2, limit))
    monkeypatch.setattr(cloud_backlog_pool, "_QUICK_EXIT_S", 0)
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 8}}
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        owner.sync(cfg)
        assert len(owner.children) == 2
        owner.children[0].stopped = True
        _decide_again(owner)
        owner.sync(cfg)
        assert len(owner.children) == 2 and len(pool_children) == 3
    finally:
        owner.close()


def test_both_pools_share_one_start_budget_per_decision(tmp_path, monkeypatch, pool_children):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: limit)
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        started = []
        for _ in range(4):
            before = len(pool_children)
            owner.sync(_reopened_cfg(8))
            started.append(len(pool_children) - before)
            _decide_again(owner)
        assert started == [2, 2, 2, 2]   # never two per pool in one decision
        assert len(owner.children) == 2 and len(owner.backlog.children) == 6
    finally:
        owner.close()


@pytest.mark.parametrize("limit,context,stored", [(1, 1, 0), (2, 1, 1), (3, 2, 1), (4, 2, 2)])
def test_an_open_window_keeps_one_place_when_the_limit_is_small(tmp_path, monkeypatch, pool_children,
                                                               limit, context, stored):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: limit)
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        for _ in range(4):
            owner.sync(_reopened_cfg(limit))
            _decide_again(owner)
        assert (len(owner.children), len(owner.backlog.children)) == (context, stored)
    finally:
        owner.close()


def test_a_failing_window_check_leaves_the_context_children_starting(tmp_path, monkeypatch, pool_children):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: limit)

    def broken(*args):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(cloud_backlog_pool, "backlog_admits", broken)
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        with pytest.raises(RuntimeError):
            owner.sync(_reopened_cfg(4))     # the stored-message pool reports its own error
        assert len(owner.children) == 2 and not owner.failed and owner.backlog.failed
    finally:
        owner.close()


def test_pool_starts_at_most_two_children_per_decision(tmp_path, monkeypatch, pool_children):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: limit)
    pool = cloud_backlog_pool.CloudBacklogPool(tmp_path)
    try:
        counts = []
        with legacy_cloud_routes():
            for _ in range(4):
                pool.sync(_reopened_cfg(6))
                counts.append(len(pool.children))
                _decide_again(pool)
        assert cloud_backlog_pool.SPAWN_PER_DECISION == 2
        assert counts == [2, 4, 6, 6]   # max_concurrency still bounds the pool
    finally:
        pool.close()


@pytest.mark.parametrize("memory", [1, 2, 3, 5, 8])
def test_both_pools_of_one_owner_share_one_memory_target(tmp_path, monkeypatch, pool_children, memory):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: min(memory, limit))
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        for _ in range(6):
            owner.sync(_reopened_cfg(8))
            assert len(owner.children) + len(owner.backlog.children) <= memory
            _decide_again(owner)
        # The owner decides first, so its context children keep their share.
        assert len(owner.children) == min(memory, 2)
        assert len(owner.backlog.children) == memory - min(memory, 2)
        # A context child that exits keeps its share while it restarts:
        # the stored-message workers never take it.
        owner.children[0].stopped = True
        for _ in range(3):
            _decide_again(owner)
            owner.sync(_reopened_cfg(8))
            assert len(owner.children) + len(owner.backlog.children) <= memory
            assert len(owner.backlog.children) == memory - min(memory, 2)
    finally:
        owner.close()


@pytest.mark.parametrize("memory,limit", [(2, 2), (3, 4)])
def test_stored_message_workers_take_each_place_a_stopping_context_child_frees(
        tmp_path, monkeypatch, pool_children, memory, limit):
    # A share the context pool frees is exact, not a noisy sample to hold one worker short of.
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda cap: min(memory, cap))
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        for _ in range(3):
            owner.sync(_reopened_cfg(limit))
            _decide_again(owner)
        context = len(owner.children)
        assert len(owner.backlog.children) == memory - context
        off = {**_reopened_cfg(limit), "extract": {"patient_context": {"enabled": False}}}
        for stopped, child in enumerate(list(owner.children), start=1):
            child.stopped = True     # each context child exits after its current unit
            owner.sync(off)
            _decide_again(owner)
            assert _live_backlog(owner) == memory - context + stopped
    finally:
        owner.close()


def _live_backlog(owner):
    return cloud_backlog_pool._live_children(owner.backlog)


def test_context_children_leave_the_places_of_lingering_stored_message_workers(
        tmp_path, monkeypatch, pool_children):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda cap: min(2, cap))
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        for _ in range(3):
            owner.sync(_reopened_cfg(2))
            _decide_again(owner)
        assert (len(owner.children), len(owner.backlog.children)) == (1, 1)
        # The window closes (here a spend hold): its worker settles before it retires.
        monkeypatch.setattr(cloud_backlog_pool, "backlog_admits", lambda *a: False)
        for _ in range(3):
            owner.sync(_reopened_cfg(2))
            _decide_again(owner)
            assert len(owner.children) + _live_backlog(owner) <= 2
        assert len(owner.children) == 1
        owner.backlog.children[0].stopped = True
        owner.sync(_reopened_cfg(2))
        assert len(owner.children) == 2
    finally:
        owner.close()


def test_stored_message_workers_use_the_whole_target_while_context_is_off(tmp_path, monkeypatch, pool_children):
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: min(4, limit))
    cfg = {**_reopened_cfg(8), "extract": {"patient_context": {"enabled": False}}}
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        for _ in range(3):
            owner.sync(cfg)
            _decide_again(owner)
        assert not owner.children and len(owner.backlog.children) == 4
    finally:
        owner.close()


def test_pool_resolves_the_log_helper_only_when_it_starts_children(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 1}}
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda _: 0)

    def unavailable(*args, **kwargs):
        raise run_log_install.LogInstallError("run_log_helper_missing")
    monkeypatch.setattr(cloud_backlog_pool, "helper_path", unavailable)
    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", lambda *a, **kw: pytest.fail("child started"))
    pool = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        pool.sync(cfg)   # nothing to start: an unusable helper is not consulted
        assert not pool.children
    finally:
        pool.close()


def test_pool_backs_off_restarting_a_child_that_exits_at_once(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 1}}
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda _: None)
    monkeypatch.setattr(backlog, "time", clock)
    monkeypatch.setattr(cloud_backlog_pool, "time", clock)
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda _: 1)
    started = []

    class Child:
        def __init__(self, command, **kwargs):
            started.append(now[0])

        def poll(self):
            return 0   # exits right after starting (e.g. its own memory check)

        def terminate(self):
            pass

        def wait(self, **kwargs):
            return 0
    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    pool = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        pool.sync(cfg)
        for _ in range(3):
            now[0] += 11
            pool.sync(cfg)
        assert started == [1000.0, 1033.0]   # the first quick exit waits 20 s
        for _ in range(4):
            now[0] += 11
            pool.sync(cfg)
        assert started == [1000.0, 1033.0]   # the second waits 40 s
        now[0] += 11
        pool.sync(cfg)
        assert started == [1000.0, 1033.0, 1088.0]
    finally:
        pool.close()


def test_pool_does_not_back_off_after_children_retire_by_policy(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    on = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 2}}
    off = {"cloud_llm": {**on["cloud_llm"], "mode": "off"}}
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda _: None)
    monkeypatch.setattr(backlog, "time", clock)
    monkeypatch.setattr(cloud_backlog_pool, "time", clock)
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda _: 2)
    monkeypatch.setattr(cloud_backlog_pool, "helper_path", lambda *a, **kw: "/synthetic/helper")
    started, alive = [], []

    class Child:
        def __init__(self, command, **kwargs):
            started.append(now[0])
            alive.append(self)

        def poll(self):
            return None if self in alive else 0

        def terminate(self):
            pass

        def wait(self, **kwargs):
            return 0
    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    pool = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        pool.sync(on)
        assert len(started) == 2
        alive.clear()   # both retire at once when the mode is turned off
        now[0] += 11
        pool.sync(off)
        now[0] += 11
        pool.sync(on)   # reopened: no restart delay for a policy retirement
        assert started[2:] == [now[0], now[0]]
        alive.clear()   # both exit together at once: one failure, not two
        now[0] += 11
        pool.sync(on)
        assert pool.quick_exits == 1 and pool.retry_at == now[0] + 20
    finally:
        pool.close()


def test_a_long_lived_exit_clears_an_earlier_restart_wait(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 2}}
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda _: None)
    monkeypatch.setattr(backlog, "time", clock)
    monkeypatch.setattr(cloud_backlog_pool, "time", clock)
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda _: 2)
    monkeypatch.setattr(cloud_backlog_pool, "helper_path", lambda *a, **kw: "/synthetic/helper")
    started, alive = [], []

    class Child:
        def __init__(self, command, **kwargs):
            started.append(now[0])
            alive.append(self)

        def poll(self):
            return None if self in alive else 0

        def terminate(self):
            pass

        def wait(self, **kwargs):
            return 0
    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    pool = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        pool.sync(cfg)
        long_lived, quick = alive
        now[0] += 11
        alive.remove(quick)       # exits right after starting: a restart wait is set
        pool.sync(cfg)
        assert pool.retry_at > now[0]
        now[0] += 89
        alive.remove(long_lived)  # a child that ran for minutes exits normally
        before = len(started)
        pool.sync(cfg)
        assert pool.quick_exits == 0 and pool.retry_at == 0.0
        assert len(started) == before + 2   # both slots refilled without waiting
    finally:
        pool.close()


@pytest.mark.parametrize("platform,total_kb,available_kb", [
    ("linux", 4194304, 838861), ("linux", 4194304, 1310720), ("linux", 6291456, 1153434),
    ("linux", 16777216, 2097152), ("linux", 4194304, 1048576), ("darwin", 4194304, 838861),
    ("darwin", 16777216, 2097152), ("darwin", 16777216, 1677722),
])
def test_parent_never_starts_a_child_its_own_memory_check_refuses(monkeypatch, platform, total_kb, available_kb):
    monkeypatch.setattr(backlog.sys, "platform", platform)
    monkeypatch.setattr(Path, "read_text", lambda self: f"MemTotal: {total_kb} kB\nMemAvailable: {available_kb} kB\n")

    def probe(argv, **kwargs):
        if argv[0] == "/usr/sbin/sysctl":
            return SimpleNamespace(stdout=str(total_kb * 1024))
        return SimpleNamespace(stdout=f"System-wide memory free percentage: {available_kb * 100 // total_kb}%")
    monkeypatch.setattr(cloud_backlog_pool.subprocess, "run", probe)
    if cloud_backlog_pool.memory_workers(1):
        assert extract_llm_resident._context_memory_available()
    # Small Linux hosts keep at least 1 GiB for foreground work in both checks.
    if platform == "linux" and available_kb * 1024 < (1 << 30) + cloud_backlog_pool._WORKER_BYTES:
        assert cloud_backlog_pool.memory_workers(4) == 0


def test_note_provider_reports_only_a_change(capsys):
    seen = {'provider': None}
    for name in ('anthropic', 'anthropic', 'openai', 'openai'):
        backlog._note_provider(seen, {'provider': name, 'private': 'synthetic-private-detail'})
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(r['event'], r['previous'], r['provider']) for r in records] == [
        ('cloud_provider_changed', 'anthropic', 'openai')]
    assert 'synthetic-private-detail' not in json.dumps(records)


def test_pool_sync_reports_recovery_only_after_the_nested_pool_recovers(tmp_path, monkeypatch):
    # a nested pool that raised is throttled on the next call: the outer
    # pass alone must not read as recovery, or the owner logs the same
    # failure again every other cycle
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    outcomes = iter([RuntimeError("synthetic"), None])

    def decide(cfg, ledger, now, reserve, starts):
        item = next(outcomes)
        if item:
            raise item
    monkeypatch.setattr(owner.backlog, "_decide", decide)
    monkeypatch.setattr(owner, "_decide", lambda cfg, ledger, now, reserve, starts: None)
    with pytest.raises(RuntimeError):
        owner.sync({})
    owner.last_sync -= 11
    assert owner.sync({}) is False          # nested throttled and still failed
    owner.backlog.last_sync -= 11
    owner.last_sync -= 11
    assert owner.sync({}) is True
    assert owner.sync({}) is False          # throttled: nothing decided


def test_an_open_window_without_the_reextract_route_plans_no_backlog():
    import cloud_policy
    with_route = {"cloud_llm": {**_CONTEXT_ONLY_WINDOW["cloud_llm"], "routes": ["patient_context", "reextract"]}}
    assert cloud_policy.reextract_backlog_window(_CONTEXT_ONLY_WINDOW)
    assert not cloud_policy.reextract_planned(_CONTEXT_ONLY_WINDOW)
    assert cloud_policy.reextract_planned(with_route)


def test_no_backlog_worker_spawns_while_the_window_is_open_but_the_route_is_not(tmp_path, monkeypatch):
    import extract_llm
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(extract_llm.cloud_policy, "api_key", lambda *a: "synthetic-key")
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: min(2, limit))
    spawned = []

    class Child:
        def __init__(self, command, **kw):
            spawned.append("--context-only" in command)

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        owner.sync(_CONTEXT_ONLY_WINDOW)
        assert spawned == [True, True]            # patient-context children only
    finally:
        owner.close()


def test_stored_message_pool_grows_by_trailing_min_while_context_pool_refills_immediately(tmp_path, monkeypatch):
    import extract_llm
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(extract_llm.cloud_policy, "api_key", lambda *a: "synthetic-key")
    monkeypatch.setattr(cloud_backlog_pool, "_backlog_open", lambda *a, **kw: True)
    clock = [100.0]
    mem = [8]
    monkeypatch.setattr(cloud_backlog_pool.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: min(mem[0], limit))
    spawned = []

    class Child:
        def __init__(self, command, **kw):
            self.context = "--context-only" in command
            self.alive = True
            spawned.append(self.context)

        def poll(self):
            return None if self.alive else 0

        def terminate(self):
            self.alive = False

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(cloud_backlog_pool.subprocess, "Popen", Child)
    monkeypatch.setattr(cloud_backlog_pool.CloudBacklogPool, "_admits", lambda *a, **kw: True)
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 8,
                         "routes": ["patient_context", "reextract"]},
           "extract": {"patient_context": {"enabled": True}}}
    owner = cloud_backlog_pool.CloudBacklogPool(tmp_path, context_only=True)
    try:
        # Initial sample 8: context spawns 2 (hits SPAWN_PER_DECISION=2).
        owner.sync(cfg)
        assert spawned == [True, True]
        # Dip to 0 and retire context children; recover to 8 within 300s.
        # Memory pressure retires a child at the end of the pass in hand, which runs past
        # the quick-exit window, so these exits are normal long-lived ones and the refill
        # on recovery is not held back by the crash restart backoff.
        clock[0] += 65.0
        mem[0] = 0
        for child in owner.children:
            child.alive = False
        owner.sync(cfg)
        clock[0] += 15.0
        mem[0] = 8
        owner.sync(cfg)
        # Context pool refills immediately on recovery, while stored-message pool stays at trailing min 0.
        assert spawned == [True, True, True, True]
        # After >300s past the 0 sample, stored-message pool grows again.
        clock[0] += 305.0
        owner.sync(cfg)
        assert False in spawned
    finally:
        owner.close()
