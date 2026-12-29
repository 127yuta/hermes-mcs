"""recovery_postcheck: 復旧の「適用済み」に対する1回だけの事後検証。"""
import json
import os
import sqlite3
import stat
import sys
from contextlib import closing

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "mcs", "ops"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "mcs", "core"))

import recovery_postcheck  # noqa: E402


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(data, fh)


def _state(cid="c1", sha="abc123", at=1000.0, postcheck="pending"):
    return {"executed": {cid: {"result": "applied", "at": at, "postcheck": postcheck}},
            "applied": [{"command_id": cid, "sha": sha}]}


def test_private_result_preserves_the_previous_record_on_publication_failure(monkeypatch, tmp_path):
    path = tmp_path / "rp.json"
    unrelated = tmp_path / "rp.json.tmp"
    unrelated.write_bytes(b"unrelated")
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(path))
    entry = recovery_postcheck._record("first", 100, 200, failed=["合成"])
    expected = json.dumps({"last": entry, "verified": ["first"]}, ensure_ascii=False, sort_keys=True).encode()
    assert path.read_bytes() == expected
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def interrupt(staging, target):
        assert os.path.dirname(staging) == str(tmp_path) and target == str(path)
        assert stat.S_IMODE(os.stat(staging).st_mode) == 0o600
        raise OSError("synthetic interruption")

    monkeypatch.setattr(os, "replace", interrupt)
    # Preserve the best-effort recording contract and retry this command on the next pass.
    assert recovery_postcheck._record("second", 300, 400, failed=[])["result"] == "passed"
    assert path.read_bytes() == expected and unrelated.read_bytes() == b"unrelated"
    assert set(tmp_path.iterdir()) == {path, unrelated}


def test_pending_entry_requires_settle(monkeypatch, tmp_path):
    state_file = tmp_path / "update_state.json"
    _write(state_file, _state(at=1000.0))
    monkeypatch.setattr(recovery_postcheck, "UPDATE_STATE", str(state_file))
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(tmp_path / "rp.json"))
    # too fresh: nothing due
    assert recovery_postcheck.verify_pending(now=1000.0 + 3600) is None
    # settled: attempts verification
    monkeypatch.setattr(recovery_postcheck, "_ledger_readonly_errors", lambda: [])
    monkeypatch.setattr("update_execution._postcheck_core", lambda state, sha, open_fn: [])
    out = recovery_postcheck.verify_pending(now=1000.0 + recovery_postcheck.SETTLE_S + 1)
    assert out is not None and out["result"] == "passed"


def test_verify_once_only(monkeypatch, tmp_path):
    state_file = tmp_path / "update_state.json"
    _write(state_file, _state())
    monkeypatch.setattr(recovery_postcheck, "UPDATE_STATE", str(state_file))
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(tmp_path / "rp.json"))
    calls = []
    monkeypatch.setattr(recovery_postcheck, "_ledger_readonly_errors", lambda: [])
    monkeypatch.setattr("update_execution._postcheck_core",
                        lambda state, sha, open_fn: calls.append(sha) or ["head_mismatch"])
    now = 1000.0 + recovery_postcheck.SETTLE_S + 1
    out = recovery_postcheck.verify_pending(now=now)
    assert out["result"] == "failed" and out["errors"] == ["head_mismatch"]
    assert recovery_postcheck.verify_pending(now=now + 100) is None
    assert len(calls) == 1
    assert recovery_postcheck.last_failed() is not None


def test_passed_clears_last_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(tmp_path / "rp.json"))
    assert recovery_postcheck.last_failed() is None


def test_broken_state_is_tolerated(monkeypatch, tmp_path):
    state_file = tmp_path / "update_state.json"
    state_file.write_text("{not json")
    monkeypatch.setattr(recovery_postcheck, "UPDATE_STATE", str(state_file))
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(tmp_path / "rp.json"))
    assert recovery_postcheck.verify_pending(now=999999.0) is None


def test_check_failure_carries_over(monkeypatch, tmp_path):
    state_file = tmp_path / "update_state.json"
    _write(state_file, _state())
    monkeypatch.setattr(recovery_postcheck, "UPDATE_STATE", str(state_file))
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(tmp_path / "rp.json"))

    monkeypatch.setattr(recovery_postcheck, "_ledger_readonly_errors", lambda: [])
    def boom(state, sha, open_fn):
        raise RuntimeError("x")
    monkeypatch.setattr("update_execution._postcheck_core", boom)
    now = 1000.0 + recovery_postcheck.SETTLE_S + 1
    out = recovery_postcheck.verify_pending(now=now)
    assert out == {"deferred": "c1"}
    assert not os.path.exists(tmp_path / "rp.json")  # nothing recorded: retried later


def test_env_errors_are_informational_not_failure(monkeypatch, tmp_path):
    state_file = tmp_path / "update_state.json"
    _write(state_file, _state())
    monkeypatch.setattr(recovery_postcheck, "UPDATE_STATE", str(state_file))
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(tmp_path / "rp.json"))
    monkeypatch.setattr(recovery_postcheck, "_ledger_readonly_errors", lambda: [])
    monkeypatch.setattr("update_execution._postcheck_core",
                        lambda state, sha, open_fn: ["new_env_error: ocr_missing"])
    now = 1000.0 + recovery_postcheck.SETTLE_S + 1
    out = recovery_postcheck.verify_pending(now=now)
    assert out["result"] == "passed" and out["environment"] == ["ocr_missing"]
    assert recovery_postcheck.last_failed() is None


def test_never_opens_write_mode_ledger(monkeypatch, tmp_path):
    """The gate path: recovery verification must not reach the write-mode Ledger open."""
    import inspect
    src = inspect.getsource(recovery_postcheck.verify_pending) + \
        inspect.getsource(recovery_postcheck._ledger_readonly_errors)
    assert "ledger.Ledger(" not in src
    import update_execution
    core_src = inspect.getsource(update_execution._postcheck_core)
    assert "ledger.Ledger(" not in core_src


@pytest.mark.parametrize(("directory", "journal"), [
    ("case#2", "delete"),
    ("case?2", "delete"),
    ("case%20x", "delete"),
    ("日本語 # ? %20", "wal"),
])
def test_probe_opens_only_the_requested_ledger_readonly(monkeypatch, tmp_path, directory, journal):
    import update_execution

    ledger = tmp_path / directory / "data" / "ledger.db"
    ledger.parent.mkdir(parents=True)
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute(f"PRAGMA journal_mode={journal}").fetchone()[0] == journal
        db.execute("CREATE TABLE synthetic(id INTEGER)")
    if directory == "case%20x":
        # A decoded path can open successfully without creating a file.
        other = tmp_path / "case x" / "data" / "ledger.db"
        other.parent.mkdir(parents=True)
        other.write_bytes(ledger.read_bytes())
    before = set(tmp_path.rglob("*"))
    connect = sqlite3.connect
    opened = []

    def observe(*args, **kwargs):
        db = connect(*args, **kwargs)
        main = db.execute("PRAGMA database_list").fetchone()[2]
        write_error = None
        try:
            db.execute("INSERT INTO synthetic DEFAULT VALUES")
        except sqlite3.OperationalError as exc:
            write_error = exc.sqlite_errorcode
        finally:
            db.rollback()
        opened.append((main, write_error))
        return db

    monkeypatch.setattr(update_execution, "LEDGER", str(ledger))
    monkeypatch.setattr(sqlite3, "connect", observe)
    assert recovery_postcheck._ledger_readonly_errors() == []
    assert len(opened) == 1
    main, write_error = opened[0]
    assert ledger.samefile(main)
    assert write_error == sqlite3.SQLITE_READONLY
    # SQLite may create its own WAL sidecars even for a read-only connection.
    sidecars = set()
    if journal == "wal":
        sidecars = {ledger.with_name(ledger.name + suffix) for suffix in ("-wal", "-shm")}
    assert before.symmetric_difference(tmp_path.rglob("*")) <= sidecars


def test_probe_reports_unreadable_ledger(monkeypatch, tmp_path):
    import update_execution

    ledger = tmp_path / "ledger.db"
    ledger.write_bytes(b"not a SQLite database")
    monkeypatch.setattr(update_execution, "LEDGER", str(ledger))
    assert recovery_postcheck._ledger_readonly_errors() == ["ledger_open_failed"]


def test_pass_of_newer_recovery_clears_failure(monkeypatch, tmp_path):
    result_file = tmp_path / "rp.json"
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(result_file))
    monkeypatch.setattr(recovery_postcheck, "_ledger_readonly_errors", lambda: [])
    state_file = tmp_path / "update_state.json"
    monkeypatch.setattr(recovery_postcheck, "UPDATE_STATE", str(state_file))
    # older recovery fails
    _write(state_file, _state(cid="c1", sha="a", at=1000.0))
    monkeypatch.setattr("update_execution._postcheck_core", lambda state, sha, open_fn: ["head_mismatch"])
    now = 1000.0 + recovery_postcheck.SETTLE_S + 1
    assert recovery_postcheck.verify_pending(now=now)["result"] == "failed"
    assert recovery_postcheck.last_failed() is not None
    # newer recovery passes -> failure clears
    _write(state_file, {"executed": {"c1": {"result": "applied", "at": 1000.0, "postcheck": "pending"},
                                     "c2": {"result": "applied", "at": 2000.0, "postcheck": "pending"}},
                        "applied": [{"command_id": "c1", "sha": "a"}, {"command_id": "c2", "sha": "b"}]})
    monkeypatch.setattr("update_execution._postcheck_core", lambda state, sha, open_fn: [])
    out = recovery_postcheck.verify_pending(now=2000.0 + recovery_postcheck.SETTLE_S + 1)
    assert out["result"] == "passed"
    assert recovery_postcheck.last_failed() is None


def test_newer_applied_update_clears_failure(monkeypatch, tmp_path):
    result_file = tmp_path / "rp.json"
    monkeypatch.setattr(recovery_postcheck, "RESULT_FILE", str(result_file))
    monkeypatch.setattr(recovery_postcheck, "_ledger_readonly_errors", lambda: [])
    state_file = tmp_path / "update_state.json"
    monkeypatch.setattr(recovery_postcheck, "UPDATE_STATE", str(state_file))
    _write(state_file, _state(cid="c1", sha="a", at=1000.0))
    monkeypatch.setattr("update_execution._postcheck_core", lambda state, sha, open_fn: ["head_mismatch"])
    now = 1000.0 + recovery_postcheck.SETTLE_S + 1
    assert recovery_postcheck.verify_pending(now=now)["result"] == "failed"
    assert recovery_postcheck.last_failed() is not None
    # a normal update (no pending marker) lands later and passed its own postcheck
    _write(state_file, {"executed": {"c1": {"result": "applied", "at": 1000.0, "postcheck": "pending"},
                                     "c9": {"result": "applied", "at": 5000.0}},
                        "applied": [{"command_id": "c1", "sha": "a"}, {"command_id": "c9", "sha": "z"}]})
    assert recovery_postcheck.last_failed() is None
