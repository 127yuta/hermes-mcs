"""Read automatic local judgments only with proof for the same thread and target."""
from contextlib import closing
import json

from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from mcs_contract import Message
import semantic_fact_stages
import semantic_jev as jev
import semantic_policy as policy
import semantic_publication
import semantic_store as store
import semantic_summary_stages
import semantic_transport


def _thread(ledger):
    ledger.ensure_patient(1)
    ledger.save_messages([
        Message(mid, 1, parent, 1, "合成", "user", "", "", "2026-01-01T00:00:00+09:00",
                f"<p>合成の確認依頼{mid}</p>", "full", False, 0)
        for mid, parent in ((1, None), (2, 1))], project_id=1)
    return store.thread_bundle(ledger.db, 1, 1)


def _policies(**extra):
    base, errors = policy.jev_scope_policy({"local_llm": {"model": "synthetic-judge"}})
    assert not errors
    base.update(extra)
    local = policy.local_fallback_candidate(base)
    assert local is not None
    return base, local


def _record(ledger, bundle, mid, scfg):
    fp = bundle["source_fingerprint"]
    model = jev.model_in_use(scfg)
    meta = {VERSION_KEY: CURRENT_VERSION, "schema": policy.SCHEMA_VERSION,
            "fingerprint": fp, "policy_fingerprint": policy.policy_fingerprint(scfg),
            **policy.judge_meta(scfg)}
    bundle_id = ledger.artifact_add(policy.KIND_BUNDLE, json.dumps(bundle), 1, 1, model, meta)
    verdicts = store._partial_assessment({key: {"noul": 0.9} for key in jev.active_propositions(scfg)}, scfg)
    assessment_id = ledger.artifact_add(
        policy.KIND_ASSESS, json.dumps({"target_message_id": mid, "verdicts": verdicts, "detail": {}}),
        1, mid, model, {**meta, "technical_status": "complete", "model": model,
                        "registry": jev.REGISTRY_VERSION, "jev_input": store.assessment_input(bundle, mid, scfg)})
    return bundle_id, assessment_id


def _summary(ledger, bundle, mid, scfg):
    members = {m["message_id"]: m for m in bundle["members"]}
    fp, key = bundle["source_fingerprint"], policy.policy_fingerprint(scfg)
    summary = {"claims": [{"text": "合成の要約"}], "limitations": [], "audit_status": "PASS"}
    facts = [{"fact_id": "example", "statement": "合成の確認依頼"}]
    ledger.artifact_add(policy.KIND_FACTS, json.dumps({"facts": facts}), 1, mid, "synthetic-judge",
                        {VERSION_KEY: CURRENT_VERSION, "fingerprint": fp, "schema": policy.SCHEMA_VERSION})
    result = {"summary": summary, "findings": [], "repaired": False,
              "producer": {"providers": [], "complete": False, "source_receipt": {"model": "synthetic-judge", "requests": []}},
              "claim_input_binding": store.claim_input_binding(
                  1, mid, fp, key, members[mid]["revision"], summary, facts)}
    with ledger.db:
        semantic_summary_stages._write_result(ledger, 1, mid, result, fp, members, "PASS", key,
                                              scfg["summary_mode"], model=jev.model_in_use(scfg))


def _state(ledger, mid, scfg):
    row = ledger.db.execute("SELECT m.*,p.project_id AS patient_id,p.fetch_reason FROM messages m "
                            "JOIN patients p USING(project_id) WHERE message_id=?", (mid,)).fetchone()
    return store.reprocess_target_state(ledger, row, scfg, cfg={})


def test_mixed_thread_does_not_requeue_either_judge(tmp_path):
    with closing(Ledger(str(tmp_path / "ledger.db"))) as ledger, semantic_transport.local_model_scope("synthetic-judge"):
        bundle = _thread(ledger)
        base, local = _policies()
        for mid, scfg in ((1, base), (2, local)):
            _record(ledger, bundle, mid, scfg)
            _summary(ledger, bundle, mid, scfg)
        assert _state(ledger, 1, base) == "current"
        assert _state(ledger, 2, local) == "current"
        assert _state(ledger, 2, base) == "current"
        report = semantic_fact_stages.proposition_quality_report(ledger, 1, base)
        assert report["messages"] == 2 and report["superseded"] == 0
        assert _state(ledger, 2, dict(base, _fallback_model="changed")) != "current"
        assert _state(ledger, 2, dict(base, match_threshold=0.95)) != "current"
        assert _state(ledger, 2, dict(base, _fallback_model=None)) != "current"


def test_projection_expiry_is_bound_to_the_recorded_judge(tmp_path):
    with closing(Ledger(str(tmp_path / "ledger.db"))) as ledger:
        bundle = _thread(ledger)
        base, local = _policies(fact_source="canonical")
        for mid, scfg in ((1, base), (2, local)):
            _record(ledger, bundle, mid, scfg)
            ledger.artifact_add(policy.KIND_FACT_PROJ, "{}", 1, mid, meta={
                VERSION_KEY: CURRENT_VERSION, "fingerprint": bundle["source_fingerprint"],
                "policy_fingerprint": policy.policy_fingerprint(scfg)})
        assert semantic_publication.invalidate_projections(ledger.db, base) == 0
        assert semantic_publication.invalidate_projections(ledger.db, dict(base, _fallback_model="changed")) == 1
        assert semantic_publication.invalidate_projections(ledger.db, dict(base, mode="off")) == 1


def test_no_cross_target_or_unproven_local_adoption(tmp_path):
    with closing(Ledger(str(tmp_path / "ledger.db"))) as ledger:
        bundle = _thread(ledger)
        base, local = _policies()
        key = policy.policy_fingerprint(local)
        bid, aid = _record(ledger, bundle, 2, local)

        def read(mid=2):
            return store.bundle_policy(ledger.db, bundle, base, policy=key, message_id=mid)

        assert read() == local
        assert read(1) is None
        for changed in (dict(bundle, root_id=2), dict(bundle, project_id=2)):
            assert store.bundle_policy(ledger.db, changed, base, policy=key, message_id=2) is None
        assert store.bundle_policy(ledger.db, bundle, base, policy=key) == local
        for rid in (bid, aid):
            for mutation in ("model='wrong'", "meta=json_set(meta,'$.invalidated',1)",
                             "meta=json_remove(meta,'$.fallback_from_policy')",
                             "meta=json_set(meta,'$.judge_prompt','old')",
                             "meta=json_set(meta,'$.fingerprint','old')",
                             "meta=json_set(meta,'$.judge_model','other')",
                             "meta=json_set(meta,'$.policy_fingerprint','other')",
                             "content='{}'"):
                ledger.db.execute(f"UPDATE artifacts SET {mutation} WHERE artifact_id=?", (rid,))
                assert read() is None, mutation
                ledger.db.rollback()
        ledger.db.execute("UPDATE artifacts SET content=json_set(content,'$.members[0].body_original','改訂') "
                          "WHERE artifact_id=?", (bid,))
        assert read() is None
        ledger.db.rollback()
        _record(ledger, bundle, 2, base)
        assert store.bundle_policy(ledger.db, bundle, base, message_id=2) == base
        assert read() == local  # An older local receipt still proves its own policy only.


def test_loop_receipt_keeps_its_actual_interpretation_generation(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import patch
    import semantic_job_promotion
    import semantic_runtime

    with closing(Ledger(str(tmp_path / "ledger.db"))) as ledger:
        bundle = _thread(ledger)
        base, local = _policies(summary_mode="off", loop_mode="assist")
        _record(ledger, bundle, 2, local)
        fp = bundle["source_fingerprint"]
        ledger.artifact_add(policy.KIND_FACTS, '{"facts":[]}', 1, 2, "synthetic-judge",
                            {VERSION_KEY: CURRENT_VERSION, "fingerprint": fp, "schema": policy.SCHEMA_VERSION})
        run = SimpleNamespace(
            ledger=ledger, scfg=local, pid=1, root=1, fp=fp, policy=policy.policy_fingerprint(local),
            targets=[2], jev_skip=None, facts_by_target={2: []}, hard_fail=False, retryable_failure=False,
            resource_wait=False, detail_findings={}, jev_client=object(), bundle=bundle, deadline=None,
            guard=lambda stage: None, members={m["message_id"]: m for m in bundle["members"]})
        with ledger.db:
            semantic_job_promotion._record_loop_completion_tx(run)
        with patch.object(store, "_raw_extraction_held", return_value=False):
            assert _state(ledger, 2, base) == "current"
            ledger.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.execution_generation',?) WHERE kind=?",
                              (semantic_runtime.interpretation_generation(base), store.KIND_LOOP_COMPLETION))
            assert _state(ledger, 2, base) == "held"


def test_medication_answers_keep_the_judge_that_produced_them(tmp_path):
    import semantic_assessment

    class Client:
        def evaluate(self, state, questions, deadline):
            return {"answers": {key: {"choice": next(iter(jev.MED_DETAIL_QUESTIONS[key][1])), "confidence": 0.9}
                                for key in questions}}

    with closing(Ledger(str(tmp_path / "ledger.db"))) as ledger:
        bundle = _thread(ledger)
        base, local = _policies()
        _record(ledger, bundle, 2, local)
        member = bundle["members"][1]
        quote = member["body_original"]
        fact = {"kind": "medication_event", "fact_id": "example", "statement": quote,
                "_evidence": {"message_id": 2, "evidence_id": "ev", "quote": quote, "start_codepoint": 0,
                              "end_codepoint": len(quote), "revision_id": member["revision"]}}

        def evaluate(scfg, client=None):
            return semantic_assessment.evaluate_medication_events(
                ledger, bundle, 2, [fact], client, scfg, None, skip_unavailable=True)

        assert evaluate(dict(local, policy_fingerprint=policy.policy_fingerprint(base)), Client())["complete"]
        assert evaluate(local)["complete"]
        assert not evaluate(base)["complete"]
        ledger.db.execute("UPDATE artifacts SET model='wrong' WHERE kind=? AND json_extract(meta,'$.fact_id') IS NOT NULL",
                          (policy.KIND_ASSESS,))
        assert not evaluate(local)["complete"]
