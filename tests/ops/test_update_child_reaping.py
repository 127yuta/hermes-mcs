"""Timed-out update children are reaped before journal outcome is resolved."""
import llm_operation
import update_apply
import update_lifecycle_context
import update_runtime_migration
import mcs_util
import os
import subprocess

import mcs_update
import pytest
from ops_testkit import patch_updater


@pytest.fixture
def held_update_lock(tmp_path, monkeypatch):
    patch_updater(monkeypatch, "UPDATE_LOCK", str(tmp_path / "update.lock"))
    fd = mcs_update.acquire_update_lock()
    assert fd is not None
    try:
        monkeypatch.setenv(mcs_update.UPDATE_LOCK_FD_ENV, str(fd))
        yield fd
    finally:
        os.close(fd)


@pytest.mark.parametrize("durable_done", [False, True])
def test_post_merge_timeout_reaps_child_before_reading_done(monkeypatch, durable_done):
    calls, killed = [], []

    class Child:
        pid = 1234
        returncode = None

        def communicate(self, timeout=None):
            calls.append(timeout)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("synthetic-update", timeout)
            self.returncode = -9
            return "", ""

    monkeypatch.setattr(mcs_update.subprocess, "Popen", lambda *args, **kwargs: Child())
    monkeypatch.setattr(mcs_update.os, "killpg", lambda pid, signal: killed.append((pid, signal)))
    monkeypatch.setattr(mcs_util, 'load_config', lambda: {})
    state = {"stages": [{"stage": "done"}] if durable_done else [], "applying": None}
    monkeypatch.setattr(mcs_update.journal_store, "load_state", lambda path: state)
    if durable_done:
        mcs_update._run_post_merge("a" * 40, run_lock_fd=None)
    else:
        with pytest.raises(mcs_update.UpdateError, match="post_merge_timeout"):
            mcs_update._run_post_merge("a" * 40, run_lock_fd=None)
    assert killed == [(1234, 9)]
    assert len(calls) == 2


@pytest.mark.parametrize("operation", ["post_merge", "reinstall"])
@pytest.mark.parametrize("failure_type", [KeyboardInterrupt, RuntimeError])
@pytest.mark.parametrize("cleanup_fault", [None, "kill_missing", "second_interrupt", "pipe_error", "already_exited"])
def test_interrupted_update_reaps_before_propagating_original_failure(
        monkeypatch, request, operation, failure_type, cleanup_fault):
    update_fd = request.getfixturevalue("held_update_lock") if operation == "reinstall" else None
    failure = failure_type("synthetic interrupted wait")
    calls = []

    class Child:
        pid = 1234
        returncode = None

        def communicate(self, timeout=None):
            calls.append(("communicate", timeout))
            if len([call for call in calls if call[0] == "communicate"]) == 1:
                if cleanup_fault == "already_exited":
                    self.returncode = 0
                raise failure
            assert timeout == 5
            if cleanup_fault == "second_interrupt":
                raise KeyboardInterrupt("synthetic cleanup interruption")
            if cleanup_fault == "pipe_error":
                raise UnicodeError("synthetic pipe decode error")
            self.returncode = -9
            return "", ""

        def wait(self, timeout=None):
            calls.append(("wait", timeout))
            assert timeout == 5
            self.returncode = -9
            return self.returncode

    def start(*args, **kwargs):
        assert kwargs["start_new_session"] is True
        if update_fd is not None:
            inherited = kwargs["pass_fds"]
            assert len(inherited) == 1 and inherited[0] != update_fd
            assert os.fstat(inherited[0]).st_ino == os.fstat(update_fd).st_ino
            assert kwargs["env"][mcs_update.UPDATE_LOCK_FD_ENV] == str(inherited[0])
        return Child()

    def stop(pid, signum):
        calls.append(("killpg", pid, signum))
        if cleanup_fault == "kill_missing":
            raise ProcessLookupError("synthetic child already gone")

    monkeypatch.setattr(mcs_update.subprocess, "Popen", start)
    monkeypatch.setattr(mcs_update, "_install_options_snapshot", lambda: ("empty", None))
    monkeypatch.setattr(update_apply, '_install_options_snapshot', mcs_update._install_options_snapshot)
    monkeypatch.setattr(update_runtime_migration, '_install_options_snapshot', mcs_update._install_options_snapshot)
    monkeypatch.setattr(mcs_update.os, "killpg", stop)
    monkeypatch.setattr(mcs_update.journal_store, "load_state", lambda path: {"applying": {}})
    applying = {"reinstall": True, "install_options_base": "empty"}
    with pytest.raises(failure_type) as caught:
        if operation == "post_merge":
            mcs_update._run_post_merge("a" * 40, run_lock_fd=None)
        else:
            mcs_update._reinstall(applying)
    assert caught.value is failure
    assert "reinstall_done" not in applying
    killed = [call for call in calls if call[0] == "killpg"]
    assert killed == ([] if cleanup_fault == "already_exited" else [("killpg", 1234, 9)])
    assert len([call for call in calls if call[0] == "communicate"]) == 2
    if cleanup_fault in ("second_interrupt", "pipe_error"):
        assert calls[-1] == ("wait", 5)


def test_reinstall_timeout_cleanup_errors_do_not_replace_timeout(monkeypatch, held_update_lock):
    class Child:
        pid = 1234
        returncode = None

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired("synthetic-install", timeout)

        def wait(self, timeout=None):
            assert timeout == 5
            raise KeyboardInterrupt("synthetic second interruption")

    monkeypatch.setattr(mcs_update.subprocess, "Popen", lambda *a, **kw: Child())
    monkeypatch.setattr(mcs_update, "_install_options_snapshot", lambda: ("empty", None))
    monkeypatch.setattr(update_apply, '_install_options_snapshot', mcs_update._install_options_snapshot)
    monkeypatch.setattr(update_runtime_migration, '_install_options_snapshot', mcs_update._install_options_snapshot)
    monkeypatch.setattr(mcs_update.os, "killpg", lambda *a: (_ for _ in ()).throw(OSError("synthetic failure")))
    with pytest.raises(mcs_update.UpdateError, match="install_failed: timeout"):
        mcs_update._reinstall({"reinstall": True, "install_options_base": "empty"})


class _Finished:
    pid = 1234
    returncode = 0

    def communicate(self, timeout=None):
        return "", ""


@pytest.fixture
def children(tmp_path, monkeypatch):
    """What each started child inherits, on a host that uses the local model switch."""
    root = tmp_path / ".mcs-llm-switch"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(llm_operation, "ROOT", root)
    monkeypatch.setattr(update_runtime_migration, "_install_options_snapshot", lambda: ("empty", None))
    monkeypatch.setattr(mcs_util, "load_config", dict)
    monkeypatch.setattr(mcs_update.journal_store, "load_state", lambda path: {"applying": {}, "stages": [{"stage": "done"}]})
    started = []

    def start(*_args, **kwargs):
        raw = kwargs["env"].get(llm_operation.FD_ENV)
        if raw is not None:
            assert int(raw) in kwargs["pass_fds"]
            # Another open of the file loses, so what the child inherits is the held lock.
            assert os.path.samestat(os.fstat(int(raw)), os.stat(root / "operation"))
            assert llm_operation.update_refusal() == "llm_operation_busy"
        started.append((raw is not None, len(kwargs["pass_fds"])))
        return _Finished()
    monkeypatch.setattr(mcs_update.subprocess, "Popen", start)
    return started


def test_the_model_lock_goes_to_the_post_merge_child(children, monkeypatch):
    monkeypatch.setenv(llm_operation.FD_ENV, "99")          # never passed on from this process's own environment
    mcs_update._run_post_merge("a" * 40, run_lock_fd=None)
    fd = llm_operation.hold_for_update()
    token = update_lifecycle_context._POST_MERGE_LLM_FD.set(fd)
    try:
        mcs_update._run_post_merge("a" * 40, run_lock_fd=None)
    finally:
        update_lifecycle_context._POST_MERGE_LLM_FD.reset(token)
        os.close(fd)
    assert children == [(False, 0), (True, 1)]


@pytest.mark.parametrize("parent", ["current", "earlier"])
def test_the_model_lock_goes_to_the_installer(children, held_update_lock, monkeypatch, parent):
    """An earlier updater hands no lock to the merged child, which then takes it itself."""
    fd = llm_operation.hold_for_update() if parent == "current" else None
    if fd is not None:
        monkeypatch.setenv(llm_operation.FD_ENV, str(fd))
    try:
        mcs_update._reinstall({"reinstall": True, "install_options_base": "empty"})
        assert (llm_operation.update_refusal() is None) is (parent == "earlier")
    finally:
        if fd is not None:
            os.close(fd)
    assert children == [(True, 2)]


@pytest.mark.parametrize("handed", ["none", "text", "unlocked", "readable", "closed", "shared_folder"])
def test_an_installer_without_a_proven_model_lock_is_not_started(children, held_update_lock, monkeypatch, handed):
    path = llm_operation.ROOT / "operation"
    fd = llm_operation.hold()
    if handed == "unlocked":
        os.close(fd)
        fd = os.open(path, os.O_WRONLY)
    elif handed == "readable":
        path.chmod(0o644)
    elif handed == "shared_folder":
        path.parent.chmod(0o770)
    values = {"text": "x", "closed": "987654"}
    if handed != "none":                                    # "none": someone else holds it
        monkeypatch.setenv(llm_operation.FD_ENV, values.get(handed, str(fd)))
    try:
        with pytest.raises(mcs_update.UpdateError, match="install_failed"):
            mcs_update._reinstall({"reinstall": True, "install_options_base": "empty"})
    finally:
        os.close(fd)
    assert children == []


def test_a_host_without_the_model_switch_hands_nothing_over(children, held_update_lock, tmp_path, monkeypatch):
    absent = tmp_path / "absent"
    monkeypatch.setattr(llm_operation, "ROOT", absent)
    mcs_update._reinstall({"reinstall": True, "install_options_base": "empty"})
    assert children == [(False, 1)] and not absent.exists()
