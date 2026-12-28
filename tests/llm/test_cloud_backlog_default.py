"""Synthetic stored-message backlog ends: omitted opens under spending caps, null stops."""
from contextlib import closing

import pytest

import cloud_policy
from ledger import Ledger
from test_anthropic_runtime import routed as routed

CAPS = {"provider": "anthropic", "daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
        "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}
PERIOD = {"window_start": "2026-11-01T00:00:00+09:00", "window_budget_usd": 60}
ROUTES = (("reextract", "reextract_backlog_until", cloud_policy.reextract_backlog_window),
          ("semantic_backlog", "semantic_backlog_until", cloud_policy.semantic_backlog_window))


def _cfg(**block):
    return {"cloud_llm": {"mode": "on", "project_ids": [1], **block}}


@pytest.mark.parametrize("route,key,window", ROUTES)
@pytest.mark.parametrize("end,capped,opened", [
    ("omitted", CAPS, True), ("omitted", PERIOD, True), ("omitted", {}, False),
    (None, CAPS, False), (None, {}, False),
    ("2999-01-01T00:00:00+09:00", CAPS, True), ("2000-01-01T00:00:00+09:00", CAPS, False),
])
def test_backlog_end_and_spending_caps_decide_the_window(monkeypatch, route, key, window, end, capped, opened):
    cfg = _cfg(**capped, **({} if end == "omitted" else {key: end}))
    settings, errors = cloud_policy.cloud_config(cfg)
    # No cap is not a config error: patient-context sends keep their own mode.
    assert errors == [] and settings["mode"] == "on"
    assert window(cfg) is opened
    # Normalized settings normalized again keep "omitted" apart from an explicit null.
    assert (key in settings) is (end != "omitted")
    assert cloud_policy.cloud_config({"cloud_llm": settings}) == (settings, [])
    assert window(settings) is opened
    monkeypatch.delenv(cloud_policy.BACKLOG_WORKER_ENV, raising=False)
    assert not cloud_policy.eligible(cfg, route, 1)                   # resident and tick passes stay local
    monkeypatch.setenv(cloud_policy.BACKLOG_WORKER_ENV, "1")
    assert cloud_policy.eligible(cfg, route, 1) is opened
    assert not cloud_policy.eligible(cfg, route, 2)                   # project scope still applies


@pytest.mark.parametrize("route,key,window", ROUTES)
def test_auto_with_one_provider_capped_keeps_the_default_closed_after_selection(route, key, window):
    import cloud_budget_cli
    one = {"daily_cost_limit_usd": 30, "monthly_cost_limit_usd": 300,
           "provider_budgets": {"anthropic": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}
    every = {**one, "provider_budgets": {**one["provider_budgets"],
                                         "openai": {"daily_cost_limit_usd": 15, "monthly_cost_limit_usd": 150}}}

    def keys(name):
        return True

    def allow():
        return {"state": "absent", "auto_enable": True}

    for block, opened in ((one, False), (every, True), ({**one, "provider": "anthropic"}, True)):
        cfg = _cfg(provider_order=["anthropic", "openai"], **block)
        settings, errors, _held = cloud_policy.select_settings(cfg, keys, allow)
        assert errors == [] and settings["provider"] == "anthropic"
        # The raw config, the selected settings and their re-normalization agree.
        assert window(cfg) is opened and window(settings) is opened
        assert window(cloud_policy.cloud_config({"cloud_llm": settings})[0]) is opened
        if route == "reextract":
            assert cloud_policy.reextract_planned(settings) is opened
        blockers = cloud_budget_cli._backlog_setting_blockers(settings, route, cfg)
        assert ("spending_caps_missing" in blockers) is (not opened)


@pytest.mark.parametrize("key", ["reextract_backlog_until", "semantic_backlog_until"])
def test_the_shown_default_is_not_a_value_a_config_may_hold(key):
    settings = cloud_policy.cloud_config(_cfg(**CAPS))[0]
    assert cloud_policy.backlog_until(settings, key) == cloud_policy.BACKLOG_DEFAULT
    route = key.split("_backlog_until")[0]
    _out, errors = cloud_policy.cloud_config(_cfg(**CAPS, **{key: cloud_policy.BACKLOG_DEFAULT}))
    assert errors == [f"config: cloud_llm_{route}_backlog_invalid"]


def test_semantic_contract_follows_the_open_default_or_an_explicit_declaration():
    assert cloud_policy.semantic_planned(_cfg(**CAPS))
    assert not cloud_policy.semantic_planned(_cfg())
    assert cloud_policy.semantic_planned(_cfg(semantic_backlog_until=None))   # a stopped contract is kept
    assert not cloud_policy.semantic_planned(_cfg(**CAPS, routes=["patient_context", "reextract"]))


def test_reextract_is_planned_by_default_only_with_its_route():
    assert cloud_policy.reextract_planned(_cfg(**CAPS))
    assert not cloud_policy.reextract_planned(_cfg(**CAPS, reextract_backlog_until=None))
    assert not cloud_policy.reextract_planned(_cfg(**CAPS, routes=["patient_context"]))


@pytest.mark.parametrize("route", ["reextract", "semantic_backlog"])
def test_the_stop_switch_still_holds_the_open_default(tmp_path, monkeypatch, route):
    monkeypatch.setenv(cloud_policy.BACKLOG_WORKER_ENV, "1")
    cfg = _cfg(**CAPS)
    with closing(Ledger(str(tmp_path / "synthetic.db"))) as ledger:
        assert cloud_policy.block_reason(ledger, cfg, route, 1) != "scope"
        cloud_policy.stop(ledger)
        assert cloud_policy.stopped(ledger)
        assert cloud_policy.block_reason(ledger, cfg, route, 1) == "paused"


def test_attachment_pages_stay_closed_under_the_open_default(monkeypatch):
    import attachment_extraction
    monkeypatch.setenv(cloud_policy.BACKLOG_WORKER_ENV, "1")
    monkeypatch.setattr(cloud_policy, "api_key", lambda *a: "synthetic-key")
    cfg = _cfg(**CAPS)
    assert cloud_policy.reextract_backlog_window(cfg)
    assert attachment_extraction.requirement(cfg, 1) == (False, None)


@pytest.mark.parametrize("worker", [False, True])
def test_a_local_judge_keeps_every_semantic_phase_local_under_the_open_default(monkeypatch, worker):
    import semantic_policy
    import semantic_transport
    if worker:
        monkeypatch.setenv(cloud_policy.BACKLOG_WORKER_ENV, "1")
    else:
        monkeypatch.delenv(cloud_policy.BACKLOG_WORKER_ENV, raising=False)
    cfg = _cfg(**CAPS)
    explicit = {**cfg, "semantic": {"judge": "jev"}}
    assert cloud_policy.semantic_summary_route_open(cfg)
    monkeypatch.setattr(semantic_policy, "runtime_key_present", lambda cfg, root: False)
    assert semantic_transport.cloud_send_capabilities(cfg) == {"worker": False, "summary": False, "any": False}
    assert semantic_transport.cloud_send_capabilities(explicit) == {"worker": worker, "summary": True, "any": True}
    monkeypatch.setattr(semantic_policy, "runtime_key_present", lambda cfg, root: True)
    assert semantic_transport.cloud_send_capabilities(cfg) == {"worker": worker, "summary": True, "any": True}
    local = {**cfg, "semantic": {"judge": "local"}}
    assert semantic_transport.cloud_send_capabilities(local) == {"worker": False, "summary": False, "any": False}
    assert semantic_transport.cloud_send_capabilities(
        local, settings=cloud_policy.cloud_config(cfg)[0]) == {"worker": False, "summary": False, "any": False}


@pytest.mark.parametrize("initial, live", [({}, {"judge": "jev"}), ({"judge": "jev"}, {}), ({}, {})])
def test_no_key_and_implicit_judge_stop_new_sends_before_reservation_and_dispatch(routed, monkeypatch, initial, live):
    import time
    import cloud_inference
    import semantic_jev
    import semantic_transport

    monkeypatch.setattr(semantic_jev, "api_key", lambda root=None: None)
    monkeypatch.setenv(cloud_policy.BACKLOG_WORKER_ENV, "1")
    ledger, current, calls, reserved, _ = routed
    cfg = _cfg(**CAPS)
    current.update(cfg, semantic=live)
    assert not any(semantic_transport.cloud_send_capabilities(cfg).values())

    def start():
        return cloud_inference.CloudInferenceUnit(ledger, {**cfg, "semantic": initial}, route="semantic_backlog",
            project_id=1, unit_key="synthetic", deadline=time.monotonic() + 60,
            current=lambda: True, dispatch=lambda fn, **kwargs: fn())

    def blocked(unit):
        with pytest.raises(cloud_inference.CloudFallback, match="cloud_send_blocked"):
            unit._current_settings(reserving=True)
        with pytest.raises(cloud_inference.CloudFallback, match="cloud_send_blocked"):
            unit.guard()

    unit = start()
    blocked(unit)
    monkeypatch.setattr(semantic_jev, "api_key", lambda root=None: "synthetic-key")
    # An implicit judge that started locally stays local until the next unit.
    if not initial:
        blocked(unit)
    fresh = start()
    fresh._current_settings(reserving=True)
    fresh.guard()
    assert not calls and not reserved


def test_a_local_judge_starts_no_backlog_worker_and_shows_no_semantic_send(monkeypatch, tmp_path):
    import cloud_backlog_pool
    import cloud_budget_cli
    import semantic_policy
    cfg = _cfg(**CAPS, reextract_backlog_until=None)
    explicit = {**cfg, "semantic": {"judge": "jev"}}
    local = {**cfg, "semantic": {"judge": "local"}}
    settings = cloud_policy.cloud_config(cfg)[0]
    monkeypatch.setattr(semantic_policy, "runtime_key_present", lambda cfg, root: root == tmp_path)
    assert not cloud_policy.semantic_kept_local(cfg, root=tmp_path) and cloud_policy.semantic_kept_local(local)
    # The contract keeps its name: a judge change never renames past answers.
    assert cloud_policy.semantic_planned(local)
    monkeypatch.setattr(cloud_policy, "selected_key", lambda *a: "synthetic-key")
    monkeypatch.setattr(cloud_backlog_pool, "_backlog_admission", lambda *a: (None, None))
    assert cloud_backlog_pool.backlog_admits(tmp_path, cfg, settings, None)
    assert not cloud_backlog_pool.backlog_admits(tmp_path, local, settings, None)
    # A second installation without a Jev key does not start a worker for this route.
    assert not cloud_backlog_pool.backlog_admits(tmp_path / "other", cfg, settings, None)
    assert cloud_backlog_pool.backlog_admits(tmp_path / "other", explicit, settings, None)
    assert "semantic_judge_local" not in cloud_budget_cli._backlog_setting_blockers(settings, "semantic_backlog", cfg)
    assert "semantic_judge_local" not in cloud_budget_cli._backlog_setting_blockers(settings, "semantic_backlog", explicit)
    assert cloud_budget_cli._backlog_setting_blockers(settings, "semantic_backlog", local) == ["semantic_judge_local"]
    assert "semantic_judge_local" not in cloud_budget_cli._backlog_setting_blockers(settings, "reextract", local)
