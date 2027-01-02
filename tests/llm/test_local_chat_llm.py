"""Office-only activity, saved key state and effective provider routing on a synthetic installation."""
from contextlib import closing, nullcontext
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import api_key_setup
import cloud_llm_status as cloud
import cloud_policy
import local_chat_llm as screen
import local_chat_llm_keys as keys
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


def test_global_pause_is_visible_on_jev_alongside_the_individual_switch(office):
    handler, view, root = office
    env = root / ".env"
    env.write_text("TYPESAFE_API_KEY=" + PRIVATE + "\nMCS_JEV_ENABLED=on\n")
    env.chmod(0o600)
    view.db.execute("INSERT INTO artifacts(kind,content,created_at) VALUES('cloud_control','paused',?)", (NOW,))
    result = _read(handler)
    assert result["enabled"]["jev"] is True and result["stops"]["jev"] == "paused"


def test_status_distinguishes_response_current_key_and_provider_stop(office):
    handler, view, root = office
    env = root / ".env"
    env.write_text("MCS_OPENAI_API_KEY=" + PRIVATE + "\nMCS_OPENAI_ENABLED=on\n")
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
    assert result["keys"] == {"anthropic": "missing", "openai": "saved", "jev": "missing"}
    assert result["enabled"] == {"anthropic": False, "openai": True, "jev": False}
    assert result["policy"]["providers"] == ["openai"]
    assert result["stops"] == {"anthropic": "auth_error"}
    assert result["cloud"]["providers"]["anthropic"]["responded"] == 1
    assert result["cloud"]["providers"]["openai"]["responded"] == 0
    assert PRIVATE not in str(handler._audit.call_args_list)


def test_activity_reuses_only_counts_for_the_same_publication(office, monkeypatch):
    handler, view, root = office
    view.path = str(handler.server.snapshot)
    view.meta["generation_id"] = "synthetic-generation"
    view.db.execute("INSERT INTO artifacts(kind,model,meta,created_at) VALUES('cloud_usage_result',?,?,?)",
                    (cloud_policy.PROVIDERS["openai"], json.dumps({"http_class": "http_200", "raw": PRIVATE}), NOW - 30))
    stops = Mock(side_effect=[{}, {"openai": "paused"}])
    monkeypatch.setattr(cloud, "stops", stops)
    queries = []
    view.db.set_trace_callback(queries.append)
    first = _read(handler)
    assert first["cloud"]["counts"]["responded"] == 1 and first["stops"] == {}
    assert first["keys"]["openai"] == "missing"
    env = root / ".env"
    env.write_text("MCS_OPENAI_API_KEY=" + PRIVATE + "\n")
    env.chmod(0o600)
    second = _read(handler)
    assert second["cloud"] == first["cloud"] and second["stops"] == {"openai": "paused"}
    assert second["keys"]["openai"] == "saved"
    assert handler._audit.call_count == 2
    assert len([sql for sql in queries if "cloud_usage_result" in sql]) == 1
    assert cloud.activity(view, NOW - 20) is None  # Recheck the clock even on a cache hit.
    view.path = str(root / "other-publication.db")
    cloud.activity(view, NOW)
    view.meta["generation_id"] = "next-generation"
    cloud.activity(view, NOW)
    assert len([sql for sql in queries if "cloud_usage_result" in sql]) == 3


def test_interrupted_activity_is_not_cached_as_an_empty_day(office):
    handler, view, _ = office
    view.path = str(handler.server.snapshot)
    view.meta["generation_id"] = "retry-generation"
    view.db.execute("ALTER TABLE artifacts RENAME TO missing")
    assert _read(handler)["cloud"] is None
    view.db.execute("ALTER TABLE missing RENAME TO artifacts")
    assert _read(handler)["cloud"]["counts"]["responded"] == 0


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
    assert cloud.destinations({}, {"openai"}, pending, NOW, jev_key_present=True)["state"] == "review"
    allowed = {"state": "acknowledged", "acknowledged": {"services": ["openai"]}}
    assert cloud.destinations({}, set(cloud.PROVIDERS), allowed, NOW, jev_key_present=True)["providers"] == ["openai"]
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [30], "exclude_project_ids": [30]}}
    report = cloud.destinations(cfg, {"openai"}, allowed, NOW, jev_key_present=True)
    assert report["state"] == "no_scope" and report["providers"] == []
    assert report["scope_count"] == 0 and report["excluded_count"] == 1


@pytest.mark.parametrize("targets,excluded,scope,removed", [
    (None, [], None, 0), (None, [11, 12, 12, 13], None, 3),
    ([10, 11, 12, 12], [10, 20, 21], 2, 3), ([], [], 0, 0)])
def test_room_scope_reports_distinct_configured_ids_without_exposing_them(targets, excluded, scope, removed):
    cfg = {"cloud_llm": {"project_ids": targets, "exclude_project_ids": excluded}}
    review = {"state": "not_required", "auto_enable": True}
    report = cloud.destinations(cfg, {"openai"}, review, NOW, jev_key_present=True)
    assert (report["scope_count"], report["excluded_count"]) == (scope, removed)
    assert "project_ids" not in report and "exclude_project_ids" not in report


@pytest.mark.parametrize("semantic,without_key,with_key", [
    ({}, 0, 2), ({"judge": "local"}, 0, 0), ({"judge": "jev"}, 2, 2),
    ({"mode": "off"}, 0, 0), ({"mode": "assist"}, 0, 0),
    ({"mode": "assist", "project_ids": [1, 2, 4]}, 1, 1),
    ({"summary_mode": "off", "loop_mode": "off"}, 0, 0),
    ({"summary_mode": "assist", "loop_mode": "off"}, 0, 2),
    ({"summary_mode": "off", "loop_mode": "assist"}, 0, 2),
    ({"project_ids": [2, 4]}, 0, 0), ({"project_ids": [1, 2, 4]}, 0, 1)])
def test_semantic_route_requires_an_enabled_mode_and_shared_scope(semantic, without_key, with_key):
    review = {"state": "not_required", "auto_enable": True}
    budget = {"daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 22}
    cfg = {"cloud_llm": {"provider": "anthropic", "provider_budgets": {"anthropic": budget},
                         "routes": ["semantic_backlog"], "project_ids": [1, 2, 3], "exclude_project_ids": [2]},
           "semantic": semantic}
    for present, count in ((False, without_key), (True, with_key)):
        result = cloud.destinations(cfg, {"anthropic"}, review, NOW, jev_key_present=present)
        assert result["routes"] == (["semantic_backlog"] if count else [])
        assert result["providers"] == (["anthropic"] if count else [])
        assert result["semantic_count"] == (count or None)
        assert result["state"] == ("on" if count else "no_scope")


@pytest.mark.parametrize("scope,expected", [({}, None), ({"project_ids": [41]}, 1)])
def test_missing_current_key_blocks_resume_but_allows_a_running_unit_to_check_its_pin(scope, expected):
    review = {"state": "not_required", "auto_enable": True}
    cfg = {"cloud_llm": {"provider": "anthropic", **scope}}
    result = cloud.destinations(cfg, {"openai"}, review, NOW, jev_key_present=True)
    assert result["providers"] == result["continuing"] == []
    assert result["in_flight_only"] == ["openai"]
    assert result["scope_count"] == expected
    denied = {"state": "acknowledged", "acknowledged": {"services": ["anthropic"]}}
    blocked = cloud.destinations(cfg, {"openai"}, denied, NOW, jev_key_present=True)
    assert blocked["continuing"] == blocked["in_flight_only"] == []
    for stop in ({"mode": "off"}, {"daily_cost_limit_usd": 0}, {"project_ids": []},
                 {"routes": ["reextract"]}, {"mode": "shadow", "project_ids": [41]}):
        stopped = {"cloud_llm": {**cfg["cloud_llm"], **stop}}
        blocked = cloud.destinations(stopped, {"openai"}, review, NOW, jev_key_present=True)
        assert blocked["continuing"] == blocked["in_flight_only"] == []


def test_missing_cost_limit_is_a_send_stop_and_not_an_unreadable_configuration():
    review = {"state": "not_required", "auto_enable": True}
    block = {"daily_cost_limit_usd": None, "monthly_cost_limit_usd": None}
    automatic = cloud.destinations({"cloud_llm": block}, {"openai"}, review, NOW, jev_key_present=True)
    assert automatic["state"] == "cost_limit_required"
    assert not automatic["providers"] and not automatic["continuing"]
    cfg = {"cloud_llm": {**block, "mode": "on", "project_ids": None}}
    explicit = cloud.destinations(cfg, {"openai"}, review, NOW, jev_key_present=True)
    assert explicit["state"] == "on" and explicit["providers"] == ["openai"]
    assert explicit["daily_usd"] is explicit["monthly_usd"] is explicit["window_usd"] is None
    invalid = {"cloud_llm": {**block, "mode": "invalid"}}
    assert cloud.destinations(invalid, {"openai"}, review, NOW, jev_key_present=True) is None


def test_preview_respects_zero_limits_backlog_only_and_continuing_contexts():
    review = {"state": "not_required", "auto_enable": True}
    both = set(cloud.PROVIDERS)
    stopped = cloud.destinations({"cloud_llm": {"daily_cost_limit_usd": 0}}, both, review, NOW, jev_key_present=True)
    assert stopped["state"] == "zero_cap" and not stopped["providers"]
    budgets = {"anthropic": {"daily_cost_limit_usd": 1, "monthly_cost_limit_usd": 3},
               "openai": {"daily_cost_limit_usd": 0, "monthly_cost_limit_usd": 1}}
    cfg = {"cloud_llm": {"provider_budgets": budgets, "routes": ["reextract", "semantic_backlog"]},
           "semantic": {"judge": "local"}}
    preview = cloud.destinations(cfg, both, review, NOW, jev_key_present=True)
    assert preview["providers"] == ["anthropic"] and preview["routes"] == ["reextract"]
    pinned = cloud.destinations({"cloud_llm": {"provider": "anthropic"}}, both, review, NOW, jev_key_present=True)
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


def test_progress_without_a_model_profile_uses_the_offices_own_snapshot(office, monkeypatch):
    panel = screen.local_chat_models
    h, view, root = office
    monkeypatch.setattr(panel.sw, "ROOT", root / "no-switch")
    monkeypatch.setattr(panel.sw, "verified_backend", Mock(side_effect=AssertionError))
    report = Mock(return_value={"patients": 3})
    monkeypatch.setattr("local_ai_progress.report", report)
    panel.progress(h, {})
    h._audit.assert_called_once_with("view", "system_status", outcome="ok")
    h._json.assert_called_once_with(200, {"patients": 3})
    assert report.call_args.args == (view,)
    h._view.reset_mock()
    h.server.snapshot = root / "other.db"
    panel.progress(h, {})
    h._send.assert_called_once_with(403)
    h._view.assert_not_called()
    assert report.call_count == 1


@pytest.fixture
def key_board(office):
    h, _, root = office
    h.user["staff_id"] = 41
    h.server.llm_key_reviews = keys.Reviews()
    h._csrf_token = Mock(return_value="first-session")
    h._csrf_ok = Mock(return_value=True)
    h.read_json = Mock()
    h._route = Mock()
    return h, root


def _post(h, route, body, *, status=200, query=""):
    h._route.return_value = (route, query)
    h.read_json.return_value = dict(body)
    for reply in (h._json, h._error, h._send):
        reply.reset_mock()
    mcs_local_chat.ChatHandler.do_POST(h)
    h._route.assert_called_with(write=True)
    assert not mcs_local_chat.reader_route(route, write=True)
    replies = [reply.call_args.args for reply in (h._json, h._error, h._send) if reply.called]
    assert len(replies) == 1 and replies[0][0] == status
    assert PRIVATE not in repr((replies, h._audit.call_args_list))
    return replies[0][1] if len(replies[0]) > 1 else None


def _confirmation(preview, value="sk-" + PRIVATE):
    return {"provider": preview["provider"], "ticket": preview["ticket"],
            "reason": preview["reason"], "confirm_human": True, "api_key": value}


def _toggle_body(preview):
    return {**{k: preview[k] for k in ("provider", "ticket", "reason")}, "confirm_human": True}


def _switch(handler, name, enabled):
    preview = _post(handler, keys.PREVIEW, {"provider": name, "enabled": enabled})
    assert preview["enabled"] is enabled and preview["reason"] == ("enable" if enabled else "disable")
    body = _toggle_body(preview)
    _post(handler, keys.SAVE, dict(body, api_key=PRIVATE), status=400)
    _post(handler, keys.SAVE, dict(body, confirm_human=1), status=400)
    assert _post(handler, keys.SAVE, body)["state"] == "saved"
    assert _post(handler, keys.RESULT, {"provider": name, "ticket": body["ticket"]})["state"] == "saved"
    _post(handler, keys.SAVE, body, status=409)
    result = _read(handler)
    assert result["enabled"][name] is enabled and result["policy"] == preview["policy"]
    assert result["keys"][name] == "saved"
    return result


@pytest.mark.parametrize("provider,prefix", [("anthropic", "sk-ant-"), ("openai", "sk-"), ("jev", "")])
def test_switch_preserves_key_and_replacement_preserves_switch(key_board, provider, prefix):
    handler, root = key_board
    key = screen.KEYS[provider]
    preview = _post(handler, keys.PREVIEW, {"provider": provider})
    assert preview["enabled"] is False
    if provider == "jev":
        for invalid in ("sk-" + PRIVATE, "sk-ant-" + PRIVATE, PRIVATE + "\nX=1"):
            _post(handler, keys.SAVE, _confirmation(preview, invalid), status=400)
    assert _post(handler, keys.SAVE, _confirmation(preview, prefix + PRIVATE))["state"] == "saved"
    assert _read(handler)["policy"] == preview["policy"]
    assert mcs_util.private_env_problem(key, root) == "provider_disabled"
    enabled = _switch(handler, provider, True)
    if provider == "jev":
        assert enabled["policy"]["jev"]["state"] == "eligible"
    else:
        assert enabled["policy"]["providers"] == [provider]
    assert mcs_util.private_env_value(key, root) == prefix + PRIVATE
    paused = _switch(handler, provider, False)
    assert provider not in paused["policy"]["providers"]
    assert mcs_util.private_env_problem(key, root) == "provider_disabled"
    assert mcs_util.private_env_value(key, root) is None
    change = _post(handler, keys.PREVIEW, {"provider": provider})
    assert change["reason"] == "replace" and change["enabled"] is False
    assert _post(handler, keys.SAVE, _confirmation(change, prefix + PRIVATE + "-new"))["state"] == "saved"
    assert mcs_util.private_env_value(key, root) is None
    _switch(handler, provider, True)
    assert mcs_util.private_env_value(key, root) == prefix + PRIVATE + "-new"
    assert (root / ".env").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("provider", ["anthropic", "openai", "jev"])
def test_only_the_selected_legacy_key_is_enabled_after_restart(key_board, provider):
    handler, root = key_board
    env = root / ".env"
    original = "".join(f"{key}={PRIVATE}\n" for key in screen.KEYS.values())
    env.write_text(original)
    env.chmod(0o600)
    initial = _read(handler)
    assert initial["enabled"] == dict.fromkeys(screen.KEYS, False)
    assert initial["other_uses"] == dict.fromkeys(screen.KEYS, "unspecified")
    assert not initial["policy"]["providers"]
    assert initial["policy"]["jev"]["state"] == "eligible"
    assert env.read_text() == original
    selected = _switch(handler, provider, True)
    assert selected["enabled"] == {name: name == provider for name in screen.KEYS}
    assert selected["policy"]["providers"] == ([] if provider == "jev" else [provider])
    assert selected["policy"]["jev"]["state"] == "eligible"
    assert selected["other_uses"] == {name: "unspecified" for name in screen.KEYS if name != provider}
    assert env.read_text() == original + mcs_util.provider_switches()[screen.KEYS[provider]] + "=on\n"
    handler.server.llm_key_reviews = keys.Reviews()
    restored = _read(handler)
    for field in ("keys", "enabled", "other_uses", "policy"):
        assert restored[field] == selected[field]
    for name, key in screen.KEYS.items():
        assert mcs_util.private_env_value(key, root, require_explicit=True) == (PRIVATE if name == provider else None)


@pytest.mark.parametrize("provider", ["anthropic", "openai", "jev"])
def test_unspecified_switch_can_stop_other_uses_without_enabling_patient_work(key_board, provider):
    handler, root = key_board
    key = screen.KEYS[provider]
    env = root / ".env"
    original = f"{key}={PRIVATE}\n"
    env.write_text(original)
    env.chmod(0o600)
    before = _read(handler)
    assert before["enabled"][provider] is False and before["other_uses"] == {provider: "unspecified"}
    assert not before["policy"]["providers"]
    assert mcs_util.private_env_value(key, root) == PRIVATE
    assert mcs_util.private_env_value(key, root, require_explicit=True) is None
    replace = _post(handler, keys.PREVIEW, {"provider": provider})
    assert replace["other_uses"] == before["other_uses"] and replace["policy"] == before["policy"]
    stop = _post(handler, keys.PREVIEW, {"provider": provider, "enabled": False})
    assert stop["previous"] == "unspecified" and not stop["other_uses"]
    assert env.read_text() == original and stop["reason"] == "disable"
    assert _post(handler, keys.SAVE, _toggle_body(stop))["state"] == "saved"
    handler.server.llm_key_reviews = keys.Reviews()
    result = _read(handler)
    assert result["policy"] == stop["policy"] and not result["other_uses"]
    assert result["enabled"][provider] is False and result["keys"][provider] == "saved"
    assert env.read_text() == original + mcs_util.provider_switches()[key] + "=off\n"
    assert mcs_util.private_env_value(key, root) is None
    _post(handler, keys.PREVIEW, {"provider": provider, "enabled": False}, status=409)
    if provider == "jev":
        assert before["policy"]["jev"]["state"] == "eligible" and result["policy"]["jev"]["state"] == "local"


def test_ambiguous_jev_key_can_stop_but_not_enable_ordinary_checks(key_board):
    handler, root = key_board
    env = root / ".env"
    env.write_text(f"TYPESAFE_API_KEY={PRIVATE}\nexport TYPESAFE_API_KEY={PRIVATE}-duplicate\nMCS_JEV_ENABLED=on\n")
    env.chmod(0o600)
    before = _read(handler)
    assert before["keys"]["jev"] == "invalid" and before["other_uses"] == {"jev": "invalid_key"}
    assert before["policy"]["jev"]["state"] == "eligible"
    _post(handler, keys.PREVIEW, {"provider": "jev", "enabled": True}, status=409)
    stop = _post(handler, keys.PREVIEW, {"provider": "jev", "enabled": False})
    assert stop["previous"] == "invalid_key" and not stop["other_uses"]
    assert _post(handler, keys.SAVE, _toggle_body(stop))["state"] == "saved"
    result = _read(handler)
    assert result["keys"]["jev"] == "invalid" and not result["other_uses"]
    assert result["policy"]["jev"]["state"] == "local"
    assert mcs_util.private_env_value(screen.KEYS["jev"], root) is None


@pytest.mark.parametrize("provider,prefix", [("anthropic", "sk-ant-"), ("openai", "sk-"), ("jev", "")])
@pytest.mark.parametrize("duplicate", [True, False])
def test_key_replacement_keeps_on_only_for_an_unambiguous_key(key_board, provider, prefix, duplicate):
    handler, root = key_board
    key = screen.KEYS[provider]
    switch = mcs_util.provider_switches()[key]
    env = root / ".env"
    extra = f"export {key}={prefix}{PRIVATE}-other\n" if duplicate else ""
    env.write_text(f"{key}={prefix}{PRIVATE}\n{extra}{switch}=on\n")
    env.chmod(0o600)
    initial = _read(handler)
    expected_enabled = not duplicate
    assert initial["keys"][provider] == ("invalid" if duplicate else "saved")
    assert initial["enabled"][provider] is expected_enabled
    if duplicate:
        assert not initial["policy"]["providers"] and initial["other_uses"] == {provider: "invalid_key"}
        assert initial["policy"]["jev"]["state"] == ("eligible" if provider == "jev" else "local")
        _post(handler, keys.PREVIEW, {"provider": provider, "enabled": True}, status=409)
    preview = _post(handler, keys.PREVIEW, {"provider": provider})
    assert preview["reason"] == ("repair" if duplicate else "replace")
    assert preview["enabled"] is expected_enabled
    replacement = prefix + PRIVATE + "-new"
    assert _post(handler, keys.SAVE, _confirmation(preview, replacement))["state"] == "saved"
    result = _read(handler)
    assert result["policy"] == preview["policy"] and result["keys"][provider] == "saved"
    assert result["enabled"][provider] is expected_enabled
    assert mcs_util.saved_provider_key_matches(key, root, replacement)
    assert mcs_util.provider_enabled(key, root, require_explicit=True) is expected_enabled
    assert mcs_util.private_env_value(key, root, require_explicit=True) == (None if duplicate else replacement)
    if duplicate:
        _switch(handler, provider, True)
        assert mcs_util.private_env_value(key, root, require_explicit=True) == replacement


@pytest.mark.parametrize("existing,reason", [("", "register"), ("MCS_OPENAI_API_KEY=\n", "repair")])
def test_registration_does_not_reuse_an_orphaned_switch(key_board, existing, reason):
    handler, root = key_board
    env = root / ".env"
    env.write_text(existing + "MCS_OPENAI_ENABLED=on\n")
    env.chmod(0o600)
    preview = _post(handler, keys.PREVIEW, {"provider": "openai"})
    assert preview["reason"] == reason and preview["enabled"] is False
    assert _post(handler, keys.SAVE, _confirmation(preview))["state"] == "saved"
    assert _read(handler)["policy"] == preview["policy"]
    assert mcs_util.provider_enabled(screen.KEYS["openai"], root) is False


def test_provider_opt_in_leaves_global_stop_and_other_provider_off(key_board):
    handler, root = key_board
    env = root / ".env"
    original = f"MCS_OPENAI_API_KEY={PRIVATE}\nMCS_ANTHROPIC_API_KEY={PRIVATE}\nMCS_ANTHROPIC_ENABLED=off\n"
    env.write_text(original)
    env.chmod(0o600)
    config = root / "config.json"
    config.write_text('{"cloud_llm":{"mode":"off"}}')
    result = _switch(handler, "openai", True)
    assert result["policy"]["state"] == "off" and not result["policy"]["providers"]
    assert not result["enabled"]["anthropic"]
    assert config.read_text() == '{"cloud_llm":{"mode":"off"}}'
    assert env.read_text() == original + "MCS_OPENAI_ENABLED=on\n"


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_homecare_only_switch_preview_discloses_possible_destination(key_board, provider):
    handler, root = key_board
    key = screen.KEYS[provider]
    env = root / ".env"
    env.write_text(f"{key}={PRIVATE}\n{mcs_util.provider_switches()[key]}=off\n")
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": "on", "routes": ["homecare"], "provider": provider, "project_ids": [1],
                         "daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 30}}
    (root / "config.json").write_text(json.dumps(cfg))
    (root / "config.json").chmod(0o600)
    plan = _switch(handler, provider, True)["policy"]
    assert plan["state"] == "on" and plan["providers"] == [provider] and plan["routes"] == ["homecare"]
    assert plan == _read(handler)["policy"]
    assert not _switch(handler, provider, False)["policy"]["providers"]


def test_switch_only_changes_the_destination_of_new_automatic_work(key_board):
    import cloud_profile_contract as profile
    import cloud_request_guard
    import cloud_send_admission

    handler, root = key_board
    env = root / ".env"
    env.write_text(f"MCS_OPENAI_API_KEY=sk-{PRIVATE}\nMCS_ANTHROPIC_API_KEY=sk-ant-{PRIVATE}\n"
                   "MCS_OPENAI_ENABLED=on\nMCS_ANTHROPIC_ENABLED=on\n")
    env.chmod(0o600)
    cfg = {"cloud_llm": {"mode": "on", "provider": "auto", "provider_order": ["anthropic", "openai"],
                         "project_ids": [1], "daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 23}}
    (root / "config.json").write_text(json.dumps(cfg))
    (root / "config.json").chmod(0o600)
    route = dict(root=root, route="patient_context", purpose="patient_context")
    selected, issues = profile.resolve_profile(cfg, **route)
    assert not issues and selected["provider"] == "anthropic"
    pin = profile.route_contract(cfg, selected, **route)
    before = profile.resolve_contract(cfg, pin, **route)
    assert before.state == "usable"
    assert _switch(handler, "anthropic", False)["policy"]["providers"] == ["openai"]
    assert cloud_policy.resolve_settings(cfg, root)[0]["provider"] == "openai"
    pending = profile.resolve_contract(cfg, pin, **route)
    assert pending.state == "waiting" and pending.reason == "key_unverified" and not pending.key
    assert cloud_request_guard.terminal_loss_code(cfg, root=root, provider="anthropic", key_present=False) is None
    reason = mcs_util.private_env_problem(screen.KEYS["anthropic"], root)
    assert reason in cloud_send_admission.refusal_codes()
    assert cloud_send_admission.classify_refusal("pre_send", reason, progress=True) == "hold"
    _switch(handler, "anthropic", True)
    resumed = profile.resolve_contract(cfg, pin, **route)
    assert resumed.state == "usable" and resumed.selection == before.selection


def test_switch_binds_the_reviewed_action_key_and_settings(key_board):
    handler, root = key_board
    for bad in (None, "off", 0, [], {}):
        _post(handler, keys.PREVIEW, {"provider": "jev", "enabled": bad}, status=400)
    _post(handler, keys.PREVIEW, {"provider": "jev", "enabled": True}, status=409)
    original = _post(handler, keys.PREVIEW, {"provider": "jev"})
    _post(handler, keys.SAVE, dict(_toggle_body(original), reason="enable"), status=409)
    assert not (root / ".env").exists()
    env = root / ".env"
    env.write_text(f"TYPESAFE_API_KEY={PRIVATE}\nMCS_JEV_ENABLED=on\n")
    env.chmod(0o600)
    request = {"provider": "jev", "enabled": False}
    for stale in ("action", "file", "config"):
        reviewed = _post(handler, keys.PREVIEW, request)
        save = _toggle_body(reviewed)
        if stale == "action":
            save.update(reason="enable")
        elif stale == "file":
            env.write_text(env.read_text() + "# edited\n")
        else:
            (root / "config.json").write_text('{"semantic":{"mode":"off"}}')
        assert _post(handler, keys.SAVE, save, status=409) == "review_changed"
        assert mcs_util.private_env_value("TYPESAFE_API_KEY", root) == PRIVATE


@pytest.mark.parametrize("problem", ["=ON", "=off\nMCS_JEV_ENABLED=on", " =off", "=off # old", ""])
def test_malformed_switch_cannot_enable_external_requests(key_board, problem):
    """Non-canonical assignments do not opt a provider into sending."""
    handler, root = key_board
    env = root / ".env"
    env.write_text(f"TYPESAFE_API_KEY={PRIVATE}\nMCS_JEV_ENABLED{problem}\n")
    env.chmod(0o600)
    result = _read(handler)
    assert result["keys"]["jev"] == "saved" and result["enabled"]["jev"] is None
    assert mcs_util.private_env_problem("TYPESAFE_API_KEY", root) == "provider_switch_invalid"
    _post(handler, keys.PREVIEW, {"provider": "jev", "enabled": True}, status=409)


@pytest.mark.parametrize("key,switch", list(mcs_util.provider_switches().items()))
@pytest.mark.parametrize("duplicate", [False, True])
def test_damaged_switch_prefix_never_falls_back_to_enabled(tmp_path, key, switch, duplicate):
    env = tmp_path / ".env"
    extra = f"{switch}=on\n" if duplicate else ""
    env.write_text(f"\ufeff{switch}=off\n{key}={PRIVATE}\n{extra}")
    env.chmod(0o600)
    assert mcs_util.private_env_problem(key, tmp_path, stored=True) is None
    assert mcs_util.provider_enabled(key, tmp_path) is None
    assert mcs_util.private_env_problem(key, tmp_path) == "provider_switch_invalid"
    assert mcs_util.private_env_value(key, tmp_path) is None


@pytest.mark.parametrize("block,state", [({"daily_request_budget": 0}, "limit"), ({"project_ids": []}, "no_scope"),
                                          ({"mode": "off"}, "off"), ({"judge": "local"}, "local"),
                                          ({"until": "2026-01-01T00:00:00Z"}, "expired")])
def test_jev_switch_never_overrides_semantic_policy(key_board, block, state):
    handler, root = key_board
    (root / "config.json").write_text(json.dumps({"semantic": block}))
    preview = _post(handler, keys.PREVIEW, {"provider": "jev"})
    assert _post(handler, keys.SAVE, _confirmation(preview, PRIVATE))["state"] == "saved"
    assert _switch(handler, "jev", True)["policy"]["jev"]["state"] == state
    assert json.loads((root / "config.json").read_text()) == {"semantic": block}


def test_jev_switch_does_not_approve_external_transfer(key_board, monkeypatch):
    handler, _ = key_board
    monkeypatch.setattr(keys.external_transfer, "status", lambda root: {"state": "pending", "auto_enable": False})
    preview = _post(handler, keys.PREVIEW, {"provider": "jev"})
    assert _post(handler, keys.SAVE, _confirmation(preview, PRIVATE))["state"] == "saved"
    assert _switch(handler, "jev", True)["policy"]["jev"]["state"] == "review"


@pytest.mark.parametrize("jev_value,enabled", [(None, False), ("", False), (PRIVATE, True)])
def test_cloud_key_preview_matches_status_after_save_without_exposing_credentials(key_board, monkeypatch, jev_value, enabled):
    import semantic_transport

    handler, root = key_board
    budget = {"daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 22}
    cfg = {"cloud_llm": {"provider": "openai", "provider_budgets": {"openai": budget},
                         "project_ids": [1, 2]}, "semantic": {"project_ids": [2]}}
    (root / "config.json").write_text(json.dumps(cfg))
    if jev_value is not None:
        env = root / ".env"
        env.write_text(f"TYPESAFE_API_KEY={jev_value}\nMCS_JEV_ENABLED=on\n")
        env.chmod(0o600)
    assert _read(handler)["policy"]["state"] == "no_key"
    preview = _post(handler, keys.PREVIEW, {"provider": "openai"})
    assert preview["enabled"] is False and not preview["policy"]["providers"]
    assert _post(handler, keys.SAVE, _confirmation(preview))["state"] == "saved"
    assert _read(handler)["policy"] == preview["policy"]
    result = _switch(handler, "openai", True)
    policy = result["policy"]
    assert policy["routes"] == ["patient_context", "reextract"] + (["semantic_backlog"] if enabled else [])
    assert policy["semantic_count"] == (1 if enabled else None)
    assert policy["providers"] == ["openai"] and policy["scope_count"] == 2
    assert policy["provider_budgets"] == {"openai": budget}
    jev_status = "missing" if jev_value is None else "saved" if enabled else "invalid"
    assert result["keys"] == {"anthropic": "missing", "openai": "saved", "jev": jev_status}
    assert set(preview) == {"provider", "reason", "ticket", "current", "policy", "enabled"}
    assert "TYPESAFE_API_KEY" not in json.dumps(result) and result["enabled"]["jev"] is enabled
    assert policy["jev"]["state"] == ("eligible" if enabled else "local")
    # The same installation must follow its preview, including summaries outside the backlog worker.
    monkeypatch.setattr(semantic_transport, "HOME", root)
    monkeypatch.delenv(cloud_policy.BACKLOG_WORKER_ENV, raising=False)
    assert semantic_transport.cloud_send_capabilities(cfg) == {"worker": False, "summary": enabled, "any": enabled}
    monkeypatch.setenv(cloud_policy.BACKLOG_WORKER_ENV, "1")
    assert semantic_transport.cloud_send_capabilities(cfg) == {"worker": enabled, "summary": enabled, "any": enabled}


def test_cloud_key_save_rechecks_jev_availability_on_the_reviewed_installation(key_board, monkeypatch):
    handler, root = key_board
    budget = {"daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 22}
    cfg = {"cloud_llm": {"provider": "openai", "provider_budgets": {"openai": budget},
                         "routes": ["semantic_backlog"]}}
    (root / "config.json").write_text(json.dumps(cfg))
    env = root / ".env"
    original = f"MCS_OPENAI_API_KEY={PRIVATE}\nMCS_OPENAI_ENABLED=on\nTYPESAFE_API_KEY={PRIVATE}\nMCS_JEV_ENABLED=on\n"
    env.write_text(original)
    env.chmod(0o600)
    available = False

    def key_present(config, installation):
        assert installation == root
        return available

    monkeypatch.setattr(screen.semantic_policy, "runtime_key_present", key_present)
    preview = _post(handler, keys.PREVIEW, {"provider": "openai"})
    assert preview["policy"]["state"] == "no_scope"
    available = True
    assert _post(handler, keys.SAVE, _confirmation(preview), status=409) == "review_changed"
    assert env.read_text() == original


@pytest.mark.parametrize("jev_key", [False, True])
def test_key_preview_and_status_use_the_same_default_judge(key_board, jev_key):
    handler, root = key_board
    budget = {"daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 22}
    cfg = {"cloud_llm": {"provider": "openai", "provider_budgets": {"openai": budget},
                         "routes": ["reextract", "semantic_backlog"], "project_ids": [1]}}
    (root / "config.json").write_text(json.dumps(cfg))
    env = root / ".env"
    env.write_text(f"MCS_OPENAI_API_KEY={PRIVATE}\nMCS_OPENAI_ENABLED=on\n" +
                   (f"TYPESAFE_API_KEY={PRIVATE}\nMCS_JEV_ENABLED=on\n" if jev_key else ""))
    env.chmod(0o600)
    routes = ["reextract", "semantic_backlog"] if jev_key else ["reextract"]
    assert _read(handler)["policy"]["routes"] == routes
    preview = _post(handler, keys.PREVIEW, {"provider": "openai"})
    assert preview["policy"]["routes"] == routes


@pytest.mark.parametrize("extra,state", [({}, "cost_limit_required"),
                                         ({"mode": "on", "project_ids": None}, "on"),
                                         ({"mode": "off"}, "off")])
def test_registration_keeps_the_shown_policy_when_spending_limits_are_removed(key_board, extra, state):
    handler, root = key_board
    config = {"cloud_llm": {"daily_cost_limit_usd": None, "monthly_cost_limit_usd": None, **extra}}
    (root / "config.json").write_text(json.dumps(config))
    preview = _post(handler, keys.PREVIEW, {"provider": "openai"})
    assert preview["enabled"] is False and not preview["policy"]["providers"]
    assert not (root / ".env").exists()
    assert _post(handler, keys.SAVE, _confirmation(preview))["state"] == "saved"
    assert _read(handler)["policy"] == preview["policy"]
    policy = _switch(handler, "openai", True)["policy"]
    assert policy["state"] == state
    assert policy["daily_usd"] is policy["monthly_usd"] is policy["window_usd"] is None
    assert policy["providers"] == (["openai"] if state == "on" else [])
    assert json.loads((root / "config.json").read_text()) == config
    assert keys._configuration(root, {"openai"})[0] == policy


def test_review_save_and_read_one_receipt_without_replaying_or_exposing_keys(key_board):
    h, root = key_board
    env = root / ".env"
    before = f"# keep\nUNRELATED={PRIVATE}\nMCS_ANTHROPIC_API_KEY=sk-ant-{PRIVATE}\nMCS_ANTHROPIC_ENABLED=on\n"
    env.write_text(before)
    env.chmod(0o600)
    preview = _post(h, keys.PREVIEW, {"provider": "openai"})
    assert preview["current"] == "missing" and preview["reason"] == "register"
    assert preview["policy"]["providers"][0] == "anthropic" and env.read_text() == before
    receipt = {"provider": "openai", "ticket": preview["ticket"]}
    assert _post(h, keys.RESULT, receipt)["state"] == "pending"
    assert _post(h, keys.SAVE, _confirmation(preview))["state"] == "saved"
    assert _post(h, keys.RESULT, receipt)["state"] == "saved"
    _post(h, keys.SAVE, _confirmation(preview, "sk-other"), status=409)
    assert env.stat().st_mode & 0o777 == 0o600 and env.read_text().startswith(before)
    assert mcs_util.saved_provider_key_matches("MCS_OPENAI_API_KEY", root, "sk-" + PRIVATE)
    assert mcs_util.private_env_value("MCS_OPENAI_API_KEY", root) is None
    change = _post(h, keys.PREVIEW, {"provider": "openai"})
    assert change["current"] == "saved" and change["reason"] == "replace"
    assert _post(h, keys.SAVE, _confirmation(change, "sk-next"))["state"] == "saved"
    assert env.read_text() == before + "MCS_OPENAI_ENABLED=off\nMCS_OPENAI_API_KEY=sk-next\n"
    assert [call.kwargs["outcome"] for call in h._audit.call_args_list] == [
        "ok", "confirmed", "saved", "ok", "confirmed", "saved"]


@pytest.mark.parametrize("change", ["session", "actor", "config", "approval", "file", "expired", "reason",
                                   "provider", "confirm", "format", "permission", "audit"])
def test_key_save_requires_the_same_verified_review(key_board, monkeypatch, change):
    h, root = key_board
    env = root / ".env"
    preview = _post(h, keys.PREVIEW, {"provider": "openai"})
    body, status = _confirmation(preview), 409
    if change == "session":
        h._csrf_token.return_value = "another-session"
        _post(h, keys.RESULT, {"provider": "openai", "ticket": preview["ticket"]}, status=409)
    elif change == "actor":
        h.user["staff_id"] += 1
    elif change == "config":
        (root / "config.json").write_text('{"cloud_llm":{"mode":"off"}}')
    elif change == "approval":
        monkeypatch.setattr(keys.external_transfer, "status", lambda root: {"state": "pending", "auto_enable": False})
    elif change == "file":
        env.write_text("# edited")
        env.chmod(0o600)
    elif change == "expired":
        monkeypatch.setattr(keys.time, "monotonic", Mock(return_value=keys.time.monotonic() + keys.REVIEW_S + 1))
    elif change == "reason":
        body["reason"] = "replace"
    elif change == "provider":
        body.update(provider="anthropic", api_key="sk-ant-" + PRIVATE)
    elif change == "confirm":
        body["confirm_human"], status = 1, 400
    elif change == "format":
        body["api_key"], status = "sk-ant-" + PRIVATE, 400
    elif change == "permission":
        h.user["admin"], status = False, 403
    elif change == "audit":
        h._audit.return_value, status = False, 503
    _post(h, keys.SAVE, body, status=status)
    assert env.read_text() == "# edited" if change == "file" else not env.exists()


def test_key_save_rejects_env_edit_after_review_check_and_accepts_fresh_review(key_board):
    h, root = key_board
    env = root / ".env"
    preview = _post(h, keys.PREVIEW, {"provider": "openai"})
    concurrent_edit = "# edited during confirmation\n"

    def audit(*args, outcome, **kwargs):
        if outcome == "confirmed":
            env.write_text(concurrent_edit)
            env.chmod(0o600)
        return True

    h._audit.side_effect = audit
    result = _post(h, keys.SAVE, _confirmation(preview))
    assert result["state"] == "rejected"
    receipt = {"provider": "openai", "ticket": preview["ticket"]}
    assert _post(h, keys.RESULT, receipt) == result
    assert env.read_text() == concurrent_edit
    assert h._audit.call_args.kwargs["outcome"] == "rejected"
    _post(h, keys.SAVE, _confirmation(preview), status=409)

    h._audit.side_effect = None
    fresh = _post(h, keys.PREVIEW, {"provider": "openai"})
    assert _post(h, keys.SAVE, _confirmation(fresh))["state"] == "saved"
    assert env.read_text().startswith(concurrent_edit)


def test_key_save_rejects_contended_edit_lock_without_writing(key_board):
    h, root = key_board
    env = root / ".env"
    preview = _post(h, keys.PREVIEW, {"provider": "openai"})
    with api_key_setup._env_edit_lock(env):
        result = _post(h, keys.SAVE, _confirmation(preview))
        assert result["state"] == "rejected"
        assert not env.exists()
    assert _post(h, keys.RESULT, {"provider": "openai", "ticket": preview["ticket"]}) == result


@pytest.mark.parametrize("stage", ["file_during_write", "config_during_write", "config_after_replace"])
def test_key_save_distinguishes_pre_and_post_replacement_conflicts(key_board, monkeypatch, stage):
    h, root = key_board
    env = root / ".env"
    preview = _post(h, keys.PREVIEW, {"provider": "openai"})
    atomic_write = api_key_setup.safe_io.atomic_write

    def change_config():
        (root / "config.json").write_text('{"cloud_llm":{"mode":"off"}}')

    def write(path, writer, *args, **kwargs):
        if stage == "file_during_write":
            env.write_text("# competing edit\n")
            env.chmod(0o600)
        elif stage == "config_during_write":
            change_config()
        atomic_write(path, writer, *args, **kwargs)
        if stage == "config_after_replace":
            change_config()

    monkeypatch.setattr(api_key_setup.safe_io, "atomic_write", write)
    result = _post(h, keys.SAVE, _confirmation(preview))
    assert result["state"] == ("unverified" if stage == "config_after_replace" else "rejected")
    assert _post(h, keys.RESULT, {"provider": "openai", "ticket": preview["ticket"]}) == result
    _post(h, keys.SAVE, _confirmation(preview), status=409)
    if stage == "config_after_replace":
        assert mcs_util.saved_provider_key_matches("MCS_OPENAI_API_KEY", root, "sk-" + PRIVATE)
        assert mcs_util.private_env_value("MCS_OPENAI_API_KEY", root) is None
    elif stage == "file_during_write":
        assert env.read_text() == "# competing edit\n"
    else:
        assert not env.exists()


def test_refuse_before_reading_credentials_and_do_not_infer_registration_on_failure(key_board, monkeypatch):
    h, root = key_board
    for route in keys.ROUTES:
        h._csrf_ok.return_value = False
        _post(h, route, {}, status=403)
        h._csrf_ok.return_value = True
        _post(h, route, {}, status=400, query="unwanted=1")
    h.read_json.assert_not_called()
    for provider in ("unknown", [], None):
        _post(h, keys.PREVIEW, {"provider": provider}, status=400)
    preview = _post(h, keys.PREVIEW, {"provider": "anthropic"})
    for invalid in ("sk-ant-", "sk-openai", "sk-ant-fake\nX=1", "sk-ant-x y", "sk-ant-" + "a" * 4096):
        _post(h, keys.SAVE, _confirmation(preview, invalid), status=400)
    save = api_key_setup._save

    def fail_after_save(*args, **kwargs):
        save(*args, **kwargs)
        raise OSError(PRIVATE)

    monkeypatch.setattr(api_key_setup, "_save", fail_after_save)
    result = _post(h, keys.SAVE, _confirmation(preview, "sk-ant-" + PRIVATE))
    assert result["state"] == "unverified"
    receipt = {"provider": "anthropic", "ticket": preview["ticket"]}
    assert _post(h, keys.RESULT, receipt) == result
    _post(h, keys.SAVE, _confirmation(preview, "sk-ant-next"), status=409)
    assert mcs_util.saved_provider_key_matches("MCS_ANTHROPIC_API_KEY", root, "sk-ant-" + PRIVATE)
    assert mcs_util.private_env_value("MCS_ANTHROPIC_API_KEY", root) is None
