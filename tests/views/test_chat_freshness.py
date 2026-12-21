"""Synthetic-only contracts of the snapshot pipeline freshness metadata (取得/解析/反映の判別)."""
import json

import pytest

import ledger
import local_chat_view
import mcs_view


def _publish(tmp_path, build):
    path = tmp_path / "ledger.db"
    store = ledger.Ledger(str(path))
    try:
        with store.db:
            build(store.db)
        return ledger.publish_snapshot(str(path), str(tmp_path / "snapshots"))
    finally:
        store.close()


def _base(db, *, fetch_state="complete", last_complete=1700000000.0):
    db.execute("INSERT INTO patients(project_id,patient_name,fetch_state,last_complete_fetch) VALUES(1,'合成 花子',?,?)",
               (fetch_state, last_complete))
    db.execute("INSERT INTO messages(message_id,project_id,sender_name,posted_at_ts,body_text,body_state,content_hash) "
               "VALUES(1,1,'合成 看護師',100,'合成記録','full',?) ", (f"{1:064x}",))


def _run_row(db, status, finished=1700000100.0, run_id=1):
    db.execute("INSERT INTO runs(run_id,started_at,finished_at,status,kind) VALUES(?,?,?,?,'tick')",
               (run_id, finished - 10, finished, status))


def _freshness(db):
    return dict(db.execute("SELECT generation_id, generated_at FROM snapshot_meta").fetchone())


def test_pipeline_status_complete_collection(tmp_path):
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "ok"
        assert status["collected_at"] == 1700000000.0
        assert status["run_state"] == "ok"
        assert status["incomplete_rooms"] == 0
        # Times, counts and state labels only: nothing patient- or post-shaped leaks.
        assert "合成" not in json.dumps(status, ensure_ascii=False)
    finally:
        view.close()


def test_pipeline_status_crashed_run_and_incomplete_room(tmp_path):
    def build(db):
        _base(db, fetch_state="incomplete")
        _run_row(db, "crashed")
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "failed"
        assert status["run_state"] == "crashed"
        assert status["incomplete_rooms"] == 1
    finally:
        view.close()


@pytest.mark.parametrize("run_state", ["failed", "session_expired"])
def test_pipeline_status_failed_collection_states(tmp_path, run_state):
    def build(db):
        _base(db)
        _run_row(db, run_state)
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "failed"
        assert status["run_state"] == run_state
    finally:
        view.close()


def test_pipeline_status_partial_run(tmp_path):
    def build(db):
        _base(db)
        _run_row(db, "partial")
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        assert local_chat_view._pipeline_status(view)["collection_state"] == "partial"
    finally:
        view.close()


def test_pipeline_status_incomplete_room_marks_partial_despite_ok_run(tmp_path):
    def build(db):
        _base(db, fetch_state="incomplete")
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "partial"
        assert status["incomplete_rooms"] == 1
    finally:
        view.close()


def test_pipeline_status_cached_per_generation(tmp_path):
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        first = local_chat_view._pipeline_status(view)
        assert local_chat_view._pipeline_status(view) is first
    finally:
        view.close()


def test_patients_and_chats_carry_pipeline_metadata(tmp_path):
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        patients = local_chat_view.patients(view, None)
        assert patients["pipeline"]["collection_state"] == "ok"
        feed = local_chat_view.chats(view, None)
        assert feed["pipeline"]["collection_state"] == "ok"
        assert "合成" not in json.dumps(feed["pipeline"], ensure_ascii=False)
        column = local_chat_view.chats(view, {1}, project=1)
        assert column["pipeline"]["collected_at"] == 1700000000.0
    finally:
        view.close()


def test_pipeline_status_survives_unreadable_analysis(tmp_path, monkeypatch):
    """A queue read that fails degrades to unknown, never to a fabricated fault."""
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    import operational_progress
    monkeypatch.setattr(operational_progress, "pipeline_progress",
                        lambda *a, **k: (_ for _ in ()).throw(ValueError("synthetic")))
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["analysis_state"] == "unknown"
        # The collection half is independent of the analysis read.
        assert status["collection_state"] == "ok"
    finally:
        view.close()
