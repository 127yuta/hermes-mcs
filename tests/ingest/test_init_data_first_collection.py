"""Posts that init_data imports before the first collection are never announced one by one."""
import json
import sys
from contextlib import closing
from datetime import datetime, timezone

import pytest

import init_data
import initial_import_state
import mcs_contract
from ledger import Ledger

NOW = 1_790_000_000
DAY = 86400


def _message(mid, posted, *, unread=True):
    return mcs_contract.Message(
        message_id=mid, project_id=7, parent_id=None, sender_id=1,
        sender_name="synthetic", sender_type="staff", profession="", organization="",
        posted_at=datetime.fromtimestamp(posted, timezone.utc).isoformat(),
        body_html=f"SYNTHETIC-{mid}", body_state="full", is_unread=unread, reply_count=0)


def _patient(messages=()):
    patient = mcs_contract.UnreadPatient(
        project_id=7, project_type="medical", patient_name="synthetic patient",
        disease="d", station_name="s", url="u", messages=list(messages))
    patient.last_activity = NOW - 600
    return patient


class _Adapter:
    """MCS boundary: two unread posts already on the server before the import."""

    def set_deadline(self, _deadline):
        pass

    def list_projects(self):
        return [_patient()]

    def fetch_history(self, pid, since, max_pages=1, start_page=1):
        return mcs_contract.MessageBatch(
            [_message(1, NOW - 3600), _message(2, NOW - 7200)], pages=1, reached=True)


@pytest.fixture
def imported(tmp_path, monkeypatch):
    """Run the real init_data at NOW against a temporary ledger."""
    db = tmp_path / "data" / "ledger.db"
    db.parent.mkdir(mode=0o700)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"notify_max_age_h": 24}))
    monkeypatch.setattr(init_data, "CONF_PATH", str(config))
    monkeypatch.setattr(init_data, "DB", str(db))
    monkeypatch.setattr(init_data, "LOCKFILE", str(tmp_path / "run.lock"))
    monkeypatch.setattr(init_data, "MCSAdapter", lambda **kw: _Adapter())
    monkeypatch.setattr(sys, "argv", ["init_data.py", "--since", "1", "--delay", "0", "--pages", "1"])
    monkeypatch.setattr(init_data.time, "time", lambda: NOW)    # the time module itself
    return db, monkeypatch


@pytest.mark.parametrize("phase", ["first", "list_relogin", "history_relogin", "page_and_reply_errors"])
def test_fixed_import_rejects_a_different_account_before_resuming(imported, capsys, phase):
    import mcs_tenant
    db, monkeypatch = imported
    cfg = {"mcs_login_id": "synthetic", "mcs_account_user_id": 42}
    (db.parent.parent / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(mcs_tenant, "binding_required", lambda root: True)
    monkeypatch.setattr(mcs_tenant, "validate_config", lambda root, config: None)
    calls = []
    if phase == "page_and_reply_errors":
        from types import SimpleNamespace
        monkeypatch.setattr(init_data, "merge_full_replies", lambda *a, **kw: SimpleNamespace(
            error=mcs_contract.SessionExpired(), checkpoint_safe=False))

    class Adapter(_Adapter):
        def self_profile(self):
            calls.append("profile")
            return {"sender_id": 77 if phase == "first" or "login" in calls else 42}

        def list_projects(self):
            calls.append("list")
            if phase == "list_relogin":
                raise mcs_contract.SessionExpired()
            projects = super().list_projects()
            if phase == "page_and_reply_errors":
                second = _patient()
                second.project_id = 8
                projects.append(second)
            return projects

        def auto_login(self, **kwargs):
            calls.append("login")
            return "ok"

        def fetch_history(self, *args, **kwargs):
            calls.append("history")
            error = (mcs_contract.MCSError("network_error") if phase == "page_and_reply_errors"
                     else mcs_contract.SessionExpired())
            return mcs_contract.MessageBatch([], pages=0, reached=False, error=error)

    monkeypatch.setattr(init_data, "MCSAdapter", lambda **kw: Adapter())
    assert init_data.main() != 0
    expected = ["profile"]
    if phase != "first":
        expected.extend(["list"] + ([] if phase == "list_relogin" else ["history"]) + ["login", "profile"])
    assert calls == expected and "account_mismatch" in capsys.readouterr().out
    with closing(Ledger(str(db))) as store:
        assert store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
        assert store.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 0


@pytest.mark.parametrize("phase", ["first", "list_relogin", "history_relogin"])
def test_fixed_import_keeps_the_proof_failure_status_and_stops(imported, capsys, phase):
    import mcs_tenant

    db, monkeypatch = imported
    cfg = {"mcs_login_id": "synthetic", "mcs_account_user_id": 42}
    (db.parent.parent / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(mcs_tenant, "binding_required", lambda root: True)
    monkeypatch.setattr(mcs_tenant, "validate_config", lambda root, config: None)
    calls = []

    class Adapter(_Adapter):
        def self_profile(self):
            calls.append("profile")
            if phase == "first" or "login" in calls:
                raise mcs_contract.MCSError("http_error", "private synthetic detail", status=503)
            return {"sender_id": 42}

        def list_projects(self):
            calls.append("list")
            if phase == "list_relogin":
                raise mcs_contract.SessionExpired()
            second = _patient()
            second.project_id = 8
            return [_patient(), second]

        def auto_login(self, **kwargs):
            calls.append("login")
            return "ok"

        def fetch_history(self, *args, **kwargs):
            calls.append("history")
            return mcs_contract.MessageBatch([], pages=0, reached=False, error=mcs_contract.SessionExpired())

    monkeypatch.setattr(init_data, "MCSAdapter", lambda **kw: Adapter())
    assert init_data.main() == 1
    expected = ["profile"]
    if phase != "first":
        expected.extend(["list"] + (["history"] if phase == "history_relogin" else []) + ["login", "profile"])
    assert calls == expected
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    if phase == "history_relogin":
        assert result["errors"] == ["history 7: http_error(status=503)"]
        assert result["messages_new"] == 0
    else:
        assert result == {"ok": False, "error": "http_error(status=503)"}
    with closing(Ledger(str(db))) as store:
        assert store.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 0


def test_first_collection_after_init_data_announces_only_posts_after_the_import(imported, capsys):
    db, monkeypatch = imported
    assert init_data.main() == 0
    capsys.readouterr()
    with closing(Ledger(str(db))) as ledger:
        # The import registered the patient like discovery and queued nothing to send.
        cohort = initial_import_state.load(ledger.db, 7)
        assert cohort is not None and cohort["boundary_ts"] == NOW
        assert ledger.db.execute("SELECT COUNT(*) FROM notify_outbox").fetchone()[0] == 0
        # The first unread collection still reports the imported posts as unread.
        monkeypatch.setattr(init_data.time, "time", lambda: NOW + 600)
        ledger.save_patient(
            _patient([_message(1, NOW - 3600), _message(2, NOW - 7200), _message(3, NOW + 300)]),
            notify={"source": "unread"}, notify_max_age_s=DAY, observation_ts=NOW + 600)
        events = [(row[0], json.loads(row[1]).get("message_ids")) for row in ledger.db.execute(
            "SELECT kind,payload FROM notify_outbox ORDER BY event_id")]
    # Without the registration both imported posts were announced with the new one.
    assert events == [("new_messages", [3])]


def test_init_data_keeps_an_existing_row_without_a_cohort_unchanged(imported, capsys):
    db, _ = imported
    with closing(Ledger(str(db))) as ledger:
        ledger.ensure_patient(7)            # a row stored before initial-history cohorts existed
    assert init_data.main() == 0
    capsys.readouterr()
    with closing(Ledger(str(db))) as ledger:
        assert initial_import_state.load(ledger.db, 7) is None
        assert ledger.job_pending("history", 7) is None
