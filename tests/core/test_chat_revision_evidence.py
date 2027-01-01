"""Synthetic chat originals stay private, short-lived and bound to one verified occurrence."""
from contextlib import closing, contextmanager
from dataclasses import replace
import json
import sqlite3
import time
from unittest.mock import patch

import chat_revision_evidence as evidence
import inference_dependency_loss as loss
from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from mcs_contract import Message, UnreadPatient
import semantic_intake_unstored
import snapshots


def _message(body='A', **overrides):
    return replace(Message(1, 1, None, 7, 'synthetic', 'user', '', '',
                           '2026-09-19T12:00:00+09:00', f'<p>{body}</p>', 'full', True, 0), **overrides)


def _patient(*messages, **overrides):
    return replace(UnreadPatient(1, 'medical', 'synthetic', '', '', '', list(messages),
                                 fetch_state='complete', karte_id=17), **overrides)


@contextmanager
def _store(tmp_path, *messages):
    with closing(Ledger(str(tmp_path / 'test.db'))) as led:
        led.save_patient(_patient(*messages))
        yield led


def _gaps(db):
    return [json.loads(row[0])['origin'] for row in db.execute(
        "SELECT content FROM artifacts WHERE kind=? AND project_id=1 AND json_extract(content,'$.gap')=1 "
        "ORDER BY artifact_id", (loss.KIND,))]


def _pending(db, pid=1):
    return list(evidence.pending(db, pid, now=time.time()))


def _count(db):
    return db.execute('SELECT COUNT(*) FROM chat_revision_evidence').fetchone()[0]


def test_nine_unaudited_overwrites_are_independently_readable(tmp_path):
    with _store(tmp_path, _message('1')) as led:
        db = led.db
        led.artifact_add('extract_llm', json.dumps({'meds': []}), project_id=1, message_id=1,
                         meta={VERSION_KEY: CURRENT_VERSION, 'hash': db.execute(
                             'SELECT content_hash FROM messages').fetchone()[0],
                             'source_binding': loss.source_binding(db, 1, 1)})
        for i in range(2, 12):
            led.save_messages([_message(str(i))], project_id=1)
        gaps = _gaps(db)
        assert [g['revision'] for g in gaps] == list(range(2, 11))
        assert _count(db) == 9 and _pending(db, 2) == []
        denied = {'source', 'progress', 'body_html', 'body_text'}
        db.set_authorizer(lambda action, table, column, *_: sqlite3.SQLITE_DENY
                          if action == sqlite3.SQLITE_READ and column in denied else sqlite3.SQLITE_OK)
        try:
            assert _pending(db) == [(1, g['revision'], g['content_hash'], g['binding']) for g in gaps]
        finally:
            db.set_authorizer(None)
        for g in gaps:
            record = evidence.read(db, 1, g, now=time.time())
            assert record['source']['body_text'] == str(g['revision'])
            assert record['source']['_binding'] == g['binding'] and record['progress'] == {}
        assert db.execute('SELECT body_text FROM messages').fetchone()[0] == '11'
        assert loss.read(db, 1)['gaps'] == 9
        assert len(db.execute('PRAGMA table_info(message_revisions)').fetchall()) == 6


def test_equivalent_markup_aba_sender_and_deletion(tmp_path):
    with _store(tmp_path, _message()) as led:
        db = led.db
        led.save_messages([_message()] * 10 + [_message('<b>A</b>')], project_id=1)
        assert not _pending(db)
        led.save_thread_replies([_message('B'), _message(), _message(sender_id=9)], project_id=1)
        a, b, again = _gaps(db)
        assert [o['revision'] for o in (a, b, again)] == [2, 3, 4]
        assert evidence.read(db, 1, again, now=time.time())['source']['sender_id'] == 7
        assert not evidence.read(db, 1, dict(again, binding=a['binding']), now=time.time())
        assert _count(db) == 3
        led.save_patient(_patient(_message(body_state='deleted', body_html='')))
        assert not _count(db) and len(_gaps(db)) == 4
        led.save_messages([_message()])
        assert not _pending(db)


def test_checkpoint_compare_restart_and_consume_one(tmp_path):
    with _store(tmp_path, _message(), _message('B'), _message()) as led:
        db = led.db
        a, b = _gaps(db)
        checkpoint = {'cursor': 1, 'parts': [False, 'synthetic']}
        with db:
            db.execute('BEGIN IMMEDIATE')
            assert evidence.update_tx(db, 1, a, now=time.time(), previous={}, progress=checkpoint)
            assert not evidence.update_tx(db, 1, a, now=time.time(), previous={}, progress=None)
            assert not evidence.update_tx(db, 1, a, now=time.time(), previous=dict(checkpoint, cursor=True), progress=None)
            for bad in ([], {1: 'invalid'}, {'x': float('inf')}, {'x': (1, 2)}):
                assert not evidence.update_tx(db, 1, b, now=time.time(), previous={}, progress=bad)
    with closing(Ledger(str(tmp_path / 'test.db'))) as led:
        db = led.db
        assert evidence.read(db, 1, a, now=time.time())['progress'] == checkpoint
        with db:
            db.execute('BEGIN IMMEDIATE')
            assert evidence.update_tx(db, 1, a, now=time.time(), previous=checkpoint, progress=None)
            assert not evidence.update_tx(db, 1, a, now=time.time(), previous=checkpoint, progress=None)
        assert _count(db) == 1 and evidence.read(db, 1, b, now=time.time())['progress'] == {}
        assert len(_gaps(db)) == 2


def test_scope_boundaries_and_immediate_fetch(tmp_path):
    with _store(tmp_path, _message(), _message('B')) as led:
        db = led.db
        origin, = _gaps(db)
        for clause in ("fetch_state='forbidden'", "fetch_reason='access_revoked'", "fetch_reason='permission_denied'",
                       "is_archived=1", "project_type='group'", "karte_id=19"):
            db.execute(f'UPDATE patients SET {clause}')
            assert not _pending(db) and evidence.read(db, 1, origin, now=time.time()) is None
            assert not evidence.update_tx(db, 1, origin, now=time.time(), previous={}, progress=None)
            db.rollback()
        led.save_patient(_patient(_message('C'), karte_id=19))
        assert not _pending(db)
        led.upsert_patient_info(_patient())
        assert not _pending(db)
        led.save_messages([_message('D')])
        assert not _pending(db)
        led.save_messages([_message('E')])
        assert len(_pending(db)) == 1
        led.patient_fetch_failed(1, 'permission_denied')
        led.save_patient(_patient(_message('F')))
        assert not _pending(db)


def test_corrupt_source_chain_and_checkpoint_are_rejected(tmp_path):
    with _store(tmp_path, _message(parent_id=7), _message('B'), _message('C')) as led:
        db = led.db
        a, b = _gaps(db)
        assert evidence.read(db, 1, a, now=time.time())['source']['parent_id'] == 7
        for bad in (dict(a, revision=True), dict(a, source_key=2), dict(a, kind='equivalent_support'),
                    dict(a, binding=b['binding']), dict(a, content_hash=b['content_hash'])):
            assert evidence.read(db, 1, bad, now=time.time()) is None
        for change in ("UPDATE message_revisions SET prev_content_hash='bad' WHERE seq=3",
                       "DELETE FROM message_revisions WHERE seq=2",
                       "UPDATE chat_revision_evidence SET source=json_set(source,'$.sender_id',81)",
                       "UPDATE chat_revision_evidence SET source=json_set(source,'$.posted_at','bad')",
                       "UPDATE chat_revision_evidence SET source=json_set(source,'$.body_html','other')",
                       """UPDATE chat_revision_evidence SET progress='{"x":1,"x":2}'""",
                       "UPDATE chat_revision_evidence SET captured_at=captured_at-1"):
            db.execute(change)
            assert evidence.read(db, 1, a, now=time.time()) is None
            assert not evidence.update_tx(db, 1, a, now=time.time(), previous={}, progress=None)
            db.rollback()


def test_expiry_on_read_tick_restore_and_snapshot_exclusion(tmp_path):
    with _store(tmp_path, _message(), _message('B')) as led:
        db = led.db
        a, = _gaps(db)
        expires = evidence.read(db, 1, a, now=time.time())['expires_at']
        assert evidence.read(db, 1, a, now=expires - 1)
        with db:
            db.execute('BEGIN IMMEDIATE')
            assert evidence.update_tx(db, 1, a, now=expires - 1, previous={}, progress={'n': 2})
            assert not evidence.update_tx(db, 1, a, now=expires, previous={'n': 2}, progress=None)
        assert not list(evidence.pending(db, 1, now=expires))
        assert evidence.read(db, 1, a, now=expires) is None
        with closing(sqlite3.connect(tmp_path / 'restored.db')) as backup:
            db.backup(backup)
        out = tmp_path / 'published.db'
        snapshots._prepare_snapshot(str(tmp_path / 'test.db'), str(out), None)
        with closing(sqlite3.connect(out)) as published:
            assert not _pending(published)
            assert not published.execute("SELECT 1 FROM sqlite_schema WHERE name LIKE 'chat_revision_%'").fetchone()
            assert not evidence.read(published, 1, a, now=time.time())
        with patch('time.time', return_value=expires):
            led.begin_run(None)
            assert not _count(db)
            with closing(Ledger(str(tmp_path / 'restored.db'))) as restored:
                assert not _count(restored.db) and _gaps(restored.db) == [a]


def test_failed_intake_rolls_back_and_marks_unstored(tmp_path):
    with _store(tmp_path, _message()) as led:
        db = led.db
        for target in ('INSERT ON chat_revision_evidence', 'UPDATE OF body_text ON messages'):
            db.execute(f"CREATE TRIGGER fail BEFORE {target} BEGIN SELECT RAISE(ABORT,'synthetic'); END")
            try:
                led.save_messages([_message('B')], project_id=1)
            except sqlite3.IntegrityError as exc:
                assert exc.semantic_intake_hold_write_failed
                assert not db.in_transaction
                assert semantic_intake_unstored.report_write_failure(led, {'errors': []}, 1, exc, messages=[_message('B')])
            else:
                raise AssertionError('expected transaction failure')
            db.execute('DROP TRIGGER fail')
            assert semantic_intake_unstored.has_unstored(db, 1)
            assert db.execute('SELECT body_text FROM messages').fetchone()[0] == 'A'
            assert not _count(db) and not _gaps(db)
            assert not db.execute('SELECT 1 FROM message_revisions').fetchone()


def test_unverified_audit_gap_and_ignored_writes(tmp_path):
    with _store(tmp_path, _message()) as led:
        db = led.db
        for target in ('INSERT ON chat_revision_evidence', 'UPDATE OF body_text ON messages',
                       "INSERT ON artifacts WHEN NEW.kind='inference_dependency_loss'"):
            db.execute(f"CREATE TRIGGER skip BEFORE {target} BEGIN SELECT RAISE(IGNORE); END")
            try:
                led.save_messages([_message('B')])
            except sqlite3.DatabaseError as exc:
                assert exc.semantic_intake_hold_write_failed
            else:
                raise AssertionError('ignored write was accepted')
            db.execute('DROP TRIGGER skip')
            assert not _count(db) and not _gaps(db)
            assert db.execute('SELECT body_text FROM messages').fetchone()[0] == 'A'
        capture = loss.capture_tx

        def unaudited(*args, **kwargs):
            snapshot = capture(*args, **kwargs)
            for gap in snapshot['gaps']:
                gap['kind'] = 'patient_context_audit_unverified'
            return snapshot

        with patch.object(loss, 'capture_tx', unaudited):
            led.save_messages([_message('B')])
        origin, = _gaps(db)
        assert origin['kind'] == 'patient_context_audit_unverified'
        assert evidence.read(db, 1, origin, now=time.time())['source']['body_text'] == 'A'
        db.execute("CREATE TRIGGER skip BEFORE DELETE ON chat_revision_evidence BEGIN SELECT RAISE(IGNORE); END")
        try:
            led.save_messages([_message(body_state='deleted', body_html='')])
        except sqlite3.DatabaseError as exc:
            assert exc.semantic_intake_hold_write_failed
        else:
            raise AssertionError('ignored deletion was accepted')
        assert _count(db) == 1 and db.execute('SELECT body_text FROM messages').fetchone()[0] == 'B'


def test_full_acquisition_after_relink_revoke_and_return(tmp_path):
    for transition in ('relink', 'return', 'revoked', 'refetch'):
        folder = tmp_path / transition
        folder.mkdir()
        with _store(folder, _message()) as led:
            db = led.db
            other = _message(project_id=2, message_id=2)
            led.save_patient(_patient(other, project_id=2, karte_id=27))
            if transition == 'revoked':
                led.patient_fetch_failed(1, 'permission_denied')
                led.save_patient(_patient())
            else:
                led.upsert_patient_info(_patient(karte_id=18))
                if transition == 'return':
                    led.save_messages([_message()])
                    led.upsert_patient_info(_patient())
                elif transition == 'refetch':
                    led.save_messages([_message()])
            led.save_thread_replies([_message('part', body_state='snippet')], project_id=1)
            led.save_messages([_message('B')], project_id=1)
            origin, = _gaps(db)
            before = evidence.read(db, 1, origin, now=time.time())
            assert bool(before) == (transition == 'refetch')
            assert len(_pending(db)) == _count(db) == int(bool(before))
            led.save_messages([_message()], project_id=1)
            assert evidence.read(db, 1, _gaps(db)[-1], now=time.time())['source']['body_text'] == 'B'
            assert evidence.read(db, 1, origin, now=time.time()) == before
            led.save_messages([replace(other, body_html='<p>other</p>')], project_id=2)
            assert len(_pending(db, 2)) == 1
            assert evidence.read(db, 2, origin, now=time.time()) is None


def test_private_checkpoint_erased_on_completion_expiry_delete_and_replacement(tmp_path):
    marker = 'SYNTHETIC-PRIVATE-CHECKPOINT-38701'
    saved = {'proof': marker * 4096}
    for operation in ('complete', 'expiry', 'delete', 'replace', 'free', 'legacy', 'active'):
        folder = tmp_path / operation
        folder.mkdir()
        with _store(folder, _message(), _message('B')) as led:
            db = led.db
            db.execute('PRAGMA main.secure_delete=OFF')
            origin, = _gaps(db)
            with db:
                db.execute('BEGIN IMMEDIATE')
                assert evidence.update_tx(db, 1, origin, now=time.time(), previous={}, progress=saved)
            assert db.execute('PRAGMA main.secure_delete').fetchone()[0] == 0
            with db:
                db.execute('BEGIN IMMEDIATE')
                if operation == 'expiry':
                    evidence.prune_tx(db, time.time() + 86400)
                elif operation == 'delete':
                    led.save_messages([_message(body_state='deleted', body_html='')])
                elif operation in ('free', 'legacy'):
                    # Old writer left overflow pages intact. Some may already be in another table.
                    db.execute('DELETE FROM chat_revision_evidence')
                    if operation == 'legacy':
                        db.execute('DROP TABLE chat_revision_storage')
                        db.execute('CREATE TABLE reused(i INTEGER PRIMARY KEY, value TEXT)')
                        db.execute("INSERT INTO reused VALUES(1,'keep')")
                        evidence.initialize_tx(db, time.time())
                elif operation != 'active':
                    assert evidence.update_tx(db, 1, origin, now=time.time(), previous=saved,
                                              progress=None if operation == 'complete' else {})
            assert db.execute('PRAGMA main.secure_delete').fetchone()[0] == 0
            assert _count(db) == int(operation in ('replace', 'active'))
            source, out = folder / 'test.db', folder / 'published.db'
            # Copy before checkpointing; the live WAL can still contain the previous progress.
            snapshots._prepare_snapshot(str(source), str(out), None)
            assert out.stat().st_mode & 0o777 == 0o600
            assert marker.encode() not in out.read_bytes()
            assert not list(folder.glob('published.db-*'))
            assert db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
            assert (marker.encode() in source.read_bytes()) == (operation in ('active', 'free', 'legacy'))
            with closing(sqlite3.connect(out)) as reader:
                assert not reader.execute("SELECT 1 FROM sqlite_schema WHERE name GLOB 'chat_revision_*'").fetchone()
                if operation == 'legacy':
                    assert reader.execute('SELECT value FROM reused').fetchone() == ('keep',)
            if operation == 'active':
                assert evidence.read(db, 1, origin, now=time.time())['progress'] == saved


def test_resident_expires_while_waiting_without_collection(tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock
    import extract_llm_resident as resident
    import llm_slot_schedule

    with _store(tmp_path, _message(), _message('B')) as led:
        db = led.db
        origin, = _gaps(db)
        expires = evidence.read(db, 1, origin, now=time.time())['expires_at']
        elapsed = [0.]
        sleeps = []

        def sleep(seconds):
            sleeps.append((seconds, _count(db)))
            elapsed[0] += seconds

        clock = SimpleNamespace(monotonic=lambda: elapsed[0], time=lambda: expires - 1 + elapsed[0], sleep=sleep)
        with (patch.object(resident, 'time', clock), patch.object(resident, '_writer_current', return_value=True),
              patch.object(resident.writer_lock, 'updater_state', return_value=(False, 1)),
              patch.object(resident, '_write_lock', return_value=nullcontext(True)) as lock,
              patch.object(resident, '_settle_carry'), patch.object(resident, '_LaneSchedule'),
              patch.object(llm_slot_schedule, 'night', return_value=False)):
            assert not resident._run_resident(led, SimpleNamespace(lane=1, semantic=False), 2, None, None, Mock())
            assert sleeps == [(1, 1), (1, 0)]
            lock.assert_called_once_with(True, wait_s=0, deadline=2)
            assert not _count(db) and _gaps(db) == [origin]


def test_resident_retries_with_writer_fences_and_restores_secure_delete_on_failure(tmp_path):
    from contextlib import nullcontext
    import extract_llm_resident as resident

    with _store(tmp_path, _message(), _message('B')) as led:
        db = led.db
        origin, = _gaps(db)
        expires = evidence.next_expiry(db)
        state = (False, 1)
        db.execute('PRAGMA main.secure_delete=FAST')
        with (patch.object(resident.time, 'time', return_value=expires),
              patch.object(resident, '_write_lock', side_effect=lambda *a, **kw: nullcontext(next(locks))),
              patch.object(resident.writer_lock, 'updater_state', side_effect=[(False, 2), state, state])):
            locks = iter([False, True, True, True])
            for _ in range(2):
                assert resident._revision_expiry(led, state, None) is None
                assert _count(db) == 1 and evidence.read(db, 1, origin, now=expires) is None
            db.execute("CREATE TRIGGER fail BEFORE DELETE ON chat_revision_evidence "
                       "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
            try:
                resident._revision_expiry(led, state, None)
            except sqlite3.IntegrityError:
                assert not db.in_transaction and _count(db) == 1
                assert db.execute('PRAGMA main.secure_delete').fetchone()[0] == 2
            else:
                raise AssertionError('cleanup failure went unnoticed')
            db.execute('DROP TRIGGER fail')
            assert resident._revision_expiry(led, state, None) is None
            assert not _count(db) and db.execute('PRAGMA main.secure_delete').fetchone()[0] == 2


def test_failed_scrub_does_not_replace_published_copy(tmp_path):
    with _store(tmp_path, _message(), _message('B')) as led:
        out = tmp_path / 'snapshots'
        out.mkdir()
        previous = out / 'ledger-snapshot.db'
        previous.write_bytes(b'prior synthetic snapshot')
        # Make the private scrub fail after backup, before any optional materializer.
        with led.db:
            led.db.execute("CREATE TABLE snapshot_private_scrub(i)")
            led.db.execute("CREATE TABLE freed AS SELECT zeroblob(32768) AS x")
            led.db.execute("DROP TABLE freed")
        assert led.db.execute("PRAGMA freelist_count").fetchone()[0] > 0
        assert snapshots.publish_snapshot(str(tmp_path / 'test.db'), str(out)) is None
        assert snapshots.last_failure()['reason'] == 'copy_exception'
        assert previous.read_bytes() == b'prior synthetic snapshot' and _count(led.db) == 1
        assert sorted(p.name for p in out.iterdir()) == ['.snapshot.lock', previous.name]
