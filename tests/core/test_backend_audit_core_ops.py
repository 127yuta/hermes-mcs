"""Synthetic regressions for Core, Ingest, Ops, Backup, and View backend audit fixes."""
import json
import lzma
import sqlite3
import time
from types import SimpleNamespace

import attachment_refetch
import local_backup
import mcs_cli
import mcs_util
import read_model
import session_recovery
import update_execution
import writer_lock


def test_restart_intent_active_accepts_float_helper_started_at(tmp_path, monkeypatch):
    writer_lock._restart_helper_check.update(key=None, verdict=False, at=0.0)
    started = float(int(time.time()) - 5)
    row = {
        "schema": writer_lock._RESTART_INTENT_SCHEMA,
        "helper_pid": 4242,
        "helper_started_at": started,
        "not_after": started + 660.0,
        "request_id": "a" * 32,
    }
    (tmp_path / writer_lock.RESTART_INTENT_NAME).write_text(json.dumps(row), encoding="utf-8")
    monkeypatch.setattr(writer_lock, "_helper_process_started_at", lambda pid, **kw: started)
    assert writer_lock.restart_intent_active(str(tmp_path), now=started + 10.0) is True

    # bool / NaN / inf must still be rejected
    for bad in (True, float("nan"), float("inf")):
        writer_lock._restart_helper_check.update(key=None, verdict=False, at=0.0)
        (tmp_path / writer_lock.RESTART_INTENT_NAME).write_text(
            json.dumps({**row, "helper_started_at": bad}, allow_nan=True), encoding="utf-8")
        assert writer_lock.restart_intent_active(str(tmp_path), now=started + 10.0) is False


def test_homecare_compressed_backup_status_and_missing_sidecar_recovery(tmp_path, monkeypatch):
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    monkeypatch.setattr(local_backup, "BACKUP_DIR", str(backup_dir))

    raw_db = tmp_path / "homecare-20261217.db"
    conn = sqlite3.connect(raw_db)
    sha = "a" * 64
    conn.execute("CREATE TABLE patient_files (sha256 TEXT, size INTEGER, withdrawn_at REAL)")
    conn.execute("INSERT INTO patient_files VALUES (?, ?, NULL)", (sha, 123))
    conn.commit()
    conn.close()

    xz_path = backup_dir / "homecare-20261217.db.xz"
    xz_path.write_bytes(lzma.compress(raw_db.read_bytes()))
    # Sidecar lives under the uncompressed .db.files name after rotation compression.
    uncompressed_sidecar = backup_dir / "homecare-20261217.db.files"
    uncompressed_sidecar.write_text(f"{sha} 123\n", encoding="ascii")

    status = local_backup.homecare_copy_status()
    assert status["last_backup"] == "20261217"
    assert status["days_with_content"] == 1

    # Removing the sidecar must still recover hashes by decompressing the .xz copy cleanly.
    uncompressed_sidecar.unlink()
    recovered = local_backup._referenced_file_hashes(str(xz_path))
    assert recovered == {sha: 123}
    assert not list(backup_dir.glob("probe-*"))
    assert not list(backup_dir.glob("files-*"))


def test_session_recovery_fails_closed_on_unreadable_config(monkeypatch):
    called_alert = []
    monkeypatch.setattr(session_recovery, "_alert_session_recovered",
                        lambda *a, **kw: called_alert.append(a))

    class FakeAdapter:
        def auto_login(self, **kwargs):
            return "ok"

    for behavior in (
        lambda: (_ for _ in ()).throw(mcs_util.ProviderSettingsUnreadable("unreadable")),
        lambda: mcs_util.UnreadableConfig(),
    ):
        monkeypatch.setattr(mcs_util, "load_config_marked", behavior)
        result = {"errors": []}
        state = session_recovery.attempt_relogin(
            FakeAdapter(), SimpleNamespace(), result, "synthetic", "expired")
        assert state == "failed"
        assert result["relogin_attempts"][-1]["state"] == "failed"
        assert result["relogin_attempts"][-1]["detail"] == "config_unreadable"
        assert called_alert == []


def test_attachment_refetch_fails_closed_on_provider_settings_unreadable(tmp_path, monkeypatch):
    monkeypatch.setattr(mcs_util, "load_config",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            mcs_util.ProviderSettingsUnreadable("unreadable")))
    out = attachment_refetch.run_one(
        SimpleNamespace(db=None), SimpleNamespace(), str(tmp_path), time.monotonic() + 120)
    assert out == {"refetched": 0, "reason": "ocr_disabled"}


def test_update_postcheck_core_handles_provider_settings_unreadable(tmp_path, monkeypatch):
    monkeypatch.setattr(update_execution, "LEDGER", str(tmp_path / "missing.db"))
    monkeypatch.setattr(update_execution, "_head_sha", lambda: "sha-1")
    monkeypatch.setattr(update_execution, "_tree_clean", lambda: True)
    monkeypatch.setattr(mcs_util, "load_config",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            mcs_util.ProviderSettingsUnreadable("unreadable")))
    errs = update_execution._postcheck_core({}, "sha-1", lambda: [])
    assert "postcheck_unverifiable" in errs


def test_mcs_cli_doctor_handles_provider_settings_unreadable(monkeypatch):
    monkeypatch.delenv("MCS_LIFECYCLE_PINNED", raising=False)
    monkeypatch.setattr(mcs_cli, "load_config",
                        lambda *a, **kw: (_ for _ in ()).throw(
                            mcs_util.ProviderSettingsUnreadable("unreadable")))
    import mcs_setup
    called = []
    monkeypatch.setattr(mcs_setup, "main", lambda args: called.append(args) or 0)
    assert mcs_cli.main(["doctor"]) == 0
    assert called == [["doctor"]]


def test_read_model_excludes_projects_from_metadata_and_registered_data():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE patients (
            project_id INTEGER PRIMARY KEY, patient_name TEXT,
            project_type TEXT, karte_id INTEGER
        );
        CREATE TABLE messages (
            message_id INTEGER PRIMARY KEY, project_id INTEGER, parent_id INTEGER,
            posted_at_ts REAL, body_state TEXT, content_hash TEXT, body_text TEXT
        );
        CREATE TABLE artifacts (
            artifact_id INTEGER PRIMARY KEY, kind TEXT, project_id INTEGER,
            message_id INTEGER, content TEXT, meta TEXT
        );
        INSERT INTO meta VALUES ('snapshot_generated_at', '1700000000');
        INSERT INTO patients VALUES (1, '合成A', 'medical', 101);
        INSERT INTO patients VALUES (2, '合成B', 'medical', 102);
    """)
    out = read_model.read_model(db, scope="aggregate", excluded_project_ids=[2])
    assert [r["project_id"] for r in out["project_metadata"]["records"]] == [1]
    assert out["project_metadata"]["total"] == 1
    assert {r["project_id"] for r in out["registered_data"]["records"]} == {1}
    db.close()
