"""Synthetic regressions for Semantic, Patient Context, and Cloud/Extract backend audit fixes."""
import contextlib
import hashlib
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

import cloud_inference
import cloud_policy
import extract_llm_prepare
import inference_baseline
import mcs_util
import patient_context_plan as context_plan
import patient_context_refresh_save as refresh_save
import patient_context_refresh_selection as refresh_selection
import patient_context_refresh_state as refresh_state
import patient_context_reset as context_reset
import semantic_due_selection
import semantic_job_audit
import semantic_llm
import semantic_summary_chunks
import semantic_summary_stages


def test_patient_context_reset_erases_rescan_and_work_counts():
    assert refresh_state.SCAN_RESCAN in context_reset.ERASED_KINDS
    assert refresh_state.CHUNK_RESCAN in context_reset.ERASED_KINDS
    assert refresh_state.WORK_COUNTS in context_reset.ERASED_KINDS


def test_promote_rescan_tx_invalidates_only_matching_source_key(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""
        CREATE TABLE artifacts (
            artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT, project_id INTEGER, message_id INTEGER,
            model TEXT, content TEXT, meta TEXT, created_at REAL NOT NULL DEFAULT 1234.5
        )
    """)

    class FakeLedger:
        def __init__(self, conn):
            self.db = conn

        def artifact_add_tx(self, kind, content, *, project_id=None, message_id=None, model="", meta=None):
            cur = self.db.execute(
                "INSERT INTO artifacts (kind, project_id, message_id, model, content, meta) "
                "VALUES (?,?,?,?,?,?)",
                (kind, project_id, message_id, model, content, json.dumps(meta or {})),
            )
            return cur.lastrowid

    ledger = FakeLedger(db)
    sig = "sig-shared"
    src_a = {"source": "chat", "message_id": 10, "content_hash": "a" * 64, "body_length": 5}
    src_b = {"source": "chat", "message_id": 20, "content_hash": "b" * 64, "body_length": 5}
    key_a = context_plan.source_key(src_a)
    key_b = context_plan.source_key(src_b)

    active_id = ledger.artifact_add_tx(
        refresh_state.SCAN, json.dumps({"complete": True, "source_occurrence": {"v": 1}, "dropped": 2}),
        project_id=1, message_id=10,
        meta={"source_key": key_a, "invalidated": False},
    )
    chunk_a_id = ledger.artifact_add_tx(
        refresh_state.CHUNK_RESCAN, json.dumps({"chunk_span": [0, 5], "part": 0, "parts": 1, "facts": []}),
        project_id=1, message_id=10,
        meta={"rescan_signal_key": sig, "source_key": key_a, "invalidated": False},
    )
    chunk_b_id = ledger.artifact_add_tx(
        refresh_state.CHUNK_RESCAN, json.dumps({"chunk_span": [0, 5], "part": 0, "parts": 1, "facts": []}),
        project_id=1, message_id=20,
        meta={"rescan_signal_key": sig, "source_key": key_b, "invalidated": False},
    )

    active_doc = {"complete": True, "source_occurrence": {"v": 1}, "dropped": 2}
    active_meta = {"source_key": key_a, "model": "synthetic"}
    empty_chunks_sig = refresh_state._digest([])
    monkeypatch.setattr(refresh_save, "_active_scan_row",
                        lambda _db, _pid, _src, _route: (active_id, active_doc, active_meta))
    monkeypatch.setattr(refresh_save.patient_context_refresh_sources, "_scan_dropped",
                        lambda doc: doc.get("dropped", 0))
    monkeypatch.setattr(refresh_save.context_artifacts, "original_rows", lambda *a, **kw: [])
    monkeypatch.setattr(
        refresh_save.patient_context_refresh_sources, "_rescan_chunk_entries",
        lambda *a, **kw: [(chunk_a_id, json.dumps({"chunk_span": [0, 5], "part": 0, "parts": 1, "facts": []}),
                           {"source_key": key_a, "chunk_key": "k0", "unit_key": "u0", "model": "synthetic",
                            "rescan_signal_key": sig})],
    )

    unit = SimpleNamespace(
        ledger=ledger, pid=1, source=src_a, rescan_signal_key=sig,
        snapshot={"route": {"provider": None, "local_model": "synthetic"}},
        meta={"source_key": key_a, "model": "synthetic", "provider": None},
        result={"source_occurrence": {"v": 1}, "dropped": 0, "base_chunks_sig": empty_chunks_sig},
    )
    checkpoint = {"source_key": key_a, "audited": True, "rescan_state": "audited", "chunks": []}
    with db:
        _, _, _, _, promoted = refresh_save._promote_rescan_tx(unit, checkpoint, None)

    assert promoted is True
    saved, = db.execute("SELECT * FROM artifacts WHERE kind=?", (inference_baseline.SCAN,)).fetchall()
    assert saved["message_id"] == 10 and saved["created_at"] == 1234.5
    assert json.loads(saved["meta"])["artifact_id"] == active_id
    assert json.loads(saved["content"]) == active_doc
    meta_a = json.loads(db.execute("SELECT meta FROM artifacts WHERE artifact_id=?", (chunk_a_id,)).fetchone()[0])
    meta_b = json.loads(db.execute("SELECT meta FROM artifacts WHERE artifact_id=?", (chunk_b_id,)).fetchone()[0])
    assert meta_a.get("invalidated") is True
    assert meta_b.get("invalidated") is False
    db.close()


def test_judge_scope_keeps_rescan_offered_when_lane_a_waits_for_quota(monkeypatch):
    monkeypatch.setattr(refresh_selection, "_generation_quota",
                        lambda *a, **kw: {"allowed": False, "reason": "patient_context_generation_interval"})
    monkeypatch.setattr(refresh_selection, "_scope_readiness", lambda *a, **kw: True)
    monkeypatch.setattr(refresh_selection.patient_context_refresh_sources, "_scan_check", lambda *a, **kw: None)

    sel = SimpleNamespace(
        observed_out={"wait_generation_quota": 0},
        waiting=0,
        best={},
        selecting_rescan=False,
        rescan_fallback=None,
        count=lambda *a, **kw: None,
    )
    candidate = {
        "sources": [],
        "source_coverage": {"unreflected": False},
        "acquisition": {"complete": True},
        "dependencies": {"complete": True},
        "unfinished": False,
        "_rescan_pending": {"B": True},
    }
    scope = (candidate, {}, {"A": True, "B": False, "C": False}, None, ("A", "B", "C"))
    refresh_selection._judge_scope(sel, SimpleNamespace(db=None), 42, None, scope)
    assert sel.rescan_fallback == 42


def test_prior_audit_bound_uses_prior_audit_across_generation_or_mode_change():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE artifacts (artifact_id INTEGER PRIMARY KEY, kind, project_id, message_id, content, meta)")
    content = {"status": "PASS", "findings": [], "target_message_id": 1}
    meta = {
        "inference_version": semantic_job_audit.CURRENT_VERSION,
        "fingerprint": "fp-1",
        "policy_fingerprint": "pol-1",
        "audit_status": "PASS",
    }
    db.execute("INSERT INTO artifacts VALUES (1,?,?,?,?,?)",
               (semantic_job_audit.KIND_AUDIT, 1, 1, json.dumps(content), json.dumps(meta)))
    run = SimpleNamespace(ledger=SimpleNamespace(db=db), pid=1, fp="fp-1", policy="pol-1", jev_client=None)
    target = semantic_job_audit.TargetAudit(
        run, 1, [], "rev-1", {"claims": []}, {}, False,
        prev_audit=None, prior_audit={"content": content, "meta": meta},
        pass_unverified=False, recovered=None,
    )
    assert semantic_job_audit._prior_audit_bound(run, target) is True
    db.close()


def test_summarize_single_part_does_not_resplit_under_local_cap():
    bundle = {
        "bundle_id": "b1",
        "members": [{"message_id": 1, "body_original": "合成の本文",
                     "posted_at": "2026-04-01T10:00:00+09:00", "sender": "s", "attachments": []}],
    }
    facts = [{"fact_id": f"fact_1_{i}", "kind": "observation", "statement": f"所見{i}",
              "evidence_refs": [f"ev_1_{i}"], "validation_status": "candidate",
              "status": "not_stated", "polarity": "affirmed"} for i in range(20)]
    prompts = []

    def fake_llm(prompt):
        prompts.append(prompt)
        return json.dumps({
            "claims": [{"section": "other", "claim_kind": "reported_fact",
                        "text": "合成要約", "fact_refs": list(range(20)),
                        "status": "not_stated", "polarity": "affirmed"}],
            "limitations": [],
        }, ensure_ascii=False)

    out = semantic_llm.summarize(fake_llm, bundle, 1, facts, {}, single_part=True)
    assert out is not None and len(prompts) == 1


@pytest.mark.parametrize("parts", [
    [[0, 0], [1, 2]], [[0, 1], [1, 2]], [[0], [2]], [[0, 1, 3]], [[-1, 0, 1]],
    [[0, True, 2]], [[0, 1, 2], []],
])
def test_repair_parts_reject_invalid_partitions(parts):
    assert not semantic_summary_stages._valid_repair_parts(parts, 3)


@pytest.mark.parametrize("grouped", [False, True])
def test_multipart_cloud_repair_evidence_verifies_and_preserves_provenance(monkeypatch, grouped):
    import inference_dependency_loss

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""
        CREATE TABLE messages (
            message_id INTEGER PRIMARY KEY, project_id INTEGER, parent_id INTEGER,
            content_hash TEXT, posted_at TEXT, posted_at_ts REAL, sender_name TEXT,
            body_text TEXT, body_state TEXT
        )
    """)
    db.execute("""
        CREATE TABLE artifacts (
            artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT, project_id INTEGER, message_id INTEGER,
            model TEXT, content TEXT, meta TEXT
        )
    """)
    db.execute(
        "INSERT INTO messages VALUES (10, 1, NULL, ?, '2026-04-01T10:00:00+09:00', 1775005200.0, 's', '合成の本文', 'full')",
        ("a" * 64,),
    )
    monkeypatch.setattr(inference_dependency_loss, "source_binding", lambda _db, _pid, _mid: "b" * 64)
    monkeypatch.setattr(cloud_inference, "verify_cloud_repair_evidence", lambda *a, **kw: None)

    pid, mid, fp, policy, rev = 1, 10, "fp-multi", "pol-multi", "rev-1"
    bundle = {
        "bundle_id": "b10",
        "source_fingerprint": fp,
        "members": [{"message_id": mid, "revision": rev, "body_original": "合成の本文",
                     "posted_at": "2026-04-01T10:00:00+09:00", "sender": "s", "attachments": []}],
    }
    facts = [{"fact_id": f"fact_10_{i}", "kind": "observation", "statement": f"合成所見{i}",
              "evidence_quote": "合成の本文", "evidence_refs": [f"ev_10_{i}"],
              "validation_status": "candidate", "status": "not_stated", "polarity": "affirmed"}
             for i in range(6)]
    if grouped:
        for fact, drug in zip(facts, "ABACDE"):
            fact["drug_ref"] = drug
    verdicts = {}
    base_meta = {
        semantic_summary_stages.VERSION_KEY: semantic_summary_stages.CURRENT_VERSION,
        "fingerprint": fp, "policy_fingerprint": policy,
    }

    def add(kind, content, meta):
        cur = db.execute(
            "INSERT INTO artifacts (kind, project_id, message_id, model, content, meta) VALUES (?,?,?,?,?,?)",
            (kind, pid, mid, "cloud-m", json.dumps(content, ensure_ascii=False), json.dumps(meta, ensure_ascii=False)),
        )
        return cur.lastrowid

    facts_id = add(semantic_summary_stages.KIND_FACTS, {"facts": facts}, base_meta)
    assess_id = add(semantic_summary_stages.KIND_ASSESS, {"target_message_id": mid, "verdicts": verdicts}, base_meta)
    orig_summary = {
        "summary_id": "sum_b10", "input_bundle_id": "b10", "schema_version": semantic_llm.SCHEMA_VERSION,
        "target_message_id": mid,
        "claims": [{"claim_id": "claim_10_0", "section": "other", "text": "合成の主張",
                    "claim_kind": "reported_fact", "fact_refs": [0], "evidence_refs": ["ev_10_0"],
                    "status": "not_stated", "polarity": "affirmed"}],
        "limitations": [], "code_limitations": [], "audit_status": "PENDING",
    }
    orig_id = add(semantic_summary_stages.KIND_SUMMARY, orig_summary, {**base_meta, "target_revision": rev})
    audit_doc = {
        "target_message_id": mid, "status": "PENDING",
        "findings": [{"code": "claim_not_supported", "claim": "claim_10_0", "confidence": 0.9}],
    }
    audit_id = add(semantic_summary_stages.KIND_AUDIT, audit_doc, {
        **base_meta,
        "summary_artifact_id": orig_id,
        "summary_hash": mcs_util.payload_hash(orig_summary),
        "audit_content_hash": mcs_util.payload_hash(audit_doc),
        "claim_input_binding": semantic_summary_stages._claim_input_binding(pid, mid, fp, policy, rev, orig_summary, facts),
        "repair_count": 1,
        "claim_audit": {"claim_10_0": {"choice": "not_supported", "confidence": 0.9}},
    })
    repair_id = add(semantic_summary_stages.KIND_REPAIR, {"target_message_id": mid},
                    {**base_meta, "repair_count": 1, **semantic_summary_chunks.generation_meta()})

    parts = semantic_summary_chunks.plan_parts(facts, 3)
    assert parts == [[0, 2, 1] if grouped else [0, 1, 2], [3, 4, 5]]
    expected_source = mcs_util.payload_hash([(mid, "b" * 64)])
    owner = {
        "semantic_target_id": mid, "semantic_thread_root": mid,
        "semantic_phase": "summary", "semantic_source": expected_source,
        "semantic_generation": "gen-test",
    }
    contract = {"backend": "anthropic", "model": "claude-syn"}
    captured_answers = []
    captured_parts = []

    def repair_llm(prompt):
        idx = len(captured_answers)
        part = parts[idx]
        text = json.dumps({
            "claims": [{"section": "other", "claim_kind": "reported_fact",
                        "text": f"合成パート{idx}", "fact_refs": part,
                        "status": "not_stated", "polarity": "affirmed"}],
            "limitations": [],
        }, ensure_ascii=False)
        res_id = f"res-part-{idx}"
        add("cloud_usage_reserve", {}, {"reservation_id": res_id})
        captured_answers.append({
            "text": text,
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "reservation_id": res_id,
            "contract": contract,
            "unit_key": f"semantic:{pid}:{mid}:p{idx}",
            "owner": owner,
        })
        return text

    feedback = ["claim_not_supported claim_10_0"]
    summary2 = semantic_llm.summarize(repair_llm, bundle, mid, facts, verdicts,
                                      feedback=feedback, parts=parts, parts_out=captured_parts)
    assert summary2 is not None and len(captured_answers) == 2 and [p for p, _ in captured_parts] == parts

    evidence = {
        "version": 1, "project_id": pid, "message_id": mid,
        "fact_kind": semantic_summary_stages.KIND_FACTS,
        "facts_id": facts_id, "assessment_id": assess_id,
        "original_summary_id": orig_id, "audit_id": audit_id,
        "repair_id": repair_id, "answers": captured_answers, "parts": parts,
    }
    assert semantic_summary_stages._summary_repair_evidence(
        db, bundle, summary2, evidence, fp, policy, rev, render_phase="pre_render"
    ) is True

    reordered = {**evidence, "parts": [parts[0][::-1], parts[1]]}
    assert not semantic_summary_stages._summary_repair_evidence(
        db, bundle, summary2, reordered, fp, policy, rev, render_phase="pre_render"
    )

    proof_id = add(
        semantic_summary_stages.KIND_REPAIR,
        {"target_message_id": mid, "__mcs_internal_proof_v1": evidence},
        {**base_meta, "repair_count": 1, **semantic_summary_chunks.generation_meta()},
    )
    summary_art = {
        "content": summary2,
        "meta": {
            "provider_provenance": {
                "version": 1,
                "stage": "summary",
                "source_fingerprint": fp,
                "policy_fingerprint": policy,
                "target_revision": rev,
                "result_hash": mcs_util.payload_hash(summary2),
                "providers": ["anthropic"],
                "complete": True,
                "repair_evidence": {"artifact_id": proof_id, "hash": mcs_util.payload_hash(evidence)},
            }
        },
    }
    prov = semantic_summary_stages._summary_producer(
        summary_art, fp, policy, rev, db=db, bundle=bundle)
    assert prov["complete"] is True and prov["providers"] == ["anthropic"]
    assert prov["repair_evidence"]["artifact_id"] == proof_id
    db.close()


def test_cloud_selection_page_retains_non_stale_excluded_jobs(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE fetch_jobs (job_id INTEGER PRIMARY KEY, kind TEXT, state TEXT, "
        "next_try REAL, reason_code TEXT, payload TEXT, project_id INTEGER, message_id INTEGER, "
        "updated_at REAL)"
    )
    rank = (0, 1, 100)
    monkeypatch.setattr(cloud_policy, "history_selection_check", lambda _db: contextlib.nullcontext(lambda: None))
    monkeypatch.setattr(semantic_due_selection, "_cloud_selection_progress", {
        "binding": "b",
        "upper": 100,
        "cursor": 100,
        "rows": [rank],
        "pending": [],
        "collecting": False,
        "yield_early": False,
        "scanned": time.monotonic(),
        "checked": time.time(),
        "restated": {},
    })
    try:
        got, *_ = semantic_due_selection._cloud_selection_page(
            db, ("semantic",), 5,
            {"project_ids": None, "exclude_project_ids": []},
            None, excluded={100}, deadline=time.monotonic() + 60, binding="b",
        )
        assert got == []
        assert rank in semantic_due_selection._cloud_selection_progress["pending"]
    finally:
        db.close()


def test_resume_cloud_profile_matches_two_tuple_unpinned_shape(monkeypatch):
    sel_primary = {"provider": "anthropic", "profile": "p1", "model": "claude-a", "effort": "low", "max_tokens": 2000}
    sel_alt = {"provider": "openai", "profile": "p2", "model": "gpt-b", "effort": "low", "max_tokens": 2000}
    monkeypatch.setattr(extract_llm_prepare.cloud_request_guard, "owns_request", lambda *a, **kw: True)
    monkeypatch.setattr(extract_llm_prepare.cloud_profile_contract, "route_contract",
                        lambda *a, **kw: "pin-1")
    monkeypatch.setattr(extract_llm_prepare.cloud_profile_contract, "resolve_contract",
                        lambda *a, **kw: SimpleNamespace(selection=sel_primary))
    monkeypatch.setattr(extract_llm_prepare, "_pending_frames",
                        lambda *a, **kw: [({"source": "s", "text": "t"}, {"_source_binding": "b"})])
    monkeypatch.setattr(extract_llm_prepare.extraction_context, "_source", lambda *a, **kw: "s")
    monkeypatch.setattr(extract_llm_prepare.extraction_context, "matches_attempt", lambda *a, **kw: True)
    monkeypatch.setattr(extract_llm_prepare, "_context_contracts", lambda: ["c"])
    monkeypatch.setattr(extract_llm_prepare, "_chunk_context", lambda *a, **kw: "raw")
    monkeypatch.setattr(cloud_inference, "cloud_provider_contract", lambda **kw: "c")
    monkeypatch.setattr(cloud_inference, "_history_shape", lambda *a, **kw: ("unpinned", None))

    row = {
        "project_id": 1, "message_id": 5, "_target": ("ep", "m"), "_source_binding": "b",
        "_cloud_settings": {"provider": "anthropic", "provider_order": ["anthropic", "openai"]},
    }
    got = extract_llm_prepare._resume_cloud_profile(
        SimpleNamespace(db=None), {}, row, {"auto_retry": 0}, True, sel_alt)
    assert got == sel_primary
