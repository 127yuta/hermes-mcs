"""Synthetic account proofs at the collection, relogin and cached-import boundaries."""
import base64
from contextlib import closing
import json
import sqlite3
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

import collection_diagnostics
import cross_lists
import ledger
import mcs_account
import mcs_adapter
import mcs_contract
import mcs_util
import project_metadata
import run_check
import session_recovery


@pytest.mark.parametrize("layout", ["missing", "single", "split", "broken", "invalid_id"])
@pytest.mark.parametrize("flags", [["--download-files", "--mark-read"], ["--jobs-only"]])
def test_scheduler_before_initial_setup_stops_without_login_or_delivery(tmp_path, monkeypatch, capsys, layout, flags):
    import cloud_policy
    import config_edit
    import host_clock
    import mcs_tenant
    import provider_settings
    import tenant_database
    import tenant_enrollment
    import tenant_record
    from run_check_stage_testkit import _point_run_check_at

    data = _point_run_check_at(tmp_path, monkeypatch)
    monkeypatch.setattr(host_clock, "read_only_query", lambda *a, **kw: None)
    monkeypatch.setattr(tenant_record, "device_directory", lambda root: tmp_path / "device")
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    config = tmp_path / "config.json"
    monkeypatch.setattr(run_check, "CONF_PATH", str(config))
    if layout == "broken":
        config.write_text("{")
    elif layout == "invalid_id":
        config.write_text(json.dumps({"mcs_account_user_id": False}))
    elif layout != "missing":
        tmp_path.chmod(0o700)
        data.chmod(0o700)
        common = {"runtime_mode": "standalone", "install_args": []}
        config.write_text(json.dumps(common))
        config.chmod(0o600)
        owners = {model: name for name, model in cloud_policy.PROVIDERS.items()}
        with config_edit._edit_lock(config) as fd:
            previous = provider_settings.read(tmp_path, model_owners=owners)
            provider_settings.bootstrap_locked(tmp_path, previous["snapshot"], common,
                                               model_owners=owners, lock_fd=fd, single=layout == "single")
        assert run_check._config().get("runtime_mode") == "standalone"

    def forbidden(*args, **kwargs):
        pytest.fail("scheduled work before the initial account was configured")

    adapter = SimpleNamespace(set_deadline=lambda deadline: None, auto_login=forbidden,
                              self_profile=forbidden, _token="synthetic-session")
    monkeypatch.setattr(run_check, "MCSAdapter", lambda **kw: adapter)
    monkeypatch.setattr(run_check.semantic_policy, "runtime_key_present", lambda cfg, root: False)
    monkeypatch.setattr(run_check.local_backup, "backup_overdue", lambda: False)
    monkeypatch.setattr(run_check, "_rotate_logs", lambda result: None)
    for name in ("_drain_human_commands", "_drain_tick_commands", "_run_stage", "_flush_notifications"):
        monkeypatch.setattr(run_check, name, forbidden)
    monkeypatch.setattr(session_recovery, "queue_run_alert", forbidden)
    monkeypatch.setattr(sys, "argv", ["run_check", "--json", *flags])
    assert run_check._main() == 1
    raw = capsys.readouterr().out
    assert adapter._token not in raw and "_initial_account_wait" not in raw
    result = json.loads(raw)
    assert result["collection_skipped"] == "account_unverified"
    assert result["tenant_session_verified"] is False and "relogin_attempts" not in result
    health = json.loads((data / "health.json").read_text())
    assert health["overall"] == health["run_status"] == "failed"
    assert health["run"]["stop"] == {"stage": "account", "category": "login"}
    assert health["unread_at"] is None and health["last_ok_at"] is None
    expected = ["account_unverified"]
    if layout == "broken":
        expected.insert(0, "config: config_unreadable")
    assert health["errors"] == result["errors"] == expected
    assert health["collection_diagnostics"]["errors"]["total"] == len(expected)

    configured = {"mcs_login_id": "synthetic-login", "homecare": {"modules": ["pharmacy"]}}
    with closing(sqlite3.connect((data / "ledger.db").as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT 1 FROM notify_outbox").fetchone() is None
        kind = "deep" if "--jobs-only" in flags else "tick"
        error = "account_unverified" if layout in ("broken", "invalid_id") else tenant_database.INITIAL_ACCOUNT_WAIT
        assert db.execute("SELECT run_id,kind,status,error FROM runs").fetchall() == [
            (result["run_id"], kind, "failed", error)]
        if layout in ("broken", "invalid_id"):
            with pytest.raises(mcs_tenant.TenantError):
                mcs_tenant.preflight(tmp_path, {}, configured)
            assert not mcs_tenant.registration_started(tmp_path)
            return
        assert mcs_tenant.should_enroll(tmp_path, {}, configured)
        mcs_tenant.preflight(tmp_path, {}, configured)
        tenant_enrollment.enroll(tmp_path, configured)
        assert tenant_database.verify(db, "ledger", mcs_tenant.tenant_id(tmp_path))
        with pytest.raises(mcs_tenant.TenantError):
            tenant_enrollment.enroll(tmp_path, {"mcs_login_id": "other-login"})


@pytest.mark.parametrize("cfg,expected", [
    ({}, False), ({"mcs_login_id": "  "}, False), ({"mcs_login_id": True}, False),
    ({"mcs_account_user_id": False}, False), ({"stamps": {"account_user_id": 0}}, False),
    ({"mcs_login_id": "synthetic-login"}, True),
    ({"mcs_account_user_id": 42}, True), ({"stamps": {"account_user_id": 42}}, True),
    ({"mcs_account_user_id": 42, "stamps": {"account_user_id": 42}}, True),
])
def test_legacy_collection_needs_a_login_or_an_account_id(tmp_path, monkeypatch, cfg, expected):
    monkeypatch.setattr(run_check, "HOME", str(tmp_path))
    seen = []
    adapter = SimpleNamespace(self_profile=lambda: seen.append("profile") or {"sender_id": 42})
    result = {"errors": []}
    assert run_check._collection_account_ok(adapter, cfg, result) is expected
    assert seen == (["profile"] if mcs_account.account_user_id(cfg) else [])
    if expected:
        assert "tenant_session_verified" not in result
    else:
        assert result["tenant_session_verified"] is False


@pytest.mark.parametrize("when", ["before", "during"])
def test_missing_account_stops_relogin_before_chrome_or_replay(tmp_path, monkeypatch, when):
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    cfg = {"mcs_login_id": "synthetic-login"} if when == "during" else {}
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: dict(cfg))
    calls = []

    def login(**kwargs):
        calls.append("login")
        cfg.clear()
        return "ok"

    def expired():
        calls.append("stage")
        raise mcs_contract.SessionExpired()

    store = SimpleNamespace(db=SimpleNamespace(in_transaction=False),
                            outbox_add=lambda *a: pytest.fail("unexpected recovery notice"))
    result = {"errors": []}
    with pytest.raises(mcs_contract.SessionExpired, match="auto_login=account_unverified"):
        session_recovery.with_relogin(SimpleNamespace(auto_login=login), store, result, "unread", expired)
    assert result["tenant_session_verified"] is False
    assert calls == (["stage", "login"] if when == "during" else ["stage"])
    assert len(result["relogin_attempts"]) == calls.count("login")
    assert "synthetic-login" not in json.dumps(result)


@pytest.fixture
def fixed(tmp_path, monkeypatch):
    import mcs_tenant
    cfg = {"mcs_login_id": "synthetic", "mcs_account_user_id": 42, "clinical_metadata": True}
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(run_check, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_tenant, "binding_required", lambda root: root == str(tmp_path))
    monkeypatch.setattr(mcs_tenant, "validate_config", lambda root, config: None)
    monkeypatch.setattr(mcs_util, "load_config_marked", lambda: cfg)
    monkeypatch.setattr(mcs_util, "load_config_checked", lambda path: cfg)
    return cfg


@pytest.mark.parametrize("case", ["missing", "unknown", "error", "mismatch", "corrupt", "changed"])
def test_fixed_account_failure_blocks_all_stages_and_failed_run_flush(fixed, case, monkeypatch):
    import mcs_tenant
    seen = []

    def invalid(*args):
        raise ValueError("synthetic")

    if case == "missing":
        fixed.pop("mcs_account_user_id")
    elif case == "corrupt":
        monkeypatch.setattr(mcs_tenant, "binding_required", invalid)
    elif case == "changed":
        monkeypatch.setattr(mcs_tenant, "validate_config", invalid)

    def profile():
        seen.append("profile")
        if case == "error":
            raise RuntimeError("private synthetic detail")
        return {"sender_id": 77 if case == "mismatch" else None}

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected collection or delivery")

    for name in ("_drain_human_commands", "_drain_tick_commands", "_run_stage", "_flush_notifications"):
        monkeypatch.setattr(run_check, name, forbidden)
    monkeypatch.setattr(session_recovery, "queue_run_alert", forbidden)
    store = SimpleNamespace(db=SimpleNamespace(in_transaction=False), finish_run=lambda *args: None)
    args = SimpleNamespace(no_notify=False)
    result = {"errors": []}
    with pytest.raises(mcs_contract.MCSError) as error:
        run_check._collect_or_drain(SimpleNamespace(self_profile=profile), store, args,
                                    fixed, result, 300, 1, False, None)
    reason = "account_mismatch" if case == "mismatch" else "account_unverified"
    assert result["collection_skipped"] == error.value.kind == reason
    run_check._fail_run(store, args, result, 1, "failed", error.value, reason, 300, "run_failed")
    assert result["stop"] == {"stage": "account", "category": "login"}
    assert seen == ([] if case in ("missing", "corrupt", "changed") else ["profile"])
    assert "private synthetic detail" not in json.dumps(result)


@pytest.mark.parametrize("phase", ["first", "expired_first", "stage", "run"])
@pytest.mark.parametrize("kind,status,category", [
    ("network_error", None, "network"), ("http_error", 429, "rate_limit"),
    ("http_error", 503, "server"), ("bootstrap_error", None, "browser"),
    ("forbidden", 403, "permission"), ("deadline_exceeded", None, "deadline"),
])
def test_required_account_failure_preserves_the_cause_and_stops_before_delivery(
        fixed, monkeypatch, phase, kind, status, category):
    calls = []

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected side effect")

    def get(path, *, extend_session):
        assert path == "/users/self" and not extend_session
        calls.append("profile")
        if phase != "first" and "login" not in calls:
            if phase == "expired_first":
                raise mcs_contract.SessionExpired()
            return {"id": 42, "last_name": "synthetic"}
        raise mcs_contract.MCSError(kind, "private synthetic detail", status, retryable=True)

    def stage():
        calls.append("stage")
        raise mcs_contract.SessionExpired()

    adapter = mcs_adapter.MCSAdapter(worker=forbidden)
    monkeypatch.setattr(adapter, "_get", get)  # exercise the real self_profile wrapper
    monkeypatch.setattr(adapter, "auto_login", lambda **kw: calls.append("login") or "ok")
    store = SimpleNamespace(db=SimpleNamespace(in_transaction=False), outbox_add=forbidden,
                            finish_run=lambda *args: calls.append("finished"))
    for name in ("_drain_human_commands", "_drain_tick_commands", "_run_stage", "_flush_notifications"):
        monkeypatch.setattr(run_check, name, forbidden)
    monkeypatch.setattr(session_recovery, "queue_run_alert", forbidden)
    monkeypatch.setattr(run_check, "_record_failure", lambda ledger, result, status, run, cfg, code: (status, code))
    result = {"errors": [], "run_id": 1}
    args = SimpleNamespace(no_notify=False)
    if phase in ("stage", "run"):
        assert run_check._collection_account_ok(adapter, fixed, result)
    if phase == "run":
        error = mcs_contract.SessionExpired()
    else:
        with pytest.raises(mcs_contract.MCSError) as caught:
            if phase == "stage":
                session_recovery.with_relogin(adapter, store, result, "history_jobs", stage)
            else:
                run_check._collect_or_drain(adapter, store, args, fixed, result, 300, 1, False, None)
        error = caught.value
        assert (error.kind, error.status, error.retryable) == (kind, status, True)
    assert run_check._acquisition_failure(adapter, store, args, result, 1, fixed, 300, error) == ("failed", 1)
    code = f"{kind}(status={status})" if status else kind
    assert result["errors"] == [code]
    assert collection_diagnostics.login_codes(result["errors"]) == frozenset()
    assert result["stop"] == {"stage": "account", "category": category}
    assert result["tenant_session_verified"] is False and result["collection_account_check"] == "unverified"
    assert calls == (["profile"] + (["stage"] if phase == "stage" else [])
                     + ([] if phase == "first" else ["login", "profile"]) + ["finished"])
    if phase != "first":
        assert len(result["relogin_attempts"]) == 1
        assert result["relogin_attempts"][0]["state"] == "failed"
        assert result["relogin_attempts"][0]["detail"] == code
    assert "private synthetic detail" not in json.dumps(result)


def test_optional_and_cached_checks_keep_their_unknown_verdict(fixed, tmp_path):
    def profile(**kwargs):
        raise mcs_contract.MCSError("network_error")

    adapter = SimpleNamespace(self_profile=profile)
    assert mcs_account.session_account_ok(adapter, fixed) is None
    assert mcs_account.tenant_session_check(adapter, fixed, root=str(tmp_path), cached_only=True) == "unverified"
    with pytest.raises(mcs_contract.MCSError, match="network_error"):
        mcs_account.tenant_session_check(adapter, fixed, root=str(tmp_path))


@pytest.mark.parametrize("after", [42, 77, None, "expired", "removed"])
def test_expiry_at_first_proof_rechecks_once_before_any_replay(fixed, monkeypatch, after):
    import mcs_tenant
    seen = []

    def profile():
        seen.append("profile")
        if len(seen) == 1 or after == "expired":
            raise mcs_contract.SessionExpired()
        return {"sender_id": after}

    def login(**kwargs):
        seen.append("login")
        if after == "removed":
            monkeypatch.setattr(mcs_tenant, "binding_required", lambda root: False)
        return "ok"

    adapter = SimpleNamespace(self_profile=profile, auto_login=login, _token="synthetic-session")
    store = SimpleNamespace(db=SimpleNamespace(in_transaction=False),
                            outbox_add=lambda kind, *a: seen.append(kind))
    result = {"errors": [], "run_id": 1}
    monkeypatch.setattr(run_check, "_run_stage", lambda result, name, *a, **kw: seen.append(name))
    monkeypatch.setattr(run_check, "_drain_tick_commands", lambda *a: seen.append("commands"))
    monkeypatch.setattr(run_check, "_drain_after_jobs", lambda *a: None)
    args = (adapter, store, SimpleNamespace(), fixed, result, 300, 1, False, None)
    if after == 42:
        assert run_check._collect_or_drain(*args) == adapter._token
        assert seen == ["profile", "login", "profile", "session_recovered",
                        "commands", "fetch", "periodic_summary_prejobs", "jobs"]
    else:
        with pytest.raises(mcs_contract.SessionExpired, match="auto_login=account_"):
            run_check._collect_or_drain(*args)
        assert seen == (["profile", "login"] if after == "removed" else ["profile", "login", "profile"])
    assert len(result["relogin_attempts"]) == 1
    assert result["tenant_session_verified"] is (after == 42)
    assert adapter._token not in json.dumps(result)


def test_proven_account_is_not_assumed_after_mid_stage_relogin(fixed):
    seen = []
    adapter = SimpleNamespace(self_profile=lambda: {"sender_id": 42}, auto_login=lambda **kw: "ok")
    store = SimpleNamespace(db=SimpleNamespace(in_transaction=False),
                            outbox_add=lambda *a: pytest.fail("false recovery"))
    result = {"errors": [], "run_id": 1}
    assert run_check._collection_account_ok(adapter, fixed, result)

    def stage():
        seen.append("attempt")
        adapter.self_profile = lambda: {"sender_id": None}
        raise mcs_contract.SessionExpired()

    with pytest.raises(mcs_contract.SessionExpired, match="auto_login=account_unverified"):
        session_recovery.with_relogin(adapter, store, result, "history_jobs", stage)
    assert seen == ["attempt"] and result["tenant_session_verified"] is False


@pytest.mark.parametrize("outcome,no_notify", [
    ("expired", False), ("stage_owned", False), ("mismatch", False),
    ("network", False), ("network", True),
])
def test_expired_replay_revokes_delivery_proof_without_another_login(
        fixed, monkeypatch, outcome, no_notify):
    seen = []

    def profile():
        seen.append("profile")
        return {"sender_id": 77 if outcome == "mismatch" and "login" in seen else 42}

    def stage():
        seen.append("stage")
        if outcome == "stage_owned":
            raise mcs_contract.SessionExpired("auto_login=manual_required")
        if "login" not in seen or outcome == "expired":
            raise mcs_contract.SessionExpired(status=403)
        raise mcs_contract.MCSError("network_error")

    adapter = SimpleNamespace(self_profile=profile, auto_login=lambda **kw: seen.append("login") or "ok")
    store = SimpleNamespace(db=SimpleNamespace(in_transaction=False),
                            finish_run=lambda *a: seen.append("finished"),
                            outbox_add=lambda kind, *a: seen.append(kind))
    monkeypatch.setattr(session_recovery, "queue_run_alert", lambda *a, **kw: seen.append("alert"))
    monkeypatch.setattr(run_check, "_flush_notifications", lambda *a: seen.append("flush"))
    result = {"errors": [], "run_id": 1}
    assert run_check._collection_account_ok(adapter, fixed, result)
    with pytest.raises(mcs_contract.MCSError) as error:
        session_recovery.with_relogin(adapter, store, result, "history_jobs", stage)
    valid = outcome == "network"
    assert error.value.kind == ("network_error" if valid else "session_expired")
    assert result["tenant_session_verified"] is valid
    assert result["collection_account_check"] == (
        "matched" if valid else "mismatch" if outcome == "mismatch" else "unverified")
    assert seen.count("login") == (0 if outcome == "stage_owned" else 1)
    assert seen.count("profile") == 1 + seen.count("login")
    assert seen.count("stage") == (2 if outcome in ("expired", "network") else 1)
    if outcome == "expired":
        assert error.value.detail == "auto_login=ok_then_expired"
    run_check._fail_run(store, SimpleNamespace(no_notify=no_notify), result, 1,
                        "failed" if valid else "session_expired", error.value,
                        mcs_contract.describe_error(error.value), 300, "run_failed" if valid else "session")
    assert seen[seen.index("finished") + 1:] == (
        [] if not valid else ["alert"] if no_notify else ["alert", "flush"])


def test_early_failure_holds_notifications_before_the_first_check(fixed, monkeypatch):
    store = SimpleNamespace(db=SimpleNamespace(in_transaction=False), finish_run=lambda *args: None)
    monkeypatch.setattr(run_check, "_flush_notifications", lambda *args: pytest.fail("pending delivery"))
    monkeypatch.setattr(session_recovery, "queue_run_alert", lambda *a, **kw: pytest.fail("early alert"))
    run_check._fail_run(store, SimpleNamespace(no_notify=False), {"errors": []}, 1, "failed",
                        ValueError(), "config_unreadable", 300, "run_failed")


@pytest.mark.parametrize("status", [200, 403, 429, 503])
@pytest.mark.parametrize("entry", ["cross", "metadata"])
def test_manual_sync_checks_cached_identity_once_with_no_login_or_probes(
        fixed, tmp_path, monkeypatch, capsys, status, entry):
    calls = []

    def wire(request, **kwargs):
        path = urlsplit(request["url"])
        calls.append((request["method"], path.path, path.query))
        body = json.dumps({"id": 42, "last_name": "synthetic"}).encode()
        return {"status": status, "headers": {}, "body": base64.b64encode(body).decode()}

    client = mcs_adapter.MCSAdapter(worker=wire)
    monkeypatch.setattr(client, "_read_cache", lambda: "synthetic-session")
    monkeypatch.setattr(mcs_adapter, "MCSAdapter", lambda **kw: client)
    monkeypatch.setattr(ledger, "Ledger", lambda db: SimpleNamespace(close=lambda: None))
    database = tmp_path / "data" / "ledger.db"
    database.parent.mkdir()
    database.touch()
    args = ["--database", str(database), "--read-only-get", "--token-cache", str(tmp_path / "cache")]
    synced = []

    def sync(*args, **kwargs):
        synced.append(True)
        return {"state": "complete"}

    if entry == "cross":
        monkeypatch.setattr(cross_lists, "sync_cross_list", sync)
        code = cross_lists.main([*args, "--dataset", "mentioned"])
    else:
        monkeypatch.setattr(project_metadata, "sync_metadata", sync)
        code = project_metadata.main(["sync", *args, "--project-id", "1", "--dataset", "medication_periods"])
    assert calls == [("GET", "/api/v2t/users/self", "no_extend_session=1")]
    assert synced == ([True] if status == 200 else [])
    assert code == (0 if status == 200 else 1)
    assert "synthetic" not in capsys.readouterr().out


def test_cached_proof_never_bootstraps_an_absent_session(fixed, tmp_path):
    client = mcs_adapter.MCSAdapter(worker=lambda *a, **kw: pytest.fail("unexpected request"))
    assert mcs_account.tenant_session_check(
        client, fixed, root=str(tmp_path), cached_only=True) == "unverified"


@pytest.mark.parametrize("entry", ["cross", "metadata"])
def test_manual_import_never_switches_to_the_requested_database_owner(
        fixed, tmp_path, monkeypatch, capsys, entry):
    import mcs_tenant
    import writer_lock
    foreign = tmp_path / "foreign" / "data" / "ledger.db"
    foreign.parent.mkdir(parents=True)
    foreign.touch()

    def reject(root, path):
        assert root == str(tmp_path) and path == str(foreign)
        raise mcs_tenant.TenantError("synthetic")

    monkeypatch.setattr(mcs_tenant, "validate_database_path", reject)
    monkeypatch.setattr(writer_lock, "acquire_run_lock", lambda path: pytest.fail("foreign writer lock"))
    args = ["--database", str(foreign), "--read-only-get", "--token-cache", str(tmp_path / "cache")]
    if entry == "cross":
        assert cross_lists.main([*args, "--dataset", "mentioned"]) == 1
    else:
        assert project_metadata.main(["sync", *args, "--project-id", "1", "--dataset", "medication_periods"]) == 1
    assert json.loads(capsys.readouterr().out) == {"state": "held", "reason": "tenant_database_mismatch"}
