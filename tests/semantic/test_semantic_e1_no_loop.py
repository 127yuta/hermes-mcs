"""Regression tests for #1405 E1: semantic jobs must not repeat the same LLM call every turn forever."""
import time

import semantic
import semantic_drain
import semantic_extraction
import semantic_job_processor
import semantic_local_jev
import semantic_runtime
from semantic_testkit import _FakeJev, _cfg, _llm, _seeded


def test_e1_fact_extract_deadline_after_dispatched_llm_charges_attempts_and_stops(tmp_path, monkeypatch):
    """Reproduces #1405 E1: when a slow fact-extraction LLM call finishes in the
    (deadline - 5, deadline) window, _chunk_llm discards it with failure_reason='deadline'
    and _process_job returns 'deferred' with no persisted progress. Without the fix,
    attempts stay at 0 and every turn repeats the exact same LLM call forever."""
    clock = [1000.0]
    monkeypatch.setattr(semantic.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_runtime.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_drain.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_extraction.time, 'monotonic', lambda: clock[0])

    calls = []

    def slow_llm(prompt, timeout=None):
        calls.append(prompt[:40])
        # Finish 2s past (deadline - 5), still 3s before run.deadline so guarded_llm
        # passes but _chunk_llm discards the response as 'deadline'.
        clock[0] += 42.0
        return _llm(prompt)

    db = _seeded(tmp_path)
    try:
        cfg = _cfg('shadow', job_budget_seconds=45.0)
        for _ in range(12):
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
            semantic_drain.run_due(
                db, cfg, {'errors': []}, clock[0] + 300.0,
                jev_client=_FakeJev(), llm_fn=slow_llm)
            row = db.db.execute(
                "SELECT state,attempts,reason_code FROM fetch_jobs WHERE kind='semantic'").fetchone()
            if row['state'] == 'failed':
                break
        assert row['state'] == 'failed'
        assert row['attempts'] == semantic_runtime.DEFAULT_ATTEMPT_LIMIT
        assert row['reason_code'] == 'fact_extract_deadline'
        # Turn 1 writes bundle/manifest (job_progressed=True), turns 2..7 charge attempts 1..6.
        assert len(calls) <= semantic_runtime.DEFAULT_ATTEMPT_LIMIT + 1
        # Once failed, further turns make zero LLM calls.
        before = len(calls)
        semantic_drain.run_due(
            db, cfg, {'errors': []}, clock[0] + 300.0,
            jev_client=_FakeJev(), llm_fn=slow_llm)
        assert len(calls) == before
    finally:
        db.close()


def test_e1_summary_deadline_after_dispatched_llm_charges_attempts_and_stops(tmp_path, monkeypatch):
    """#1405 E1: a summary LLM call that runs past the deadline without persisting any
    summary part must charge bounded attempts and terminate instead of looping forever."""
    import semantic_llm
    clock = [2000.0]
    monkeypatch.setattr(semantic.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_runtime.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_drain.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_llm.time, 'monotonic', lambda: clock[0])

    real_summarize = semantic_llm.summarize
    summary_calls = []

    def slow_summary_only(prompt, timeout=None, max_tokens=None):
        if '事実候補(番号付き):' in prompt:
            summary_calls.append(prompt[:40])
            clock[0] += 42.0
            return _llm(prompt)
        return _llm(prompt)

    def summarize_hitting_deadline(llm_fn, bundle, target_id, facts, verdicts, **kwargs):
        # Invoke the LLM (dispatched=True) and then return ('deadline') with no saved part,
        # reproducing a summary pass cut off before saving any chunk.
        llm_fn('事実候補(番号付き): synthetic')
        return (None, 'deadline') if kwargs.get('return_reason') else None

    monkeypatch.setattr(semantic_llm, 'summarize', summarize_hitting_deadline)
    import semantic_summary_stages
    monkeypatch.setattr(semantic_summary_stages, 'summarize', summarize_hitting_deadline)
    db = _seeded(tmp_path)
    try:
        cfg = _cfg('shadow', job_budget_seconds=45.0)
        for _ in range(12):
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
            semantic_drain.run_due(
                db, cfg, {'errors': []}, clock[0] + 300.0,
                jev_client=_FakeJev(), llm_fn=slow_summary_only)
            row = db.db.execute(
                "SELECT state,attempts,reason_code FROM fetch_jobs WHERE kind='semantic'").fetchone()
            if row['state'] == 'failed':
                break
        assert row['state'] == 'failed'
        assert row['attempts'] == semantic_runtime.DEFAULT_ATTEMPT_LIMIT
        assert row['reason_code'] == 'summary_deadline'
        assert len(summary_calls) <= semantic_runtime.DEFAULT_ATTEMPT_LIMIT + 2
    finally:
        monkeypatch.setattr(semantic_llm, 'summarize', real_summarize)
        monkeypatch.setattr(semantic_summary_stages, 'summarize', real_summarize)
        db.close()


def test_e1_local_judge_job_budget_overrun_after_dispatch_does_not_loop(tmp_path, monkeypatch):
    """#1405 E1: a LocalJevClient call that dispatches the local LLM and exhausts job_budget
    without saving progress must charge bounded attempts instead of looping forever."""
    clock = [3000.0]
    monkeypatch.setattr(semantic.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_runtime.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_drain.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_local_jev.time, 'monotonic', lambda: clock[0])

    calls = []

    def llm(prompt, timeout=None, max_tokens=None):
        calls.append(prompt[:32])
        clock[0] += 44.0
        # Return empty string so LocalJevClient retries once and hits remaining <= 0 -> budget_exceeded.
        return ''

    db = _seeded(tmp_path)
    try:
        cfg = _cfg('assist', judge='local', job_budget_seconds=45.0)
        client = semantic_local_jev.LocalJevClient(
            llm_fn=llm, model='synthetic-local', attempt_timeout=40.0, job_budget=45.0, max_attempts=2)
        for _ in range(12):
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
            semantic_drain.run_due(
                db, cfg, {'errors': []}, clock[0] + 300.0,
                jev_client=client, llm_fn=llm)
            row = db.db.execute(
                "SELECT state,attempts FROM fetch_jobs WHERE kind='semantic'").fetchone()
            if row['state'] == 'failed':
                break
        assert row['state'] == 'failed'
        assert row['attempts'] == semantic_runtime.DEFAULT_ATTEMPT_LIMIT
        assert len(calls) <= semantic_runtime.DEFAULT_ATTEMPT_LIMIT + 2
    finally:
        db.close()


def test_e1_presend_not_sent_and_lock_retake_late_stay_free_defers(tmp_path, monkeypatch):
    """Negative controls: pre-send LLMNotSent sets dispatched=False and charges 0 attempts;
    _LateLockRetake (lock_retake_late) also stays a free defer."""
    timed, acc = semantic_job_processor._timed_llm(
        lambda prompt, timeout=None: (_ for _ in ()).throw(semantic_runtime.LLMNotSent('llm_turn_busy')))
    try:
        timed('synthetic')
    except semantic_runtime.LLMNotSent:
        pass
    assert acc['dispatched'] is False

    # Pre-send LLMNotSent in run_due keeps attempts=0.
    db = _seeded(tmp_path)
    try:
        cfg = _cfg('shadow')
        for _ in range(3):
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
            semantic_drain.run_due(
                db, cfg, {'errors': []}, time.monotonic() + 300.0,
                jev_client=_FakeJev(),
                llm_fn=lambda prompt, timeout=None: (_ for _ in ()).throw(
                    semantic_runtime.LLMNotSent('llm_turn_busy')))
        row = db.db.execute("SELECT state,attempts FROM fetch_jobs WHERE kind='semantic'").fetchone()
        assert tuple(row) == ('pending', 0)
    finally:
        db.close()

    # _settle_deferral keeps lock_retake_late and jev_wait as free defers even when dispatched=True.
    from types import SimpleNamespace
    for diag in (
        {'code': 'lock_retake_late', 'not_sent': None},
        {'code': 'assess_jev_resource', 'not_sent': None, 'jev_wait': 'daily_budget'},
    ):
        accounting = SimpleNamespace(
            diagnostics=diag,
            llm_timing={'dispatched': True, 's': 1.0},
            ledger=None, out={},
        )
        status, short = semantic_drain._settle_deferral(
            accounting, None, None, 'deferred', {'job_budget_seconds': 45.0}, False, {'errors': []})
        assert status == 'deferred' and short is False
