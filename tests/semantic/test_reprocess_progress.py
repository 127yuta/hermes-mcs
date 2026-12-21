"""The inference reprocess pass keeps moving on large ledgers (synthetic only)."""
import time
from types import SimpleNamespace

import pytest

import semantic_drain as drain
import semantic_reprocess
from semantic_testkit import _cfg, _ledger, _message, _patient

UNCAPPED = _cfg(loop_mode='off', reprocess_daily_job_limit=0, reprocess_patient_daily_limit=0)


@pytest.fixture
def store(tmp_path):
    ledger = _ledger(tmp_path)
    _patient(ledger)
    try:
        yield ledger
    finally:
        ledger.close()


def _save(store, mid, pid=1):
    store.save_messages([_message(mid, pid=pid, body=f'完全合成の記録{mid}です。')], project_id=pid)


def _stub_plan(store):
    plans = []

    class Explain:
        def execute(self, sql, params=()):
            plans.extend(row[3] for row in store.db.execute('EXPLAIN QUERY PLAN ' + sql, params))
            return store.db.execute(sql, params)

    semantic_reprocess._stub_reprocess_sql(Explain(), 32, '0' * 64)
    return plans


@pytest.mark.parametrize('analyzed', [False, True])
def test_stub_scan_reads_only_its_partial_index(store, analyzed):
    """Reading meta for every summary walks its content pages; the stub scan
    must find its rows from the partial index, with or without statistics."""
    _save(store, 1)
    if analyzed:
        store.db.execute('ANALYZE')
        store.db.commit()
    plans = _stub_plan(store)
    assert any('COVERING INDEX idx_semantic_summary_stub' in plan for plan in plans), plans
    assert not any('idx_artifacts_kind_created' in plan or 'idx_artifacts_kind_msg' in plan
                   for plan in plans), plans


class _Clock:
    def __init__(self):
        self.now = time.monotonic()

    def __call__(self):
        return self.now


@pytest.mark.parametrize('overrun', [0.0, 10.0])
def test_a_slow_priority_slice_still_moves_the_bulk_cursor(store, monkeypatch, overrun):
    """Each priority query spends all the time it is given (or more). The bulk
    walk keeps its reserved share, and a live pass moves at least one row."""
    for mid in range(1, 201):
        _save(store, mid)
    clock = _Clock()
    monkeypatch.setattr(semantic_reprocess, 'time', SimpleNamespace(monotonic=clock, time=time.time))
    given = []

    def slow_priority(db, limit, generation, deadline=None, query=None):
        given.append(deadline)
        clock.now = deadline + overrun
        return [], 'deadline'

    monkeypatch.setattr(semantic_reprocess, '_priority_reprocess_rows', slow_priority)
    deadline = clock.now + 5.0
    report = drain.reprocess_step(store, UNCAPPED, limit=128, deadline=deadline)
    assert given and all(value < deadline for value in given)
    assert report['phase'] == 'seed' and report['priority_scan']['status'] == 'deadline'
    progress = drain._sched_state(store)['inference_reprocess']
    if overrun:
        assert report['processed'] == 1 and progress['cursor'] == 1
    else:
        assert report['processed'] == 128 and progress['cursor'] == 128
    # the next pass resumes from the recorded cursor
    clock.now = time.monotonic()
    nxt = drain.reprocess_step(store, UNCAPPED, limit=128, deadline=clock.now + 5.0)
    assert nxt['cursor'] > progress['cursor']
