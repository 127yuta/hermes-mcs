#!/usr/bin/env python3
"""MCS の更新が中断されたときに復旧する独立ツール。

導入先は ~/.mcs-recovery/mcs_recover.py です。MCS 本体のプログラムが
起動できなくても、data/update_state.json の更新記録に基づいて復旧します。

使い方（PY は導入時に記録した復旧用 Python。config.json の recovery_python で、
org.mcs.recovery の plist に登録されたものと同じ。Python 3.14 以上と修正済みの
SQLite が必要で、このツール自身は版を確かめないため、標準の python3 では実行しない）:
  PY -I -B mcs_recover.py --help      この説明を表示（変更しません）
  PY -I -B mcs_recover.py --status    現在の状態を JSON で表示（変更しません）
  PY -I -B mcs_recover.py --interactive  日本語の案内で状態確認と復旧を進める
  PY -I -B mcs_recover.py             中断を確認し、必要な復旧を実行
  PY -I -B mcs_recover.py --if-stale  定期監視用。30 分以上進んでいない更新だけを復旧

復旧はプログラムや常駐処理を変更する場合があります。データベースを
バックアップから戻す際は、失われるデータの確認と、その復元への人の承認が必要です。
承認待ちは自動解除しません。結果は data/recovery_report.json に保存します。
定期監視では対応不要の場合は何も表示せず、終了コード 0 で終わります。
復旧を保留した場合は理由を表示し、同じ保留は復旧結果の記録に一度だけ残します。
定期監視で更新記録が新しい間の提供元設定と導入設定の移行による保留と、
導入先フォルダーを確認できない場合の保留は記録しません。
更新の完了や在宅台帳に対応する版を確認できない場合も、理由は端末にだけ表示します。
問題を調べるときは、まず --status と復旧結果の記録を確認してください。
"""
from copy import deepcopy
import ast as ast
import errno as errno
import fcntl as fcntl
import glob as glob
import hashlib as hashlib
import inspect as inspect
import json as json
import math as math
import os as os
import re as re
import shutil as shutil
import signal as signal
import sqlite3 as sqlite3
import stat as stat
import subprocess as subprocess
import sys as sys
import tempfile as tempfile
import time as time
import uuid as uuid
from contextlib import ExitStack as ExitStack, contextmanager as contextmanager, suppress as suppress
from pathlib import Path as Path

import importlib.abc
import importlib.util
import types
import linecache

# The entrypoint and each retained .prev select only their own complete generation.
SUPPORT_FILES = {'mcs_recovery_gateway.py': 'c7458d8f4ec76f5012a298278e5cc7ae380edfacf39f136ce75ef0bb51d46148', 'mcs_recovery_core.py': '672b311548479b66464db7beffabd54b603c5078ef55dc66a7ee300d94a74214', 'mcs_recovery_services.py': '5aedc768cba1396703fb4cab5cc2098306c852e59852d594def238985f6279bb', 'mcs_recovery_database.py': '8a0b1a5c8a0a76a15042e55ba4fa83bf7c11a42258a7c22ffb522d5d8713ef3a'}


class _PinnedSourceLoader(importlib.abc.SourceLoader):
    def __init__(self, path, raw):
        self.path, self.raw = path, raw

    def get_filename(self, fullname):
        return self.path

    def get_data(self, path):
        if path != self.path:
            raise OSError("recovery_support_cache_disabled")
        return self.raw

    def get_source(self, fullname):
        return importlib.util.decode_source(self.raw)


def _verified_support(root):
    generation = hashlib.sha256(json.dumps(SUPPORT_FILES, sort_keys=True,
        separators=(",", ":")).encode("ascii")).hexdigest()
    bundled = os.path.join(root, "runtime-" + generation)
    folder = bundled if os.path.lexists(bundled) else root
    order = ("mcs_recovery_gateway.py", "mcs_recovery_core.py",
             "mcs_recovery_services.py", "mcs_recovery_database.py")
    if set(SUPPORT_FILES) != set(order):
        raise ValueError("recovery_support_manifest_invalid")
    verified = {}
    for filename, expected in SUPPORT_FILES.items():
        path = os.path.join(folder, filename)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 262144:
                raise ValueError("recovery_support_invalid")
            raw = b""
            while len(raw) <= 262144:
                chunk = os.read(fd, 262145 - len(raw))
                if not chunk:
                    break
                raw += chunk
        finally:
            os.close(fd)
        if len(raw) > 262144 or hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("recovery_support_generation_mismatch")
        verified[filename] = (path, raw)
    return bundled, folder, order, verified


def _load_support():
    bundled, folder, order, verified = _verified_support(os.path.dirname(os.path.abspath(__file__)))
    namespace = "_mcs_recovery_" + uuid.uuid4().hex
    while namespace in sys.modules:
        namespace = "_mcs_recovery_" + uuid.uuid4().hex
    package = types.ModuleType(namespace)
    package.__path__ = [folder]
    sys.modules[namespace] = package
    loaded = {}
    try:
        for filename in order:
            symbol = filename[:-3]
            fullname = namespace + "." + symbol
            path, raw = verified[filename]
            logical = os.path.join(bundled, filename)
            loader = _PinnedSourceLoader(logical, raw)
            # A content-addressed source identity keeps inspect bound across rollback.
            linecache.cache[logical] = (len(raw), None,
                importlib.util.decode_source(raw).splitlines(True), logical)
            spec = importlib.util.spec_from_loader(fullname, loader)
            module = importlib.util.module_from_spec(spec)
            sys.modules[fullname] = module
            setattr(package, symbol, module)
            loader.exec_module(module)
            loaded[symbol] = module
            if symbol == "mcs_recovery_core":
                module.configure(__file__)
    except BaseException:
        for key in list(sys.modules):
            if key == namespace or key.startswith(namespace + "."):
                sys.modules.pop(key, None)
        raise
    return loaded


_support = _load_support()


mcs_recovery_gateway = _support["mcs_recovery_gateway"]
_GATEWAY_RESTART_PROGRAM = mcs_recovery_gateway._GATEWAY_RESTART_PROGRAM
_atomic_json = mcs_recovery_gateway._atomic_json
_fdopen_owned = mcs_recovery_gateway._fdopen_owned
_gateway_restart_report = mcs_recovery_gateway._gateway_restart_report
_gateway_restart_run = mcs_recovery_gateway._gateway_restart_run
_read_local_json = mcs_recovery_gateway._read_local_json
_read_regular_bytes = mcs_recovery_gateway._read_regular_bytes
request_gateway_restart = mcs_recovery_gateway.request_gateway_restart
mcs_recovery_core = _support["mcs_recovery_core"]
AGENTS_DIR = mcs_recovery_core.AGENTS_DIR
CRON_LABEL_PREFIX = mcs_recovery_core.CRON_LABEL_PREFIX
DATA = mcs_recovery_core.DATA
ESCALATE_REALERT_S = mcs_recovery_core.ESCALATE_REALERT_S
EXCLUDED_LABELS = mcs_recovery_core.EXCLUDED_LABELS
GIT_LOCK_MIN_AGE_S = mcs_recovery_core.GIT_LOCK_MIN_AGE_S
GIT_TERM_GRACE_S = mcs_recovery_core.GIT_TERM_GRACE_S
HERMES_PY = mcs_recovery_core.HERMES_PY
HOME = mcs_recovery_core.HOME
KNOWN_AGENT_LABELS = mcs_recovery_core.KNOWN_AGENT_LABELS
KNOWN_CRON_SCRIPTS = mcs_recovery_core.KNOWN_CRON_SCRIPTS
LEDGER = mcs_recovery_core.LEDGER
MANIFEST_PATH = mcs_recovery_core.MANIFEST_PATH
MARKER_PATH = mcs_recovery_core.MARKER_PATH
RECOVERY_DIR = mcs_recovery_core.RECOVERY_DIR
REPO = mcs_recovery_core.REPO
REPORT_PATH = mcs_recovery_core.REPORT_PATH
RESIDENT_LABELS = mcs_recovery_core.RESIDENT_LABELS
RUN_LOCK = mcs_recovery_core.RUN_LOCK
SCRIPTS_DIR = mcs_recovery_core.SCRIPTS_DIR
STALE_S = mcs_recovery_core.STALE_S
STANDALONE_LABEL = mcs_recovery_core.STANDALONE_LABEL
STATE_PATH = mcs_recovery_core.STATE_PATH
T_GIT = mcs_recovery_core.T_GIT
UPDATE_LOCK = mcs_recovery_core.UPDATE_LOCK
WATCHER_LABELS = mcs_recovery_core.WATCHER_LABELS
_RECOVERY_ROOT = mcs_recovery_core._RECOVERY_ROOT
_RELEASE_GATE_FD = mcs_recovery_core._RELEASE_GATE_FD
_RecoveryRoot = mcs_recovery_core._RecoveryRoot
_RecoveryRootChanged = mcs_recovery_core._RecoveryRootChanged
_alert_due = mcs_recovery_core._alert_due
_alert_key = mcs_recovery_core._alert_key
_awaiting_consent = mcs_recovery_core._awaiting_consent
_check_recovery_root = mcs_recovery_core._check_recovery_root
_clean = mcs_recovery_core._clean
_clean_stale_git_locks = mcs_recovery_core._clean_stale_git_locks
_drainers_key = mcs_recovery_core._drainers_key
_ensure_recovery_marker = mcs_recovery_core._ensure_recovery_marker
_git = mcs_recovery_core._git
_git_out = mcs_recovery_core._git_out
_head = mcs_recovery_core._head
_installed_repo = mcs_recovery_core._installed_repo
_last_report = mcs_recovery_core._last_report
_lifetime_fds = mcs_recovery_core._lifetime_fds
_link_identity = mcs_recovery_core._link_identity
_load_state = mcs_recovery_core._load_state
_local_changes_outside = mcs_recovery_core._local_changes_outside
_open_release_gate = mcs_recovery_core._open_release_gate
_release_control_root = mcs_recovery_core._release_control_root
_release_scope = mcs_recovery_core._release_scope
_remove_marker = mcs_recovery_core._remove_marker
_report = mcs_recovery_core._report
_root_identity = mcs_recovery_core._root_identity
_run_owned = mcs_recovery_core._run_owned
_runtime_config = mcs_recovery_core._runtime_config
_runtime_mode = mcs_recovery_core._runtime_mode
_save_state = mcs_recovery_core._save_state
_stop_owned = mcs_recovery_core._stop_owned
_try_lock = mcs_recovery_core._try_lock
_unreconciled_restore = mcs_recovery_core._unreconciled_restore
_valid_state = mcs_recovery_core._valid_state
mcs_recovery_services = _support["mcs_recovery_services"]
_agent_pid = mcs_recovery_services._agent_pid
_bootstrap_agent = mcs_recovery_services._bootstrap_agent
_launchctl = mcs_recovery_services._launchctl
_notify = mcs_recovery_services._notify
_owned_cron = mcs_recovery_services._owned_cron
_reconcile_membership = mcs_recovery_services._reconcile_membership
_restart_drainers = mcs_recovery_services._restart_drainers
_restart_gateway = mcs_recovery_services._restart_gateway
_restart_lineworks = mcs_recovery_services._restart_lineworks
_restart_services = mcs_recovery_services._restart_services
_setup_python = mcs_recovery_services._setup_python
_standalone_drainer_problems = mcs_recovery_services._standalone_drainer_problems
_standalone_status = mcs_recovery_services._standalone_status
_standalone_target_supported = mcs_recovery_services._standalone_target_supported
mcs_recovery_database = _support["mcs_recovery_database"]
RESTORE_LOSS_NOTICE = mcs_recovery_database.RESTORE_LOSS_NOTICE
_EFFECT_TABLES = mcs_recovery_database._EFFECT_TABLES
_INTAKE_EVIDENCE_ROWS = mcs_recovery_database._INTAKE_EVIDENCE_ROWS
_INTAKE_EVIDENCE_ROW_BYTES = mcs_recovery_database._INTAKE_EVIDENCE_ROW_BYTES
_INTAKE_EVIDENCE_SECONDS = mcs_recovery_database._INTAKE_EVIDENCE_SECONDS
_MAX_RECEIPT_BYTES = mcs_recovery_database._MAX_RECEIPT_BYTES
_STAGING_KEYS = mcs_recovery_database._STAGING_KEYS
_STAGING_NAME = mcs_recovery_database._STAGING_NAME
_STORED_TABLES = mcs_recovery_database._STORED_TABLES
_approval_receipt = mcs_recovery_database._approval_receipt
_bound_consent = mcs_recovery_database._bound_consent
_consent_for = mcs_recovery_database._consent_for
_db_version = mcs_recovery_database._db_version
_file_sha256 = mcs_recovery_database._file_sha256
_intake_comparison = mcs_recovery_database._intake_comparison
_intake_evidence = mcs_recovery_database._intake_evidence
_loss_report = mcs_recovery_database._loss_report
_mark_restored = mcs_recovery_database._mark_restored
_put_back_homecare = mcs_recovery_database._put_back_homecare
_record_hold = mcs_recovery_database._record_hold
_release_staging = mcs_recovery_database._release_staging
_replace_database = mcs_recovery_database._replace_database
_restore_content_digest = mcs_recovery_database._restore_content_digest
_restore_db = mcs_recovery_database._restore_db
_restore_reconcile_pending = mcs_recovery_database._restore_reconcile_pending
_restored_writer_compatible = mcs_recovery_database._restored_writer_compatible
_settle_staging = mcs_recovery_database._settle_staging
_staging_matches = mcs_recovery_database._staging_matches
_staging_record = mcs_recovery_database._staging_record
_table_count = mcs_recovery_database._table_count
_watermark = mcs_recovery_database._watermark


INTERACTIVE_GUIDE_VERSION = 1
_HOMECARE_CHECKOUT_UNVERIFIED = "homecare checkout unverified"


def _report_alert(result, state, detail, text, **extra):
    """Report + deduped human notice. _notify is `hermes send` directly
    (not notify_outbox — the ledger is untouched)."""
    key = mcs_recovery_core._alert_key(state, detail)
    notify, notified_at = mcs_recovery_core._alert_due(result, key, time.time())
    mcs_recovery_core._report(result, detail, alert_key=key, notified_at=notified_at,
            **extra)
    if notify:
        mcs_recovery_services._notify(text)


def _recovery_explanation(detail):
    """機械向けの復旧理由を、通知用の日本語に変換する。"""
    reasons = {
        "git unverifiable:": "プログラムの保存状態を確認できません。Git と導入先フォルダーを確認してください。",
        "standalone_runtime_missing_in_target": "戻し先の版は独立動作に対応していません。独立動作に対応した版を選んでください。",
        "reinstall_incomplete": "必要な再インストールが完了していません。更新ガイドに従って導入を完了してください。",
        "restore_consent without": "復元の承認待ち記録と更新記録が一致しません。記録を確認し、保留を解除しないでください。",
        "restore_consent with": "復元の承認待ち中にプログラムの保存状態が変わっています。保留を維持して更新記録を確認してください。",
        "restore_consent hold lost": "承認待ちの復元先と現在のプログラムが一致しません。更新記録を確認してください。",
        "restore_reconcile_pending": "データベースは復元済みですが、通知記録の照合が未完了です。処理は停止したまま、管理担当者が適合する版で照合方法を確認してください。",
        "restore_incomplete": "データベースの復元が未完了で、更新記録との整合を確認できません。復旧結果の記録を確認してください。",
        "MERGE_HEAD without": "プログラムの統合が中断されていますが、戻し先の版が分かりません。更新記録を確認してください。",
        "merge --abort failed": "中断した統合を取り消せないか、戻し先の版を確認できません。導入先の Git の状態を確認してください。",
        "target tree could not": "更新先のプログラムを正常な状態に戻せません。導入先フォルダーを確認してください。",
        "prev tree could not": "更新前のプログラムを正常な状態に戻せません。導入先フォルダーを確認してください。",
        "resume incomplete:": "一部の常駐処理を復旧できません。復旧結果の記録と常駐処理の状態を確認してください。",
        "local changes outside update:": "更新前後の内容と一致しないプログラムの手動変更があるため、自動で元に戻しませんでした。変更を確認・退避してから復旧をやり直してください。",
        "unclassifiable repo state": "プログラムの状態を判定できないため、自動変更を見送りました。更新記録と導入先の状態を確認してください。",
        "restore_marker_unreadable": "復元の保留記録を読み取れません。保留を維持して記録を確認してください。",
        "backup_unreadable:": "復元用バックアップを読み取れません。保存先とファイルの状態を確認してください。",
        "live_db_unreadable": "現在のデータベースを読み取れません。復旧結果の記録とデータベースの状態を確認してください。",
        "restore_marker_failed:": "復元の保留記録を保存できません。保存先の権限と空き容量を確認してください。",
        "restore_report_failed:": "復元で失われるデータを確認できません。確認できるまで復元を進めないでください。",
        "restore_consent_pending:": "データベースの復元は、人の承認待ちか、承認した人の登録の確認待ちです。"
                                    "損失報告を確認してください。"
                                    "未承認ならMacの端末で mcs_update.py restore-approve を実行してください。"
                                    "チャットと承認の取込みが動いていれば、登録した開発者は /mcs でも承認できます。"
                                    "単独運用で保留中にホストが再起動すると、/mcs も承認の取込みも動きません。"
                                    "職員と結び付けた登録の確認や、提供元設定が確定済みの分割形式（v2）または"
                                    "単一形式（v3）の巻戻しには更新ツールが必要です。起動できないときは修復してから "
                                    "mcs_update.py recover を実行してください。" + mcs_recovery_database.RESTORE_LOSS_NOTICE,
        "restore_failed:": "データベースを復元できません。保留を維持して復旧結果の記録を確認してください。",
        "restore_database_unverifiable": "復元に使う台帳を読み取れません。保留を維持し、現在の台帳とバックアップを確認してください。",
        "restore_tenant_unverified": "台帳と復元先が同じ事業所のものか確認できません。"
                                     "保留を維持し、導入先の登録情報とバックアップの取得元を確認してください。",
        "homecare_put_back_unverifiable": "在宅台帳を巻戻し前の状態に復旧できません。"
                                          "現在の台帳と data/backups/ の内容を確認してから、mcs_update.py recover を実行してください。",
        _HOMECARE_CHECKOUT_UNVERIFIED: "在宅台帳に対応するプログラムの版を確認できず、復旧は完了していません。"
                                       "導入先の版を更新記録と照らし合わせてから、mcs_update.py recover を実行してください。",
        "restore_verify_failed": "復元後のデータベースを確認できません。復旧結果の記録を確認してください。",
        "restore_marker_adopted": "バックアップを採用した導入先では、更新の巻戻しでデータベースを戻しません。保留を維持し、戻すかどうかを担当者が判断してください。",
        "apply failed after merge": "更新の適用に失敗し、更新前の版への巻戻しも完了していません。適用済みとは扱わず、mcs_update.py recover で状態を確認してください。",
    }
    if detail.startswith(("rollback db restore: ", "homecare put back: ")):
        detail = detail.partition(": ")[2]
    for prefix, explanation in reasons.items():
        if detail.startswith(prefix):
            return explanation
    return "復旧を完了できません。data/recovery_report.json の原因記録を確認してください。"



def _cancel_unsent_notices():
    """Cancel never-attempted new-code renders before an old tree restarts."""
    if not os.path.isfile(mcs_recovery_core.LEDGER):
        return 0
    try:
        con = sqlite3.connect(Path(mcs_recovery_core.LEDGER).resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                now = time.time()
                tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "notification_renders" not in tables:
                    if {"notification_delivery_attempts", "notification_intent_cards"} & tables:
                        raise sqlite3.DatabaseError("notice_renders_unverified")
                    return 0
                if not con.execute("SELECT 1 FROM notification_renders WHERE state='queued' LIMIT 1").fetchone():
                    return 0
                columns = {row[1] for row in con.execute("PRAGMA table_info(notification_renders)")}
                # Schema 7 predates outbox-linked notice renders. Only its card renders
                # have a verifiable reissue path without an intent_event_id.
                event_column = "intent_event_id"
                if "intent_event_id" not in columns and con.execute("PRAGMA user_version").fetchone()[0] == 7:
                    event_column = "NULL"
                rows = con.execute(
                    f"SELECT delivery_id,card_id,{event_column} FROM notification_renders r "
                    "WHERE state='queued' AND NOT EXISTS ("
                    "SELECT 1 FROM notification_delivery_attempts a "
                    "WHERE a.delivery_id=r.delivery_id AND a.state IN ('granted','unknown'))").fetchall()
                for delivery_id, card_id, event_id in rows:
                    if card_id is None and event_id is None:
                        raise sqlite3.DatabaseError("notice_event_unverified")
                    con.execute("UPDATE notification_renders SET state='cancelled',updated_at=? "
                                "WHERE delivery_id=? AND state='queued'", (now, delivery_id))
                    if card_id is None:
                        con.execute("UPDATE notify_outbox SET next_try=?,updated_at=? "
                                    "WHERE event_id=? AND state='pending'", (now, now, event_id))
                    else:
                        con.execute("UPDATE notification_intent_cards SET delivery_id=NULL,required_render_rev=0 "
                                    "WHERE delivery_id=?", (delivery_id,))
            return len(rows)
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise ValueError("notice_cancel_failed") from exc


def _notices_cancelled():
    """Report an unverified cancellation as its own hold, as the updater does."""
    try:
        _cancel_unsent_notices()
    except ValueError:
        mcs_recovery_core._report("notice_cancel_failed", "rollback notice cancellation unverified — restart held")
        return False
    return True


def recover(if_stale=False):
    root = None
    previous = mcs_recovery_core._RECOVERY_ROOT
    try:
        try:
            root = mcs_recovery_core._RecoveryRoot(os.path.dirname(mcs_recovery_core.DATA))
        except FileNotFoundError:
            if os.path.lexists(os.path.dirname(mcs_recovery_core.DATA)):
                return _hold("provider_directory_unverified", 2, trusted=False)
        mcs_recovery_core._RECOVERY_ROOT = root
        # The root anchor precedes the gate and every recovery read.
        with ExitStack() as scope:
            try:
                scope.enter_context(mcs_recovery_core._release_scope(os.path.dirname(mcs_recovery_core.DATA)))
            except BlockingIOError:
                return 0
            mcs_recovery_core._check_recovery_root()
            return _recover_legacy(if_stale=if_stale)
    except (OSError, ValueError, mcs_recovery_core._RecoveryRootChanged) as exc:
        if exc.args != ("release_entry_hold",):
            return _hold("recovery_unverified", 2, trusted=False)
        try:
            trusted = _provider_settings_state() != "provider_directory_unverified"
        except mcs_recovery_core._RecoveryRootChanged:
            trusted = False
        try:
            return _hold("release_entry_hold", 2, trusted=trusted)
        except mcs_recovery_core._RecoveryRootChanged:
            return 2                        # reason printed; the root moved before the record
    finally:
        mcs_recovery_core._RECOVERY_ROOT = previous
        if root is not None:
            root.close()


def _completion_pending():
    return _root_receipt_pending('.update-completion.pending')


def _settings_migration_pending():
    return _root_receipt_pending('.install-options-migration.pending')


def _root_receipt_pending(name):
    """The independent watchdog must retain an uncertain private receipt."""
    root = os.path.dirname(os.path.abspath(mcs_recovery_core.DATA))
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        return os.path.lexists(root)
    except OSError:
        return True
    try:
        info, current = os.fstat(fd), os.stat(root)
        if (info.st_uid != os.getuid() or info.st_mode & 0o022
                or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)):
            return True
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            found = False
        else:
            found = True
        again = os.stat(root)
        if found or (again.st_dev, again.st_ino) != (info.st_dev, info.st_ino):
            return True
        try:
            data_fd = os.open(mcs_recovery_core.DATA, os.O_RDONLY | os.O_DIRECTORY)
        except FileNotFoundError:
            return os.path.lexists(mcs_recovery_core.DATA)
        try:
            held, current = os.fstat(data_fd), os.stat(mcs_recovery_core.DATA)
            if (held.st_uid != os.getuid() or held.st_mode & 0o022
                    or (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino)):
                return True
        finally:
            os.close(data_fd)
        again = os.stat(root)
        return (again.st_dev, again.st_ino) != (info.st_dev, info.st_ino)
    except OSError:
        return True
    finally:
        os.close(fd)


# = provider_settings: PROVIDERS, the private-file limit and the namespace names.
_PROVIDERS = ("anthropic", "openai", "jev")
_PROVIDER_FILE_MAX_BYTES = 1024 * 1024
_PROVIDER_IN_FLIGHT = ('.provider-settings-pending.json', '.provider-bootstrap-fresh.json',
                       '.provider-bootstrap-complete.json')
_PROVIDER_FIXED = ('.provider-settings-pending.json', '.provider-settings-authority.json', 'provider_settings')
_PROVIDER_REMNANTS = ('.provider-settings-backup-', '.provider-settings-stage-')
# = update_lifecycle_context._SPLIT_SOURCE_ROOTS and the readers that
# update_repository._split_target_source_matches requires in a split tree.
_SPLIT_SOURCE_ROOTS = ("mcs", "mcs_standalone", "adapters", "hermes_plugin",
                       "lineworks_adapter", "deployment", "scripts", "install.sh", "pyproject.toml")
_SPLIT_READERS = ("mcs/core/mcs_util.py", "mcs/core/provider_settings.py", "mcs/core/mcs_config.py",
                  "mcs/core/safe_io.py", "mcs/llm/cloud_policy.py", "mcs/semantic/semantic_jev.py")
_PROVIDER_SETTINGS_SPLIT_READERS = ("mcs/core/provider_settings_files.py", "mcs/core/provider_settings_model.py",
                                    "mcs/core/provider_settings_read.py", "mcs/core/provider_settings_write.py")


def _file_identity(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_uid, value.st_nlink,
            value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _private_bytes(parent_fd, name, private=True, *, owner=None, limit=_PROVIDER_FILE_MAX_BYTES):
    """= provider_settings._read_file: stable bytes of a regular (0600 when private) file."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent_fd)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_size > limit
                or private and (before.st_uid != (os.getuid() if owner is None else owner)
                                or stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1)):
            raise ValueError("provider_file_invalid")
        raw = b""
        while len(raw) <= limit:
            chunk = os.read(fd, limit + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
        after = os.fstat(fd)
        named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    finally:
        os.close(fd)
    if (len(raw) > limit or _file_identity(before) != _file_identity(after)
            or _file_identity(after) != _file_identity(named)):
        raise ValueError("provider_file_changed")
    return raw, _file_identity(after)


def _strict_json(raw):
    """= mcs_util.strict_json: no duplicate keys or nonfinite constants."""
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("provider_json_invalid")
            value[key] = item
        return value

    def constant(_name):
        raise ValueError("provider_json_invalid")

    def finite(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("provider_json_invalid")
        return result

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=constant, parse_float=finite)


def _common_policy_digest(common):
    """= provider_settings.common_policy_digest over mcs_util.canonical."""
    return hashlib.sha256(json.dumps(
        {key: value for key, value in common.items() if key not in ("drug_map", "sdc", "install_args")},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def _check_common(raw, marker):
    """Verify the common policy and, in format v3, the embedded provider documents."""
    common = _strict_json(raw)
    if not isinstance(common, dict):
        raise ValueError("provider_config_invalid")
    if marker["version"] == 3:
        providers = common.pop("provider_settings", None)
        if not isinstance(providers, dict) or set(providers) != set(_PROVIDERS):
            raise ValueError("provider_config_invalid")
        for name, value in providers.items():
            if not isinstance(value, dict):
                raise ValueError("provider_config_invalid")
            raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
            if hashlib.sha256(raw).hexdigest() != marker["files"][name]:
                raise ValueError("provider_authority_invalid")
    elif "provider_settings" in common:
        raise ValueError("provider_config_ambiguous")
    if _common_policy_digest(common) != marker["common_policy_sha256"]:
        raise ValueError("provider_authority_invalid")
    cloud, semantic = common.get("cloud_llm"), common.get("semantic")
    if (isinstance(cloud, dict) and ("model" in cloud or "profiles" in cloud or "provider_profiles" in cloud
            or "provider_budgets" in cloud and cloud["provider_budgets"] != {})
            or isinstance(semantic, dict) and bool(semantic.keys() & {
                "model", "daily_request_budget", "until", "attempt_timeout_seconds",
                "max_attempts_per_try", "max_questions_per_request"})):
        raise ValueError("provider_config_ambiguous")
    return common


def _authority_marker(raw):
    """Check the committed authority shape that provider_settings._read accepts."""
    authority = _strict_json(raw)
    required = {"version", "state", "files", "common_policy_sha256"}
    digest = re.compile(r"[0-9a-f]{64}")
    if (not isinstance(authority, dict)
            or set(authority) not in (required, required | {"configuration_state"})
            or authority.get("configuration_state", "bootstrap") != "bootstrap"
            or type(authority["version"]) is not int or authority["version"] not in (2, 3)
            or authority["state"] != "committed"
            or not isinstance(authority["common_policy_sha256"], str)
            or digest.fullmatch(authority["common_policy_sha256"]) is None
            or not isinstance(authority["files"], dict) or set(authority["files"]) != set(_PROVIDERS)
            or any(not isinstance(value, str) or digest.fullmatch(value) is None
                   for value in authority["files"].values())):
        raise ValueError("provider_authority_invalid")
    return authority


def _without_authority(root_fd, *, snapshot=False):
    """An embedded provider document requires its committed authority marker."""
    try:
        raw, identity = _private_bytes(root_fd, "config.json", private=False)
        common = _strict_json(raw)
    except FileNotFoundError:
        return "legacy"
    except (OSError, ValueError, TypeError, RecursionError):
        return "provider_settings_unverified"
    if isinstance(common, dict) and "provider_settings" in common:
        return "provider_settings_unverified"
    if snapshot and isinstance(common, dict):
        return "legacy", identity, common.get("update")
    return "legacy"


def _provider_snapshot(root_fd, data_fd):
    """One pass over data/: 'legacy', 'provider_settings_pending' or a split snapshot.

    Only the authority JSON and config.json (already read by _runtime_config)
    are parsed. Provider files are compared as opaque
    bytes against its hashes; backup and stage remnants are never opened
    (they hold earlier settings and are retained by provider_settings._commit).
    """
    for name in _PROVIDER_IN_FLIGHT:
        try:
            os.stat(name, dir_fd=data_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        return "provider_settings_pending"
    names = set()
    for name in _PROVIDER_FIXED:
        try:
            os.stat(name, dir_fd=data_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        names.add(name)
    with os.scandir(data_fd) as entries:
        for index, entry in enumerate(entries):
            if index >= 100000:
                raise ValueError("provider_artifact_scan_limit")
            if entry.name in _PROVIDER_FIXED or entry.name.startswith(_PROVIDER_REMNANTS):
                names.add(entry.name)
    if not names:
        return _without_authority(root_fd, snapshot=True)
    if '.provider-settings-pending.json' in names or '.provider-settings-authority.json' not in names:
        raise ValueError("provider_authority_missing")
    raw, authority = _private_bytes(data_fd, '.provider-settings-authority.json')
    marker = _authority_marker(raw)
    raw, common = _private_bytes(root_fd, "config.json", private=False)
    update = _check_common(raw, marker).get("update")
    single = marker["version"] == 3
    snapshot = ("single" if single else "split", frozenset(names), authority, common)
    if single and "provider_settings" not in names:
        return (*snapshot, update)
    settings_fd = os.open('provider_settings', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                          dir_fd=data_fd)
    try:
        held = os.fstat(settings_fd)
        if held.st_uid != os.getuid() or stat.S_IMODE(held.st_mode) != 0o700:
            raise ValueError("provider_directory_invalid")
        files = []
        for name in _PROVIDERS:
            if single:
                try:
                    os.stat(name + ".json", dir_fd=settings_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise ValueError("provider_config_ambiguous")
            raw, identity = _private_bytes(settings_fd, name + ".json")
            if hashlib.sha256(raw).hexdigest() != marker["files"][name]:
                raise ValueError("provider_authority_invalid")
            files.append(identity)
        named = os.stat('provider_settings', dir_fd=data_fd, follow_symlinks=False)
        if _file_identity(named) != _file_identity(held) or _file_identity(os.fstat(settings_fd)) != _file_identity(held):
            raise ValueError("provider_settings_changed")
    finally:
        os.close(settings_fd)
    return (*snapshot, _file_identity(held), tuple(files), update)


def _install_options_base(root_fd, data_fd, single):
    """Mirror install_options.inspect without importing the interrupted checkout."""
    def selection(obj):
        options = obj["install_args"]
        allowed = {"--no-brew", "--no-llm", "--no-plugin", "--no-recovery", "--with-tailscale", "--with-yomitoku"}
        if not isinstance(options, list) or any(value not in allowed for value in options):
            raise ValueError("install_options_invalid")
        return sorted(set(options))

    config = _strict_json(_private_bytes(root_fd, "config.json", private=False)[0])
    if not isinstance(config, dict) or ("provider_settings" in config) != single:
        raise ValueError("install_options_unverified")
    central = selection(config) if "install_args" in config else None
    legacy = digest = None
    if not single:
        try:
            raw, _ = _private_bytes(data_fd, "install_options.json", private=False)
        except FileNotFoundError:
            pass
        else:
            obj = _strict_json(raw)
            if (len(raw) > 65536 or not isinstance(obj, dict) or type(obj.get("v", 1)) is not int
                    or obj.get("v", 1) != 1):
                raise ValueError("install_options_invalid")
            legacy = selection(obj)
            if central is not None and central != legacy:
                raise ValueError("install_options_conflict")
            digest = hashlib.sha256(raw).hexdigest()
    if central is None and legacy is None:
        return "empty"
    return hashlib.sha256(json.dumps([central, legacy, digest], separators=(",", ":")).encode()).hexdigest()


def _provider_settings_state(*, developers=None, operation=None):
    """'legacy', verified 'split' or 'single', or the reason to hold recovery.

    Pending, bootstrap, incomplete, unprovable and changed-during-scan states
    hold. 'provider_directory_unverified' means the report path is untrusted.
    """
    unverified = "provider_directory_unverified"
    root = os.path.dirname(os.path.abspath(mcs_recovery_core.DATA))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        mcs_recovery_core._check_recovery_root()
        root_fd = os.dup(mcs_recovery_core._RECOVERY_ROOT.fd) if mcs_recovery_core._RECOVERY_ROOT is not None else os.open(root, flags)
    except FileNotFoundError:
        return unverified if operation is not None or os.path.lexists(root) else "legacy"
    except OSError:
        return unverified
    try:
        root_info = os.fstat(root_fd)
        root_path = os.stat(root, follow_symlinks=mcs_recovery_core._RECOVERY_ROOT is not None)
        if (root_info.st_uid != os.getuid() or root_info.st_mode & 0o022
                or (root_info.st_dev, root_info.st_ino) != (root_path.st_dev, root_path.st_ino)):
            return unverified
        try:
            data_fd = os.open(os.path.basename(mcs_recovery_core.DATA), flags, dir_fd=root_fd)
        except FileNotFoundError:
            return unverified if operation is not None or os.path.lexists(mcs_recovery_core.DATA) else _without_authority(root_fd)
        try:
            before = os.fstat(data_fd)
            current = os.stat(mcs_recovery_core.DATA, follow_symlinks=False)
            if (before.st_uid != os.getuid() or before.st_mode & 0o022
                    or (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino)):
                return unverified
            try:
                def snapshot():
                    value = _provider_snapshot(root_fd, data_fd)
                    if operation is not None:
                        if (isinstance(value, str) or _install_options_base(
                                root_fd, data_fd, value[0] == "single") != operation["install_options_base"]):
                            raise ValueError("install_options_changed")
                    return value

                first = snapshot()
                second = snapshot()
                if first != second:
                    return "provider_settings_unverified"
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                return "provider_settings_unverified"
            after = os.fstat(data_fd)
            current = os.stat(mcs_recovery_core.DATA, follow_symlinks=False)
            # Runtime churn in data/ moves only its times; the provider namespace
            # and file identities above decide, as in provider_settings._read.
            def anchor(value):
                return (value.st_dev, value.st_ino, value.st_mode, value.st_uid)
            root_after = os.fstat(root_fd)
            mcs_recovery_core._check_recovery_root()
            root_current = os.stat(root, follow_symlinks=mcs_recovery_core._RECOVERY_ROOT is not None)
            if (anchor(before) != anchor(after) or anchor(after) != anchor(current)
                    or anchor(root_info) != anchor(root_after) or anchor(root_after) != anchor(root_current)):
                return unverified
            if isinstance(first, str):
                return first
            # Only expose the registry read with the verified common policy. Never
            # reopen config.json after verification or use an uncommitted snapshot.
            if developers is not None and isinstance(first[-1], dict):
                entries = first[-1].get("developers")
                if isinstance(entries, list):
                    developers.extend(entries)
            return first[0]
        finally:
            os.close(data_fd)
    except OSError:
        return unverified
    finally:
        os.close(root_fd)


def _verified_developers():
    """Read through the same authority and directory checks even on a retry."""
    developers = []
    if _provider_settings_state(developers=developers) not in ("legacy", "split", "single"):
        return []
    return developers


def _device_directory(root):
    """= tenant_record.device_directory. Neither HOME nor MCS_ROOT identifies the OS account."""
    if sys.platform == "darwin":
        import pwd
        try:
            standard = Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".mcs"
            if root.absolute() == standard or root.samefile(standard):
                return Path("/Users/Shared/.machisoi-tenant")
        except FileNotFoundError:
            return None
        except (KeyError, OSError):
            raise ValueError("restore_tenant_unverified") from None
    return None


def _device_tenant(root, tenant_id):
    """Recovery can verify the device reservation, never create or repair it."""
    directory = _device_directory(root)
    if directory is None:
        return tenant_id
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        if tenant_id is None:
            return None
        raise
    try:
        info = os.fstat(fd)
        if (tenant_id is None or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("restore_tenant_unverified")
        slot, _ = _private_bytes(fd, "installation", owner=os.geteuid(), limit=32)
        if slot != tenant_id.encode("ascii") or _file_identity(info) != _file_identity(directory.lstat()):
            raise ValueError("restore_tenant_unverified")
        return tenant_id
    finally:
        os.close(fd)


def _verified_tenant():
    """Read the installation's private record without depending on a working checkout."""
    mcs_recovery_core._check_recovery_root()
    pin = mcs_recovery_core._RECOVERY_ROOT
    root = Path(mcs_recovery_core.DATA).absolute().parent
    directory = os.dup(pin.fd) if pin is not None else os.open(
        root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        try:
            os.stat(".machisoi-tenant.pending", dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("restore_tenant_unverified")
        name = ".machisoi-tenant.json"
        try:
            os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            _device_tenant(root, None)  # can only return None; the device-slot check itself may raise
            return None
        raw, _ = _private_bytes(directory, name, owner=os.geteuid(), limit=4096)
    finally:
        os.close(directory)
        mcs_recovery_core._check_recovery_root()
    value = _strict_json(raw)
    # The profession is the office's installation type: an opaque identifier checked for shape and
    # later compared with each database mark. No occupation name appears in recovery, so adding one
    # to the application never edits this file.
    if (not isinstance(value, dict)
            or value.keys() != {"schema_version", "tenant_id", "profession", "login_sha256", "account_id"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or not isinstance(value["profession"], str) or not re.fullmatch(r"[a-z][a-z0-9]{1,30}", value["profession"])
            or not isinstance(value["tenant_id"], str) or not re.fullmatch(r"[0-9a-f]{32}", value["tenant_id"])
            or not isinstance(value["login_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["login_sha256"])
            or value["account_id"] is not None and (
                type(value["account_id"]) is not int or not 0 < value["account_id"] < 2**63)):
        raise ValueError("restore_tenant_unverified")
    return (value["profession"], _device_tenant(root, value["tenant_id"]))


mcs_recovery_database.configure(_verified_developers, _verified_tenant, _strict_json)


def _rendered_wrapper(head, path):
    """= update_repository: a standalone cron wrapper rendered from a tracked template."""
    name = path[len("scripts/"):]
    if not path.startswith("scripts/") or "/" in name or not name.endswith(".sh"):
        return False
    found = mcs_recovery_core._git(["cat-file", "-e", head + ":deployment/scripts/" + name])
    return found is not None and found.returncode == 0


def _split_checkout_hold(applying, *, single=False, head=None):
    """Why a settled split install must not take a watchdog route, or None.

    Like update_recovery under split settings: run only the current HEAD with
    its settings readers and an unmodified tree, so no route switches the tree,
    and leave rollback (another version's readers) to the target updater.
    """
    if isinstance(applying, dict) and applying.get("rollback"):
        return "provider_rollback_hold"
    head = mcs_recovery_core._head() if head is None else head
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head) is None:
        return "provider_checkout_hold"
    readers = list(_SPLIT_READERS)
    split_layout = False
    for name in _PROVIDER_SETTINGS_SPLIT_READERS:
        probe = mcs_recovery_core._git(["cat-file", "-e", head + ":" + name])
        split_layout = split_layout or probe is not None and probe.returncode == 0
    if split_layout:
        readers.extend(_PROVIDER_SETTINGS_SPLIT_READERS)
    for name in readers:
        found = mcs_recovery_core._git(["cat-file", "-e", head + ":" + name])
        if found is None or found.returncode != 0:
            return "provider_checkout_hold"
    if os.path.lexists(os.path.join(mcs_recovery_core.REPO, ".git", "MERGE_HEAD")):
        return "provider_checkout_hold"
    # None (unverifiable, including sha256 object ids) holds as well.
    if mcs_recovery_core._local_changes_outside(head, head) != []:
        return "provider_checkout_hold"
    extras = mcs_recovery_core._git(["ls-files", "--others", "-z", "--", *_SPLIT_SOURCE_ROOTS])
    if extras is None or extras.returncode != 0 or any(
            path and not (path.endswith(".pyc") and "__pycache__" in path.split("/"))
            and not _rendered_wrapper(head, path)
            for path in extras.stdout.split("\0")):
        return "provider_checkout_hold"
    forward = isinstance(applying, dict) and applying.get("sha") == head
    if single or forward:
        capability = mcs_recovery_core._git(["grep", "-q", "-E", "-e", "^SINGLE_FILE_AUTHORITY_VERSION = 3$",
                                             head, "--", "mcs/core/provider_settings.py",
                                             "mcs/core/provider_settings_model.py"])
        if (capability is None or capability.returncode not in (0, 1)
                or single and capability.returncode != 0):
            return "provider_checkout_hold"
        if forward and not single and capability.returncode == 0:
            # A v2 parent omits the migration flag. Only the target updater can complete the v3 write.
            return "provider_migration_pending" if mcs_recovery_core._head() == head else "provider_checkout_hold"
    return None if mcs_recovery_core._head() == head else "provider_checkout_hold"


_HOLD_TEXT = {
    "settings_migration_hold": ("導入設定の移行結果を確認できません。保留記録と設定を保持し、担当者に確認してください。",
                                "install options migration result is unverified"),
    "provider_settings_pending": ("提供元設定の書込みまたは初回導入が完了していないため復旧を保留します。設定と保留記録を保持してください。",
                                  "provider settings write or bootstrap is pending"),
    "provider_settings_unverified": ("提供元設定を確認できないため復旧を保留します。設定と保留記録を保持してください。",
                                     "provider settings are incomplete, unprovable or changed during the check"),
    "provider_directory_unverified": ("導入先フォルダーを確認できないため復旧を保留します。設定と保留記録を保持してください。",
                                      "installation directory is unverified"),
    "provider_editor_lock_invalid": ("設定の編集ロックを確認できないため復旧を保留します。設定と保留記録を保持してください。",
                                     "config editor lock is unverified"),
    "provider_checkout_hold": ("提供元別設定の導入先で、プログラムが変更なしの対応版であることを確認できないため復旧を保留します。"
                               "mcs_update.py recover で確認してください。",
                               "split settings need an unmodified checkout with settings readers at HEAD"),
    "provider_rollback_hold": ("提供元別設定の導入先では、独立監視は巻戻しを続けません。mcs_update.py recover で復旧してください。",
                               "split settings rollback is left to the target updater"),
    "provider_migration_pending": ("提供元設定の移行完了を確認できないため復旧を保留します。移行先の版の mcs_update.py recover で復旧してください。",
                                   "provider migration requires target updater recovery; writer status unverified"),
    "rollback_direction_unverified": ("更新記録の操作名と巻戻しの指定が一致しないため、復旧を保留しました。"
                                      "data/ の中は変えずに、管理担当者に確認してください。",
                                      "journal tag and rollback flag disagree or are invalid"),
    "update_completion_hold": ("更新の後処理を確認できません。記録を削除せず、--status で状態を確認し、管理者に連絡してください。",
                               "update completion is unverified"),
    "release_entry_hold": ("リリース管理の記録があるか、その管理フォルダーを確認できないため、独立復旧監視は復旧を保留します。"
                           "記録を削除せず、mcs_update.py status で確認してください。",
                           "release owner state is present or its control directory is unverified"),
    "recovery_unverified": ("導入先フォルダーまたは復旧に使うファイルを確認できないため復旧を保留します。"
                            "設定と保留記録を保持し、--status と復旧結果の記録を確認してください。",
                            "recovery root or files are unverified"),
    "provider_migration_hold_unverified": ("復旧の保留記録を確認できません。保留記録と設定を保持し、担当者に確認してください。",
                                           "provider hold marker could not be verified"),
}


def _carried(last):
    """Keys of the previous report that a hold record must not drop."""
    return {key: last[key] for key, kinds in (("drainers_key", (str,)), ("alert_key", (str,)),
                                              ("notified_at", (int, float)))
            if type(last.get(key)) in kinds}


def _hold(result, code, trusted=True, record=True):
    """Print the hold and record it once; an unchanged hold is not rewritten."""
    with suppress(OSError, ValueError):
        print(_HOLD_TEXT[result][0])
    if trusted and record:
        last = mcs_recovery_core._last_report()
        if (last.get("result"), last.get("held")) != (result, True):
            mcs_recovery_core._report(result, _HOLD_TEXT[result][1], held=True, writers_stopped=False,
                                      **_carried(last))
    return code


def _journal_fresh(state):
    """The newest journal entry is younger than STALE_S (an apply may still own it)."""
    applying = state.get("applying")
    if not applying and not state.get("stages"):
        return False
    last = max([s.get("at", 0) for s in state.get("stages", [])]
               + [(applying or {}).get("at", 0)])
    return bool(last) and abs(time.time() - last) < mcs_recovery_core.STALE_S  # far future: clock moved back


def _restore_entered(state):
    """= mcs_update._restore_entered: a consent record, or a restore marker
    other than the backup-adoption one (unreadable counts, fail closed)."""
    marker = mcs_recovery_core._awaiting_consent() or mcs_recovery_core._unreconciled_restore()
    return bool(state.get("restore_consent")) or (
        marker is not None and marker.get("by") != "mcs_backup_restore")


def _rollback_not_started(state, applying):
    """= mcs_update._rollback_not_started, stricter: any restore marker keeps
    the freeze. The rollback of the last applied version stopped at or before
    quiesce, so that version and its DB are unchanged."""
    applied = state.get("applied") or []
    if not (applying.get("hold_before_change") is True
            and not applying.get("restore_incomplete") and not state.get("restore_consent")
            and applied and applied[-1].get("sha") == applying.get("prev_sha")
            and not os.path.lexists(os.path.join(mcs_recovery_core.DATA, "restore_pending.json"))
            and not os.path.lexists(os.path.join(mcs_recovery_core.REPO, ".git", "MERGE_HEAD"))):
        return False
    return mcs_recovery_core._head() == applying.get("prev_sha") and mcs_recovery_core._clean() is True


def _clear_hold():
    """Record once that an earlier hold no longer applies."""
    last = mcs_recovery_core._last_report()
    if last.get("held") is True and _provider_settings_state() != "provider_directory_unverified":
        mcs_recovery_core._report("hold_cleared", "earlier watchdog hold no longer applies", **_carried(last))


def _lock_provider_editor():
    """Borrow the config editor lock until all recovery effects have finished."""
    root = os.path.dirname(os.path.abspath(mcs_recovery_core.DATA))
    mcs_recovery_core._check_recovery_root()
    root_fd = (os.dup(mcs_recovery_core._RECOVERY_ROOT.fd) if mcs_recovery_core._RECOVERY_ROOT is not None else
               os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC))
    try:
        directory = os.fstat(root_fd)
        current = os.stat(root, follow_symlinks=mcs_recovery_core._RECOVERY_ROOT is not None)
        if (directory.st_uid != os.getuid() or directory.st_mode & 0o022
                or (directory.st_dev, directory.st_ino) != (current.st_dev, current.st_ino)):
            raise ValueError('provider_editor_lock_invalid')
        fd = os.open('config.json.edit.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     0o600, dir_fd=root_fd)
        try:
            held = os.fstat(fd)
            if (not stat.S_ISREG(held.st_mode) or held.st_uid != os.getuid()
                    or stat.S_IMODE(held.st_mode) != 0o600 or held.st_nlink != 1 or held.st_size):
                raise ValueError('provider_editor_lock_invalid')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return None
            current = os.stat('config.json.edit.lock', dir_fd=root_fd, follow_symlinks=False)
            after = os.fstat(fd)
            mcs_recovery_core._check_recovery_root()
            root_after = os.stat(root, follow_symlinks=mcs_recovery_core._RECOVERY_ROOT is not None)
            def identity(value):
                return (value.st_dev, value.st_ino, value.st_mode, value.st_uid,
                        value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
            if (identity(held) != identity(after) or identity(after) != identity(current)
                    or (directory.st_dev, directory.st_ino, directory.st_mode, directory.st_uid)
                    != (root_after.st_dev, root_after.st_ino, root_after.st_mode, root_after.st_uid)):
                raise ValueError('provider_editor_lock_invalid')
            return fd
        except BaseException:
            os.close(fd)
            raise
    finally:
        os.close(root_fd)


def _unspent(state, cid):
    """Manual operations have no command. A recorded outcome belongs to its original command."""
    return cid is None or (isinstance(cid, str) and cid not in state.get("executed", {}))


def _failed_restore(state, applying):
    """A failed command cannot finish again. Only the already frozen DB restore may resume."""
    cid = applying.get("command_id")
    backup = applying.get("backup_path")
    if not (_versions_clear(applying)
            and applying.get("rollback") is True and applying.get("schema_bump") is True
            and applying.get("restore_incomplete") is True and isinstance(backup, str) and backup.strip()
            and isinstance(cid, str) and cid.strip()):
        return False
    receipt = state.get("executed", {}).get(cid)
    return isinstance(receipt, dict) and receipt.get("result") == "failed"


def _direction_clear(applying):
    """= update_journal.direction_clear, without importing the checkout during recovery."""
    tag, rollback = applying.get("tag"), applying.get("rollback", False)
    if type(rollback) is not bool:
        return False
    return "tag" not in applying or (isinstance(tag, str) and tag.startswith("rollback:") == rollback)


def _versions_clear(applying):
    """= update_homecare._versions_clear, without importing the checkout during recovery."""
    previous, target = applying.get("prev_sha"), applying.get("sha")
    return (isinstance(previous, str) and isinstance(target, str)
            and all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) for sha in (previous, target))
            and len(previous) == len(target) and previous != target and _direction_clear(applying))


def _homecare_failure(error):
    """Keep private OS and SQLite details out of reports, including failures while replacing the file."""
    reason = ("restore_tenant_unverified" if str(error) == "restore_tenant_unverified"
              else "homecare_put_back_unverifiable")
    return "homecare put back: " + reason


def _put_back_records(state, *, classified_head=None):
    """Return the current journal, or None if a classified checkout cannot be confirmed."""
    applying = state.get("applying")
    if not isinstance(applying, dict) or not applying.get("homecare_set_aside"):
        return state
    head = mcs_recovery_core._head()
    previous, target = applying.get("prev_sha"), applying.get("sha")
    if classified_head is not None and (
            not classified_head or classified_head not in (previous, target) or head != classified_head):
        return None  # An unknown checkout cannot prove that the set-aside is no longer needed.
    if not _versions_clear(applying):
        return state if classified_head is None else None
    if not head or head != (previous if applying.get("rollback") else target):
        return state
    kept = mcs_recovery_database._put_back_homecare(applying)
    state = mcs_recovery_core._load_state()     # the replacement journaled its own staging
    state["applying"].pop("homecare_set_aside", None)
    mcs_recovery_core._save_state(state)
    if kept:
        mcs_recovery_core._report("homecare_set_aside_kept", kept)
        mcs_recovery_services._notify("[MCS] " + kept)
    return state


class StandaloneRestart:
    """Only the last host request is outstanding. Older tools must see a completed journal."""

    @staticmethod
    def _receipt(state, sha, rollback_tag):
        applied = state.get("applied") or []
        if applied and (applied[-1].get("sha") != sha or "release_ref" in applied[-1]):
            return None
        if rollback_tag is None:
            return applied[-1].get("at") if applied else None
        if isinstance(rollback_tag, str) and rollback_tag:
            attempt = state.get("attempts", {}).get(rollback_tag)
            if isinstance(attempt, dict) and attempt.get("result") == "rolled_back":
                return attempt.get("at")
        return None

    @staticmethod
    def _marker(path):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("update_marker_unverified")
        return [info.st_dev, info.st_ino, info.st_ctime_ns]

    @classmethod
    def pending(cls, state, sha, rollback_tag, status, marker):
        """Bind the intent to a saved apply or to the exact rollback attempt."""
        receipt = cls._receipt(state, sha, rollback_tag)
        live = status() or {}
        generation = live.get("generation")
        if (type(receipt) not in (int, float) or not 0 < receipt <= time.time() + 2
                or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)
                or not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{32}", generation)):
            return
        entry = {"sha": sha, "generation": generation, "at": receipt}
        if rollback_tag is not None:
            entry["rollback_tag"] = rollback_tag
        with suppress(OSError, ValueError):
            ident = cls._marker(marker)
            if (ident is not None and live.get("update_in_progress") is True
                    and isinstance(live.get("update_marker"), dict)):
                entry["marker"] = ident
        state["standalone_restart"] = entry

    @classmethod
    def committed(cls, state):
        pending = state.get("standalone_restart")
        if not isinstance(pending, dict) or ("rollback_tag" in pending and not pending["rollback_tag"]):
            return False
        if "rollback_tag" not in pending:
            current = (state.get("applied") or [{}])[-1]
            cid = current.get("command_id")
            if cid is not None:
                receipt = state.get("executed", {}).get(cid) if isinstance(cid, str) else None
                if not isinstance(receipt, dict) or receipt.get("result") != "applied":
                    return False
        return (not state.get("_corrupt") and state.get("applying") is None and not state.get("stages")
                and not state.get("restore_consent")
                and isinstance(pending.get("sha"), str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", pending["sha"])
                and isinstance(pending.get("generation"), str) and re.fullmatch(r"[0-9a-f]{32}", pending["generation"])
                and type(pending.get("at")) in (int, float) and 0 < pending["at"] <= time.time() + 2
                and cls._receipt(state, pending.get("sha"), pending.get("rollback_tag")) == pending["at"])

    @classmethod
    def save_verified(cls, before, after, data, locks, load, save):
        """Fence both legacy completion and restart cleanup, including retry attempts."""
        try:
            cls._save_transition(before, after, data, locks, load, save)
            return True
        except (_RecoveryRootChanged, OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            return False

    @staticmethod
    def _save_transition(before, after, data, locks, load, save):
        def encode(value):
            return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")

        with ExitStack() as stack:
            root = _RecoveryRoot(data.parent)
            stack.callback(root.close)
            directory = os.open(data.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root.fd)
            stack.callback(os.close, directory)
            info = os.fstat(directory)

            def check_owner():
                root.check()
                if (info.st_uid != os.getuid() or info.st_mode & 0o022
                        or _root_identity(info) != _root_identity(data.stat(follow_symlinks=False))):
                    raise ValueError("restart_directory_changed")
                for name, lock in zip(("update.lock", "run.lock"), locks, strict=True):
                    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if not stat.S_ISREG(current.st_mode) or not os.path.samestat(current, os.fstat(lock)):
                        raise ValueError("restart_lock_changed")

            check_owner()
            original = encode(before)
            receipt = ".update-completion.pending"
            phase = "restart" if "standalone_restart" in before else "applying" if before.get("applying") else "done"
            body = encode({"v": 1, "kind": "update-completion", "phase": phase,
                           "operation": uuid.uuid4().hex, "start_digest": hashlib.sha256(original).hexdigest(),
                           "root": list(root.target[:2]), "data": [info.st_dev, info.st_ino]}) + b"\n"
            fd = os.open(receipt, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root.fd)
            stack.callback(os.close, fd)
            if os.write(fd, body) != len(body):
                raise OSError("restart_receipt_incomplete")
            os.fsync(fd)
            os.fsync(root.fd)

            def verify():
                check_owner()
                current = os.stat(receipt, dir_fd=root.fd, follow_symlinks=False)
                if (not os.path.samestat(current, os.fstat(fd)) or current.st_nlink != 1
                        or current.st_uid != os.getuid() or stat.S_IMODE(current.st_mode) != 0o600
                        or os.pread(fd, len(body) + 1, 0) != body):
                    raise ValueError("restart_receipt_changed")

            def finish():
                verify()
                os.unlink(receipt, dir_fd=root.fd)
                os.fsync(root.fd)

            if encode(load()) != original:
                raise ValueError("restart_journal_changed")
            verify()
            expected = encode(after)
            try:
                # A failed request keeps its reservation. Recheck it without rewriting the journal.
                if original != expected:
                    save(after)
            except KeyboardInterrupt:
                # A still-intact reservation can resume without republishing its request.
                if encode(load()) == original:
                    finish()
                raise
            # Compare the published fields without filling absent keys with defaults.
            if encode(_strict_json(_read_regular_bytes(data / "update_state.json"))) != expected:
                raise ValueError("restart_journal_unconfirmed")
            finish()

    @classmethod
    def resume(cls, state, marker, head, status, save, *, locks=None, load=None):
        """An older launcher cannot prove its locks. Leave the reservation for a compatible recovery."""
        if locks is None or load is None or not cls.committed(state):
            return False
        pending = state["standalone_restart"]
        live = status()
        expected = pending.get("generation")
        if not live or pending["sha"] != head or not re.fullmatch(r"[0-9a-f]{32}", live["generation"]):
            return False
        try:
            identity = cls._marker(marker)
            if identity is not None:
                # A finished recovery can die between its final save and releasing its own marker.
                if (live["generation"] != expected or identity != pending.get("marker")
                        or live["restart_reservation"] is not None):
                    return False
                os.unlink(marker)
                live = status()  # otherwise wait for a fresh heartbeat on the next recovery pass
                if not live or live.get("generation") != expected:
                    return False
            if live["generation"] == expected and live.get("restarting") is not True:
                if (live.get("restarting") is not False or live.get("update_in_progress") is not False
                        or live["update_marker"] is not None or live["restart_reservation"] is not None
                        or os.path.lexists(marker) or not cls._publish(Path(marker).parent, expected)):
                    return False
            cleaned = {k: v for k, v in state.items() if k != "standalone_restart"}
            return cls.save_verified(state, cleaned, Path(marker).parent, locks, load, save)
        except (_RecoveryRootChanged, OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            return False

    @staticmethod
    def key(state):
        return hashlib.sha256(json.dumps(state["standalone_restart"], sort_keys=True).encode()).hexdigest()[:32]

    @classmethod
    def report(cls, state, success, report, last):
        key = cls.key(state)
        same = last.get("result") == "restart_request_failed" and last.get("restart_key") == key
        fields = {"restart_key": key}
        if same and last.get("completed") in ("resumed_done", "resumed"):
            fields["completed"] = last["completed"]
        if not success:
            report("restart_request_failed", "standalone restart handoff unverified", **fields)
        elif same:
            report("restart_handoff_completed", "standalone restart handoff completed", **fields)

    @staticmethod
    def _publish(data, generation):
        """Respect both request paths. Never replace a user's request or another generation's."""
        manual = Path(data, "standalone-restart.request")
        automatic = manual.with_name(manual.name + "." + generation)
        for path in (manual, automatic):
            try:
                previous = _strict_json(_read_regular_bytes(path, 2048, private=True))
            except FileNotFoundError:
                continue
            if (not isinstance(previous, dict) or set(previous) != {"generation", "request_id", "requested_at"}
                    or any(not isinstance(previous[k], str) or not re.fullmatch(r"[0-9a-f]{32}", previous[k])
                           for k in ("generation", "request_id"))
                    or type(previous["requested_at"]) not in (int, float)
                    or not 0 <= previous["requested_at"] < 1e12):
                return False
            if previous["generation"] == generation:
                age = time.time() - previous["requested_at"]
                return -2 <= age <= 15
            if path == automatic:
                return False
        # Use the same exclusive generation-specific publication as the host's automatic restarts.
        request = {"generation": generation, "request_id": uuid.uuid4().hex, "requested_at": time.time()}
        staging = manual.with_name(".restart." + request["request_id"])
        try:
            _atomic_json(staging, request, ".restart.", suffix="")
            os.link(staging, automatic)
        finally:
            with suppress(FileNotFoundError):
                staging.unlink()
        return True


def _pending_restart(state, sha, rollback_tag=None):
    state["stages"] = []
    if mcs_recovery_core._runtime_mode() == "standalone":
        StandaloneRestart.pending(state, sha, rollback_tag, mcs_recovery_services._standalone_status,
                                  mcs_recovery_core.MARKER_PATH)


def _finish_restart(state, result, plugin_changed, *, publish):
    pending = "standalone_restart" in state
    extra = {"restart_key": StandaloneRestart.key(state)} if pending else {}
    code = mcs_recovery_services._restart_services(
        result, mcs_recovery_core._runtime_mode() == "standalone" or bool(plugin_changed), **extra)
    if not code and pending:
        cleaned = {k: v for k, v in state.items() if k != "standalone_restart"}
        if not publish(state, cleaned):
            return _hold("update_completion_hold", 2, record=False)
    return code


def _record_reverted(state, applied, now):
    """= update_journal.record_reverted, without importing the checkout during recovery."""
    reverted = applied[-1]
    state["applied"] = applied[:-1]
    state.setdefault("attempts", {})[reverted.get("tag") or "?"] = {"result": "rolled_back", "at": now}
    cid = reverted.get("command_id")
    if not reverted.get("sha") or not isinstance(cid, str) or not cid:
        return
    receipt = state.get("executed", {}).get(cid)
    if isinstance(receipt, dict) and receipt.get("result") == "applied" and receipt.get("postcheck") == "pending":
        receipt["postcheck"] = "rolled_back"


def _recover_legacy(if_stale=False):
    mcs_recovery_core._check_recovery_root()
    if _completion_pending():
        return _hold("update_completion_hold", 2, record=False)
    state = mcs_recovery_core._load_state()
    # Without the locks a running apply looks like a hold: the periodic run
    # prints it but leaves the record to a stale journal or the locked check.
    record = not (if_stale and _journal_fresh(state))
    if _settings_migration_pending():
        return _hold("settings_migration_hold", 2, record=record,
                     trusted=_provider_settings_state() != "provider_directory_unverified")
    if state.get("_corrupt"):
        mcs_recovery_core._report("corrupt_state",
                "update_state.json unreadable — escalate, do nothing")
        return 2
    if mcs_recovery_core._unreconciled_restore() is not None and not mcs_recovery_database._restored_writer_compatible():
        mcs_recovery_core._report("restore_reconcile_pending", "restored DB awaits compatible notification reconciliation")
        return 1
    applying = state.get("applying")
    stages = [s.get("stage") for s in state.get("stages", [])]
    if not applying and not stages and "standalone_restart" not in state \
            and not os.path.exists(mcs_recovery_core.MARKER_PATH):
        _clear_hold()
        return 0                            # nothing to recover in any provider settings state
    provider_state = _provider_settings_state()
    if provider_state not in ("legacy", "split", "single"):
        return _hold(provider_state, 2, record=record, trusted=provider_state != "provider_directory_unverified")
    upd_fd = mcs_recovery_core._try_lock(mcs_recovery_core.UPDATE_LOCK)
    if upd_fd is None:
        return 0                            # an apply is alive
    try:
        run_fd = mcs_recovery_core._try_lock(mcs_recovery_core.RUN_LOCK)
    except BaseException:
        os.close(upd_fd)
        raise
    if run_fd is None:
        os.close(upd_fd)
        return 0                            # a tick is running — retry
    editor_fd = None
    try:
        try:
            editor_fd = _lock_provider_editor()
        except (OSError, ValueError):
            return _hold("provider_editor_lock_invalid", 2)
        if editor_fd is None:
            return 2                        # an editor is publishing — retry
        mcs_recovery_core._check_recovery_root()
        if _completion_pending():
            record = False
            return _hold("update_completion_hold", 2, record=False)
        state = mcs_recovery_core._load_state()               # fresh view under the locks
        record = not (if_stale and _journal_fresh(state))
        provider_state = _provider_settings_state()
        if provider_state not in ("legacy", "split", "single"):
            return _hold(provider_state, 2, record=record, trusted=provider_state != "provider_directory_unverified")
        if _settings_migration_pending():
            return _hold("settings_migration_hold", 2, record=record)
        if state.get("_corrupt"):
            mcs_recovery_core._report("corrupt_state", "update_state.json unreadable under lock")
            return 2
        if mcs_recovery_core._unreconciled_restore() is not None and not mcs_recovery_database._restored_writer_compatible():
            mcs_recovery_core._report("restore_reconcile_pending", "restored DB awaits compatible notification reconciliation")
            return 1
        applying = state.get("applying")
        stages = [s.get("stage") for s in state.get("stages", [])]
        if not applying and "done" in stages:
            # Match the main recovery tool: never spend or replace an earlier receipt.
            cid = (state.get("applied") or [{}])[-1].get("command_id")
            if not _unspent(state, cid):
                if not record:
                    return 0
                record = False
                return _hold("update_completion_hold", 2, record=False)
        if applying and not _direction_clear(applying):
            if not record:
                return 0  # A fresh journal stays untouched even if it ages during this pass.
            record = False  # A damaged journal cannot establish that the ledger was never exchanged.
            return _hold("rollback_direction_unverified", 2)
        homecare_failure = None
        if not (if_stale and _journal_fresh(state)):
            try:
                current = _put_back_records(state)    # before the program and provider holds below
                if current is not None:
                    state, applying = current, current.get("applying")
            except (OSError, ValueError, TypeError) as error:
                homecare_failure = _homecare_failure(error)
        # An initial observation of the older program is provisional too. A failed
        # merge abort can bypass the second observation that would confirm it.
        if homecare_failure is None and (applying or {}).get("homecare_set_aside"):
            homecare_failure = _HOMECARE_CHECKOUT_UNVERIFIED

        def provider_hold(result="provider_migration_pending"):
            # The provider hold already explains a checkout problem. Add only a distinct ledger failure.
            if homecare_failure and homecare_failure != _HOMECARE_CHECKOUT_UNVERIFIED:
                with suppress(OSError, ValueError):
                    print(_recovery_explanation(homecare_failure))
            if result == "provider_checkout_hold":
                # Keep an existing marker but never create one: an apply that
                # died before quiesce left writers running, and no tool would
                # remove a new marker on a tree the updater also refuses.
                return _hold(result, 1)
            # The marker prevents new launches; it is not stop evidence.
            try:
                mcs_recovery_core._ensure_recovery_marker()
            except (OSError, ValueError):
                return _hold("provider_migration_hold_unverified", 1)
            return _hold(result, 1)

        if isinstance(applying, dict) and "provider_settings_migration_required" in applying:
            required = applying["provider_settings_migration_required"]
            # This independent helper cannot prove that the target updater
            # completed the first provider split. Only a verified pre-merge
            # HEAD or the existing rollback path may use legacy recovery.
            hold = required is not True
            if not hold and applying.get("rollback") is not True:
                target, prev = applying.get("sha"), applying.get("prev_sha")
                head = mcs_recovery_core._head()
                hold = (not isinstance(target, str) or not target
                        or not isinstance(prev, str) or not prev
                        or not head or head != prev or head == target)
            if hold:
                return provider_hold()
        if if_stale and _journal_fresh(state):
            return 0                        # newest locked journal is still fresh
        if isinstance(applying, dict) and "runtime_migration" in applying:
            # Only the target updater may change an interrupted source+venv migration.
            _report_alert("runtime_migration_pending", state,
                          "runtime_migration interrupted — recover with the target mcs_update",
                          "[MCS] 実行環境の移行中に更新が中断しました。復旧ツールは何も変更せず、"
                          "常駐処理の状態は未確認です。移行先の版の更新ツール"
                          "（mcs_update.py recover）で復旧してください")
            return 1
        provider_head = None
        if provider_state in ("split", "single"):
            provider_head = mcs_recovery_core._head()
            reason = _split_checkout_hold(applying, single=provider_state == "single", head=provider_head)
            if reason is not None:
                return provider_hold(reason)
        _clear_hold()
        schema_rollback = (isinstance(applying, dict) and applying.get("rollback")
                           and applying.get("schema_bump") is not False
                           and (applying.get("schema_bump") is not None or applying.get("backup_path")))
        if schema_rollback and not _rollback_not_started(state, applying):
            try:
                # This marker prevents new launches; it is not stop evidence.
                mcs_recovery_core._ensure_recovery_marker()
                if applying.get("restore_incomplete") is not True:
                    if not _unspent(state, applying.get("command_id")):
                        record = False
                        return _hold("update_completion_hold", 2, record=False)
                    applying["restore_incomplete"] = True
                    mcs_recovery_core._save_state(state)
                    if mcs_recovery_core._load_state() != state:
                        raise ValueError("restore_hold_unverified")
            except (OSError, ValueError, TypeError, RecursionError):
                mcs_recovery_core._report("restore_hold_unverified", "rollback hold could not be saved or verified")
                return 1
            backup = applying.get("backup_path")
            if not isinstance(backup, str) or not backup.strip():
                mcs_recovery_core._report("restore_backup_unverified", "schema rollback backup path is missing or invalid")
                return 1
        if not applying and not stages:
            if "standalone_restart" in state:
                success = (mcs_recovery_core._runtime_mode() == "standalone"
                           and mcs_recovery_core._awaiting_consent() is None
                           and mcs_recovery_core._unreconciled_restore() is None
                           and StandaloneRestart.resume(
                               state, mcs_recovery_core.MARKER_PATH, mcs_recovery_core._head(),
                               mcs_recovery_services._standalone_status, mcs_recovery_core._save_state,
                               locks=(upd_fd, run_fd), load=mcs_recovery_core._load_state))
                StandaloneRestart.report(state, success, mcs_recovery_core._report, mcs_recovery_core._last_report())
                return 0 if success else 1
            mcs_recovery_core._remove_marker()                # orphan — writer is dead
            return 0
        removed = mcs_recovery_core._clean_stale_git_locks()
        prev = (applying or {}).get("prev_sha")
        target = (applying or {}).get("sha")
        rollback_shaped = bool(applying and applying.get("rollback")
                               and applying.get("backup_path"))
        if not state.get("restore_consent") and rollback_shaped:
            marker = mcs_recovery_core._awaiting_consent()
            if marker is not None:
                # = mcs_update: a hold without its journal record
                # (entered by an older watchdog, or a crash between the
                # marker and _record_hold) — record it so every later
                # pass of either tool keeps the freeze
                state["restore_consent"] = {
                    "report_id": marker.get("report_id"),
                    "backup_path": applying["backup_path"],
                    "from_marker": True, "at": time.time()}
                mcs_recovery_core._save_state(state)
        prior_drainers = mcs_recovery_core._last_report().get("drainers_key")
        head = None                         # measured below
        tree_reset = False
        restarted = False

        def held():
            return bool(state.get("restore_consent")) \
                or mcs_recovery_core._awaiting_consent() is not None

        def drainers(dkey):
            # = mcs_update.recover_interrupted.drainers: bounce once per
            # journal + HEAD (or after this pass reset the tree); later
            # passes of the same condition only ensure they run
            nonlocal restarted
            bounce = not restarted and (tree_reset
                                        or prior_drainers != dkey)
            restarted = True
            return mcs_recovery_services._restart_drainers() if bounce \
                else mcs_recovery_services._restart_drainers(bounce=False)

        def homecare_hold():
            if "provider_settings_migration_required" in applying and applying.get("rollback") is not True:
                return provider_hold()
            detail = homecare_failure or _HOMECARE_CHECKOUT_UNVERIFIED
            with suppress(OSError, ValueError):
                print(_recovery_explanation(detail))
            if held():
                mcs_recovery_core._report("restore_consent_blocked", detail + " — hold kept, retried next pass")
            elif applying.get("restore_incomplete"):
                mcs_recovery_core._report("escalate", detail, alert_key=mcs_recovery_core._alert_key(state, detail))
            return 1

        def escalate(detail):
            # A failed merge abort can reach this point before confirm_homecare.
            if homecare_failure:
                return homecare_hold()
            # Canonical policy: mcs_update.recover_interrupted's
            # escalate — keep the two in sync. Inside a restore-consent
            # hold (journal record, or the awaiting_consent marker when
            # the record is missing; an invalid record holds too) the
            # DB may still be the newer schema: never restart drainers,
            # keep both markers, 'applying' and the receipt, and never
            # write notify_outbox (it is in the loss report's digest —
            # a write voids the pending consent). Report only; next pass retries
            # without claiming writers stopped.
            if held():
                mcs_recovery_core._report("restore_consent_blocked",
                        detail[:240] + " — hold kept, retried next pass")
                return 1
            if (applying or {}).get("restore_incomplete"):
                # A hold is not evidence that writers have stopped.
                # Keep the journal and marker without sending a notice.
                mcs_recovery_core._report("escalate", detail, alert_key=mcs_recovery_core._alert_key(state, detail))
                return 1
            cid = (applying or {}).get("command_id")
            if cid:
                state.setdefault("executed", {})[cid] = {
                    "result": "escalated", "detail": detail[:200],
                    "at": time.time()}
                mcs_recovery_core._save_state(state)
            dkey = mcs_recovery_core._drainers_key(state, head)
            # = mcs_update: report before the start (it may raise), then notify
            key = mcs_recovery_core._alert_key(state, detail)
            notify, notified_at = mcs_recovery_core._alert_due("escalate", key, time.time())
            fields = {"alert_key": key, "drainers_key": dkey}
            # a start failure must not leave a notified_at the notice never
            # earned: stamp it only after the start, right before the send
            mcs_recovery_core._report("escalate", detail, **fields,
                                      **({} if notify else {"notified_at": notified_at}))
            problems = drainers(dkey)
            if notify or problems:
                mcs_recovery_core._report("escalate", detail, notified_at=notified_at,
                                          **({"restart": problems} if problems else {}), **fields)
            if notify:
                mcs_recovery_services._notify(
                    "[MCS] 更新の中断復旧ができません"
                    f"（要手動対応）: {_recovery_explanation(detail)}"
                    + (" restart:" + ",".join(problems) if problems else ""))
            mcs_recovery_core._remove_marker()
            return 1

        def git_failed(what):
            return escalate("git unverifiable: " + what)

        def confirm_homecare(classified_head):
            nonlocal state, applying, homecare_failure
            try:
                current = _put_back_records(state, classified_head=classified_head)
            except (OSError, ValueError, TypeError) as error:
                homecare_failure = _homecare_failure(error)
                if provider_head is not None and provider_head != classified_head:
                    return provider_hold("provider_checkout_hold")
            else:
                if current is not None:
                    # Only a confirmed return or a confirmed older program resolves the failure.
                    state, applying = current, current["applying"]
                    homecare_failure = None
                    return None
                if provider_head is not None:
                    return provider_hold("provider_checkout_hold")
            return homecare_hold()

        if held() and not rollback_shaped:
            # A held schema-bump DB replace must reach _restore_db
            # again via the head==target rollback branch — any other
            # journal shape is corruption; fail closed rather than
            # 'finish' into a wedge that keeps every send denied.
            return escalate("restore_consent without a rollback "
                            "journal — refusing to classify")
        if (applying or {}).get("restore_incomplete") and not rollback_shaped:
            return escalate("restore_incomplete without a rollback "
                            "journal — refusing to classify")
        if os.path.exists(os.path.join(mcs_recovery_core.REPO, ".git", "MERGE_HEAD")):
            if (applying or {}).get("restore_incomplete"):
                return escalate("restore_incomplete with MERGE_HEAD — "
                                "refusing to classify")
            if held():
                # rollback's tree reset completed before the consent
                # hold — a MERGE_HEAD here is drift
                return escalate("restore_consent with MERGE_HEAD — "
                                "refusing to classify")
            if not prev:
                return escalate("MERGE_HEAD without known prev_sha")
            if mcs_recovery_core._runtime_mode() == "standalone" and not mcs_recovery_services._standalone_target_supported(prev):
                return escalate("standalone_runtime_missing_in_target")
            r = mcs_recovery_core._git(["merge", "--abort"])
            if (not r or r.returncode != 0) or mcs_recovery_core._head() != prev:
                return escalate("merge --abort failed or HEAD "
                                f"{mcs_recovery_core._head()[:12]} != prev {str(prev)[:12]}")
            blocked = confirm_homecare(prev)
            if blocked is not None:
                return blocked
            return _finish(state, "merge_aborted", removed)

        def complete(previous, operation):
            nonlocal record
            applied = previous.get("applied") or []
            entry = operation if operation is not None else (applied[-1] if applied else {})
            target, cid = entry.get("sha"), entry.get("command_id")
            if ("standalone_restart" in previous or previous.get("applying") != operation
                    or not _unspent(previous, cid)
                    or not isinstance(target, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", target)
                    or mcs_recovery_core._head() != target):
                record = False
                return _hold("update_completion_hold", 2, record=False)

            if (operation and not operation.get("rollback") and "install_options_base" in operation
                    and _provider_settings_state(operation=operation) != provider_state):
                record = False
                return _hold("update_completion_hold", 2, record=False)

            def publish(before, after):
                return StandaloneRestart.save_verified(
                    before, after, Path(mcs_recovery_core.DATA), (upd_fd, run_fd),
                    mcs_recovery_core._load_state, mcs_recovery_core._save_state)

            final = deepcopy(previous)
            result, rollback_tag = "applied", None
            if operation is not None:
                if operation.get("rollback"):
                    rollback_tag = ""  # Never fall back to an earlier apply.
                    if applied and applied[-1].get("sha") == operation.get("prev_sha"):
                        rollback_tag = applied[-1].get("tag") or "?"
                        _record_reverted(final, final["applied"], time.time())
                    result = "rolled_back"
                else:
                    final.setdefault("applied", []).append(operation)
                final["applying"] = None
                final.pop("restore_consent", None)
            if cid:
                claim = {"result": result, "at": time.time()}
                if operation is None:
                    claim["postcheck"] = "pending"  # only a completed child's postcheck can be verified later
                final.setdefault("executed", {})[cid] = claim
            _pending_restart(final, target, rollback_tag)
            if not publish(previous, final):
                record = False
                return _hold("update_completion_hold", 2, record=False)
            mcs_recovery_core._remove_marker()
            outcome = "resumed_done" if operation is None else "resumed"
            plugin = entry.get("plugin_changed")
            pending = "standalone_restart" in final
            code = _finish_restart(final, outcome, plugin, publish=publish) if pending else 0
            if code:
                if code == 2:
                    record = False
                    return code
                if code != 1 or operation is None:
                    return code
                if not publish(final, final):
                    record = False
                    return _hold("update_completion_hold", 2, record=False)
            else:
                detail = "completed bookkeeping after crash" if operation is None else "post-merge converged after crash"
                mcs_recovery_core._report(outcome, detail)
            text = ("[MCS] 中断された更新の後処理を完了しました" if operation is None else
                    "[MCS] 中断された更新の、プログラム切り替え後の処理を完了しました")
            mcs_recovery_services._notify(text)
            return code if pending else _finish_restart(final, outcome, plugin, publish=publish)

        if "done" in stages and not applying:
            return complete(state, None)
        if not applying:
            # pre-'applying' remnant: nothing was ever mutated
            return _finish(state, "interrupted_pre_merge", removed)

        head = mcs_recovery_core._head()
        blocked = confirm_homecare(head)
        if blocked is not None:
            return blocked
        if provider_head is not None and head != provider_head:
            return _hold("provider_checkout_hold", 1)
        if ("provider_settings_migration_required" in applying
                and applying.get("rollback") is not True
                and (not head or head != prev or head == target)):
            return provider_hold()
        if applying.get("restore_incomplete") and head != target:
            # A pre-reset rollback failure may leave HEAD at prev. It is
            # not an interrupted forward merge and must keep writers frozen.
            return escalate("restore_incomplete has not reached rollback "
                            "target — refusing to classify")
        if not head:
            return git_failed("rev-parse HEAD")
        restore_only = head == target and _failed_restore(state, applying)
        if head == target and not restore_only and not _unspent(state, applying.get("command_id")):
            record = False
            return _hold("update_completion_hold", 2, record=False)
        clean = mcs_recovery_core._clean()
        if restore_only and not clean:
            record = False
            return _hold("update_completion_hold", 2, record=False)
        if clean is None:
            return git_failed("status")
        if head == target:
            if not clean:
                foreign = mcs_recovery_core._local_changes_outside(prev, target)
                if foreign is None:
                    return git_failed("diff")
                if foreign:
                    return escalate("local changes outside update: "
                                    + ",".join(foreign)[:160])
                if mcs_recovery_core._runtime_mode() == "standalone" and not mcs_recovery_services._standalone_target_supported(target):
                    return escalate("standalone_runtime_missing_in_target")
                # only a reset that passed both gates counts: an escalated pass must
                # not make every later pass of the same condition bounce the drainers
                tree_reset = True
                r = mcs_recovery_core._git(["reset", "--hard", target])
                if r is None or r.returncode != 0:
                    return git_failed("reset --hard")
                clean = mcs_recovery_core._clean()
                if clean is None:
                    return git_failed("status")
                if not clean:
                    return escalate("target tree could not be cleaned")
            if rollback_shaped and not schema_rollback and not _restore_entered(state):
                # = mcs_update: a rollback without a schema change never restores
                # its (possibly pruned) backup; drop a hold set for that restore.
                if applying.pop("restore_incomplete", None):
                    try:
                        mcs_recovery_core._save_state(state)
                    except (OSError, ValueError, TypeError, RecursionError):
                        mcs_recovery_core._report("restore_hold_unverified",
                                "rollback hold could not be saved or verified")
                        return 1
            elif rollback_shaped:
                # Older rollback journals did not record the restore hold.
                # Seal it under both locks before touching the database so
                # every failure and a process interruption remains held.
                if applying.get("restore_incomplete") is not True:
                    applying["restore_incomplete"] = True
                    try:
                        mcs_recovery_core._save_state(state)
                        if mcs_recovery_core._load_state() != state:
                            raise ValueError("restore_hold_unverified")
                    except (OSError, ValueError, TypeError, RecursionError):
                        mcs_recovery_core._report("restore_hold_unverified",
                                "rollback restore hold could not be saved or verified")
                        return 1
                identity_keys = ("sha", "prev_sha", "backup_path", "rollback", "command_id",
                                 "schema_bump", "tag", "manifest_snapshot", "runtime_migration",
                                 "target_kind", "release_ref")

                def restore_identity(record):
                    # Preserve missing/null and JSON types as well as values.
                    return json.dumps([[key in record, record.get(key)] for key in identity_keys],
                                      sort_keys=True, allow_nan=False, separators=(",", ":"))

                try:
                    identity = restore_identity(applying)
                except (TypeError, ValueError, RecursionError):
                    mcs_recovery_core._report("restore_journal_unverified", "rollback identity is unverified")
                    return 1

                def fresh_restore_state():
                    current = mcs_recovery_core._load_state()
                    record = current.get("applying")
                    if (current.get("_corrupt") or not isinstance(record, dict)
                            or record.get("restore_incomplete") is not True
                            or restore_identity(record) != identity):
                        raise ValueError("restore_journal_changed")
                    return current, record

                def record_restore_hold(report):
                    nonlocal state, applying
                    state, applying = fresh_restore_state()
                    mcs_recovery_database._record_hold(state, report, applying["backup_path"])

                try:
                    err = mcs_recovery_database._restore_db(applying["backup_path"],
                                      on_hold=record_restore_hold)
                except Exception as error:
                    mcs_recovery_core._report("restore_incomplete",
                            "rollback database restore failed: " + type(error).__name__)
                    return 1
                try:
                    # Staging and reconciliation can update the journal.
                    # Never overwrite their changes with the pre-restore copy.
                    state, applying = fresh_restore_state()
                except (OSError, ValueError, TypeError, RecursionError):
                    mcs_recovery_core._report("restore_journal_unverified", "rollback journal changed during restore")
                    return 1
                if "restore_staging" in applying:
                    mcs_recovery_core._report("restore_journal_unverified", "rollback restore staging remains unverified")
                    return 1
                if err is not None and (not isinstance(err, str) or not err):
                    mcs_recovery_core._report("restore_incomplete", "rollback database restore result unverified")
                    return 1
                if err and err.startswith("restore_consent_pending:"):
                    # held, not escalated: drainers stay stopped, both
                    # markers stay up, 'applying' stays — each watchdog
                    # pass re-checks the consent receipt until a bound
                    # approval arrives.
                    mcs_recovery_core._report("restore_consent_pending", err + " — " + _recovery_explanation(err))
                    return 0
                if err == "restore_reconcile_pending":
                    mcs_recovery_core._report("restore_reconcile_pending", "restored DB awaits compatible notification reconciliation")
                    return 1
                if err:
                    return escalate("rollback db restore: " + err)
                if restore_only:
                    mcs_recovery_core._report("restore_consent_blocked", "database verified but the failed update needs review")
                    return 2
                # A verified compatible restored runner takes over notification
                # reconciliation; restore_pending continues to deny delivery.
                held_before = state.pop("restore_consent", None) is not None
                if applying.pop("restore_incomplete", None) or held_before:
                    mcs_recovery_core._save_state(state)
            attempt = (state.get("attempts") or {}).get(applying.get("tag"))
            if (not applying.get("rollback") and isinstance(attempt, dict)
                    and attempt.get("result") == "failed"
                    and type(attempt.get("at")) in (int, float)
                    and attempt["at"] >= (applying.get("at") or 0)):
                # This apply already failed (its own postcheck included) and its
                # rollback did not finish; this helper has no postcheck to
                # promote it with, so it never records it applied.
                return escalate("apply failed after merge — rollback incomplete")
            if not applying.get("rollback") and applying.get("reinstall") \
                    and not applying.get("reinstall_done"):
                # install.sh is never re-run unattended; the operator
                # finishes it and acknowledges (mcs_update reinstall-done)
                return escalate("reinstall_incomplete")
            if applying.get("rollback") and not _notices_cancelled():
                return 1
            problems = mcs_recovery_services._reconcile_membership(
                applying.get("manifest_snapshot")
                or state.get("manifest_snapshot"))
            problems += drainers(mcs_recovery_core._drainers_key(state, head))
            if problems:
                return escalate("resume incomplete: "
                                + ",".join(problems))
            return complete(state, applying)
        if prev and head == prev:
            if held():
                # a held restore resolves ONLY through the head==target
                # rollback branch; landing here means the journal
                # drifted — escalate, never 'finish' into a wedge
                return escalate("restore_consent hold lost its "
                                "rollback target — refusing to classify")
            if not clean:
                # crash mid-merge checkout without MERGE_HEAD — the
                # mixed-tree case stage-gating could never reach
                foreign = mcs_recovery_core._local_changes_outside(target, prev)
                if foreign is None:
                    return git_failed("diff")
                if foreign:
                    return escalate("local changes outside update: "
                                    + ",".join(foreign)[:160])
                if mcs_recovery_core._runtime_mode() == "standalone" and not mcs_recovery_services._standalone_target_supported(prev):
                    return escalate("standalone_runtime_missing_in_target")
                mcs_recovery_core._git_out(["reset", "--hard", prev])
                if mcs_recovery_core._head() != prev or mcs_recovery_core._clean() is not True:
                    return escalate("prev tree could not be cleaned")
                result = "mixed_tree_reset"
            else:
                result = "interrupted_pre_merge"
            if not applying.get("rollback") and "post_merge" in stages:
                # = mcs_update: the new code ran and its failed rollback may have
                # reset the tree without re-rendering services; redo them here.
                if not _notices_cancelled():
                    return 1
                problems = mcs_recovery_services._reconcile_membership(
                    applying.get("manifest_snapshot") or state.get("manifest_snapshot"))
                if problems:
                    return escalate("resume incomplete: " + ",".join(problems))
                result = "post_merge_reverted"
            return _finish(state, result, removed)
        return escalate("unclassifiable repo state — no destructive "
                        f"action taken (HEAD={head[:12]})")
    finally:
        if record:                              # not while a fresh journal is left alone
            mcs_recovery_services._start_care_board()   # whatever this pass decided, people can use their records
        if editor_fd is not None:
            os.close(editor_fd)
        os.close(run_fd)
        os.close(upd_fd)


def _finish(state, result, removed):
    mcs_recovery_core._check_recovery_root()
    # Keep the interrupted journal until its stopped workers are verified live.
    mcs_recovery_core._remove_marker()
    applying = state.get("applying") or {}
    dkey = mcs_recovery_core._drainers_key(state, mcs_recovery_core._head())
    if mcs_recovery_core._last_report().get("drainers_key") == dkey:
        problems = mcs_recovery_services._restart_drainers(bounce=False)
    else:
        problems = mcs_recovery_services._restart_drainers()
    if problems:
        mcs_recovery_core._report("recovery_incomplete", "restart:" + ",".join(problems),
                drainers_key=dkey)
        return 1
    cid = applying.get("command_id")
    if cid:
        # consume the receipt — otherwise the next check re-applies the
        # tag and loops crash→recover→apply forever
        state.setdefault("executed", {})[cid] = {
            "result": "interrupted_recovered", "at": time.time()}
    if applying.get("tag"):
        attempts = state.setdefault("attempts", {})
        earlier = attempts.get(applying["tag"]) or {}
        # = update_reservation.returned_at: a version left by a rollback stays known as one
        returned = earlier.get("at") if earlier.get("result") == "rolled_back" else earlier.get("returned_at")
        attempts[applying["tag"]] = {"result": result, "at": time.time(),
                                     **({"returned_at": returned} if returned is not None else {})}
    state["applying"] = None
    state["stages"] = []
    state.pop("restore_consent", None)
    mcs_recovery_core._save_state(state)
    mcs_recovery_core._report(result, "removed locks: " + ",".join(removed))
    explanation = {
        "merge_aborted": "中断されたプログラムの統合を取り消し、更新前の状態に戻しました。",
        "mixed_tree_reset": "更新前後のファイルが混在していたため、更新前の状態に戻しました。",
        "interrupted_pre_merge": "プログラムの切り替え前に中断した更新を終了しました。",
        "post_merge_reverted": "更新前の版への巻戻しが途中で止まっていたため、更新前の版で常駐処理の設定を整え直しました。",
    }.get(result, "中断された更新の復旧を完了しました。")
    mcs_recovery_services._notify("[MCS] " + explanation)
    # = mcs_update._finish_recovery: the tree is back on prev, so the
    # adapter needs no refresh; only the standalone host is re-requested
    return mcs_recovery_services._restart_services(result, mcs_recovery_core._runtime_mode() == "standalone", lineworks=False)


def interactive_recovery():
    """中断した更新の状態を示し、確認後に既存の復旧処理を実行する。"""
    if not sys.stdin.isatty():
        print("対話形式の復旧はターミナルで mcs recover を実行してください。")
        return 2
    print("MCS 復旧のご案内 — 中断した更新の状態を確認します。")
    print("手順 1/3: 状態を確認しています（この確認では変更しません）。")
    if _completion_pending():
        return _hold("update_completion_hold", 2, record=False)
    if _settings_migration_pending():
        print('導入設定の移行結果を確認できません。保留記録と設定を保持し、担当者に確認してください。')
        return 2
    state = mcs_recovery_core._load_state()
    if state.get("_corrupt"):
        print("更新記録を読み取れません。変更せず停止しました。担当者に確認を依頼してください。")
        return 2
    if mcs_recovery_core._unreconciled_restore() is not None and not mcs_recovery_database._restored_writer_compatible():
        print(_recovery_explanation("restore_reconcile_pending"))
        return 1
    held = bool(state.get("restore_consent") or mcs_recovery_core._awaiting_consent())
    if held:
        print("データを戻す前の確認で保留した記録があります。通知の対象・失われる可能性のあるデータを担当者と確認してください。")
        print("未承認の場合は、理由と承認記録を残す既存の承認手順を使ってください。以下の実行選択は復元の承認ではありません。既存の承認記録を再確認し、承認条件を満たす場合だけ復旧を進めます。")
    pending = (held or state.get("applying") or state.get("stages") or "standalone_restart" in state
               or os.path.exists(mcs_recovery_core.MARKER_PATH))
    if not pending:
        print("中断した更新は見つかりませんでした。復旧処理は不要です。")
        print("通知などに問題がある場合は mcs doctor で確認してください。")
        return 0
    print("中断または進行中の更新記録があります。実行中の更新には割り込みません。")
    print("手順 2/3: 復旧すると収集・通知の再起動や、更新前の版への戻しが行われる場合があります。")
    while True:
        print("  1. 今回は終了する・担当者に相談する（わからない場合の推奨）")
        print("  2. 上記を確認して、中断した更新の復旧を試す")
        print("  0. 中止する")
        try:
            answer = input("番号を入力して Enter（省略時 1）: ").strip() or "1"
        except (EOFError, KeyboardInterrupt):
            print("\n中止しました。復旧処理は開始していません。")
            return 0
        if answer in ("0", "1"):
            print("復旧処理は開始していません。再開するときは mcs recover を実行してください。")
            return 0
        if answer == "2":
            break
        print("0・1・2 のいずれかを入力してください。")
    print("手順 3/3: 復旧を試しています。完了までこの画面を閉じずにお待ちください。")
    try:
        result = recover()
    except (KeyboardInterrupt, OSError):
        print("\n復旧処理を完了できませんでした。途中まで変更された可能性があります。mcs recover で状態を再確認し、担当者に確認を依頼してください。")
        return 1
    state = mcs_recovery_core._load_state()
    if mcs_recovery_core._unreconciled_restore() is not None and not mcs_recovery_database._restored_writer_compatible():
        print(_recovery_explanation("restore_reconcile_pending"))
        return 1
    if state.get("restore_consent"):
        print(_recovery_explanation("restore_consent_pending:"))
        return 1
    if mcs_recovery_core._awaiting_consent():
        print("データを戻す前の確認で保留しています。未承認なら既存の承認手順を使ってください。承認済みなら自動監視の再確認を待ち、進まなければ担当者に確認を依頼してください。")
        return 1
    if result or state.get("_corrupt"):
        print("復旧は完了していません。繰り返し実行せず、担当者に確認を依頼してください。")
        return result or 1
    if (state.get("applying") or state.get("stages") or "standalone_restart" in state
            or os.path.exists(mcs_recovery_core.MARKER_PATH)):
        print("まだ更新記録が残っています。他の処理が動作中の可能性があります。少し待って再確認してください。")
        return 1
    print("中断した更新の処理が終了しました。mcs doctor と通知先の応答で動作を確認してください。")
    return 0


def main():
    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        print(__doc__)
        return 0
    if any(arg not in ("--status", "--if-stale", "--interactive") for arg in args):
        print("指定されたオプションは使えません。--help で使い方を確認してください。復旧は実行していません。",
              file=sys.stderr)
        return 2
    if "--interactive" in args:
        if len(args) != 1:
            print("--interactive は単独で指定してください。復旧は実行していません。", file=sys.stderr)
            return 2
        return interactive_recovery()
    if "--status" in args:
        state = mcs_recovery_core._load_state()
        print(json.dumps({"state": state, "head": mcs_recovery_core._head(),
                          **({"update_completion_pending": True} if _completion_pending() else {}),
                          "clean": mcs_recovery_core._clean(), "settings_migration_pending": _settings_migration_pending()},
                         ensure_ascii=False, indent=2, default=str))
        return 0
    return recover(if_stale="--if-stale" in sys.argv)


if __name__ == "__main__":
    sys.exit(main())
