"""Synthetic checks of how a cloud worker settles paid work it carries, before waiting or exiting."""
import extract_llm_resident
import extract_llm_runner
import os
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

import cloud_backlog as backlog
import cloud_backlog_pool
import cloud_policy
import ledger as ledger_module
import mcs_util
# Individual cloud routes are closed; worker pass mechanics below are dormant-path.
from test_cloud_response_recovery import legacy_cloud_routes
from cloud_backlog_testkit import _REAL_LEDGER
from cloud_backlog_testkit import _single_semantic_lock_poll as _single_semantic_lock_poll  # noqa: F401
from cloud_backlog_testkit import carry_worker as carry_worker  # noqa: F401
from cloud_backlog_testkit import installed_pool_log_helper as installed_pool_log_helper  # noqa: F401

_REAL_BUDGET_BLOCK_REASON = cloud_policy.budget_block_reason


@pytest.mark.parametrize('blocked_turns', [1, 2])
def test_semantic_lock_contention_yields_and_revisits(carry_worker, tmp_path, monkeypatch, capsys, blocked_turns):
    import extract_llm
    import semantic_drain
    import writer_lock
    state, _ = carry_worker
    acquisitions, waits = [], []

    def acquire():
        acquisitions.append(True)
        if 2 <= len(acquisitions) <= 1 + blocked_turns * 3:
            return None
        # A broken unbounded retry must terminate the test without extra work.
        if len(acquisitions) > 2 + blocked_turns * 3:
            state.alive = False
            return None
        return os.open(tmp_path / 'lock', os.O_CREAT | os.O_RDWR, 0o600)

    def extract(*args, **kwargs):
        state.events.append('extract')
        return {'done': 1}

    def semantic(*args, **kwargs):
        state.events.append('semantic')
        state.alive = False
        return {'done': 1}

    monkeypatch.setattr(writer_lock, 'acquire_run_lock', acquire)
    monkeypatch.setattr(extract_llm, 'run_pending', extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, 'run_due', semantic)
    monkeypatch.setattr(backlog.time, 'sleep', waits.append)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == ['extract'] * (blocked_turns + 1) + ['semantic']
    assert len(acquisitions) == 2 + blocked_turns * 3
    assert waits == [1] * (blocked_turns * 3)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    yields = [r for r in records if r.get('reason') == 'writer_lock_yield']
    assert len(yields) == blocked_turns and all(r['phase'] == 'semantic' for r in yields)
    assert state.closed


@pytest.mark.parametrize('fence', ['parent', 'generation'])
def test_semantic_lock_yield_rechecks_fence_before_extract(carry_worker, tmp_path, monkeypatch, fence):
    import extract_llm
    import semantic_drain
    import writer_lock
    state, _ = carry_worker
    acquisitions, waits = [], []

    def acquire():
        acquisitions.append(True)
        return (os.open(tmp_path / 'lock', os.O_CREAT | os.O_RDWR, 0o600)
                if len(acquisitions) == 1 else None)

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            if fence == 'parent':
                state.alive = False
            else:
                state.generation = (False, 2)

    monkeypatch.setattr(writer_lock, 'acquire_run_lock', acquire)
    monkeypatch.setattr(extract_llm, 'run_pending',
                        lambda *a, **kw: state.events.append('extract') or {'done': 1})
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(semantic_drain, 'run_due', lambda *a, **kw: pytest.fail('stale semantic work'))
    monkeypatch.setattr(backlog.time, 'sleep', sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == ['extract'] and waits == [1, 1, 1]
    assert state.closed


@pytest.mark.parametrize("block", ["stop", "budget", "mode"])
def test_worker_settles_paid_carry_before_no_new_send_gate(carry_worker, monkeypatch, block):
    import extract_llm
    state, fake_ledger = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.events.append("extract")
        state.block = block
        state.received = (ledger, list(kw["carry"]))
        return {"done": 1, "carry": [item]}

    def settle(ledger, carry, **kw):
        state.events.append("settle")
        assert ledger is fake_ledger and carry == [item]
        assert kw["final"] is False and kw["fence"] == (False, 1)
        assert kw["preserve_on_fence_loss"] is True and kw["deadline"] > 0
        carry.clear()
        return {"done": 1, "held_prior": 0, "deferred": 0}, 1, set()

    def sleep(_):
        if state.block:
            state.events.append("blocked")
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == ["extract", "settle", "blocked"]
    assert state.received == (fake_ledger, [])
    assert state.closed



def test_blocked_primary_ordered_resolution_stops_worker_before_run_pending(carry_worker, monkeypatch, capsys, tmp_path):
    """The connection point: a real ordered resolution drives the worker's wait.

    Both providers configured, primary over its cap, secondary clean: the
    worker's own resolve_profile(ordered=True) keeps the primary contract and
    the primary-specific reason is what the wait reports — work never enters
    run_pending, so no reservation and no POST can happen."""
    import cloud_policy
    import extract_llm
    state, _ = carry_worker
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "provider": "anthropic",
                         "provider_order": ["anthropic", "openai"],
                         "daily_cost_limit_usd": 80, "monthly_cost_limit_usd": 80,
                         "provider_budgets": {"anthropic": {
                             "daily_cost_limit_usd": 0, "monthly_cost_limit_usd": 0}}}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setattr(mcs_util, "DB", str(tmp_path / "real-ledger.db"))
    monkeypatch.setattr(ledger_module, "Ledger", _REAL_LEDGER)
    monkeypatch.setattr(extract_llm.cloud_policy, "budget_block_reason", _REAL_BUDGET_BLOCK_REASON)
    monkeypatch.setattr(cloud_policy, "pricing_valid", lambda *a, **kw: True)
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            state.alive = False

    monkeypatch.setattr(backlog.time, "sleep", sleep)
    monkeypatch.setattr(extract_llm, "run_pending", lambda *a, **kw: pytest.fail("blocked work ran"))
    monkeypatch.setattr(extract_llm_resident, "run_pending", extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991)
    # state.closed belongs to the fixture's fake ledger; the real one closes
    # without touching it. The connection under test is the wait shape.
    assert waits == [10, 10] and state.events == []
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    holds = [item for item in records if item["event"] == "cloud_backlog_deferred"]
    assert len(holds) == 1 and holds[0]["reason"] == "provider_daily_cap_unreachable"


def test_worker_limits_pinned_resume_to_admitted_rows(carry_worker, monkeypatch):
    import attachment_inference
    import extract_llm
    state, _ = carry_worker
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1]}, "attachment_ocr": {"enabled": True}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setattr(cloud_backlog_pool, "_backlog_admission", lambda *args: ({17, 18}, None))
    monkeypatch.setattr(extract_llm, "cloud_backlog_admissions", lambda *args: {17, 19})
    monkeypatch.setattr(attachment_inference, "run_pending", lambda *a, **kw: pytest.fail("OCR ran"))

    def resume(led, **kwargs):
        state.events.append(kwargs["admitted_ids"])
        if len(state.events) == 2:
            state.alive = False
        return {"done": 1}

    monkeypatch.setattr(extract_llm, "run_pending", resume)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == [{17}, {17}]


def test_worker_keeps_paid_carry_when_extract_return_omits_carry(carry_worker, monkeypatch):
    import extract_llm
    state, fake_ledger = carry_worker
    item = object()
    seen = []

    def extract(ledger, **kw):
        state.block = "stop"
        seen.append(kw["carry"])
        state.carry = kw["carry"]
        state.carry.append(item)
        return {"done": 1}

    def settle(ledger, carry, **kw):
        assert ledger is fake_ledger and carry is state.carry and carry == [item]
        state.events.append("settle")
        carry.clear()
        return {"done": 0, "held_prior": 0, "deferred": 0}, 0, set()

    def sleep(_):
        if state.block:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert len(seen) == 1 and seen[0] is state.carry
    assert state.events == ["settle"]
    assert state.carry == [] and state.closed


@pytest.mark.parametrize('reasons,expected', [
    ({'deadline': 1, 'busy': 1, 'synthetic-private-detail': 8}, {'deadline': 1, 'busy': 1}),
    ({'deadline': 1, 'synthetic-private-detail': 1}, {'unclassified': 2}),
    ({'quality_checkpoint_unverified': 1, 'busy': 1},
     {'quality_checkpoint_unverified': 1, 'busy': 1}),
])
def test_worker_does_not_settle_old_carry_after_update_fence(
        carry_worker, monkeypatch, capsys, reasons, expected):
    import extract_llm
    state, _ = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.generation = (False, 2)
        state.carry = kw["carry"]
        state.carry.append(item)
        return {"done": 0, "deferred": 2, "defer_reasons": reasons,
                "updated": True, "private": "synthetic-private-detail"}

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", lambda *a, **kw: state.events.append("settle"))
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == [] and state.carry == [item] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    passes = [item for item in records if item['event'] == 'cloud_backlog_pass']
    assert len(passes) == 1
    assert passes[0]['updated'] is True and passes[0]['deferred'] == 2
    assert passes[0]['defer_reasons'] == expected
    assert 'synthetic-private-detail' not in json.dumps(records)


def test_worker_reports_carry_settlement_with_fixed_reasons(carry_worker, monkeypatch, capsys):
    import extract_llm
    state, _ = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.memory = False
        state.carry = [item]
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        assert kw["report"] is False
        carry.clear()
        return {"done": 2, "held_prior": 1, "deferred": 3,
                "defer_reasons": {"update_fence": 2, "synthetic-private-detail": 1}}, 3, set()

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    with legacy_cloud_routes():
        backlog.worker(991)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    settled = [r for r in records if r['event'] == 'cloud_carry_settled']
    assert len(settled) == 1
    assert {k: settled[0][k] for k in ('carried', 'kept', 'done', 'held_prior', 'deferred', 'defer_reasons')} == {
        'carried': 1, 'kept': 0, 'done': 2, 'held_prior': 1, 'deferred': 3, 'defer_reasons': {'update_fence': 2}}
    assert 'synthetic-private-detail' not in json.dumps(records)


def test_worker_attempts_paid_carry_before_low_memory_exit(carry_worker, monkeypatch):
    import extract_llm
    state, fake_ledger = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.memory = False
        state.carry = [item]
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        assert ledger is fake_ledger and carry == [item]
        assert kw["final"] is False and kw["fence"] == (False, 1)
        assert kw["preserve_on_fence_loss"] is True and kw["deadline"] > 0
        state.events.append("settle")
        carry.clear()
        return {"done": 1, "held_prior": 0, "deferred": 0}, 1, set()

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == ["settle"] and state.carry == [] and state.closed


def test_worker_retries_retained_paid_carry_before_starting_more_work(carry_worker, monkeypatch):
    import extract_llm
    state, _ = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.events.append("extract")
        state.carry = [item]
        state.block = "stop"
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        assert carry is state.carry and carry == [item]
        state.events.append("settle")
        if state.events.count("settle") == 3:
            carry.clear()
        return {"done": 0, "held_prior": 0, "deferred": 0}, 0, set()

    def sleep(seconds):
        if seconds == 10:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == ["extract", "settle", "settle", "settle"]
    assert state.carry == [] and state.closed


def test_worker_retries_same_paid_carry_after_temporary_sqlite_lock(carry_worker, monkeypatch):
    import extract_llm
    state, fake_ledger = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.events.append("extract")
        state.carry = [item]
        state.block = "stop"
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        assert ledger is fake_ledger and carry is state.carry and carry == [item]
        assert kw["final"] is False and kw["fence"] == (False, 1)
        assert kw["preserve_on_fence_loss"] is True and kw["deadline"] > 0
        state.events.append("settle")
        if state.events.count("settle") == 1:
            raise sqlite3.OperationalError("database is locked")
        carry.clear()
        return {"done": 1, "held_prior": 0, "deferred": 0}, 1, set()

    def sleep(_):
        if state.carry == []:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert state.events == ["extract", "settle", "settle"]
    assert state.carry == [] and state.closed


@pytest.mark.parametrize('settled', [
    {"done": 1, "held_prior": 0, "deferred": 0},
    {"done": 0, "held_prior": 0, "deferred": 1, "defer_reasons": {"update_fence": 1}},
    {"done": 0, "held_prior": 1, "deferred": 1, "defer_reasons": {"lease_renewal_failed": 1}},
])
def test_worker_records_carry_results_settled_outside_run_pending(
        carry_worker, monkeypatch, capsys, settled):
    """Results the worker's own settle saves or releases outside run_pending are
    recorded as a cloud_carry_settled event; they are not added to pass.done."""
    import extract_llm
    state, fake_ledger = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.block = "stop"
        state.carry = kw["carry"]
        state.carry.append(item)
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        assert ledger is fake_ledger and carry == [item]
        carry.clear()
        return dict(settled), settled.get("done", 0), set()

    def sleep(_):
        if state.block:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    events = [record for record in records if record['event'] == 'cloud_carry_settled']
    assert len(events) == 1
    assert events[0]['trigger'] == 'loop' and events[0]['done_unit'] == 'messages'
    assert {key: events[0][key] for key in ('done', 'held_prior', 'deferred', 'defer_reasons')} == {
        'done': settled.get('done', 0), 'held_prior': settled.get('held_prior', 0),
        'deferred': settled.get('deferred', 0),
        'defer_reasons': settled.get('defer_reasons') or {}}
    passes = [record for record in records if record['event'] == 'cloud_backlog_pass']
    assert [record['done'] for record in passes] == [1]


def test_worker_carry_settle_without_results_emits_no_event(carry_worker, monkeypatch, capsys):
    """A settle that saves or releases nothing writes no event."""
    import extract_llm
    state, _ = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.block = "stop"
        state.carry = kw["carry"]
        state.carry.append(item)
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        carry.clear()
        return {"done": 0, "held_prior": 0, "deferred": 0, "defer_reasons": {}}, 0, set()

    def sleep(_):
        if state.block:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    with legacy_cloud_routes():
        backlog.worker(991)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [record for record in records if record['event'] == 'cloud_carry_settled'] == []


def test_worker_exit_settle_records_its_results(carry_worker, monkeypatch, capsys):
    """Deferred results still held when the worker exits are settled — and recorded —
    once more with trigger 'exit'."""
    import extract_llm
    state, _ = carry_worker
    item = object()

    def extract(ledger, **kw):
        state.memory = False
        state.carry = [item]
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        return {"done": 0, "held_prior": 0, "deferred": len(carry),
                "defer_reasons": {"write_unavailable": len(carry)}}, 0, set()

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    with legacy_cloud_routes():
        backlog.worker(991)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    events = [record for record in records if record['event'] == 'cloud_carry_settled']
    assert [record['trigger'] for record in events] == ['loop', 'exit']
    assert all(record['deferred'] == 1 and record['defer_reasons'] == {"write_unavailable": 1}
               for record in events)


def test_worker_retires_only_after_paid_carry_settles(carry_worker, monkeypatch, capsys):
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 4},
           "extract": {"patient_context": {"enabled": False}}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: 4)
    item = object()

    def extract(ledger, **kwargs):
        state.events.append("extract")
        cfg["cloud_llm"]["max_concurrency"] = 1
        state.carry = [item]
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kwargs):
        assert carry == [item]
        state.events.append("settle")
        carry.clear()
        return {"done": 0, "held_prior": 0, "deferred": 0}, 0, set()

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    with legacy_cloud_routes():
        backlog.worker(991, index=2)
    assert state.events == ["extract", "settle"] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert records[-1]['event'] == 'cloud_worker_retired'
    assert records[-1]['reason'] == 'capacity_reduced'


@pytest.mark.parametrize("index,context_on,retires", [
    (3, True, True), (2, True, True),   # the context share takes two of four places back
    (1, True, False),
    (3, False, False),                  # with patient context off the whole target stays
])
def test_worker_gives_back_the_places_of_the_context_share(carry_worker, monkeypatch, capsys,
                                                           index, context_on, retires):
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 4},
           "extract": {"patient_context": {"enabled": context_on}}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: 4)

    def extract(ledger, **kwargs):
        state.events.append("extract")
        state.alive = False
        return {"done": 0}
    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    with legacy_cloud_routes():
        backlog.worker(991, index=index)
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    if retires:
        assert state.events == []
        assert records[-1] == {**records[-1], "event": "cloud_worker_retired", "reason": "capacity_reduced"}
    else:
        assert state.events == ["extract"]
        assert "cloud_worker_retired" not in [record["event"] for record in records]


def test_worker_settles_paid_carry_before_a_closed_pool_gate_retires_it(carry_worker, monkeypatch, capsys):
    import extract_llm
    import mcs_util
    state, _ = carry_worker
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 4}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    monkeypatch.setattr(cloud_backlog_pool, "memory_workers", lambda limit: 4)
    clock = iter(range(0, 10 ** 6, 61))     # every gate check is due
    monkeypatch.setattr(backlog, "time", SimpleNamespace(
        monotonic=lambda: float(next(clock)), sleep=lambda _: None, time=time.time))
    gate = [True]
    monkeypatch.setattr(cloud_backlog_pool, "backlog_admits", lambda *a: gate[-1])
    item = object()

    def extract(ledger, **kwargs):
        state.events.append("extract")
        gate.append(False)                   # a spend hold starts during this unit
        state.carry = [item]
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kwargs):
        state.events.append("settle")
        carry.clear()
        return {"done": 0, "held_prior": 0, "deferred": 0}, 0, set()

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    with legacy_cloud_routes():
        backlog.worker(991, index=0)
    assert state.events == ["extract", "settle"] and state.closed
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert records[-1] == {**records[-1], "event": "cloud_worker_retired", "reason": "cloud_blocked"}


def test_repeated_carry_failure_backs_off_without_sending_again(carry_worker, monkeypatch):
    import extract_llm
    state, _ = carry_worker
    item = object()
    delays = []

    def extract(*a, **kw):
        state.events.append("extract")
        state.carry = [item]
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        assert carry == [item]
        state.events.append("settle")
        raise sqlite3.OperationalError("synthetic locked database")

    def sleep(seconds):
        delays.append(seconds)
        if len(delays) == 7:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    monkeypatch.setattr(backlog.random, "uniform", lambda lo, hi: 1.0)
    with legacy_cloud_routes():
        backlog.worker(991)
    assert delays == [2, 4, 8, 16, 32, 60, 60]
    assert state.events.count("extract") == 1
    assert state.carry == [item] and state.closed


def test_worker_settles_paid_carry_before_route_close_gate(carry_worker, monkeypatch):
    """Paid carry produced before closure still settles; no further pass runs."""
    import cloud_policy
    import extract_llm
    state, _ = carry_worker
    routes = {"open": True}
    monkeypatch.setattr(cloud_policy, "send_route",
                        lambda route: routes["open"] or route == "patient_context")
    item = object()

    def extract(*a, **kw):
        state.events.append("extract")
        routes["open"] = False
        state.carry = [item]
        return {"done": 1, "carry": state.carry}

    def settle(ledger, carry, **kw):
        state.events.append("settle")
        assert carry == [item]
        carry.clear()
        return {"done": 1, "held_prior": 0, "deferred": 0}, 1, set()

    def sleep(seconds):
        if seconds == 10:
            state.alive = False

    monkeypatch.setattr(extract_llm, "run_pending", extract)
    monkeypatch.setattr(extract_llm_resident, 'run_pending', extract_llm.run_pending)
    monkeypatch.setattr(extract_llm, "_settle_carry", settle)
    monkeypatch.setattr(extract_llm_resident, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(extract_llm_runner, '_settle_carry', extract_llm._settle_carry)
    monkeypatch.setattr(backlog.time, "sleep", sleep)
    backlog.worker(991)
    assert state.events == ["extract", "settle"] and state.carry == [] and state.closed
