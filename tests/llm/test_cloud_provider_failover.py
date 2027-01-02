"""Under provider auto, a provider stopped for its account or key yields to the next usable one (synthetic only)."""
from contextlib import closing
from datetime import datetime
import json
import time

import pytest

import cloud_policy
import cloud_profile_contract
import external_transfer
import mcs_util
import cloud_circuit
from ledger import Ledger


def _credentials(root, keys):
    # Keep both switches on so removing a key tests that key's absence alone.
    env = root / ".env"
    env.write_text("MCS_ANTHROPIC_ENABLED=on\nMCS_OPENAI_ENABLED=on\n" + keys)
    env.chmod(0o600)


@pytest.fixture
def world(tmp_path, monkeypatch):
    now = datetime(2026, 12, 22, 12, tzinfo=cloud_policy.JST).timestamp()
    monkeypatch.setattr(cloud_policy.time, "time", lambda: now)
    for name in ("MCS_ANTHROPIC_API_KEY", "MCS_OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    import cloud_inference
    monkeypatch.setattr(cloud_inference, "HOME", str(tmp_path))
    _credentials(tmp_path, "MCS_ANTHROPIC_API_KEY=synthetic-a\nMCS_OPENAI_API_KEY=synthetic-b\n")
    with closing(Ledger(str(tmp_path / "ledger.db"))) as db:
        yield tmp_path, db


def _cfg(root, **kw):
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [1], "provider": "auto",
                         "provider_order": ["anthropic", "openai"], **kw}}
    (root / "config.json").write_text(json.dumps(cfg))
    return cfg


def _stop(db, provider, kind="payment_required"):
    db.db.execute("BEGIN IMMEDIATE")
    with db.db:
        cloud_circuit._write_provider_stop_tx(db, provider, kind)


def _choose(root, db, cfg, route="reextract", purpose="backlog"):
    return cloud_profile_contract.resolve_profile(cfg, route=route, purpose=purpose, root=str(root),
                                                  ledger=db, ordered=True)


@pytest.mark.parametrize("route,purpose", [("reextract", "backlog"), ("semantic_backlog", "quality_repair")])
@pytest.mark.parametrize("kind", ["payment_required", "auth_error"])
def test_a_stopped_provider_yields_to_the_next_usable_one_both_ways(world, route, purpose, kind):
    root, db = world
    cfg = _cfg(root)
    assert _choose(root, db, cfg, route, purpose)[0]["provider"] == "anthropic"
    _stop(db, "anthropic", kind)
    selection, errors = _choose(root, db, cfg, route, purpose)
    assert errors == [] and selection["provider"] == "openai"
    # The other direction: openai first, openai stopped, anthropic takes the work.
    cfg = _cfg(root, provider_order=["openai", "anthropic"])
    cloud_policy.resume(db)
    _stop(db, "openai", kind)
    selection, errors = _choose(root, db, cfg, route, purpose)
    assert errors == [] and selection["provider"] == "anthropic"


@pytest.mark.parametrize("model", [None, "gpt-6-luna", "claude-haiku-5-5"])
def test_auto_offers_every_keyed_provider_under_its_own_models(world, model):
    """A shared cloud_llm.model belongs to its owner: the other provider keeps its default."""
    root, _db = world
    cfg = _cfg(root, **({"model": model} if model else {}))
    offered = cloud_profile_contract.offered_profiles(cfg, str(root))
    assert {name: {contract["provider"] for contract in profiles.values()} for name, profiles in offered.items()} \
        == {"anthropic": {"anthropic"}, "openai": {"openai"}}
    assert offered["anthropic"]["backlog"]["model"] == "claude-haiku-5-5"
    assert offered["anthropic"]["quality_repair"]["profile"] == "sonnet56-high"
    assert (offered["openai"]["backlog"]["model"], offered["openai"]["backlog"]["effort"]) == (
        "gpt-6-luna", "low" if model == "gpt-6-luna" else "medium")
    for env, provider in (("MCS_ANTHROPIC_API_KEY=synthetic-a\n", "anthropic"),
                          ("MCS_OPENAI_API_KEY=synthetic-b\n", "openai")):
        _credentials(root, env)
        settings, errors = cloud_policy.resolve_settings(cfg, str(root))
        assert (settings["provider"], settings["mode"], errors) == (provider, "on", [])
        assert list(cloud_profile_contract.offered_profiles(cfg, str(root))) == [provider]


@pytest.mark.parametrize("block", [{"model": "gpt-6-luna"}, {"profiles": {}}, {"profiles": {"backlog": "luna-medium"}},
                                   {"provider_profiles": {"openai": {"backlog": "luna-medium"}}}])
def test_a_setting_of_one_provider_never_stops_the_other(world, block):
    """The settings resolved for the selected provider stay valid when a send reads them again."""
    root, _db = world
    settings, errors = cloud_policy.resolve_settings(_cfg(root, **block), str(root))
    assert (settings["provider"], errors) == ("anthropic", [])
    assert cloud_policy.cloud_config({"cloud_llm": settings})[1] == []
    assert cloud_policy.in_scope(settings, "reextract", 1)
    assert cloud_policy.send_stops(_cfg(root, **block), str(root))[2:] == ("on", [])


def test_only_providers_that_may_take_new_work_are_offered(world):
    root, _db = world
    caps = {"daily_cost_limit_usd": 1, "monthly_cost_limit_usd": 10}

    def offered(**block):
        return list(cloud_profile_contract.offered_profiles(_cfg(root, **block), str(root)))
    assert offered(provider_order=["openai", "anthropic"]) == ["openai", "anthropic"]
    assert offered(provider="openai") == ["openai"]
    assert offered(provider_order=["anthropic"]) == ["anthropic"]
    assert offered(provider_budgets={"anthropic": caps}) == ["anthropic"], "a provider without its cap never sends"
    external_transfer.require(str(root))
    external_transfer.acknowledge(by="synthetic", reason="synthetic", services=["openai"],
                                  confirm_human=True, root=str(root))
    assert offered() == ["openai"]


def test_the_price_notice_covers_the_other_provider_in_use(world, monkeypatch):
    root, _db = world
    cfg = _cfg(root)
    settings, _errors = cloud_policy.resolve_settings(cfg, str(root))
    real = cloud_profile_contract.price_info
    monkeypatch.setattr(cloud_profile_contract, "price_info", lambda model, now=None: {
        **real(model, now), **({"price_valid_until": "2026-12-23"} if model == "gpt-6.2-sol" else {})})
    assert settings["provider"] == "anthropic"
    assert cloud_profile_contract.earliest_price_info(cfg, settings, str(root))["price_model"] == "gpt-6.2-sol"
    named = _cfg(root, provider="anthropic")
    assert cloud_profile_contract.earliest_price_info(named, settings, str(root))["price_model"].startswith("claude-")


def test_every_provider_stopped_keeps_the_first_with_its_reason(world):
    root, db = world
    cfg = _cfg(root)
    _stop(db, "anthropic")
    _stop(db, "openai", "auth_error")
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["payment_required"]


def test_a_keyless_alternate_is_skipped(world):
    root, db = world
    _credentials(root, "MCS_ANTHROPIC_API_KEY=synthetic-a\n")
    cfg = _cfg(root)
    _stop(db, "anthropic")
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["payment_required"]


def test_an_alternate_without_facility_approval_is_skipped(world):
    root, db = world
    external_transfer.require(str(root))
    external_transfer.acknowledge(by="synthetic", reason="synthetic", services=["anthropic"],
                                  confirm_human=True, root=str(root), now=1_790_000_000)
    cfg = _cfg(root)
    _stop(db, "anthropic")
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["payment_required"]


def test_an_alternate_over_its_own_cap_is_skipped(world, monkeypatch):
    root, db = world
    cfg = _cfg(root)
    real = cloud_policy.budget_block_reason

    def capped(ledger, settings, *, selection=None, **kwargs):
        if selection is not None and selection["provider"] == "openai":
            return "provider_daily_cap"
        return real(ledger, settings, selection=selection, **kwargs)
    monkeypatch.setattr(cloud_policy, "budget_block_reason", capped)
    _stop(db, "anthropic")
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["payment_required"]


def _cap_only(monkeypatch, provider, code):
    """Make ``code`` the budget verdict for ``provider`` alone (a synthetic cap)."""
    real = cloud_policy.budget_block_reason

    def capped(ledger, settings, *, selection=None, **kwargs):
        if selection is not None and selection["provider"] == provider:
            return code
        return real(ledger, settings, selection=selection, **kwargs)
    monkeypatch.setattr(cloud_policy, "budget_block_reason", capped)


@pytest.mark.parametrize("code", ["provider_daily_cap", "provider_monthly_cap"])
def test_a_provider_over_its_own_cap_yields_to_the_next_usable_one(world, monkeypatch, code):
    root, db = world
    cfg = _cfg(root)
    _cap_only(monkeypatch, "anthropic", code)
    selection, errors = _choose(root, db, cfg)
    assert errors == [] and selection["provider"] == "openai"
    # Both over their own caps: nothing takes over, the first keeps its reason.
    real = cloud_policy.budget_block_reason
    monkeypatch.setattr(cloud_policy, "budget_block_reason", lambda *a, **k: code)
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == [code]
    monkeypatch.setattr(cloud_policy, "budget_block_reason", real)


@pytest.mark.parametrize("code", ["provider_daily_cap", "provider_monthly_cap"])
def test_a_provider_cap_another_provider_takes_over_waits_instead_of_going_local(world, monkeypatch, code):
    import cloud_send_admission
    root, db = world
    model = _choose(root, db, _cfg(root))[0]["model"]
    _cap_only(monkeypatch, "anthropic", code)

    def verdict(cfg):
        refused = cloud_policy.refusal_code(cfg, code, model=model, root=str(root), route="reextract",
                                            project_id=1, ledger=db)
        return refused, cloud_send_admission.classify_refusal("pre_send", refused, progress=True)

    assert verdict(_cfg(root)) == ("provider_failover", "defer")
    # An explicit provider stays pinned: its own cap keeps its fixed classification.
    assert verdict(_cfg(root, provider="anthropic"))[0] == code


def test_a_cap_too_small_for_this_request_goes_local_though_another_provider_can_send(world):
    """The choice of provider prices no request text, so it would pick the capped one every pass."""
    import cloud_send_admission
    root, db = world
    code = "provider_daily_cap_unreachable"
    model = _choose(root, db, _cfg(root))[0]["model"]
    assert cloud_policy.refusal_code(_cfg(root), code, model=model, root=str(root), route="patient_context",
                                     project_id=1, ledger=db) == code
    assert {cloud_send_admission.classify_refusal("pre_send", code, progress=progress)
            for progress in (True, False)} == {"local"}


@pytest.mark.parametrize("code", ["daily_cost_cap", "monthly_cap", "window_cap"])
def test_shared_caps_hold_every_provider_alike(world, monkeypatch, code):
    root, db = world
    cfg = _cfg(root)
    monkeypatch.setattr(cloud_policy, "budget_block_reason", lambda *a, **k: code)
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == [code]


def test_global_stops_and_caps_never_fail_over(world):
    root, db = world
    cfg = _cfg(root)
    # A neutral payment row (written before provider stops existed) stops every provider.
    import cloud_usage_record
    from anthropic_client import AnthropicError
    cloud_usage_record._circuit_result(db, AnthropicError("payment_required"))
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["payment_required"]
    cloud_policy.resume(db)
    cloud_policy.stop(db)
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["paused"]


def test_an_explicit_provider_stays_pinned(world):
    root, db = world
    cfg = _cfg(root, provider="anthropic")
    _stop(db, "anthropic")
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["payment_required"]


@pytest.mark.parametrize("purpose", ["patient_context", "quality_repair"])
def test_patient_context_also_moves_to_the_alternate(world, purpose):
    root, db = world
    cfg = _cfg(root)
    _stop(db, "anthropic")
    selection, errors = _choose(root, db, cfg, "patient_context", purpose)
    assert errors == [] and selection["provider"] == "openai"
    _credentials(root, "MCS_ANTHROPIC_API_KEY=synthetic-a\n")
    selection, errors = _choose(root, db, cfg, "patient_context", purpose)
    assert selection["provider"] == "anthropic" and errors == ["payment_required"]


def _unit(db, cfg, route="reextract"):
    import cloud_inference
    return cloud_inference.CloudInferenceUnit(db, cfg, route=route, project_id=1, unit_key="synthetic",
                                              deadline=time.monotonic() + 60, current=lambda: True,
                                              dispatch=lambda fn, **_kw: fn())


def test_a_unit_on_the_alternate_sends_under_that_providers_own_contract_and_key(world):
    import openai_client
    root, db = world
    cfg = _cfg(root)
    first = _unit(db, cfg)
    assert first.pin is None and first.selection["provider"] == "anthropic"
    _stop(db, "anthropic")
    unit = _unit(db, cfg)
    assert unit.selection["provider"] == "openai" and unit.model == openai_client.MODEL
    assert unit.pin == cloud_profile_contract.route_contract(cfg, {"provider": "openai"}, route="reextract",
                                                             purpose="backlog", root=str(root))
    assert isinstance(unit.client, openai_client.OpenAIClient)


def test_backlog_workers_take_new_work_on_the_alternate_while_the_primary_is_stopped(world):
    import cloud_backlog_pool
    root, db = world
    cfg = _cfg(root)
    settings = cloud_policy.resolve_settings(cfg, str(root))[0]
    _stop(db, "anthropic")
    assert cloud_backlog_pool._backlog_admission(str(root), cfg, settings, db, "reextract") == (None, None)
    _stop(db, "openai")
    assert cloud_backlog_pool._backlog_admission(str(root), cfg, settings, db, "reextract")[1] == "payment_required"


def test_a_stand_in_that_cannot_send_gets_no_settings(world):
    root, db = world
    cfg = _cfg(root)
    settings = cloud_policy.resolve_settings(cfg, str(root))[0]
    _stop(db, "anthropic")
    selection = _choose(root, db, cfg)[0]

    def judged():
        return cloud_profile_contract.selection_settings(cfg, settings, selection, route="reextract",
                                                         purpose="backlog", root=str(root))
    assert judged()["provider"] == "openai"
    cfg["cloud_llm"]["mode"] = "dry_run"
    assert judged() is None
    cfg["cloud_llm"]["mode"] = "on"
    _credentials(root, "MCS_ANTHROPIC_API_KEY=synthetic-a\n")
    assert judged() is None


def test_status_names_the_provider_serving_while_the_configured_one_is_stopped(world):
    root, db = world
    cfg = _cfg(root)
    assert cloud_profile_contract.serving_provider(cfg, db, str(root)) is None
    _stop(db, "anthropic")
    assert cloud_profile_contract.serving_provider(cfg, db, str(root)) == "openai"
    _stop(db, "openai")
    assert cloud_profile_contract.serving_provider(cfg, db, str(root)) is None


def test_a_stand_in_send_reaches_the_alternate_and_is_reserved_at_its_price(world, monkeypatch):
    from contextlib import nullcontext
    import cloud_backlog
    import openai_client
    root, db = world
    cfg = _cfg(root)
    monkeypatch.setattr(cloud_policy, "send_route", lambda route: True)
    monkeypatch.setattr(cloud_backlog, "request_slot", lambda *_args: nullcontext(True))
    monkeypatch.setattr(cloud_backlog, "owner_alive", lambda: True)
    import cloud_inference
    monkeypatch.setattr(cloud_inference, "load_config", lambda: cfg)
    received = []

    def request(self, method, body, timeout, **kwargs):
        received.append(body)
        return 200, {}, json.dumps({"status": "completed", "model": body["model"], "service_tier": "default",
            "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "{}"}]}],
            "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3,
                      "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}}).encode()
    monkeypatch.setattr(openai_client.OpenAIClient, "request", request)
    _stop(db, "anthropic")
    unit = _unit(db, cfg)
    response = unit("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert response["status"] == 200 and len(received) == 1
    assert received[0]["model"] == openai_client.MODEL
    reserve, = db.artifacts("cloud_usage_reserve")
    assert json.loads(reserve["meta"])["model"] == openai_client.MODEL
    assert db.artifacts("cloud_usage_result")


@pytest.mark.parametrize("kind", ["payment_required", "auth_error", "account_suspected"])
def test_an_account_stop_another_provider_takes_over_waits_instead_of_going_local(world, kind):
    """A unit still on the stopped provider waits for the next pass, which sends through the
    alternate; with no alternate (an explicit provider, or every provider stopped) it goes local."""
    import cloud_send_admission
    root, db = world
    model = _choose(root, db, _cfg(root))[0]["model"]
    if kind == cloud_circuit.SUSPECT_CLASS:
        db.db.execute("BEGIN IMMEDIATE")
        with db.db:
            cloud_circuit.write_provider_suspect_tx(db, "anthropic", "distinct_units")
    else:
        _stop(db, "anthropic", kind)

    def verdict(cfg):
        code = cloud_policy.refusal_code(cfg, kind, model=model, root=str(root), route="reextract",
                                         project_id=1, ledger=db)
        return code, cloud_send_admission.classify_refusal("pre_send", code, progress=True)

    assert verdict(_cfg(root)) == ("provider_failover", "defer")
    assert verdict(_cfg(root, provider="anthropic")) == (kind, "local")
    _stop(db, "openai")
    assert verdict(_cfg(root)) == (kind, "local")


def _trip(db, provider, kind="transport"):
    """Trip one provider's own circuit with consecutive transient failures."""
    from anthropic_client import AnthropicError
    error = (AnthropicError(kind, retryable=True, status=200) if kind == "contract_error"
             else AnthropicError(kind, retryable=True))
    for _ in range(cloud_circuit._CIRCUIT_FAILURE_LIMIT):
        cloud_circuit.record_circuit_result(db, error, kind="cloud_circuit", provider=provider)


def test_a_provider_circuit_open_yields_to_the_next_usable_one(world):
    root, db = world
    cfg = _cfg(root)
    assert _choose(root, db, cfg)[0]["provider"] == "anthropic"
    _trip(db, "anthropic")
    selection, errors = _choose(root, db, cfg)
    assert errors == [] and selection["provider"] == "openai"
    # openai's own circuit is independent: tripping it too sends nothing anywhere new.
    _trip(db, "openai")
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["transport"]


def test_a_provider_circuit_open_in_the_other_direction(world):
    root, db = world
    cfg = _cfg(root, provider_order=["openai", "anthropic"])
    _trip(db, "openai")
    selection, errors = _choose(root, db, cfg)
    assert errors == [] and selection["provider"] == "anthropic"


def test_provider_neutral_circuit_rows_hold_every_provider(world):
    """Rows without a provider key (pricing faults, everything written before the split)
    hold both providers alike: a shared outage never fails over."""
    from anthropic_client import AnthropicError
    root, db = world
    cfg = _cfg(root)
    for _ in range(cloud_circuit._CIRCUIT_FAILURE_LIMIT):
        cloud_circuit.record_circuit_result(db, AnthropicError("transport", retryable=True),
                                            kind="cloud_circuit")
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["transport"]


def test_a_pricing_fault_latches_provider_neutrally_even_with_a_provider(world):
    from anthropic_client import AnthropicError
    root, db = world
    cfg = _cfg(root)
    cloud_circuit.record_circuit_result(db, AnthropicError("pricing_unverified"),
                                        kind="cloud_circuit", provider="anthropic")
    rows = db.artifacts("cloud_circuit")
    assert len(rows) == 1 and rows[0]["model"] == ""
    selection, errors = _choose(root, db, cfg)
    assert selection["provider"] == "anthropic" and errors == ["pricing_unverified"]


def test_one_providers_failures_count_on_its_own_circuit_only(world):
    from anthropic_client import AnthropicError
    root, db = world
    cloud_circuit.record_circuit_result(db, AnthropicError("transport", retryable=True),
                                        kind="cloud_circuit", provider="anthropic")
    assert cloud_circuit._circuit_state(db, kind="cloud_circuit", provider="anthropic")["consecutive_failures"] == 1
    assert cloud_circuit._circuit_state(db, kind="cloud_circuit", provider="openai")["consecutive_failures"] == 0
    assert cloud_circuit._circuit_state(db, kind="cloud_circuit")["consecutive_failures"] == 0
    # A success on openai leaves anthropic's count untouched.
    cloud_circuit.record_circuit_result(db, None, kind="cloud_circuit", provider="openai")
    assert cloud_circuit._circuit_state(db, kind="cloud_circuit", provider="anthropic")["consecutive_failures"] == 1
    cloud_circuit.record_circuit_result(db, None, kind="cloud_circuit", provider="anthropic")
    assert cloud_circuit._circuit_state(db, kind="cloud_circuit", provider="anthropic")["consecutive_failures"] == 0


def test_resume_closes_every_providers_circuit(world):
    root, db = world
    cfg = _cfg(root)
    _trip(db, "anthropic")
    _trip(db, "openai")
    cloud_policy.resume(db)
    selection, errors = _choose(root, db, cfg)
    assert errors == [] and selection["provider"] == "anthropic"


def test_a_contract_error_on_one_provider_moves_new_work(world):
    root, db = world
    cfg = _cfg(root)
    _trip(db, "anthropic", kind="contract_error")
    selection, errors = _choose(root, db, cfg)
    assert errors == [] and selection["provider"] == "openai"


def test_distribution_assigns_a_stable_provider_per_key(world):
    root, db = world
    cfg = _cfg(root)
    seen = {}
    for n in range(40):
        key = ("patient_context", n + 1)
        provider = cloud_profile_contract.distributed_provider(cfg, key)
        assert provider in ("anthropic", "openai")
        assert cloud_profile_contract.distributed_provider(cfg, key) == provider  # stable
        seen[provider] = seen.get(provider, 0) + 1
    # 40 keys reach both providers (a degenerate hash would put them all on one).
    assert set(seen) == {"anthropic", "openai"}


def test_new_work_follows_its_assigned_provider(world):
    root, db = world
    cfg = _cfg(root)
    openai_key = next(("patient_context", n) for n in range(1, 200)
                      if cloud_profile_contract.distributed_provider(cfg, ("patient_context", n)) == "openai")
    selection, errors = cloud_profile_contract.resolve_profile(
        cfg, route="patient_context", purpose="patient_context", root=str(root), ledger=db,
        ordered=True, distribution_key=openai_key)
    assert errors == [] and selection["provider"] == "openai"
    # Without a key the first provider in the order leads, exactly as before.
    selection, errors = cloud_profile_contract.resolve_profile(
        cfg, route="patient_context", purpose="patient_context", root=str(root), ledger=db, ordered=True)
    assert errors == [] and selection["provider"] == "anthropic"


def test_an_unusable_assigned_provider_yields_to_the_primary(world):
    root, db = world
    cfg = _cfg(root)
    openai_key = next(("patient_context", n) for n in range(1, 200)
                      if cloud_profile_contract.distributed_provider(cfg, ("patient_context", n)) == "openai")
    _trip(db, "openai")
    selection, errors = cloud_profile_contract.resolve_profile(
        cfg, route="patient_context", purpose="patient_context", root=str(root), ledger=db,
        ordered=True, distribution_key=openai_key)
    assert errors == [] and selection["provider"] == "anthropic"


def test_an_explicit_provider_disables_distribution(world):
    root, db = world
    cfg = _cfg(root, provider="openai")
    assert cloud_profile_contract.distributed_provider(cfg, ("patient_context", 1)) is None
    selection, errors = cloud_profile_contract.resolve_profile(
        cfg, route="patient_context", purpose="patient_context", root=str(root), ledger=db,
        ordered=True, distribution_key=("patient_context", 1))
    assert errors == [] and selection["provider"] == "openai"


def test_a_distributed_send_reaches_the_assigned_provider(world, monkeypatch):
    from contextlib import nullcontext
    import cloud_backlog
    import openai_client
    root, db = world
    cfg = _cfg(root)
    monkeypatch.setattr(cloud_policy, "send_route", lambda route: True)
    monkeypatch.setattr(cloud_backlog, "request_slot", lambda *_args: nullcontext(True))
    monkeypatch.setattr(cloud_backlog, "owner_alive", lambda: True)
    import cloud_inference
    monkeypatch.setattr(cloud_inference, "load_config", lambda: cfg)
    received = []

    def request(self, method, body, timeout, **kwargs):
        received.append(body)
        return 200, {}, json.dumps({"status": "completed", "model": body["model"], "service_tier": "default",
            "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "{}"}]}],
            "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3,
                      "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}}).encode()
    monkeypatch.setattr(openai_client.OpenAIClient, "request", request)
    openai_unit_key = next(str(n) for n in range(1, 400)
                           if cloud_profile_contract.distributed_provider(cfg, ("reextract", str(n))) == "openai")
    direct = cloud_inference.CloudInferenceUnit(db, cfg, route="reextract", project_id=1,
        unit_key=openai_unit_key, deadline=time.monotonic() + 60,
        current=lambda: True, dispatch=lambda fn, **kw: fn())
    assert direct.selection["provider"] == "openai" and direct.pin is not None
    response = direct("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert response["status"] == 200 and len(received) == 1
    assert received[0]["model"] == openai_client.MODEL
    reserve, = db.artifacts("cloud_usage_reserve")
    assert json.loads(reserve["meta"])["model"] == openai_client.MODEL
def _anthropic_reply(received):
    def request(self, method, body, timeout, **kwargs):
        received.append(body)
        return 200, {}, json.dumps({"model": body["model"], "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "{\"synthetic\":\"answer\"}"}],
            "usage": {"input_tokens": 2, "output_tokens": 1}}).encode()
    return request


def _openai_reply(received):
    def request(self, method, body, timeout, **kwargs):
        received.append(body)
        return 200, {}, json.dumps({"status": "completed", "model": body["model"], "service_tier": "default",
            "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "{\"synthetic\":\"answer\"}"}]}],
            "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3,
                      "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}}}).encode()
    return request


def _cloud_harness(world, monkeypatch):
    from contextlib import nullcontext
    import cloud_backlog
    import cloud_inference
    import anthropic_client
    import openai_client
    root, db = world
    cfg = _cfg(root)
    monkeypatch.setattr(cloud_policy, "send_route", lambda route: True)
    monkeypatch.setattr(cloud_backlog, "request_slot", lambda *_args: nullcontext(True))
    monkeypatch.setattr(cloud_backlog, "owner_alive", lambda: True)
    monkeypatch.setattr(cloud_inference, "load_config", lambda: cfg)
    anthropic_calls, openai_calls = [], []
    monkeypatch.setattr(anthropic_client.AnthropicClient, "request", _anthropic_reply(anthropic_calls))
    monkeypatch.setattr(openai_client.OpenAIClient, "request", _openai_reply(openai_calls))
    key = next(str(n) for n in range(1, 400)
               if cloud_profile_contract.distributed_provider(cfg, ("reextract", str(n))) == "openai")

    def unit(selection=None):
        return cloud_inference.CloudInferenceUnit(db, cfg, selection=selection, route="reextract", project_id=1,
            unit_key=key, deadline=time.monotonic() + 60, current=lambda: True,
            dispatch=lambda fn, **_kw: fn(), input_binding="synthetic-input")
    return db, cfg, key, unit, anthropic_calls, openai_calls


@pytest.mark.parametrize("explicit", [False, True])
def test_a_predistribution_answer_is_adopted_by_the_unit_its_key_now_assigns(world, monkeypatch, explicit):
    """The pre-distribution regime sent every unit on the primary provider; a page whose key
    now assigns to the alternate resumes that shape and adopts its paid answer -- no second
    bill, no deadlock."""
    import cloud_inference  # noqa: F401  (harness patches it)
    db, cfg, key, unit, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    state = {"distribute": False}
    real = cloud_profile_contract.distributed_provider
    monkeypatch.setattr(cloud_profile_contract, "distributed_provider",
                        lambda cfg_, key_: real(cfg_, key_) if state["distribute"] else None)
    first = unit()
    assert first.pin is None and first.selection["provider"] == "anthropic"
    response = first("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert response["status"] == 200 and len(anthropic_calls) == 1
    state["distribute"] = True
    assert cloud_profile_contract.distributed_provider(cfg, ("reextract", key)) == "openai"
    _stop(db, "anthropic")
    alternate = _choose(world[0], db, cfg)[0]
    assert alternate["provider"] == "openai"
    resumed = unit(alternate if explicit else None)
    assert resumed.pin is None and resumed.selection["provider"] == "anthropic"
    answer = resumed("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert answer["reused_response"] is True and answer["text"] == "{\"synthetic\":\"answer\"}"
    assert len(anthropic_calls) == 1 and not openai_calls


def test_an_unpinned_quality_repair_recovers_its_paid_history(world, monkeypatch):
    """A quality repair no parent pinned stands alone: its own paid reservation is the only
    continuity it has. Redistribution after the fact must not move it -- the answer it
    already paid for is recovered, never bought twice on the alternate provider."""
    import cloud_inference  # noqa: F401  (harness patches it)
    db, cfg, key, unit, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    state = {"distribute": False}
    real = cloud_profile_contract.distributed_provider
    monkeypatch.setattr(cloud_profile_contract, "distributed_provider",
                        lambda cfg_, key_: real(cfg_, key_) if state["distribute"] else None)

    def repair():
        return cloud_inference.CloudInferenceUnit(db, cfg, route="reextract", project_id=1,
            unit_key=key, deadline=time.monotonic() + 60, current=lambda: True,
            dispatch=lambda fn, **_kw: fn(), input_binding="synthetic-input", purpose="quality_repair")
    first = repair()
    assert first.pin is None and first.selection["provider"] == "anthropic"
    response = first("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert response["status"] == 200 and len(anthropic_calls) == 1
    state["distribute"] = True
    assert cloud_profile_contract.distributed_provider(cfg, ("reextract", key)) == "openai"
    resumed = repair()
    assert resumed.pin is None and resumed.selection["provider"] == "anthropic"
    answer = resumed("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert answer["reused_response"] is True and len(anthropic_calls) == 1 and not openai_calls


def test_an_unpaid_account_rejection_does_not_pin_the_unit(world, monkeypatch):
    """A reservation the provider refused before any work -- no charge, no answer now or
    later -- holds no continuity worth keeping: it must not anchor the unit to the stopped
    provider while the alternate stands ready. Undetermined rows still pin."""
    import anthropic_errors
    import cloud_inference  # noqa: F401  (harness patches it)
    db, cfg, key, unit, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    monkeypatch.setattr(cloud_profile_contract, "distributed_provider", lambda cfg_, key_: None)

    def refuse(self, method, body, timeout, **kwargs):
        anthropic_calls.append(body)
        return 400, {}, json.dumps({"type": "error", "error": {
            "type": "invalid_request_error",
            "message": anthropic_errors.CREDIT_BALANCE_400_PREFIX + " (synthetic)."}}).encode()
    import anthropic_client
    monkeypatch.setattr(anthropic_client.AnthropicClient, "request", refuse)
    first = unit()
    assert first.pin is None and first.selection["provider"] == "anthropic"
    import cloud_send_admission
    with pytest.raises(cloud_send_admission.CloudFallback):
        first("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert len(anthropic_calls) == 1
    assert cloud_circuit.account_stop(db, "anthropic") is not None
    resumed = cloud_inference.CloudInferenceUnit(db, cfg, route="reextract", project_id=1,
        unit_key=key, deadline=time.monotonic() + 60, current=lambda: True,
        dispatch=lambda fn, **_kw: fn(), input_binding="synthetic-input")
    assert resumed.selection["provider"] == "openai"
    answer = resumed("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert answer["status"] == 200 and len(openai_calls) == 1 and len(anthropic_calls) == 1


def test_pinned_history_outranks_an_explicit_caller_pin(world, monkeypatch):
    """A caller pin says where new sends go; the paid reservation is what the unit already
    is. A unit constructed with a pin that names another provider adopts the pin its paid
    work was written under instead -- its answer stays recoverable, no second bill."""
    import cloud_inference  # noqa: F401  (harness patches it)
    db, cfg, key, unit, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    first = unit()
    assert first.pin is not None and first.selection["provider"] == "openai"
    response = first("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert response["status"] == 200 and len(openai_calls) == 1
    wrong_pin = cloud_profile_contract.route_contract(
        cfg, {"provider": "anthropic"}, route="reextract", purpose="backlog",
        root=cloud_inference.HOME)
    assert wrong_pin is not None
    resumed = cloud_inference.CloudInferenceUnit(db, cfg, route="reextract", project_id=1,
        unit_key=key, deadline=time.monotonic() + 60, current=lambda: True,
        dispatch=lambda fn, **_kw: fn(), input_binding="synthetic-input", pin=wrong_pin)
    assert resumed.pin is not None and resumed.selection["provider"] == "openai"
    answer = resumed("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert answer["reused_response"] is True and len(openai_calls) == 1 and not anthropic_calls


def test_unpinned_history_drops_an_explicit_caller_pin(world, monkeypatch):
    """Paid work written under the unpinned scope keeps that scope even when the caller
    pins the unit: pinning it now would rebind the input and close the answer's recovery."""
    import cloud_inference  # noqa: F401  (harness patches it)
    db, cfg, key, unit, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    state = {"distribute": False}
    real = cloud_profile_contract.distributed_provider
    monkeypatch.setattr(cloud_profile_contract, "distributed_provider",
                        lambda cfg_, key_: real(cfg_, key_) if state["distribute"] else None)
    first = unit()
    assert first.pin is None and first.selection["provider"] == "anthropic"
    response = first("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert response["status"] == 200 and len(anthropic_calls) == 1
    caller_pin = cloud_profile_contract.route_contract(
        cfg, {"provider": "anthropic"}, route="reextract", purpose="backlog",
        root=cloud_inference.HOME)
    assert caller_pin is not None
    resumed = cloud_inference.CloudInferenceUnit(db, cfg, route="reextract", project_id=1,
        unit_key=key, deadline=time.monotonic() + 60, current=lambda: True,
        dispatch=lambda fn, **_kw: fn(), input_binding="synthetic-input", pin=caller_pin)
    assert resumed.pin is None
    answer = resumed("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert answer["reused_response"] is True and len(anthropic_calls) == 1 and not openai_calls


def test_a_distributed_answer_is_adopted_while_its_provider_is_stopped(world, monkeypatch):
    """A unit whose provider answered before a transient stop resumes the contract its paid
    work belongs to: it still adopts the answer instead of failing over or re-buying."""
    import cloud_inference  # noqa: F401  (harness patches it)
    db, cfg, key, unit, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    first = unit()
    assert first.pin is not None and first.selection["provider"] == "openai"
    response = first("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert response["status"] == 200 and len(openai_calls) == 1
    _stop(db, "openai")
    resumed = unit()
    assert resumed.pin is not None and resumed.selection["provider"] == "openai"
    answer = resumed("synthetic prompt", deadline=time.monotonic() + 60, max_tokens=100)
    assert answer["reused_response"] is True and answer["text"] == "{\"synthetic\":\"answer\"}"
    assert len(openai_calls) == 1 and not anthropic_calls


def test_repair_keeps_the_unpinned_parent_when_distribution_changes(world, monkeypatch):
    root, db = world
    cfg = _cfg(root)
    monkeypatch.setattr(cloud_profile_contract, "distributed_provider", lambda *_: "anthropic")
    parent = _unit(db, cfg)
    assert parent.pin is None and parent.selection["provider"] == "anthropic"
    monkeypatch.setattr(cloud_profile_contract, "distributed_provider", lambda *_: "openai")
    repair = parent.spawn_quality_repair()
    assert repair.pin is None and repair.selection["provider"] == "anthropic"
    assert repair.purpose == "quality_repair"


@pytest.mark.parametrize("settled", [False, True])
def test_only_proven_unsent_reservations_release_the_distributed_provider(world, monkeypatch, settled):
    from test_cloud_resend_guard import _result

    db, _, _, unit, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    first = unit()
    assert first.selection["provider"] == "openai"
    assert first.provider_fixed is False          # its pin comes from the distribution of new work
    reservation = first.reserve(first.client.body("synthetic prompt", first.selection["max_tokens"], None), 30)
    if settled:
        first.result(reservation, _result(reservation, "not_sent", None))
    _cap_only(monkeypatch, "openai", "provider_daily_cap")
    resumed = unit()
    assert resumed.selection["provider"] == ("anthropic" if settled else "openai")
    assert resumed.provider_fixed is not settled
    assert not openai_calls and not anthropic_calls


@pytest.mark.parametrize("bad", [[], {}, None, "unknown", "anthropic"])
def test_unverifiable_context_pin_holds_the_unit_without_replacing_it(world, monkeypatch, bad):
    import cloud_inference

    db, cfg, key, _, anthropic_calls, openai_calls = _cloud_harness(world, monkeypatch)
    pin = cloud_profile_contract.route_contract(
        cfg, {"provider": "openai"}, route="patient_context", purpose="patient_context",
        root=cloud_inference.HOME)

    def unit():
        return cloud_inference.CloudInferenceUnit(
            db, cfg, route="patient_context", project_id=1, unit_key=key, pin=pin,
            deadline=time.monotonic() + 60, current=lambda: True,
            dispatch=lambda fn, **kw: fn(), input_binding="synthetic-input")

    first = unit()
    assert first.provider_fixed is True           # the caller's own pin
    first.reserve(first.client.body("synthetic prompt", first.selection["max_tokens"], None), 30)
    assert unit().pin == pin
    damaged = {**pin, "quality_repair": {**pin["quality_repair"], "provider": bad}}
    with db.db:
        db.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.pin',json(?)) "
                      "WHERE kind='cloud_usage_reserve'", (json.dumps(damaged),))
    before = db.db.total_changes
    with pytest.raises(cloud_inference.CloudObservationIncomplete, match="cloud_profile_unverified"):
        unit()
    assert db.db.total_changes == before and not db.db.in_transaction
    assert not openai_calls and not anthropic_calls
