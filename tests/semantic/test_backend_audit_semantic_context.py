"""Synthetic regressions for Semantic, Patient Context, and Cloud/Extract backend audit fixes."""
import json
import sqlite3
from types import SimpleNamespace

import cloud_inference
import extract_llm_prepare
import patient_context_plan as context_plan
import patient_context_refresh_save as refresh_save
import patient_context_refresh_selection as refresh_selection
import patient_context_refresh_state as refresh_state
import patient_context_reset as context_reset
import semantic_due_selection
import semantic_job_audit
import semantic_llm


def test_patient_context_reset_erases_rescan_and_work_counts():
    assert refresh_state.SCAN_RESCAN in context_reset.ERASED_KINDS
    assert refresh_state.CHUNK_RESCAN in context_reset.ERASED_KINDS
    assert refresh_state.WORK_COUNTS in context_reset.ERASED_KINDS


def test_promote_rescan_tx_invalidates_only_matching_source_key():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""
        CREATE TABLE artifacts (
            artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT, project_id INTEGER, message_id INTEGER,
            model TEXT, content TEXT, meta TEXT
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
    src_a = {"source": "chat", "message_id": 10, "content_hash": "a" * 64}
    src_b = {"source": "chat", "message_id": 20, "content_hash": "b" * 64}
    key_a = context_plan.source_key(src_a)
    key_b = context_plan.source_key(src_b)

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
    unit = SimpleNamespace(
        ledger=ledger, pid=1, source=src_a, rescan_signal_key=sig,
        meta={"source_key": key_a, "model": "synthetic", "provider": "local"},
        rescan_chunk_rows=[(chunk_a_id, {"chunk_span": [0, 5], "facts": []}, {})],
    )
    checkpoint = {"source_key": key_a, "rescan_state": "completed", "chunks": []}
    with db:
        refresh_save._promote_rescan_tx(unit, checkpoint, None)

    meta_a = json.loads(db.execute("SELECT meta FROM artifacts WHERE artifact_id=?", (chunk_a_id,)).fetchone()[0])
    meta_b = json.loads(db.execute("SELECT meta FROM artifacts WHERE artifact_id=?", (chunk_b_id,)).fetchone()[0])
    assert meta_a.get("invalidated") is True
    assert meta_b.get("invalidated") is False
    db.close()


def test_judge_scope_keeps_rescan_offered_when_lane_a_waits_for_quota(monkeypatch):
    monkeypatch.setattr(refresh_selection, "_generation_quota",
                        lambda *a, **kw: {"allowed": False, "reason": "cooldown"})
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
    refresh_selection._judge_scope(
        sel, SimpleNamespace(db=None), 42, candidate, {}, None,
        ("A", "B", "C"), {"A": True, "B": False, "C": False}, set(),
    )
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
    run = SimpleNamespace(ledger=SimpleNamespace(db=db), pid=1, fp="fp-1", policy="pol-1")
    target = semantic_job_audit.TargetAudit(
        run, 1, [], "rev-1", {"claims": []}, {}, False,
        prev_audit=None, prior_audit={"content": content, "meta": meta},
        pass_unverified=False, recovered=None,
    )
    assert semantic_job_audit._prior_audit_bound(run, target) is True
    db.close()


def test_summarize_single_part_does_not_resplit_under_local_cap():
    bundle = {"members": [{"message_id": 1, "body_original": "合成の本文",
                           "posted_at": "2026-04-01T10:00:00+09:00", "sender": "s", "attachments": []}]}
    facts = [{"fact_id": f"fact_1_{i}", "kind": "observation", "statement": f"所見{i}",
              "evidence_refs": [f"ev_1_{i}"], "validation_status": "candidate",
              "status": "not_stated", "polarity": "affirmed"} for i in range(20)]
    prompts = []

    def fake_llm(prompt):
        prompts.append(prompt)
        return json.dumps({
            "claims": [{"claim_id": "c0", "section": "other", "claim_kind": "reported_fact",
                        "statement": "合成要約", "fact_refs": list(range(20)),
                        "evidence_refs": [f"ev_1_{i}" for i in range(20)],
                        "status": "not_stated", "polarity": "affirmed"}],
            "limitations": [],
        }, ensure_ascii=False)

    out = semantic_llm.summarize(fake_llm, bundle, 1, facts, {}, single_part=True)
    assert out is not None and len(prompts) == 1


def test_cloud_selection_page_retains_non_stale_excluded_jobs(monkeypatch):
    import contextlib
    import time
    import cloud_policy

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE fetch_jobs (job_id INTEGER PRIMARY KEY, kind TEXT, state TEXT, "
        "next_try REAL, reason_code TEXT, payload TEXT, project_id INTEGER, message_id INTEGER)"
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
        got = semantic_due_selection._cloud_selection_page(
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
    monkeypatch.setattr(extract_llm_prepare.cloud_policy, "provider_key", lambda name, root: "k")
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

    row = {"project_id": 1, "message_id": 5, "_target": ("ep", "m"), "_source_binding": "b"}
    got = extract_llm_prepare._resume_cloud_profile(
        SimpleNamespace(db=None), {}, {"provider": "anthropic"}, sel_alt, row, 1, True)
    assert got == sel_primary
