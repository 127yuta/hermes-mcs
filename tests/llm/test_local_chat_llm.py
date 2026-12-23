"""Office-only activity, saved key state and effective provider routing on a synthetic installation."""
from contextlib import closing, nullcontext
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import cloud_llm_status as cloud
import cloud_policy
import local_chat_llm as screen
import mcs_local_chat
import mcs_util
import operational_status

NOW = 1_800_000_000
PRIVATE = "synthetic-never-return"


@pytest.fixture
def office(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(mcs_util, "HOME", str(root))
    monkeypatch.setattr(screen.time, "time", lambda: NOW)
    (root / "config.json").write_text("{}")
    data = root / "data"
    data.mkdir()
    server = SimpleNamespace(tailnet_host="board.invalid", access_log_dir=data, allowed=None,
                             read_only=False, homecare=data / "homecare.db",
                             snapshot=data / "snapshots" / "ledger-snapshot.db")
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind, project_id, message_id, "
                   "content, model, meta, created_at)")
        view = SimpleNamespace(db=db, meta={"generated_at": NOW - 10})
        handler = SimpleNamespace(server=server, user={"admin": True}, _audit=Mock(return_value=True),
                                  _send=Mock(), _json=Mock(), _error=Mock(), _view=Mock(return_value=nullcontext(view)))
        yield handler, view, root


def _read(handler):
    handler._json.reset_mock()
    screen.status(handler, {})
    code, result = handler._json.call_args.args
    assert code == 200 and PRIVATE not in json.dumps(result)
    return result


def test_status_distinguishes_response_current_key_and_provider_stop(office):
    handler, view, root = office
    env = root / ".env"
    env.write_text("MCS_OPENAI_API_KEY=" + PRIVATE + "\n")
    env.chmod(0o600)
    at = NOW - 360
    counts = {"responded": 2, "failed": 1, "not_sent": 0, "unknown": 0,
              "last_at": at - 5, "last_response_at": at - 60, "raw": PRIVATE}
    block = {"window_s": 86400, "status": "partial", "counted_at": at, "activity": counts}
    data = root / "data"
    (data / "health.json").write_text(json.dumps({"overall": "ok", "at": NOW, "llm_calls_24h": block}))
    (data / "llm_health.json").write_text(json.dumps({"last_success": at - 60, "down_since": at - 5, "message": PRIVATE}))
    assert "local_activity" not in operational_status.stored_status(root, {}, now=NOW)
    for name, result, seconds in (("anthropic", "http_200", 100), ("openai", "timeout", 120),
                                   ("openai", "not_sent", 15), ("openai", "http_200", 1),
                                   ("openai", "http_429", 90_000)):
        view.db.execute("INSERT INTO artifacts(kind,model,meta,created_at) VALUES('cloud_usage_result',?,?,?)",
                        (cloud_policy.PROVIDERS[name], json.dumps({"http_class": result, "raw": PRIVATE}), NOW - seconds))
    view.db.execute("INSERT INTO artifacts(kind,model,content,created_at) "
                    "VALUES('cloud_provider_stop','anthropic',?,?)",
                    (json.dumps({"failure_class": "auth_error", "open_until": 1e30}), NOW - 70))
    view.db.execute("PRAGMA query_only=ON")
    result = _read(handler)
    assert result["endpoint"] == {"last_success": at - 60, "down_since": at - 5}
    assert result["local"]["partial"] and result["local"]["counts"]["responded"] == 2
    assert result["cloud"]["counts"] == {"responded": 1, "not_sent": 1, "failed": 1, "unknown": 0,
                                          "last_at": NOW - 15, "last_response_at": NOW - 100}
    assert result["keys"] == {"anthropic": "missing", "openai": "saved"}
    assert result["policy"]["providers"] == ["openai"]
    assert result["stops"] == {"anthropic": "auth_error"}
    assert result["cloud"]["providers"]["anthropic"]["responded"] == 1
    assert result["cloud"]["providers"]["openai"]["responded"] == 0
    assert PRIVATE not in str(handler._audit.call_args_list)


def test_unknown_counts_must_not_look_like_zero_or_turn_off_key_reporting(office):
    handler, view, root = office
    view.db.execute("DROP TABLE artifacts")
    env = root / ".env"
    env.write_text("MCS_OPENAI_API_KEY=" + PRIVATE + "\n")
    env.chmod(0o644)
    result = _read(handler)
    assert result["cloud"] is result["stops"] is result["local"] is None
    assert result["keys"]["openai"] == "invalid"
    env.chmod(0o600)
    handler._view.side_effect = OSError(PRIVATE)
    (root / "config.json").write_text('{"cloud_llm":{"mode":"off"}}')
    result = _read(handler)
    assert result["policy"]["state"] == "off" and not result["policy"]["providers"]
    assert result["keys"]["openai"] == "saved" and result["cloud"] is None
    (root / "config.json").write_text("invalid")
    assert _read(handler)["policy"] is None


def test_review_and_scope_follow_send_configuration():
    pending = {"state": "pending", "auto_enable": False}
    assert cloud.destinations({}, {"openai"}, pending, NOW)["state"] == "review"
    allowed = {"state": "acknowledged", "acknowledged": {"services": ["openai"]}}
    assert cloud.destinations({}, set(cloud.PROVIDERS), allowed, NOW)["providers"] == ["openai"]
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [30], "exclude_project_ids": [30]}}
    report = cloud.destinations(cfg, {"openai"}, allowed, NOW)
    assert report["state"] == "no_scope" and report["providers"] == []


@pytest.mark.parametrize("semantic,count", [
    ({"mode": "off"}, 0), ({"mode": "assist"}, 0), ({"judge": "local"}, 0),
    ({"project_ids": [2, 4]}, 0), ({"project_ids": [1, 2, 4]}, 1), ({}, 2)])
def test_semantic_route_requires_an_enabled_mode_and_shared_scope(semantic, count):
    review = {"state": "not_required", "auto_enable": True}
    budget = {"daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 22}
    cfg = {"cloud_llm": {"provider": "anthropic", "provider_budgets": {"anthropic": budget},
                         "routes": ["semantic_backlog"], "project_ids": [1, 2, 3], "exclude_project_ids": [2]},
           "semantic": semantic}
    result = cloud.destinations(cfg, {"anthropic"}, review, NOW)
    assert result["routes"] == (["semantic_backlog"] if count else [])
    assert result["providers"] == (["anthropic"] if count else [])
    assert result["semantic_count"] == (count or None)


@pytest.mark.parametrize("scope,expected", [({}, None), ({"project_ids": [41]}, 1)])
def test_missing_current_key_blocks_resume_but_allows_a_running_unit_to_check_its_pin(scope, expected):
    review = {"state": "not_required", "auto_enable": True}
    cfg = {"cloud_llm": {"provider": "anthropic", **scope}}
    result = cloud.destinations(cfg, {"openai"}, review, NOW)
    assert result["providers"] == result["continuing"] == []
    assert result["in_flight_only"] == ["openai"]
    assert result["scope_count"] == expected
    denied = {"state": "acknowledged", "acknowledged": {"services": ["anthropic"]}}
    blocked = cloud.destinations(cfg, {"openai"}, denied, NOW)
    assert blocked["continuing"] == blocked["in_flight_only"] == []
    for stop in ({"mode": "off"}, {"daily_cost_limit_usd": 0}, {"project_ids": []},
                 {"routes": ["reextract"]}, {"mode": "shadow", "project_ids": [41]}):
        stopped = {"cloud_llm": {**cfg["cloud_llm"], **stop}}
        blocked = cloud.destinations(stopped, {"openai"}, review, NOW)
        assert blocked["continuing"] == blocked["in_flight_only"] == []


def test_missing_cost_limit_is_a_send_stop_and_not_an_unreadable_configuration():
    review = {"state": "not_required", "auto_enable": True}
    block = {"daily_cost_limit_usd": None, "monthly_cost_limit_usd": None}
    automatic = cloud.destinations({"cloud_llm": block}, {"openai"}, review, NOW)
    assert automatic["state"] == "cost_limit_required"
    assert not automatic["providers"] and not automatic["continuing"]
    explicit = cloud.destinations({"cloud_llm": {**block, "mode": "on", "project_ids": None}}, {"openai"}, review, NOW)
    assert explicit["state"] == "on" and explicit["providers"] == ["openai"]
    assert explicit["daily_usd"] is explicit["monthly_usd"] is explicit["window_usd"] is None
    assert cloud.destinations({"cloud_llm": {**block, "mode": "invalid"}}, {"openai"}, review, NOW) is None


def test_preview_respects_zero_limits_backlog_only_and_continuing_contexts():
    review = {"state": "not_required", "auto_enable": True}
    both = set(cloud.PROVIDERS)
    stopped = cloud.destinations({"cloud_llm": {"daily_cost_limit_usd": 0}}, both, review, NOW)
    assert stopped["state"] == "zero_cap" and not stopped["providers"]
    budgets = {"anthropic": {"daily_cost_limit_usd": 1, "monthly_cost_limit_usd": 3},
               "openai": {"daily_cost_limit_usd": 0, "monthly_cost_limit_usd": 1}}
    cfg = {"cloud_llm": {"provider_budgets": budgets, "routes": ["reextract", "semantic_backlog"]},
           "semantic": {"judge": "local"}}
    preview = cloud.destinations(cfg, both, review, NOW)
    assert preview["providers"] == ["anthropic"] and preview["routes"] == ["reextract"]
    pinned = cloud.destinations({"cloud_llm": {"provider": "anthropic"}}, both, review, NOW)
    assert pinned["providers"] == ["anthropic"] and pinned["continuing"] == ["openai"]
    assert pinned["in_flight_only"] == []


@pytest.mark.parametrize("denied", ["room", "readonly", "viewer", "staff", "home", "snapshot", "log", "audit", "query"])
def test_office_gate_precedes_reads(office, denied, monkeypatch):
    h, _, root = office
    if denied == "room":
        h.server.allowed = {1}
    elif denied == "readonly":
        h.server.read_only = True
    elif denied == "viewer":
        h.server.homecare = None
    elif denied == "staff":
        h.user["admin"] = False
    elif denied == "home":
        h.server.homecare = root / "other.db"
    elif denied == "snapshot":
        h.server.snapshot = root / "other.db"
    elif denied == "log":
        h.server.access_log_dir = root
    elif denied == "audit":
        h._audit.return_value = False
    monkeypatch.setattr(screen, "key_states", Mock(side_effect=AssertionError))
    screen.status(h, {"extra": "1"} if denied == "query" else {})
    if denied == "query":
        h._error.assert_called_once_with(400, "bad_request")
    else:
        h._send.assert_called_once_with(503 if denied == "audit" else 403)
    h._view.assert_not_called()
    h._json.assert_not_called()
    assert not mcs_local_chat.reader_route("api/ops/llm.status", write=False)
