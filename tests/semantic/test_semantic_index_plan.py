"""Synthetic index-plan and result-equivalence contracts for semantic artifact lookups."""
import json
import sqlite3

import pytest

from inference_version import CURRENT_VERSION, VERSION_KEY
import semantic_assembly as assembly
import semantic_due_selection as due_selection
import semantic_extraction
import semantic_policy
import semantic_store
import semantic_usage_receipts as receipts
from semantic_testkit import BODY, _message, _seeded


def _seed_noise_artifacts(ledger, pid: int, count: int = 200) -> None:
    """Populate unrelated artifacts across projects/messages so ANALYZE reflects realistic selectivity."""
    for other_pid in range(2, 6):
        ledger.ensure_patient(other_pid)
    ledger.save_messages([_message(10 + i, pid=pid, parent=None) for i in range(10)])
    rows = []
    for i in range(count):
        rows.append(("extract_llm", pid, 10 + (i % 10), "m", "{}", "{}"))
    for other_pid in range(2, 6):
        for i in range(60):
            rows.append(("extract_llm", other_pid, None, "m", "{}", "{}"))
    with ledger.db:
        ledger.db.executemany(
            "INSERT INTO artifacts(kind,project_id,message_id,model,content,meta) VALUES(?,?,?,?,?,?)",
            rows,
        )


def _explain(db: sqlite3.Connection, sql: str, params: tuple = ()) -> list[str]:
    return [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()]


def _capture_plus_queries(db: sqlite3.Connection, fn):
    captured: list[str] = []
    db.set_trace_callback(captured.append)
    try:
        result = fn()
    finally:
        db.set_trace_callback(None)
    return result, [sql for sql in captured if "ORDER BY +artifact_id" in sql]


def _seed_manifest(ledger, pid: int, mid: int, body: str = BODY) -> tuple[dict, str]:
    bundle = semantic_store.thread_bundle(ledger.db, pid, mid)
    assert bundle is not None
    fp = bundle["source_fingerprint"]
    manifest = assembly.build_manifest(body, fp, 3000)
    expected = assembly.manifest_content(manifest, len(body))
    ledger.artifact_add(
        semantic_policy.KIND_MANIFEST,
        json.dumps(expected, ensure_ascii=False),
        project_id=pid,
        message_id=mid,
        model="synthetic-model",
        meta={VERSION_KEY: CURRENT_VERSION, "source_fingerprint": fp},
    )
    return bundle, fp


@pytest.mark.parametrize("with_analyze", [False, True])
def test_four_semantic_queries_use_idx_artifacts_lookup(tmp_path, with_analyze):
    ledger = _seeded(tmp_path)
    try:
        _seed_noise_artifacts(ledger, 1, count=200)
        bundle, fp = _seed_manifest(ledger, 1, 1)
        ledger.artifact_add(
            semantic_policy.KIND_BUNDLE,
            json.dumps({"members": bundle["members"]}, ensure_ascii=False),
            project_id=1,
            message_id=1,
            meta={"fingerprint": fp},
        )
        audit_key = "a" * 64
        ledger.artifact_add(
            "patient_context_source_quality_pass_v1",
            json.dumps({"descriptor": {"v": 1, "synthetic": True}}, ensure_ascii=False),
            project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION, "audit_key": audit_key},
        )
        if with_analyze:
            ledger.db.execute("ANALYZE")
            assert ledger.db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='sqlite_stat1'"
            ).fetchone() is not None
        else:
            assert ledger.db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='sqlite_stat1'"
            ).fetchone() is None

        job = {
            "project_id": 1,
            "message_id": 1,
            "payload": json.dumps({"targets": [1]}),
        }
        row = dict(
            ledger.db.execute(
                "SELECT project_id,message_id,parent_id,body_text,body_state,content_hash "
                "FROM messages WHERE project_id=1 AND message_id=1"
            ).fetchone()
        )

        def call_pass_descriptor():
            with ledger.db:
                ledger.db.execute("BEGIN")
                return receipts.patient_source_pass_descriptor(ledger.db, 1, audit_key)

        cases = [
            (
                "_input_hold_digest",
                lambda: due_selection._input_hold_digest(ledger, job, {}, "policy-1"),
            ),
            (
                "_stored_bundle_input_generation",
                lambda: semantic_store._stored_bundle_input_generation(
                    ledger.db, 1, fp, root_id=None
                ),
            ),
            (
                "progress_for_message",
                lambda: semantic_extraction.progress_for_message(
                    ledger.db, row, model="synthetic-model", policy_fingerprint="policy-1"
                ),
            ),
            (
                "patient_source_pass_descriptor",
                call_pass_descriptor,
            ),
        ]

        for name, fn in cases:
            _, queries = _capture_plus_queries(ledger.db, fn)
            assert queries, f"{name} did not execute an ORDER BY +artifact_id query"
            for sql in queries:
                plan = _explain(ledger.db, sql)
                joined = " | ".join(plan)
                assert "idx_artifacts_lookup" in joined, f"{name} (analyze={with_analyze}): {plan}"
                assert "idx_artifacts_project" not in joined, f"{name} (analyze={with_analyze}): {plan}"
    finally:
        ledger.close()


@pytest.mark.parametrize("row_count", [0, 1, 200])
def test_input_hold_digest_equivalence_and_order(tmp_path, row_count):
    ledger = _seeded(tmp_path)
    try:
        kinds = due_selection._INPUT_HOLD_KINDS
        with ledger.db:
            for i in range(row_count):
                kind = kinds[i % len(kinds)]
                ledger.db.execute(
                    "INSERT INTO artifacts(kind,project_id,message_id,model,content,meta) "
                    "VALUES(?,?,?,?,?,?)",
                    (kind, 1, 1, f"m{i % 3}", "{}", json.dumps({"seq": i})),
                )
        kind_ph = ",".join("?" * len(kinds))
        params = (1, 1, *kinds)
        old_rows = [
            tuple(r)
            for r in ledger.db.execute(
                f"SELECT artifact_id,kind,meta,model FROM artifacts "
                f"WHERE project_id=? AND message_id=? AND kind IN ({kind_ph}) ORDER BY artifact_id",
                params,
            ).fetchall()
        ]
        new_rows = [
            tuple(r)
            for r in ledger.db.execute(
                f"SELECT artifact_id,kind,meta,model FROM artifacts "
                f"WHERE project_id=? AND message_id=? AND kind IN ({kind_ph}) ORDER BY +artifact_id",
                params,
            ).fetchall()
        ]
        assert new_rows == old_rows
        assert len(new_rows) == row_count

        job = {"project_id": 1, "message_id": 1, "payload": json.dumps({"targets": [1]})}
        digest = due_selection._input_hold_digest(ledger, job, {}, "policy-1")
        assert isinstance(digest, str) and len(digest) == 64
    finally:
        ledger.close()


@pytest.mark.parametrize("row_count", [0, 1, 200])
def test_stored_bundle_input_generation_equivalence_and_order(tmp_path, row_count):
    ledger = _seeded(tmp_path)
    try:
        fp = "b" * 64
        expected_gen = None
        for i in range(row_count):
            members = [
                {
                    "message_id": 1,
                    "parent_id": None,
                    "revision": f"rev-{i}",
                    "body_original": f"合成本文 {i}",
                    "source_occurrence": 1,
                    "body_state": "full",
                    "reply_count": 0,
                    "sender": {"id": 1, "type": "user", "profession": ""},
                    "source_metadata": {"sender_name": "sender", "organization": ""},
                    "posted_at": "2026-12-01T00:00:00Z",
                    "attachments": [],
                }
            ]
            ledger.artifact_add(
                semantic_policy.KIND_BUNDLE,
                json.dumps({"members": members}, ensure_ascii=False),
                project_id=1,
                message_id=1 if i % 2 == 0 else 2,
                meta={"fingerprint": fp},
            )
            expected_gen = semantic_store.semantic_input_generation_from_members(members)

        old_row = ledger.db.execute(
            "SELECT content FROM artifacts WHERE kind=? AND project_id=? "
            "AND json_extract(meta,'$.fingerprint')=? ORDER BY artifact_id DESC LIMIT 1",
            (semantic_policy.KIND_BUNDLE, 1, fp),
        ).fetchone()
        new_row = ledger.db.execute(
            "SELECT content FROM artifacts WHERE kind=? AND project_id=? "
            "AND json_extract(meta,'$.fingerprint')=? ORDER BY +artifact_id DESC LIMIT 1",
            (semantic_policy.KIND_BUNDLE, 1, fp),
        ).fetchone()
        assert (old_row["content"] if old_row else None) == (new_row["content"] if new_row else None)

        got = semantic_store._stored_bundle_input_generation(ledger.db, 1, fp, root_id=None)
        assert got == expected_gen
        got_fallback = semantic_store._stored_bundle_input_generation(
            ledger.db, 1, fp, root_id=999999
        )
        assert got_fallback == expected_gen
    finally:
        ledger.close()


@pytest.mark.parametrize("row_count", [0, 1, 200])
def test_progress_for_message_equivalence_and_order(tmp_path, row_count):
    ledger = _seeded(tmp_path)
    try:
        ledger.save_messages([_message(1, pid=1, body=BODY)])
        _, fp = _seed_manifest(ledger, 1, 1, body=BODY)
        pub_kinds = ("semantic_facts_v4", "canonical_projection")
        with ledger.db:
            for i in range(row_count):
                kind = pub_kinds[i % 2]
                meta = {
                    VERSION_KEY: CURRENT_VERSION,
                    "hash": "other-hash",
                    "fingerprint": fp,
                    "policy_fingerprint": "policy-1",
                    "seq": i,
                }
                ledger.db.execute(
                    "INSERT INTO artifacts(kind,project_id,message_id,model,content,meta) "
                    "VALUES(?,?,?,?,?,?)",
                    (kind, 1, 1, "synthetic-model", "{}", json.dumps(meta)),
                )

        old_rows = [
            tuple(r)
            for r in ledger.db.execute(
                "SELECT content,meta,model FROM artifacts "
                "WHERE kind IN ('semantic_facts_v4','canonical_projection') "
                "AND project_id=? AND message_id=? ORDER BY artifact_id DESC",
                (1, 1),
            ).fetchall()
        ]
        new_rows = [
            tuple(r)
            for r in ledger.db.execute(
                "SELECT content,meta,model FROM artifacts "
                "WHERE kind IN ('semantic_facts_v4','canonical_projection') "
                "AND project_id=? AND message_id=? ORDER BY +artifact_id DESC",
                (1, 1),
            ).fetchall()
        ]
        assert new_rows == old_rows
        assert len(new_rows) == row_count

        row = dict(
            ledger.db.execute(
                "SELECT project_id,message_id,parent_id,body_text,body_state,content_hash "
                "FROM messages WHERE project_id=1 AND message_id=1"
            ).fetchone()
        )
        progress = semantic_extraction.progress_for_message(
            ledger.db, row, model="synthetic-model", policy_fingerprint="policy-1"
        )
        assert progress is not None
        assert progress["state"] == "processing"
        assert progress["completed"] == 0
        assert progress["total"] >= 1
    finally:
        ledger.close()


@pytest.mark.parametrize("row_count", [0, 1, 2, 200])
def test_patient_source_pass_descriptor_equivalence_and_order(tmp_path, row_count):
    ledger = _seeded(tmp_path)
    try:
        audit_key = "c" * 64
        kind = "patient_context_source_quality_pass_v1"
        expected_desc = None
        if row_count == 200:
            # 199 unrelated pass rows + 1 target row -> unique match
            with ledger.db:
                for i in range(199):
                    ledger.db.execute(
                        "INSERT INTO artifacts(kind,project_id,content,meta) VALUES(?,?,?,?)",
                        (
                            kind,
                            1,
                            json.dumps({"descriptor": {"seq": i}}),
                            json.dumps({VERSION_KEY: CURRENT_VERSION, "audit_key": f"{i:064x}"}),
                        ),
                    )
            expected_desc = {"v": 1, "target": True}
            ledger.artifact_add(
                kind,
                json.dumps({"descriptor": expected_desc}),
                project_id=1,
                meta={VERSION_KEY: CURRENT_VERSION, "audit_key": audit_key},
            )
        else:
            for i in range(row_count):
                desc = {"v": 1, "idx": i}
                ledger.artifact_add(
                    kind,
                    json.dumps({"descriptor": desc}),
                    project_id=1,
                    meta={VERSION_KEY: CURRENT_VERSION, "audit_key": audit_key},
                )
            expected_desc = {"v": 1, "idx": 0} if row_count == 1 else None

        from inference_version import current_meta_pred

        pred = current_meta_pred("meta", target=CURRENT_VERSION)
        old_rows = [
            tuple(r)
            for r in ledger.db.execute(
                "SELECT content,meta FROM artifacts WHERE kind=? AND project_id=? AND "
                + pred
                + " AND json_extract(meta,'$.audit_key')=? ORDER BY artifact_id LIMIT 2",
                (kind, 1, audit_key),
            ).fetchall()
        ]
        new_rows = [
            tuple(r)
            for r in ledger.db.execute(
                "SELECT content,meta FROM artifacts WHERE kind=? AND project_id=? AND "
                + pred
                + " AND json_extract(meta,'$.audit_key')=? ORDER BY +artifact_id LIMIT 2",
                (kind, 1, audit_key),
            ).fetchall()
        ]
        assert new_rows == old_rows

        with ledger.db:
            ledger.db.execute("BEGIN")
            got = receipts.patient_source_pass_descriptor(ledger.db, 1, audit_key)
        assert got == expected_desc
    finally:
        ledger.close()
