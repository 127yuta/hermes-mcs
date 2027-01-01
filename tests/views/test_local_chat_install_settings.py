"""Synthetic resident requests, authority changes and receipts for installation settings."""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest

import homecare_sessions
import homecare_store
import local_chat_install_settings as api
import mcs_local_chat as chat
import mcs_util
from local_chat_ops_testkit import call, env as env  # noqa: F401

PATH = "/api/hc/install-settings"
DICTIONARY = PATH + "?section=dictionary"


@pytest.fixture
def site(env, tmp_path, monkeypatch):
    env.server.read_only = False
    env.config = tmp_path / "config.json"
    env.config.write_text(json.dumps({
        "mcs_login_id": "private-synthetic-login", "notify_target": "slack:C11111111",
        "notify": {"card_thread": True},
    }))
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "CONF_PATH", str(env.config))
    env.other = env.server.homecare
    env.server.homecare = homecare_store.default_path(tmp_path)
    with closing(sqlite3.connect(env.other)) as original, closing(sqlite3.connect(env.server.homecare)) as db:
        original.backup(db)
    env.convert = Mock(return_value={"drug_map": None})
    monkeypatch.setattr(api.install_dictionary, "view", lambda cfg: {"revision": "b" * 64})
    monkeypatch.setattr(api.install_dictionary, "changes_for", env.convert)
    return env


def view(site, path=PATH):
    status, raw = call(site.server, "GET", path, cookie=site.cookie)
    assert status == 200, raw
    assert b"private-synthetic-login" not in raw and b"C11111111" not in raw
    return json.loads(raw)


def approval(site, *, dictionary=False):
    section = "dictionary" if dictionary else "notifications"
    data = view(site, DICTIONARY if dictionary else PATH)
    changes = ({"mode": "off", "revision": data["dictionary"]["revision"],
                "terms_confirmed": False, "policy_confirmed": False}
               if dictionary else {"notify.card_thread": False})
    return dict(section=section, changes=changes, version=data["version"],
                command_id=str(uuid.uuid4()), reason="合成の変更理由", confirm_human=True)


def submit(site, body, **kwargs):
    return call(site.server, "POST", PATH, body, cookie=site.cookie, **kwargs)


def test_install_type_is_read_only_and_does_not_fall_back_to_a_historical_module(site, monkeypatch):
    data = view(site)
    assert data["tenant_label"] == "薬局"
    assert not any(field["key"] == "tenant_label" for s in data["sections"] for field in s["fields"])
    import homecare_modules
    monkeypatch.setitem(api.homecare_catalog.AVAILABLE, "clinic", homecare_modules.Module("clinic", "合成診療"))
    monkeypatch.setattr(api.mcs_config, "INSTALLATION_MODULE", "clinic")
    assert view(site)["tenant_label"] == "合成診療"
    monkeypatch.setattr(api.mcs_config, "INSTALLATION_MODULE", "missing")
    assert call(site.server, "GET", PATH, cookie=site.cookie)[0] == 503


def test_settings_display_stops_when_the_module_configuration_is_unresolved(site):
    cfg = json.loads(site.config.read_text())
    cfg["homecare"] = {"modules": ["unknown"]}
    site.config.write_text(json.dumps(cfg))
    assert call(site.server, "GET", PATH, cookie=site.cookie)[0] == 503


def test_review_queue_apply_and_replay(site):
    data = view(site)
    assert set(data) == {"version", "sections", "tenant_label"}
    notifications = next(item for item in data["sections"] if item["id"] == "notifications")
    assert any(field["key"] == "notify.card_thread" and field["value"] is True for field in notifications["fields"])
    body = approval(site)
    state, cfg, meta = api.settings_ops.read_current()
    expected = api.settings_ops.approval_hash(state, cfg, meta)
    status, raw = submit(site, body)
    assert status == 200, raw
    queued, = site.inbox.glob("*.json")
    command = json.loads(queued.read_text())
    assert command == {"version": 1, "cmd": "ops.settings_apply", "command_id": body["command_id"],
                       "actor": f"homecare:{site.staff['staff_id']}", "human_confirmed": True,
                       "reason": body["reason"], "expected_config_hash": expected, "changes": body["changes"]}
    assert json.loads(raw) == {"outcome": "queued", "command_id": body["command_id"],
                              "payload_hash": mcs_util.payload_hash(command)}
    assert json.loads(site.config.read_text()) == cfg
    # Two copies in the inbox after a lost reply must yield just one approved operation.
    assert submit(site, body) == (status, raw)
    import command_drain
    import ledger
    with closing(ledger.Ledger(str(site.live))) as store:
        result = {"errors": []}
        command_drain.drain_commands(store, result, str(site.inbox))
        assert not result["errors"]
        receipt, = store.db.execute("SELECT receipt_json FROM command_receipts").fetchall()
        saved = json.loads(receipt[0])
        assert saved["outcome"] == "applied" and saved["actor"] == command["actor"]
        assert saved["reason"] == body["reason"]
    assert json.loads(site.config.read_text())["notify"]["card_thread"] is False
    assert view(site)["version"] != body["version"]
    assert submit(site, body)[0] == 409
    assert submit(site, approval(site))[0] == 409
    assert not list(site.inbox.glob("*.json"))


def test_resident_unrestricted_admin_only(site):
    body = approval(site, dictionary=True)
    server = site.server
    assert call(server, "GET", PATH)[0] == call(server, "POST", PATH, body)[0] == 403
    for field, value in (("homecare", site.other), ("allowed", {1}), ("read_only", True)):
        before = getattr(server, field)
        setattr(server, field, value)
        assert call(server, "GET", DICTIONARY, cookie=site.cookie)[0] == submit(site, body)[0] == 403
        setattr(server, field, before)
    with closing(sqlite3.connect(server.homecare, isolation_level=None)) as db:
        db.execute("UPDATE staff SET admin=0")
    assert call(server, "GET", PATH, cookie=site.cookie)[0] == submit(site, body)[0] == 403
    server.tailnet_host = None
    assert call(server, "GET", "/cap" + PATH, capability=True)[0] == 403
    assert call(server, "POST", "/cap" + PATH, body, capability=True)[0] == 403
    site.convert.assert_not_called()
    assert not list(site.inbox.glob("*.json"))


def test_exact_request_and_server_owned_fields(site):
    body = approval(site)
    for extra in ({"actor": "homecare:1"}, {"staff_id": 1}, {"admin": True}, {"confirm_human": 1},
                  {"reason": " "}, {"reason": "x" * 201}, {"command_id": "bad"}, {"version": None},
                  {"changes": []}, {"section": 1}):
        assert submit(site, dict(body, **extra))[0] == 400
    for key in ("notify_target", "mcs_login_id", "notify.password", "tenant", "install_args",
                "attachment_ocr.executable", "drug_map", "update.developers", "self_posts"):
        status, raw = submit(site, dict(body, changes={key: "private-synthetic-value"}))
        assert status == 400 and json.loads(raw) == {"error": "settings_invalid"}
    for query in ("?actor=1", "?section=notifications", "?section=dictionary&section=dictionary"):
        assert call(site.server, "GET", PATH + query, cookie=site.cookie)[0] == 400
        assert call(site.server, "POST", PATH + query, body, cookie=site.cookie)[0] == 400
    assert not list(site.inbox.glob("*.json"))


def test_reminder_needs_an_explicit_interval_and_configured_card_before_delivery(site):
    body = dict(approval(site), section="urgent")
    for changes, code in (
        ({"urgency_escalation.mode": "shadow"}, "settings_cooldown_required"),
        ({"urgency_escalation.mode": "on", "urgency_escalation.room_cooldown_min": 15},
         "settings_notification_not_configured"),
        ({"urgency_escalation.room_cooldown_min": 0}, "settings_invalid"),
    ):
        status, raw = submit(site, dict(body, changes=changes))
        assert status == 400 and json.loads(raw) == {"error": code}
    assert not list(site.inbox.glob("*.json"))


def test_review_follows_one_login_and_one_config(site, monkeypatch):
    body = approval(site, dictionary=True)
    assert submit(site, body, csrf="stale")[0] == 403
    with closing(homecare_store.connect(site.server.homecare, site.server.homecare_registry.modules)) as db:
        with homecare_store.transaction(db):
            site.cookie = homecare_sessions.create_session(db, site.staff["staff_id"], "nurse@example.invalid")
    assert submit(site, body)[0] == 409
    body = approval(site, dictionary=True)
    site.config.write_text(json.dumps(dict(json.loads(site.config.read_text()), self_posts=True)))
    assert submit(site, body)[0] == 409
    body = approval(site, dictionary=True)
    site.server.command_inbox = None
    assert submit(site, body)[0] == 503
    site.server.command_inbox = site.inbox
    monkeypatch.setattr(chat.ChatHandler, "_audit", lambda *a, **kw: False)
    assert call(site.server, "GET", DICTIONARY, cookie=site.cookie)[0] == submit(site, body)[0] == 503
    site.convert.assert_not_called()
    assert not list(site.inbox.glob("*.json"))


@pytest.mark.parametrize("code", ["settings_ocr_not_configured", "settings_notification_not_configured"])
def test_setup_prerequisites_are_reported_before_queueing(site, monkeypatch, code):
    body = approval(site)
    monkeypatch.setattr(api.install_settings, "changes_for", Mock(side_effect=ValueError(code)))
    status, raw = submit(site, body)
    assert status == 400 and json.loads(raw) == {"error": code}
    assert not list(site.inbox.glob("*.json"))


def test_rejects_before_enqueue_when_any_validation_fails(site, monkeypatch):
    body = approval(site)
    for module, function, result in (
            (api.mcs_requests, "validate", Mock(return_value="private-synthetic")),
            (api.settings_ops, "validated_state_and_view", Mock(side_effect=ValueError("private-synthetic"))),
            (api.config_edit, "tenant_problem", Mock(return_value="private-synthetic")),
            (api.mcs_config, "validate_config", Mock(return_value=(["private-synthetic"], [])))):
        with monkeypatch.context() as patch:
            patch.setattr(module, function, result)
            status, raw = submit(site, body)
            assert status == 400 and json.loads(raw) == {"error": "settings_invalid"}
            result.assert_called_once()
    assert not list(site.inbox.glob("*.json"))


@pytest.mark.parametrize("change, expected", [("none", 200), ("config", 409), ("admin", 403), ("session", 403)])
def test_dictionary_conversion_releases_staff_lock_and_rechecks(site, change, expected):
    pin = {"path": str(site.config.parent / "private-synthetic-map"), "sha256": "c" * 64}
    site.config.write_text(json.dumps(dict(json.loads(site.config.read_text()), drug_map=pin)))
    data = view(site, DICTIONARY)
    assert set(data) == {"version", "dictionary"} and data["dictionary"] == {"revision": "b" * 64}
    body = approval(site, dictionary=True)

    def convert(cfg, changes, actor):
        assert cfg["drug_map"] == pin and changes == body["changes"] and actor == f"homecare:{site.staff['staff_id']}"
        with closing(sqlite3.connect(site.server.homecare, timeout=0, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            if change == "admin":
                db.execute("UPDATE staff SET admin=0")
            elif change == "session":
                db.execute("UPDATE staff_sessions SET revoked_at=1")
            elif change == "config":
                site.config.write_text(json.dumps(dict(cfg, self_posts=True)))
            db.execute("COMMIT")
        return {"drug_map": None}

    site.convert.side_effect = convert
    status, raw = submit(site, body)
    assert status == expected and b"private-synthetic-map" not in raw
    site.convert.assert_called_once()
    assert len(list(site.inbox.glob("*.json"))) == int(expected == 200)


@pytest.mark.parametrize("error, expected", [(ValueError("private-synthetic"), 400),
                                            (RuntimeError("settings_changed"), 409),
                                            (OSError("private-synthetic"), 503), (None, 409)])
def test_dictionary_failures_are_fixed_and_not_queued(site, error, expected):
    site.convert.side_effect = error
    site.convert.return_value = {}
    status, raw = submit(site, approval(site, dictionary=True))
    assert status == expected and b"private-synthetic" not in raw
    assert not list(site.inbox.glob("*.json"))


def test_shared_browser_lock_and_member_identity(monkeypatch):
    handler = Mock(user={"staff_id": 1, "admin": True}, verified_peer=SimpleNamespace(login="synthetic"))
    handler._cookie_header.return_value = f"{api.admin.hc.SESSION_COOKIE}=synthetic"
    monkeypatch.setattr(api.admin.homecare_devices, "policy", lambda db, peer: SimpleNamespace(shared=True))
    resolve = Mock(return_value={"staff_id": 2, "admin": True})
    monkeypatch.setattr(homecare_sessions, "resolve", resolve)
    assert not api.admin.current(handler, None)
    resolve.assert_not_called()
    monkeypatch.setattr(api.admin.hc, "_shared_unlocked", lambda header, cookie: True)
    assert not api.admin.current(handler, None)
    resolve.assert_called_once_with(None, "synthetic", "synthetic", peer=handler.verified_peer)


def test_queue_wait_rechecks_admin(site, monkeypatch):
    body = approval(site)
    enqueue = api.mcs_requests.enqueue

    def queue(req, directory, *, authorized):
        with closing(sqlite3.connect(site.server.homecare, isolation_level=None, timeout=0)) as db:
            db.execute("UPDATE staff SET admin=0")
        return enqueue(req, directory, authorized=authorized)

    monkeypatch.setattr(api.mcs_requests, "enqueue", queue)
    assert submit(site, body)[0] == 403
    assert not list(site.inbox.glob("*.json"))
