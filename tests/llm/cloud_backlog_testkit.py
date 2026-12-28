"""Synthetic pool children, workers and log-helper fixtures shared by the cloud backlog tests."""
import extract_llm_admission
import extract_llm_carry
import extract_llm_errors
import extract_llm_resident
import extract_llm_runner
import extract_llm_selection
import extract_llm_source_contract
import semantic_job_processor
import semantic_job_run
import semantic_reprocess
import os
from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import cloud_backlog as backlog
import cloud_backlog_pool
import ledger as ledger_module
import run_log_install

# Captured at import time, before any test's monkeypatching: the carry_worker
# fixture replaces module attributes, and the real budget accounting is needed
# to prove the resolver-to-wait connection rather than a stubbed reason.
_REAL_LEDGER = ledger_module.Ledger


@pytest.fixture(autouse=True)
def installed_pool_log_helper(tmp_path, monkeypatch):
    monkeypatch.delenv("MCS_RUN_LOG_HELPER", raising=False)
    recovery = tmp_path / "synthetic-recovery"
    prepared = []
    def helper(root, recovery_dir=None, **kwargs):
        assert Path(root).resolve() == tmp_path
        if not prepared:
            recovery.mkdir(mode=0o700)
            run_log_install.prepare(tmp_path, Path(__file__).resolve().parents[2], recovery, promote=True)
            prepared.append(True)
        return run_log_install.helper_path(root, recovery, **kwargs)
    monkeypatch.setattr(cloud_backlog_pool, "helper_path", helper)


@pytest.fixture(autouse=True)
def _single_semantic_lock_poll(monkeypatch):
    """One acquire per semantic lock try: the worker tests pin the try/yield cadence."""
    monkeypatch.setattr(backlog, "_SEMANTIC_LOCK_TRY_S", 0.0)


@pytest.fixture
def carry_worker(tmp_path, monkeypatch):
    """Run a worker with synthetic state and no network or real ledger."""
    import extract_llm
    import ledger
    import mcs_util
    import semantic_drain
    import writer_lock

    state = SimpleNamespace(alive=True, generation=(False, 1), memory=True,
                            block=None, events=[], closed=False, carry=None)
    monkeypatch.setattr(backlog, "_parent", None)
    monkeypatch.setattr(backlog.os, "getppid", lambda: 991 if state.alive else 1)
    monkeypatch.setattr(writer_lock, "updater_state", lambda: state.generation)
    monkeypatch.setattr(writer_lock, "acquire_run_lock", lambda: os.open(
        tmp_path / "lock", os.O_CREAT | os.O_RDWR, 0o600))
    db = _REAL_LEDGER(str(tmp_path / "carry-worker.db"))
    fake_ledger = SimpleNamespace(db=db.db, close=lambda: setattr(state, "closed", True))
    monkeypatch.setattr(ledger, "Ledger", lambda *a: fake_ledger)
    monkeypatch.setattr(extract_llm, "_context_memory_available", lambda: state.memory)
    monkeypatch.setattr(extract_llm_resident, '_context_memory_available', extract_llm._context_memory_available)
    # The pool gate (key, profile, budget) admits unless a test closes it.
    monkeypatch.setattr(cloud_backlog_pool, "backlog_admits", lambda *a: True)
    monkeypatch.setattr(extract_llm, "_writer_current", lambda **kw: True)
    monkeypatch.setattr(extract_llm_carry, '_writer_current', extract_llm._writer_current)
    monkeypatch.setattr(extract_llm_errors, '_writer_current', extract_llm._writer_current)
    monkeypatch.setattr(extract_llm_resident, '_writer_current', extract_llm._writer_current)
    monkeypatch.setattr(extract_llm_runner, '_writer_current', extract_llm._writer_current)
    monkeypatch.setattr(extract_llm_selection, '_writer_current', extract_llm._writer_current)
    monkeypatch.setattr(extract_llm_source_contract, '_writer_current', extract_llm._writer_current)
    # The synthetic worker must be eligible for both stored-message routes.
    cfg = {"semantic": {"judge": "jev"}, "cloud_llm": {"mode": "on", "project_ids": [1]}}
    monkeypatch.setattr(mcs_util, "load_config", lambda: (
        {"cloud_llm": {"mode": "off"}} if state.block == "mode" else cfg))
    monkeypatch.setattr(extract_llm.cloud_policy, "global_block_reason",
                        lambda *a, **kw: state.block if state.block == "stop" else None)
    monkeypatch.setattr(extract_llm.cloud_policy, "budget_block_reason",
                        lambda *a, **kw: state.block if state.block == "budget" else None)
    monkeypatch.setattr(extract_llm, "legacy_admissions", lambda *a: None)
    monkeypatch.setattr(extract_llm_admission, 'legacy_admissions', extract_llm.legacy_admissions)
    monkeypatch.setattr(extract_llm_resident, 'legacy_admissions', extract_llm.legacy_admissions)
    monkeypatch.setattr(extract_llm, "_write_lock", lambda *a, **kw: nullcontext(True))
    monkeypatch.setattr(extract_llm_carry, '_write_lock', extract_llm._write_lock)
    monkeypatch.setattr(extract_llm_resident, '_write_lock', extract_llm._write_lock)
    monkeypatch.setattr(extract_llm_runner, '_write_lock', extract_llm._write_lock)
    monkeypatch.setattr(semantic_drain, "runtime_config",
                        lambda *a: ({"job_budget_seconds": 1200}, []))
    for _module in (semantic_job_processor, semantic_job_run):
        monkeypatch.setattr(_module, 'runtime_config', semantic_drain.runtime_config)
    monkeypatch.setattr(semantic_reprocess, 'runtime_config', semantic_drain.runtime_config)
    # A job waits for every semantic turn unless a test says otherwise.
    monkeypatch.setattr(semantic_drain, "idle_cloud_pass", lambda *a: None)
    monkeypatch.setattr(semantic_drain, "run_due",
                        lambda *a, **kw: state.events.append("semantic") or {"done": 1})
    monkeypatch.setattr(backlog.time, "sleep", lambda _: None)
    yield state, fake_ledger
    db.close()


_CONTEXT_ONLY_WINDOW = {"cloud_llm": {
    "mode": "on", "project_ids": [1], "provider": "anthropic", "max_concurrency": 4,
    "routes": ["patient_context"], "window_start": "2026-11-01T00:00:00+09:00",
    "window_budget_usd": 60, "reextract_backlog_until": "2999-01-01T00:00:00+09:00"}}
