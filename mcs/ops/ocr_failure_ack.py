"""Acknowledge exact exhausted OCR alerts without adopting text or clearing source gaps."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _mcs_path  # noqa: E402,F401

import attachment_ocr_ack as ack  # noqa: E402
from cli_args import JapaneseArgumentParser, operator_hint
from notification_plan_cli import add_plan_arguments, rejection_hint, unverified_hint
from local_backup import operation_backup  # noqa: E402
from mcs_util import canonical, payload_hash, valid_uuid  # noqa: E402
from mcs_util import strict_json, valid_text  # noqa: E402
from notify_cards import mark_snapshot_dirty  # noqa: E402
from safe_io import atomic_write, fsync_dir, read_regular_nofollow  # noqa: E402
from writer_lock import acquire_run_lock, code_stamp, wait_run_lock  # noqa: E402


def _validate(request):
    if (type(request) is not dict or set(request) != {
            'command_id', 'actor', 'reason', 'human_confirmed', 'plan'}
            or not valid_uuid(request.get('command_id'))
            or request.get('human_confirmed') is not True
            or not valid_text(request.get('actor'), 120)
            or not valid_text(request.get('reason'), 2000)):
        raise ValueError('ocr_ack_confirmation_required')
    plan = request['plan']
    if not ack.valid_plan(plan):
        raise ValueError('ocr_ack_plan_invalid')
    return [item['artifact_id'] for item in plan['targets']]


def _publish(archive, receipt):
    path = archive / 'receipt.json'
    if os.path.lexists(path):
        prior = strict_json(read_regular_nofollow(str(path), 65536, ValueError))
        if prior != receipt:
            raise ValueError('ocr_ack_receipt_conflict')
    else:
        atomic_write(str(path), lambda f: json.dump(receipt, f, ensure_ascii=False, indent=2), mode=0o600)
    fsync_dir(str(archive))


def _receipt(db, command_id, digest):
    row = db.execute("SELECT CASE WHEN typeof(payload_hash)='text' AND length(payload_hash)=64 "
                     "THEN payload_hash END,CASE WHEN typeof(receipt_json)='text' AND length(receipt_json)<=65536 "
                     "THEN receipt_json END,outcome FROM command_receipts WHERE command_id=?",
                     (command_id,)).fetchone()
    if row is None:
        return None
    if row[0] != digest:
        raise ValueError('command_id_conflict')
    try:
        receipt = strict_json(row[1])
    except (ValueError, TypeError, RecursionError):
        raise ValueError('ocr_ack_receipt_unverified') from None
    if (not ack.valid_receipt(receipt) or row[2] != 'applied'
            or receipt['payload_hash'] != digest or receipt['command_id'] != command_id):
        raise ValueError('ocr_ack_receipt_unverified')
    return receipt


def _cleanup_diagnostic(archive, name, error):
    diagnostic = {'error': 'backup_cleanup_failed', 'backup': Path(name).name,
                  'os_error': type(error).__name__, 'detail': str(error)}
    try:
        atomic_write(str(archive / 'backup-cleanup-error.json'),
                     lambda f: json.dump(diagnostic, f, ensure_ascii=False, indent=2), mode=0o600)
        fsync_dir(str(archive))
    except (OSError, ValueError):
        pass


def _remove_uncommitted_backup(db, request, digest, archive, name):
    try:
        committed = _receipt(db, request['command_id'], digest) is not None
    except (sqlite3.Error, ValueError, TypeError, RecursionError):
        committed = True
    if committed:
        return
    try:
        os.unlink(name)
    except FileNotFoundError:
        pass
    except OSError as error:
        _cleanup_diagnostic(archive, name, error)


def apply(root, request, *, wait_seconds=0):
    """Own locks, backup and one atomic acknowledgement/receipt transaction."""
    ids = _validate(request)
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 600:
        raise ValueError('bad_wait_seconds')
    data = Path(root).absolute() / 'data'
    archive = data / 'ocr_alert_acknowledgements' / request['command_id']
    if (data.is_symlink() or (data / 'ledger.db').is_symlink() or (data / 'backups').is_symlink()
            or archive.parent.is_symlink() or archive.is_symlink()):
        raise ValueError('unsafe_data_path')
    digest = payload_hash(request)
    locks = []
    try:
        for name in ('update.lock', 'run.lock'):
            stamp = code_stamp() if name == 'run.lock' and wait_seconds else None
            fd = acquire_run_lock(str(data / name))
            if fd is None and stamp is not None:
                fd = wait_run_lock(str(data / name), wait_s=wait_seconds,
                    expected_code_stamp=stamp, marker_path=str(data / 'update_in_progress.marker'))
            if fd is None:
                raise ValueError('operation_lock_held')
            locks.append(fd)
        if any(os.path.lexists(data / name) for name in ('update_in_progress.marker', 'restore_pending.json')):
            raise ValueError('lifecycle_operation_pending')
        with closing(sqlite3.connect((data / 'ledger.db').resolve().as_uri() + '?mode=rw',
                                     uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            receipt = _receipt(db, request['command_id'], digest)
            replayed = receipt is not None
            if receipt is None:
                # A receipt file with no DB receipt can be a pre-ack restore.
                if os.path.lexists(archive / 'receipt.json'):
                    raise ValueError('ocr_ack_restore_conflict')
                db.execute('BEGIN')
                try:
                    if ack.build_plan(db, ids) != request['plan']:
                        raise ValueError('stale_plan')
                finally:
                    db.rollback()
                archive.mkdir(mode=0o700, parents=True, exist_ok=True)
                name = None
                try:
                    # Room-checked, verified and published in this root's data/backups;
                    # the shared prune removes it once this receipt is past retention.
                    name = operation_backup(str(data / 'ledger.db'), 'ocr_ack',
                                            backup_dir=str(data / 'backups'))
                    db.execute('BEGIN IMMEDIATE')
                    try:
                        if _receipt(db, request['command_id'], digest) is not None:
                            raise ValueError('ocr_ack_state_changed')
                        if ack.build_plan(db, ids) != request['plan']:
                            raise ValueError('stale_plan')
                        now = time.time()
                        acknowledgement_ids = []
                        for item in request['plan']['targets']:
                            source = db.execute('SELECT project_id,message_id FROM artifacts WHERE artifact_id=?',
                                                (item['artifact_id'],)).fetchone()
                            content = {'schema': ack.SCHEMA, 'target': item,
                                       'command_id': request['command_id'], 'request_hash': digest}
                            cursor = db.execute('INSERT INTO artifacts(kind,project_id,message_id,content,meta,created_at) '
                                'VALUES(?,?,?,?,?,?)', (ack.KIND, source[0], source[1], canonical(content).decode(),
                                canonical({'failure_artifact_id': item['artifact_id']}).decode(), now))
                            acknowledgement_ids.append(cursor.lastrowid)
                        receipt = {'kind': ack.COMMAND, 'command_id': request['command_id'],
                            'payload_hash': digest, 'outcome': 'applied', 'actor': request['actor'],
                            'reason': request['reason'], 'human_confirmed': True, 'processed_at': now,
                            'plan': request['plan'], 'targets': request['plan']['targets'],
                            'acknowledgement_ids': acknowledgement_ids,
                            'backup': str(Path(name).relative_to(data)),
                            'ocr_outcome': 'failed', 'source_coverage': 'unrecovered',
                            'clinical_review': 'not_proven', 'original_file_availability': 'not_rechecked'}
                        db.execute('INSERT INTO command_receipts VALUES(?,?,?,?,?,?,?)',
                            (request['command_id'], digest, None, None, 'applied', canonical(receipt).decode(), now))
                        mark_snapshot_dirty(db)
                        db.commit()
                    except BaseException:
                        db.rollback()
                        raise
                except BaseException:
                    if name is not None:
                        _remove_uncommitted_backup(db, request, digest, archive, name)
                    raise
            # Everything after DB commit is a receipt copy, never another ack.
            try:
                archive.mkdir(mode=0o700, parents=True, exist_ok=True)
                _publish(archive, receipt)
                state = 'saved'
            except (OSError, ValueError, RecursionError):
                state = 'pending'
            return {**receipt, 'receipt_state': state, 'replayed': replayed}
    finally:
        for fd in reversed(locks):
            os.close(fd)


def list_failures(root, after_attachment_id=0):
    """Read-only listing of current unacknowledged OCR failures for planning.

    Never writes: the same bounded cohort walk as the health proof, exposing
    artifact ids and counts only — no paths, text or source content.  A failure
    whose current evidence cannot be proven is counted as unverified, never
    planned and never hidden."""
    if type(after_attachment_id) is not int or not 0 <= after_attachment_id < 2**63:
        raise ValueError('ocr_ack_targets_invalid')
    with closing(sqlite3.connect((root / 'data/ledger.db').resolve().as_uri() + '?mode=ro',
                                 uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        try:
            unacknowledged, acknowledged_count, pending, unverified = [], 0, 0, 0
            rows = db.execute("SELECT attachment_id FROM attachments WHERE state='downloaded' "
                              'AND attachment_id>? ORDER BY attachment_id LIMIT 257',
                              (after_attachment_id,)).fetchall()
            truncated = len(rows) > 256
            for row in rows[:256]:
                _, prior, current_failure = ack.observe_failure(db, row[0])
                if prior is not None and prior.get('_invalid'):
                    raise ValueError('ocr_ack_target_invalid')
                if not current_failure:
                    continue
                pending += 1
                if prior['state'] != 'failed' or not ack.exhausted_acknowledgeable(prior):
                    continue
                try:
                    current = ack.target(db, prior['artifact_id'])
                except ValueError:
                    unverified += 1
                    continue
                if ack.acknowledged(db, current):
                    acknowledged_count += 1
                else:
                    unacknowledged.append(prior['artifact_id'])
            return {'outcome': 'listed', 'unacknowledged_exhausted': unacknowledged,
                    'unacknowledged_count': len(unacknowledged),
                    'acknowledged_count': acknowledged_count, 'unverified_count': unverified,
                    'next_after_attachment_id': rows[255][0] if truncated else None,
                    'pending_failed_count': pending, 'truncated': truncated}
        finally:
            db.rollback()


class _Parser(JapaneseArgumentParser):
    error_title = '入力内容を確認してください（ocr_ack_arguments_invalid）。'


def _hint(action, result):
    if action == 'list':
        parts = ["件数はこのページの分です。"]
        if result.get('unverified_count'):
            parts.append("照合できない記録があります。受付の対象には含めていません。")
        if result.get('pending_failed_count'):
            parts.append("pending_failed_count はOCRが失敗または利用できない添付の件数です。受付済みのものも含みます。")
        if result.get('next_after_attachment_id') is not None:
            parts.append("続きは list に --after-attachment-id を付け、next_after_attachment_id の数値を指定します。")
        if result.get('unacknowledged_count'):
            parts.append("plan には unacknowledged_exhausted のIDを指定します。")
        operator_hint("".join(parts))
    elif action == 'plan':
        operator_hint("計画を作成しました。まだ受付は行っていません。対象を確認し、計画は非公開のファイルに保存してください。")
    else:
        text = "警報の受付記録を確認しました。OCRは失敗、本文は未回収のままです。"
        if result.get('receipt_state') == 'pending':
            text += "控えの保存完了は確認できません。保存先を確認し、同じ操作ID・計画・操作者・理由を使ってください。"
        operator_hint(text)


def main(argv=None):
    parser = _Parser(description="OCRの失敗警報を確認し、運用上の受付を記録します。本文の回収や原本の確認を示す操作ではありません。")
    parser.add_argument('--root', type=Path, required=True, help="導入先のMCSフォルダ")
    sub = parser.add_subparsers(dest='action', required=True)
    listing = sub.add_parser('list', help="受付できる記録のIDと件数を表示（変更なし）")
    listing.add_argument('--after-attachment-id', type=int, default=0, help="前のページの next_after_attachment_id の数値")
    plan = sub.add_parser('plan', help="対象を照合し、計画のJSONを表示（変更なし）")
    plan.add_argument('--artifact-id', type=int, action='append', required=True,
                      help="list の unacknowledged_exhausted にあるID。繰り返して最大20件")
    apply_parser = sub.add_parser('apply', help="確認した計画の受付を記録",
                                  description="警報を受付済みにします。OCRの失敗と本文の欠落は残ります。")
    add_plan_arguments(apply_parser)
    args = parser.parse_args(argv)
    from mcs_runtime import sqlite_wal_safe
    try:
        if not sqlite_wal_safe(sqlite3.sqlite_version_info):
            raise ValueError('sqlite_runtime_unsafe')
        if args.action == 'list':
            result = list_failures(args.root, args.after_attachment_id)
        elif args.action == 'plan':
            with closing(sqlite3.connect((args.root / 'data/ledger.db').resolve().as_uri() + '?mode=ro',
                                         uri=True, timeout=1)) as db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN')
                result = ack.build_plan(db, args.artifact_id)
        else:
            plan = strict_json(read_regular_nofollow(str(args.plan), 65536, ValueError))
            receipt = apply(args.root, {'command_id': args.command_id, 'actor': args.actor,
                'reason': args.reason, 'human_confirmed': args.confirm_human, 'plan': plan},
                wait_seconds=args.wait_seconds)
            result = {key: receipt[key] for key in ('outcome', 'command_id', 'receipt_state', 'replayed',
                                                    'ocr_outcome', 'source_coverage')}
            result.update(ocr_outcome='failed', source_coverage='unrecovered')
            result['acknowledged'] = len(receipt['targets'])
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        _hint(args.action, result)
        return 0
    except ValueError as error:
        allowed = {'command_id_conflict', 'bad_wait_seconds', 'unsafe_data_path', 'stale_plan',
            'operation_lock_held', 'lifecycle_operation_pending', 'backup_verification_failed',
            'sqlite_runtime_unsafe', 'ocr_ack_confirmation_required', 'ocr_ack_plan_invalid',
            'ocr_ack_target_invalid', 'ocr_ack_target_changed', 'ocr_ack_source_unverified',
            'ocr_ack_database_unverified', 'ocr_ack_snapshot_required', 'ocr_ack_targets_invalid',
            'ocr_ack_already_acknowledged', 'ocr_ack_receipt_unverified', 'ocr_ack_restore_conflict',
            'ocr_ack_state_changed', 'backup_disk_low'}
        code = error.args[0] if len(error.args) == 1 and type(error.args[0]) is str else None
        code = code if code in allowed else 'ocr_ack_invalid'
        print(json.dumps({'outcome': 'rejected', 'error': code}), flush=True)
        rejection_hint(code)
        return 2
    except (OSError, sqlite3.Error, RecursionError):
        # A commit may already exist: the same UUID must be inspected/replayed.
        print(json.dumps({'outcome': 'unknown', 'error': 'ocr_ack_operation_unverified'}), flush=True)
        if args.action == 'apply':
            unverified_hint()
        else:
            operator_hint("状態を確認できません。導入先と警報の記録を確認してください。")
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
