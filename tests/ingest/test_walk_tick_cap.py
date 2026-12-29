"""Synthetic: self_probe and backfill visit at most WALK_TICK_CAP patients per
tick, rotate on their walk cursors, and backfill follows the probe's window."""
from contextlib import closing
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import collection_stages
import frontier_retry
import health_report
import job_ops
import session_recovery
import mcs_contract
import run_check
from ingest_testkit import _ledger, _message, _unread_patient
from ledger import LedgerReader

ROTATION = [[1, 2, 3], [4, 5, 6], [7, 1, 2]]


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(collection_stages, "WALK_TICK_CAP", 3)
    store = _ledger(tmp_path)
    for pid in range(1, 8):
        store.ensure_patient(pid)
        store.save_messages([_message(mid=pid * 10, project_id=pid)])
        store.set_coverage(pid, store.high_watermark(pid))
    yield store
    store.close()


def _adapter(visited):
    def latest(pid):
        visited.append(("probe", pid))
        return {"message_id": pid * 10, "is_self_only": False}   # already stored

    def history(pid, since, **kw):
        visited.append(("backfill", pid))
        return mcs_contract.MessageBatch([], pages=1, reached=True)
    return SimpleNamespace(fetch_latest=latest, fetch_history=history)


@pytest.mark.parametrize("stage,kind", [
    (collection_stages.stage_self_probe, "probe"),
    (collection_stages.stage_backfill, "backfill")])
def test_each_tick_visits_the_cap_and_every_patient_within_ceil_n_over_cap(db, stage, kind):
    visited = []
    ticks = []
    for run_id in (1, 2, 3):
        visited.clear()
        result = {"errors": [], "new_messages": 0, "backfilled": 0}
        stage(_adapter(visited), db, result, time.monotonic() + 300, run_id)
        assert result["errors"] == []   # the cap is not a deadline failure
        ticks.append([pid for k, pid in visited if k == kind])
    assert ticks == ROTATION


def test_backfill_walks_the_probe_window_and_keeps_its_own_cursor(db, monkeypatch):
    """Backfill stores own/other-read posts silently, so it must never reach
    a patient before this tick's probe: with self_posts on it walks the
    probe's window instead of its own cursor."""
    visited = []
    monkeypatch.setattr(collection_stages, "stage_unread", lambda *a, **k: None)
    monkeypatch.setattr(session_recovery, "outage_since", lambda: None)
    args = SimpleNamespace(mark_read=False, jobs_only=False, no_backfill=False)
    ticks = []
    for run_id in (1, 2, 3):
        visited.clear()
        result = {"errors": [], "new_messages": 0, "backfilled": 0, "run_id": run_id}
        run_check._stage_fetch(_adapter(visited), db, args, {"self_posts": True}, result,
                               time.monotonic() + 300, run_id, False, 86400)
        ticks.append(visited[:])
    assert ticks == [[("probe", p) for p in t] + [("backfill", p) for p in t] for t in ROTATION]
    assert collection_stages.walk_order(db, "backfill")[0]["project_id"] == 1


def _fetch_with_self_posts(db, monkeypatch, visited, clock, deadline):
    """Run three ticks of _stage_fetch with self_posts on and a fake clock."""
    monkeypatch.setattr(collection_stages, "stage_unread", lambda *a, **k: None)
    monkeypatch.setattr(session_recovery, "outage_since", lambda: None)
    fake_time = SimpleNamespace(monotonic=clock, time=time.time)
    monkeypatch.setattr(collection_stages, "time", fake_time)
    monkeypatch.setattr(session_recovery, "time", fake_time)  # with_relogin's stage seconds
    args = SimpleNamespace(mark_read=False, jobs_only=False, no_backfill=False)
    ticks = []
    for run_id in (1, 2, 3):
        visited.clear()
        result = {"errors": [], "new_messages": 0, "backfilled": 0, "run_id": run_id}
        run_check._stage_fetch(_adapter(visited), db, args, {"self_posts": True}, result,
                               deadline, run_id, False, 86400)
        ticks.append((visited[:], result["errors"]))
    return ticks


def test_backfill_deadline_in_the_probe_window_resumes_at_the_patient_not_reached(db, monkeypatch):
    """A backfill deadline inside the probe's window must not drop the rest
    of it: the next tick probes and backfills from the patient not reached,
    instead of moving on to the next window and starving those patients."""
    visited = []
    # every visit costs 100s: the probe (margin 60) finishes its window of 3,
    # backfill (margin 30) reaches one patient and stops at the next
    ticks = _fetch_with_self_posts(db, monkeypatch, visited, lambda: len(visited) * 100, 350)
    starts = [(1, [1, 2, 3]), (2, [2, 3, 4]), (3, [3, 4, 5])]
    for (seen, errors), (stopped_at, probed) in zip(ticks, starts):
        assert seen == [("probe", p) for p in probed] + [("backfill", stopped_at)]
        assert errors == ["deadline_exceeded"]


def test_backfill_never_walks_a_patient_the_probe_deadline_did_not_reach(db, monkeypatch):
    """Backfill stores own/other-read posts silently, so a probe deadline
    cuts the window it hands to backfill at the first patient not probed."""
    visited = []
    # only probes cost time: the probe stops at its third patient, backfill has room
    clock = lambda: 100 * sum(k == "probe" for k, _ in visited)  # noqa: E731
    ticks = _fetch_with_self_posts(db, monkeypatch, visited, clock, 250)
    for seen, errors in ticks:
        probed = [p for k, p in seen if k == "probe"]
        assert [p for k, p in seen if k == "backfill"] == probed and len(probed) == 2
        assert errors == ["self_probe: deadline_exceeded"]
    assert [[p for k, p in s if k == "probe"] for s, _ in ticks] == [[1, 2], [3, 4], [5, 6]]

def _failure(code):
    # "forbidden": the adapter's project-level 403 after a valid session check
    if code == "forbidden":
        return mcs_contract.MCSError("forbidden", status=403)
    return mcs_contract.MCSError("http_error", status=code)


@pytest.fixture
def missing_walk(db, monkeypatch):
    """One unavailable room alongside six live rooms. No real account or read ACK."""
    monkeypatch.setattr(collection_stages, "WALK_TICK_CAP", 7)
    monkeypatch.setattr(session_recovery, "outage_since", lambda: None)
    args = SimpleNamespace(mark_read=False, jobs_only=False, no_backfill=False, no_notify=True)
    offset = 0

    def tick(*, probe=404, history=404, partial=False, listed=False, empty=False, advance=480,
             self_posts=True):
        nonlocal offset
        offset += advance
        calls = []
        room = SimpleNamespace(project_id=1 if listed else 2)
        snap = mcs_contract.UnreadSnapshot(1800000000 + offset, [], [] if empty else [room])
        monkeypatch.setattr(collection_stages, "stage_unread", lambda *a, **kw: snap)

        def latest(pid):
            calls.append(("probe", pid))
            if pid == 1 and probe:
                raise _failure(probe)
            return {"message_id": pid * 10, "is_self_only": False}

        def fetch(pid, since, **kwargs):
            calls.append(("backfill", pid))
            if pid == 1 and history == "nothing":
                return mcs_contract.MessageBatch([], pages=0)
            if pid == 1 and history:
                error = _failure(history)
                return mcs_contract.MessageBatch([], pages=int(partial), error=error)
            return mcs_contract.MessageBatch([], pages=1, reached=True)

        result = {"errors": [], "new_messages": 0, "backfilled": 0, "incomplete": []}
        run_check._stage_fetch(SimpleNamespace(fetch_latest=latest, fetch_history=fetch),
                               db, args, {"self_posts": self_posts}, result,
                               time.monotonic() + 300, 1, False, None)
        probes = [p for op, p in calls if op == "probe"]
        if self_posts:
            assert probes == [p for op, p in calls if op == "backfill"]
            assert sum(p != 1 for _, p in calls) == 12
        else:
            # only a recorded missing room is probed; the live rooms are only backfilled
            assert set(probes) <= {1} and sum(p != 1 for _, p in calls) == 6
        return [op for op, pid in calls if pid == 1], result
    return tick


def test_missing_room_wait_keeps_coverage_and_rechecks_on_expiry_or_listing(db, missing_walk):
    before = db.coverage_ts(1)
    for _ in range(3):
        assert missing_walk()[0] == ["probe", "backfill"]
    seen, result = missing_walk(advance=frontier_retry.WAIT_S - 1)
    assert not seen and not result["errors"]
    assert result["incomplete"] == [1]
    assert health_report.collection(result)["collection"] == "incomplete"
    assert health_report.collection(result)["frontier_waiting"] == 1
    assert missing_walk(advance=1)[0] == ["probe", "backfill"]
    assert not missing_walk()[0]
    assert db.coverage_ts(1) == before and not db.probe_marker(1)
    assert len(db.artifacts(frontier_retry.KIND)) == 1
    seen, result = missing_walk(listed=True, probe=None, history=None)
    assert seen == ["probe", "backfill"] and health_report.collection(result)["collection"] == "ok"
    assert missing_walk()[0] == ["probe", "backfill"]


@pytest.mark.parametrize("returned", [{"listed": True}, {"probe": None}, {"history": None}])
def test_listing_or_successful_read_clears_missing_streak(missing_walk, returned):
    for options in ({}, {}, returned, {}, {}, {}):
        assert missing_walk(**options)[0] == ["probe", "backfill"]
    assert not missing_walk()[0]


@pytest.mark.parametrize("different", [
    {"empty": True}, {"probe": 403}, {"history": 429}, {"history": 500}, {"partial": True},
    {"history": "nothing"},
])
def test_unpaired_or_partial_observation_keeps_missing_streak(missing_walk, different):
    # Neither a paired 404 nor a successful read: the count neither advances nor resets.
    for options in ({}, {}, different, {}):
        assert missing_walk(**options)[0] == ["probe", "backfill"]
    seen, result = missing_walk()
    assert not seen and result["frontier_waiting"] == 1


@pytest.mark.parametrize("gap", [frontier_retry.WAIT_S, 7 * 86400])
def test_long_pause_between_observations_keeps_missing_streak(missing_walk, gap):
    for _ in range(2):
        assert missing_walk()[0] == ["probe", "backfill"]
    assert missing_walk(advance=gap)[0] == ["probe", "backfill"]
    assert not missing_walk()[0]


def _finish_and_count_room_reads(db, retry):
    result = {"incomplete": []}
    with patch.object(db, "frontier_patients", wraps=db.frontier_patients) as read:
        retry.finish(result)
    return result, read.call_count


@pytest.mark.parametrize("content", [None, "{}", " { } ", '{"1":[0,1]}', '{"2":[3,1]}'])
def test_finish_skips_room_read_and_normalizes_empty_or_returned_records(db, content):
    if content is not None:
        db.artifact_add(frontier_retry.KIND, content)
    snapshot = mcs_contract.UnreadSnapshot(1800005000, [], [_unread_patient(2)])
    retry = frontier_retry.for_snapshot(db, snapshot)
    result, reads = _finish_and_count_room_reads(db, retry)
    assert reads == 0 and result == {"incomplete": []}
    saved = [row["content"] for row in db.artifacts(frontier_retry.KIND)]
    assert saved == ([] if content is None else ["{}"])


@pytest.mark.parametrize("failure,kind", [(404, "http_error"), ("forbidden", "forbidden")])
def test_finish_records_first_paired_failure_without_rereading_rooms(db, failure, kind):
    snapshot = mcs_contract.UnreadSnapshot(1800005000, [], [_unread_patient(2)])
    retry = frontier_retry.for_snapshot(db, snapshot)
    retry.window([{"project_id": 1}])
    retry.probe_failed(1, _failure(failure))
    retry.begin_history()
    retry.history_failed(1, _failure(failure))
    result, reads = _finish_and_count_room_reads(db, retry)
    assert reads == 0 and result == {"incomplete": []}
    row, = db.artifacts(frontier_retry.KIND)
    assert json.loads(row["content"]) == {"1": [1, snapshot.timestamp, kind]}


def test_finish_rechecks_archives_for_waiting_rooms_outside_the_window(db):
    snapshot = mcs_contract.UnreadSnapshot(1800005000, [], [_unread_patient(2)])
    entry = [frontier_retry.STRIKES, snapshot.timestamp - 1, "http_error"]
    db.artifact_add(frontier_retry.KIND, json.dumps({"1": entry, "3": entry}))
    retry = frontier_retry.for_snapshot(db, snapshot)
    retry.window([{"project_id": 2}])
    assert db.archive_project(1)
    result, reads = _finish_and_count_room_reads(db, retry)
    assert reads == 1
    assert result == {"incomplete": [3], "frontier_waiting": 1, "frontier_rechecking": [3]}
    row, = db.artifacts(frontier_retry.KIND)
    assert json.loads(row["content"]) == {"3": entry}


def test_due_room_the_walk_did_not_reach_keeps_its_streak(db, missing_walk):
    for _ in range(2):
        missing_walk()
    # A tick whose deadline ends before the room: it is due but never probed.
    snapshot = mcs_contract.UnreadSnapshot(1800005000, [], [SimpleNamespace(project_id=2)])
    retry = frontier_retry.for_snapshot(db, snapshot)
    assert retry.window([{"project_id": 1}]) == [{"project_id": 1}]
    result = {"incomplete": []}
    retry.finish(result)
    assert result["incomplete"] == []
    assert missing_walk(advance=5000)[0] == ["probe", "backfill"]
    assert not missing_walk()[0]


def test_unreached_room_past_its_wait_stays_incomplete(db, missing_walk):
    for _ in range(frontier_retry.STRIKES):
        missing_walk()
    snapshot = mcs_contract.UnreadSnapshot(1800000000 + frontier_retry.STRIKES * 480 + frontier_retry.WAIT_S,
                                           [], [SimpleNamespace(project_id=2)])
    retry = frontier_retry.for_snapshot(db, snapshot)
    assert retry.window([{"project_id": 1}]) == [{"project_id": 1}]
    result = {"incomplete": []}
    retry.finish(result)
    assert result["incomplete"] == [1]
    assert frontier_retry.held_rooms(db) == {1}


@pytest.mark.parametrize("snapshot", [
    mcs_contract.UnreadSnapshot(1800005000, [], [SimpleNamespace(project_id=2)]),   # outage, --no-backfill
    mcs_contract.UnreadSnapshot(1800005000, [], []),                                # empty listing
])
def test_tick_without_a_paired_walk_keeps_missing_streak(db, missing_walk, snapshot):
    for _ in range(2):
        missing_walk()
    result = {"incomplete": []}
    assert frontier_retry.for_snapshot(db, snapshot, enabled=False, result=result) is None
    assert result == {"incomplete": []}
    assert missing_walk(advance=5000)[0] == ["probe", "backfill"]
    seen, result = missing_walk()
    assert not seen and result["frontier_waiting"] == 1


def test_no_backfill_run_keeps_missing_streak(db, missing_walk, monkeypatch):
    for _ in range(2):
        missing_walk()
    snap = mcs_contract.UnreadSnapshot(1800005000, [], [SimpleNamespace(project_id=2)])
    monkeypatch.setattr(collection_stages, "stage_unread", lambda *a, **kw: snap)
    def latest(pid):
        if pid == 1:
            raise mcs_contract.MCSError("http_error", status=404)
        return {"message_id": pid * 10, "is_self_only": False}

    adapter = SimpleNamespace(fetch_latest=latest)
    args = SimpleNamespace(mark_read=False, jobs_only=False, no_backfill=True, no_notify=True)
    result = {"errors": [], "new_messages": 0, "backfilled": 0, "incomplete": []}
    run_check._stage_fetch(adapter, db, args, {"self_posts": True}, result,
                           time.monotonic() + 300, 1, False, None)
    assert missing_walk(advance=5000)[0] == ["probe", "backfill"]
    assert not missing_walk()[0]


def test_self_posts_off_still_rechecks_a_held_room_until_review(db, missing_walk):
    """Holding a room's jobs must not depend on self_posts: backfill rechecks it."""
    for _ in range(frontier_retry.STRIKES):
        missing_walk()
    assert frontier_retry.held_rooms(db) == {1}
    seen, result = missing_walk(self_posts=False)
    assert not seen and result["frontier_waiting"] == 1 and result["incomplete"] == [1]
    for strike in range(frontier_retry.STRIKES + 1, frontier_retry.REVIEW_STRIKES + 1):
        seen, result = missing_walk(advance=frontier_retry.WAIT_S, self_posts=False)
        assert seen == ["probe", "backfill"]
        assert result.get("frontier_review") == ([1] if strike == frontier_retry.REVIEW_STRIKES else None)
    seen, result = missing_walk(advance=frontier_retry.WAIT_S, self_posts=False)
    assert not seen and result["frontier_review"] == [1] and result["incomplete"] == []


def test_self_posts_off_recheck_releases_a_room_that_answers(db, missing_walk):
    for _ in range(frontier_retry.STRIKES):
        missing_walk()
    seen, _ = missing_walk(advance=frontier_retry.WAIT_S, probe=None, history=None, self_posts=False)
    assert seen == ["probe", "backfill"] and frontier_retry.held_rooms(db) == set()


def test_self_posts_off_never_starts_a_missing_count(db, missing_walk):
    for _ in range(frontier_retry.STRIKES + 1):
        seen, result = missing_walk(self_posts=False)
        assert seen == ["backfill"] and "frontier_waiting" not in result
    assert frontier_retry.held_rooms(db) == set()


class _JobAdapter:
    def __init__(self):
        self.read = []

    def fetch_history(self, pid, since, max_pages=2, start_page=1, **kwargs):
        self.read.append(pid)
        return mcs_contract.MessageBatch([], pages=1, reached=True)


@pytest.mark.parametrize("kind, drain", [
    ("history_head", job_ops.run_history_jobs), ("reconcile", job_ops.run_reconcile_jobs)])
def test_held_missing_room_jobs_are_not_taken(db, missing_walk, kind, drain):
    payload = {"page": 1} if kind == "reconcile" else {"since": 0, "page": 1, "pages": 1, "trickle": False}
    for pid in (1, 3):
        db.job_add(kind, pid, payload=payload)
    for _ in range(frontier_retry.STRIKES - 1):
        missing_walk()
    assert frontier_retry.held_rooms(db) == set()
    missing_walk()
    assert frontier_retry.held_rooms(db) == {1}
    adapter = _JobAdapter()
    drain(adapter, db, {"errors": []}, time.monotonic() + 300)
    assert adapter.read == [3]
    row = db.db.execute("SELECT state,attempts FROM fetch_jobs WHERE kind=? AND project_id=1", (kind,)).fetchone()
    assert tuple(row) == ("pending", 0)
    # A listing releases the room and its jobs are taken again.
    missing_walk(listed=True, probe=None, history=None)
    assert frontier_retry.held_rooms(db) == set()
    drain(adapter, db, {"errors": []}, time.monotonic() + 300)
    assert 1 in adapter.read[1:]


def _reach_review(missing_walk, **failure):
    for _ in range(frontier_retry.STRIKES):
        assert missing_walk(**failure)[0] == ["probe", "backfill"]
    for strike in range(frontier_retry.STRIKES + 1, frontier_retry.REVIEW_STRIKES + 1):
        seen, result = missing_walk(advance=frontier_retry.WAIT_S, **failure)
        assert seen == ["probe", "backfill"]
        assert result.get("frontier_review") == ([1] if strike == frontier_retry.REVIEW_STRIKES else None)


@pytest.mark.parametrize("failure", [
    {"probe": "forbidden", "history": "forbidden"}, {"probe": "forbidden"}, {"history": "forbidden"}])
def test_room_whose_access_was_withdrawn_reaches_review(db, missing_walk, failure):
    # A session-checked 403 does not resolve by retrying, unlike 429 or 5xx.
    _reach_review(missing_walk, **failure)
    seen, result = missing_walk(advance=frontier_retry.WAIT_S, **failure)
    assert not seen and result["frontier_review"] == [1] and result["incomplete"] == []
    assert frontier_retry.held_rooms(db) == {1}


def test_long_missing_room_is_set_aside_for_review_without_incomplete_collection(db, missing_walk):
    before = db.coverage_ts(1)
    _reach_review(missing_walk)
    for advance in (480, frontier_retry.WAIT_S, 86400):
        seen, result = missing_walk(advance=advance)
        assert not seen and not result["errors"]
        assert result["incomplete"] == [] and "frontier_waiting" not in result
        verdict = health_report.collection(result)
        assert verdict["collection"] == "ok"
        # still unread and named for a person, never hidden
        assert verdict["frontier_review"] == [1]
    assert db.coverage_ts(1) == before and not db.probe_marker(1)
    assert db.db.execute("SELECT is_archived FROM patients WHERE project_id=1").fetchone()[0] == 0
    seen, result = missing_walk(listed=True, probe=None, history=None)
    assert seen == ["probe", "backfill"] and "frontier_review" not in result
    assert health_report.collection(result)["frontier_review"] == []


@pytest.mark.parametrize("advance", [0, -60])
def test_review_hold_survives_repeated_or_earlier_snapshot_time(missing_walk, advance):
    _reach_review(missing_walk)
    seen, result = missing_walk(advance=advance)
    assert not seen and result["frontier_review"] == [1]
    assert missing_walk(listed=True, probe=None, history=None)[0] == ["probe", "backfill"]


def test_discovery_releases_review_before_next_unlisted_walk(db, missing_walk):
    _reach_review(missing_walk)
    job_ops.seed_discovery(db)
    result = {"errors": [], "frontier_review": [1]}
    adapter = SimpleNamespace(list_projects=lambda: [_unread_patient(1)])
    job_ops.run_discovery(adapter, db, result, time.monotonic() + 600)
    assert not result["errors"] and result["frontier_review"] == []
    assert missing_walk()[0] == ["probe", "backfill"]


def test_return_is_persisted_even_if_session_ends_before_finish(db, missing_walk):
    _reach_review(missing_walk)
    snapshot = mcs_contract.UnreadSnapshot(1800200000, [], [_unread_patient(1)])
    assert frontier_retry.for_snapshot(db, snapshot) is not None
    # An expired session aborts the probe without calling finish().
    assert missing_walk()[0] == ["probe", "backfill"]


def test_return_survives_interruption_during_unread_fetch(db):
    db.artifact_add(frontier_retry.KIND, '{"1":[15,1800000000],"2":[15,1800000000]}')
    room = _unread_patient(1)
    snap = mcs_contract.UnreadSnapshot(1800200000, [room], [room])

    def interrupted(*args, **kwargs):
        raise InterruptedError()

    adapter = SimpleNamespace(list_unread=lambda: snap, fetch_unread_messages=interrupted)
    with pytest.raises(InterruptedError):
        collection_stages.stage_unread(adapter, db, {"errors": [], "incomplete": []},
                                       time.monotonic() + 60, db.begin_run(None))
    next_snapshot = mcs_contract.UnreadSnapshot(1800200480, [], [_unread_patient(3)])
    assert frontier_retry.for_snapshot(db, next_snapshot).review == {2}


@pytest.mark.parametrize("elapsed", [frontier_retry.WAIT_S - 1, frontier_retry.WAIT_S])
def test_missing_room_outside_the_walk_window_still_counts_as_incomplete(db, missing_walk, elapsed):
    for _ in range(frontier_retry.STRIKES):
        missing_walk()
    snapshot = mcs_contract.UnreadSnapshot(1800000000 + frontier_retry.STRIKES * 480 + elapsed, [],
                                           [SimpleNamespace(project_id=2)])
    retry = frontier_retry.for_snapshot(db, snapshot)
    assert retry.window([{"project_id": 2}]) == [{"project_id": 2}]
    result = {"incomplete": [], "snapshot_ts": snapshot.timestamp}
    retry.finish(result)
    assert result["incomplete"] == [1]
    assert result.get("frontier_waiting", 0) == int(elapsed < frontier_retry.WAIT_S)
    assert health_report.collection(result)["collection"] == "incomplete"
    assert missing_walk(advance=frontier_retry.WAIT_S, probe=None, history=None)[1]["incomplete"] == []


def test_review_record_is_dropped_once_the_patient_is_archived(db, missing_walk):
    _reach_review(missing_walk)
    assert missing_walk()[1]["frontier_review"] == [1]
    with db.db:
        db.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    seen, result = missing_walk()
    assert not seen and "frontier_review" not in result
    assert health_report.collection(result)["collection"] == "ok"
    assert db.artifacts(frontier_retry.KIND)[-1]["content"] == "{}"


def test_review_hold_survives_a_walk_without_a_usable_listing(db, missing_walk):
    # An unusable listing (as after an outage) leaves a room already set aside where it is.
    _reach_review(missing_walk)
    seen, result = missing_walk(empty=True)
    assert seen == ["probe", "backfill"]
    assert health_report.collection(result)["frontier_review"] == [1]
    seen, result = missing_walk()
    assert not seen and result["frontier_review"] == [1]
    assert health_report.collection(result)["collection"] == "ok"


@pytest.mark.parametrize("listed", [True, False])
def test_return_during_outage_catchup_clears_only_the_returning_rooms_hold(db, missing_walk, listed):
    _reach_review(missing_walk)
    # The catch-up uses a real listing but does not count paired failures.
    snapshot = mcs_contract.UnreadSnapshot(1800200000, [], [SimpleNamespace(project_id=1 if listed else 2)])
    caught_up = {"incomplete": []}
    assert frontier_retry.for_snapshot(db, snapshot, enabled=False, result=caught_up) is None
    assert health_report.collection(caught_up)["frontier_review"] == ([] if listed else [1])
    seen, result = missing_walk(advance=200000, probe=None, history=None)
    assert seen == (["probe", "backfill"] if listed else [])
    assert result.get("frontier_review", []) == ([] if listed else [1])


def test_no_paired_walk_drops_archived_review_room(db, missing_walk):
    _reach_review(missing_walk)
    with db.db:
        db.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    result = {"incomplete": []}
    assert frontier_retry.for_snapshot(db, mcs_contract.UnreadSnapshot(1800200000, [], []),
                                       enabled=False, result=result) is None
    assert health_report.collection(result)["frontier_review"] == []
    assert db.artifacts(frontier_retry.KIND)[0]["content"] == "{}"


def _rechecking_tick(missing_walk):
    for _ in range(frontier_retry.STRIKES):
        missing_walk()
    seen, result = missing_walk(advance=frontier_retry.WAIT_S - 1)
    assert not seen and result["incomplete"] == [1] and not result["errors"]
    return result


def test_only_a_pending_recheck_marks_collection_detail(missing_walk, monkeypatch):
    monkeypatch.setattr(health_report, "prev_health", lambda: {
        "collection": "incomplete", "incomplete_projects": [1], "unread_at": 1000})
    result = _rechecking_tick(missing_walk)
    assert result["frontier_rechecking"] == [1]
    verdict = health_report.collection(result)
    assert verdict["collection"] == "incomplete"
    assert verdict["collection_detail"] == "missing_rooms_rechecking"
    # read again after the wait: nothing is incomplete, so there is nothing to explain
    seen, later = missing_walk(advance=1, probe=None, history=None)
    assert seen == ["probe", "backfill"] and health_report.collection(later)["collection_detail"] is None


@pytest.mark.parametrize("status, update", [
    ("partial", {"collection_skipped": "account_mismatch", "errors": ["account_mismatch"]}),
    ("failed", {}),
    ("session_expired", {}),
    ("ok", {"jobs_only": True}),
    ("ok", {"deferred_stages": ["fetch"]}),
    ("ok", {"outage_since": 1799990000}),
    ("ok", {"errors": ["backfill 3: http_500"]}),
    ("ok", {"errors": ["import 4: http_500"]}),
    ("ok", {"coverage_stalled": [{"pid": 3, "lag_s": 90000, "reason": "failed"}]}),
    ("ok", {"incomplete": [1, 3]}),
])
def test_carried_or_other_gaps_never_mark_collection_detail(missing_walk, monkeypatch, status, update):
    monkeypatch.setattr(health_report, "prev_health", lambda: {
        "collection": "incomplete", "incomplete_projects": [1], "unread_at": 1000})
    result = {**_rechecking_tick(missing_walk), **update}
    assert health_report.collection(result, status)["collection_detail"] is None


def test_unstored_intake_clears_collection_detail(db, missing_walk, monkeypatch):
    monkeypatch.setattr(health_report, "prev_health", lambda: {})
    result = _rechecking_tick(missing_walk)
    coll = health_report.collection(result)
    assert coll["collection_detail"] == "missing_rooms_rechecking"
    monkeypatch.setattr(health_report.semantic_intake_unstored, "unstored_epoch", lambda _db: 1)
    health_report._intake_section(db.db, result, coll, "synthetic", lambda: 5.0)
    assert coll["collection"] == "incomplete" and coll["collection_detail"] is None


def test_a_review_hold_is_auto_archived_after_the_grace_and_leaves_the_review_list(db, missing_walk):
    for _ in range(frontier_retry.STRIKES):
        missing_walk()
    for _ in range(frontier_retry.STRIKES, frontier_retry.REVIEW_STRIKES):
        missing_walk(advance=frontier_retry.WAIT_S, self_posts=False)
    assert not db.is_archived(1)
    # inside the grace the hold only persists
    seen, result = missing_walk(advance=frontier_retry.ARCHIVE_GRACE_S - 1, self_posts=False)
    assert not db.is_archived(1) and "frontier_auto_archived" not in result
    seen, result = missing_walk(advance=frontier_retry.WAIT_S, self_posts=False)
    assert db.is_archived(1) and result["frontier_auto_archived"] == [1]
    # the record is dropped: the next tick reports neither the hold nor the archive again
    seen, result = missing_walk(advance=frontier_retry.WAIT_S, self_posts=False)
    assert "frontier_review" not in result and "frontier_auto_archived" not in result
    assert frontier_retry.held_rooms(db) == set()
    # the archived room's jobs are no longer re-walked; archival is idempotent
    assert db.job_state("history_head", 1) in ("pending", "done", "failed")


def test_a_room_listed_again_before_the_grace_is_never_archived(db, missing_walk):
    for _ in range(frontier_retry.STRIKES):
        missing_walk()
    for _ in range(frontier_retry.STRIKES, frontier_retry.REVIEW_STRIKES):
        missing_walk(advance=frontier_retry.WAIT_S, self_posts=False)
    missing_walk(listed=True, probe=None, history=None, advance=frontier_retry.WAIT_S)
    for _ in range(3):
        missing_walk(advance=frontier_retry.ARCHIVE_GRACE_S, self_posts=False)
    assert not db.is_archived(1)


def _archive_events(db):
    rows = db.db.execute(
        "SELECT project_id,content FROM artifacts WHERE kind=? ORDER BY artifact_id",
        (frontier_retry.ARCHIVE_KIND,)).fetchall()
    return [(row["project_id"], json.loads(row["content"])) for row in rows]


def test_a_withdrawn_rooms_review_hold_records_the_forbidden_kind(db, missing_walk):
    """The paired 403 stays on the record, so the board can tell a removal apart from a deletion."""
    _reach_review(missing_walk, probe="forbidden", history="forbidden")
    seen, result = missing_walk(advance=frontier_retry.WAIT_S, probe="forbidden", history="forbidden")
    assert result["frontier_review"] == [1]
    assert result["frontier_review_reasons"] == {1: "forbidden"}
    verdict = health_report.collection(result)
    assert verdict["frontier_review_reasons"] == {1: "forbidden"}
    # the persisted entry carries the kind as its third element
    row = db.db.execute(
        "SELECT content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
        (frontier_retry.KIND,)).fetchone()
    assert json.loads(row["content"])["1"][2] == "forbidden"


def test_a_deleted_rooms_review_hold_records_the_http_error_kind(db, missing_walk):
    _reach_review(missing_walk)
    seen, result = missing_walk(advance=frontier_retry.WAIT_S)
    assert result["frontier_review"] == [1]
    assert result["frontier_review_reasons"] == {1: "http_error"}


def test_the_archive_event_records_the_paired_failure_kind(db, missing_walk):
    """Each auto-archive leaves one artifact with the room, the tick time and the 403/404 evidence."""
    _reach_review(missing_walk, probe="forbidden", history="forbidden")
    assert _archive_events(db) == []
    missing_walk(advance=frontier_retry.ARCHIVE_GRACE_S, self_posts=False,
                 probe="forbidden", history="forbidden")
    assert db.is_archived(1)
    events = _archive_events(db)
    assert len(events) == 1
    pid, event = events[0]
    assert pid == 1 and event["project_id"] == 1
    assert event["reason"] == "forbidden" and event["at"] > 1800000000
    # a second archive cycle of the same room is a second event, announced separately
    job_ops.seed_discovery(db)
    adapter = SimpleNamespace(list_projects=lambda: [_unread_patient(1)])
    job_ops.run_discovery(adapter, db, {"errors": []}, time.monotonic() + 600)
    assert not db.is_archived(1) and _archive_events(db) == events
    _reach_review(missing_walk)
    missing_walk(advance=frontier_retry.ARCHIVE_GRACE_S, self_posts=False)
    again = _archive_events(db)
    assert db.is_archived(1) and len(again) == 2 and again[0] == events[0]
    assert again[1][0] == 1 and again[1][1]["reason"] == "http_error" and again[1][1]["at"] > event["at"]


def test_the_tick_that_archives_drops_the_room_from_the_review_report(db, missing_walk):
    _reach_review(missing_walk)
    seen, result = missing_walk(advance=frontier_retry.ARCHIVE_GRACE_S, self_posts=False)
    assert result["frontier_auto_archived"] == [1]
    # finish() ran before the archive: the report must not keep warning about the room
    assert result.get("frontier_review", []) == []
    assert result.get("frontier_review_reasons", {}) == {}
    verdict = health_report.collection(result)
    assert verdict["frontier_review"] == [] and verdict["frontier_review_reasons"] == {}


def test_a_record_without_a_kind_stays_valid_and_archives_without_a_reason(db, missing_walk):
    """Records written before the kind was kept (count and date only) still reach the archive."""
    _reach_review(missing_walk)
    row = db.db.execute(
        "SELECT artifact_id,content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
        (frontier_retry.KIND,)).fetchone()
    entries = json.loads(row["content"])
    entries["1"] = entries["1"][:2]     # the pre-kind shape
    with db.db:
        db.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?",
                      (json.dumps(entries), row["artifact_id"]))
    seen, result = missing_walk(advance=frontier_retry.WAIT_S, self_posts=False)
    assert result["frontier_review"] == [1] and "frontier_review_reasons" not in result
    seen, result = missing_walk(advance=frontier_retry.ARCHIVE_GRACE_S, self_posts=False)
    assert result["frontier_auto_archived"] == [1]
    events = _archive_events(db)
    assert len(events) == 1 and events[0][1]["reason"] is None


def test_invalid_kinds_neither_archive_rooms_nor_hide_other_review_holds(db):
    count = frontier_retry.REVIEW_STRIKES
    now = 1_800_000_000
    expired = now - frontier_retry.ARCHIVE_GRACE_S
    db.artifact_add(frontier_retry.KIND, json.dumps({
        "1": [count, expired, "forbidden"],
        "2": [count, expired, ["forbidden"]],
        "3": [count, now, None],
        "4": [count, expired, {"kind": "http_error"}],
        "5": [count, now],
        "6": [count, expired, "unknown"],
        "7": [count, expired, "http_error"],
    }))

    assert frontier_retry.held_rooms(db) == {1, 3, 5, 7}
    assert frontier_retry.archive_expired(db, now) == [1, 7]
    assert [pid for pid in range(1, 8) if db.is_archived(pid)] == [1, 7]
    assert [(pid, event["reason"]) for pid, event in _archive_events(db)] == [(1, "forbidden"), (7, "http_error")]

    # Rebuilding the holds drops the invalid counts and preserves missing or null kinds.
    result = {}
    frontier_retry.for_snapshot(db, mcs_contract.UnreadSnapshot(now, [], []), enabled=False, result=result)
    assert result["frontier_review"] == [3, 5] and "frontier_review_reasons" not in result
    assert json.loads(db.artifacts(frontier_retry.KIND)[0]["content"]) == {
        "3": [count, now, None], "5": [count, now, None]}


_DUE = 1_800_000_000
_HOLDS = {str(pid): [frontier_retry.REVIEW_STRIKES, _DUE - frontier_retry.ARCHIVE_GRACE_S, reason]
          for pid, reason in ((1, "forbidden"), (2, "http_error"), (3, None))}


def _due_rooms(db):
    db.job_add("semantic_sched", 0, payload={"source_epoch": 0})
    db.artifact_add(frontier_retry.KIND, json.dumps(_HOLDS, separators=(",", ":")))
    snapshot = mcs_contract.UnreadSnapshot(_DUE, [], [_unread_patient(7)])
    result = {"errors": [], "incomplete": []}
    frontier_retry.for_snapshot(db, snapshot).finish(result)
    return result


def _check_committed(tmp_path, order):
    """Read from another connection so uncommitted state cannot satisfy the assertions."""
    with closing(LedgerReader(str(tmp_path / "ledger.db"))) as reader:
        assert [pid for pid in (1, 2, 3) if reader.is_archived(pid)] == sorted(order)
        assert [pid for pid in (1, 2, 3) if reader.job_state("history_head", pid) == "pending"] == sorted(order)
        payload = reader.job_payload("semantic_sched", 0)
        assert payload is not None and payload["source_epoch"] == len(order)
        assert [(pid, event["reason"]) for pid, event in _archive_events(reader)] == [
            (pid, _HOLDS[str(pid)][2]) for pid in order]
        assert json.loads(reader.artifacts(frontier_retry.KIND)[-1]["content"]) == {
            key: entry for key, entry in _HOLDS.items() if int(key) not in order}


@pytest.mark.parametrize("failure", ["reservation", "event"])
def test_archive_room_failure_preserves_its_hold_and_commits_both_neighbors(db, tmp_path, failure):
    result = _due_rooms(db)
    if failure == "reservation":
        # An SQLite operation can fail for just one room and leave the transaction usable.
        db.db.execute("""CREATE TEMP TRIGGER fault AFTER INSERT ON fetch_jobs
            WHEN NEW.kind='history_head' AND NEW.project_id=2 BEGIN SELECT abs(-9223372036854775808); END""")
        assert frontier_retry.archive_expired(db, _DUE, result) == [1, 3]
        assert result["errors"] == ["archive 2: OperationalError"]
    else:
        db.db.execute(f"""CREATE TEMP TRIGGER fault AFTER INSERT ON artifacts
            WHEN NEW.kind='{frontier_retry.ARCHIVE_KIND}' AND NEW.project_id=2
            BEGIN SELECT RAISE(FAIL, 'event failed'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="event failed") as raised:
            run_check._run_stage(result, "fetch", time.monotonic() + 60,
                                 frontier_retry.archive_expired, db, _DUE, result)
        assert getattr(raised.value, "_mcs_stage", None) == "fetch"
    assert result["frontier_auto_archived"] == [1, 3]
    assert result["frontier_review"] == [2] and result["frontier_review_reasons"] == {2: "http_error"}
    _check_committed(tmp_path, [1, 3])
    db.db.execute("DROP TRIGGER fault")
    assert frontier_retry.archive_expired(db, _DUE + 1) == [2]
    assert frontier_retry.archive_expired(db, _DUE + 1) == []
    _check_committed(tmp_path, [1, 3, 2])


@pytest.mark.parametrize("failure", ["hold", "rollback", "commit"])
def test_archive_shared_failure_publishes_nothing_and_all_rooms_can_retry(db, tmp_path, failure):
    result = _due_rooms(db)
    if failure == "hold":
        db.db.execute(f"""CREATE TEMP TRIGGER fault BEFORE UPDATE OF content ON artifacts
            WHEN OLD.kind='{frontier_retry.KIND}' BEGIN SELECT RAISE(IGNORE); END""")
    elif failure == "rollback":
        db.db.execute(f"""CREATE TEMP TRIGGER fault BEFORE INSERT ON artifacts
            WHEN NEW.kind='{frontier_retry.ARCHIVE_KIND}' AND NEW.project_id=2
            BEGIN SELECT RAISE(ROLLBACK, 'transaction lost'); END""")
    else:
        db.db.set_authorizer(lambda op, command, *_: sqlite3.SQLITE_DENY
                             if op == sqlite3.SQLITE_TRANSACTION and command == "COMMIT" else sqlite3.SQLITE_OK)
    try:
        with pytest.raises(RuntimeError if failure == "hold" else sqlite3.DatabaseError):
            frontier_retry.archive_expired(db, _DUE, result)
    finally:
        db.db.set_authorizer(None)
        db.db.execute("DROP TRIGGER IF EXISTS fault")
    assert not db.db.in_transaction and "frontier_auto_archived" not in result
    assert result["frontier_review"] == [1, 2, 3]
    assert result["frontier_review_reasons"] == {1: "forbidden", 2: "http_error"}
    _check_committed(tmp_path, [])
    assert frontier_retry.archive_expired(db, _DUE + 1) == [1, 2, 3]
    _check_committed(tmp_path, [1, 2, 3])


def test_archive_does_not_commit_or_roll_back_the_callers_transaction(db):
    result = _due_rooms(db)
    before = db.coverage_ts(7)
    db.db.execute("UPDATE patients SET coverage_ts=123 WHERE project_id=7")
    assert frontier_retry.archive_expired(db, _DUE - 1) == []
    with pytest.raises(RuntimeError, match="transaction_open"):
        frontier_retry.archive_expired(db, _DUE, result)
    assert db.db.in_transaction and db.coverage_ts(7) == 123
    db.db.rollback()
    assert db.coverage_ts(7) == before and not _archive_events(db)


def test_archive_clears_stale_holds_but_only_reports_real_transitions(db):
    assert db.archive_project(1)
    db.job_add("semantic_sched", 0, payload={"source_epoch": 0})
    db.artifact_add(frontier_retry.KIND, json.dumps({**_HOLDS, "99": _HOLDS["1"]}))
    result = {"errors": [], "frontier_review": [1, 2, 3, 99],
              "frontier_review_reasons": {1: "forbidden", 2: "http_error", 99: "forbidden"}}
    assert frontier_retry.archive_expired(db, _DUE, result) == [2, 3]
    assert result["frontier_auto_archived"] == [2, 3] and result["frontier_review"] == []
    assert result["frontier_review_reasons"] == {} and not frontier_retry.held_rooms(db)
    assert [pid for pid, _ in _archive_events(db)] == [2, 3]
    assert db.job_payload("semantic_sched", 0)["source_epoch"] == 2


@pytest.mark.parametrize("change", ["content", "id", "missing"])
def test_archive_rechecks_the_latest_hold_under_the_writer_lock(db, tmp_path, change):
    result = _due_rooms(db)
    with closing(sqlite3.connect(tmp_path / "ledger.db", timeout=0)) as other:
        def concurrent_change(sql):
            if sql.startswith("BEGIN"):
                with other:
                    if change == "content":
                        other.execute("UPDATE artifacts SET content=? WHERE kind=?",
                                      (json.dumps({"2": _HOLDS["2"]}), frontier_retry.KIND))
                    elif change == "id":
                        other.execute("INSERT INTO artifacts(kind,content) SELECT kind,content FROM artifacts "
                                      "WHERE kind=?", (frontier_retry.KIND,))
                    else:
                        other.execute("DELETE FROM artifacts WHERE kind=?", (frontier_retry.KIND,))

        db.db.set_trace_callback(concurrent_change)
        try:
            with pytest.raises(RuntimeError, match="frontier_retry_changed"):
                frontier_retry.archive_expired(db, _DUE, result)
        finally:
            db.db.set_trace_callback(None)
    review = {"content": [2], "id": [1, 2, 3], "missing": []}[change]
    assert sorted(frontier_retry.held_rooms(db)) == result["frontier_review"] == review
    assert result["frontier_review_reasons"] == {pid: _HOLDS[str(pid)][2] for pid in review if pid != 3}
    assert "frontier_auto_archived" not in result and not _archive_events(db)
    assert not any(db.is_archived(pid) for pid in (1, 2, 3))
