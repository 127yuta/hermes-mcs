"""Retention of regenerable analysis artifacts: dead (invalidated or rotated
generation) AND proven-replaced rows age out; everything else is kept.
Synthetic rows in temporary ledgers only."""
import json
import sqlite3
import time

import history_retention
import maintenance
from ingest_testkit import _ledger, _message

NOW_OFFSET = 31 * 86400
CUR = {"inference_engine_version": "1.0"}
OLD_GEN = {"inference_engine_version": "0.9"}


def _row(db, kind, *, project=1, message=None, meta=None, age_days=31):
    if message is not None and not db.db.execute(
            "SELECT 1 FROM messages WHERE message_id=? AND project_id=?", (message, project)).fetchone():
        db.save_messages([_message(message, project_id=project)])
    rid = db.artifact_add(kind, "{}", project_id=project, message_id=message, meta=meta or {})
    db.db.execute("UPDATE artifacts SET created_at=? WHERE artifact_id=?",
                  (time.time() - age_days * 86400, rid))
    return rid


def _ids(db, kind):
    return {r[0] for r in db.db.execute("SELECT artifact_id FROM artifacts WHERE kind=?", (kind,))}


def _semantic_chunk_meta(generation):
    return {**generation, "chunk_index": 0, "chunk_hash": "synthetic-chunk",
            "start_codepoint": 0, "end_codepoint": 100}


def test_dead_and_replaced_analysis_artifacts_age_out(tmp_path):
    db = _ledger(tmp_path)
    for kind in ("extract_llm", "semantic_extraction_chunk", "semantic_source_manifest"):
        old_meta = _semantic_chunk_meta(OLD_GEN) if kind == "semantic_extraction_chunk" else OLD_GEN
        new_meta = _semantic_chunk_meta(CUR) if kind == "semantic_extraction_chunk" else CUR
        _row(db, kind, message=10, meta=old_meta)
        _row(db, kind, message=10, meta=new_meta, age_days=5)   # the finished replacement
    db.db.commit()
    history_retention.prune_history(db.db)
    for kind in ("extract_llm", "semantic_extraction_chunk", "semantic_source_manifest"):
        rows = db.db.execute("SELECT meta FROM artifacts WHERE kind=?", (kind,)).fetchall()
        assert len(rows) == 1 and "1.0" in rows[0][0]
    db.close()


def test_invalidated_rows_age_out_once_replaced(tmp_path):
    db = _ledger(tmp_path)
    old = _row(db, "extract_llm", message=11, meta={**CUR, "invalidated": True})
    _row(db, "extract_llm", message=11, meta=CUR, age_days=5)
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old not in _ids(db, "extract_llm")
    db.close()


def test_reprocessing_backlog_state_is_never_deleted(tmp_path):
    db = _ledger(tmp_path)
    # rotated generation but no replacement yet: this row is still the live state
    waiting = _row(db, "extract_llm", message=12, meta=OLD_GEN)
    # invalidated but never re-extracted (source deleted or pass queued)
    orphaned = _row(db, "extract_llm", message=13, meta={**CUR, "invalidated": True})
    db.db.commit()
    history_retention.prune_history(db.db)
    assert {waiting, orphaned} <= _ids(db, "extract_llm")
    db.close()


def test_current_generation_rows_survive_even_with_newer_rows(tmp_path):
    db = _ledger(tmp_path)
    current = _row(db, "extract_llm", message=14, meta=CUR)
    _row(db, "extract_llm", message=14, meta=CUR, age_days=5)
    db.db.commit()
    history_retention.prune_history(db.db)
    assert current in _ids(db, "extract_llm")
    db.close()


def test_a_newer_row_in_another_scope_is_not_a_replacement(tmp_path):
    db = _ledger(tmp_path)
    old = _row(db, "extract_llm", message=15, meta=OLD_GEN)
    _row(db, "extract_llm", message=99, meta=CUR, age_days=5)   # different message
    # a cross-project reuse of one message_id is rejected by the ledger's own
    # relation guard, so the message scope alone decides replacement
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old in _ids(db, "extract_llm")
    db.close()


def test_rows_inside_the_comparison_window_survive(tmp_path):
    db = _ledger(tmp_path)
    young = _row(db, "extract_llm", message=16, meta=OLD_GEN, age_days=20)
    _row(db, "extract_llm", message=16, meta=CUR, age_days=5)
    db.db.commit()
    history_retention.prune_history(db.db)
    assert young in _ids(db, "extract_llm")
    db.close()


def test_a_newer_different_chunk_is_not_a_replacement(tmp_path):
    db = _ledger(tmp_path)
    old_meta = {"inference_engine_version": "0.9", "chunk": 0, "chunk_size": 100,
                "piece_sha256": "synthetic-piece", "context": "synthetic-context"}
    old = _row(db, "extract_llm_chunk", message=17, meta=old_meta)
    _row(db, "extract_llm_chunk", message=17, meta={**CUR, **old_meta, "chunk": 1}, age_days=5)
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old in _ids(db, "extract_llm_chunk")

    _row(db, "extract_llm_chunk", message=17, meta={**CUR, **old_meta}, age_days=4)
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old not in _ids(db, "extract_llm_chunk")
    db.close()


def test_a_newer_semantic_chunk_position_is_not_a_replacement(tmp_path):
    db = _ledger(tmp_path)
    old_meta = _semantic_chunk_meta(OLD_GEN)
    old = _row(db, "semantic_extraction_chunk_v2", message=18, meta=old_meta)
    _row(db, "semantic_extraction_chunk_v2", message=18,
         meta={**_semantic_chunk_meta(CUR), "chunk_index": 1}, age_days=5)
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old in _ids(db, "semantic_extraction_chunk_v2")

    _row(db, "semantic_extraction_chunk_v2", message=18, meta=_semantic_chunk_meta(CUR), age_days=4)
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old not in _ids(db, "semantic_extraction_chunk_v2")
    db.close()


def test_stateful_kinds_are_not_covered(tmp_path):
    db = _ledger(tmp_path)
    for kind in ("semantic_facts", "semantic_summary", "semantic_candidate", "patient_context_v1"):
        _row(db, kind, meta=OLD_GEN)
        _row(db, kind, meta=CUR, age_days=5)
    db.db.commit()
    history_retention.prune_history(db.db)
    for kind in ("semantic_facts", "semantic_summary", "semantic_candidate", "patient_context_v1"):
        assert len(_ids(db, kind)) == 2
    db.close()


def _scan_snapshot_for(artifact_id, occurrence_sig):
    return {
        "version": 1,
        "source_binding": "a" * 64,
        "source_sig": "b" * 64,
        "occurrence_sig": occurrence_sig,
        "summary_sig": "d" * 64,
        "summary_chars": 10,
        "summaries": [{"kind": "extract_llm", "artifact_id": artifact_id}],
        "body_chars": 100,
    }


def test_scan_snapshot_referenced_extract_llm_survives_until_scan_completes(tmp_path):
    """Retention must not destroy the physical input an unfinished paid scan can still restore."""
    db = _ledger(tmp_path)
    old = _row(db, "extract_llm", message=20, meta={**CUR, "invalidated": True})
    _row(db, "extract_llm", message=20, meta=CUR, age_days=5)
    snapshot = _scan_snapshot_for(old, "c" * 64)
    db.artifact_add("cloud_usage_reserve", "{}", project_id=1, message_id=20,
                    meta={"route": "patient_context", "unit_key": "scan:20",
                          "scan_snapshot": snapshot})
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old in _ids(db, "extract_llm")

    from patient_context_plan import source_digest
    occurrence = {"synthetic": "completion"}
    complete_sig = source_digest(occurrence)
    db.db.execute(
        "UPDATE artifacts SET meta=json_set(meta,'$.scan_snapshot.occurrence_sig',?) "
        "WHERE kind='cloud_usage_reserve'", (complete_sig,))
    db.artifact_add("patient_context_scan_v1", json.dumps({"complete": True}), project_id=1,
                    meta={"inference_engine_version": "1.0", "source_key": 20,
                          "source_sig": snapshot["source_sig"], "source_occurrence": occurrence})
    db.db.commit()
    history_retention.prune_history(db.db)
    assert old not in _ids(db, "extract_llm")
    db.close()


def test_daily_maintenance_deletes_scan_reference_after_completion(tmp_path, monkeypatch):
    """The daily upkeep connection must read scan reservations by column, not hold them forever."""
    db = _ledger(tmp_path)
    old = _row(db, "extract_llm", message=21, meta={**CUR, "invalidated": True})
    _row(db, "extract_llm", message=21, meta=CUR, age_days=5)
    snapshot = _scan_snapshot_for(old, "c" * 64)
    db.artifact_add("cloud_usage_reserve", "{}", project_id=1, message_id=21,
                    meta={"route": "patient_context", "unit_key": "scan:21",
                          "scan_snapshot": snapshot})

    from patient_context_plan import source_digest
    occurrence = {"synthetic": "completion"}
    db.db.execute(
        "UPDATE artifacts SET meta=json_set(meta,'$.scan_snapshot.occurrence_sig',?) "
        "WHERE kind='cloud_usage_reserve'", (source_digest(occurrence),))
    db.artifact_add("patient_context_scan_v1", json.dumps({"complete": True}), project_id=1,
                    meta={"inference_engine_version": "1.0", "source_key": 21,
                          "source_sig": snapshot["source_sig"], "source_occurrence": occurrence})
    db.db.commit()
    db.close()

    monkeypatch.setattr(maintenance, "DB_MAINT_STATE", str(tmp_path / "maint.json"))
    maintenance.db_maintenance(str(tmp_path / "ledger.db"))
    con = sqlite3.connect(tmp_path / "ledger.db")
    try:
        assert con.execute("SELECT 1 FROM artifacts WHERE artifact_id=?", (old,)).fetchone() is None
    finally:
        con.close()


def test_summary_parts_age_out_only_after_a_summary_of_their_generation(tmp_path):
    db = _ledger(tmp_path)
    part = {**CUR, "summary_meaning_generation": 2, "part_key": "synthetic-part"}
    finished = _row(db, "semantic_summary_chunk", message=30, meta=part)
    summary = _row(db, "semantic_summary", message=30, meta={**CUR, "summary_meaning_generation": 2})
    # resume state: no summary followed it yet, however old it is
    resumable = _row(db, "semantic_summary_chunk", message=31, meta=part)
    # only an earlier-generation summary follows: still the resume state
    earlier = _row(db, "semantic_summary_chunk", message=32, meta=part)
    _row(db, "semantic_summary", message=32, meta=CUR)
    # replaced, but inside the comparison window
    recent = _row(db, "semantic_summary_chunk", message=33, meta=part, age_days=5)
    _row(db, "semantic_summary", message=33, meta={**CUR, "summary_meaning_generation": 2}, age_days=4)
    # a summary of another post proves nothing for this one
    other = _row(db, "semantic_summary_chunk", message=34, meta=part)
    _row(db, "semantic_summary", message=35, meta={**CUR, "summary_meaning_generation": 2})
    db.db.commit()
    history_retention.prune_history(db.db)
    kept = _ids(db, "semantic_summary_chunk")
    assert finished not in kept
    assert {resumable, earlier, recent, other} <= kept
    assert summary in _ids(db, "semantic_summary")
    db.close()
