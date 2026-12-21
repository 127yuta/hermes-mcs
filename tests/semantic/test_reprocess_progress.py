"""The inference reprocess pass keeps moving on large ledgers (synthetic only)."""
import pytest

import semantic_reprocess
from semantic_testkit import _ledger, _message, _patient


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
