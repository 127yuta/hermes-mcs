"""The host-wide lock that lets one model comparison, model switch or update run at a time.

``~/.mcs-llm-switch/operation`` is the only decision point. Entry points take it (command lines, the
care board's worker, the updater, install.sh and the daily restart script); the functions they call rely
on it being held, because a second open of the same file would lose against its own caller. A host
without that directory never opted in: nothing is taken or checked there.

``hold`` and ``leftover`` use the standard library alone, so ``llm_switch.py qwen`` also works as a
plain script. install.sh and llamacpp_restart_if_idle.sh repeat the same steps, since they must run
without this checkout's import paths."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat
import time

ROOT = Path.home() / ".mcs-llm-switch"
FD_ENV = "MCS_LLM_OPERATION_FD"         # the updater's held descriptor, for its post-merge child and install.sh
UPDATE_WAIT_S = 5                       # a reception-time try may hold the lock for a moment
RECOVER_WAIT_S = 2                      # so may a screen that asks whether somebody is at work (``busy``)
POLL_S = 0.1

MESSAGES = {
    "llm_operation_busy": "ローカルAIの比較・切替、またはプログラムの更新・導入が進行中です。終わってからやり直してください",
    "llm_recovery_required": "ローカルAIの比較が途中で止まった記録があります。先に元のモデルへ復旧してください",
    "llm_switch_incomplete": "ローカルAIの切替が途中で止まっています。先に python3 mcs/llm/transport/llm_switch.py qwen で戻してください。"
                             "戻せないときは ./install.sh でQwenの起動設定を直してから、もう一度戻してください",
    "llm_update_pending": "プログラムの更新・復旧が終わっていません。先に mcs update status で確認してください",
    "llm_ocr_running": "添付ファイルの読み取り中です。終わってからやり直してください",
    "llm_operation_unverifiable": "ローカルAIの操作が重なっていないか確認できません。~/.mcs-llm-switch の所有者と、更新の状態を確認してください",
}


class Refused(RuntimeError):
    """Safe operator-facing reason, never contains model responses."""


class OperationRefused(Refused):
    """Another operation, or what one left behind, excludes this one. Nothing was changed."""

    def __init__(self, code):
        super().__init__(f"{code}: {MESSAGES[code]}")
        self.code = code


def leftover(root=None) -> str | None:
    """The code of a record an interrupted comparison or switch left, or None. A broken link counts as left."""
    root = Path(ROOT if root is None else root)
    for name, code in (("restore.json", "llm_recovery_required"), ("pending", "llm_switch_incomplete")):
        if os.path.lexists(root / name):
            return code
    return None


def check_directory(root):
    """Require a real directory owned by this user and not writable by others."""
    info = os.stat(root, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("llm_operation_unverifiable")
    return info


def open_model_lock(path, directory):
    """Open an owned lock through the directory just checked. The caller closes the descriptor."""
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(directory, os.fstat(parent)):
            raise ValueError("llm_operation_unverifiable")
        for attempt in range(4):
            try:
                fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                             0o600, dir_fd=parent)
                break
            except FileNotFoundError:
                # On macOS a concurrent first creation of the same leaf can answer ENOENT
                # although O_CREAT is set; the leaf is there by the next attempt.
                if attempt == 3:
                    raise
    finally:
        os.close(parent)
    try:
        _own_lock_file(fd, path)
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_model_lock(fd, path, directory):
    """A wait for another holder may span a directory or file replacement."""
    if not os.path.samestat(directory, check_directory(path.parent)):
        raise ValueError("llm_operation_unverifiable")
    _own_lock_file(fd, path)


def hold(root=None, wait_s=0) -> int | None:
    """Take the operation lock and return its descriptor, or None on a host without the directory.

    Raises OperationRefused. The mode becomes 0600 only once the lock is ours: earlier versions created
    the file with the umask, and a child that is handed the lock accepts exactly 0600."""
    root = Path(ROOT if root is None else root)
    path = root / "operation"
    fd = None
    try:
        try:
            directory = check_directory(root)
        except FileNotFoundError:
            return None
        fd = open_model_lock(path, directory)
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise OperationRefused("llm_operation_busy") from None
                time.sleep(POLL_S)
        check_model_lock(fd, path, directory)
        os.fchmod(fd, 0o600)
        _own_lock_file(fd, path)
        held, fd = fd, None
        return held
    except (OSError, ValueError):
        raise OperationRefused("llm_operation_unverifiable") from None
    finally:
        if fd is not None:
            os.close(fd)


def busy(root=None) -> bool:
    """Whether another operation is at work now. Taken for an instant and released, so ask only where
    whoever takes it next waits for a moment: with a recovery record left, that is the recovery."""
    try:
        fd = hold(root)
    except OperationRefused as refusal:
        return refusal.code == "llm_operation_busy"
    if fd is not None:
        os.close(fd)
    return False


def _own_lock_file(fd, path) -> None:
    held, named = os.fstat(fd), os.stat(path, follow_symlinks=False)
    if (not stat.S_ISREG(held.st_mode) or held.st_uid != os.getuid() or held.st_nlink != 1
            or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino)):
        raise ValueError("llm_operation_unverifiable")


@contextmanager
def operation(root=None, wait_s=0):
    """Hold the operation lock for the block."""
    fd = hold(root, wait_s)
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def hold_for_update(wait_s=UPDATE_WAIT_S) -> int | None:
    """``hold`` for an update, its undo or a reinstall: a comparison or switch left unfinished comes first."""
    fd = hold(wait_s=wait_s)
    code = None if fd is None else leftover()
    if code is not None:
        os.close(fd)
        raise OperationRefused(code)
    return fd


def update_refusal() -> str | None:
    """Why an update could not start at this moment, or None. Taken for an instant and released:
    the updater asks again when it starts."""
    try:
        fd = hold_for_update(wait_s=0)
    except OperationRefused as refusal:
        return refusal.code
    if fd is not None:
        os.close(fd)
    return None


def update_pending(data_dir, runtime_home) -> str | None:
    """The code of an update, a restore or a managed release that has not settled, or None.

    Call it with the operation lock held: an updater takes the lock before it writes its record."""
    try:
        import release_auto_holds
        import runtime_entry
        import update_journal
        if (release_auto_holds.unresolved_holds(data_dir)
                or update_journal.load_state(os.path.join(data_dir, "update_state.json")).get("stages")
                or os.path.lexists(os.path.join(data_dir, "update_in_progress.marker"))
                or runtime_entry.active_release_phase(runtime_home) in runtime_entry.RELEASE_EFFECT_PHASES):
            return "llm_update_pending"
    except Exception:  # noqa: BLE001 -- an unreadable update state never proves that no update runs
        return "llm_operation_unverifiable"
    return None


def require_no_update() -> None:
    """Refuse a comparison or a switch away from Qwen while an update has not settled. Lock held."""
    import mcs_util
    code = update_pending(os.path.join(mcs_util.HOME, "data"), mcs_util.HOME)
    if code is not None:
        raise OperationRefused(code)


@contextmanager
def ocr_paused(*, required=True):
    """Keep the attachment OCR job, the other user of the GPU and memory, from starting. It then skips
    its turn as it does while another run of itself is active.

    With ``required=False`` a turn that is already running is left alone and the block runs beside it."""
    import mcs_util
    from writer_lock import acquire_run_lock
    fd, refused = None, "llm_ocr_running"
    try:
        fd = acquire_run_lock(os.path.join(mcs_util.HOME, "data", "attachment_ocr_job.lock"))
    except OSError:
        refused = "llm_operation_unverifiable"
    if fd is None and required:
        raise OperationRefused(refused)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
