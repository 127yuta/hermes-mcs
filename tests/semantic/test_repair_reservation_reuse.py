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
