"""The care board's patient-context status shows the stored ingest, overview and publication times
and the fair-turn place while a patient waits (#901 item 2); fully synthetic."""
from datetime import datetime
import json
import sqlite3

import pytest

import notify_views
import patient_context_quota as quota
import patient_context_refresh_state as state
import patient_context_status
from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from site_time import JST

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=JST).timestamp()
HOUR = 3600.0
META = {VERSION_KEY: CURRENT_VERSION}
INCOMPLETE = {"coverage": {"inference": {"status": "scan_pending", "complete": False}}}
COMPLETE = {"coverage": {"inference": {"status": "complete", "complete": True}}}


@pytest.fixture
def db(tmp_path):
    ledger = Ledger(str(tmp_path / "ledger.db"))
    with ledger.db:
        for pid in range(1, 6):
            ledger.db.execute("INSERT INTO patients(project_id,is_archived) VALUES(?,?)", (pid, int(pid == 3)))
    yield ledger.db
    ledger.close()


def post(db, pid, message_id, first_seen, updated_seen=None, *, body="synthetic", body_state="full"):
    with db:
        db.execute("INSERT INTO messages(message_id,project_id,body_text,body_state,first_seen,updated_seen) "
                   "VALUES(?,?,?,?,?,?)", (message_id, pid, body, body_state, first_seen, updated_seen or first_seen))


def overview(db, pid, at, *, published):
    with db:
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                   "VALUES(?,?,NULL,'{}','',?,?)", (state.KIND, pid, json.dumps({**META, "published": published}), at))


def bookmarks(db, **stored):
    with db:
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                   "VALUES(?,0,NULL,?,'',?,?)", (state.PROGRESS, json.dumps(stored), json.dumps(META), NOW))


def fair(after, upper):
    return {"version": 1, "turn": 3, "activity_after": None, "fair_after": after, "fair_upper": upper}


def lines(db, pid=1, ev=INCOMPLETE):
    return notify_views.context_status_lines(db, pid, ev, now=NOW, history=False, next_run=True)


def test_new_posts_after_the_newest_overview_are_visible_beside_both_times(db):
    overview(db, 1, NOW - 5 * HOUR, published=True)
    overview(db, 1, NOW - 3 * HOUR, published=False)
    post(db, 1, 10, NOW - 6 * HOUR, updated_seen=NOW - 60)   # re-observed now: not an ingest
    post(db, 1, 11, NOW - 2 * HOUR)
    assert patient_context_status.recorded_times(db, 1) == {
        "ingested": NOW - 2 * HOUR, "analysis_ingested": NOW - 2 * HOUR, "generated": NOW - 3 * HOUR, "published": NOW - 5 * HOUR}
    found = lines(db, ev=COMPLETE)
    assert "最終取込: 03/10 10:00 / 直近の作成: 03/10 09:00 / 直近の公開: 03/10 07:00" in found
    assert "直近の作成より後に取り込んだ投稿があります" in found


def test_a_reflected_patient_shows_its_times_without_a_newer_post_or_a_waiting_place(db):
    post(db, 1, 10, NOW - 6 * HOUR, updated_seen=NOW - 60)
    overview(db, 1, NOW - 3 * HOUR, published=True)
    found = lines(db, ev=COMPLETE)
    assert "最終取込: 03/10 06:00 / 直近の作成: 03/10 09:00 / 直近の公開: 03/10 09:00" in found
    assert not any(line.startswith(("直近の作成より後", "順番待ち")) for line in found)


def test_missing_records_are_named_and_never_read_as_reflected(db):
    found = lines(db, ev=COMPLETE)
    assert "最終取込: 記録なし / 直近の作成: 記録なし / 直近の公開: 記録なし" in found
    post(db, 1, 10, NOW - HOUR)
    assert "直近の作成より後に取り込んだ投稿があります" in lines(db, ev=COMPLETE)


def test_other_patients_records_do_not_count(db):
    post(db, 2, 20, NOW - HOUR)
    overview(db, 2, NOW - HOUR, published=True)
    assert patient_context_status.recorded_times(db, 1) == {"ingested": None, "analysis_ingested": None,
                                                            "generated": None, "published": None}


@pytest.mark.parametrize("stored, pid, ahead", [
    ({}, 4, 2),                                                    # no bookmark yet: a new cycle from the first
    # one family stored: the other walks from its default (1, 2 before 4), so it bounds the count too
    ({"patient_scan": fair(1, 5)}, 4, 2),
    ({"patient_scan_local": fair(1, 5)}, 4, 2),
    ({"patient_scan": fair(1, 5), "patient_scan_local": fair(1, 5)}, 4, 1),  # inside the open cycle: 2 (3 archived)
    ({"patient_scan": fair(4, 5), "patient_scan_local": fair(4, 5)}, 2, 2),  # passed: 5, then a new cycle reaches 1
    ({"patient_scan": fair(0, None)}, 5, 3),                       # a cycle not yet bounded
    ({"patient_scan": fair(1, 2), "patient_scan_local": fair(1, 2)}, 5, 4),  # added after the bound: 2, then 1, 2, 4
    ({"patient_scan": fair(1, 5), "patient_scan_local": fair(4, 5)}, 4, 3),  # role families differ: the larger
])
def test_the_waiting_place_counts_active_patients_the_fair_turn_reaches_first(db, stored, pid, ahead):
    if stored:
        bookmarks(db, **stored)
    assert patient_context_status.queue_position(db, pid) == {"state": "known", "ahead_max": ahead}


@pytest.mark.parametrize("stored, pid", [
    ({"patient_scan": {"version": 1, "turn": 9}}, 4),                       # unreadable bookmark
    ({"patient_scan": fair(1, 5), "patient_scan_local": "broken"}, 4),      # one family's is unreadable
    ({"patient_scan": fair(1, 5)}, 3),                                       # archived patient
    ({"patient_scan": fair(1, 5)}, 99),                                      # no such patient
])
def test_the_waiting_place_is_unknown_rather_than_guessed(db, stored, pid):
    bookmarks(db, **stored)
    assert patient_context_status.queue_position(db, pid) == {"state": "unknown", "ahead_max": None}


@pytest.mark.parametrize("content", ["{", "[]", "null", '{"patient_scan":null,"patient_scan":null}'])
def test_an_unreadable_rotation_is_not_a_fresh_cycle(db, content):
    bookmarks(db, patient_scan=fair(1, 5))
    with db:
        db.execute("UPDATE artifacts SET content=? WHERE project_id=0 AND kind=?", (content, state.PROGRESS))
    assert patient_context_status.queue_position(db, 4) == {"state": "unknown", "ahead_max": None}
    assert "順番待ち: 不明" in lines(db, 4)


def test_a_missing_generation_time_never_borrows_the_kept_overviews_time(db):
    overview(db, 1, NOW - 5 * HOUR, published=True)
    post(db, 1, 10, NOW - 3 * HOUR)
    overview(db, 1, None, published=False)
    found = lines(db, ev=COMPLETE)
    assert "直近の記録: 不明" in found
    assert "直近の作成より後に取り込んだ投稿があります" not in found


def test_a_numeric_publication_flag_is_not_a_published_overview(db):
    overview(db, 1, NOW - HOUR, published=1)
    assert "直近の記録: 不明" in lines(db, ev=COMPLETE)
    counts = patient_context_status.state_counts(db)
    assert counts["partition"]["invalid"] == 1 and counts["partition"]["published"] == 0


def test_reading_the_place_never_moves_the_bookmark(db):
    bookmarks(db, patient_scan=fair(1, 5))
    before = db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=?", (state.PROGRESS,)).fetchall()
    patient_context_status.queue_position(db, 4)
    lines(db, 4)
    assert db.execute("SELECT artifact_id,content FROM artifacts WHERE kind=?", (state.PROGRESS,)).fetchall() == before


def test_the_place_is_shown_only_while_the_patient_waits_with_the_limits_open(db):
    bookmarks(db, patient_scan=fair(1, 5), patient_scan_local=fair(1, 5))
    assert "順番待ち: 巡回順で前に最大 1人（ほかの順番で早まることがあります）" in lines(db, 4)
    # reflected and nothing new: not waiting
    assert not any(line.startswith("順番待ち") for line in lines(db, 4, COMPLETE))
    # the limits do not allow an overview yet: the next-run line already says when, no place is shown
    doc = {"version": 1, "input_key": "a" * 64, "token": "0" * 32, "state": "complete", "reserved_at": NOW - HOUR,
           "lease_until": NOW - HOUR + 600, "started_at": NOW - HOUR + 1, "finished_at": NOW - HOUR + 60, "resumes": 0}
    with db:
        db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                   "VALUES(?,4,NULL,?,'','{}',?)", (quota.KIND, json.dumps(doc, sort_keys=True, separators=(",", ":")),
                                                     NOW - HOUR))
    assert quota.next_generation(db, 4, now=NOW)["state"] == "interval"
    assert not any(line.startswith("順番待ち") for line in lines(db, 4))
    # generation stopped for the patient: no place either
    off = {"coverage": {"inference": {"status": "off", "complete": False}}}
    assert not any(line.startswith("順番待ち") for line in lines(db, 5, off))


def test_an_unreadable_bookmark_or_ledger_says_unknown(db, monkeypatch):
    bookmarks(db, patient_scan={"broken": True})
    assert "順番待ち: 不明" in lines(db, 4)

    def unreadable(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic")
    monkeypatch.setattr(patient_context_status, "recorded_times", unreadable)
    assert "直近の記録: 不明" in lines(db, 4)


def test_only_timestamps_are_read_back_for_record_lines_even_with_large_posts(db):
    post(db, 1, 1, NOW - 3 * HOUR, body="合成" * 100_000, body_state=None)
    post(db, 1, 2, NOW - 2 * HOUR, body="\t\u00a0\u1680\u2002\u2028\u202f\u205f\u3000\n")
    post(db, 1, 3, NOW - HOUR, body=b"synthetic")
    seen = []
    original = db.row_factory

    def capture(cursor, row):
        seen.extend(row)
        return row

    try:
        db.row_factory = capture
        times = patient_context_status.recorded_times(db, 1)
    finally:
        db.row_factory = original
    assert times["ingested"] == NOW - HOUR and times["analysis_ingested"] == NOW - 3 * HOUR
    assert not any(isinstance(field, (str, bytes)) for field in seen)


def test_posts_an_overview_cannot_read_neither_count_as_new_nor_put_the_patient_in_line(db):
    bookmarks(db, patient_scan=fair(1, 5), patient_scan_local=fair(1, 5))
    post(db, 4, 40, NOW - 6 * HOUR)
    overview(db, 4, NOW - 3 * HOUR, published=True)
    post(db, 4, 41, NOW - 2 * HOUR, body="  \n　")                 # blank
    post(db, 4, 42, NOW - HOUR, body="partial", body_state="partial")  # body not fully fetched
    post(db, 4, 43, NOW - 30 * 60, body=None, body_state="deleted")
    times = patient_context_status.recorded_times(db, 4)
    assert times["ingested"] == NOW - 30 * 60 and times["analysis_ingested"] == NOW - 6 * HOUR
    found = lines(db, 4, COMPLETE)
    assert "最終取込: 03/10 11:30 / 直近の作成: 03/10 09:00 / 直近の公開: 03/10 09:00" in found
    assert not any(line.startswith(("直近の作成より後", "順番待ち")) for line in found)
    post(db, 4, 44, NOW - 10 * 60)                                     # a readable post does count
    found = lines(db, 4, COMPLETE)
    assert "直近の作成より後に取り込んだ投稿があります" in found
    assert any(line.startswith("順番待ち: 巡回順で前に最大") for line in found)


@pytest.mark.parametrize("inference, waiting", [
    ({"status": "held", "complete": False, "sources": {"held": 1, "failed": 0}}, False),
    ({"status": "failed", "complete": False, "sources": {"held": 0, "failed": 1}}, False),
    ({"status": "quality_held", "complete": False}, False),
    # a status of higher precedence stands in front of a held source: the count still says so
    ({"status": "dependency_gap", "complete": False, "sources": {"held": 1, "failed": 0}}, False),
    ({"status": "scan_pending", "complete": False, "sources": {"held": 0, "failed": "?"}}, False),
    ({"status": "scan_pending", "complete": False, "sources": {"held": 0, "failed": 0}}, True),
    ({"status": "scan_pending", "complete": False}, True),
    # a quality check that holds the worker back is in neither source count
    ({"status": "audit_pending", "complete": False, "quality": {"held": 0, "failed": 1, "summary": None}}, False),
    ({"status": "audit_pending", "complete": False, "quality": {"held": 1, "failed": 0, "summary": None}}, False),
    ({"status": "summary_pending", "complete": False, "quality": {"held": 0, "failed": 0, "summary": "failed"}}, False),
    ({"status": "audit_pending", "complete": False, "quality": {"held": "?", "failed": 0, "summary": None}}, False),
    ({"status": "audit_pending", "complete": False, "quality": {"held": 0, "failed": 0, "summary": None}}, True),
])
def test_a_held_or_failed_patient_is_not_shown_as_waiting_for_its_turn(db, inference, waiting):
    bookmarks(db, patient_scan=fair(1, 5), patient_scan_local=fair(1, 5))
    found = lines(db, 4, {"coverage": {"inference": inference}})
    assert any(line.startswith("順番待ち") for line in found) is waiting


def test_a_paused_patient_is_not_shown_as_waiting_until_it_is_resumed(db):
    """``control pause`` keeps the worker from choosing the patient until ``resume`` (mcs_queries.paused)."""
    import mcs_queries
    bookmarks(db, patient_scan=fair(1, 5), patient_scan_local=fair(1, 5))
    place = "順番待ち: 巡回順で前に最大 1人（ほかの順番で早まることがあります）"

    def control(content, at):
        with db:
            db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                       "VALUES(?,4,NULL,?,'cco','{}',?)", (mcs_queries.SEMANTIC_CONTROL_KIND, content, at))
    assert place in lines(db, 4)
    control("paused", NOW - HOUR)
    found = lines(db, 4)
    assert not any(line.startswith("順番待ち") for line in found)
    assert any(line.startswith("最終取込") for line in found)   # the stored times stay shown
    # another patient keeps its place; the paused one still counts ahead, as the bookmark reads it
    assert "順番待ち: 巡回順で前に最大 2人（ほかの順番で早まることがあります）" in lines(db, 5)
    control("running", NOW - HOUR / 2)
    assert place in lines(db, 4)


def test_a_pause_state_unreadable_without_named_rows_fails_closed(tmp_path):
    """A reader without ``sqlite3.Row`` rows cannot read the pause state by name: ``_paused`` then
    fails closed as paused, so no place is shown on a guess."""
    import mcs_queries
    ledger = Ledger(str(tmp_path / "plain.db"))
    with ledger.db:
        ledger.db.execute("INSERT INTO patients(project_id,is_archived) VALUES(1,0)")
        ledger.db.execute("INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) "
                          "VALUES(?,1,NULL,'running','cco','{}',?)", (mcs_queries.SEMANTIC_CONTROL_KIND, NOW))
    assert notify_views._paused(ledger.db, 1) is False
    plain = sqlite3.connect(str(tmp_path / "plain.db"))
    try:
        assert plain.row_factory is None
        with pytest.raises(TypeError):
            mcs_queries.paused(plain, 1)
        assert notify_views._paused(plain, 1) is True
    finally:
        plain.close()
        ledger.close()
