"""First publication must have a verified basis, including at the final save fence."""
from contextlib import closing
import hashlib

import pytest

import extraction_predicates
import ledger
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
from test_patient_context_refresh import CFG, document, finish, runtime as runtime, seed, step


OCR = {**CFG, 'attachment_ocr': {'enabled': True, 'executable': '/synthetic/ocr'}}
SEMANTIC_OFF = {**CFG, 'semantic': {'mode': 'off'}}


def _seed_empty(led, body_state):
    seed(led, body='<p></p>', proof=False)
    with led.db:
        led.db.execute('UPDATE messages SET body_state=? WHERE message_id=1', (body_state,))


@pytest.mark.parametrize('body_state', ['full', None])
def test_verified_empty_body_is_published_once_without_extraction(runtime, body_state):
    led, clock, calls = runtime
    _seed_empty(led, body_state)
    assert led.db.execute('SELECT body_text FROM messages WHERE message_id=1').fetchone()[0] == ''
    assert not led.db.execute(f'SELECT 1 FROM messages m WHERE {extraction_predicates.ELIGIBLE_MESSAGE}').fetchone()
    snapshot = sources._snapshot(led.db, 1, SEMANTIC_OFF, hydrate=False)
    keys = readiness._eligible_source_keys(led, 1, SEMANTIC_OFF, snapshot, deadline=clock.mono + 60)
    first = step(runtime, cfg=SEMANTIC_OFF)
    assert keys == (1,)
    assert (first['status'], first['lane'], first['done']) == ('progressed', 'A', 1)
    doc, meta = state._latest(led.db, state.KIND, 1)
    assert meta['published'] and meta['source_scope'] == [1]
    second = step(runtime, cfg=SEMANTIC_OFF)
    assert (second['status'], second['done']) == ('complete', 0)
    assert first['wait_no_eligible_sources'] == second['wait_no_eligible_sources'] == 0
    view, coverage = readiness.context_view_read(led.db, 1, cfg=SEMANTIC_OFF)
    assert doc['facts'] == doc['summary'] == view['facts'] == view['summary'] == []
    assert coverage['complete'] and coverage['status'] == 'empty'
    assert not calls and not led.artifacts(quota.KIND) and not led.artifacts(state.SCAN)


def _pending_attachment(led, mid=2):
    with led.db:
        led.db.execute("INSERT INTO attachments(message_id,file_id,state) VALUES(?,'synthetic','pending')", (mid,))


@pytest.mark.parametrize('blocked', ['null_text', 'whitespace', 'incomplete', 'nonempty_html', 'hash_mismatch',
                                     'acquisition', 'attachment', 'intake_hold', 'access_revoked'])
def test_legacy_empty_body_still_requires_verified_sources(runtime, blocked):
    led, _, calls = runtime
    _seed_empty(led, None)
    cfg = SEMANTIC_OFF
    with led.db:
        if blocked == 'null_text':
            led.db.execute('UPDATE messages SET body_text=NULL')
        elif blocked == 'whitespace':
            led.db.execute("UPDATE messages SET body_text=' '")
        elif blocked == 'incomplete':
            led.db.execute("UPDATE messages SET body_state='snippet'")
        elif blocked == 'nonempty_html':
            html = '<p>合成の本文</p>'
            led.db.execute('UPDATE messages SET body_html=?,content_hash=?',
                           (html, hashlib.sha256(html.encode()).hexdigest()))
        elif blocked == 'hash_mismatch':
            led.db.execute('UPDATE messages SET content_hash=?', ('0' * 64,))
        elif blocked == 'acquisition':
            led.db.execute("UPDATE patients SET fetch_state='incomplete',history_floor=NULL")
        elif blocked == 'attachment':
            cfg = {**cfg, 'attachment_ocr': OCR['attachment_ocr']}
            _pending_attachment(led, mid=1)
        elif blocked == 'intake_hold':
            led.artifact_add('semantic_intake_hold_v1', '{}', project_id=1, model='1')
        elif blocked == 'access_revoked':
            led.db.execute("UPDATE patients SET fetch_reason='access_revoked'")
    assert step(runtime, cfg=cfg)['done'] == 0
    assert document(led) is None and readiness.context_view_input(led.db, 1, cfg=cfg) is None
    assert not readiness.inference_coverage(led.db, 1, cfg)['complete']
    assert not calls and not led.artifacts(quota.KIND)


def test_legacy_empty_and_nonempty_posts_share_one_complete_overview(runtime):
    led, _, calls = runtime
    _seed_empty(led, None)
    seed(led, mid=2)
    finish(runtime, cfg=SEMANTIC_OFF)
    view, coverage = readiness.context_view_read(led.db, 1, cfg=SEMANTIC_OFF)
    assert coverage['complete'] and {fact['message_id'] for fact in view['facts']} == {2}
    assert state._latest(led.db, state.KIND, 1)[1]['source_scope'] == [1, 2]
    assert calls and len(led.artifacts(quota.KIND)) == 1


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
