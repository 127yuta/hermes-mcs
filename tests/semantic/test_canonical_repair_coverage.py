"""Canonical repair coverage requires a current fact chain and cannot authorize sends."""

import json

import pytest

import artifact_content
import mcs_util
import semantic_policy as policy
import semantic_publication
import semantic_send_gate as gate
import semantic_store
from semantic_testkit import _canonical_cfg, _drain, _PassJev, _seeded_two


@pytest.mark.parametrize("tamper", [None, "facts", "audit", "projection", "binding", "same_generation"])
def test_canonical_repair_coverage(tmp_path, tamper):
    db = _seeded_two(tmp_path)
    try:
        assert _drain(db, jev=_PassJev())["done"] == 1
        bundle = semantic_store.thread_bundle(db.db, 1, 1, [1])
        old = db.artifacts(policy.KIND_SUMMARY, message_id=1)[-1]
        old_audit = db.artifacts(policy.KIND_AUDIT, message_id=1)[-1]
        db.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.summary_meaning_generation',?) "
                      "WHERE artifact_id=?", (2 if tamper == "same_generation" else 1, old["artifact_id"]))
        summary = dict(json.loads(artifact_content.json_text(old["content"])), audit_status="PENDING")
        meta = dict(json.loads(old["meta"]), audit_status="PENDING", summary_meaning_generation=2)
        sid = db.artifact_add(policy.KIND_SUMMARY, json.dumps(summary), 1, 1, old["model"], meta)
        audit = {"status": "PENDING", "target_message_id": 1, "findings": [{"code": "fact_dropped"}]}
        receipt = dict(json.loads(old_audit["meta"]), audit_status="PENDING", summary_artifact_id=sid,
                       summary_hash=mcs_util.payload_hash(summary), audit_content_hash=mcs_util.payload_hash(audit))
        if tamper == "binding":
            receipt["claim_input_binding"] = "0" * 64
        db.artifact_add(policy.KIND_AUDIT, json.dumps(audit), 1, 1, old_audit["model"], receipt)
        kind = {"facts": policy.KIND_FACTS_V2, "audit": policy.KIND_FACT_AUDIT,
                "projection": semantic_publication.KIND_V4}.get(tamper)
        if kind:
            db.db.execute("UPDATE artifacts SET content='{}' WHERE kind=? AND message_id=1", (kind,))
        fp = receipt["policy_fingerprint"]
        pair = gate.usable_summary_verification(db.db, 1, 1, receipt["target_revision"], "enforce",
                                                bundle=bundle, fact_source="canonical", policy=fp, for_coverage=True)
        if tamper is None:
            assert pair[0]["artifact_id"] == old["artifact_id"]
            assert pair[1]["artifact_id"] == old_audit["artifact_id"]
        else:
            assert pair is None
        assert gate.current_summary(db.db, 1, 1, bundle, fp, fact_source="canonical") is None
        event = db.db.execute("SELECT * FROM notify_outbox WHERE kind='semantic_notice' "
                              "AND json_extract(payload,'$.target_message_id')=1 ORDER BY event_id DESC LIMIT 1").fetchone()
        for started, error in ((False, gate.DeferredSend), (True, gate.FreezeSend)):
            with pytest.raises(error, match="summary_unverified"):
                gate.semantic_gate(db.db, event, json.loads(event["payload"]), _canonical_cfg(), in_progress=started)
    finally:
        db.close()
