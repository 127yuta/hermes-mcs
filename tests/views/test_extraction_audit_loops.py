"""Audit loop counts use the view's source/policy guards and formal request status."""
import semantic_policy
import semantic_store
import json
import sqlite3
import time

import pytest

import ledger
import stats_contract
import mcs_view
import semantic_loops
from semantic_testkit import BODY, _cfg, _message, _pending_fact
from common_testkit import make_ledger


def test_open_resolution_closed_and_stale_are_distinct_and_read_only(tmp_path):
    db = make_ledger(tmp_path)
    try:
        db.save_messages([_message(mid, body=BODY + "残薬は5錠です。") for mid in range(1, 5)])
        cfg, _ = semantic_policy.semantic_config(_cfg())
        policy = semantic_policy.policy_fingerprint(cfg)
        db.artifact_add("semantic_policy", policy)
        for mid in range(1, 5):
            bundle = semantic_store.thread_bundle(db.db, 1, mid, [mid])
            semantic_loops.update_loops(db, 1, bundle, {mid: _pending_fact(bundle["members"][0])},
                None, cfg, time.monotonic() + 30)
            candidate = db.artifacts("loop_candidate", message_id=mid)[0]
            if mid == 2:
                member = bundle["members"][0]
                db.artifact_add("loop_event", json.dumps({"loop_artifact_id": candidate["artifact_id"],
                    "loop_origin_id": mid, "origin_revision": member["revision"], "trigger_message_id": mid,
                    "trigger_revision": member["revision"], "relation": "completion_report",
                    "reported_relation": "completion_report", "confidence": 0.9}), project_id=1, message_id=mid,
                    meta={"source_fingerprint": bundle["source_fingerprint"], "policy_fingerprint": policy})
            elif mid == 3:
                db.db.execute("INSERT INTO requests(project_id,source_message_id,source_hash,title,status,revision,created_at,updated_at) "
                    "VALUES(1,3,'synthetic-hash','synthetic','done',1,1,1)")
                rid = db.db.execute("SELECT MAX(request_id) FROM requests").fetchone()[0]
                db.artifact_add("request_loop_link", json.dumps({"request_id": rid,
                    "loop_artifact_id": candidate["artifact_id"]}), project_id=1)
            elif mid == 4:
                db.save_messages([_message(mid, body=BODY + "残薬は6錠です。")])
        db.db.commit()
        snapshot = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshot"))
        view = mcs_view.View(snapshot)
        try:
            trace = []
            view.db.set_trace_callback(trace.append)
            result = view.stats({"preset": "extraction_audit"})["stats"]["request_loop_state"]
            view.db.set_trace_callback(None)
            assert sum("FROM artifacts" in sql and "loop_event" in sql for sql in trace) == 1
            assert result["status"] == "ok"
            assert next(item for item in result["rows"]["items"] if item["class"] == "leftover") == {
                "class": "leftover", "open": 1, "resolution_candidate": 1, "closed": 1,
                "stale": 1, "evaluation_unavailable": 0}
            shown = view.read("loops", project=1)["items"]
            assert sum(item["current"] for item in shown) == 3
            assert sum(item["effective_state"] == "RESOLUTION_CANDIDATE" for item in shown) == 1
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                view.db.execute("CREATE TABLE forbidden_write(value)")
            assert stats_contract.DEFINITION_VERSION == result["definition_version"]
        finally:
            view.close()
    finally:
        db.close()


def test_loop_queries_use_idx_artifacts_lookup_before_and_after_analyze(tmp_path):
    import request_loops

    db = make_ledger(tmp_path)
    try:
        db.save_messages([_message(mid, body=BODY + "残薬は5錠です。") for mid in range(1, 4)])
        cfg, _ = semantic_policy.semantic_config(_cfg())
        policy = semantic_policy.policy_fingerprint(cfg)
        db.artifact_add("semantic_policy", policy)
        bundle = semantic_store.thread_bundle(db.db, 1, 1, [1])
        semantic_loops.update_loops(db, 1, bundle, {1: _pending_fact(bundle["members"][0])},
                                    None, cfg, time.monotonic() + 30)
        # Add bulk unrelated artifacts so idx_artifacts_project would otherwise look tempting after ANALYZE.
        for i in range(150):
            db.artifact_add("extract_llm", "{}", project_id=1, message_id=(i % 3) + 1, meta={})
        db.db.commit()

        candidates = list(db.db.execute("SELECT * FROM artifacts WHERE kind='loop_candidate'"))
        for analyzed in (False, True):
            if analyzed:
                db.db.execute("ANALYZE")
            trace = []
            db.db.set_trace_callback(trace.append)
            states = request_loops.effective_loop_states(db.db, candidates, policy=policy)
            request_loops.effective_loop_state(db.db, candidates[0], policy=policy)
            db.db.set_trace_callback(None)
            history = [sql for sql in trace if "loop_event'" in sql or "request_loop_link'" in sql]
            assert len(history) == 4
            for sql in history:
                plan = " ".join(str(row[3]) for row in db.db.execute("EXPLAIN QUERY PLAN " + sql))
                assert "idx_artifacts_lookup" in plan and "idx_artifacts_project" not in plan, (analyzed, plan)
            assert len(states) == len(candidates)
    finally:
        db.close()


def test_collect_multi_batch_and_invalidated_loops_match_exact_counts(tmp_path, monkeypatch):
    import extraction_audit

    db = make_ledger(tmp_path)
    try:
        for pid in (1, 2, 3):
            for offset in range(2):
                mid = pid * 10 + offset
                db.save_messages([_message(mid, pid=pid, body=BODY + "残薬は5錠です。")])
        cfg, _ = semantic_policy.semantic_config(_cfg())
        policy = semantic_policy.policy_fingerprint(cfg)
        db.artifact_add("semantic_policy", policy)
        for pid in (1, 2, 3):
            for offset in range(2):
                mid = pid * 10 + offset
                bundle = semantic_store.thread_bundle(db.db, pid, mid, [mid])
                semantic_loops.update_loops(db, pid, bundle, {mid: _pending_fact(bundle["members"][0])},
                                            None, cfg, time.monotonic() + 30)
        # Add invalidated and wrong-policy candidates on project 1.
        sample = db.artifacts("loop_candidate", project_id=1)[0]
        sample_meta = json.loads(sample["meta"])
        db.artifact_add("loop_candidate", sample["content"], project_id=1, message_id=sample["message_id"],
                        meta={**sample_meta, "invalidated": True})
        db.artifact_add("loop_candidate", sample["content"], project_id=1, message_id=sample["message_id"],
                        meta={**sample_meta, "policy_fingerprint": "0" * 64})
        db.db.commit()

        scope = stats_contract.resolve_scope({}, int(time.time()) + 60)
        full_result = extraction_audit.collect(db.db, scope)
        monkeypatch.setattr(extraction_audit, "_BATCH", 2)
        batched_result = extraction_audit.collect(db.db, scope)
        assert batched_result == full_result
        leftover = next(item for item in full_result["request_loop_state"]["rows"]["items"]
                        if item["class"] == "leftover")
        assert leftover == {"class": "leftover", "open": 6, "resolution_candidate": 0,
                            "closed": 0, "stale": 2, "evaluation_unavailable": 0}
    finally:
        db.close()


def test_effective_loop_states_reads_a_cursor_and_sources_across_chunks(tmp_path):
    """The loops view passes a cursor, and source lookups are split every 400 posts."""
    import request_loops

    db = make_ledger(tmp_path)
    try:
        db.save_messages([_message(mid) for mid in range(1, 402)])
        cfg, _ = semantic_policy.semantic_config(_cfg())
        policy = semantic_policy.policy_fingerprint(cfg)
        db.artifact_add("semantic_policy", policy)
        for mid in (1, 401):
            bundle = semantic_store.thread_bundle(db.db, 1, mid, [mid])
            semantic_loops.update_loops(db, 1, bundle, {mid: _pending_fact(bundle["members"][0])},
                                        None, cfg, time.monotonic() + 30)
        for mid in range(2, 401):
            db.artifact_add("loop_candidate", "{}", project_id=1, message_id=mid, meta={})
        # A candidate without a post.
        sample = db.artifacts("loop_candidate", message_id=1)[0]
        db.artifact_add("loop_candidate", sample["content"], project_id=1, meta=json.loads(sample["meta"]))
        sql = "SELECT * FROM artifacts WHERE kind='loop_candidate' ORDER BY message_id, artifact_id"
        states = request_loops.effective_loop_states(db.db, db.db.execute(sql), policy=policy)
        assert len(states) == 402
        assert states == [request_loops.effective_loop_state(db.db, row, policy=policy) for row in db.db.execute(sql)]
        eligible = request_loops.effective_loop_states(db.db, db.db.execute(sql), policy=policy, eligible_only=True)
        assert [state["origin"]["message_id"] for state in eligible] == [1, 401]
    finally:
        db.close()


def test_null_project_source_does_not_poison_thread_bundle_cache(tmp_path):
    """Corrupt NULL-project rows stay ineligible without hiding the valid candidate sharing their root."""
    import request_loops

    db = make_ledger(tmp_path)
    try:
        db.save_messages([_message(1, pid=1), _message(2, pid=1, parent=1),
                          _message(3, pid=None, parent=1)])
        cfg, _ = semantic_policy.semantic_config(_cfg())
        policy = semantic_policy.policy_fingerprint(cfg)
        db.artifact_add("semantic_policy", policy)
        bundle = semantic_store.thread_bundle(db.db, 1, 1, [1])
        semantic_loops.update_loops(db, 1, bundle, {1: _pending_fact(bundle["members"][0])},
                                    None, cfg, time.monotonic() + 30)
        valid = db.artifacts("loop_candidate", project_id=1, message_id=1)[0]
        broken_hash = db.db.execute("SELECT content_hash FROM messages WHERE message_id=3").fetchone()[0]
        db.artifact_add("loop_candidate", json.dumps({"origin": {"message_id": 3, "revision": broken_hash}}),
                        project_id=None, message_id=3, meta={"policy_fingerprint": policy})
        broken = db.artifacts("loop_candidate", message_id=3)[0]

        states = request_loops.effective_loop_states(db.db, [broken, valid], policy=policy,
                                                     eligible_only=True)
        assert [state["artifact_id"] for state in states] == [valid["artifact_id"]]
    finally:
        db.close()


def test_batch_source_requires_the_candidate_project(tmp_path):
    """A post from another project never validates a copied candidate in the batch path."""
    import request_loops

    db = make_ledger(tmp_path)
    try:
        db.save_messages([_message(1, pid=1)])
        cfg, _ = semantic_policy.semantic_config(_cfg())
        policy = semantic_policy.policy_fingerprint(cfg)
        db.artifact_add("semantic_policy", policy)
        bundle = semantic_store.thread_bundle(db.db, 1, 1, [1])
        semantic_loops.update_loops(db, 1, bundle, {1: _pending_fact(bundle["members"][0])},
                                    None, cfg, time.monotonic() + 30)
        valid = db.artifacts("loop_candidate", project_id=1, message_id=1)[0]
        copied_meta = json.loads(valid["meta"])
        db.db.execute("UPDATE ledger_relation_guards SET mode='shadow' WHERE relation='artifacts'")
        db.artifact_add("loop_candidate", valid["content"], project_id=2,
                        message_id=valid["message_id"], meta=copied_meta)
        copied = db.artifacts("loop_candidate", project_id=2, message_id=1)[0]

        states = request_loops.effective_loop_states(db.db, [copied, valid], policy=policy,
                                                     eligible_only=True)
        assert [state["artifact_id"] for state in states] == [valid["artifact_id"]]
    finally:
        db.close()
