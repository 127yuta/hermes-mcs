"""Synthetic bounded local passes resume exact OCR chunks without publishing partial work."""
import itertools
import json
import time

import pytest

import attachment_inference as worker
import attachment_ocr as ocr
import original_source_keys
from extract_testkit import _message
from test_attachment_inference import _visit_local, page_store

__all__ = ["page_store"]
from test_cloud_after_local import local_then_cloud  # noqa: F401
from test_anthropic_runtime import routed  # noqa: F401


def _long_page(ledger, key, text):
    artifact_id = original_source_keys.parse(key)[1]
    doc = json.loads(ledger.db.execute('SELECT content FROM artifacts WHERE artifact_id=?', (artifact_id,)).fetchone()[0])
    doc['pages'][0].update(text=text, text_hash=ocr._hash(text))
    doc['text_hash'] = ocr._hash(json.dumps(doc['pages'], ensure_ascii=False, sort_keys=True))
    with ledger.db:
        ledger.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(doc), artifact_id))


def _tick(monkeypatch):
    """Every wall-clock reading is later than the one before, so a cutoff never ties with a saved row."""
    start, count = time.time(), itertools.count()
    monkeypatch.setattr(worker.time, 'time', lambda: start + next(count) / 1000)


def _run(ledger, cfg):
    result = worker.run_pending(ledger, cfg, stage='local')
    if not result['done'] and not result['deferred']:
        result = worker.run_pending(ledger, cfg, stage='local')
    return result


@pytest.mark.parametrize('sentence,status,events', [
    ('本人は明日入院予定です。', 'planned', []),
    ('本人は現在、入院しました。', 'current', ['admission']),
])
def test_replay_keeps_the_event_projection_of_a_split_ocr_page(page_store, monkeypatch, sentence, status, events):
    ledger, cfg, key, calls, cloud, answers = page_store
    first = '完全合成の通常の経過記録です。\n'
    _long_page(ledger, key, first + sentence)
    monkeypatch.setattr(worker.extract_llm, '_CHUNK_SIZE', len(first))
    chat = worker.extract_llm.local_llm.chat

    def local(prompt, **kwargs):
        piece = prompt.rsplit('<<<', 1)[1].split('>>>')[0].strip()
        answers['local'] = {'symptoms': [], 'events': ['admission'] if piece == sentence else []}
        return chat(prompt, **kwargs)

    monkeypatch.setattr(worker.extract_llm.local_llm, 'chat', local)
    monkeypatch.setattr(worker.extract_llm.local_llm, 'admitted_chat', lambda client, prompt, **kw: local(prompt, **kw))
    save = worker._save

    def interrupted(ledger, source, cfg, generation, stage, document, meta, *args, **kwargs):
        assert document['_chunks_total'] == 2 and document['event_records'][0]['status'] == status
        # An empty projection cannot stand in for a confirmed occurrence, or the reverse.
        wrong = {**document, 'events': ['admission'] if not events else []}
        assert not save(ledger, source, cfg, generation, stage, wrong, meta, *args, **kwargs)
        if events:
            wrong.pop('events')
            assert not save(ledger, source, cfg, generation, stage, wrong, meta, *args, **kwargs)
        return False

    with monkeypatch.context() as stop:
        stop.setattr(worker, '_save', interrupted)
        assert _visit_local(ledger, cfg)['defer_reasons'] == {'save_deferred': 1}
    assert worker.current(ledger.db, 1, key, cfg=cfg) is None and len(calls) == 2
    assert _visit_local(ledger, cfg)['done'] == 1
    page = worker.current(ledger.db, 1, key, cfg=cfg)
    assert page['ready'] and page['document']['events'] == events
    record, = page['document']['event_records']
    assert record['status'] == status and record['evidence'] in sentence
    assert _run(ledger, cfg)['done'] == 0 and len(calls) == 2 and not cloud


@pytest.mark.parametrize('nonempty', [False, True], ids=['empty-clinical-result', 'clinical-facts'])
def test_120_second_local_pass_resumes_two_chunks_and_only_then_is_ready(page_store, monkeypatch, nonempty):
    ledger, cfg, key, calls, _, answers = page_store
    body = ('合成記録A。眠気はありません。\n合成記録B。頭痛はありません。\n' if nonempty
            else '完全合成の経過記録です。\n' * 4)
    _long_page(ledger, key, body)
    size = len(body) // 2
    monkeypatch.setattr(worker.extract_llm, '_CHUNK_SIZE', size)
    assert len(worker.extract_llm.plan_chunks(body, size)) == 2
    clock = [1000.0]
    monkeypatch.setattr(worker.time, 'monotonic', lambda: clock[0])
    original = worker.extract_llm.local_llm.chat
    def slow(prompt, **kwargs):
        if nonempty:
            target = prompt.rsplit('<<<', 1)[1].split('>>>')[0]
            symptom = '眠気' if '眠気' in target else '頭痛'
            answers['local'] = {'symptoms': [{'text': symptom, 'negated': True, 'subject': 'patient',
                'status': 'ongoing', 'evidence': symptom + 'はありません。'}]}
        response = original(prompt, **kwargs)
        clock[0] += 80
        return response
    monkeypatch.setattr(worker.extract_llm.local_llm, 'chat', slow)
    monkeypatch.setattr(worker.extract_llm.local_llm, 'admitted_chat', lambda client, prompt, **kw: slow(prompt, **kw))
    assert _run(ledger, cfg)['deferred'] == 1
    assert worker.current(ledger.db, 1, key, cfg=cfg) is None
    assert ledger.artifacts(worker._CHECKPOINT_KIND)
    source = original_source_keys.source(ledger.db, 1, key)
    kwargs = worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state())
    assert list(kwargs['chunks_in']) == [0]
    leaf = kwargs['chunks_in'][0]
    assert isinstance(leaf, worker.extract_llm._EvidenceLeaf)
    assert leaf.provider_evidence == {'providers': ['local'], 'complete': True}
    assert leaf['_quality_result']['state'] == 'hint_gaps_resolved'
    first_call_count = len(calls)
    assert _run(ledger, cfg)['done'] == 1
    assert len(calls) == first_call_count + 1
    assert worker.current(ledger.db, 1, key, cfg=cfg)['ready'] is True


def test_explicit_300_second_deadline_resumes_remaining_chunk_without_resend(page_store, monkeypatch):
    ledger, cfg, key, calls, _, answers = page_store
    body = '合成記録A。眠気はありません。\n合成記録B。頭痛はありません。\n'
    _long_page(ledger, key, body)
    size = len(body) // 2
    monkeypatch.setattr(worker.extract_llm, '_CHUNK_SIZE', size)
    assert len(worker.extract_llm.plan_chunks(body, size)) == 2
    clock = [1000.0]
    monkeypatch.setattr(worker.time, 'monotonic', lambda: clock[0])
    original = worker.extract_llm.local_llm.chat
    def slow(prompt, **kwargs):
        target = prompt.rsplit('<<<', 1)[1].split('>>>')[0]
        symptom = '眠気' if '眠気' in target else '頭痛'
        answers['local'] = {'symptoms': [{'text': symptom, 'negated': True, 'subject': 'patient',
            'status': 'ongoing', 'evidence': symptom + 'はありません。'}]}
        response = original(prompt, **kwargs)
        clock[0] += 80
        return response
    monkeypatch.setattr(worker.extract_llm.local_llm, 'chat', slow)
    monkeypatch.setattr(worker.extract_llm.local_llm, 'admitted_chat', lambda client, prompt, **kw: slow(prompt, **kw))
    first = worker.run_pending(ledger, cfg, stage='local', deadline=clock[0] + 120)
    assert first['deferred'] == 1
    source = original_source_keys.source(ledger.db, 1, key)
    kwargs = worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state())
    assert list(kwargs['chunks_in']) == [0]
    calls_after_first = len(calls)
    second = worker.run_pending(ledger, cfg, stage='local', deadline=clock[0] + 300)
    assert second['done'] == 1
    assert len(calls) == calls_after_first + 1
    assert worker.current(ledger.db, 1, key, cfg=cfg)['ready'] is True


def test_checkpoint_split_and_pending_candidate_stay_bound_and_pending(page_store, monkeypatch):
    ledger, cfg, key, *_ = page_store
    assert _run(ledger, cfg)['done'] == 1
    source = original_source_keys.source(ledger.db, 1, key)
    result = worker.current(ledger.db, 1, key, cfg=cfg)
    generation = worker.writer_lock.updater_state()
    checkpoint = worker._local_checkpoints(ledger, source, cfg, generation)
    leaf = worker.extract_llm._EvidenceLeaf(result['document'], {'providers': ['local'], 'complete': True})
    leaf['_quality_status'] = 'started'
    assert checkpoint['on_chunk'](0, leaf)
    restored = worker._local_checkpoints(ledger, source, cfg, generation)['chunks_in'][0]
    assert restored['_quality_status'] == 'pending'
    assert '_quality_result' not in restored
    smaller = max(1, len(source['body_text']) // 2)
    assert checkpoint['on_split'](0, smaller)
    restored = worker._local_checkpoints(ledger, source, cfg, generation)
    assert restored['splits_in'] == {0: smaller} and restored['chunks_in'] == {}
    monkeypatch.setattr(worker.attachment_extraction, 'contract', lambda: 'changed-contract')
    assert worker._local_checkpoints(ledger, source, cfg, generation)['splits_in'] == {}


def test_rewriting_an_identical_checkpoint_does_not_append_or_wait(page_store):
    ledger, cfg, key, *_ = page_store
    assert _run(ledger, cfg)['done'] == 1
    source = original_source_keys.source(ledger.db, 1, key)
    generation = worker.writer_lock.updater_state()
    checkpoint = worker._local_checkpoints(ledger, source, cfg, generation)
    leaf = checkpoint['chunks_in'][0]
    before = len(ledger.artifacts(worker._CHECKPOINT_KIND))
    assert checkpoint['on_chunk'](0, leaf)
    assert len(ledger.artifacts(worker._CHECKPOINT_KIND)) == before


@pytest.mark.parametrize('field', ['piece_hash', 'value_hash', 'value', 'evidence', 'plan', 'chunk_size'])
def test_corrupt_checkpoint_cannot_authorize_replay(page_store, field):
    ledger, cfg, key, *_ = page_store
    assert _run(ledger, cfg)['done'] == 1
    row = ledger.artifacts(worker._CHECKPOINT_KIND)[-1]
    raw = json.loads(row['content'])
    raw[field] = {} if field in ('value', 'evidence') else 'corrupt'
    with ledger.db:
        ledger.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(raw), row['artifact_id']))
    source = original_source_keys.source(ledger.db, 1, key)
    restored = worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state())
    assert restored['chunks_in'] == {} and restored['splits_in'] == {}


def _second_patient(ledger, key):
    from extract_testkit import _message
    ledger.ensure_patient(2)
    ledger.save_messages([_message(mid=2, project_id=2, body='合成の新しい投稿')], project_id=2)
    old = json.loads(ledger.db.execute('SELECT content FROM artifacts WHERE artifact_id=?',
                                    (original_source_keys.parse(key)[1],)).fetchone()[0])
    old.update(attachment_id=2)
    old['pages'][0].update(text='最近の患者の合成OCR', text_hash=ocr._hash('最近の患者の合成OCR'))
    old['text_hash'] = ocr._hash(json.dumps(old['pages'], ensure_ascii=False, sort_keys=True))
    with ledger.db:
        ledger.db.execute('UPDATE messages SET posted_at_ts=100 WHERE project_id=1')
        ledger.db.execute('UPDATE messages SET posted_at_ts=300 WHERE project_id=2')
        ledger.db.execute("INSERT INTO attachments(attachment_id,message_id,state,sha256,bytes,downloaded_at) "
                          "VALUES(2,2,'downloaded',?,32,1)", ('a' * 64,))
        ledger.artifact_add_tx(ocr.KIND, json.dumps(old), project_id=2, message_id=2, meta={'attachment_id': 2})


def test_recent_patient_priority_alternates_with_history_and_deferred_does_not_starve(page_store, monkeypatch):
    ledger, cfg, key, *_ = page_store
    _second_patient(ledger, key)
    attempted = []
    def defer(body, **kwargs):
        attempted.append(body)
        return worker.extract_llm._DEFERRED
    monkeypatch.setattr(worker.extract_llm, 'llm_extract', defer)
    assert worker.run_pending(ledger, cfg, stage='local', limit=1)['deferred'] == 1
    assert attempted == ['最近の患者の合成OCR']
    assert worker.run_pending(ledger, cfg, stage='local', limit=1)['deferred'] == 1
    assert attempted[-1] == '完全合成の経過記録です。'
    for _ in range(4):
        before = len(attempted)
        worker.run_pending(ledger, cfg, stage='local', limit=1)
        assert len(attempted) - before <= 1
    assert attempted.count('最近の患者の合成OCR') >= 2
    assert attempted.count('完全合成の経過記録です。') >= 2
    before = len(attempted)
    worker.run_pending(ledger, cfg, stage='local', deadline=worker.time.monotonic() - 1)
    assert len(attempted) == before



def test_multi_chunk_deadline_deferral_reports_the_engine_reason(page_store, monkeypatch):
    ledger, cfg, key, calls, _, answers = page_store
    lines = [f'本人の血圧12{i}/8{i}です。\n' for i in range(4)]
    body = ''.join(lines)
    _long_page(ledger, key, body)
    monkeypatch.setattr(worker.extract_llm, '_CHUNK_SIZE', len(lines[0]))
    assert len(worker.extract_llm.plan_chunks(body, len(lines[0]))) == 4
    answers['local'] = {'symptoms': []}  # every chunk keeps its vital hint gap
    clock = [1000.0]
    monkeypatch.setattr(worker.time, 'monotonic', lambda: clock[0])
    original = worker.extract_llm.local_llm.chat
    def slow(prompt, **kwargs):
        response = original(prompt, **kwargs)
        clock[0] += 100
        return response
    monkeypatch.setattr(worker.extract_llm.local_llm, 'chat', slow)
    monkeypatch.setattr(worker.extract_llm.local_llm, 'admitted_chat', lambda client, prompt, **kw: slow(prompt, **kw))
    result = worker.run_pending(ledger, cfg, stage='local', deadline=clock[0] + 300)
    assert len(calls) == 3
    assert result['deferred'] == 1 and result['defer_reasons'] == {'llm_deadline': 1}
    assert worker.current(ledger.db, 1, key, cfg=cfg) is None


def test_a_reason_left_before_the_page_call_does_not_explain_its_deferral(page_store, monkeypatch):
    ledger, cfg, *_ = page_store
    worker.extract_llm._CALL_NOTES.defer_reason = 'busy'
    monkeypatch.setattr(worker.extract_llm, 'llm_extract', lambda *a, **kw: worker.extract_llm._DEFERRED)
    result = worker.run_pending(ledger, cfg, stage='local')
    assert result['deferred'] == 1 and result['defer_reasons'] == {'unclassified': 1}


def test_local_repair_reaches_second_chunk_after_unresolved_first(page_store, monkeypatch):
    _tick(monkeypatch)
    ledger, cfg, key, calls, cloud_calls, answers = page_store
    pieces = [f'本人の血圧{bp}です。' + '合成記録。' * 350 + '\n' for bp in ('120/80', '131/81')]
    body = ''.join(pieces)
    assert worker.extract_llm._CHUNK_SIZE == 3000
    assert worker.extract_llm.plan_chunks(body, 3000) == pieces
    _long_page(ledger, key, body)
    answers['local'] = {'symptoms': []}  # Both vital hints remain unresolved even after repair.
    clock = [1000.0]
    monkeypatch.setattr(worker.time, 'monotonic', lambda: clock[0])
    original = worker.extract_llm.local_llm.chat

    attempts = []
    resolve = False

    def slow(prompt, **kwargs):
        history = kwargs.get('history')
        request = history[0]['content'] if history else prompt
        target = request.rsplit('<<<', 1)[1].split('>>>')[0].strip()
        attempts.append((bool(history), pieces.index(target + '\n')))
        if resolve:
            sbp, dbp = [(120, 80), (131, 81)][attempts[-1][1]]
            answers['local'] = {'symptoms': [], 'vitals': {'sbp': sbp, 'dbp': dbp}}
        response = original(prompt, **kwargs)
        clock[0] += 90
        return response

    monkeypatch.setattr(worker.extract_llm.local_llm, 'chat', slow)
    monkeypatch.setattr(worker.extract_llm.local_llm, 'admitted_chat', lambda client, prompt, **kw: slow(prompt, **kw))
    def visit(**options):
        # Cursor scans can return idle between bounded passes.
        for _ in range(4):
            result = worker.run_pending(ledger, cfg, stage='local', **options)
            if result['done'] or result['deferred']:
                return result
        raise AssertionError('no eligible page')

    def records():
        return len(ledger.artifacts(worker.attachment_inference_checkpoints.REPAIR_KIND))

    # One call fits a pass. The page counts only after the repair of every chunk has finished.
    each_once = [(False, 0), (False, 1), (True, 0), (True, 1)]
    for sent in range(1, 5):
        assert visit()['deferred'] == 1
        assert attempts == each_once[:sent]
        assert records() == (1 if sent == 4 else 0)
    # Both repairs are finished. Later visits replay them without a call and then stop.
    for count in (2, 3):
        assert visit()['defer_reasons'] == {'quality_unresolved': 1}
        assert records() == count
    assert visit()['defer_reasons'] == {'quality_paused': 1}
    assert attempts == each_once and records() == 3
    assert worker.current(ledger.db, 1, key, cfg=cfg) is None and not cloud_calls

    # An operator retry with a larger slot sends both repairs, the second chunk first.
    # Keep the last reading in source order.
    resolve = True
    assert visit(deadline=clock[0] + 300, retry_failed_before=time.time())['done'] == 1
    assert not cloud_calls
    assert attempts[4:] == [(True, 1), (True, 0)]
    current = worker.current(ledger.db, 1, key, cfg=cfg)
    assert current['ready'] and current['document']['vitals'] == {'sbp': 131, 'dbp': 81}


_TWO_PIECES = '合成の経過記録です。\n' * 2


@pytest.mark.parametrize('other_parent', [None, 2])
def test_checkpoint_history_is_scoped_to_the_attachment_post(page_store, other_parent):
    ledger, cfg, key, *_ = page_store
    ledger.save_messages([_message(mid=2, body='合成の別の投稿')], project_id=1)
    source = original_source_keys.source(ledger.db, 1, key)
    cp = worker.attachment_inference_checkpoints

    def load():
        return cp.local_checkpoints(ledger, source, cfg, write=lambda save: save())

    assert source['message_id'] == 0 and source['parent_message_id'] == 1
    assert load()['on_split'](0, 4)
    assert load()['splits_in'] == {0: 4}
    row = ledger.db.execute('SELECT artifact_id, meta FROM artifacts WHERE kind=?', (cp.KIND,)).fetchone()
    with ledger.db:
        ledger.db.execute('UPDATE artifacts SET message_id=? WHERE artifact_id=?', (other_parent, row[0]))
    assert not load()['splits_in']
    assert load()['on_split'](0, 4)
    # A corrupt row supersedes earlier work only within its own post.
    ledger.artifact_add(cp.KIND, '{', project_id=1, message_id=other_parent, meta=json.loads(row[1]))
    assert load()['splits_in'] == {0: 4}
    ledger.artifact_add(cp.KIND, '{', project_id=1, message_id=1, meta=json.loads(row[1]))
    assert not load()['splits_in']


@pytest.mark.parametrize('page_store', [(_TWO_PIECES,)], indirect=True)
@pytest.mark.parametrize('other_parent', [None, 2])
def test_repair_cursor_rechecks_the_post_at_write_time(page_store, monkeypatch, other_parent):
    ledger, cfg, key, *_ = page_store
    ledger.save_messages([_message(mid=2, body='合成の別の投稿')], project_id=1)
    source = original_source_keys.source(ledger.db, 1, key)
    cp = worker.attachment_inference_checkpoints
    monkeypatch.setattr(worker.extract_llm, '_CHUNK_SIZE', len(_TWO_PIECES) // 2)
    leaf = worker.extract_llm._EvidenceLeaf({'symptoms': [], '_quality_status': 'pending'},
                                          {'providers': ['local'], 'complete': True})
    initial = cp.local_checkpoints(ledger, source, cfg, write=lambda save: save())
    assert initial['on_chunk'](0, leaf) and initial['on_chunk'](1, leaf)

    def move_before_write(save):
        with ledger.db:
            ledger.db.execute('UPDATE artifacts SET message_id=? WHERE artifact_id='
                              '(SELECT min(artifact_id) FROM artifacts WHERE kind=?)', (other_parent, cp.KIND))
        return save()

    state = cp.local_checkpoints(ledger, source, cfg, write=move_before_write)
    assert state['local_repair_first'] == 0
    leaf['_quality_status'] = 'started'
    assert not state['on_chunk'](0, leaf)
    assert not ledger.db.execute("SELECT 1 FROM artifacts WHERE kind=? AND json_extract(meta,'$.repair_cursor') "
                                 "IS NOT NULL", (cp.KIND,)).fetchone()
    restored = cp.local_checkpoints(ledger, source, cfg, write=lambda save: save())
    assert list(restored['chunks_in']) == [1]


@pytest.mark.parametrize('page_store', [(_TWO_PIECES,) * 10], indirect=True)
def test_repair_position_is_independent_for_each_page(page_store, monkeypatch):
    ledger, cfg, key, _, cloud_calls, _ = page_store
    assert _run(ledger, cfg)['done'] == 1
    document = worker.current(ledger.db, 1, key, cfg=cfg)['document']
    leaf = worker.extract_llm._EvidenceLeaf(document, {'providers': ['local'], 'complete': True})
    leaf['_quality_status'] = 'pending'
    monkeypatch.setattr(worker.extract_llm, '_CHUNK_SIZE', len(_TWO_PIECES) // 2)
    generation = worker.writer_lock.updater_state()

    def load(page):
        source = original_source_keys.source(ledger.db, 1, key.rsplit(':', 1)[0] + f':{page}')
        return worker._local_checkpoints(ledger, source, cfg, generation)

    for page in range(1, 11):
        cp = load(page)
        assert cp['on_chunk'](0, leaf) and cp['on_chunk'](1, leaf)
    before = len(ledger.artifacts(worker._CHECKPOINT_KIND))
    leaf['_quality_status'] = 'started'
    for page in range(1, 11):
        cp = load(page)
        assert cp['local_repair_first'] == 0
        assert cp['on_chunk'](0, leaf)
        # The next start is saved, then the remaining budget falls below admission.
        # Releasing that unsent start must not send the next pass back to the first piece.
        assert cp['on_chunk'](1, leaf)
        leaf['_quality_status'] = 'pending'
        assert cp['on_chunk'](1, leaf)
        leaf['_quality_status'] = 'started'
    for page in range(1, 11):
        cp = load(page)
        assert cp['local_repair_first'] == 1
        assert all(chunk['_quality_status'] == 'pending' for chunk in cp['chunks_in'].values())
        assert cp['on_chunk'](1, leaf)
    assert load(1)['local_repair_first'] == 0
    assert len(ledger.artifacts(worker._CHECKPOINT_KIND)) == before
    assert not cloud_calls


_GAP_PAGE = '体温は38.5℃。発熱あり。'


def _leaf(ledger, cfg, key):
    source = original_source_keys.source(ledger.db, 1, key)
    checkpoint = worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state())
    return checkpoint, checkpoint['chunks_in'][0]


@pytest.mark.parametrize('page_store', [(_GAP_PAGE,)], indirect=True)
def test_finished_unresolved_repair_is_replayed_without_a_call(page_store):
    ledger, cfg, key, calls, cloud_calls, _ = page_store
    assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_unresolved': 1}
    assert len(calls) == 2  # the first pass and its one repair
    _, leaf = _leaf(ledger, cfg, key)
    assert '_quality_status' not in leaf
    assert leaf['_quality_result']['state'] == 'unresolved'
    assert leaf['_quality_result']['remaining_hint_candidates'] > 0
    saved = len(ledger.artifacts(worker._CHECKPOINT_KIND))
    assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_unresolved': 1}
    assert len(calls) == 2 and not cloud_calls
    assert len(ledger.artifacts(worker._CHECKPOINT_KIND)) == saved
    assert not ledger.artifacts(worker.KIND) and worker.current(ledger.db, 1, key, cfg=cfg) is None


# An earlier version saved a finished unresolved leaf as 'pending' too.
@pytest.mark.parametrize('state', ['pending', 'started', 'skipped_budget', 'dispatch_unknown'])
@pytest.mark.parametrize('page_store', [(_GAP_PAGE,)], indirect=True)
def test_unfinished_or_earlier_saved_leaf_is_repaired_once_more(page_store, state):
    ledger, cfg, key, calls, cloud_calls, _ = page_store
    assert _visit_local(ledger, cfg)['deferred'] == 1
    checkpoint, finished = _leaf(ledger, cfg, key)
    leaf = worker.extract_llm._EvidenceLeaf(
        {name: value for name, value in finished.items() if name != '_quality_result'}, finished.provider_evidence)
    if state in ('pending', 'started'):
        leaf['_quality_status'] = state
    else:
        leaf['_quality_result'] = {**finished['_quality_result'], 'state': state}
    assert checkpoint['on_chunk'](0, leaf)
    _, restored = _leaf(ledger, cfg, key)
    assert restored['_quality_status'] == 'pending' and '_quality_result' not in restored
    before = len(calls)
    for _ in range(2):
        assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_unresolved': 1}
        assert len(calls) == before + 1
    assert _leaf(ledger, cfg, key)[1]['_quality_result']['state'] == 'unresolved'
    assert not cloud_calls


@pytest.mark.parametrize('page_store', [('倦怠感あり。',)], indirect=True)
def test_attribute_only_loss_pauses_after_three_visits_without_a_repair(page_store, monkeypatch):
    _tick(monkeypatch)
    ledger, cfg, key, calls, cloud_calls, answers = page_store
    # The quote leaves the state open: the value is lost and a repair cannot be asked to fix it.
    answers['local'] = {'symptoms': [{'text': '倦怠感', 'negated': False, 'subject': 'patient',
                                      'status': 'resolved', 'evidence': '倦怠感あり。'}]}
    for _ in range(3):
        assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_unresolved': 1}
        assert len(calls) == 1
    assert _leaf(ledger, cfg, key)[1]['_quality_result'] == {'state': 'unresolved', 'remaining_hint_candidates': 0}
    assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_paused': 1}
    assert len(calls) == 1 and not cloud_calls and not ledger.artifacts(worker.KIND)
    # Reconsidering a saved candidate cannot supply evidence absent from the source.
    cutoff = time.time()
    assert _visit_local(ledger, cfg, retry_failed_before=cutoff)['defer_reasons'] == {'quality_unresolved': 1}
    for options in ({'retry_failed_before': cutoff}, {}):
        assert _visit_local(ledger, cfg, **options)['defer_reasons'] == {'quality_paused': 1}
    assert len(calls) == 1 and not cloud_calls and not ledger.artifacts(worker.KIND)

    # A changed page does need a fresh extraction, with no old pause or candidate.
    _long_page(ledger, key, '完全合成の経過記録です。')
    answers['local'] = {'symptoms': []}
    assert _visit_local(ledger, cfg)['done'] == 1
    assert len(calls) == 2 and not cloud_calls
    assert worker.current(ledger.db, 1, key, cfg=cfg)['ready']


@pytest.mark.parametrize('interrupted', [False, True], ids=['same-run', 'next-scheduled-run'])
def test_split_manual_retry_keeps_the_completed_and_unrepairable_pieces(page_store, monkeypatch, interrupted):
    ledger, cfg, key, calls, cloud_calls, answers = page_store
    _tick(monkeypatch)
    first, second = '合成の通常記録です。\n', '倦怠感あり。\n'
    _long_page(ledger, key, first + second)
    monkeypatch.setattr(worker.extract_llm, '_CHUNK_SIZE', len(first))
    assert worker.extract_llm.plan_chunks(first + second, len(first)) == [first, second]
    original = worker.extract_llm.local_llm.chat
    pieces = []

    def local(prompt, **kwargs):
        target = prompt.rsplit('<<<', 1)[1].split('>>>')[0].strip()
        pieces.append(target)
        unresolved = {'text': '倦怠感', 'negated': False, 'subject': 'patient',
                      'status': 'resolved', 'evidence': '倦怠感あり。'}
        answers['local'] = {'symptoms': [unresolved] if target == second.strip() else []}
        return original(prompt, **kwargs)

    monkeypatch.setattr(worker.extract_llm.local_llm, 'chat', local)
    monkeypatch.setattr(worker.extract_llm.local_llm, 'admitted_chat', lambda client, prompt, **kw: local(prompt, **kw))
    for _ in range(3):
        assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_unresolved': 1}
    assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_paused': 1}
    assert pieces == [first.strip(), second.strip()]
    cutoff = time.time()
    if interrupted:
        # Stop after saving the retry intent. The next visit can use both saved candidates.
        source = {**original_source_keys.source(ledger.db, 1, key), '_feedback_revision': 0}
        worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state(), retry_failed_before=cutoff)
    retry = {} if interrupted else {'retry_failed_before': cutoff}
    assert _visit_local(ledger, cfg, **retry)['defer_reasons'] == {'quality_unresolved': 1}
    for options in ({'retry_failed_before': cutoff}, {}):
        assert _visit_local(ledger, cfg, **options)['defer_reasons'] == {'quality_paused': 1}
    # Missing evidence for a status cannot be repaired by resending the same text.
    assert _visit_local(ledger, cfg, retry_failed_before=time.time())['defer_reasons'] == {'quality_unresolved': 1}
    assert pieces == [first.strip(), second.strip()]
    assert len(calls) == 2 and not cloud_calls and not ledger.artifacts(worker.KIND)
    assert worker.current(ledger.db, 1, key, cfg=cfg) is None


@pytest.mark.parametrize('page_store', [('本人は合成薬Aを内服中です。',)], indirect=True)
def test_page_that_lost_only_a_descriptive_attribute_is_saved_at_the_first_visit(page_store):
    ledger, cfg, key, calls, cloud_calls, answers = page_store
    # The page never states the dose: it is removed as a detail, and the page still reads as complete.
    answers['local'] = {'symptoms': [], 'meds': [{'name': '合成薬A', 'status': 'current', 'subject': 'patient',
                                                  'negated': False, 'dose': '10mg', 'evidence': '合成薬Aを内服中です'}]}
    assert _visit_local(ledger, cfg)['done'] == 1
    saved = worker.current(ledger.db, 1, key, cfg=cfg)
    assert saved['ready'] is True and saved['document']['_details_dropped'] == 1
    assert saved['document']['meds'][0]['dose'] is None and saved['document']['meds'][0]['unverified'] is True
    assert len(calls) == 1 and not cloud_calls and not ledger.artifacts(worker.attachment_inference_checkpoints.REPAIR_KIND)


@pytest.mark.parametrize('page_store', [(_GAP_PAGE,)], indirect=True)
def test_operator_retry_sends_the_repair_of_a_paused_page_once(page_store, monkeypatch):
    _tick(monkeypatch)
    ledger, cfg, key, calls, cloud_calls, _ = page_store
    for _ in range(3):
        _visit_local(ledger, cfg)
    assert _visit_local(ledger, cfg)['defer_reasons'] == {'quality_paused': 1}
    assert len(calls) == 2
    # The cutoff stays the same for one whole run, however often it comes back to the page.
    cutoff = time.time()
    assert _visit_local(ledger, cfg, retry_failed_before=cutoff)['defer_reasons'] == {'quality_unresolved': 1}
    assert len(calls) == 3
    assert _leaf(ledger, cfg, key)[1]['_quality_result']['state'] == 'unresolved'
    for options in ({'retry_failed_before': cutoff}, {}):
        assert _visit_local(ledger, cfg, **options)['defer_reasons'] == {'quality_paused': 1}
    assert len(calls) == 3 and not cloud_calls and not ledger.artifacts(worker.KIND)


@pytest.fixture
def paused_four_chunks(page_store, monkeypatch):
    """A paused page of four chunks whose repairs do not fit in one visit."""
    ledger, cfg, key, _, cloud_calls, answers = page_store
    _tick(monkeypatch)
    readings = [(120, 80), (131, 81), (142, 82), (153, 83)]
    pieces = [f'本人の血圧{sbp}/{dbp}です。' + '合成記録。' * 350 + '\n' for sbp, dbp in readings]
    assert worker.extract_llm.plan_chunks(''.join(pieces), 3000) == pieces
    _long_page(ledger, key, ''.join(pieces))
    clock = [1000.0]
    monkeypatch.setattr(worker.time, 'monotonic', lambda: clock[0])
    original = worker.extract_llm.local_llm.chat
    attempts, resolve = [], []

    def slow(prompt, **kwargs):
        history = kwargs.get('history')
        request = history[0]['content'] if history else prompt
        index = pieces.index(request.rsplit('<<<', 1)[1].split('>>>')[0].strip() + '\n')
        attempts.append((bool(history), index))
        answers['local'] = {'symptoms': []}
        if resolve:
            answers['local']['vitals'] = dict(zip(('sbp', 'dbp'), readings[index]))
        response = original(prompt, **kwargs)
        clock[0] += 90
        return response

    monkeypatch.setattr(worker.extract_llm.local_llm, 'chat', slow)
    monkeypatch.setattr(worker.extract_llm.local_llm, 'admitted_chat', lambda client, prompt, **kw: slow(prompt, **kw))

    def visit(**options):
        for _ in range(4):
            result = worker.run_pending(ledger, cfg, stage='local', deadline=clock[0] + 300, **options)
            if result['done'] or result['deferred']:
                return result
        raise AssertionError('no eligible page')

    sent = []
    while visit().get('defer_reasons') != {'quality_paused': 1}:
        sent.append(len(attempts))
    assert sent == [3, 6, 8, 8, 8]  # the first passes, each repair once, then two replays
    attempts.clear()
    yield ledger, cfg, key, visit, attempts, resolve
    assert not cloud_calls


@pytest.mark.parametrize('same_cutoff', [False, True], ids=['scheduled-visit', 'same-retry-run'])
@pytest.mark.parametrize('resolved', [False, True], ids=['still-unresolved', 'repairs-resolve'])
def test_interrupted_operator_retry_continues_with_the_remaining_chunks(paused_four_chunks, same_cutoff, resolved):
    ledger, cfg, key, visit, attempts, resolve = paused_four_chunks
    kind = worker.attachment_inference_checkpoints.REPAIR_KIND
    if resolved:
        resolve.append(True)
    cutoff = time.time()
    assert visit(retry_failed_before=cutoff)['deferred'] == 1
    assert len(attempts) == 3 and len(ledger.artifacts(kind)) == 3  # one chunk is left and nothing is recorded
    options = {'retry_failed_before': cutoff} if same_cutoff else {}
    result = visit(**options)
    assert sorted(attempts) == [(True, index) for index in range(4)]  # each repair is sent once
    if resolved:
        assert result['done'] == 1 and worker.current(ledger.db, 1, key, cfg=cfg)['ready']
        return
    assert result['defer_reasons'] == {'quality_unresolved': 1} and len(ledger.artifacts(kind)) == 4
    assert visit(**options)['defer_reasons'] == {'quality_paused': 1}
    assert len(attempts) == 4 and not ledger.artifacts(worker.KIND)


def test_operator_retry_is_kept_even_when_no_chunk_was_reached(paused_four_chunks):
    ledger, cfg, key, visit, attempts, _ = paused_four_chunks
    cp = worker.attachment_inference_checkpoints
    source = {**original_source_keys.source(ledger.db, 1, key), '_feedback_revision': 0}
    assert cp.repair_paused(ledger.db, source, cfg)
    # The visit ends right after it opened the page: no repair has been sent.
    worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state(), retry_failed_before=time.time())
    assert not cp.repair_paused(ledger.db, source, cfg)
    restored = worker._local_checkpoints(ledger, source, cfg, worker.writer_lock.updater_state())['chunks_in']
    assert [leaf.get('_quality_status') for leaf in restored.values()] == ['pending'] * 4
    visit()
    visit()
    assert sorted(attempts) == [(True, index) for index in range(4)]
    assert cp.repair_paused(ledger.db, source, cfg)
