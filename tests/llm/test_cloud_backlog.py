"""Synthetic cross-process capacity and owned cloud-worker lifecycle checks."""
import extract_llm_admission
import extract_llm_resident
import semantic_job_processor
import semantic_job_run
import semantic_reprocess
import os
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

import cloud_backlog as backlog
import cloud_backlog_codes
import cloud_backlog_pool
import cloud_profile_contract
# Individual cloud routes are closed; worker pass mechanics below are dormant-path.
from test_cloud_response_recovery import legacy_cloud_routes
from cloud_backlog_testkit import _CONTEXT_ONLY_WINDOW
from cloud_backlog_testkit import _single_semantic_lock_poll as _single_semantic_lock_poll  # noqa: F401
from cloud_backlog_testkit import carry_worker as carry_worker  # noqa: F401
from cloud_backlog_testkit import installed_pool_log_helper as installed_pool_log_helper  # noqa: F401


def test_shared_slots_count_reduced_limits_and_release(tmp_path):
    with backlog.request_slot(tmp_path, 2) as first:
        assert first
        with backlog.request_slot(tmp_path, 2) as second:
            assert second
            with backlog.request_slot(tmp_path, 2) as full:
                assert not full
            with backlog.request_slot(tmp_path, 1) as reduced:
                assert not reduced
        with backlog.request_slot(tmp_path, 1) as still_full:
            assert not still_full
    with backlog.request_slot(tmp_path, 1) as released:
        assert released


@pytest.mark.parametrize("capacity", [0, 33, True])
def test_invalid_capacity_never_creates_slots(tmp_path, capacity):
    with pytest.raises(ValueError):
        with backlog.request_slot(tmp_path, capacity):
            pytest.fail("invalid capacity admitted")
    assert not list(tmp_path.iterdir())


def test_slot_symlink_never_changes_target(tmp_path):
    target = tmp_path / "synthetic-private"
    target.write_text("preserve")
    locks = tmp_path / "data" / "cloud_locks"
    locks.mkdir(parents=True)
    (locks / "admission.lock").symlink_to(target)
    with pytest.raises(OSError):
        with backlog.request_slot(tmp_path, 4):
            pytest.fail("symlink admitted")
    assert target.read_text() == "preserve"


def test_capacity_is_shared_with_a_separate_process_and_survives_exit(tmp_path):
    code = ("import cloud_backlog,sys; "
            "c=cloud_backlog.request_slot(sys.argv[1],1); "
            "print(int(c.__enter__()),flush=True); sys.stdin.read(1); c.__exit__(None,None,None)")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    with backlog.request_slot(tmp_path, 1):
        child = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)],
            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            assert child.stdout.readline().strip() == "0"
            child.communicate("x", timeout=10)
            assert child.returncode == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    child = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "1"
        child.kill()
        child.wait()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    with backlog.request_slot(tmp_path, 1) as recovered:
        assert recovered


def test_unknown_and_low_memory_do_not_spawn(monkeypatch):
    monkeypatch.setattr(backlog.sys, "platform", "linux")
    monkeypatch.setattr(Path, "read_text", lambda self: "MemTotal: 16000000 kB\nMemAvailable: 1000000 kB\n")
    assert cloud_backlog_pool.memory_workers(32) == 0
    monkeypatch.setattr(Path, "read_text", lambda self: "MemTotal: 16000000 kB\nMemAvailable: 8000000 kB\n")
    assert cloud_backlog_pool.memory_workers(4) == 4
    assert 4 < cloud_backlog_pool.memory_workers(32) <= 32
    monkeypatch.setattr(Path, "read_text", lambda self: "malformed")
    assert cloud_backlog_pool.memory_workers(32) == 0


@pytest.mark.parametrize("level", ["1", "2", "4"])
def test_critical_kernel_pressure_closes_background_admission(monkeypatch, level):
    import llm_availability

    def fake_run(argv, **kwargs):
        output = {"/usr/sbin/sysctl": level if argv[-1] == "kern.memorystatus_vm_pressure_level"
                  else str(16 * 2**30), "/usr/bin/memory_pressure":
                  "System-wide memory free percentage: 60%\n"}[argv[0]]
        return subprocess.CompletedProcess(argv, 0, output + "\n", "")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(llm_availability, "_pressure_critical_last", False)
    critical = level == "4"
    # Free memory alone would admit both the shared gate and new pool workers.
    assert extract_llm_resident._context_memory_available() is not critical
    assert (cloud_backlog_pool.memory_workers(32) == 0) is critical


@pytest.mark.parametrize('budget', [True, False, None, 'synthetic'])
@pytest.mark.parametrize('semantic_busy', [False, 'once', 'twice'])
@pytest.mark.parametrize('counters,expected,done,selection_reason', [
    ({'selected': 64, 'deferred': 3, 'context_blocked': 1, 'skipped': 0,
      'lock_lost': 2, 'slow_deferred': 4},
     {'selected': 64, 'deferred': 3, 'context_blocked': 1, 'skipped': 0,
      'lock_lost': 2, 'slow_deferred': 4}, 1, None),
    ({}, {}, 0, None),
    ({'selected': True, 'deferred': -1, 'context_blocked': 'synthetic-private-extra',
      'skipped': 1.5, 'lock_lost': None, 'slow_deferred': {'private': 'synthetic-private-extra'},
      'cloud_selection_incomplete': 'synthetic-private-extra', 'cloud_selection_reason': 'deadline'}, {}, 0, None),
    ({'selected': None, 'cloud_selection_incomplete': True, 'cloud_selection_reason': 'deadline'},
     {}, 0, 'cloud_selection_deadline'),
    ({'selected': None, 'cloud_selection_incomplete': True, 'cloud_selection_reason': 'synthetic-private-extra'},
     {}, 0, 'cloud_selection_incomplete'),
    ({'deferred': 3, 'defer_reasons': {'not_sent': 2, 'deadline': 1, 'unlisted_reason': 3,
                        'synthetic-private-extra': 9, 'busy': -1, 'other': 'x'}},
     {'deferred': 3}, 0, None),
    ({'deferred': 2, 'defer_reasons': {'not_sent': 1, 'synthetic-private-extra': 1}},
     {'deferred': 2}, 0, None),
    ({'deferred': 1, 'defer_reasons': {'deadline': 3}}, {'deferred': 1}, 0, None),
])
def test_worker_alternates_cloud_only_units_without_local_calls(
        tmp_path, monkeypatch, capsys, budget, counters, expected, done, semantic_busy, selection_reason):
    import extract_llm
    import ledger
    import mcs_util
    import semantic_drain
    import writer_lock
    parent = 991
    retries = {'once': 1, 'twice': 2}.get(semantic_busy, 0)
    # one extra getppid: the post-acquire guard re-verifies parent/generation
    # before run_due closes the lock-window
    parents = iter([parent] * (5 + retries) + [1])
    monkeypatch.setattr(backlog.os, "getppid", lambda: next(parents))
    monkeypatch.setattr(extract_llm, "_context_memory_available", lambda: True)
    monkeypatch.setattr(extract_llm_resident, '_context_memory_available', extract_llm._context_memory_available)
    monkeypatch.setattr(writer_lock, "updater_state", lambda: (False, 1))
    monkeypatch.setattr(ledger, "Ledger", lambda *a: SimpleNamespace(close=lambda: None))
    cfg = {"semantic": {"judge": "jev"}, "cloud_llm": {"mode": "on", "project_ids": [1]}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setattr(extract_llm.cloud_policy, "global_block_reason", lambda *a, **kw: None)
    monkeypatch.setattr(extract_llm.cloud_policy, "budget_block_reason", lambda *a, **kw: None)
    monkeypatch.setattr(extract_llm, "legacy_admissions", lambda *a: None)
    monkeypatch.setattr(extract_llm_admission, 'legacy_admissions', extract_llm.legacy_admissions)
    monkeypatch.setattr(extract_llm_resident, 'legacy_admissions', extract_llm.legacy_admissions)
    monkeypatch.setattr(semantic_drain, "runtime_config", lambda *a: ({"job_budget_seconds": 1200}, []))
    for _module in (semantic_job_processor, semantic_job_run):
        monkeypatch.setattr(_module, 'runtime_config', semantic_drain.runtime_config)
    monkeypatch.setattr(semantic_reprocess, 'runtime_config', semantic_drain.runtime_config)
    waits = []
    monkeypatch.setattr(backlog.time, "sleep", waits.append)
    acquisitions = []
    fail_at = {'once': (2,), 'twice': (2, 3)}.get(semantic_busy, ())
    def acquire():
        acquisitions.append(True)
        if len(acquisitions) in fail_at:
            return None
        return os.open(tmp_path / "lock", os.O_CREAT | os.O_RDWR, 0o600)
    monkeypatch.setattr(writer_lock, "acquire_run_lock", acquire)
    seen = []

    def extract(*a, **kw):
        assert kw["cloud_only"] and kw["background"] and kw["prioritize_patients"]
        seen.append("extract")
        return {"done": done, "budget_exhausted": True, **counters,
                "pids": [1], "private_extra": "synthetic-private-extra"}

    def semantic(*a, **kw):
        assert kw["cloud_only"] and kw["lane"] == "backlog"
        seen.append("semantic")
        return {"done": done, "budget_exhausted": budget, **counters,
                "pids": [1], "private_extra": "synthetic-private-extra"}

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, "idle_cloud_pass", lambda *a: None)
    monkeypatch.setattr(semantic_drain, "run_due", semantic)
    monkeypatch.setattr(backlog, "_parent", None)
    with legacy_cloud_routes():
        backlog.worker(parent)
    # One or two busy acquisitions retain the semantic turn; a longer wait
    # yields to extract, covered by the bounded-contention test below.
    assert seen == ["extract", "semantic"]
    assert len(acquisitions) == 2 + retries
    # an empty pass doubles the idle wait before the next one
    first, second = ([2], [4]) if done == 0 else ([], [])
    assert waits == first + [1] * retries + second
    passes = [json.loads(line) for line in capsys.readouterr().out.splitlines()
              if json.loads(line).get('event') == 'cloud_backlog_pass']
    assert passes[0].get('reason') == selection_reason
    budget_held = selection_reason is None and budget is True
    assert passes[1].get('reason') == (selection_reason or ('jev_backlog_budget_reserved' if budget_held else None))
    assert passes[1].get('jev_effect') == ('skipped_if_eligible' if budget_held else None)
    assert [item.get('cloud_selection_incomplete') for item in passes] == (
        [True, True] if selection_reason is not None else [None, None])
    keys = {'selected', 'deferred', 'context_blocked', 'skipped', 'lock_lost', 'slow_deferred'}
    assert [item['done'] for item in passes] == [done, done]
    assert [{key: item[key] for key in keys if key in item} for item in passes] == [expected, expected]
    expected_reasons = ({'not_sent': 2, 'deadline': 1}
                        if counters.get('defer_reasons', {}).get('not_sent') == 2 else
                        {'unclassified': expected['deferred']} if expected.get('deferred') else None)
    assert [item.get('defer_reasons') for item in passes] == [expected_reasons, expected_reasons]
    assert not any('pids' in item or 'private_extra' in item for item in passes)
    assert 'synthetic-private-extra' not in json.dumps(passes)


@pytest.mark.parametrize("changed", ["parent", "generation"])
def test_semantic_recheck_after_lock_wait_skips_stale_work(tmp_path, monkeypatch, changed):
    """A parent exit or update-generation change landing in the run-lock
    wait closes the window before run_due: no semantic pass runs, the held
    lock fd is released, and the worker exits without another extract."""
    import extract_llm
    import ledger
    import mcs_util
    import semantic_drain
    import writer_lock
    parent = 991
    # getppid: startup wait, owner check, one extract + three semantic loop
    # checks around the two refused acquisitions, then the post-acquire
    # re-check — the point where the change lands.
    parents = iter([parent] * 6 + ([1] if changed == "parent" else [parent]) + [parent])
    monkeypatch.setattr(backlog.os, "getppid", lambda: next(parents))
    monkeypatch.setattr(extract_llm, "_context_memory_available", lambda: True)
    monkeypatch.setattr(extract_llm_resident, '_context_memory_available', extract_llm._context_memory_available)
    generations = iter([(False, 1)] * 7 + [(False, 2)] * 4)
    monkeypatch.setattr(writer_lock, "updater_state", lambda: next(generations))
    closed_ledger = []
    monkeypatch.setattr(ledger, "Ledger",
                        lambda *a: SimpleNamespace(close=lambda: closed_ledger.append(True)))
    monkeypatch.setattr(mcs_util, "load_config",
                        lambda: {"semantic": {"judge": "jev"}, "cloud_llm": {"mode": "on", "project_ids": [1]}})
    monkeypatch.setattr(extract_llm.cloud_policy, "global_block_reason", lambda *a, **kw: None)
    monkeypatch.setattr(extract_llm.cloud_policy, "budget_block_reason", lambda *a, **kw: None)
    monkeypatch.setattr(extract_llm, "legacy_admissions", lambda *a: None)
    monkeypatch.setattr(extract_llm_admission, 'legacy_admissions', extract_llm.legacy_admissions)
    monkeypatch.setattr(extract_llm_resident, 'legacy_admissions', extract_llm.legacy_admissions)
    monkeypatch.setattr(semantic_drain, "runtime_config", lambda *a: ({"job_budget_seconds": 1200}, []))
    for _module in (semantic_job_processor, semantic_job_run):
        monkeypatch.setattr(_module, 'runtime_config', semantic_drain.runtime_config)
    monkeypatch.setattr(semantic_reprocess, 'runtime_config', semantic_drain.runtime_config)
    waits = []
    monkeypatch.setattr(backlog.time, "sleep", waits.append)
    acquisitions, fds = [], []

    def acquire():
        acquisitions.append(True)
        if len(acquisitions) in (2, 3):
            return None
        fd = os.open(tmp_path / "lock", os.O_CREAT | os.O_RDWR, 0o600)
        fds.append(fd)
        return fd
    monkeypatch.setattr(writer_lock, "acquire_run_lock", acquire)
    seen = []
    monkeypatch.setattr(extract_llm, "run_pending",
                        lambda *a, **kw: (seen.append("extract"), {"done": 1})[1])
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, "idle_cloud_pass", lambda *a: None)
    monkeypatch.setattr(semantic_drain, "run_due",
                        lambda *a, **kw: (seen.append("semantic"), {"done": 1})[1])
    monkeypatch.setattr(backlog, "_parent", None)
    with legacy_cloud_routes():
        backlog.worker(parent)
    assert seen == ["extract"]
    assert len(acquisitions) == 4
    assert waits == [1, 1]
    assert closed_ledger == [True]
    for fd in fds:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_worker_never_opens_database_without_startup_lock(monkeypatch):
    import extract_llm
    monkeypatch.setattr(extract_llm, "_context_memory_available", lambda: True)
    monkeypatch.setattr(extract_llm_resident, '_context_memory_available', extract_llm._context_memory_available)
    import ledger
    import writer_lock
    parents = iter([991, 1])
    monkeypatch.setattr(backlog.os, "getppid", lambda: next(parents))
    monkeypatch.setattr(writer_lock, "updater_state", lambda: (False, 1))
    monkeypatch.setattr(writer_lock, "acquire_run_lock", lambda: None)
    monkeypatch.setattr(backlog.time, "sleep", lambda _: None)
    monkeypatch.setattr(ledger, "Ledger", lambda *a: pytest.fail("database opened without lock"))
    monkeypatch.setattr(backlog, "_parent", None)
    with legacy_cloud_routes():
        backlog.worker(991)


def test_low_memory_worker_exits_and_closes_its_ledger(tmp_path, monkeypatch):
    import extract_llm
    import ledger
    import writer_lock
    closed = []
    monkeypatch.setattr(backlog, "_parent", None)
    monkeypatch.setattr(backlog.os, "getppid", lambda: 991)
    monkeypatch.setattr(writer_lock, "updater_state", lambda: (False, 1))
    monkeypatch.setattr(writer_lock, "acquire_run_lock", lambda: os.open(tmp_path / "lock", os.O_CREAT | os.O_RDWR, 0o600))
    monkeypatch.setattr(ledger, "Ledger", lambda *a: SimpleNamespace(close=lambda: closed.append(True)))
    memory = iter([True, False])
    monkeypatch.setattr(extract_llm, "_context_memory_available", lambda: next(memory))
    monkeypatch.setattr(extract_llm_resident, '_context_memory_available', extract_llm._context_memory_available)
    monkeypatch.setattr(extract_llm, "run_pending", lambda *a, **kw: pytest.fail("low-memory work started"))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert closed == [True]


@pytest.mark.parametrize('diagnostics,expected', [
    ({'failed': 0, 'held_prior': 2, 'carried': 3, 'disk_low': False,
      'llm_calls': {'calls': 0, 'private': 'synthetic-private-detail'}},
     {'failed': 0, 'held_prior': 2, 'carried': 3, 'disk_low': False, 'llm_calls': {'calls': 0}}),
    ({'failed': 4, 'held_prior': 0, 'carried': 0, 'disk_low': True, 'llm_calls': {'calls': 5}},
     {'failed': 4, 'held_prior': 0, 'carried': 0, 'disk_low': True, 'llm_calls': {'calls': 5}}),
    ({}, {}),
    ({'failed': True, 'held_prior': -1, 'carried': 1.5, 'disk_low': 1, 'llm_calls': {'calls': True}}, {}),
    ({'failed': 'synthetic-private-detail', 'held_prior': None,
      'carried': {'private': 'synthetic-private-detail'}, 'disk_low': 'synthetic-private-detail',
      'llm_calls': {'calls': -1}}, {}),
    ({'disk_low': None, 'llm_calls': ['synthetic-private-detail']}, {}),
    ({'llm_calls': {'calls': 1.5}}, {}),
    ({'llm_calls': {'calls': 0, 'checkpoint_reuses': 3}}, {'llm_calls': {'calls': 0, 'checkpoint_reuses': 3}}),
    ({'llm_calls': {'calls': None, 'checkpoint_reuses': 2}}, {'llm_calls': {'checkpoint_reuses': 2}}),
    ({'llm_calls': {'calls': 1, 'checkpoint_reuses': 'synthetic-private-detail'}}, {'llm_calls': {'calls': 1}}),
    ({'llm_calls': {'calls': None, 'checkpoint_reuses': True}}, {}),
    ({'llm_calls': {'calls': 'synthetic-private-detail'}}, {}),
    ({'llm_calls': {'private': 'synthetic-private-detail'}}, {}),
    # same-pass replacement: a bounded count and a fixed stop class only
    ({'refilled': 0}, {'refilled': 0}),
    ({'refilled': 64}, {'refilled': 64}),
    ({'refilled': True}, {}), ({'refilled': -1}, {}), ({'refilled': 65}, {}), ({'refilled': 1.5}, {}),
    ({'refill_stopped': True, 'refill_stop_error': 'runtime_error'},
     {'refill_stopped': True, 'refill_stop_error': 'runtime_error'}),
    ({'refill_stopped': True, 'refill_stop_error': 'synthetic-private-detail'},
     {'refill_stopped': True, 'refill_stop_error': 'unclassified'}),
    ({'refill_stopped': True, 'refill_stop_error': ['runtime_error']},
     {'refill_stopped': True, 'refill_stop_error': 'unclassified'}),
    ({'refill_stopped': True, 'refill_stop_error': type('PrivateCode', (str,), {})('runtime_error')},
     {'refill_stopped': True, 'refill_stop_error': 'unclassified'}),
    ({'refill_stopped': False, 'refill_stop_error': 'runtime_error'}, {}),
    ({'refill_stopped': 1, 'refill_stop_error': 'runtime_error'}, {}),
    ({'refill_stop_error': 'runtime_error'}, {}),
])
def test_worker_logs_only_safe_existing_diagnostics(carry_worker, monkeypatch, capsys, diagnostics, expected):
    import extract_llm
    state, _ = carry_worker

    def extract(*args, **kwargs):
        state.alive = False
        return {'done': 1, **diagnostics, 'private': 'synthetic-private-detail',
                'pids': ['synthetic-private-detail']}

    monkeypatch.setattr(extract_llm, 'run_pending', extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    passes = [item for item in records if item['event'] == 'cloud_backlog_pass']
    assert len(passes) == 1 and state.closed
    keys = {'failed', 'held_prior', 'carried', 'disk_low', 'llm_calls', 'refilled',
            'refill_stopped', 'refill_stop_error'}
    assert {key: passes[0][key] for key in keys if key in passes[0]} == expected
    assert 'private' not in passes[0] and 'pids' not in passes[0]
    assert 'synthetic-private-detail' not in json.dumps(records)


@pytest.mark.parametrize('block', [None, 'mode', 'stop', 'budget'])
def test_worker_waits_and_reloads_unreadable_config(carry_worker, monkeypatch, capsys, block):
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    state.block = block
    original = mcs_util.load_config
    reads, waits = [], []

    def load():
        reads.append(True)
        if len(reads) == 1:
            raise mcs_util.ProviderSettingsUnreadable('synthetic-private-detail')
        return original()

    def extract(*args, **kwargs):
        state.events.append('extract')
        state.alive = False
        return {'done': 1}

    def sleep(seconds):
        waits.append(seconds)
        if len(reads) == 2:
            state.alive = False

    monkeypatch.setattr(mcs_util, 'load_config', load)
    monkeypatch.setattr(extract_llm, 'run_pending', extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(backlog.time, 'sleep', sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert len(reads) == 2
    assert waits == ([10] if block is None else [10, 10])
    assert state.events == (['extract'] if block is None else [])
    assert state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any(item['event'] == 'cloud_backlog_deferred'
               and item['reason'] == 'provider_settings_unreadable' for item in records)
    assert all(type(item['ts']) is float and type(item['pid']) is int for item in records)
    assert 'synthetic-private-detail' not in json.dumps(records)


def test_worker_keeps_unreadable_config_closed_without_work(carry_worker, monkeypatch, capsys):
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    reads, waits = [], []

    def load():
        reads.append(True)
        raise mcs_util.ProviderSettingsUnreadable('synthetic-private-detail')

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            state.alive = False

    monkeypatch.setattr(mcs_util, 'load_config', load)
    monkeypatch.setattr(extract_llm, 'run_pending', lambda *a, **kw: pytest.fail('unreadable config admitted'))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(backlog.time, 'sleep', sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert len(reads) == 2 and waits == [10, 10]
    assert state.events == [] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    holds = [item for item in records if item['event'] == 'cloud_backlog_deferred']
    assert len(holds) == 1 and holds[0]['reason'] == 'provider_settings_unreadable'
    assert type(holds[0]['ts']) is float and type(holds[0]['pid']) is int
    assert 'synthetic-private-detail' not in json.dumps(records)


@pytest.mark.parametrize('gate,code', [
    ('mode', 'cloud_mode_off'),
    ('profile', 'cloud_profile_unavailable'),
    ('global-paused', 'paused'),
    ('global-circuit', 'circuit_open'),
    ('global-unknown', 'cloud_blocked'),
    ('budget-daily_cap', 'daily_cap'),
    ('budget-unknown', 'cloud_blocked'),
    ('global-http_429', 'http_429'),
    ('global-auth_error', 'auth_error'),
    ('global-payment_required', 'payment_required'),
    ('global-contract_error', 'contract_error'),
    ('global-transport', 'transport'),
    ('budget-expired', 'expired'),
    ('budget-not_started', 'not_started'),
])
def test_worker_reports_each_wait_reason_once_per_change(carry_worker, monkeypatch, capsys, gate, code):
    import extract_llm
    state, _ = carry_worker
    if gate == 'mode':
        state.block = 'mode'
    elif gate == 'profile':
        monkeypatch.setattr(cloud_profile_contract, 'resolve_profile',
                            lambda *a, **kw: (None, ['config: synthetic-private-detail']))
    elif gate == 'global-paused':
        monkeypatch.setattr(extract_llm.cloud_policy, 'global_block_reason', lambda *a, **kw: 'paused')
    elif gate == 'global-circuit':
        monkeypatch.setattr(extract_llm.cloud_policy, 'global_block_reason', lambda *a, **kw: 'circuit_open')
    elif gate == 'global-unknown':
        monkeypatch.setattr(extract_llm.cloud_policy, 'global_block_reason',
                            lambda *a, **kw: 'synthetic-private-detail')
    elif gate.startswith('global-'):
        monkeypatch.setattr(extract_llm.cloud_policy, 'global_block_reason', lambda *a, **kw: code)
    elif gate in ('budget-daily_cap', 'budget-expired', 'budget-not_started'):
        monkeypatch.setattr(extract_llm.cloud_policy, 'budget_block_reason', lambda *a, **kw: code)
    else:
        monkeypatch.setattr(extract_llm.cloud_policy, 'budget_block_reason',
                            lambda *a, **kw: 'synthetic-private-detail')
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            state.alive = False

    monkeypatch.setattr(backlog.time, 'sleep', sleep)
    monkeypatch.setattr(extract_llm, 'run_pending', lambda *a, **kw: pytest.fail('blocked work ran'))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert waits == [10, 10] and state.events == [] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    holds = [item for item in records if item['event'] == 'cloud_backlog_deferred']
    assert len(holds) == 1 and holds[0]['reason'] == code
    assert type(holds[0]['ts']) is float and type(holds[0]['pid']) is int
    assert 'synthetic-private-detail' not in json.dumps(records)


def test_worker_budget_check_uses_the_purpose_limit(carry_worker, monkeypatch):
    """Without provider_profiles the budget judgement runs against the purpose's
    output limit (backlog: 8192), not the old 1600 fallback."""
    import cloud_policy
    state, _ = carry_worker
    calls = []

    def budget(ledger, settings, **kw):
        calls.append(kw)
        return "budget"

    def sleep(_):
        state.alive = False

    monkeypatch.setattr(cloud_policy, "budget_block_reason", budget)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert calls
    for call in calls:
        assert call["max_tokens"] == 8192
        assert call["selection"]["max_tokens"] == 8192


def test_startup_wait_exits_on_memory_loss_without_opening_ledger(monkeypatch):
    import extract_llm
    import ledger
    import writer_lock
    memory = iter([True, False])
    locks = []
    monkeypatch.setattr(backlog, "_parent", None)
    monkeypatch.setattr(backlog.os, "getppid", lambda: 991)
    monkeypatch.setattr(writer_lock, "updater_state", lambda: (False, 1))
    monkeypatch.setattr(extract_llm, "_context_memory_available", lambda: next(memory))
    monkeypatch.setattr(extract_llm_resident, '_context_memory_available', extract_llm._context_memory_available)
    monkeypatch.setattr(writer_lock, "acquire_run_lock", lambda: locks.append(True))
    monkeypatch.setattr(backlog.time, "sleep", lambda _: None)
    monkeypatch.setattr(ledger, "Ledger", lambda *a: pytest.fail("low memory opened ledger"))
    with legacy_cloud_routes():
        backlog.worker(991)
    assert locks == [True]


@pytest.mark.parametrize("capacity,index", [(0, 0), (1, 2)])
def test_low_memory_target_retires_idle_worker_without_work(carry_worker, monkeypatch, capacity, index):
    import extract_llm
    state, _ = carry_worker
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: capacity)
    monkeypatch.setattr(extract_llm, "run_pending", lambda *a, **kw: pytest.fail("retired worker started work"))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991, index=index)
    assert state.closed and state.events == []


def test_memory_target_tolerates_one_resident_worker(carry_worker, monkeypatch):
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    # Patient context off: the memory sample alone sets this worker's place.
    monkeypatch.setattr(mcs_util, "load_config", lambda: {
        "cloud_llm": {"mode": "on", "project_ids": [1]}, "extract": {"patient_context": {"enabled": False}}})
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: 1)

    def extract(*a, **kw):
        state.events.append("extract")
        state.alive = False
        return {"done": 1}

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991, index=1)
    assert state.closed and state.events == ["extract"]


def test_worker_waits_without_cloud_work_when_routes_closed(carry_worker, monkeypatch, capsys):
    """Live closed policy: no extract/semantic pass runs and no send is admitted."""
    import extract_llm
    import semantic_drain
    state, _ = carry_worker
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending",
                        lambda *a, **kw: pytest.fail("closed route admitted extract"))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, "run_due",
                        lambda *a, **kw: pytest.fail("closed route admitted semantic"))
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    backlog.worker(991)
    assert waits == [10, 10] and state.events == [] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    holds = [item for item in records
             if item.get('event') == 'cloud_backlog_deferred' and item.get('reason') == 'cloud_route_closed']
    assert len(holds) == 1


def test_indexed_worker_retires_when_routes_close(carry_worker, monkeypatch, capsys):
    """Live closed policy: an indexed worker retires instead of sending."""
    import extract_llm
    state, _ = carry_worker
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: 4)
    monkeypatch.setattr(extract_llm, "run_pending",
                        lambda *a, **kw: pytest.fail("closed route admitted extract"))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    backlog.worker(991, index=0)
    assert state.events == [] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert records[-1]['event'] == 'cloud_worker_retired'
    assert records[-1]['reason'] == 'cloud_route_closed'


def test_phase_progress_reports_fixed_stage_without_payload(monkeypatch, capsys):
    class Stopped:
        def __init__(self):
            self.waits = 0

        def wait(self, seconds):
            assert seconds == 60
            self.waits += 1
            return self.waits > 1

        def set(self):
            pass

    class Reporter:
        def __init__(self, *, target, daemon):
            assert daemon is True
            self.target = target

        def start(self):
            self.target()

        def join(self, timeout=None):
            assert timeout == 0.1
            pass

    monkeypatch.setattr(backlog.threading, "Event", Stopped)
    monkeypatch.setattr(backlog.threading, "Thread", Reporter)
    with backlog._phase_progress("semantic"):
        pass
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r['event'] for r in records] == ['cloud_backlog_phase', 'cloud_backlog_progress']
    assert all(r['phase'] == 'semantic' and type(r['ts']) is float and type(r['pid']) is int for r in records)
    assert records[1]['elapsed_s'] >= 0


def test_phase_progress_never_waits_indefinitely_for_blocked_log_output(monkeypatch):
    joins = []
    class BlockedReporter:
        def __init__(self, *, target, daemon):
            assert daemon is True
        def start(self):
            pass
        def join(self, timeout=None):
            assert timeout is not None and 0 < timeout <= 0.1
            joins.append(timeout)
    monkeypatch.setattr(backlog.threading, "Thread", BlockedReporter)
    with backlog._phase_progress("semantic"):
        pass
    assert joins == [0.1]


@pytest.mark.parametrize("value", [None, True, False, -1, float("nan"), float("inf"),
                                  float("-inf"), 10 ** 400, "synthetic-private-detail", [], {}])
def test_timing_observation_does_not_fabricate_unmeasured_seconds(value):
    record = cloud_backlog_codes._pass_timing_observation({
        "transport": {key: value for key in cloud_backlog_codes._TRANSPORT_SECONDS},
        "run_lock_lost_detail": {"kind": "llm", "transport_s": value,
                                 "reacquire_s": value, "window_s": value}})
    assert record["transport"] == dict.fromkeys(cloud_backlog_codes._TRANSPORT_SECONDS)
    assert record["run_lock_lost_detail"] == {
        "kind": "llm", "transport_s": None, "reacquire_s": None, "window_s": None}
    assert record["request_slot_wait_s"] is record["worker_rss_bytes"] is None
    assert "synthetic-private-detail" not in json.dumps(record, allow_nan=False)


def test_timing_observation_forwards_a_selection_lock_loss():
    detail = {"kind": "select", "transport_s": 41.0, "reacquire_s": 619.0,
              "window_s": 619.0, "job_id": "synthetic-private-detail"}
    record = cloud_backlog_codes._pass_timing_observation({"run_lock_lost_detail": detail})
    assert record["run_lock_lost_detail"] == {
        "kind": "select", "transport_s": 41.0, "reacquire_s": 619.0, "window_s": 619.0}


@pytest.mark.parametrize("detail", [None, [], True, {"kind": "synthetic-private-detail"},
                                   {"kind": ["llm"]}, {"kind": {"private": "detail"}}])
def test_timing_observation_filters_unknown_lock_loss_kind(detail):
    record = cloud_backlog_codes._pass_timing_observation({"run_lock_lost_detail": detail})
    assert record["run_lock_lost_detail"] is None
    assert record["transport"] == dict.fromkeys(cloud_backlog_codes._TRANSPORT_SECONDS)


def test_timing_observation_forwards_only_fixed_lock_hold_keys():
    record = cloud_backlog_codes._pass_timing_observation({
        "lock_hold": {"hold_max_s": 12.5, "hold_sum_s": 30.0, "hold_count": 3,
                      "private": "synthetic-private-detail"}})
    assert record["lock_hold"] == {"hold_max_s": 12.5, "hold_sum_s": 30.0,
                                   "hold_count": 3}
    assert "synthetic-private-detail" not in json.dumps(record)


@pytest.mark.parametrize("value", [None, True, -1, float("nan"), float("inf"),
                                  "synthetic-private-detail", [], {}])
def test_timing_observation_does_not_fabricate_lock_hold_seconds(value):
    record = cloud_backlog_codes._pass_timing_observation({
        "lock_hold": {"hold_max_s": value, "hold_sum_s": value, "hold_count": value}})
    assert record["lock_hold"] == {"hold_max_s": None, "hold_sum_s": None,
                                   "hold_count": None}
    assert "synthetic-private-detail" not in json.dumps(record, allow_nan=False)


@pytest.mark.parametrize("result", [{}, {"transport": {}}, {"lock_hold": None},
                                    {"lock_hold": []}, {"lock_hold": "synthetic-private-detail"}])
def test_timing_observation_omits_lock_hold_for_passes_without_it(result):
    # extract-side per-write passes and fd-less semantic passes carry no
    # lock_hold — the record must not fabricate the key either
    record = cloud_backlog_codes._pass_timing_observation(result)
    assert "lock_hold" not in record
    assert "synthetic-private-detail" not in json.dumps(record)


def test_worker_forwards_measured_semantic_timings_without_payload(carry_worker, monkeypatch, capsys):
    import extract_llm
    import semantic_drain
    state, _ = carry_worker
    measured = dict(zip(cloud_backlog_codes._TRANSPORT_SECONDS, (12.125, 7.5, 4, 0, 1.5, 0)))
    detail = {"kind": "jev", "transport_s": 3.25, "reacquire_s": 5, "window_s": 6}
    monkeypatch.setattr(extract_llm, "run_pending", lambda *a, **kw: {"done": 1})
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    hold = {"hold_max_s": 5.5, "hold_sum_s": 9.0, "hold_count": 2,
            "private": "synthetic-private-detail"}
    def semantic(*args, **kwargs):
        state.alive = False
        return {"done": 0, "transport": {**measured, "private": "synthetic-private-detail"},
                "lock_hold": dict(hold),
                "run_lock_lost_detail": {**detail, "project_id": "synthetic-private-detail",
                                         "error": "synthetic-private-detail"}}
    monkeypatch.setattr(semantic_drain, "run_due", semantic)
    with legacy_cloud_routes():
        backlog.worker(991)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    passes = [r for r in records if r["event"] == "cloud_backlog_pass"]
    assert len(passes) == 2 and state.closed
    assert [p["done_unit"] for p in passes] == ["messages", "jobs"]
    assert all(p["completion_basis"] ==
               "saved_work_units_not_patient_clinical_or_delivery_completion" for p in passes)
    assert passes[0]["transport"] == dict.fromkeys(cloud_backlog_codes._TRANSPORT_SECONDS)
    assert passes[0]["run_lock_lost_detail"] is None
    assert "lock_hold" not in passes[0]      # the extract pass emits none
    assert passes[1]["transport"] == measured
    assert passes[1]["run_lock_lost_detail"] == detail
    assert passes[1]["lock_hold"] == {k: hold[k] for k in cloud_backlog_codes._LOCK_HOLD_KEYS}
    assert passes[1]["transport_basis"] == "unlocked_call_wall_not_gpu_or_http_only"
    assert passes[1]["request_slot_wait_s"] is passes[1]["worker_rss_bytes"] is None
    assert "synthetic-private-detail" not in json.dumps(records, allow_nan=False)


def test_ocr_failure_yields_the_next_extract_turn_to_chat(carry_worker, monkeypatch):
    import attachment_inference
    import extract_llm
    import mcs_util

    state, _ = carry_worker
    old_config = mcs_util.load_config
    monkeypatch.setattr(mcs_util, 'load_config', lambda: {
        **old_config(), 'attachment_ocr': {'enabled': True}})

    def ocr(*args, **kwargs):
        state.events.append('ocr')
        if state.events.count('ocr') >= 2:
            state.alive = False
        raise OSError('synthetic OCR cursor unavailable')

    def chat(*args, **kwargs):
        state.events.append('extract')
        state.alive = False
        return {'done': 1}

    monkeypatch.setattr(attachment_inference, 'run_pending', ocr)
    monkeypatch.setattr(extract_llm, 'run_pending', chat)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == ['ocr', 'semantic', 'extract']
    assert state.closed


def test_worker_runs_only_message_extraction_while_the_backlog_is_reopened(carry_worker, monkeypatch, capsys):
    """A stopped semantic backlog keeps the reopened worker to stored messages: never a semantic turn."""
    import extract_llm
    import mcs_util
    import semantic_drain
    state, _ = carry_worker
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "window_start": "2026-11-01T00:00:00+09:00",
                         "window_budget_usd": 60, "reextract_backlog_until": "2999-01-01T00:00:00+09:00",
                         "semantic_backlog_until": None}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setenv(extract_llm.cloud_policy.BACKLOG_WORKER_ENV, "1")
    passes = []

    def extract(*a, **kw):
        passes.append(kw.get("cloud_only"))
        if len(passes) == 3:
            state.alive = False
        return {"done": 1}

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, "run_due",
                        lambda *a, **kw: pytest.fail("the semantic backlog is not reopened"))
    backlog.worker(991)
    assert passes == [True, True, True] and state.closed
    phases = [json.loads(line).get("phase") for line in capsys.readouterr().out.splitlines()
              if '"cloud_backlog_pass"' in line]
    assert phases == ["extract", "extract", "extract"]
    # past its end the worker waits like under the closed policy
    cfg["cloud_llm"]["reextract_backlog_until"] = "2026-11-02T00:00:00+09:00"
    state.alive, state.closed = True, False
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        state.alive = False

    monkeypatch.setattr(backlog.time, "sleep", sleep)
    monkeypatch.setattr(extract_llm, "run_pending", lambda *a, **kw: pytest.fail("expired window admitted extract"))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    backlog.worker(991)
    assert waits == [10] and state.closed


def test_worker_revisits_owned_attachment_pages_while_the_backlog_is_reopened(carry_worker, monkeypatch):
    """A closed new-send route still lets the reopened worker reach paid-page recovery."""
    import attachment_inference
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "window_start": "2026-11-01T00:00:00+09:00",
                         "window_budget_usd": 60, "reextract_backlog_until": "2999-01-01T00:00:00+09:00",
                         "semantic_backlog_until": None},
           "attachment_ocr": {"enabled": True}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setenv(extract_llm.cloud_policy.BACKLOG_WORKER_ENV, "1")
    ocr_calls = []

    def ocr(*args, **kwargs):
        ocr_calls.append(kwargs.get("stage"))
        return {"done": 0, "deferred": 0}

    def extract(*args, **kwargs):
        state.alive = False
        return {"done": 1}

    monkeypatch.setattr(attachment_inference, "run_pending", ocr)
    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, "run_pending", extract_llm.run_pending)
    backlog.worker(991)
    assert ocr_calls == ["cloud"] and state.closed


def test_worker_runs_only_semantic_when_only_its_window_is_open(carry_worker, monkeypatch):
    import extract_llm
    import mcs_util
    import semantic_drain
    state, _ = carry_worker
    cfg = {"semantic": {"judge": "jev"},
           "cloud_llm": {"mode": "on", "project_ids": [1], "provider": "anthropic",
                         "semantic_backlog_until": "2999-01-01T00:00:00+09:00", "reextract_backlog_until": None,
                         "daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
                         "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setenv(extract_llm.cloud_policy.BACKLOG_WORKER_ENV, "1")
    monkeypatch.setattr(extract_llm, "run_pending", lambda *a, **kw: pytest.fail("reextract window is closed"))
    monkeypatch.setattr(extract_llm_resident, "run_pending", extract_llm.run_pending)

    def semantic(*args, **kwargs):
        state.events.append("semantic")
        state.alive = False
        return {"done": 1}

    monkeypatch.setattr(semantic_drain, "run_due", semantic)
    monkeypatch.setattr(backlog.time, "sleep", lambda delay: pytest.fail("the open semantic turn must not idle"))
    backlog.worker(991)
    assert state.events == ["semantic"] and state.closed


def test_indexed_worker_retires_when_the_window_is_open_but_the_route_is_not(carry_worker, monkeypatch, capsys):
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    monkeypatch.setattr(mcs_util, "load_config", lambda: _CONTEXT_ONLY_WINDOW)
    monkeypatch.setenv(extract_llm.cloud_policy.BACKLOG_WORKER_ENV, "1")
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: 4)
    monkeypatch.setattr(extract_llm, "run_pending",
                        lambda *a, **kw: pytest.fail("closed route admitted extract"))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    backlog.worker(991, index=0)
    assert state.events == [] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert records[-1] == {**records[-1], "event": "cloud_worker_retired", "reason": "cloud_route_closed"}


def test_indexed_worker_gives_its_place_back_while_its_pool_would_not_start_it(carry_worker, monkeypatch, capsys):
    # A spend hold inside an open window: the worker settles nothing more and leaves the
    # shared target to the context children; its pool starts it again once it admits.
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    window = {"cloud_llm": {**_CONTEXT_ONLY_WINDOW["cloud_llm"], "routes": ["patient_context", "reextract"]}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: window)
    monkeypatch.setenv(extract_llm.cloud_policy.BACKLOG_WORKER_ENV, "1")
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: 4)
    gate = []
    monkeypatch.setattr(cloud_backlog_pool, "backlog_admits", lambda *a: gate.append(a[1] is window) or False)
    monkeypatch.setattr(extract_llm, "run_pending",
                        lambda *a, **kw: pytest.fail("a closed pool gate admitted extract"))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    backlog.worker(991, index=0)
    assert gate == [True] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert records[-1] == {**records[-1], "event": "cloud_worker_retired", "reason": "cloud_blocked"}


@pytest.mark.parametrize('done,expected', [
    ([0] * 8, [2, 4, 8, 16, 30, 30, 30, 30]),
    ([0, 0, 0, 1, 0, 0], [2, 4, 8, 2, 4]),
])
def test_empty_passes_back_off_to_a_bounded_idle_wait(carry_worker, monkeypatch, done, expected):
    """Passes that save nothing double the wait before the next one up to the cap;
    saved work resets it, so new work is picked up within the cap."""
    import extract_llm
    import semantic_drain
    import writer_lock
    state, _ = carry_worker
    waits, polls = [], []
    results = list(done)

    def run(*args, **kwargs):
        if len(results) == 1:
            state.alive = False
        return {'done': results.pop(0)}

    real_poll = writer_lock.poll_run_lock

    def poll(*args, **kwargs):
        polls.append(kwargs.get('fence_every_s', 1.0))
        return real_poll(*args, **kwargs)

    monkeypatch.setattr(extract_llm, 'run_pending', run)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, 'run_due', run)
    monkeypatch.setattr(writer_lock, 'poll_run_lock', poll)
    monkeypatch.setattr(backlog.time, 'sleep', waits.append)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert waits == expected
    assert max(waits) <= backlog._IDLE_MAX_S
    # the semantic turn's lock wait keeps the shared fence cadence (no source walk per poll)
    assert polls and all(cadence >= 1.0 for cadence in polls)


@pytest.mark.parametrize('waiting', [False, True])
def test_semantic_turn_takes_the_run_lock_only_for_a_waiting_job(carry_worker, tmp_path, monkeypatch, capsys, waiting):
    """Before the check every idle semantic turn queued for the run lock and only then found no job."""
    import extract_llm
    import semantic_drain
    import writer_lock
    state, _ = carry_worker
    acquisitions = []

    def acquire():
        acquisitions.append(True)
        return os.open(tmp_path / 'lock', os.O_CREAT | os.O_RDWR, 0o600)

    def sleep(_):
        state.alive = False

    def semantic(*args, **kwargs):
        state.events.append('semantic')
        state.alive = False
        return {'done': 1}

    monkeypatch.setattr(writer_lock, 'acquire_run_lock', acquire)
    monkeypatch.setattr(extract_llm, 'run_pending', lambda *a, **kw: {'done': 1})
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, 'idle_cloud_pass',
                        lambda *a: None if waiting else {'done': 0, 'deferred': 0, 'selected': 0})
    monkeypatch.setattr(semantic_drain, 'run_due', semantic)
    monkeypatch.setattr(backlog.time, 'sleep', sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert len(acquisitions) == (2 if waiting else 1)      # the first one opens the ledger
    assert state.events == (['semantic'] if waiting else [])
    passes = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    passes = [item for item in passes if item['event'] == 'cloud_backlog_pass']
    assert [item['phase'] for item in passes] == ['extract', 'semantic'] and state.closed


_LASTING = {'done': 0, 'deferred': 1, 'selected': 1, 'send_stops': {'monthly_cap': 1}, 'stops_held': 1}
_FIXED = {**_LASTING, 'send_stops': {'provider_failover': 1}}        # a unit that stays with its provider
_MOVES = {**_FIXED, 'stops_held': 0}                                 # new work another provider may take
_HELD = {'done': 0, 'deferred': 0, 'selected': 0, 'cloud_held': 2}
_DAILY = {'done': 0, 'deferred': 1, 'selected': 1, 'send_stops': {'daily_cap': 1}}
_EMPTY = {'done': 0, 'deferred': 0, 'selected': 0}


def _observe_selection(ledger):
    """A synthetic selector reports the actual history row before returning its result."""
    import cloud_history_scope
    import cloud_inference
    import mcs_util
    cfg = mcs_util.load_config()
    cloud_history_scope.selection_row(ledger.db, owner=ledger, cfg=cfg,
                                      settings=cloud_inference.resolve_cloud_settings(cfg))


def _idle_clock(monkeypatch):
    """Advance the worker's monotonic clock with its requested sleeps."""
    waits = []
    monkeypatch.setattr(backlog, "time", SimpleNamespace(
        monotonic=lambda: sum(waits), time=backlog.time.time, sleep=waits.append))
    return waits


@pytest.mark.parametrize('results,expected', [
    ([_HELD] * 9, [2, 4, 8, 16, 32, 64, 128, 256, 300]),
    ([_LASTING] * 6, [2, 4, 8, 16, 30, 30]),                     # another row may still be served
    ([_FIXED] * 6, [2, 4, 8, 16, 30, 30]),
    ([_LASTING, _HELD] * 4 + [_HELD], [2, 4, 8, 16, 30, 30, 30, 30, 60]),
    ([{**_HELD, 'cloud_selection_incomplete': True}] * 6, [2, 4, 8, 16, 30, 30]),
    ([_MOVES] * 6, [2, 4, 8, 16, 30, 30]),
    ([_DAILY] * 6, [2, 4, 8, 16, 30, 30]),                       # clears by itself: the ordinary cap
    ([_HELD] * 6 + [_EMPTY, _HELD], [2, 4, 8, 16, 32, 64, 128, 128]),
    ([_HELD] * 6 + [_DAILY, _DAILY], [2, 4, 8, 16, 32, 64, 30, 30]),
    ([_HELD] * 6 + [_LASTING, _LASTING], [2, 4, 8, 16, 32, 64, 30, 30]),
    ([_HELD] * 6 + [{'done': 1}, _HELD], [2, 4, 8, 16, 32, 64, 2]),
    # extract and semantic turns alternate: the wait stays long while the other turn still has held
    # rows, and returns to the ordinary cap once neither has
    ([_HELD] * 6 + [_EMPTY] * 3, [2, 4, 8, 16, 32, 64, 128, 30, 30]),
    ([_EMPTY] * 7, [2, 4, 8, 16, 30, 30, 30]),
])
def test_only_held_rows_left_lengthen_the_idle_wait(carry_worker, monkeypatch, capsys, results, expected):
    import extract_llm
    import semantic_drain
    state, _ = carry_worker
    left = list(results)

    def run(*args, **kwargs):
        _observe_selection(args[0])
        if len(left) == 1:
            state.alive = False
        return dict(left.pop(0))

    monkeypatch.setattr(extract_llm, 'run_pending', run)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, 'run_due', run)
    real, steps = backlog._idle_step, []

    def step(*args):
        steps.append(real(*args))
        return steps[-1]

    monkeypatch.setattr(backlog, '_idle_step', step)
    waits = _idle_clock(monkeypatch)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert [wait for wait, _next in steps] == expected
    assert max(waits) <= backlog._IDLE_MAX_S                     # the parent and the update are checked between
    passes = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    passes = [item for item in passes if item['event'] == 'cloud_backlog_pass']
    assert [item.get('send_stops') for item in passes] == [item.get('send_stops') for item in results]
    assert [item.get('cloud_held') for item in passes] == [item.get('cloud_held') for item in results]


@pytest.mark.parametrize("blocked,expected_tail", [
    ("disabled", [30, 30, 30]),
    ("lock", [128, 30, 30]),
    ("admission", [128, 30, 30]),
])
def test_a_turn_that_stops_running_cannot_extend_the_wait_indefinitely(
        carry_worker, monkeypatch, blocked, expected_tail):
    """Disabling a route clears its hold immediately. Skipping it cannot renew the hold."""
    import extract_llm
    import semantic_drain
    import writer_lock
    state, _ = carry_worker
    left, pauses = [_HELD] * 6 + [_EMPTY] * 3, []
    step = backlog._idle_step

    def run(*args, **kwargs):
        _observe_selection(args[0])
        if len(left) == 1:
            state.alive = False
        return dict(left.pop(0))

    def observe(*args):
        pause, next_wait = step(*args)
        pauses.append(pause)
        return pause, next_wait

    # Both turns initially run. Then semantic no longer runs and extraction has nothing to do.
    if blocked == "disabled":
        monkeypatch.setattr(cloud_backlog_pool, "backlog_routes",
                            lambda *a, **kw: ("reextract", "semantic_backlog") if len(left) > 3 else ("reextract",))
    elif blocked == "lock":
        lock = writer_lock.acquire_run_lock
        monkeypatch.setattr(writer_lock, "acquire_run_lock", lambda: lock() if len(left) > 3 else None)
    else:
        admit = cloud_backlog_pool._backlog_admission
        monkeypatch.setattr(cloud_backlog_pool, "_backlog_admission", lambda *args: (
            (None, "monthly_cap") if len(left) <= 3 and args[-1] == "semantic_backlog" else admit(*args)))
    monkeypatch.setattr(extract_llm, "run_pending", run)
    monkeypatch.setattr(extract_llm_resident, "run_pending", run)
    monkeypatch.setattr(semantic_drain, "run_due", run)
    monkeypatch.setattr(backlog, "_idle_step", observe)
    _idle_clock(monkeypatch)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert not left and pauses == [2, 4, 8, 16, 32, 64, *expected_tail]


def test_a_semantic_turn_that_cannot_take_the_run_lock_ends_the_long_wait(carry_worker, monkeypatch):
    """A semantic job may wait behind a busy run lock: held rows of the extract turn do not keep
    the five-minute wait then."""
    import extract_llm
    import semantic_drain
    import writer_lock
    state, _ = carry_worker
    left, steps = [_HELD] * 12, []
    lock, real = writer_lock.acquire_run_lock, backlog._idle_step

    def run(*args, **kwargs):
        _observe_selection(args[0])
        if len(left) == 1:
            state.alive = False
        return dict(left.pop(0))

    def step(*args):
        steps.append(real(*args))
        return steps[-1]

    monkeypatch.setattr(extract_llm, 'run_pending', run)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, 'run_due', run)
    # after six passes a semantic job keeps waiting (idle_cloud_pass stays None) behind a busy lock
    monkeypatch.setattr(writer_lock, 'acquire_run_lock', lambda: lock() if len(left) > 6 else None)
    monkeypatch.setattr(backlog, '_idle_step', step)
    _idle_clock(monkeypatch)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert not left and [wait for wait, _next in steps] == [2, 4, 8, 16, 32, 64, 128, 30, 30, 30, 30, 30]


def test_backlog_observes_the_scope_of_each_real_selection(carry_worker, monkeypatch):
    import extract_llm_selection
    import semantic_due_selection
    import semantic_transport
    _, owner = carry_worker
    cfg, settings = {"semantic": {"project_ids": [1]}}, {"provider": "anthropic"}
    seen = []
    owner._observe_backlog_scope = lambda row, config, resolved: seen.append((row[0], config, resolved))

    def history():
        with owner.db:
            return owner.db.execute("INSERT INTO artifacts(kind,content) VALUES('cloud_history_scope','{}')").lastrowid

    first = history()
    extract_llm_selection._cloud_priority_identity(owner.db, settings, None, None, False, False, False,
                                                   owner=owner, raw_cfg=cfg)
    second = history()
    monkeypatch.setattr(semantic_due_selection, "load_config", lambda: cfg)
    monkeypatch.setattr(semantic_transport, "cloud_lane_admission", lambda *a, **kw: SimpleNamespace(
        open=True, settings=settings, semantic=cfg["semantic"]))
    monkeypatch.setattr(semantic_due_selection, "_cloud_selection_page", lambda *a: [])
    semantic_due_selection._select_cloud_due(owner, "backlog", (), False, 1, isolated=True)
    assert seen == [(first, cfg, settings), (second, cfg, settings)]


@pytest.mark.parametrize("change,tail", [
    ("stable", [810]), ("slow", [811]), ("history", [540]), ("during_selection", [540]),
    ("scope", [540]), ("provider", [540]), ("unreadable", [540, 570]),
    ("expired", [810, 840]), ("missing", [540, 570]), ("short_boundary", [30, 60]),
    ("off", []), ("memory", []), ("budget", []), ("update_during_read", []),
])
def test_long_idle_rechecks_only_until_the_deadline(carry_worker, monkeypatch, change, tail):
    import sqlite3
    import cloud_history_scope
    import cloud_inference
    import extract_llm
    import mcs_util
    import semantic_drain
    state, ledger = carry_worker
    now, turns, checks = 0, [], []
    starts = [0, 2, 6, 14] if change == "short_boundary" else [0, 2, 6, 14, 30, 62, 126, 254, 510]
    real_read = cloud_history_scope.selection_row

    def history():
        with ledger.db:
            ledger.db.execute("INSERT INTO artifacts(kind,content) VALUES('cloud_history_scope','{}')")

    def read(db, **kw):
        nonlocal now
        if not kw.get("owner"):
            checks.append(now)
            if change == "unreadable" and now == 540:
                raise sqlite3.OperationalError("synthetic")
            if change == "update_during_read" and now == 540:
                state.generation = (True, 2)
            if change == "slow" and now == 780:
                now += 31
        return real_read(db, **kw)

    def sleep(seconds):
        nonlocal now
        assert 0 < seconds <= 30 and now < 1200
        now += seconds
        if (change == "history" and now == 540) or (change == "expired" and now == 810):
            history()

    def run(*args, **kwargs):
        turns.append(now)
        if not (change == "missing" and now == 510):
            _observe_selection(ledger)
        if len(turns) == len(starts) and change in ("during_selection", "short_boundary"):
            history()
        if len(turns) > len(starts):
            state.alive = len(turns) < len(starts) + len(tail)
            return dict(_EMPTY)
        return dict(_HELD)

    monkeypatch.setattr(backlog, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now, sleep=sleep))
    monkeypatch.setattr(cloud_history_scope, "selection_row", read)
    monkeypatch.setattr(mcs_util, "load_config", lambda: {
        "semantic": {"project_ids": [2] if change == "scope" and now >= 540 else [1]}})
    monkeypatch.setattr(cloud_inference, "resolve_cloud_settings", lambda cfg: {
        "mode": "off" if change == "off" and now >= 540 else "on", "max_concurrency": 4,
        "provider": "openai" if change == "provider" and now >= 540 else "anthropic"})
    monkeypatch.setattr(cloud_backlog_pool, "backlog_routes", lambda *a, **kw: ("reextract", "semantic_backlog"))
    monkeypatch.setattr(cloud_backlog_pool, "_backlog_admission", lambda *a: (None, None))
    monkeypatch.setattr(cloud_backlog_pool, "capacity_reduced", lambda *a: change == "memory" and now >= 540)
    monkeypatch.setattr(cloud_backlog_pool, "backlog_admits", lambda *a: change != "budget" or now < 540)
    monkeypatch.setattr(extract_llm, "cloud_backlog_admissions", lambda *a: None)
    monkeypatch.setattr(extract_llm, "run_pending", run)
    monkeypatch.setattr(semantic_drain, "idle_cloud_pass", run)
    backlog.worker(991, index=0)
    assert turns == starts + tail and state.closed
    assert not set(checks).intersection(starts)
    assert all(t >= 60 and t < 810 for t in checks)
    if change == "stable":
        assert [t for t in checks if t > 510] == list(range(540, 810, 30))


def test_a_long_idle_wait_ends_with_the_parent(carry_worker, monkeypatch):
    import extract_llm
    state, _ = carry_worker
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        state.alive = False

    monkeypatch.setattr(extract_llm, 'run_pending', lambda *a, **kw: dict(_LASTING))
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(backlog, '_idle_step', lambda *args: (300.0, 300.0))
    monkeypatch.setattr(backlog.time, 'sleep', sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert waits == [30] and state.closed


def test_pass_record_reports_only_fixed_send_stop_codes():
    record = backlog._backlog_pass_observation(
        {'send_stops': {'monthly_cap': 2, 'synthetic-private-detail': 1}, 'cloud_held': 0},
        extract=True, exit_settle=True)
    assert record['send_stops'] == {'monthly_cap': 2} and 'cloud_held' not in record


def test_worker_started_emits_short_source_digest_instead_of_full_dict(carry_worker, monkeypatch):
    import extract_llm
    state, _ = carry_worker
    state.alive = False
    events = []
    monkeypatch.setattr(backlog, "_event", lambda name, **fields: events.append((name, fields)))
    monkeypatch.setattr(extract_llm, "_LOADED_SOURCE_DIGESTS", {"a.py": "1" * 64, "b.py": "2" * 64})
    backlog.worker(991)
    started = [fields for name, fields in events if name == "cloud_worker_started"]
    assert len(started) == 1
    assert "source_digests" not in started[0]
    assert len(started[0]["source_digest"]) == 64
    assert started[0]["source_count"] == 2
