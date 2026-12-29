"""ledger_prepare stage (#898): the first write-mode ledger open of an apply
happens while the drainers are still quiesced — before restart_agents — so
additive index builds never hold the write lock against restarted writers.
Synthetic only: a temp ledger and recorded stubs, never the real pipeline."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import ledger
import update_execution
import update_journal
import update_runtime_migration
from mcs_update_testkit import updater as updater
from update_lifecycle_context import UpdateError

# Every test runs under the shared updater fixture: the journal, ledger,
# locks and data directory point at tmp_path, so the post-merge pass's own
# save_state never reaches the shared test HOME's data/update_state.json.
pytestmark = pytest.mark.usefixtures("updater")


def _state(tmp_path):
    state = update_journal.default_state()
    state["applying"] = {"sha": "0" * 40, "tag": "v9.9.9", "prev_sha": "1" * 40,
                         "backup_path": None}
    return state


def _stub_pipeline(monkeypatch, tmp_path, calls, *, check_prepared=None):
    monkeypatch.setattr(update_runtime_migration, "_plan_runtime_migration", lambda state: None)
    monkeypatch.setattr(update_runtime_migration, "_prepare_run_log", lambda promote=True: None)
    monkeypatch.setattr(update_runtime_migration, "_services_reconcile", lambda: None)
    monkeypatch.setattr(update_runtime_migration, "_enable_log_rotation", lambda: None)
    monkeypatch.setattr(update_runtime_migration, "_postcheck", lambda state, sha: calls.append("postcheck") or [])
    monkeypatch.setattr(update_runtime_migration.update_migrations,
                        "migrate_cloud_budget_defaults", lambda home: None)

    def restart_agents():
        if check_prepared is not None:
            check_prepared()
        calls.append("restart_agents")
        return []

    monkeypatch.setattr(update_runtime_migration, "restart_agents", restart_agents)
    monkeypatch.setattr(update_runtime_migration, "_enqueue_notice",
                        lambda *args, **kwargs: calls.append("notice"))

    def fake_journal(state, stage):
        if stage == "ledger_prepare" and check_prepared is not None:
            check_prepared()
        state["stages"].append({"stage": stage, "at": 0.0})
        calls.append("journal:" + stage)

    monkeypatch.setattr(update_runtime_migration, "journal", fake_journal)


def _make_ledger(tmp_path, monkeypatch):
    import update_lifecycle_context
    path = str(tmp_path / "ledger.db")
    db = ledger.Ledger(path)
    db.db.close()
    monkeypatch.setattr(update_lifecycle_context, "LEDGER", path)
    return path


def _index_state(path):
    # A write-mode Ledger here would repair the omission we want to detect.
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as db:
        definition = db.execute("SELECT tbl_name,sql FROM sqlite_schema "
                                "WHERE type='index' AND name='idx_artifacts_extract_probe'").fetchone()
        return definition, db.execute("PRAGMA schema_version").fetchone()[0]


def _assert_prepared_passes(tmp_path, monkeypatch, *, passes):
    target = _make_ledger(tmp_path, monkeypatch)
    expected, _ = _index_state(target)
    assert expected and expected[0] == "artifacts"
    with closing(sqlite3.connect(target)) as db, db:
        db.execute("DROP INDEX idx_artifacts_extract_probe")
    assert _index_state(target)[0] is None
    assert update_execution._live_ledger_compatible(target)

    real_ledger = ledger.Ledger
    calls = []
    opened = []

    def track_open(path, **kwargs):
        assert path == target
        assert "journal:services" in calls
        prepared = real_ledger(path, **kwargs)
        opened.append(prepared.db)  # Keep the connection alive even if its owner goes out of scope.
        return prepared

    def check_prepared():
        assert opened
        for connection in opened:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                connection.execute("SELECT 1")
        assert _index_state(target)[0] == expected

    _stub_pipeline(monkeypatch, tmp_path, calls, check_prepared=check_prepared)
    monkeypatch.setattr(ledger, "Ledger", track_open)
    state = _state(tmp_path)
    for attempt in range(passes):
        calls.clear()
        opened.clear()
        before_resume = _index_state(target) if attempt else None
        try:
            update_runtime_migration._post_merge(json.loads(json.dumps(state)))
        finally:
            for connection in opened:
                connection.close()
        assert [call for call in calls if call != "notice"] == [
            "journal:services", "journal:ledger_prepare", "restart_agents",
            "journal:restart", "postcheck", "journal:postcheck"]
        if before_resume is not None:
            # Dropping and recreating the index can preserve its definition but changes the schema version.
            assert _index_state(target) == before_resume


def test_ledger_prepare_runs_before_restart_agents(tmp_path, monkeypatch):
    monkeypatch.setenv("MCS_UPDATE_POST_MERGE", "0" * 40)
    _assert_prepared_passes(tmp_path, monkeypatch, passes=1)


def test_ledger_prepare_gate_failure_never_restarts(tmp_path, monkeypatch):
    calls = []
    _stub_pipeline(monkeypatch, tmp_path, calls)
    import update_lifecycle_context
    # gate failure: a zero-byte file is what a failed creation leaves behind
    invalid = tmp_path / "invalid.db"
    invalid.write_bytes(b"")
    monkeypatch.setattr(update_lifecycle_context, "LEDGER", str(invalid))
    with pytest.raises(UpdateError, match="ledger_prepare_failed: ledger_invalid"):
        update_runtime_migration._post_merge(_state(tmp_path))
    assert "restart_agents" not in calls
    assert "journal:restart" not in calls


def test_a_missing_ledger_leaves_the_verdict_to_postcheck(tmp_path, monkeypatch):
    """No ledger yet is not a prepare failure: the pass goes on to restart
    and postcheck, and postcheck owns the ledger_missing verdict
    (tests/ops/test_update_postcheck_ledger.py)."""
    calls = []
    _stub_pipeline(monkeypatch, tmp_path, calls)
    import update_lifecycle_context
    monkeypatch.setattr(update_lifecycle_context, "LEDGER", str(tmp_path / "missing.db"))
    update_runtime_migration._post_merge(_state(tmp_path))
    order = [c.split(":", 1)[-1] for c in calls if c.startswith("journal:")]
    assert order == ["services", "ledger_prepare", "restart", "postcheck"], order
    assert "restart_agents" in calls
    assert not (tmp_path / "missing.db").exists()


def test_ledger_prepare_corrupt_header_never_restarts(tmp_path, monkeypatch):
    calls = []
    _stub_pipeline(monkeypatch, tmp_path, calls)
    path = _make_ledger(tmp_path, monkeypatch)
    # incompatible (corrupted header) ledger passes os.stat but fails the live probe
    with open(path, "r+b") as stream:
        stream.write(b"z" * 16)
    with pytest.raises(UpdateError, match="ledger_prepare_failed: ledger_invalid"):
        update_runtime_migration._post_merge(_state(tmp_path))
    assert "restart_agents" not in calls


def test_ledger_prepare_open_failure_never_restarts(tmp_path, monkeypatch):
    calls = []
    _stub_pipeline(monkeypatch, tmp_path, calls)
    target = _make_ledger(tmp_path, monkeypatch)
    failure = sqlite3.OperationalError("synthetic open failure")

    def fail_open(path, **kwargs):
        assert path == target
        raise failure

    monkeypatch.setattr(ledger, "Ledger", fail_open)
    with pytest.raises(UpdateError, match="^ledger_prepare_failed: ledger_open_failed$") as caught:
        update_runtime_migration._post_merge(_state(tmp_path))
    assert caught.value.__cause__ is failure
    assert calls == ["journal:services"]


def test_ledger_prepare_is_idempotent_on_resume(tmp_path, monkeypatch):
    """An interrupted apply re-runs the post-merge child from the top; the
    repeated write-mode open must be a harmless no-op (IF NOT EXISTS)."""
    _assert_prepared_passes(tmp_path, monkeypatch, passes=2)
