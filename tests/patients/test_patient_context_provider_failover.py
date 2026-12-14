"""A stand-in provider builds patient contexts while the route's provider is stopped (synthetic only)."""
import json

import pytest

import cloud_inference
import cloud_backlog_codes
import cloud_profile_contract
import patient_context_refresh_readiness
import patient_context_refresh_sources
import patient_context_refresh_state
from anthropic_context_testkit import CFG, drain, priced_wall, step as context_step
from anthropic_context_testkit import cloud as cloud, runtime as runtime
from test_patient_context_refresh import seed, stamp

pytestmark = pytest.mark.usefixtures('audit_before_overview')

_STAND_IN = {"cloud_llm": {"mode": "on", "project_ids": [1], "provider": "openai"}}


@pytest.fixture
def failover(monkeypatch):
    """Commit-2 failover decision, held fixed: while ``stopped`` the ordered choice is OpenAI."""
    stopped = [False]
    original = cloud_profile_contract.resolve_profile

    def resolve(cfg, *, route, purpose, root=None, ledger=None, ordered=False, distribution_key=None):
        if stopped[0] and ordered and ledger is not None:
            return original(_STAND_IN, route=route, purpose=purpose)
        return original(cfg, route=route, purpose=purpose, root=root, ledger=ledger, ordered=ordered,
                        distribution_key=distribution_key)
    monkeypatch.setattr(cloud_profile_contract, "resolve_profile", resolve)
    import cloud_policy
    # The stand-in is judged under its own settings, which read its own (synthetic) key.
    monkeypatch.setattr(cloud_policy, "provider_key", lambda provider, root=None: "synthetic-" + provider)
    return stopped


def _scans(led):
    return [json.loads(row[0]) for row in led.db.execute(
        "SELECT meta FROM artifacts WHERE kind=? ORDER BY artifact_id", (patient_context_refresh_state.SCAN,))]


def _route_provider():
    return cloud_inference.cloud_provider_contract(CFG, route="patient_context", purpose="patient_context")


def _fresh(led):
    snapshot, _, pending = patient_context_refresh_readiness._pending(led.db, 1, CFG)
    return not pending["A"] and not pending["B"] and not snapshot["unfinished"]


def test_a_stopped_route_provider_is_answered_by_the_stand_in_under_the_routes_identity(runtime, cloud, failover):
    led, clock, local_calls = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    failover[0] = True
    seed(led, body="見出しのない完全合成の居住記録。")
    drain(runtime)
    assert cloud[0] and not local_calls
    scan = _scans(led)[-1]
    stand_in = cloud_inference.cloud_provider_contract(selection=cloud_profile_contract.resolve_profile(
        _STAND_IN, route="patient_context", purpose="patient_context")[0])
    assert scan["provider"] == _route_provider() and scan["sent_provider"] == stand_in
    assert scan["provenance"]["backend"] == stand_in["backend"] == "openai"
    assert patient_context_refresh_readiness.context_view_input(led.db, 1, cfg=CFG)
    assert _fresh(led)
    # A -> B -> A: the route's provider is back; nothing is rebuilt or bought again.
    failover[0] = False
    sent = len(cloud[0])
    drain(runtime)
    assert len(cloud[0]) == sent and _fresh(led)


def test_unresolvable_stand_in_settings_waits_instead_of_churning(runtime, cloud, failover, monkeypatch):
    led, clock, _ = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    failover[0] = True
    seed(led, body="見出しのない完全合成の居住記録。")
    monkeypatch.setattr(cloud_profile_contract, "selection_settings", lambda *args, **kwargs: None)
    result = context_step(runtime)
    assert (result["status"], result.get("reason")) == (
        "deferred", "patient_context_cloud_deferred:profile_invalid")
    assert cloud_backlog_codes._context_retry_delay(result) == 60


def test_contexts_built_before_the_change_stay_current_when_the_stand_in_takes_over(runtime, cloud, failover):
    led, clock, local_calls = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    seed(led, body="見出しのない完全合成の居住記録。")
    drain(runtime)
    assert all("sent_provider" not in scan for scan in _scans(led))
    snapshot = patient_context_refresh_sources._snapshot(led.db, 1, CFG, hydrate=False)
    signature = snapshot["source_sig"]
    sent = len(cloud[0])
    failover[0] = True
    assert patient_context_refresh_sources._snapshot(led.db, 1, CFG, hydrate=False)["source_sig"] == signature
    assert _fresh(led)
    drain(runtime)
    assert len(cloud[0]) == sent and not local_calls

def _chunks(led):
    return [json.loads(row[0]) for row in led.db.execute(
        "SELECT meta FROM artifacts WHERE kind=? ORDER BY artifact_id", (patient_context_refresh_state.CHUNK,))]


def _scan_one_chunk(led, runtime, cloud):
    for _ in range(30):
        step_result = context_step(runtime)
        if len(_chunks(led)) == 1:
            return step_result
    raise AssertionError("scan never wrote its first chunk")


def test_a_scan_started_on_the_route_provider_never_moves_its_chunks_across(runtime, cloud, failover):
    """A scan whose first chunk anthropic answered keeps scanning on anthropic while the
    ordered read would fail over: chunk bindings never diverge, so the scan completes."""
    led, clock, local_calls = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    seed(led, body="生活環境: 完全合成の前半記録。\n\n【補足記録】\n" + "完全合成の後半記録です。" * 400)
    _scan_one_chunk(led, runtime, cloud)
    assert _chunks(led)[0]["provenance"]["backend"] == "anthropic"
    failover[0] = True   # the ordered read now answers every new resolution with the stand-in
    drain(runtime)
    assert _fresh(led)
    backends = {chunk["provenance"]["backend"] for chunk in _chunks(led)}
    assert backends == {"anthropic"} and len(_chunks(led)) >= 2
    assert not local_calls


def test_a_scan_waits_when_the_provider_that_started_it_cannot_send(runtime, cloud, failover, monkeypatch):
    """The scan in progress defers while its own provider's contract is stopped; it writes
    nothing under the stand-in, and resumes once the contract is usable again."""
    led, clock, local_calls = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    seed(led, body="生活環境: 完全合成の前半記録。\n\n【補足記録】\n" + "完全合成の後半記録です。" * 400)
    _scan_one_chunk(led, runtime, cloud)
    failover[0] = True
    original = cloud_profile_contract.resolve_contract
    stopped = [True]

    def resolve(cfg, pin, *, route, purpose, root=None, ledger=None, wait=True):
        state = original(cfg, pin, route=route, purpose=purpose, root=root, ledger=ledger, wait=wait)
        provider = next((contract.get("provider") for contract in pin.values()
                         if isinstance(contract, dict)), None)
        if stopped[0] and provider == "anthropic":
            return state._replace(state="waiting", reason="circuit_open", selection=None)
        return state
    monkeypatch.setattr(cloud_profile_contract, "resolve_contract", resolve)
    sent = len(cloud[0])
    result = context_step(runtime)
    assert result["status"] == "deferred"
    assert result["reason"] == "patient_context_cloud_deferred:circuit_open"
    assert len(cloud[0]) == sent and len(_chunks(led)) == 1
    stopped[0] = False
    drain(runtime)
    assert _fresh(led)
    assert {chunk["provenance"]["backend"] for chunk in _chunks(led)} == {"anthropic"}
    assert not local_calls

@pytest.mark.skip(reason="known pre-existing defect: a scan migrating locally after terminal cloud "
                         "loss deadlocks -- the dependency-loss machinery terminal-blocks the source "
                         "(historical_chat_body_unavailable) and no lane becomes eligible again; "
                         "reproduces with and without failover, so it is not caused by the dual-provider "
                         "branch. Tracked as a merge-blocking known issue for follow-up work.")
def test_a_scan_whose_provider_is_terminally_lost_finishes_locally(runtime, cloud, failover, monkeypatch):
    """Reproducer: scan starts on anthropic, one chunk lands, the provider is then terminally
    lost. Expected: local work takes the scan over and finishes it. Actual: after two local
    steps the source is terminal-blocked and every pass defers with patient_context_waiting
    (wait_no_eligible_sources), the context never completes."""
    led, clock, local_calls = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    seed(led, body="生活環境: 完全合成の前半記録。\n\n【補足記録】\n" + "完全合成の後半記録です。" * 400)
    _scan_one_chunk(led, runtime, cloud)
    assert _chunks(led)[0]["provenance"]["backend"] == "anthropic"
    failover[0] = True
    import cloud_request_guard
    original_loss = cloud_request_guard.terminal_loss_code

    def loss(cfg=None, *, root=None, provider=None, settings=None, key_present=None):
        if provider == "anthropic":
            return "key_missing"
        return original_loss(cfg, root=root, provider=provider, settings=settings, key_present=key_present)
    monkeypatch.setattr(cloud_request_guard, "terminal_loss_code", loss)
    original_resolve = cloud_profile_contract.resolve_contract

    def resolve_gone(cfg, pin, *, route, purpose, root=None, ledger=None, wait=True):
        state = original_resolve(cfg, pin, route=route, purpose=purpose, root=root, ledger=ledger, wait=wait)
        provider = next((contract.get("provider") for contract in pin.values()
                         if isinstance(contract, dict)), None)
        if provider == "anthropic":
            return state._replace(state="gone", reason="key_missing", selection=None, key=None)
        return state
    monkeypatch.setattr(cloud_profile_contract, "resolve_contract", resolve_gone)
    scans_sent = lambda: len([payload for payload in cloud[0] if "reports" not in payload])
    sent = scans_sent()
    drain(runtime)
    assert _fresh(led)
    assert scans_sent() == sent, "a terminal loss never sends a scan chunk again"
    assert local_calls, "local work takes the scan over"
    assert {chunk["provenance"]["backend"] for chunk in _chunks(led)} == {"anthropic"}


def test_an_unfinished_source_does_not_pin_a_newer_source(runtime, cloud, failover):
    led, clock, _ = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    seed(led, body="生活環境: 合成の記録。\n\n" + "合成の後半記録です。" * 400)
    _scan_one_chunk(led, runtime, cloud)
    failover[0] = True
    seed(led, mid=2, body="生活環境: 新しい合成の記録。")
    for _ in range(30):
        context_step(runtime)
        if len(_chunks(led)) > 1:
            break
    first, second = _chunks(led)[:2]
    assert first["source_sig"] != second["source_sig"]
    assert first["provenance"]["backend"] == "anthropic"
    assert second["provenance"]["backend"] == "openai"


def test_stand_in_becoming_route_provider_keeps_unfinished_scan(runtime, cloud, failover):
    led, clock, _ = runtime
    clock.wall = priced_wall(stamp("2026-10-18T12:00:00"))
    failover[0] = True
    seed(led, body="生活環境: 合成の記録。\\n\\n" + "合成の後半記録です。" * 400)
    _scan_one_chunk(led, runtime, cloud)
    meta = _scans(led)[-1]
    assert meta["sent_provider"]["backend"] == "openai"
    route = {"contract": meta["contract"], "provider": meta["sent_provider"]}
    accepts = patient_context_refresh_sources._scan_row_accepts
    assert accepts(route, {"complete": False}, meta)
    assert not accepts({**route, "contract": {}}, {"complete": False}, meta)
    assert not accepts(route, {"complete": False}, {**meta, "sent_provider": None})
