"""Own updater paths, lifetime guards, frozen recovery callbacks and low-level receipts."""
from __future__ import annotations
from contextvars import ContextVar
from functools import wraps
import math
import hashlib
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager, suppress
import service_management  # noqa: E402
import update_developers  # noqa: E402
import install_options_contract  # noqa: E402
import settings_migration_receipt  # noqa: E402
import update_journal as journal_store  # noqa: E402
import update_policy  # noqa: E402
import owned_process  # noqa: E402
import run_log_install  # noqa: E402
import ledger  # noqa: E402
from notify_outbox_contract import update_notice_key  # noqa: E402
import notify_spool  # noqa: E402
import restore_evidence  # noqa: E402
import notify_flush  # noqa: E402,F401 - restore text quarantine
import notify_digest  # noqa: E402,F401 - restored digest card reissue
import notify_urgent  # noqa: E402,F401 - restored alert settlement
import alert_view  # noqa: E402,F401 - restored alert card reissue
import extraction_progress  # noqa: E402,F401 - restored card presentation
import present_discord  # noqa: E402,F401 - restored card presentation
import present_slack  # noqa: E402,F401 - restored card presentation
import present_lineworks  # noqa: E402,F401 - restored card presentation
import local_llm  # noqa: E402,F401 - postcheck model/admission diagnostics
import llm_admission  # noqa: E402,F401 - postcheck admission diagnostics
import mcs_restore  # noqa: E402,F401 - existing backup-adoption marker gate
import cloud_inference  # noqa: E402,F401 - rollback cloud-contract validation
from mcs_util import HOME, REPO
from writer_lock import RUN_LOCK_POLL_S, UPDATE_MARKER_NAME, acquire_run_lock
from safe_io import atomic_write  # noqa: E402
from safe_io import fsync_dir, fdopen_owned, read_regular_nofollow  # noqa: E402


try:
    from release_apply_owner import _legacy_scope as _release_legacy_scope  # noqa: E402
except ImportError:
    _release_legacy_scope = None  # Preserve diagnostic startup; never reload from a switched tree.


def _load_gateway_restart(*, with_standalone=False, with_watchdog=False):
    """Capture the independent restart helper before apply/rollback changes
    the tree. An older launcher's copy lacks the helper's support files, so
    the installed checkout's helper is the fallback. A missing/broken helper
    must not disable the whole updater: restart_gateway then reports that
    the restart could not be requested."""
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    for root in dict.fromkeys(os.path.realpath(path) for path in (here, REPO)):
        try:
            entry = os.path.join(root, "deployment", "recovery", "mcs_recover.py")
            helpers = runpy.run_path(entry)
            gateway = helpers["request_gateway_restart"]
            if with_watchdog:
                watchdog = (read_regular_nofollow(entry, 1048576, ValueError), helpers.get("_verified_support"))
                return gateway, helpers.get("StandaloneRestart"), watchdog
            return (gateway, helpers.get("StandaloneRestart")) if with_standalone else gateway
        except Exception:  # noqa: BLE001 — any load failure is the same "unavailable"
            continue
    if with_watchdog:
        return None, None, None
    return (None, None) if with_standalone else None


_request_gateway_restart, _standalone_restart, _watchdog = _load_gateway_restart(with_watchdog=True)


def _completion_watchdog_ready():
    """Only an installed watcher must understand the new hold. Never run installed code."""
    paths = _service_paths()
    entry = os.path.join(paths.recovery_dir, "mcs_recover.py")
    try:
        try:
            os.lstat(entry)
        except FileNotFoundError:
            # A missing executable is optional only without a deployed job.
            try:
                os.lstat(os.path.join(paths.agents_dir, "org.mcs.recovery.plist"))
            except FileNotFoundError:
                return True
            return False
        if not _watchdog or not service_management.service_runtime_gate.recovery_owned(paths=paths, tool_only=True):
            return False
        expected, verify = _watchdog
        if not verify or read_regular_nofollow(entry, 1048576, ValueError) != expected:
            return False
        _, folder, _, _ = verify(paths.recovery_dir)
        info = os.lstat(folder)
        return stat.S_ISDIR(info.st_mode) and info.st_uid == paths.uid and not info.st_mode & 0o022
    except (ValueError, OSError, TypeError):
        return False


try:
    _RUN_LOG_SOURCE = run_log_install.source_snapshot(REPO)
    _RUN_LOG_SOURCE_ERROR = False
except (OSError, run_log_install.LogInstallError):
    _RUN_LOG_SOURCE = None
    _RUN_LOG_SOURCE_ERROR = True


DATA = os.path.join(HOME, "data")


LEDGER = os.path.join(DATA, "ledger.db")


STATE_PATH = os.path.join(DATA, "update_state.json")


UPDATE_LOCK = os.path.join(DATA, "update.lock")


RUN_LOCK = os.path.join(DATA, "run.lock")


MARKER_PATH = os.path.join(DATA, UPDATE_MARKER_NAME)


MANIFEST_PATH = os.path.join(DATA, "service_manifest.json")


REPORT_PATH = os.path.join(DATA, "recovery_report.json")


RESTORE_REPORT_PATH = os.path.join(DATA, "restore_report.json")


BACKUP_DIR = os.path.join(DATA, "backups")


SCRIPTS_DIR = os.path.expanduser("~/.hermes/scripts")


AGENTS_DIR = os.path.expanduser("~/Library/LaunchAgents")


INSTALL_ARGS = install_options_contract.OPTIONS


T_INSTALL = 3600


PROTECTED = ("data/", "config.json", ".env", "chrome-profile/", "venv/", "ocr-venv/", "models/")


_STRAY_RE = (r"^([^[:space:]]*/)?[Pp]ython[0-9.]* "
             r"([^[:space:]]*/)?(extract_llm|semantic_drain)"
             r"[.]py([[:space:]]|$)")


T_FETCH = 120


T_MERGE = 60


T_POST_MERGE = 600        # services + restart + postcheck can be slow


T_LAUNCHCTL = 10


RESTART_BUDGET_S = 120


STALE_S = 1800            # no stage progress for this long => stale apply


ESCALATE_REALERT_S = 6 * 3600


GIT_LOCK_MIN_AGE_S = 600  # younger .git/*.lock may belong to a live op


RUN_LOCK_TRIES = 40       # 30s x 40 = 20min > RUN_DEADLINE_S (S21)


RUN_LOCK_INTERVAL = 30


_UPDATE_PM_ENV = "_MCS_UPDATE_PM"   # post-merge child handshake token


RUNTIME_MIN = (3, 14)


RUN_LOCK_FD_ENV = "MCS_UPDATE_RUN_LOCK_FD"


UPDATE_LOCK_FD_ENV = "MCS_UPDATE_LOCK_FD"


_POST_MERGE_UPDATE_FD = ContextVar('mcs_post_merge_update_fd', default=None)
_POST_MERGE_LLM_FD = ContextVar('mcs_post_merge_llm_fd', default=None)      # llm_operation.hold_for_update()


RUNTIME_BACKUP_ENV = "MCS_UPDATE_RUNTIME_BACKUP"


REINSTALL_ENV = "MCS_UPDATE_REINSTALL"


MIGRATION_INSTALL_ARGS = ("--no-llm", "--no-plugin")


KEEP_CHECKOUT_ENV = "MCS_UPDATE_KEEP_HERMES_CHECKOUT"


HERMES_PIN = "2c08ca7ade8f867d07e4bff6581be54405b0c9d0"


HERMES_PREVIOUS_PINS = frozenset({"b7758d8555931846f4b8f798d4ea9715f65077ca",
                                  "f36c1da0016ce14c9c531cb9514ab4b0b667240d",
                                  "6f35b1ed84536f7e7fd2f605f7779dd051cce05f",
                                  "fd50a275e2616118c48fe07e7e1c878782b15ccd",
                                  "1e8fbfe6b41399a46e232f6cde5618cfdfa2729a",
                                  "16390dc80d248b7b49554c0cde52caf22e1fc3d8"})


_TRANSIENT_BAIL = {
    "run_lock_timeout": "実行ロックを取得できないため",
    update_developers.UNVERIFIED: "承認した人の開発者登録を確認できないため",
    "update_disabled": "設定で更新を止めているため",
}
# A failed tag lookup or destination check has not disproved the tag (IA-116).
# Match the destination refusal specifically, never a general fetch failure.
_NETWORK_BAIL = frozenset({"git_timeout", "git_spawn_failed", "git_failed: ls-remote",
                           "git_failed: fetch (origin_unverified)"})
_PRE_CHANGE_STAGES = frozenset({"local_checks", "candidate_verify", "remote_verify", "fetch"})


class UpdateError(Exception):
    """Gate/stage failure with a stable reason token for the journal."""


class ProviderRollbackUnverified(UpdateError):
    """Keep quiesced workers stopped until provider rollback evidence is verified."""

    def __init__(self, reason, *, changing=False):
        super().__init__(reason)
        self.changing = changing


class RestoreConsentPending(UpdateError):
    """The schema-bump DB replace is durably held: no ops.restore_approve
    receipt matches the current loss report. Writers/senders stay frozen
    and the next check/watchdog pass re-evaluates — this is a hold, not
    a failure, so callers must NOT consume the receipt or restart
    drainers."""

    def __init__(self, report: dict, *, unverified=False):
        super().__init__("restore_consent_pending:" + report["report_id"])
        self.report = report
        self.unverified = unverified


def journal(state: dict, stage: str) -> None:
    state["stages"].append({"stage": stage, "at": time.time()})
    journal_store.save_state(STATE_PATH, state)


def _release_legacy_blocked(state):
    """Read the fixed release namespace under update.lock; config cannot erase its fence."""
    if journal_store.has_release_ref(state):
        return True
    try:
        if _release_legacy_scope is None:
            return True
        with _release_legacy_scope(HOME) as current:
            held = _RELEASE_GATE_FD.get()
            if held is not None:
                before, after = os.fstat(held), os.fstat(current)
                if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                    return True
        return False
    except (OSError, ValueError, TypeError, ImportError):
        return True


def _completion_hold():
    if settings_migration_receipt.completion_pending(DATA):
        print('更新の後処理を確認できません。記録を削除せず、mcs update status で状態を確認し、管理者に連絡してください。')
        return True
    return False


def _release_legacy_hold(state):
    if _completion_hold():
        return True
    if settings_migration_receipt.pending(DATA):
        print('導入設定の移行結果を確認できません。保留記録と設定を保持し、担当者に確認してください。')
        return True
    if _release_legacy_blocked(state):
        print('release更新の制御状態を確認する必要があります。通常の更新・復旧は停止しました。状態ファイルを削除せず、release statusで確認してください。')
        return True
    return False


_RELEASE_GATE_FD = ContextVar('mcs_update_release_gate_fd', default=None)


def _call_legacy(function, *args, **kwargs):
    # Only entry/cleanup failures are converted to hold; preserve the old body's exception contract.
    if settings_migration_receipt.pending(DATA):
        print('導入設定の移行結果を確認できません。保留記録と設定を保持し、担当者に確認してください。')
        return 2
    with ExitStack() as stack:
        try:
            if _release_legacy_scope is None:
                raise ImportError('release gate unavailable at startup')
            fd = stack.enter_context(_release_legacy_scope(HOME))
            stack.enter_context(owned_process.lifetime_fds((fd,)))
        except (OSError, ValueError, ImportError):
            print('release制御の確認中または状態が不明なため、通常の更新・復旧を停止しました。')
            return 2
        token = _RELEASE_GATE_FD.set(fd)
        try:
            return function(*args, **kwargs)
        finally:
            _RELEASE_GATE_FD.reset(token)


def _bounded_timeout(timeout, deadline):
    if deadline is None:
        return timeout
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise UpdateError('release_prequiesce_timeout')
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise UpdateError('release_prequiesce_timeout')
    return remaining if timeout is None else min(timeout, remaining)


def _release_git_environment():
    env = {'PATH': '/usr/bin:/bin', 'HOME': os.path.expanduser('~'), 'LC_ALL': 'C',
        'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_SYSTEM': '/dev/null', 'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_TERMINAL_PROMPT': '0', 'GIT_ATTR_NOSYSTEM': '1', 'GIT_NO_REPLACE_OBJECTS': '1',
        'GIT_NO_LAZY_FETCH': '1', 'GIT_OPTIONAL_LOCKS': '0', 'GIT_CONFIG_COUNT': '5'}
    for i, (key, value) in enumerate((('core.fsmonitor', 'false'), ('core.hooksPath', '/dev/null'),
                                     ('credential.helper', ''), ('protocol.allow', 'never'), ('core.attributesFile', '/dev/null'))):
        env[f'GIT_CONFIG_KEY_{i}'], env[f'GIT_CONFIG_VALUE_{i}'] = key, value
    return env


def _run_with_lifetime(argv, *, deadline=None, **kwargs):
    with owned_process._inherited_fds(kwargs.pop('pass_fds', ())) as inherited:
        if inherited:
            kwargs['pass_fds'] = tuple(inherited.values())
        if deadline is not None:
            kwargs['timeout'] = _bounded_timeout(kwargs.get('timeout'), deadline)
        result = subprocess.run(argv, **kwargs)
        if deadline is not None:
            _bounded_timeout(None, deadline)
        return result


def _legacy_entry(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        if _completion_hold():
            return 2
        return _call_legacy(function, *args, **kwargs)
    return guarded


def acquire_update_lock() -> int | None:
    """Non-blocking flock on data/update.lock; fd or None."""
    return acquire_run_lock(UPDATE_LOCK)


def _acquire_run_lock_wait(tries: int = RUN_LOCK_TRIES) -> int | None:
    if not range(tries):
        return None
    deadline = time.monotonic() + (tries - 1) * RUN_LOCK_INTERVAL
    while True:
        fd = acquire_run_lock(RUN_LOCK)
        if fd is not None:
            return fd
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(RUN_LOCK_POLL_S, remaining))
        if time.monotonic() > deadline:
            return None


_RELEASE_GIT_SCOPE = ContextVar('mcs_release_git_scope', default=False)


def _record_executed(state: dict, command_id: str, result: str,
                     detail: str | None = None) -> None:
    """Record a consumed operator command once, in the journal's fixed shape."""
    entry = {"result": result}
    if detail is not None:
        entry["detail"] = detail[:200]
    entry["at"] = time.time()
    state.setdefault("executed", {})[command_id] = entry


def _restore_hold_active() -> bool:
    """A writer-hold marker, a pending restore consent or an incomplete restore."""
    return _restore_writer_hold_marker() is not None


def _service_paths():
    return service_management.default_paths(root=HOME, checkout=REPO,
        hermes_scripts_dir=SCRIPTS_DIR, agents_dir=AGENTS_DIR, manifest_path=MANIFEST_PATH)


_SPLIT_SOURCE_ROOTS = ("mcs", "mcs_standalone", "adapters", "hermes_plugin",
                       "lineworks_adapter", "deployment", "scripts", "install.sh", "pyproject.toml")


_PROVIDER_PRIOR_SOURCE_WITNESSES = frozenset({
    # Reviewed B efd6df5a and C 567de1e3 runtime source trees.
    "2616bf572075f76f5953c71f8a750a67985fe893a21f3be091954c6f59f97cf7",
    "705b87543410be322a4ca1ce0ec0dfa22190a78febc125fc252198147527a232",
    # Reviewed v1.2.x release runtime source trees. Both already carry the
    # split-settings reader whose legacy layout the target migration consumes.
    "aef789c0e66537cf304ea4f2a0a03853472173d643505dbf98915fe659f6e474",  # v1.2.0
    "6e9dd5042141f9000defed104e52089a2694eae68f2271ee58a59fd0a2cfbfe8",  # v1.2.1
})


_PROVIDER_ROLLBACK_SOURCE_WITNESSES = frozenset({
    # ef091422: c9478a63 changes only extractor startup, not settings or storage.
    "d1c890c28b38d2c438251529b8f4be25f0301b7e5d13d5fc10cc69cbfd0436f9",
    # v1.1.0 2b3ecd02: identical split-settings reader/validator and provider models.
    "f24fcf80fb80afad4ad302fef3b76869c3238ec8143b535ee459e4276a601099",
    # v1.3.3 release runtime source tree. The rollback verifier still requires
    # the settings reader files to match exactly before accepting a witness.
    "df1655bfc3f00be0da30a5ca8b3125efa16935c4bebd1379fb0d54d54320c028",  # v1.3.3
    # Reviewed v1.5.3 pre-release deployment dc5a59bd4. Rollback only,
    # subject to exact identity of all six provider settings readers.
    "4acce57db77eb1135b3861c73a3173c0bf6abfd284c560f0b5e01acbfc2d67bc",
})


_PROVIDER_SETTINGS_ONLY = object()


def _write_marker() -> None:
    fd = os.open(MARKER_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                 | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with fdopen_owned(fd, "w") as f:
        f.write(str(time.time()))
        f.flush()
        os.fsync(f.fileno())
    fsync_dir(DATA, require_dir=False)


def _ensure_recovery_marker() -> tuple[int, int]:
    """Keep or create the launcher hold; it does not prove writers stopped."""
    directory, name = os.path.split(MARKER_PATH)
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        flags = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags, 0o600, dir_fd=dfd)
        except FileExistsError:
            fd = os.open(name, os.O_RDONLY | flags, dir_fd=dfd)
            try:
                opened = os.fstat(fd)
                current = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                if (not stat.S_ISREG(opened.st_mode)
                        or opened.st_uid != os.getuid() or opened.st_nlink != 1
                        or stat.S_IMODE(opened.st_mode) != 0o600
                        or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
                    raise OSError("update_marker_unverifiable")
            finally:
                os.close(fd)
            return (opened.st_dev, opened.st_ino)
        with fdopen_owned(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(str(time.time()))
            f.flush()
            os.fsync(f.fileno())
            opened = os.fstat(f.fileno())
        os.fsync(dfd)
        current = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        if (not stat.S_ISREG(current.st_mode) or current.st_uid != os.getuid()
                or current.st_nlink != 1 or stat.S_IMODE(current.st_mode) != 0o600
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
            raise OSError("update_marker_unverifiable")
        return (opened.st_dev, opened.st_ino)
    finally:
        os.close(dfd)


@contextmanager
def _pin_recovery_marker(expected: tuple[int, int]):
    """Keep the checked marker and its directory open across a stop attempt."""
    directory, name = os.path.split(MARKER_PATH)
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    fd = None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)

        def check():
            marker = os.fstat(fd)
            path = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            parent = os.fstat(dfd)
            parent_path = os.stat(directory, follow_symlinks=False)
            if (not stat.S_ISREG(marker.st_mode) or marker.st_uid != os.getuid()
                    or marker.st_nlink != 1 or stat.S_IMODE(marker.st_mode) != 0o600
                    or (marker.st_dev, marker.st_ino) != expected
                    or (path.st_dev, path.st_ino) != expected
                    or not stat.S_ISDIR(parent_path.st_mode)
                    or (parent.st_dev, parent.st_ino) != (parent_path.st_dev, parent_path.st_ino)):
                raise OSError("update_marker_unverifiable")

        check()
        yield
        check()
    finally:
        if fd is not None:
            os.close(fd)
        os.close(dfd)


def _awaiting_consent_marker() -> dict | None:
    """Use the restore gate captured by the finite startup preload before rollback."""
    return notify_spool.restore_awaiting_consent(DATA)


def _restore_writer_hold_marker() -> dict | None:
    """Keep updater-owned unfinished restores frozen without revoking adoption."""
    return notify_spool.restore_writer_hold(DATA)


def _needs_recovery(state):
    return bool(state.get("applying") or state.get("stages") or "standalone_restart" in state)


def _rollback_unconfirmed(*, failed=False, problems=(), board_down="") -> int:
    """Leave the journal for recovery, without issuing a success or failure notice."""
    with suppress(OSError, ValueError):
        print("巻戻しの開始記録や復元の保留状態を確認できないため、結果を確定していません。"
              + ("巻戻し中にエラーが発生しました。" if failed else "")
              + ("収集の再開を確認できません。" if problems else "")
              + ("まちそいを起動できませんでした。" if board_down else "")
              + "記録を削除せず、再実行の前に管理者に確認してください。")
    return 1


def _hold_after_interrupt(interrupt: BaseException) -> None:
    """An interrupt (KeyboardInterrupt, SystemExit) left a non-terminal journal: restore the
    update marker while the caller still holds run.lock, which run_check re-reads under that
    lock. A failed restore (or a second interrupt) is noted on the original interrupt, which
    the caller re-raises; SIGTERM, SIGHUP/terminal closure, SIGKILL and power loss are not covered."""
    try:
        # The terminal save may have landed before the caller set its in-memory flag.
        # Do not re-freeze a committed update with only the host restart outstanding.
        if _standalone_restart is not None:
            with suppress(OSError, ValueError, TypeError, RecursionError):
                if (_standalone_restart.committed(journal_store.load_state(STATE_PATH))
                        and _restore_writer_hold_marker() is None):
                    return
        _ensure_recovery_marker()
    except BaseException as error:
        interrupt.add_note("update_marker_restore_failed:" + type(error).__name__)


def _remove_marker() -> None:
    with suppress(OSError):
        os.unlink(MARKER_PATH)


# A notice_id names one notification intent: a replay after an unacknowledged
# (possibly committed) enqueue reuses the event instead of adding another.
_NOTICE_SEEN_SQL = ("SELECT 1 FROM notify_outbox WHERE kind='update_notice' "
                    "AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.notice_id')=? END LIMIT 1")
# During an upgrade this child intentionally runs the pre-upgrade live tree,
# so the newer idempotent entry point can be absent there.
_NOTICE_CHILD = (
    "import sys, json; sys.path.insert(0, sys.argv[1]); import _mcs_path, ledger\n"
    "db = ledger.Ledger(sys.argv[2])\n"
    "payload = json.loads(sys.argv[3])\n"
    "try:\n"
    "    if payload.get('notice_id') is not None and hasattr(db, 'outbox_add_once'):\n"
    "        from notify_outbox_contract import update_notice_key\n"
    "        db.outbox_add_once('update_notice', None, payload, update_notice_key(payload['notice_id']))\n"
    "    elif payload.get('notice_id') is None or db.db.execute(sys.argv[4], (payload['notice_id'],)).fetchone() is None:\n"
    "        db.outbox_add('update_notice', None, payload)\n"
    "finally:\n"
    "    db.db.close()\n")


def _enqueue_notice(text: str, use_run_lock: bool = False, *, notice_code=None, tag=None,
                    notice_id=None, summary="", care_board=False) -> bool:
    """Freeze sanitized text into an update_notice outbox event.
    use_run_lock=True for the daily check (NB acquire — a busy tick
    defers the notify to the next check); the apply child skips it
    because its parent already holds the lock. With notice_id the
    enqueue is idempotent; False then means "maybe enqueued", so retry
    with the same id."""
    fd = None
    if use_run_lock:
        fd = acquire_run_lock(RUN_LOCK)
        if fd is None:
            return False
    try:
        payload = {"text": update_policy.defuse_mentions(text)}
        if notice_code is not None:
            payload["notice_code"] = notice_code
        if tag is not None:
            payload["tag"] = tag
        if notice_id is not None:
            payload["notice_id"] = notice_id
        if summary:
            payload["summary"] = summary
        if care_board:
            payload["care_board"] = True
        live = os.path.join(REPO, "mcs")
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        stored = restore_evidence.database_version(LEDGER)
        loaded = getattr(ledger, "SCHEMA_VERSION", None)
        if os.path.realpath(here) != os.path.realpath(live) or (
                stored is not None and loaded is not None and stored != loaded):
            # launcher copy (scripts/mcs_upgrade.py), or this process loaded
            # another schema than the DB holds (the tree moved since start):
            # this code's Ledger would migrate the live DB past what the live
            # tree runs, so only the live tree's own Ledger may open it
            r = _run_with_lifetime(
                [sys.executable, "-c", _NOTICE_CHILD, live, LEDGER, json.dumps(payload),
                 _NOTICE_SEEN_SQL],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            return r.returncode == 0
        db = ledger.Ledger(LEDGER)
        try:
            if notice_id is not None:
                db.outbox_add_once("update_notice", None, payload, update_notice_key(notice_id))
            else:
                db.outbox_add("update_notice", None, payload)
        finally:
            db.db.close()
        return True
    except Exception:
        return False
    finally:
        if fd is not None:
            os.close(fd)


def _prepare_run_log(*, promote=False) -> None:
    if _RUN_LOG_SOURCE_ERROR:
        raise UpdateError('run_log_source_unverified')
    if _RUN_LOG_SOURCE is None:
        return  # Older checkout: keep its existing recovery path intact.
    try:
        run_log_install.prepare(HOME, REPO, _service_paths().recovery_dir,
                                source=_RUN_LOG_SOURCE, promote=promote)
    except run_log_install.LogInstallError as error:
        raise UpdateError('run_log_prepare_failed' + (
            ': ' + error.helper_code if error.helper_code else '')) from None


def _stop_update_child(child) -> None:
    """Stop and reap an owned session without obscuring the caller's failure."""
    # A reaped leader's PID may already have been reused. An unreaped child
    # retains its PID, so its own-session process group is safe to target.
    if child.returncode is None:
        with suppress(BaseException):
            os.killpg(child.pid, 9)
    with suppress(BaseException):
        child.communicate(timeout=5)
    if child.returncode is None:
        # A second interruption or pipe decoding failure must still allow
        # reaping; bound this fallback if process-group termination failed.
        with suppress(BaseException):
            child.wait(timeout=5)
    for stream in (getattr(child, "stdout", None), getattr(child, "stderr", None)):
        if stream is not None:
            with suppress(BaseException):
                stream.close()


def _free_sibling(path: str, suffix: str) -> str:
    candidate, n = path + suffix, 0
    while os.path.lexists(candidate):
        n += 1
        candidate = f"{path}{suffix}.{n}"
    return candidate


_CARD_LAYOUT_RE = re.compile(r"^CARD_LAYOUT\s*=\s*(\d+)", re.M)


_STAGING_NAME = re.compile(r"\.restore\.[A-Za-z0-9_]{8}\.db")


_STAGING_KEYS = ("dev", "ino", "uid")


def _notify_or_defer(enqueue, state: dict, text: str, *, notice_code, tag, use_run_lock: bool) -> bool:
    """Announce through ``enqueue`` an outcome whose approval is already consumed. True when a tick held run.lock and
    the notice now waits in ``state`` for the next daily check: the caller saves the journal."""
    notice_id = uuid.uuid4().hex
    if enqueue(text, use_run_lock=use_run_lock, notice_code=notice_code, tag=tag,
               notice_id=notice_id) or not use_run_lock:
        return False
    state["pending_notices"] = [*(state.get("pending_notices") or []),
                                {"text": text, "notice_code": notice_code, "tag": tag, "notice_id": notice_id}][-10:]
    return True


def _reinstall_review_steps() -> list[str]:
    """Safe operator guidance when no verified installer command is available."""
    return ["導入設定が変わるおそれがあるため、手動での再導入は控えてください。設定と更新記録を変更せず保持してください。",
            "担当者に、更新前の導入設定と更新時だけの指定を照合し、原因と復旧方法を確認するよう依頼してください。"]


def _report(result: str, detail: str, **extra) -> None:
    """Atomic report write — a torn report must never mislead a human
    checking `status` after a crash."""
    if result == "escalate" and detail.startswith(("reinstall_incomplete", "apply failed after merge")):
        last = _last_report()
        for key in ("recovery_action", "recovery_steps"):
            if key not in extra and key in last:
                extra[key] = last[key]
        # A power loss can precede apply's manual completion report. Recovery
        # has no proof the installer stopped safely, so never invent commands.
        if detail.startswith("reinstall_incomplete") and not extra.get("recovery_steps"):
            extra["recovery_steps"] = _reinstall_review_steps()
    with suppress(OSError):
        atomic_write(REPORT_PATH,
                     lambda f: json.dump({"result": result,
                                          "detail": detail,
                                          "at": time.time(), **extra},
                                         f, ensure_ascii=False),
                     tmp_prefix=".ureport.")


def _journal_digest(state: dict, extra) -> str:
    """32 hex chars over the stuck journal (applying + stages) and one
    extra value; the bytes hashed match the keys of
    deployment/recovery/mcs_recovery_core.py (used by mcs_recover.py)."""
    return hashlib.sha256(json.dumps(
        [state.get("applying"), state.get("stages"), extra],
        sort_keys=True, default=str).encode()).hexdigest()[:32]


def _alert_key(state: dict, detail: str) -> str:
    """Dedup key of an unresolved recovery condition: the stuck journal
    (applying + stages, untouched by escalate) and the reason class
    (detail up to its first ':', '—' or '(' — volatile tails such as
    stderr stay out). The same value as mcs_recovery_core._alert_key
    (deployment/recovery) so both tools dedup against the same
    recovery_report.json."""
    reason = re.split(r"[:—(]", detail, maxsplit=1)[0].strip()
    return _journal_digest(state, reason)


def _alert_due(result: str, key: str, now: float) -> tuple[bool, float]:
    """(notify?, notified_at to record). The previous report suppresses
    only the same (result, key) notified less than ESCALATE_REALERT_S
    ago; any other report in between (a state change) or an unreadable
    one re-alerts — the first alert is never suppressed."""
    last = _last_report()
    at = last.get("notified_at")
    if (last.get("result"), last.get("alert_key")) == (result, key) \
            and type(at) in (int, float) \
            and 0 <= now - at < ESCALATE_REALERT_S:
        return False, at
    return True, now


def _last_report() -> dict:
    """recovery_report.json as a dict — {} when missing or unreadable."""
    try:
        last = journal_store.read_control_json(REPORT_PATH)
    except (OSError, ValueError, RecursionError):
        return {}
    return last if isinstance(last, dict) else {}


def _drainers_key(state: dict, head: str | None) -> str:
    """Identity of what an escalation (re)started drainers for: the
    stuck journal + the HEAD measured in that pass. A later pass with
    the same key only ensures drainers run — the code they run has not
    changed, so bouncing them again every pass fixes nothing. The same
    value as mcs_recovery_core._drainers_key (deployment/recovery; both
    tools share recovery_report.json)."""
    return _journal_digest(state, head or None)
