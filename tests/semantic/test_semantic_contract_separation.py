"""Synthetic contract tests for #899 fingerprint separation, #1407/#1408 constant removal, and #851 LP6/LP8."""
from __future__ import annotations

import attachment_inference
import cloud_llm_status
import extract_llm_prompts
import patient_context_refresh_state as context_state
import semantic_candidate as candidate
import semantic_jev
import semantic_policy
import semantic_publication as v4
import semantic_reprocess as reprocess
from candidate_testkit import approved_config
from semantic_testkit import _ledger, _message, _patient


def test_evaluation_and_runtime_meaning_fingerprints_separate_wiring_from_contract(monkeypatch):
    shadow_cfg = {"semantic": {"mode": "assist", "project_ids": [1], "fact_source": "shadow"}}
    canonical_cfg = {"semantic": {"mode": "assist", "project_ids": [1], "fact_source": "canonical"}}
    assert candidate.candidate_fingerprint(shadow_cfg) == candidate.evaluation_fingerprint(shadow_cfg)
    assert candidate.evaluation_fingerprint(shadow_cfg) != candidate.evaluation_fingerprint(canonical_cfg)
    assert candidate.runtime_meaning_fingerprint(shadow_cfg) == candidate.runtime_meaning_fingerprint(canonical_cfg)

    changed_threshold = {
        "semantic": {**shadow_cfg["semantic"], "match_threshold": 0.85},
    }
    assert candidate.runtime_meaning_fingerprint(changed_threshold) != candidate.runtime_meaning_fingerprint(shadow_cfg)

    before_meaning = candidate.runtime_meaning_fingerprint(shadow_cfg)
    before_eval = candidate.evaluation_fingerprint(shadow_cfg)
    monkeypatch.setattr(candidate, "MEANING_CONTRACT_VERSION", candidate.MEANING_CONTRACT_VERSION + 1)
    assert candidate.runtime_meaning_fingerprint(shadow_cfg) != before_meaning
    assert candidate.evaluation_fingerprint(shadow_cfg) != before_eval


def test_shadow_wiring_change_reuses_passed_results_and_contract_change_requires_reeval(monkeypatch):
    shadow_cfg = {"semantic": {"mode": "assist", "project_ids": [1], "fact_source": "shadow"}}
    canonical_cfg = {"semantic": {"mode": "assist", "project_ids": [1], "fact_source": "canonical"}}
    passed_under_shadow = [
        {
            "status": "PASS",
            "evaluation_fingerprint": candidate.evaluation_fingerprint(shadow_cfg),
            "runtime_meaning_fingerprint": candidate.runtime_meaning_fingerprint(shadow_cfg),
        },
        {
            "status": "PASS",
            "evaluation_fingerprint": candidate.evaluation_fingerprint(shadow_cfg),
            "runtime_meaning_fingerprint": candidate.runtime_meaning_fingerprint(shadow_cfg),
        },
    ]

    # Wiring-only switch (shadow -> canonical): previously passed records stay reused.
    wiring_only = candidate.classify_candidate_reuse(passed_under_shadow, canonical_cfg)
    assert wiring_only["reused_count"] == 2
    assert wiring_only["reeval_required_count"] == 0
    assert wiring_only["total_count"] == 2

    # Mixed records: separate reused passed results from failed / stale-contract records.
    mixed = [
        passed_under_shadow[0],
        {
            "status": "PASS",
            "evaluation_fingerprint": "0" * 64,
            "runtime_meaning_fingerprint": "1" * 64,
        },
        {
            "status": "NEEDS_REVIEW",
            "runtime_meaning_fingerprint": candidate.runtime_meaning_fingerprint(shadow_cfg),
        },
        {
            "status": "PASS",
            "candidate_fingerprint": candidate.evaluation_fingerprint(shadow_cfg),
        },
    ]
    mixed_shadow = candidate.classify_candidate_reuse(mixed, shadow_cfg)
    assert mixed_shadow["reused_count"] == 2
    assert mixed_shadow["reeval_required_count"] == 2

    mixed_canonical = candidate.classify_candidate_reuse(mixed, canonical_cfg)
    # Record 0 has runtime_meaning_fingerprint (reused across wiring); record 3 is legacy
    # evaluation-only so it fails closed to reeval_required on wiring switch.
    assert mixed_canonical["reused_count"] == 1
    assert mixed_canonical["reeval_required_count"] == 3

    # Evaluation-contract change forces re-evaluation of all records.
    monkeypatch.setattr(candidate, "MEANING_CONTRACT_VERSION", candidate.MEANING_CONTRACT_VERSION + 1)
    contract_changed = candidate.classify_candidate_reuse(passed_under_shadow, canonical_cfg)
    assert contract_changed["reused_count"] == 0
    assert contract_changed["reeval_required_count"] == 2


def test_reprocess_reuse_summary_and_policy_bind_runtime_meaning_fingerprint(tmp_path):
    summary = reprocess.reprocess_reuse_summary({
        "current": 3,
        "current_skipped": 1,
        "legacy_passed": 2,
        "pending": 4,
        "repair_required": 1,
        "failed": 2,
        "paused": 5,
    })
    assert summary == {"reused_count": 6, "reeval_required_count": 7}

    shadow_cfg = {"semantic": {"mode": "assist", "project_ids": [1], "fact_source": "shadow"}}
    canonical_cfg = approved_config({"semantic": {"mode": "assist", "project_ids": [1], "fact_source": "canonical"}})
    shadow_scfg, shadow_err = semantic_policy.semantic_config(shadow_cfg, key_present=True)
    canon_scfg, canon_err = semantic_policy.semantic_config(canonical_cfg, key_present=True)
    assert not shadow_err and not canon_err
    assert shadow_scfg["candidate_fingerprint"] != canon_scfg["candidate_fingerprint"]
    assert shadow_scfg["runtime_meaning_fingerprint"] == canon_scfg["runtime_meaning_fingerprint"]

    # Policy fingerprints for shadow and canonical remain distinct (canonical boundary is never widened).
    assert semantic_policy.policy_fingerprint(shadow_scfg) != semantic_policy.policy_fingerprint(canon_scfg)


def test_unused_extract_constants_removed():
    assert not hasattr(attachment_inference, "_CHECKPOINT_SCHEMA")
    assert hasattr(attachment_inference, "_CHECKPOINT_KIND")
    assert not hasattr(extract_llm_prompts, "FEWSHOT_SELECTION_VERSION")


def test_lp6_keyless_default_is_local_and_external_is_never_a_fallback(monkeypatch):
    # Fresh config without Jev key defaults to local judge.
    scfg_no_key, errors = semantic_policy.semantic_config({}, key_present=False)
    assert not errors
    assert scfg_no_key["mode"] == "assist"
    assert scfg_no_key["judge"] == "local"
    assert semantic_policy.local_judge(scfg_no_key) is True
    assert semantic_policy.local_judge_available(scfg_no_key) is True
    assert semantic_policy.external_jev_send_allowed(scfg_no_key, True) is False
    assert semantic_policy.jev_available(scfg_no_key, True) is False
    assert semantic_policy.judge_available(scfg_no_key, False) is True
    assert semantic_policy.review_held(
        {}, False, lambda: {"state": "acknowledged", "acknowledged": {"services": []}},
    ) is False

    # Present Jev key with omitted judge preserves external Jev default.
    scfg_with_key, errors = semantic_policy.semantic_config({}, key_present=True)
    assert not errors
    assert scfg_with_key["judge"] == "jev"
    assert semantic_policy.local_judge(scfg_with_key) is False
    assert semantic_policy.local_judge_available(scfg_with_key) is False
    assert semantic_policy.external_jev_send_allowed(scfg_with_key, True) is True
    assert semantic_policy.external_jev_send_allowed(scfg_with_key, False) is False
    assert semantic_policy.judge_available(scfg_with_key, True) is True
    assert semantic_policy.judge_available(scfg_with_key, False) is False

    # Explicit local judge is never switched to external Jev even when a Jev key is present.
    scfg_local, errors = semantic_policy.semantic_config(
        {"semantic": {"mode": "assist", "project_ids": [1], "judge": "local", "daily_request_budget": 100}},
        key_present=True,
    )
    assert not errors
    assert semantic_policy.local_judge(scfg_local) is True
    assert semantic_policy.external_jev_send_allowed(scfg_local, True) is False
    assert semantic_policy.local_judge_available(scfg_local) is True

    # Explicit external Jev without key never falls back to local.
    scfg_jev_no_key, errors = semantic_policy.semantic_config(
        {"semantic": {"judge": "jev"}}, key_present=False,
    )
    assert not errors
    assert scfg_jev_no_key["judge"] == "jev"
    assert semantic_policy.local_judge_available(scfg_jev_no_key) is False
    assert semantic_policy.external_jev_send_allowed(scfg_jev_no_key, False) is False
    assert semantic_policy.judge_available(scfg_jev_no_key, False) is False

    # Patient context schedule key stays consistent with key_present=True policy, and
    # credential tag tracks Jev key changes whenever judge is not pinned to local.
    review = {"state": "not_required", "auto_enable": True}
    budget = {"daily_cost_limit_usd": 3, "monthly_cost_limit_usd": 22}
    cfg = {"cloud_llm": {"provider": "anthropic", "provider_budgets": {"anthropic": budget},
                         "routes": ["semantic_backlog"], "project_ids": [1]}}
    policy_keyed, _ = semantic_policy.semantic_config(cfg, key_present=True)
    assert context_state._quality_schedule_key(cfg) == context_state._quality_schedule_key(
        cfg, context_state._quality_assessment(policy_keyed),
    )
    dest = cloud_llm_status.destinations(cfg, {"anthropic"}, review, 1_800_000_000, jev_key_present=True)
    assert dest is not None and "semantic_backlog" in dest["routes"]
    local = cloud_llm_status.destinations(cfg, {"anthropic"}, review, 1_800_000_000, jev_key_present=False)
    assert local is not None and local["routes"] == [] and local["providers"] == []

    monkeypatch.setattr(semantic_jev, "api_key", lambda root=None, require_explicit=False: "synthetic-key-a")
    tag_a = context_state.quality_credential_tag({})
    monkeypatch.setattr(semantic_jev, "api_key", lambda root=None, require_explicit=False: "synthetic-key-b")
    tag_b = context_state.quality_credential_tag({})
    assert tag_a != tag_b
    assert context_state.quality_credential_tag({"semantic": {"judge": "local"}}) == (
        context_state.quality_credential_tag({"semantic": {"judge": "local"}})
    )

    # Automatic legacy judgments can use either judge, including in assist
    # mode. Explicit selection and Jev-only candidate approvals stay pinned.
    policies_omitted, errs_omitted = context_state._receipt_policies(cfg)
    assert not errs_omitted and [p["judge"] for p in policies_omitted] == ["jev", "local"]
    policies_mode, errs_mode = context_state._receipt_policies(
        {**cfg, "semantic": {"mode": "assist", "project_ids": [1]}},
    )
    assert not errs_mode and [p["judge"] for p in policies_mode] == ["jev", "local"]
    for setting in ({"judge": "jev"}, {"fact_source": "shadow"}):
        fixed, errs = context_state._receipt_policies(
            {**cfg, "semantic": {"mode": "assist", "project_ids": [1], **setting}},
        )
        assert not errs and [p["judge"] for p in fixed] == ["jev"]
    policies_local, errs_local = context_state._receipt_policies({**cfg, "semantic": {"judge": "local"}})
    assert not errs_local and [p["judge"] for p in policies_local] == ["local"]


def test_lp8_fact_source_helpers_unify_canonical_and_shadow_dispatch(tmp_path):
    assert v4.is_canonical("canonical") is True
    assert v4.is_canonical({"fact_source": "canonical"}) is True
    assert v4.is_canonical("shadow") is False
    assert v4.is_shadow("shadow") is True
    assert v4.is_shadow({"fact_source": "shadow"}) is True
    assert v4.uses_v2_facts("legacy") is False
    assert v4.uses_v2_facts("shadow") is True
    assert v4.uses_v2_facts("canonical") is True
    assert v4.fact_artifact_kind("canonical") == semantic_policy.KIND_FACTS_V2
    assert v4.fact_artifact_kind("shadow") == semantic_policy.KIND_FACTS
    assert v4.fact_artifact_kind("legacy") == semantic_policy.KIND_FACTS

    db = _ledger(tmp_path)
    try:
        _patient(db, 1)
        db.save_messages([_message(mid=1, pid=1)])
        v4.record_stage_for("shadow", db, 1, 1, "a" * 64, "b" * 64, "s0_prep", "done")
        v4.record_diagnostic_for("shadow", db, 1, 1, "a" * 64, "b" * 64, "PENDING", [{"code": "x"}])
        assert db.db.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0

        v4.record_stage_for("canonical", db, 1, 1, "a" * 64, "b" * 64, "s0_prep", "done")
        v4.record_diagnostic_for("canonical", db, 1, 1, "a" * 64, "b" * 64, "PENDING", [{"code": "x"}])
        kinds = [row[0] for row in db.db.execute("SELECT kind FROM artifacts ORDER BY artifact_id")]
        assert kinds == [v4.KIND_V4_STAGE, v4.KIND_V4_DIAG]

        doc = {"version": "semantic-facts/v2", "facts": []}
        assert v4.canonical_target_doc("shadow", db.db, 1, "a" * 64, {1: doc}) is None
        assert v4.canonical_target_doc("canonical", db.db, 1, "a" * 64, {1: doc}) == doc
    finally:
        db.close()
