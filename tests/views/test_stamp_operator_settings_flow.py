"""Exercise resident stamp permissions through the HTTP handler and persistent settings."""
from contextlib import closing
import json
import sqlite3
import uuid

import pytest

import homecare_store
import mcs_util
from local_chat_ops_testkit import call, env as env  # noqa: F401

PATH = "/api/hc/stamp-operators"


@pytest.fixture
def flow(env, tmp_path, monkeypatch):
    env.server.read_only = False
    env.config = tmp_path / "config.json"
    env.config.write_text(json.dumps({
        "mcs_login_id": "synthetic-login", "notify_target": "local",
        "runtime_mode": "standalone", "mcs_account_user_id": 987654,
        "stamps": {"enabled": False, "operators": ["discord:synthetic"]},
    }))
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    monkeypatch.setattr(mcs_util, "CONF_PATH", str(env.config))
    env.original_homecare = env.server.homecare
    env.server.homecare = homecare_store.default_path(tmp_path)
    with closing(sqlite3.connect(env.original_homecare)) as source, closing(sqlite3.connect(env.server.homecare)) as dst:
        source.backup(dst)
    return env


def view(flow):
    status, raw = call(flow.server, "GET", PATH, cookie=flow.cookie)
    assert status == 200, raw
    return json.loads(raw)


def approval(flow):
    current = view(flow)
    return dict(staff_id=current["operators"][0]["staff_id"], allowed=True, version=current["version"],
                command_id=str(uuid.uuid4()), reason="synthetic approval", confirm_human=True)


def submit(flow, body, **kwargs):
    return call(flow.server, "POST", PATH, body, cookie=flow.cookie, **kwargs)


def receipts(flow):
    with closing(sqlite3.connect(flow.live)) as db:
        return {key: json.loads(raw) for key, raw in db.execute(
            "SELECT command_id, receipt_json FROM command_receipts")}


def drain(flow):
    import command_drain
    import ledger
    store = ledger.Ledger(str(flow.live))
    try:
        result = {"errors": []}
        command_drain.drain_commands(store, result, str(flow.inbox))
        assert not result["errors"]
    finally:
        store.close()


def test_grant_reload_replay_and_revoke(flow):
    body = approval(flow)
    actor = f"homecare:{body['staff_id']}"
    for allowed in (True, False):
        body = dict(body, allowed=allowed, command_id=str(uuid.uuid4()))
        status, raw = submit(flow, body)
        assert status == 200, raw
        answer = json.loads(raw)
        assert answer["outcome"] == "queued"
        assert answer["command_id"] == body["command_id"]
        assert answer["payload_hash"]
        assert body["command_id"] not in receipts(flow)
        drain(flow)
        saved = receipts(flow)[body["command_id"]]
        assert saved["cmd"] == "ops.settings_apply"
        assert saved["actor"] == actor
        assert saved["reason"] == body["reason"]
        assert saved["outcome"] == "applied"
        assert saved["settings_apply"]["keys"] == ["stamps.operators"]
        assert submit(flow, body)[0] == 409
        assert len(receipts(flow)) == (1 if allowed else 2)
        expected = ["discord:synthetic"] + ([actor] if allowed else [])
        assert json.loads(flow.config.read_text())["stamps"] == {"enabled": False, "operators": expected}
        current = view(flow)
        assert current["operators"][0]["allowed"] is allowed
        assert current["version"] != body["version"]
        body["version"] = current["version"]


def test_reject_changed_settings_and_non_admin(flow):
    body = approval(flow)
    assert submit(flow, body, csrf="invalid")[0] == 403
    cfg = json.loads(flow.config.read_text())
    cfg["mcs_account_user_id"] += 1
    flow.config.write_text(json.dumps(cfg))
    assert submit(flow, body)[0] == 409
    body = approval(flow)
    with closing(sqlite3.connect(flow.server.homecare, isolation_level=None)) as db:
        db.execute("UPDATE staff SET admin=0")
    assert call(flow.server, "GET", PATH, cookie=flow.cookie)[0] == 403
    assert submit(flow, body)[0] == 403
    assert not receipts(flow)
    assert json.loads(flow.config.read_text()) == cfg

def test_identical_staff_and_session_in_other_database_are_rejected(flow):
    body = approval(flow)
    flow.server.homecare = flow.original_homecare
    assert call(flow.server, "GET", PATH, cookie=flow.cookie)[0] == 403
    assert submit(flow, body)[0] == 403
    assert not receipts(flow)
