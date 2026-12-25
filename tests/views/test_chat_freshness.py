"""Synthetic-only contracts of the snapshot pipeline freshness metadata (取得/解析/反映の判別)."""
import json

import pytest

import ledger
import local_chat_view
import mcs_view


@pytest.fixture(autouse=True)
def _own_health_home(tmp_path, monkeypatch):
    """Each test reads the collector's health record from its own empty home, never a shared one."""
    import mcs_util
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path / "home"))


def _publish(tmp_path, build, *, live=False):
    """Publish a synthetic copy: into this test's own root (``live``, the copy its collector describes)
    or into a separate folder, like a copy named with --snapshot from elsewhere."""
    path = tmp_path / "ledger.db"
    store = ledger.Ledger(str(path))
    dest = tmp_path / "home" / "data" / "snapshots" if live else tmp_path / "snapshots"
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with store.db:
            build(store.db)
        return ledger.publish_snapshot(str(path), str(dest))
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


def test_pipeline_status_partial_run_alone_is_not_a_partial_collection(tmp_path):
    """A partial run may be notification or command trouble alone; with every room fetched it is no gap."""
    def build(db):
        _base(db)
        _run_row(db, "partial")
    snapshot = _publish(tmp_path, build)
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["run_state"] == "partial"
        assert status["collection_state"] == "ok"
    finally:
        view.close()


def _health(tmp_path, record, *, stamp):
    """Write the collector's synthetic health record where the view reads it."""
    import os
    path = tmp_path / "home" / "data" / "health.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    os.utime(path, ns=(stamp, stamp))


def test_pipeline_status_follows_a_failed_run_that_published_no_snapshot(tmp_path):
    """A lapsed login publishes no new copy; the health record still turns the same generation to failed."""
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build, live=True)
    view = mcs_view.View(snapshot)
    try:
        _health(tmp_path, {"run_status": "ok", "collection": "ok", "at": 1700000100.0},
                stamp=1_700_000_100_000_000_000)
        assert local_chat_view._pipeline_status(view)["collection_state"] == "ok"
        _health(tmp_path, {"run_status": "session_expired", "collection": "incomplete",
                 "at": 1700000700.0}, stamp=1_700_000_700_000_000_000)
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "failed"
        assert status["run_state"] == "session_expired"
        assert status["run_at"] == 1700000700.0
        # The data time stays that of the shown copy.
        assert status["collected_at"] == 1700000000.0
    finally:
        view.close()


def test_pipeline_status_uses_the_collectors_own_verdict_for_a_partial_run(tmp_path):
    """A run left partial by notification trouble is no acquisition gap; the collector's incomplete verdict is."""
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build, live=True)
    view = mcs_view.View(snapshot)
    try:
        _health(tmp_path, {"run_status": "partial", "collection": "ok", "at": 1700000700.0,
                 "errors": ["notify_incomplete"]}, stamp=1_700_000_700_000_000_000)
        status = local_chat_view._pipeline_status(view)
        assert status["run_state"] == "partial"
        assert status["collection_state"] == "ok"
        _health(tmp_path, {"run_status": "partial", "collection": "incomplete",
                 "at": 1700001300.0}, stamp=1_700_001_300_000_000_000)
        assert local_chat_view._pipeline_status(view)["collection_state"] == "partial"
    finally:
        view.close()


def test_generation_probe_reports_a_failed_run_without_a_new_generation(tmp_path):
    """A screen left open polls only the generation probe; a lapsed login changes its status line and
    validator while the generation stays, so the band follows without re-reading any patient."""
    import mcs_local_chat

    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build, live=True)
    _health(tmp_path, {"run_status": "ok", "collection": "ok", "at": 1700000100.0},
            stamp=1_700_000_100_000_000_000)
    before = mcs_local_chat.response(str(snapshot), {1}, "generation", "")
    assert before["pipeline"]["collection_state"] == "ok"
    assert mcs_local_chat.response(str(snapshot), {1}, "generation", "") == before
    _health(tmp_path, {"run_status": "session_expired", "collection": "incomplete", "at": 1700000700.0},
            stamp=1_700_000_700_000_000_000)
    after = mcs_local_chat.response(str(snapshot), {1}, "generation", "")
    assert after["generation_id"] == before["generation_id"]
    assert after["pipeline"]["collection_state"] == "failed"
    assert mcs_local_chat._generation_tag(after) != mcs_local_chat._generation_tag(before)
    assert mcs_local_chat._generation_tag(after).startswith(after["generation_id"] + ".")
    assert "合成" not in json.dumps(after, ensure_ascii=False)


def test_a_copy_opened_from_elsewhere_ignores_this_roots_collector(tmp_path):
    """A demo or another root's copy named with --snapshot keeps its own observations: a later failure
    of this root's collector shows neither in its status line nor in its generation probe."""
    import mcs_local_chat

    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    _health(tmp_path, {"run_status": "session_expired", "collection": "incomplete", "at": 1800000000.0},
            stamp=1_800_000_000_000_000_000)
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "ok"
        assert status["run_state"] == "ok"
    finally:
        view.close()
    probe = mcs_local_chat.response(str(snapshot), {1}, "generation", "")
    assert probe["pipeline"]["collection_state"] == "ok"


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


def test_pipeline_caches_and_probe_are_isolated_by_launch_scope(tmp_path, monkeypatch):
    import mcs_local_chat
    from semantic_testkit import _cfg

    def build(db):
        _base(db)
        _run_row(db, "ok")
        db.execute("INSERT INTO patients(project_id,patient_name,last_complete_fetch,fetch_state,is_archived)"
                   " VALUES(2,'合成 2',1700000300,'incomplete',0)")
        db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,state,payload) VALUES('semantic',2,2,'failed','{}')")
        db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,state,payload) VALUES('semantic',1,1,'pending','{}')")

    snapshot = str(_publish(tmp_path, build, live=True))
    monkeypatch.setattr(local_chat_view, "_settings", lambda: (_cfg(), "both"))
    _health(tmp_path, {"run_status": "ok", "collection": "incomplete", "at": 1700000410.0,
                       "collection_detail": "missing_rooms_rechecking", "incomplete_projects": [2],
                       "frontier_review": [3, 4]}, stamp=1_700_000_500_000_000_000)
    fields = ("collection_state", "incomplete_rooms", "review_rooms", "analysis_failed",
              "analysis_pending", "collected_at")
    whole = ("partial", 1, 2, 1, 1, 1700000300)
    for scope, expected in ((None, whole), ({1}, ("ok", 0, 0, 0, 1, 1700000000)),
                            ({2}, ("partial", 1, 0, 1, 0, 1700000300)), (set(), ("ok", 0, 0, 0, 0, None)),
                            ({1, 3}, ("ok", 0, 1, 0, 1, 1700000000)), (None, whole)):
        for route in ("generation", "patients", "chats"):
            status = mcs_local_chat.response(snapshot, scope, route, "")["pipeline"]
            assert tuple(status[key] for key in fields) == expected
    # A display filter does not change the launch's warning band.
    filtered = mcs_local_chat.response(snapshot, {1}, "patients", "", launch_scope=None)["pipeline"]
    assert tuple(filtered[key] for key in fields) == whole
    monkeypatch.setattr(local_chat_view, "_settings", lambda: (_cfg(project_ids=[1]), "first-only"))
    restricted = mcs_local_chat.response(snapshot, {2}, "generation", "")["pipeline"]
    assert restricted["analysis_failed"] == restricted["analysis_pending"] == 0


def test_pipeline_status_does_not_keep_an_interrupted_read(tmp_path, monkeypatch):
    """A read stopped at its deadline answers unknown once; the next request of the same generation reads again."""
    import sqlite3
    import operational_progress

    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    calm = {"pending": 0, "failed": 0, "unknown": 0, "oldest_acquired_age_s": None}
    answers = [sqlite3.OperationalError("interrupted"),
               {"status": "recorded", "enabled": True, "queues": {"arrival": dict(calm), "backfill": dict(calm)}}]

    def progress(*args, **kwargs):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(operational_progress, "pipeline_progress", progress)
    view = mcs_view.View(snapshot)
    try:
        assert local_chat_view._pipeline_status(view)["analysis_state"] == "unknown"
        assert local_chat_view._pipeline_status(view)["analysis_state"] == "ok"
        assert not answers
    finally:
        view.close()


def test_pipeline_status_treats_unread_analysis_results_as_disabled(tmp_path, monkeypatch):
    """With the processing on but no reader of its results, held and failed jobs are not run on purpose:
    the chat reports the analysis as disabled, never as a stall or a fault."""
    import operational_progress

    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    held = {"pending": 4, "failed": 1, "unknown": 0, "oldest_acquired_age_s": 3 * 3600}
    monkeypatch.setattr(operational_progress, "pipeline_progress",
                        lambda *a, **k: {"status": "recorded", "enabled": True, "semantic_results_consumed": False,
                                         "queues": {"arrival": dict(held), "backfill": dict(held)}})
    view = mcs_view.View(snapshot)
    try:
        assert local_chat_view._pipeline_status(view)["analysis_state"] == "disabled"
    finally:
        view.close()


def test_pipeline_status_follows_a_changed_setting_within_one_generation(tmp_path, monkeypatch):
    """Turning the result readers back on is a settings change, not a new generation: the status reads again."""
    import operational_progress

    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    held = {"pending": 4, "failed": 0, "unknown": 0, "oldest_acquired_age_s": 3 * 3600}
    reading = {"consumed": False, "sig": "readers-off"}
    monkeypatch.setattr(local_chat_view, "_settings", lambda: ({"synthetic": True}, reading["sig"]))
    monkeypatch.setattr(operational_progress, "pipeline_progress",
                        lambda *a, **k: {"status": "recorded", "enabled": True,
                                         "semantic_results_consumed": reading["consumed"],
                                         "queues": {"arrival": dict(held), "backfill": dict(held)}})
    view = mcs_view.View(snapshot)
    try:
        assert local_chat_view._pipeline_status(view)["analysis_state"] == "disabled"
        reading.update(consumed=True, sig="readers-on")
        assert local_chat_view._pipeline_status(view)["analysis_state"] == "busy"
    finally:
        view.close()


@pytest.mark.parametrize("status, expected", [("pending", "attention"), ("failed", "attention"), ("done", "ok")])
def test_pipeline_status_reports_unfinished_jobs_with_unreadable_payloads(tmp_path, monkeypatch, status, expected):
    from semantic_testkit import _cfg

    def build(db):
        _base(db)
        _run_row(db, "ok")
        db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,state,payload) VALUES('semantic',1,1,?,?)",
                   (status, "malformed"))

    snapshot = _publish(tmp_path, build)
    monkeypatch.setattr(local_chat_view, "_settings", lambda: (_cfg(), "test"))
    view = mcs_view.View(snapshot)
    try:
        state = local_chat_view._pipeline_status(view)
        assert state["analysis_state"] == expected
        assert "malformed" not in json.dumps(state)
    finally:
        view.close()


def test_pipeline_status_stays_known_when_finished_jobs_exceed_the_size_bound(tmp_path, monkeypatch):
    """Finished jobs pile up over the years; the status line reads only the unfinished ones."""
    import operational_progress
    from semantic_testkit import _cfg

    def build(db):
        _base(db)
        _run_row(db, "ok")
        db.executemany("INSERT INTO fetch_jobs(kind,project_id,message_id,state,payload) VALUES('semantic',1,?,?,?)",
                       [(1, "pending", '{"eligible":true}'),
                        *((mid, "done", json.dumps({"unused": "x" * 100})) for mid in range(2, 6))])

    snapshot = _publish(tmp_path, build)
    monkeypatch.setattr(operational_progress, "_MAX_JOB_TEXT", 200)
    monkeypatch.setattr(local_chat_view, "_settings", lambda: (_cfg(), "test"))
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert (status["analysis_state"], status["analysis_pending"], status["analysis_failed"]) == ("busy", 1, 0)
    finally:
        view.close()


def test_pipeline_status_does_not_warn_for_retired_jobs_alone(tmp_path, monkeypatch):
    """Jobs retired by a person's approval remain failed rows but need no action: no analysis warning."""
    import operational_progress

    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    retired = {"pending": 0, "failed": 3, "retired": 3, "unknown": 0, "oldest_acquired_age_s": None}
    monkeypatch.setattr(operational_progress, "pipeline_progress",
                        lambda *a, **k: {"status": "recorded", "enabled": True, "semantic_results_consumed": True,
                                         "queues": {"arrival": dict(retired), "backfill": dict(retired)}})
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["analysis_state"] == "ok"
        assert status["analysis_failed"] == 0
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


def test_pipeline_status_does_not_call_a_reprocess_backlog_a_stall(tmp_path, monkeypatch):
    """Waiting reprocesses of analysed posts are counted apart; only unanalysed posts make a backlog."""
    import operational_progress

    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build)
    queue = {"pending": 5, "failed": 0, "unknown": 0, "reprocess": 5,
             "oldest_acquired_age_s": 92 * 86400, "oldest_new_acquired_age_s": None}
    monkeypatch.setattr(operational_progress, "pipeline_progress",
                        lambda *a, **k: {"status": "recorded", "enabled": True, "semantic_results_consumed": True,
                                         "queues": {"arrival": dict(queue, pending=0, reprocess=0,
                                                                    oldest_acquired_age_s=None),
                                                    "backfill": dict(queue)}})
    view = mcs_view.View(snapshot)
    try:
        status = local_chat_view._pipeline_status(view)
        assert status["analysis_state"] == "ok"
        assert status["analysis_pending"] == 0 and status["analysis_reprocess"] == 5
        assert status["analysis_oldest_age_s"] is None
    finally:
        view.close()


def test_review_rooms_remain_visible_as_counts_until_the_collector_clears_them(tmp_path):
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build, live=True)
    view = mcs_view.View(snapshot)
    try:
        record = {"run_status": "ok", "collection": "ok", "at": 1700000700.0,
                  "frontier_review": [4567899876543, 4567899876543, 4567899876544, True, None, [], "invalid"]}
        _health(tmp_path, record, stamp=1_700_000_700_000_000_000)
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "ok" and status["review_rooms"] == 2
        assert "frontier_review" not in status and "4567899876543" not in json.dumps(status)
        _health(tmp_path, dict(record, frontier_review=[]), stamp=1_700_000_800_000_000_000)
        assert local_chat_view._pipeline_status(view)["review_rooms"] == 0
        _health(tmp_path, dict(record, at=1700000000.0), stamp=1_700_000_900_000_000_000)
        assert local_chat_view._pipeline_status(view)["review_rooms"] == 0
    finally:
        view.close()


def test_pipeline_status_names_a_room_gone_from_mcs_apart_from_a_fetch_gap(tmp_path):
    """The only "incomplete" room is one gone from MCS's list and still re-checked: not a fetch failure."""
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build, live=True)
    view = mcs_view.View(snapshot)
    try:
        _health(tmp_path, {"run_status": "partial", "collection": "incomplete", "at": 1700000700.0,
                           "incomplete_projects": [9], "coverage_stalled": [], "frontier_waiting": 1,
                           "collection_detail": "missing_rooms_rechecking"},
                stamp=1_700_000_700_000_000_000)
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "rechecking" and status["missing_rooms"] == 1
        # a room whose re-check is due but not read this run is still only re-checked
        _health(tmp_path, {"run_status": "partial", "collection": "incomplete", "at": 1700000900.0,
                           "incomplete_projects": [9], "coverage_stalled": [], "frontier_waiting": 0,
                           "collection_detail": "missing_rooms_rechecking"},
                stamp=1_700_000_900_000_000_000)
        status = local_chat_view._pipeline_status(view)
        assert status["collection_state"] == "rechecking" and status["missing_rooms"] == 1
        _health(tmp_path, {"run_status": "partial", "collection": "incomplete", "at": 1700001300.0,
                           "incomplete_projects": [9], "coverage_stalled": [], "frontier_waiting": 1},
                stamp=1_700_001_300_000_000_000)
        # A count carried over from an earlier run (a stopped collection) proves no other room was read.
        assert local_chat_view._pipeline_status(view)["collection_state"] == "partial"
    finally:
        view.close()


def test_kept_snapshot_parts_stay_bounded_within_one_generation(tmp_path):
    """Each launch scope keeps its own snapshot part. The limit applies to them all, so old ones are dropped."""
    def build(db):
        _base(db)
        _run_row(db, "ok")
    view = mcs_view.View(_publish(tmp_path, build))
    try:
        for project in range(1, 8):
            local_chat_view._pipeline_status(view, {project})
        kept = [key[0] for key in local_chat_view._CACHE[view.meta["generation_id"]] if type(key) is tuple]
        for group in ("pipeline-snapshot", "pipeline-status"):
            assert 1 <= sum(name.startswith(group) for name in kept) <= 4
    finally:
        view.close()


def test_unlisted_room_labels_distinguish_a_removal_from_a_deletion(tmp_path):
    """The health record's per-room failure kind picks the chip's guidance: a re-invitation
    for a room the account was removed from (403), a deletion note for a room that is gone (404),
    and the generic label for a record written before the kind was kept."""
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build, live=True)
    view = mcs_view.View(snapshot)
    try:
        record = {"run_status": "partial", "collection": "incomplete", "at": 1700000700.0,
                  "incomplete_projects": [], "coverage_stalled": [],
                  "frontier_review": [11, 12, 13],
                  "frontier_review_reasons": {"11": "forbidden", "12": "http_error",
                                              "13": "nonsense", "99": "forbidden"}}
        _health(tmp_path, record, stamp=1_700_000_700_000_000_000)
        labels = local_chat_view._unlisted_rooms(view, None)
        assert labels[11] == local_chat_view._REVIEW_LABELS["forbidden"]
        assert labels[12] == local_chat_view._REVIEW_LABELS["http_error"]
        # an unknown or missing kind falls back to the generic review label
        assert labels[13] == local_chat_view._REVIEW_LABEL
        assert "再招待" in labels[11] and "削除" in labels[12]
        # a reason for a room that is not in review never surfaces
        assert 99 not in labels
        # scoping hides out-of-scope rooms and their reasons alike
        scoped = local_chat_view._unlisted_rooms(view, {11})
        assert sorted(scoped) == [11]
    finally:
        view.close()


def test_unlisted_room_labels_without_reasons_keep_the_generic_label(tmp_path):
    def build(db):
        _base(db)
        _run_row(db, "ok")
    snapshot = _publish(tmp_path, build, live=True)
    view = mcs_view.View(snapshot)
    try:
        _health(tmp_path, {"run_status": "partial", "collection": "incomplete", "at": 1700000700.0,
                           "incomplete_projects": [], "coverage_stalled": [], "frontier_review": [11]},
                stamp=1_700_000_700_000_000_000)
        assert local_chat_view._unlisted_rooms(view, None) == {11: local_chat_view._REVIEW_LABEL}
    finally:
        view.close()
