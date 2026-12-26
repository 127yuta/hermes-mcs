"""OCR pages enter patient context only as ready, independently grounded originals."""
import json
from types import SimpleNamespace
import sys

import pytest

import mcs_queries
import original_source_keys
import patient_context_plan as plan
import patient_context_projection as context_projection
import patient_context_refresh as refresh
import semantic_audit
from mcs_util import payload_hash
from test_ocr_original_sources import seeded


@pytest.fixture
def source_store(tmp_path, monkeypatch):
    led, key = seeded(tmp_path)
    result = {'artifact_id': 100, 'result_hash': payload_hash(['local']), 'ready': False,
              'document': {'patient_context': []}}
    monkeypatch.setitem(sys.modules, 'attachment_extraction', SimpleNamespace(current=lambda *a, **kw: dict(result)))
    yield led, key, result
    led.close()


def test_current_sources_keep_ocr_separate_and_pending_visible(source_store):
    led, key, result = source_store
    sources = list(mcs_queries.patient_context_sources(led.db, 1))
    chat, page = next(s for s in sources if s['source'] == 'chat'), next(s for s in sources if s['source'] == 'attachment_ocr')
    assert chat['body_text'] == '合成チャット本文'
    assert page['source_key'] == key and page['message_id'] == 0
    assert not plan.source_usable(page) and not refresh._sources_intact([page])
    before = plan.source_signature(page)
    result.update(ready=True, result_hash=payload_hash(['cloud']))
    ready = next(mcs_queries.patient_context_sources(led.db, 1, mid=key))
    assert plan.source_usable(ready) and refresh._sources_intact([ready])
    assert plan.source_signature(ready) != before
    assert ready['posted_at_ts'] is ready['sender_name'] is None
    assert list(mcs_queries.patient_context_sources(led.db, 2, mid=key)) == []


def test_ocr_paid_binding_preserves_retention_and_rejects_changed_content(source_store):
    led, key, result = source_store
    result['ready'] = True
    sources = list(mcs_queries.patient_context_sources(led.db, 1, mid=key))
    snapshot = {'sources': sources, 'scan_source_sig': payload_hash(['sources']), 'contract': 'synthetic',
                'route': {'provider': None}}
    before = refresh._cloud_input_binding(led.db, 1, snapshot)
    led.db.execute('UPDATE attachments SET downloaded_at=2 WHERE attachment_id=1')
    assert refresh._cloud_input_binding(led.db, 1, snapshot) == before
    led.db.execute("UPDATE attachments SET sha256=? WHERE attachment_id=1", ('b' * 64,))
    with pytest.raises(ValueError, match='patient_context_cloud_source_changed'):
        refresh._cloud_input_binding(led.db, 1, snapshot)


def test_ocr_quality_sources_and_facts_require_exact_original_quotes(source_store):
    led, key, result = source_store
    result['ready'] = True
    source = next(mcs_queries.patient_context_sources(led.db, 1, mid=key))
    body = source['body_text']
    items = [{'category': 'medication_management', 'text': body, 'evidence': body, 'subject': 'patient', 'details': []}]
    facts = plan.source_facts(source, items, workday_id='synthetic', discovery='scan', found_at=1)
    assert facts and plan.validated_source_facts(source, facts) == facts
    index = semantic_audit._patient_quality_sources([source])
    assert semantic_audit._patient_quality_facts(facts, index)
    with pytest.raises(ValueError, match='patient_quality_fact_invalid'):
        semantic_audit._patient_quality_facts([{**facts[0], 'evidence': '別の合成原文'}], index)
    assert original_source_keys.source(led.db, 1, key)['body_text'] == body


OCR_CFG = {'attachment_ocr': {'enabled': True, 'executable': '/synthetic/ocr'}, 'semantic': {'mode': 'off'}}


def test_attachment_coverage_distinguishes_pending_ready_and_opt_out(source_store):
    led, key, result = source_store
    pending = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert not pending['complete'] and pending['clinical_pending'] == 1
    assert pending['ocr_complete'] == 1 and pending['pending'] == 0
    result['ready'] = True
    ready = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert ready['complete'] and ready['clinical_pending'] == 0
    assert ready['signature'] != pending['signature']
    disabled = {'attachment_ocr': {'enabled': False}}
    assert mcs_queries.attachment_ocr_coverage(led.db, 1, disabled)['complete']
    assert not any(s['source'] == 'attachment_ocr' for s in mcs_queries.patient_context_sources(led.db, 1, cfg=disabled))
    led.db.execute('DELETE FROM artifacts WHERE artifact_id=?', (original_source_keys.parse(key)[1],))
    unknown = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert not unknown['complete'] and unknown['pending'] == 1
    assert 'original_pruned' not in unknown


def _text_pages(led, key, *texts):
    import attachment_ocr
    pages = [dict(page=i, engine="pdf_text", text=text, text_hash=attachment_ocr._hash(text))
             for i, text in enumerate(texts, 1)]
    _store_pages(led, key, pages, "complete")


@pytest.mark.parametrize("hydrate", [True, False])
def test_source_scan_reuses_validation_but_rechecks_each_page(source_store, monkeypatch, hydrate):
    import attachment_ocr
    led, key, result = source_store
    _text_pages(led, key, "合成の1頁目", "", "合成の3頁目")
    validated, checked = [], []
    completed = attachment_ocr._completed

    def counted(document):
        validated.append(document["artifact_id"])
        return completed(document)

    def analyze(db, pid, page, **kwargs):
        checked.append(page)
        assert original_source_keys.source(db, pid, page)["source_key"] == page
        return dict(result, ready=page == key)

    monkeypatch.setattr(sys.modules["attachment_extraction"], "current", analyze)
    with monkeypatch.context() as direct:
        direct.setattr(mcs_queries, "_can_share_message_reads", lambda db: False)
        expected = list(mcs_queries.attachment_ocr_sources(led.db, 1, hydrate=hydrate, cfg=OCR_CFG))
    checked.clear()
    monkeypatch.setattr(attachment_ocr, "_completed", counted)
    pages = mcs_queries.attachment_ocr_sources(led.db, 1, hydrate=hydrate, cfg=OCR_CFG)
    first = next(pages)
    assert mcs_queries._message_reads.get() is None
    assert [first, *pages] == expected
    assert validated == [original_source_keys.parse(key)[1]]
    assert checked == [key, expected[2]["source_key"]]
    assert [s["extraction_ready"] for s in expected] == [True, True, False]


def test_source_scan_checks_replacement_and_rollback_between_pages(source_store):
    led, key, _ = source_store
    artifact = original_source_keys.parse(key)[1]
    _text_pages(led, key, "合成1", "変更2", "変更3")
    changed = led.db.execute("SELECT content FROM artifacts WHERE artifact_id=?", (artifact,)).fetchone()[0]
    _text_pages(led, key, "合成1", "合成2", "合成3")
    pages = mcs_queries.attachment_ocr_sources(led.db, 1, cfg=OCR_CFG)
    with mcs_queries.current_message_read_scope(led.db):
        outer = mcs_queries._message_reads.get()
        assert next(pages)["body_text"] == "合成1"
        assert mcs_queries._message_reads.get() is outer and outer.ocr_document is None
        led.db.execute("SAVEPOINT replace_page")
        led.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (changed, artifact))
        assert next(pages)["body_text"] == "変更2"
        led.db.execute("ROLLBACK TO replace_page")
        assert next(pages)["body_text"] == "合成3"
        led.db.execute("RELEASE replace_page")
        pages.close()
        assert mcs_queries._message_reads.get() is outer and outer.ocr_document is None


@pytest.mark.parametrize("mutation", [
    "UPDATE patients SET fetch_state='forbidden' WHERE project_id=1",
    "UPDATE messages SET body_state='deleted' WHERE message_id=10",
    "UPDATE attachments SET state='withdrawn' WHERE attachment_id=1",
    "UPDATE artifacts SET content=replace(content, 'pdf_text', 'not_text') WHERE kind='attachment_ocr_v1'",
])
def test_source_scan_drops_unavailable_documents_between_pages(source_store, mutation):
    led, key, _ = source_store
    _text_pages(led, key, "合成1", "合成2", "合成3")
    pages = mcs_queries.attachment_ocr_sources(led.db, 1, cfg=OCR_CFG)
    assert next(pages)["original_available"]
    led.db.execute("UPDATE attachments SET state='pruned' WHERE attachment_id=1")
    assert not next(pages)["original_available"]
    led.db.execute(mutation)
    assert list(pages) == []
    assert mcs_queries._message_reads.get() is None


def test_coverage_validates_one_document_but_binds_every_page(source_store, monkeypatch):
    import attachment_ocr
    led, key, result = source_store
    artifact = original_source_keys.parse(key)[1]
    _text_pages(led, key, "合成の1頁目", "", "合成の3頁目")
    keys = [f"attachment_ocr:{artifact}:{i}" for i in (1, 2, 3)]
    originals = {k: original_source_keys.source(led.db, 1, k) for k in keys}
    reads, checked = [], []
    latest = attachment_ocr._latest

    def counted(db, source):
        reads.append(source["attachment_id"])
        return latest(db, source)

    def analyze(db, pid, page, **kwargs):
        checked.append(page)
        record = original_source_keys.source(db, pid, page)
        assert record == originals[page]
        record["body_text"] = "caller change"
        assert original_source_keys.source(db, pid, page) == originals[page]
        assert mcs_queries._pinned_ocr_document(db, 2, artifact) is None
        assert mcs_queries._pinned_ocr_document(db, pid, artifact + 1) is None
        return dict(result, ready=page != keys[2])

    monkeypatch.setattr(sys.modules["attachment_extraction"], "current", analyze)
    with monkeypatch.context() as direct:
        direct.setattr(mcs_queries, "_pinned_ocr_document", lambda *args: None)
        expected = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    checked.clear()
    monkeypatch.setattr(attachment_ocr, "_latest", counted)
    assert mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG) == expected
    assert reads == [1] and checked == [keys[0], keys[2]]
    assert expected["clinical_pending"] == 1 and not expected["complete"]
    assert mcs_queries._message_reads.get() is None


def test_coverage_drops_the_document_on_withdrawal_and_interruption(source_store, monkeypatch):
    led, key, _ = source_store
    artifact = original_source_keys.parse(key)[1]
    scopes = []

    def interrupt(db, pid, page, **kwargs):
        scopes.append(mcs_queries._message_reads.get())
        assert mcs_queries._pinned_ocr_document(db, pid, artifact) is not None
        db.execute("UPDATE attachments SET state='withdrawn' WHERE attachment_id=1")
        assert original_source_keys.source(db, pid, page) is None
        raise RuntimeError("interrupted")

    monkeypatch.setattr(sys.modules["attachment_extraction"], "current", interrupt)
    with mcs_queries.current_message_read_scope(led.db):
        outer = mcs_queries._message_reads.get()
        with pytest.raises(RuntimeError, match="interrupted"):
            mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
        assert mcs_queries._message_reads.get() is outer
        assert scopes[0].db is None and scopes[0].ocr_document is None
        assert led.db.in_transaction and original_source_keys.source(led.db, 1, key) is None
    led.db.rollback()
    assert original_source_keys.source(led.db, 1, key) is not None


@pytest.mark.parametrize("operation", ["coverage", "sources"])
def test_coverage_witness_replays_its_own_reads_and_detects_withdrawal(source_store, operation):
    import time
    import patient_readiness_witness as witness
    led, _, _ = source_store
    deadline = time.monotonic() + 60
    def read(db):
        if operation == "sources":
            return list(mcs_queries.attachment_ocr_sources(db, 1, cfg=OCR_CFG))
        return mcs_queries.attachment_ocr_coverage(db, 1, OCR_CFG)

    expected = read(led.db)
    with refresh._candidate_reader(led, deadline) as reader:
        with witness.Recording(reader.db) as recording:
            assert read(reader.db) == expected
            proof = recording.seal()
            assert proof is not None
    with refresh._candidate_reader(led, deadline) as reader:
        assert proof.matches(reader.db, deadline, time.monotonic)
    with led.db:
        led.db.execute("UPDATE attachments SET state='withdrawn' WHERE attachment_id=1")
    with refresh._candidate_reader(led, deadline) as reader:
        assert not proof.matches(reader.db, deadline, time.monotonic)


def test_observed_unsupported_is_excluded_but_failed_is_pending(source_store, monkeypatch):
    import attachment_ocr
    led, _, _ = source_store
    monkeypatch.setattr(attachment_ocr, 'current', lambda *a, **kw: None)
    state = {'state': 'unsupported'}
    monkeypatch.setattr(attachment_ocr, 'view', lambda *a, **kw: state)
    excluded = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert excluded['complete'] and excluded['excluded'] == 1 and excluded['eligible'] == 0
    state['state'] = 'failed'
    failed = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert not failed['complete'] and failed['pending'] == 1


def _ocr_record(led, state):
    """Store a newer OCR outcome for the seeded attachment; it supersedes the complete one."""
    import attachment_ocr
    doc = {'schema': attachment_ocr.SCHEMA, 'runtime_contract': attachment_ocr.RUNTIME_CONTRACT,
           'attachment_id': 1, 'input_sha256': 'a' * 64, 'input_bytes': 32, 'state': state,
           'pages': [], 'attempts': 1, 'next_try': 0, 'reason': 'timeout'}
    led.artifact_add(attachment_ocr.KIND, json.dumps(doc), project_id=1, message_id=10,
                     meta={'attachment_id': 1})
    led.db.commit()


def _prune(led):
    with led.db:
        led.db.execute("UPDATE attachments SET state='pruned',local_path=NULL WHERE attachment_id=1")


def test_pruned_attachment_without_ocr_completes_coverage_as_original_pruned(source_store):
    led, key, _ = source_store
    before = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    artifact_id = original_source_keys.parse(key)[1]
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE artifact_id=?', (artifact_id,))
    _prune(led)
    coverage = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert coverage['complete'] and coverage['excluded'] == 1
    assert coverage['original_pruned'] == 1 and coverage['pending'] == 0
    assert coverage['signature'] != before['signature']


def test_patient_context_status_shows_the_original_pruned_count(source_store):
    import notify_views
    led, key, _ = source_store
    with led.db:
        led.db.execute('DELETE FROM artifacts WHERE artifact_id=?', (original_source_keys.parse(key)[1],))
    _prune(led)
    processing = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    ev = {'coverage': {'context': {'attachments': {'count': 1, 'analysis': 'complete', 'processing': processing}}}}
    lines = notify_views.context_status_lines(led.db, 1, ev, history=False)
    # Complete coverage must not read as a reviewed attachment: the unobtained count is shown.
    assert '添付 1件（内容の点検完了・OCR文字起こし完了 0件・原本未取得 1件）' in lines


def _table_only_page(led, key, monkeypatch=None):
    """Store the attachment as one page whose only table could not be placed (empty text)."""
    import attachment_ocr
    pages = [{'page': 1, 'engine': 'yomitoku', 'text': '', 'text_hash': attachment_ocr._hash(''),
              'tables_unrecovered': 1}]
    _store_pages(led, key, pages, "empty")


def _store_pages(led, key, pages, state):
    import attachment_ocr
    artifact_id = original_source_keys.parse(key)[1]
    doc = json.loads(led.db.execute('SELECT content FROM artifacts WHERE artifact_id=?', (artifact_id,)).fetchone()[0])
    doc.update(state=state, pages=pages,
               text_hash=attachment_ocr._hash(json.dumps(pages, ensure_ascii=False, sort_keys=True)))
    with led.db:
        led.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(doc), artifact_id))


def test_patient_context_status_shows_the_unrecovered_table_count(source_store):
    import notify_views
    led, key, _ = source_store
    _table_only_page(led, key)
    processing = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert processing['complete'] and processing['tables_unrecovered'] == 1
    ev = {'coverage': {'context': {'attachments': {'count': 1, 'analysis': 'complete', 'processing': processing}}}}
    lines = notify_views.context_status_lines(led.db, 1, ev, history=False)
    # A table-only page has no text to review: the unread table is shown beside the completion.
    assert '添付 1件（内容の点検完了・OCR文字起こし完了 1件・読み取れなかった表 1件）' in lines


def test_the_unrecovered_table_count_leaves_the_scan_signature_alone(source_store, monkeypatch):
    import attachment_ocr
    led, key, _ = source_store
    _table_only_page(led, key)
    counted = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    monkeypatch.setattr(attachment_ocr, 'tables_unrecovered', lambda pages: 0)
    uncounted = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    # The count follows from the stored OCR document the signature already binds, so showing it
    # never reopens a patient's context scan.
    assert 'tables_unrecovered' not in uncounted
    assert counted['signature'] == uncounted['signature']


@pytest.mark.parametrize(('state', 'pruned', 'complete', 'excluded'), [
    # A due retry on a retained original is still OCR work, whatever the record calls it.
    ('unavailable', False, False, 0),
    # A recorded failure is not a confirmed loss even after the original is gone.
    ('failed', True, False, 0),
    # The runtime already refused the format; pruning does not turn it into a loss.
    ('unsupported', True, True, 1),
])
def test_recorded_ocr_outcome_is_never_counted_as_original_pruned(source_store, state, pruned, complete, excluded):
    led, _, _ = source_store
    _ocr_record(led, state)
    if pruned:
        _prune(led)
    coverage = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    assert coverage['complete'] is complete
    assert coverage['excluded'] == excluded and coverage['pending'] == 1 - excluded
    assert 'original_pruned' not in coverage
    assert 'unavailable' not in coverage


@pytest.mark.parametrize(('row_state', 'record', 'identity_state', 'view_state'), [
    ('pending', None, 'pending', 'unavailable'),
    ('failed', None, 'failed', 'unavailable'),
    ('downloaded', 'failed', 'retained', 'failed'),
])
def test_unchanged_pending_attachment_keeps_its_coverage_signature(source_store, row_state, record,
                                                                   identity_state, view_state):
    led, _, _ = source_store
    if record:
        _ocr_record(led, record)
    with led.db:
        led.db.execute('UPDATE attachments SET state=? WHERE attachment_id=1', (row_state,))
    coverage = mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)
    expected = {'complete': False, 'mode': 'on', 'total': 1, 'eligible': 1, 'excluded': 0,
                'ocr_complete': 0, 'clinical_pending': 0, 'pending': 1}
    assert {key: value for key, value in coverage.items() if key != 'signature'} == expected
    stored = list(led.db.execute('SELECT sha256,bytes,downloaded_at FROM attachments '
                                 'WHERE attachment_id=1').fetchone())
    # The signature recipe as released: an attachment whose classification did not change
    # must not send its patient context back for re-evaluation.
    assert coverage['signature'] == payload_hash(
        [expected, [[1, identity_state, *stored, view_state]]])


def test_image_only_post_readiness_releases_after_ocr_inference(source_store, monkeypatch):
    import hashlib
    import time
    led, _, result = source_store
    led.db.execute('UPDATE messages SET body_html=?,body_text=?,content_hash=? WHERE message_id=10',
                   ('<p></p>', '', hashlib.sha256(b'<p></p>').hexdigest()))
    led.db.commit()
    monkeypatch.setattr(refresh.initial_import_state, 'acquisition_status',
                        lambda *a, **kw: {'complete': True, 'signature': payload_hash(['synthetic-acquired'])})
    assert not refresh._inference_ready(led, 1, OCR_CFG, deadline=time.monotonic() + 600)
    result['ready'] = True
    assert refresh._inference_ready(led, 1, OCR_CFG, deadline=time.monotonic() + 600)


def test_selection_reuses_ocr_mode_but_signs_each_scope(source_store, monkeypatch):
    import time
    from unittest.mock import patch
    import patient_context_refresh_readiness as readiness
    from semantic_testkit import _message

    led, key, result = source_store
    led.save_messages([_message(1, body='')], project_id=1)
    _text_pages(led, key, '合成の解析済みページ', '合成の処理待ちページ')
    monkeypatch.setattr(sys.modules['attachment_extraction'], 'current',
                        lambda db, pid, page, **kw: dict(result, ready=page == key))
    deadline = time.monotonic() + 60
    with refresh._candidate_reader(led, deadline) as reader, patch.object(
            mcs_queries, 'attachment_ocr_coverage', wraps=mcs_queries.attachment_ocr_coverage) as coverage:
        whole = refresh._snapshot(reader.db, 1, OCR_CFG, hydrate=False)
        assert whole['attachment_coverage']['clinical_pending'] == 1
        keys = readiness._eligible_source_keys(reader, 1, OCR_CFG, whole, deadline=deadline)
        assert keys == (1, key)
        coverage.assert_called_once_with(reader.db, 1, OCR_CFG)
        # A held overview can advance only when another source is ready.
        for scope, parents, expected in (([1], [1], None), (list(keys), [1, 10], 'held')):
            part = refresh._snapshot(reader.db, 1, OCR_CFG, hydrate=False, source_keys=scope)
            coverage.assert_called_with(reader.db, 1, OCR_CFG, message_ids=parents)
            if key not in scope:
                assert part['attachment_coverage']['signature'] != whole['attachment_coverage']['signature']
            progress = dict(source_scope=scope, source_sig=part['source_sig'], input_sig=part['input_sig'],
                            quality_state='held', next_try=time.time() + 600)
            assert readiness._summary_quality_hold(reader.db, 1, OCR_CFG, progress, whole, {}) == expected
        assert all('mid' not in call.kwargs for call in coverage.call_args_list)


def test_selection_checks_chat_id_before_rejecting_invalid_ocr(source_store):
    import math
    import patient_context_refresh_readiness as readiness
    from semantic_testkit import _message

    led, _, result = source_store
    led.save_messages([_message(1, body='')], project_id=1)
    result['ready'] = True
    invalid = {**OCR_CFG, 'attachment_ocr': {'enabled': None}}
    whole = refresh._snapshot(led.db, 1, OCR_CFG, hydrate=False)
    assert readiness._eligible_source_keys(led, 1, invalid, whole, deadline=math.inf) == ()
    bad = refresh._snapshot(led.db, 1, invalid, hydrate=False)
    assert bad['attachment_coverage']['mode'] == 'invalid'
    assert readiness._eligible_source_keys(led, 1, invalid, bad, deadline=math.inf) == ()
    for cfg, snapshot in ((OCR_CFG, whole), (invalid, bad)):
        for mid in (True, 1.0, '1', -1):
            snapshot['sources'][0]['message_id'] = mid
            with pytest.raises(ValueError, match='^attachment_message_invalid$'):
                readiness._eligible_source_keys(led, 1, cfg, snapshot, deadline=math.inf)


@pytest.mark.parametrize('separate_writer', [False, True])
def test_selected_ocr_proof_rechecks_withdrawal_and_read_failures(source_store, separate_writer):
    import sqlite3
    import time
    from contextlib import closing
    from unittest.mock import patch
    import patient_context_refresh_readiness as readiness

    led, key, result = source_store
    result['ready'] = True
    deadline = time.monotonic() + 60
    whole = refresh._snapshot(led.db, 1, OCR_CFG, hydrate=False)
    keys = readiness._eligible_source_keys(led, 1, OCR_CFG, whole, deadline=deadline)
    assert keys == (key,)
    scope = dict(complete=None, allow_dependency_repair=True, source_keys=list(keys))
    ready, proof, _ = readiness._capture_readiness(led, 1, OCR_CFG, deadline=deadline, **scope)
    assert ready and proof is not None

    def replay(until=deadline):
        return readiness._readiness_for_write(led, 1, OCR_CFG, proof, deadline=until, **scope)[0]

    withdraw = "UPDATE attachments SET state='withdrawn' WHERE attachment_id=1"
    if separate_writer:
        path = led.db.execute('PRAGMA database_list').fetchone()[2]
        with closing(sqlite3.connect(path)) as other, other:
            other.execute(withdraw)
    with led.db:
        led.db.execute('BEGIN IMMEDIATE')
        if not separate_writer:
            assert replay() == 'verified' and replay(0) == 'unknown'
            led.db.execute(withdraw)
        assert replay() == 'changed'
        with patch.object(mcs_queries, 'attachment_ocr_coverage', side_effect=sqlite3.OperationalError):
            assert replay() == 'unknown'
    assert not led.db.execute("SELECT 1 FROM artifacts WHERE kind='cloud_usage_reserve'").fetchone()


def test_ready_ocr_page_progresses_while_parent_chat_pending(source_store):
    import time
    import patient_context_refresh_readiness as readiness
    import patient_context_refresh_sources as sources
    led, key, result = source_store
    result['ready'] = True
    deadline = time.monotonic() + 600
    snapshot = sources._snapshot(led.db, 1, OCR_CFG, hydrate=False)
    # The parent chat has no extraction artifact and stays pending; the ready
    # page is eligible on its own clinical extraction instead.
    assert readiness._eligible_source_keys(led, 1, OCR_CFG, snapshot, deadline=deadline) == (key,)
    assert readiness._inference_ready(led, 1, OCR_CFG, deadline=deadline, source_keys=[key])


def test_ocr_page_scope_still_rejects_unready_page_and_deleted_parent(source_store):
    import time
    import patient_context_refresh_readiness as readiness
    import patient_context_refresh_sources as sources
    led, key, result = source_store
    deadline = time.monotonic() + 600
    result['ready'] = False
    snapshot = sources._snapshot(led.db, 1, OCR_CFG, hydrate=False)
    assert key not in readiness._eligible_source_keys(led, 1, OCR_CFG, snapshot, deadline=deadline)
    assert not readiness._inference_ready(led, 1, OCR_CFG, deadline=deadline, source_keys=[key])
    result['ready'] = True
    led.db.execute("UPDATE messages SET body_state='deleted' WHERE message_id=10")
    led.db.commit()
    snapshot = sources._snapshot(led.db, 1, OCR_CFG, hydrate=False)
    assert key not in readiness._eligible_source_keys(led, 1, OCR_CFG, snapshot, deadline=deadline)
    assert not readiness._inference_ready(led, 1, OCR_CFG, deadline=deadline, source_keys=[key])


@pytest.mark.parametrize('block', ['permission', 'held', 'unstored'])
def test_ocr_page_scope_rejects_blocked_parent(source_store, block):
    """A ready page stays ineligible while its parent chat is permission-held,
    intake-held or carries unstored intake: the parent's own extraction state
    never gates the page, but its availability gates still apply."""
    import time
    import patient_context_refresh_readiness as readiness
    import patient_context_refresh_sources as sources
    import semantic_intake_unstored
    led, key, result = source_store
    result['ready'] = True
    deadline = time.monotonic() + 600
    snapshot = sources._snapshot(led.db, 1, OCR_CFG, hydrate=False)
    assert readiness._eligible_source_keys(led, 1, OCR_CFG, snapshot, deadline=deadline) == (key,)
    assert readiness._inference_ready(led, 1, OCR_CFG, deadline=deadline, source_keys=[key])
    if block == 'permission':
        led.db.execute("UPDATE patients SET fetch_reason='permission_denied' WHERE project_id=1")
    elif block == 'held':
        led.artifact_add('semantic_intake_hold_v1', '{}', project_id=1, model='10')
    else:
        semantic_intake_unstored.record_unstored(led, 1, roots=[10])
    led.db.commit()
    snapshot = sources._snapshot(led.db, 1, OCR_CFG, hydrate=False)
    assert key not in readiness._eligible_source_keys(led, 1, OCR_CFG, snapshot, deadline=deadline)
    assert not readiness._inference_ready(led, 1, OCR_CFG, deadline=deadline, source_keys=[key])


def test_ocr_page_scope_rejects_missing_or_swapped_original(source_store):
    """The selected page must resolve to its retained original: a swapped
    attachment original or a removed OCR artifact drops the source entirely,
    so scoped readiness fails closed instead of adopting stale material."""
    import time
    import original_source_keys
    import patient_context_refresh_readiness as readiness
    import patient_context_refresh_sources as sources
    led, key, result = source_store
    result['ready'] = True
    deadline = time.monotonic() + 600

    def scoped():
        snapshot = sources._snapshot(led.db, 1, OCR_CFG, hydrate=False)
        return (key in readiness._eligible_source_keys(led, 1, OCR_CFG, snapshot, deadline=deadline),
                readiness._inference_ready(led, 1, OCR_CFG, deadline=deadline, source_keys=[key]))

    assert scoped() == (True, True)
    led.db.execute("UPDATE attachments SET sha256=? WHERE attachment_id=1", ('b' * 64,))
    led.db.commit()
    assert scoped() == (False, False)
    led.db.execute("UPDATE attachments SET sha256=? WHERE attachment_id=1", ('a' * 64,))
    led.db.execute('DELETE FROM artifacts WHERE artifact_id=?', (original_source_keys.parse(key)[1],))
    led.db.commit()
    assert scoped() == (False, False)


def test_verified_empty_page_needs_no_clinical_inference(source_store, monkeypatch):
    import json
    import attachment_ocr
    led, key, _ = source_store
    artifact = original_source_keys.parse(key)[1]
    doc = json.loads(led.db.execute('SELECT content FROM artifacts WHERE artifact_id=?', (artifact,)).fetchone()[0])
    doc['state'] = 'empty'
    doc['pages'][0].update(text='', text_hash=attachment_ocr._hash(''))
    doc['text_hash'] = attachment_ocr._hash(json.dumps(doc['pages'], ensure_ascii=False, sort_keys=True))
    led.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(doc), artifact))
    monkeypatch.setitem(sys.modules, 'attachment_extraction', SimpleNamespace(
        current=lambda *a, **kw: pytest.fail('empty original must not need clinical inference')))
    page = next(mcs_queries.patient_context_sources(led.db, 1, mid=key, cfg=OCR_CFG))
    assert page['empty'] and page['extraction_ready'] and refresh._sources_intact([page])
    assert mcs_queries.attachment_ocr_coverage(led.db, 1, OCR_CFG)['complete']


@pytest.mark.parametrize('subject,quote', [
    ('patient', '本人は2026年10月1日、合成薬Aを中止しました。'),
    ('family', '母は2026年10月1日、合成薬Aを中止しました。'),
    ('patient', '本人は2026年10月1日、合成薬Aを中止していません。'),
])
def test_clinical_medication_seed_preserves_quote_subject_and_negation(subject, quote):
    source = {'project_id': 1, 'message_id': 0, 'source_key': 'attachment_ocr:1:1',
              'body_text': quote, 'body_state': 'full', 'content_hash': payload_hash(quote),
              'posted_at': None, 'posted_at_ts': None, 'source': 'attachment_ocr'}
    doc = {'patient_context': [], 'meds': [{'name': '合成薬A', 'subject': subject,
        'status': 'current', 'negated': 'いません' in quote, 'evidence': quote}]}
    items = mcs_queries.attachment_context_items(doc, source)
    assert len(items) == 1 and items[0]['subject'] == subject
    assert items[0]['evidence'] == items[0]['text'] == quote
    assert items[0]['details'] == [{'key': 'drug_name', 'value': '合成薬A', 'evidence': quote}]
    facts = [context_projection.with_temporal(fact, source['body_text']) for fact in
             plan.source_facts(source, items, workday_id='synthetic', discovery='seed', found_at=1)]
    assert facts and facts[0]['source_key'] == source['source_key']
    assert facts[0]['posted_at_ts'] is facts[0]['sender'] is None
    assert facts[0]['temporal']['event_day'] == '2026-10-01'
    assert facts[0]['temporal']['negated'] is ('いません' in quote)


def test_clinical_seed_does_not_infer_dose_from_strength_or_unbound_values():
    quote = '本人は合成薬A 5mg錠を服用しています。用量は不明です。'
    source = {'project_id': 1, 'message_id': 0, 'body_text': quote, 'body_state': 'full',
              'content_hash': payload_hash(quote), 'posted_at_ts': None}
    doc = {'patient_context': [], 'meds': [{'name': '合成薬A', 'dose': '5mg',
        'subject': 'patient', 'status': 'current', 'negated': False, 'evidence': quote}],
        'labs': [{'name': '合成検査', 'value': 99, 'unit': 'mg/dL'}], 'vitals': {'sbp': 200}}
    assert mcs_queries.attachment_context_items(doc, source) == []
    doc['meds'][0].update(unverified=True)
    assert mcs_queries.attachment_context_items(doc, source) == []
