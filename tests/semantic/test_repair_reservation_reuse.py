"""A repair reserved again after a pre-dispatch refusal reuses the stored
PENDING pair when only the raw Jev answers changed: no identical summary and
audit pair is written on every refused pass.

Synthetic ledger and summary only."""
import json

import semantic_policy
import semantic_store
import semantic_summary_stages
from semantic_testkit import _cfg, _seeded


def _rows(db, kind):
    return db.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind=?", (kind,)).fetchone()[0]


def test_refused_repair_with_new_raw_answers_reuses_the_stored_pair(tmp_path):
    db = _seeded(tmp_path)
    try:
        scfg, errors = semantic_policy.semantic_config(_cfg("shadow"))
        assert not errors
        pid = db.db.execute("SELECT project_id FROM messages WHERE message_id=1").fetchone()[0]
        bundle = semantic_store.thread_bundle(db.db, pid, 1)
        fp = bundle["source_fingerprint"]
        policy = semantic_policy.policy_fingerprint(scfg)
        members = {m["message_id"]: m for m in bundle["members"]}
        revision = members[1]["revision"]
        claims = [{"claim_id": "c1", "text": "合成の主張", "evidence": []}]
        findings = [{"code": "claim_quantity_missing", "claim": "c1"}]

        def reserve(answers):
            summary = {"target_message_id": 1, "claims": claims, "audit_status": "PENDING",
                       "_claim_audit": answers}
            result = {"summary": summary, "status": "PENDING", "findings": findings,
                      "repaired": True, "producer": {"providers": [], "complete": False},
                      "jev_outcome": "done", "jev_requests": 1,
                      "claim_input_binding": semantic_summary_stages._claim_input_binding(
                          pid, 1, fp, policy, revision, summary, [])}
            with db.db:
                return semantic_summary_stages._write_result(
                    db, pid, 1, result, fp, members, "PENDING", policy, scfg["summary_mode"],
                    reserve_repair=True)

        first_answers = {"c1": {"choice": "supported", "confidence": 0.61}}
        first = reserve(first_answers)
        # the repair call was refused before dispatch: its reservation is refunded
        with db.db:
            semantic_summary_stages._set_pending_repair(db.db, pid, 1, first, reserved=False)
        before = (_rows(db, "semantic_summary"), _rows(db, "semantic_audit"))

        # the next pass re-asks Jev; only the raw answers differ
        second = reserve({"c1": {"choice": "supported", "confidence": 0.58}})

        # before the change a new identical pair was written on every such pass
        assert second == first
        assert (_rows(db, "semantic_summary"), _rows(db, "semantic_audit")) == before
        meta = json.loads(db.db.execute("SELECT meta FROM artifacts WHERE artifact_id=?",
                                        (first,)).fetchone()[0])
        assert meta["repair_count"] == 1
        # the stored row keeps the answers that produced its findings
        assert meta["claim_audit"] == first_answers
    finally:
        db.close()


def test_a_changed_verdict_is_still_recorded(tmp_path):
    db = _seeded(tmp_path)
    try:
        scfg, _ = semantic_policy.semantic_config(_cfg("shadow"))
        pid = db.db.execute("SELECT project_id FROM messages WHERE message_id=1").fetchone()[0]
        bundle = semantic_store.thread_bundle(db.db, pid, 1)
        fp = bundle["source_fingerprint"]
        policy = semantic_policy.policy_fingerprint(scfg)
        members = {m["message_id"]: m for m in bundle["members"]}
        revision = members[1]["revision"]
        claims = [{"claim_id": "c1", "text": "合成の主張", "evidence": []}]

        def reserve(findings):
            summary = {"target_message_id": 1, "claims": claims, "audit_status": "PENDING",
                       "_claim_audit": {"c1": {"choice": "not_supported", "confidence": 0.7}}}
            result = {"summary": summary, "status": "PENDING", "findings": findings,
                      "repaired": True, "producer": {"providers": [], "complete": False},
                      "jev_outcome": "done", "jev_requests": 1,
                      "claim_input_binding": semantic_summary_stages._claim_input_binding(
                          pid, 1, fp, policy, revision, summary, [])}
            with db.db:
                return semantic_summary_stages._write_result(
                    db, pid, 1, result, fp, members, "PENDING", policy, scfg["summary_mode"],
                    reserve_repair=True)

        first = reserve([{"code": "claim_not_supported", "claim": "c1", "confidence": 0.7}])
        with db.db:
            semantic_summary_stages._set_pending_repair(db.db, pid, 1, first, reserved=False)
        second = reserve([{"code": "claim_not_supported", "claim": "c1", "confidence": 0.8}])
        assert second != first
        assert _rows(db, "semantic_audit") == 2
    finally:
        db.close()


def _held_target(db, claim_text="合成の主張"):
    """A target whose repair was refused before dispatch: the reserved PENDING pair is refunded."""
    from types import SimpleNamespace
    import time
    import semantic_audit
    import semantic_job_audit
    from semantic_audit_rules import audit_code, audit_status_for
    from semantic_policy import KIND_AUDIT
    from semantic_testkit import _FakeJev

    scfg, errors = semantic_policy.semantic_config(_cfg("shadow"))
    assert not errors
    pid = db.db.execute("SELECT project_id FROM messages WHERE message_id=1").fetchone()[0]
    bundle = semantic_store.thread_bundle(db.db, pid, 1)
    fp = bundle["source_fingerprint"]
    policy = semantic_policy.policy_fingerprint(scfg)
    members = {m["message_id"]: m for m in bundle["members"]}
    revision = members[1]["revision"]
    stored_claims = [{"claim_id": "c1", "text": "合成の主張", "claim_kind": "interpretation",
                      "fact_refs": [], "evidence_refs": []}]
    answers = {"c1": {"choice": "not_supported", "confidence": 0.9}}
    stored = {"target_message_id": 1, "claims": stored_claims, "audit_status": "PENDING"}
    code_f = audit_code(bundle, [], stored)
    jev_f = semantic_audit.claim_answers_findings(answers, scfg["match_threshold"])
    assert audit_status_for(code_f, jev_f, True, False) == "REPAIR_REQUIRED"
    result = {"summary": {**stored, "_claim_audit": answers}, "status": "PENDING",
              "findings": code_f + jev_f, "repaired": True,
              "producer": {"providers": [], "complete": False},
              "jev_outcome": "done", "jev_requests": 1,
              "claim_input_binding": semantic_summary_stages._claim_input_binding(
                  pid, 1, fp, policy, revision, stored, [])}
    with db.db:
        audit_id = semantic_summary_stages._write_result(
            db, pid, 1, result, fp, members, "PENDING", policy, scfg["summary_mode"],
            reserve_repair=True)
    with db.db:
        semantic_summary_stages._set_pending_repair(db.db, pid, 1, audit_id, reserved=False)

    jev_client = _FakeJev()
    run = SimpleNamespace(ledger=db, scfg=scfg, pid=pid, fp=fp, policy=policy, bundle=bundle,
                          members=members, coverage_by_target={}, detail_findings={},
                          jev_client=jev_client, jev_skip=None, deadline=time.monotonic() + 60,
                          diagnostics={}, results={}, fact_source="legacy")
    claims = [{**stored_claims[0], "text": claim_text}]
    summary = {"target_message_id": 1, "claims": claims, "audit_status": "PENDING", "_facts": []}
    target = semantic_job_audit.TargetAudit(
        run, 1, [], revision, summary, {"providers": [], "complete": False}, False,
        prev_audit=semantic_store.current_artifact(db.db, KIND_AUDIT, 1, fp, policy),
        pass_unverified=False, recovered=None)
    return run, target, jev_client, answers, code_f + jev_f


def test_a_held_repair_reuses_the_stored_verdict_without_asking_jev(tmp_path):
    import semantic_job_audit
    db = _seeded(tmp_path)
    try:
        run, target, jev_client, answers, findings = _held_target(db)
        assert semantic_job_audit._claim_audit(run, target, 0) is False
        # before the change every held pass asked Jev about the same claims again
        assert jev_client.requests_made == 0 and jev_client.calls == []
        assert target.status == "REPAIR_REQUIRED" and target.findings == findings
        assert target.summary["_claim_audit"] == answers
        assert target.jev_outcome == "done"
    finally:
        db.close()


def test_a_changed_claim_is_audited_by_jev_again(tmp_path):
    import semantic_job_audit
    db = _seeded(tmp_path)
    try:
        run, target, jev_client, _, _ = _held_target(db, claim_text="別の合成の主張")
        semantic_job_audit._claim_audit(run, target, 0)
        assert jev_client.requests_made == 1
    finally:
        db.close()
