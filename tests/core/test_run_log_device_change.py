"""Synthetic committed-log verification across a changed mount device number."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import run_log


@contextmanager
def imported_log():
    with tempfile.TemporaryDirectory(prefix='mcs-log-device-') as temporary:
        data = Path(temporary).resolve()
        data.chmod(0o700)
        source = data / 'update.log'
        source.write_bytes(b'synthetic legacy\n')
        source.chmod(0o600)
        run_log.migrate(data, ['update.log'])
        state = json.loads((data / run_log.STATE).read_bytes())
        state['sources']['update.log']['identity'][0] += 1
        save_state(data, state)
        yield data, source, state


def save_state(data, state):
    for path in (data / run_log.STATE, data / run_log.BACKUPS / run_log.STATE):
        path.write_text(json.dumps(state))


class CoarseTimestamps:
    """Expose the original mtime and ctime only for the file being rewritten."""

    def __init__(self, path):
        self.before = path.stat()

    def __getattr__(self, name):
        return getattr(os, name)

    def fstat(self, fd):
        info = os.fstat(fd)
        if not os.path.samestat(info, self.before):
            return info
        values = {key: getattr(info, key) for key in dir(info) if key.startswith('st_')}
        values.update(st_mtime_ns=self.before.st_mtime_ns, st_ctime_ns=self.before.st_ctime_ns)
        return SimpleNamespace(**values)


class RunLogDeviceChangeTests(unittest.TestCase):
    def test_device_only_change_is_durable_and_never_reimports(self):
        with imported_log() as (data, source, _state):
            before = (data / run_log.LOG).read_bytes()
            for _ in range(2):
                self.assertEqual(run_log.migrate(data, ['update.log'])['imported'], [])
                self.assertEqual((data / run_log.LOG).read_bytes(), before)
            canonical = json.loads((data / run_log.BACKUPS / run_log.STATE).read_bytes())
            self.assertEqual(canonical['sources']['update.log']['identity'],
                             [source.stat().st_dev, source.stat().st_ino])
            self.assertEqual(json.loads((data / run_log.STATE).read_bytes()), canonical)

    def test_device_change_imports_only_verified_tail(self):
        with imported_log() as (data, source, _state):
            with source.open('ab') as stream:
                stream.write(b'synthetic tail\n')
            self.assertEqual(run_log.migrate(data, ['update.log'])['imported'], ['update.log'])
            self.assertEqual((data / run_log.LOG).read_bytes(), source.read_bytes())
            self.assertEqual(run_log.migrate(data, ['update.log'])['imported'], [])

    def test_changed_or_missing_evidence_is_rejected_without_rebinding(self):
        for failure in ('inode', 'prefix', 'shorter', 'backup_missing', 'backup_content',
                        'backup_shorter', 'backup_name'):
            with self.subTest(failure=failure), imported_log() as (data, source, state):
                record = state['sources']['update.log']
                archived = data / run_log.BACKUPS / record['backup']
                if failure == 'inode':
                    record['identity'][1] += 1
                elif failure == 'prefix':
                    source.write_bytes(b'x' + source.read_bytes()[1:])
                elif failure == 'shorter':
                    source.write_bytes(b'short')
                elif failure == 'backup_missing':
                    archived.unlink()
                elif failure == 'backup_content':
                    archived.write_bytes(b'x' + archived.read_bytes()[1:])
                elif failure == 'backup_shorter':
                    archived.write_bytes(b'short')
                else:
                    record['backup'] = '../synthetic'
                save_state(data, state)
                before = (data / run_log.STATE).read_bytes()
                log_before = (data / run_log.LOG).read_bytes()
                with self.assertRaises((run_log.RunLogError, OSError)):
                    run_log.migrate(data, ['update.log'])
                self.assertEqual((data / run_log.STATE).read_bytes(), before)
                self.assertEqual((data / run_log.LOG).read_bytes(), log_before)

    def test_source_or_backup_change_during_verification_is_rejected(self):
        for target in ('source_content', 'source_path', 'backup_content', 'backup_path',
                       'source_same_tick', 'backup_same_tick', 'source_retire_same_tick', 'backup_retire_same_tick'):
            with self.subTest(target=target), imported_log() as (data, source, state):
                archived = data / run_log.BACKUPS / state['sources']['update.log']['backup']
                expected = source if target.startswith('source') else archived
                observed = CoarseTimestamps(expected) if target.endswith('same_tick') else os
                digest = run_log._digest
                changed = []

                def racing_digest(fd, end, start=0):
                    result = digest(fd, end, start)
                    if not changed and os.path.samestat(os.fstat(fd), expected.stat()):
                        changed.append(True)
                        if target.endswith('path'):
                            replacement = expected.with_name('synthetic-replacement')
                            replacement.write_bytes(expected.read_bytes())
                            replacement.chmod(0o600)
                            os.replace(replacement, expected)
                        else:
                            expected.write_bytes(b'x' + expected.read_bytes()[1:])
                    return result

                files = (data / run_log.BACKUPS / run_log.STATE, data / run_log.STATE, data / run_log.LOG)
                before = [path.read_bytes() for path in files]
                with patch.object(run_log, 'os', observed), patch.object(run_log, '_digest', racing_digest):
                    with self.assertRaises(run_log.RunLogError) as rejected:
                        if 'retire' in target:
                            run_log.retire_drifted(data)
                        else:
                            run_log.migrate(data, ['update.log'])
                self.assertTrue(changed)
                if target.endswith('same_tick'):
                    self.assertIs(type(rejected.exception), run_log.RunLogError)
                    self.assertEqual(str(rejected.exception), 'run_log_legacy_changed')
                self.assertEqual([path.read_bytes() for path in files], before)

    def test_manual_recovery_does_not_retire_a_concurrent_append(self):
        for read in (1, 2):
            with self.subTest(archive_read=read), imported_log() as (data, source, state):
                # A genuinely missing file sorts before the one with a changed device.
                missing = data / 'run.log'
                missing.write_bytes(b'synthetic other\n')
                missing.chmod(0o600)
                run_log.migrate(data, [missing.name])
                missing.unlink()
                record = state['sources'][source.name]
                archive = data / run_log.BACKUPS / record['backup']
                before = (data / run_log.LOG).read_bytes()
                digest = run_log._digest
                reads = 0
                tail = b'tail012\n'

                def append_during_check(fd, end, start=0):
                    nonlocal reads
                    result = digest(fd, end, start)
                    if os.path.samestat(os.fstat(fd), archive.stat()):
                        reads += 1
                        if reads == read:
                            with source.open('ab') as stream:
                                stream.write(tail)
                    return result

                with patch.object(run_log, '_digest', append_during_check):
                    with self.assertRaisesRegex(run_log.RunLogError, '^run_log_legacy_changed$'):
                        run_log.retire_drifted(data)
                self.assertEqual(reads, read)
                self.assertEqual((data / run_log.LOG).read_bytes(), before)
                states = (data / run_log.STATE, data / run_log.BACKUPS / run_log.STATE)
                for path in states:
                    self.assertEqual(json.loads(path.read_bytes())['sources'], {source.name: record})
                self.assertEqual(run_log.retire_drifted(data), [])
                self.assertEqual((data / run_log.LOG).read_bytes(), before + tail)
                self.assertEqual(run_log.migrate(data, [source.name])['imported'], [])
                self.assertEqual((data / run_log.LOG).read_bytes(), before + tail)
                for path in states:
                    saved = json.loads(path.read_bytes())['sources'][source.name]
                    self.assertEqual(saved['offset'], source.stat().st_size)

    def test_transient_mismatch_does_not_retire_an_unread_tail(self):
        for manual in (False, True):
            # Source reads 3 and 4 verify the old prefix after the rebind and the new copy.
            for target, read in (('backup', 1), ('backup', 2), ('source', 1), ('source', 2),
                                 ('source', 3), ('source', 4)):
                with self.subTest(manual=manual, target=target, read=read), imported_log() as (data, source, state):
                    record = state['sources'][source.name]
                    archive = data / run_log.BACKUPS / record['backup']
                    original = source.read_bytes()
                    tail = b'success\n'
                    with source.open('ab') as stream:
                        stream.write(tail)
                    path = source if target == 'source' else archive
                    digest = run_log._digest
                    reads = 0

                    def transient(fd, end, start=0):
                        nonlocal reads
                        if os.path.samestat(os.fstat(fd), path.stat()):
                            reads += 1
                            if reads == read:
                                with path.open('r+b', buffering=0) as stream:
                                    stream.write(b'X')
                                    try:
                                        return digest(fd, end, start)
                                    finally:
                                        stream.seek(0)
                                        stream.write(original[:1])
                        return digest(fd, end, start)

                    with patch.object(run_log, 'os', CoarseTimestamps(path)), patch.object(run_log, '_digest', transient):
                        with self.assertRaisesRegex(run_log.RunLogError, '^run_log_legacy_changed$') as rejected:
                            if manual:
                                run_log.retire_drifted(data)
                            else:
                                run_log.migrate(data, [source.name])
                    self.assertTrue(rejected.exception.during_recheck)
                    self.assertGreaterEqual(reads, read)
                    self.assertEqual(source.read_bytes(), original + tail)
                    self.assertEqual(archive.read_bytes(), original)
                    self.assertEqual((data / run_log.LOG).read_bytes(), original)
                    for saved in (data / run_log.STATE, data / run_log.BACKUPS / run_log.STATE):
                        current = json.loads(saved.read_bytes())['sources'][source.name]
                        for key in ('offset', 'backup', 'sha256'):
                            self.assertEqual(current[key], record[key])
                    self.assertEqual(run_log.migrate(data, [source.name])['imported'], [source.name])
                    self.assertEqual(run_log.migrate(data, [source.name])['imported'], [])
                    self.assertEqual((data / run_log.LOG).read_bytes(), original + tail)

    def test_stable_mismatch_remains_eligible_for_manual_recovery(self):
        for target in ('source', 'backup', 'short_backup'):
            with self.subTest(target=target), imported_log() as (data, source, state):
                archive = data / run_log.BACKUPS / state['sources'][source.name]['backup']
                before = source.read_bytes()
                path = source if target == 'source' else archive
                path.write_bytes(b'X' if target == 'short_backup' else b'X' + before[1:])
                preserved = (source.read_bytes(), archive.read_bytes())
                with self.assertRaises(run_log.RunLogError) as refused:
                    run_log.migrate(data, [source.name])
                self.assertFalse(refused.exception.during_recheck)
                self.assertEqual(run_log.retire_drifted(data), [source.name])
                self.assertEqual((source.read_bytes(), archive.read_bytes()), preserved)
                self.assertEqual(run_log.retire_drifted(data), [])
                with source.open('ab') as stream:
                    stream.write(b'after recovery\n')
                self.assertEqual(run_log.migrate(data, [source.name])['imported'], [source.name])
                self.assertEqual(run_log.migrate(data, [source.name])['imported'], [])
                self.assertEqual((data / run_log.LOG).read_bytes(), before + b'after recovery\n')

    def test_unfinished_pending_is_not_rebound(self):
        with imported_log() as (data, _source, state):
            record = state['sources']['update.log']
            live = (data / run_log.LOG).stat()
            state['pending'] = {'kind': 'append', 'stage': record['backup'],
                                'start': 0, 'end': record['offset'], 'offset': 0,
                                'sha256': record['sha256'], 'source': None,
                                'identity': [live.st_dev + 1, live.st_ino]}
            save_state(data, state)
            before = (data / run_log.STATE).read_bytes()
            with self.assertRaises(run_log.RunLogError):
                run_log.migrate(data, ['update.log'])
            self.assertEqual((data / run_log.STATE).read_bytes(), before)


def test_rebind_crash_preserves_pinned_helper_tail_progress():
    from test_run_log import _old_migrate

    assertions = unittest.TestCase()
    for after_publish in (False, True):
        with imported_log() as (data, source, _state):
            publish = run_log._publish

            def crash_publish(directory, raw):
                if after_publish:
                    publish(directory, raw)
                raise OSError('synthetic rebind publish crash')

            with patch.object(run_log, '_publish', crash_publish):
                with assertions.assertRaises(OSError):
                    run_log.migrate(data, ['update.log'])
            canonical = json.loads((data / run_log.BACKUPS / run_log.STATE).read_bytes())
            assertions.assertEqual(canonical['sources']['update.log']['identity'],
                                   [source.stat().st_dev, source.stat().st_ino])
            with source.open('ab') as stream:
                stream.write(b'synthetic pinned helper tail\n')
            if not after_publish:
                with assertions.assertRaises(run_log.RunLogError):
                    _old_migrate(data, ['update.log'])
                # Repair only the committed mirror, without importing the tail.
                run_log.initialize(data)
            _old_migrate(data, ['update.log'])
            advanced = json.loads((data / run_log.STATE).read_bytes())
            assertions.assertEqual(advanced['sources']['update.log']['offset'], source.stat().st_size)
            assertions.assertEqual(run_log.migrate(data, ['update.log'])['imported'], [])
            assertions.assertEqual((data / run_log.LOG).read_bytes(), source.read_bytes())
            assertions.assertEqual(json.loads((data / run_log.BACKUPS / run_log.STATE).read_bytes()),
                                   advanced)


if __name__ == '__main__':
    unittest.main()
