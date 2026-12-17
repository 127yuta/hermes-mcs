"""Regression tests for patient-context fixes found in the 1.5.0 first-install review."""
import json
import time as _time

import pytest

import extract_llm_source_contract
import patient_context_refresh
import patient_context_refresh_readiness
import patient_context_refresh_state
import writer_lock
from common_testkit import make_ledger


@pytest.fixture
def worker_ledger(tmp_path, monkeypatch):
    """A synthetic ledger whose writer fence is current, like the resident worker's."""
    monkeypatch.setattr(writer_lock, 'updater_state', lambda: (False, 123))
    monkeypatch.setattr(extract_llm_source_contract, '_WRITER_STATE', (False, 123))
    ledger = make_ledger(tmp_path, data_dir=True)
    ledger.db.executemany("INSERT INTO patients(project_id,patient_name,is_archived) VALUES (?,?,0)",
                          [(pid, 'synthetic-private-name') for pid in (1, 2, 3)])
    ledger.db.commit()
    yield ledger
    ledger.close()


class _Clock:
    """A monotonic clock the slow-read stub moves; wall time stays real."""

    def __init__(self):
        self.mono = 1000.0

    def monotonic(self):
        return self.mono

    def time(self):
        return _time.time()


def _every_read_outlasts_a_slice(monkeypatch, clock):
    # each patient's whole read takes longer than one status slice, then returns complete
    real = patient_context_refresh_readiness._status_increments

    def slow(*args, **kwargs):
        result = real(*args, **kwargs)
        clock.mono += patient_context_refresh.STATUS_RECORD_SLICE_S + 1
        return result

    monkeypatch.setattr(patient_context_refresh_readiness, '_status_increments', slow)


def test_worker_count_moves_on_when_one_patient_read_outlasts_its_slice(worker_ledger, monkeypatch):
    whole = patient_context_refresh_readiness.status(worker_ledger.db, {})
    clock = _Clock()
    monkeypatch.setattr(patient_context_refresh_state, 'time', clock)
    assert patient_context_refresh.record_status(worker_ledger, {}, deadline=clock.mono + 600) == 'waiting'
    clock.mono += patient_context_refresh.STATUS_RECORD_INTERVAL_S
    _every_read_outlasts_a_slice(monkeypatch, clock)
    codes = []
    for _ in range(10):
        codes.append(patient_context_refresh.record_status(worker_ledger, {}, deadline=clock.mono + 600))
        if codes[-1] == 'recorded':
            break
    # a finished read is kept: dropping it re-read the same patient in every unit and never stored
    assert codes == ['counting', 'counting', 'recorded']
    [stored] = [json.loads(row[0]) for row in worker_ledger.db.execute(
        'SELECT content FROM artifacts WHERE kind=? AND project_id=0', (patient_context_refresh_state.WORK_COUNTS,))]
    assert stored['patients'] == 3
    assert stored['counts'] == {key: whole[key] for key in stored['counts']}


def test_bounded_status_read_still_leaves_a_read_past_its_deadline_uncounted(worker_ledger, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(patient_context_refresh_state, 'time', clock)
    _every_read_outlasts_a_slice(monkeypatch, clock)
    # doctor's interruptible read keeps its contract: the count covers only reads within the deadline
    report = patient_context_refresh_readiness.status(worker_ledger.db, {}, deadline=clock.mono + 1)
    assert report['scan'] == {'checked': 0, 'total': 3, 'complete': False}
