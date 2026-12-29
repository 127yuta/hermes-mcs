"""Synthetic source mutations retain the old OCR dependency proof in the same transaction."""
import json
from unittest.mock import patch

import pytest

import attachment_ocr as ocr
import inference_dependency_loss as loss
import original_source_keys as originals
from mcs_contract import Attachment
from mcs_payload import normalize_message
from semantic_testkit import _message
from test_ocr_original_sources import seeded


def _assert_lost(led, key, before):
    assert originals.binding(led.db, 1, key) != before
    proof = loss.read(led.db, 1)
    assert not proof['complete']
    stored = [json.loads(row[0]) for row in led.db.execute(
        'SELECT content FROM artifacts WHERE kind=?', (loss.KIND,))]
    assert key in {item['origin']['source_key'] for item in stored}
    assert proof['coverage']['reasons']['historical_original_body_unavailable'] >= 1
    assert 'invalid_dependency_proof' not in proof['coverage']['reasons']


@pytest.mark.parametrize('state', ['downloaded', 'pruned'])
def test_capture_checks_only_possible_ocr_sources(tmp_path, monkeypatch, state):
    led, key = seeded(tmp_path)
    try:
        checked = []
        current = ocr.current

        def tracked(db, attachment_id, *args, **kwargs):
            checked.append(attachment_id)
            return current(db, attachment_id, *args, **kwargs)

        monkeypatch.setattr(ocr, 'current', tracked)
        with led.db:
            led.db.execute("UPDATE attachments SET state=? WHERE attachment_id=1", (state,))
            led.db.executemany("INSERT INTO attachments(message_id,file_id,state) VALUES(10,?,?)",
                               [(s, s) for s in ('pending', 'failed', 'withdrawn', 'withheld')])
            captured = ocr.capture_dependencies_tx(led.db, message_id=10)
        assert set(checked) == {1}
        assert [item['source_key'] for _, item in captured] == [key]
    finally:
        led.close()


@pytest.mark.parametrize('mutation', ['delete', 'withdraw', 'download', 'failure'])
def test_ledger_mutation_captures_ocr_before_old_binding_disappears(tmp_path, mutation):
    led, key = seeded(tmp_path)
    try:
        before = originals.binding(led.db, 1, key)
        if mutation == 'download':
            led.attachment_saved(1, '/synthetic/unused', 33, 'b' * 64)
        elif mutation == 'failure':
            led.attachment_failed(1, 'http_404')
        else:
            message = _message(10, body='合成チャット本文')
            if mutation == 'delete':
                message.body_state = 'deleted'
            else:
                message.files_present = True
            led.save_messages([message], project_id=1)
            assert led.db.execute('SELECT state FROM attachments WHERE attachment_id=1').fetchone()[0] == 'withdrawn'
        _assert_lost(led, key, before)
    finally:
        led.close()


@pytest.mark.parametrize('mutation', ['unchanged', 'snippet', 'unknown', 'prune', 'edit', 'reparent', 'same_download'])
def test_same_raw_original_does_not_lose_ocr(tmp_path, mutation):
    led, key = seeded(tmp_path)
    try:
        before = originals.binding(led.db, 1, key)
        if mutation == 'same_download':
            led.attachment_saved(1, '/synthetic/unused', 32, 'a' * 64)
        else:
            if mutation == 'prune':
                with led.db:
                    led.db.execute("UPDATE attachments SET state='pruned' WHERE attachment_id=1")
            message = _message(10, body='変更した合成本文' if mutation == 'edit' else '合成チャット本文',
                               parent=11 if mutation == 'reparent' else None)
            if mutation in ('snippet', 'unknown'):
                message.body_state = mutation
            with patch.object(ocr, 'capture_dependencies_tx', wraps=ocr.capture_dependencies_tx) as capture:
                led.save_messages([message], project_id=1)
            if mutation in ('edit', 'reparent'):
                capture.assert_called_once_with(led.db, message_id=10)
            else:
                capture.assert_not_called()
        assert originals.binding(led.db, 1, key) == before
        assert not led.db.execute("SELECT 1 FROM artifacts WHERE kind=? AND "
            "json_extract(content,'$.origin.source_key')=?", (loss.KIND, key)).fetchone()
    finally:
        led.close()


@pytest.mark.parametrize('partial', [{'comment_snippet': '合成'}, {}])
def test_omitted_files_still_withdraw_after_stored_deletion(tmp_path, partial):
    led, _ = seeded(tmp_path)
    try:
        # A previously deleted post still has a stale, active attachment.
        with led.db:
            led.db.execute("UPDATE messages SET body_state='deleted',body_html='',body_text='' WHERE message_id=10")
        message = normalize_message({'id': 10, **partial}, 1)
        led.save_messages([message], project_id=1)
        assert tuple(led.db.execute(
            'SELECT body_state,state FROM messages JOIN attachments USING(message_id) WHERE attachment_id=1'
        ).fetchone()) == ('deleted', 'withdrawn')
    finally:
        led.close()


def test_unflagged_attachment_is_saved_without_withdrawing_existing_ocr(tmp_path):
    led, key = seeded(tmp_path)
    try:
        before = originals.binding(led.db, 1, key)
        message = _message(10, body='合成チャット本文')
        message.attachments = [Attachment('new', 'synthetic.pdf', '')]
        led.save_messages([message], project_id=1)
        assert led.db.execute("SELECT state FROM attachments WHERE file_id='new'").fetchone()[0] == 'pending'
        assert originals.binding(led.db, 1, key) == before
    finally:
        led.close()


def test_explicit_null_files_withdraw_and_record_ocr_loss_atomically(tmp_path):
    led, key = seeded(tmp_path)
    try:
        before = originals.binding(led.db, 1, key)
        message = normalize_message({'id': 10, 'comment': '<p>合成チャット本文</p>', 'files': None}, 1)
        assert message.files_present and message.attachments == []

        def fail_record(db, snapshot):
            assert snapshot['source_key'] == key
            assert db.execute('SELECT state FROM attachments WHERE attachment_id=1').fetchone()[0] == 'withdrawn'
            raise RuntimeError('synthetic record failure')

        with patch.object(loss, 'record_tx', fail_record):
            with pytest.raises(RuntimeError, match='synthetic record failure'):
                led.save_messages([message], project_id=1)
        assert originals.binding(led.db, 1, key) == before
        led.save_messages([message], project_id=1)
        _assert_lost(led, key, before)
    finally:
        led.close()


def test_invalid_attachment_list_rolls_back_message_edit(tmp_path):
    led, _ = seeded(tmp_path)
    try:
        message = _message(10, body='変更した合成本文')
        message.attachments = None
        with pytest.raises(TypeError):
            led.save_messages([message], project_id=1)
        assert led.db.execute('SELECT body_text FROM messages WHERE message_id=10').fetchone()[0] == '合成チャット本文'
    finally:
        led.close()


def test_ocr_replacement_keeps_old_dependency_and_rolls_back_atomically(tmp_path, monkeypatch):
    led, key = seeded(tmp_path)
    try:
        before = originals.binding(led.db, 1, key)
        previous = ocr.current(led.db, 1)
        replacement = {k: v for k, v in previous.items() if k not in ('artifact_id', 'project_id', 'message_id')}
        replacement.update(state='failed', pages=[])
        # Existing valid completions are normally not due; exercise the replacement boundary itself.
        monkeypatch.setattr(ocr, '_due', lambda doc, source, *, retry_failed_before=None: True)
        monkeypatch.setattr(ocr.writer_lock, 'updater_state', lambda: (False, 1))
        settings = {'enabled': True, 'executable': '/synthetic/yomitoku', 'timeout_seconds': 120}
        monkeypatch.setattr(ocr, 'load_config', lambda: {'attachment_ocr': dict(settings)})
        source = ocr._source(led.db, 1)
        with monkeypatch.context() as patch:
            def fail_record(*args):
                raise RuntimeError('synthetic record failure')
            patch.setattr(ocr, 'record_dependencies_tx', fail_record)
            with pytest.raises(RuntimeError, match='synthetic record failure'):
                ocr._settle(led, source, replacement, tmp_path, (False, 1), settings)
        assert originals.binding(led.db, 1, key) == before
        assert ocr._settle(led, source, replacement, tmp_path, (False, 1), settings)
        _assert_lost(led, key, before)
        assert json.loads(led.db.execute('SELECT content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC',
                                       (ocr.KIND,)).fetchone()[0])['state'] == 'failed'
    finally:
        led.close()
