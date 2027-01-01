"""First publication must have a verified basis, including at the final save fence."""
from contextlib import closing

import pytest

import ledger
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
from test_patient_context_refresh import CFG, document, finish, runtime as runtime, seed, step


OCR = {**CFG, 'attachment_ocr': {'enabled': True, 'executable': '/synthetic/ocr'}}


def _pending_attachment(led):
    with led.db:
        led.db.execute("INSERT INTO attachments(message_id,file_id,state) VALUES(2,'synthetic','pending')")


@pytest.mark.parametrize('body_state', ['full', 'deleted'])
def test_first_overview_excludes_only_the_parent_with_unfinished_attachments(runtime, body_state):
    led, _, _ = runtime
    seed(led)
    seed(led, mid=2, body='', state=body_state, proof=False)
    seed(led, mid=3, body='', proof=False)
    _pending_attachment(led)
    finish(runtime, cfg=OCR, waiting=True)

    view = readiness.context_view_input(led.db, 1, cfg=OCR)
    assert view and view['summary'] and {fact['message_id'] for fact in view['facts']} == {1}
    assert view['coverage']['partial'] and view['coverage']['unreflected'] == 1
    assert view['coverage']['attachments']['processing']['pending'] == 1
    assert not readiness.inference_coverage(led.db, 1, OCR)['complete']
    _, meta = state._latest(led.db, state.KIND, 1)
    assert meta['source_scope'] == [1, 3] and meta['source_coverage']['observed'] == 3
    assert document(led, state.SCAN)['audited'] and len(led.artifacts(quota.KIND)) == 1

    with led.db:
        led.db.execute("UPDATE attachments SET state='withdrawn' WHERE message_id=2")
    finish(runtime, cfg=OCR)
    assert readiness.inference_coverage(led.db, 1, OCR)['complete']
    assert state._latest(led.db, state.KIND, 1)[1]['source_scope'] == [1, 2, 3]


def test_pending_attachment_cannot_turn_the_remaining_empty_post_into_an_overview(runtime):
    led, _, calls = runtime
    seed(led, body='', proof=False)
    seed(led, mid=2, body='', proof=False)
    _pending_attachment(led)
    finish(runtime, cfg=OCR, waiting=True)
    assert document(led) is None and not calls and not led.artifacts(quota.KIND)


@pytest.mark.parametrize('change', ['new_post', 'acquisition'])
def test_empty_overview_rechecks_completeness_after_reading_save_proofs(runtime, monkeypatch, change):
    led, _, calls = runtime
    seed(led, body='', proof=False)
    read = refresh._read_save_proofs

    def change_after_read(unit):
        assert unit.lane == 'A' and unit.source_keys == [1]
        stopped = read(unit)
        assert stopped is None
        if change == 'new_post':
            with closing(ledger.Ledger(led.db.execute('PRAGMA database_list').fetchone()[2])) as writer:
                seed(writer, mid=2, proof=False)
        else:
            with led.db:
                led.db.execute("UPDATE patients SET fetch_state='incomplete',history_floor=NULL WHERE project_id=1")
        return stopped

    monkeypatch.setattr(refresh, '_read_save_proofs', change_after_read)
    result = step(runtime)
    assert (result['status'], result['done']) == ('source_changed', 0)
    assert not led.db.in_transaction and document(led) is None
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is None
    assert not readiness.inference_coverage(led.db, 1, CFG)['complete']
    assert not calls and not led.artifacts(quota.KIND)


def test_useful_overview_keeps_its_verified_scope_across_a_new_post(runtime, monkeypatch):
    led, _, _ = runtime
    seed(led)
    read = refresh._read_save_proofs

    def add_after_read(unit):
        stopped = read(unit)
        if unit.lane == 'A':
            seed(led, mid=2, proof=False)
        return stopped

    monkeypatch.setattr(refresh, '_read_save_proofs', add_after_read)
    finish(runtime, waiting=True)
    view = readiness.context_view_input(led.db, 1, cfg=CFG)
    assert view and {fact['message_id'] for fact in view['facts']} == {1}
    assert view['coverage']['partial'] and view['coverage']['unreflected'] == 1
