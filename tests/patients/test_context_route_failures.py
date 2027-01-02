"""A change of overview route cannot turn an unresolved judgement into a skip."""
import json
from unittest.mock import patch

import pytest

import patient_context_quality_receipts as receipts
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import semantic_jev
from anthropic_context_testkit import CFG, _SOURCE_REPAIR_JEV, cloud, drain, runtime, step
from inference_version import CURRENT_VERSION, VERSION_KEY
from test_patient_context_refresh import seed

__all__ = ["cloud", "runtime"]
pytestmark = pytest.mark.usefixtures("audit_before_overview")


def _negative(body, timeout):
    answers = {}
    for name, question in body["questions"].items():
        options = question["criteria"]
        assert "not_supported" in options
        answers[name] = dict(type="choice", choice="not_supported", confidence=1.0,
                             probabilities={k: float(k == "not_supported") for k in options})
    return 200, {}, json.dumps(dict(model=body["model"], answers=answers,
                                   usage=dict(input_tokens=1, output_tokens=1))).encode()


def _advance(clock):
    clock.wall += 3 * 3600
    clock.mono += 3 * 3600


def _cloud_draft(runtime):
    led, _, _ = runtime
    for _ in range(20):
        step(runtime)
        doc, meta = state._latest(led.db, state.KIND, 1)
        if doc and not meta["published"]:
            break
    assert meta["provider"] and not meta["published"]
    return doc, meta


def _capture(led, doc, meta, scope):
    assessment = state._quality_assessment_for_config(CFG)
    led.db.execute("BEGIN")
    try:
        captured = sources._quality_capture(
            led.db, 1, CFG, meta["workday_id"], doc["summary"], assessment, doc["temporal_view"], source_keys=scope)
        # A paid repair hashes the full original identity. Comparison keys must stay outside it.
        snapshot = sources._snapshot(led.db, 1, CFG, source_keys=scope)
        assert captured["identity"] == sources._quality_input(
            led.db, 1, snapshot, captured["facts"], captured["state"], doc["summary"], assessment, doc["temporal_view"])
        return captured["identity"]
    finally:
        led.db.rollback()


def _failed_cloud_draft(runtime, cloud):
    led, clock, _ = runtime
    _cloud_draft(runtime)
    with patch.object(semantic_jev, "JevClient", lambda **kw: _SOURCE_REPAIR_JEV(post_fn=_negative, **kw)):
        assert step(runtime)["reason"] == "summary_quality_pending"
    failure, = led.artifacts(state.QUALITY_FAIL, project_id=1)
    cloud[1][0] = "off"
    _advance(clock)
    return json.loads(failure["meta"])


def test_local_rebuild_waits_for_pass_and_keeps_the_previous_publication(runtime, cloud, monkeypatch):
    monkeypatch.setitem(CFG['semantic'], 'judge', 'jev')
    led, clock, calls = runtime
    seed(led, body="完全合成の居住記録です。")
    drain(runtime)
    shown = state._shown_row(led.db, 1)
    _advance(clock)
    seed(led, mid=2, body="完全合成の追記です。")
    failure = _failed_cloud_draft(runtime, cloud)
    with patch.object(semantic_jev, "api_key", return_value=None):
        assert step(runtime)["status"] == "progressed"
        _, local = state._latest(led.db, state.KIND, 1)
        assert calls and not local.get("provider") and not local["published"]
        snapshot = sources._snapshot(led.db, 1, CFG, source_keys=local["source_scope"])
        keys = readiness._summary_quality_input_keys(led.db, 1, CFG, snapshot, local["workday_id"])
        assert failure["input_key"] in keys and failure["input_key"] != keys[0]
        assert receipts._summary_prior_quality_failure(led.db, 1, keys)
        outcome = step(runtime)
        assert outcome.get("reason") == "summary_quality_deferred", outcome
        assert not led.artifacts(state.QUALITY_SKIP, project_id=1)
        assert state._shown_row(led.db, 1) == shown
        assert readiness.context_view_input(led.db, 1, cfg=CFG)
    _advance(clock)
    drain(runtime)
    assert not receipts._summary_prior_quality_failure(led.db, 1, keys)
    (new_id, _, published), = state._overview_rows(led.db, 1)
    assert new_id != shown[0] and published["published"] and published["quality_audit_key"]
    assert readiness.context_view_input(led.db, 1, cfg=CFG)


def test_legacy_skip_cannot_publish_the_same_failed_input_on_another_route(runtime, cloud):
    led, _, _ = runtime
    seed(led, body="完全合成の居住記録です。")
    failure = _failed_cloud_draft(runtime, cloud)
    with patch.object(semantic_jev, "api_key", return_value=None):
        assert step(runtime)["status"] == "progressed"
        (row_id, doc, meta), = state._overview_rows(led.db, 1)
        assert not meta["published"] and not meta.get("provider")
        identity = _capture(led, doc, meta, meta["source_scope"])
        assert failure["input_key"] != identity["input_key"]
        assert failure["candidate_key"] == identity["candidate_key"]
        # Emulate a previously published SKIPPED row without changing its signed input or audit key.
        led.artifact_add(state.QUALITY_SKIP, json.dumps(dict(status="SKIPPED", reason="not_configured",
            fact_count=len(identity["fact_ids"]), purpose="summary")), project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION, **{k: identity[k] for k in ("input_key", "candidate_key", "audit_key")}})
        meta.update(published=True, quality_audit_key=identity["audit_key"], quality_audit_status="SKIPPED")
        with led.db:
            led.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta), row_id))
        assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


def test_existing_skip_distinguishes_a_different_input_from_a_whole_patient_alias(runtime, cloud, monkeypatch):
    monkeypatch.setitem(CFG['semantic'], 'judge', 'jev')
    led, _, _ = runtime
    seed(led, body="完全合成の居住記録です。")
    with patch.object(semantic_jev, "api_key", return_value=None):
        drain(runtime)
        doc, meta = state._shown(led.db, 1)
        assert meta["quality_audit_status"] == "SKIPPED"
        identity = _capture(led, doc, meta, None)
        # A whole-patient check and a scoped publication can represent exactly the same input.
        skip, = led.artifacts(state.QUALITY_SKIP, project_id=1)
        skipped = json.loads(skip["meta"])
        assert identity["input_key"] != skipped["input_key"]
        assert identity["candidate_key"] == skipped["candidate_key"]
        failure = {VERSION_KEY: CURRENT_VERSION,
                   **{k: identity[k] for k in ("input_key", "candidate_key", "failure_key", "audit_key")}}
        led.artifact_add(state.QUALITY_FAIL, "{}", project_id=1, meta=dict(failure, input_key="0" * 64))
        assert readiness.context_view_input(led.db, 1, cfg=CFG)
        led.artifact_add(state.QUALITY_FAIL, "{}", project_id=1, meta=failure)
        assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


def test_later_pass_on_another_route_allows_skip_until_the_next_failure(runtime, cloud, monkeypatch):
    monkeypatch.setitem(CFG['semantic'], 'judge', 'jev')
    led, clock, _ = runtime
    seed(led, body="完全合成の居住記録です。")
    doc, meta = _cloud_draft(runtime)
    original = _capture(led, doc, meta, meta["source_scope"])
    # A past assessment failed the same candidate. Its judgement does not belong to today's audit.
    failure = {VERSION_KEY: CURRENT_VERSION, "input_key": original["input_key"],
               "candidate_key": original["candidate_key"], "failure_key": "3" * 64, "audit_key": "4" * 64}
    led.artifact_add(state.QUALITY_FAIL, "{}", project_id=1, meta=failure)
    cloud[1][0] = "off"
    local = _capture(led, doc, meta, meta["source_scope"])
    assert local["input_key"] != original["input_key"] and local["candidate_key"] == original["candidate_key"]
    selected = {row["fact_ids"][0] for row in doc["summary"]}
    answers = {fid: dict(choice="supports" if fid in selected else "omission_ok", confidence=1.0)
               for fid in local["fact_ids"]}
    claim = receipts._quality_claim(led, 1, local["input_key"], clock.mono + 60, lambda *_: True)
    assert claim
    try:
        receipts._quality_store_answers(led, 1, local, claim, answers, lambda *_: True, 0.8, selected)
        assert receipts._quality_mark_pass(led, 1, local, claim, selected, lambda *_: True, 0.8)
    finally:
        receipts._quality_release(led, 1, local["input_key"], claim)
    passed, = led.artifacts(state.QUALITY_PASS, project_id=1)
    cloud[1][0] = "on"
    with patch.object(semantic_jev, "api_key", return_value=None):
        assert _capture(led, doc, meta, meta["source_scope"]) == original
        drain(runtime)
        _, published = state._shown(led.db, 1)
        assert published["published"] and published["quality_audit_status"] == "SKIPPED"
        assert readiness.context_view_input(led.db, 1, cfg=CFG)
        assert not led.db.execute("SELECT 1 FROM artifacts WHERE instr(meta, 'alternate_input_keys') "
                                  "OR instr(content, 'alternate_input_keys')").fetchone()
        led.artifact_add(state.QUALITY_FAIL, "{}", project_id=1, meta=dict(failure, audit_key="5" * 64,
                                                                         failure_key="6" * 64))
        led.artifact_add(state.QUALITY_PASS, passed["content"], project_id=1,
                         meta=dict(json.loads(passed["meta"]), candidate_key="7" * 64, audit_key="8" * 64))
        assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


@pytest.mark.parametrize("fixed", [True, False])
def test_failure_also_blocks_a_skip_when_jev_becomes_unavailable_during_the_request(runtime, cloud, monkeypatch, fixed):
    import semantic_transport
    if fixed:
        monkeypatch.setitem(CFG["semantic"], "judge", "jev")
    led, _, _ = runtime
    seed(led, body="完全合成の居住記録です。")
    _failed_cloud_draft(runtime, cloud)
    assert step(runtime)["status"] == "progressed"
    monkeypatch.setattr(semantic_transport, "llm_chat", lambda *a, **kw: pytest.fail("local retry after POST"))
    with patch.object(semantic_jev, "JevClient",
                      lambda **kw: _SOURCE_REPAIR_JEV(post_fn=lambda *_: (402, {}, b""), **kw)):
        outcome = step(runtime)
    assert outcome["status"] == "deferred"
    assert outcome["quality_detail"] == ("prior_failure_blocks_skip" if fixed else "jev_not_evaluated")
    assert not led.artifacts(state.QUALITY_SKIP, project_id=1)
    assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


def test_auto_second_provider_failure_survives_local_rebuild_without_credentials(runtime, cloud):
    import cloud_inference
    import cloud_policy

    led, _, calls = runtime
    # Only the second provider has a synthetic credential during generation.
    settings = dict(provider="auto", provider_order=["openai", "anthropic"], project_ids=[1])
    with patch.dict(CFG, cloud_llm=settings, semantic={**CFG["semantic"], "judge": "jev"}):
        seed(led, body="完全合成の居住記録です。")
        assert state._route(CFG, 1)["provider"]["backend"] == "anthropic"
        failure = _failed_cloud_draft(runtime, cloud)
        settings["mode"] = "off"
        assert cloud_inference.cloud_provider_contract_keyless(
            CFG, route="patient_context", purpose="patient_context")["backend"] == "openai"
        with patch.object(semantic_jev, "api_key", return_value=None):
            assert step(runtime)["status"] == "progressed"
            _, local = state._latest(led.db, state.KIND, 1)
            assert calls and not local.get("provider") and not local["published"]
            snapshot = sources._snapshot(led.db, 1, CFG, source_keys=local["source_scope"])
            with patch.object(cloud_policy, "provider_key", side_effect=AssertionError("credential read")):
                keys = readiness._summary_quality_input_keys(led.db, 1, CFG, snapshot, local["workday_id"])
            assert failure["input_key"] in keys and receipts._summary_prior_quality_failure(led.db, 1, keys)
            assert step(runtime).get("quality_detail") == "prior_failure_blocks_skip"
            assert not led.artifacts(state.QUALITY_SKIP, project_id=1)
            assert readiness.context_view_input(led.db, 1, cfg=CFG) is None


def test_same_failed_assessment_cannot_be_skipped_after_another_route_passes(runtime, cloud):
    led, _, _ = runtime
    seed(led, body="完全合成の居住記録です。")
    failure = _failed_cloud_draft(runtime, cloud)
    doc, meta = state._latest(led.db, state.KIND, 1)
    drain(runtime)
    assert readiness.context_view_input(led.db, 1, cfg=CFG)
    cloud[1][0] = "on"
    original = _capture(led, doc, meta, meta["source_scope"])
    assert original["failure_key"] == failure["failure_key"]
    snapshot = sources._snapshot(led.db, 1, CFG, source_keys=meta["source_scope"])
    keys = readiness._summary_quality_input_keys(led.db, 1, CFG, snapshot, meta["workday_id"])
    assert not receipts._summary_prior_quality_failure(led.db, 1, keys)
    assert receipts._quality_failed(led.db, 1, original)
    selected = {row["fact_ids"][0] for row in doc["summary"]}
    assert not receipts._quality_skip_evidence(
        led.db, 1, original, selected, 0.8, alternate_input_keys=keys[1:])


def test_capture_shares_only_matching_scopes_and_only_for_this_patients_failures(runtime, cloud):
    led, _, _ = runtime
    seed(led, body="完全合成の居住記録です。")
    doc, meta = _cloud_draft(runtime)
    scope = meta["source_scope"]

    def capture():
        led.db.execute("BEGIN")
        try:
            with patch.object(sources, "_snapshot", wraps=sources._snapshot) as reads, \
                    patch.object(sources, "_current_scans_snapshot", wraps=sources._current_scans_snapshot) as scans:
                captured = sources._quality_capture(
                    led.db, 1, CFG, meta["workday_id"], doc["summary"], state._quality_assessment_for_config(CFG),
                    doc["temporal_view"], source_keys=scope)
            return captured["alternate_input_keys"], reads.call_count, scans.call_count
        finally:
            led.db.rollback()

    failure = {VERSION_KEY: CURRENT_VERSION, "input_key": "1" * 64, "candidate_key": "2" * 64,
               "audit_key": "3" * 64, "failure_key": "4" * 64}
    led.ensure_patient(2)
    led.artifact_add(state.QUALITY_FAIL, "{}", project_id=2, meta=failure)
    assert capture() == (None, 1, 1)
    led.artifact_add(state.QUALITY_FAIL, "{}", project_id=1, meta=failure)
    aliases, reads, scans = capture()
    assert (reads, scans) == (2, 3)
    assert None not in aliases and len(set(aliases)) == 5
    # After an arrival, the whole patient no longer represents the publication's cohort.
    seed(led, mid=2, body="別の完全合成の追記です。")
    narrower, reads, scans = capture()
    assert (reads, scans) == (2, 3)
    assert len(narrower) == 2 and set(narrower) < set(aliases)
