"""Synthetic multi-tick fairness for the rollup dirty scan."""

import json
import sqlite3
from datetime import datetime
from types import SimpleNamespace

import inference_version
import pytest
import rollup
import rollup_builder
import rollup_coverage
import rollup_scan
import rollup_source_pages
from common_testkit import ledger_fixture
from mcs_queries import JST


ledger = ledger_fixture(name="ledger", patients=(1, 2, 3, 4))


@pytest.fixture
def scan_clock(monkeypatch):
    clock = SimpleNamespace(mono=0.0, calls=[], slow=True)
    fake_time = SimpleNamespace(**vars(rollup_source_pages.time))
    fake_time.monotonic = lambda: clock.mono
    monkeypatch.setattr(rollup_source_pages, "time", fake_time)

    def dirty(_db, project_id, _now, *, deadline=None, **_shared):
        clock.calls.append(project_id)
        clock.mono += 2.0 if clock.slow and project_id == 1 else 0.1
        return True

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", dirty)
    monkeypatch.setattr(rollup_scan, "_expired_rollup_projects", lambda *args: set())
    return clock


def _stored_cursors(ledger):
    rows = ledger.db.execute(
        "SELECT content FROM artifacts WHERE kind='patient_walk_cursor_v1' "
        "AND json_valid(content) AND json_valid(meta) AND json_extract(meta,'$.stage')='rollup' "
        "ORDER BY artifact_id DESC").fetchall()
    return [json.loads(row[0]) for row in rows]


def _cursor(ledger):
    return [cursor["next"] for cursor in _stored_cursors(ledger)]


def test_scan_rotation_wraps_and_full_pass_advances_the_next_start(ledger, scan_clock):
    scan_clock.slow = False
    scan = rollup_scan.scan_dirty_projects(ledger, start_id=3)
    assert scan_clock.calls == [3, 4, 1, 2]
    assert set(scan.dirty) == {1, 2, 3, 4}
    assert not scan.incomplete and scan.unknown == ()
    assert scan.next_project_id == 4
    assert not ledger.db.in_transaction
    assert _cursor(ledger) == []  # Read-only scanning does not persist a cursor.


def test_timeout_holds_attempted_patient_and_continues_after_it(ledger, scan_clock):
    scan = rollup_scan.scan_dirty_projects(ledger, start_id=1, deadline=1.0)
    assert scan_clock.calls == [1]
    assert scan.incomplete
    assert set(scan.unknown) == {1, 2, 3, 4}
    assert scan.dirty == ()
    assert dict(scan.unknown_reasons)["deadline"] == 4
    assert scan.next_project_id == 2
    assert not ledger.db.in_transaction


def test_scheduled_scan_finds_jst_expiries_before_slow_source_check(ledger, monkeypatch):
    midnight = datetime(2026, 12, 1, tzinfo=JST).timestamp()
    for pid, expiry in ((1, midnight + 3600), (2, midnight), (4, midnight)):
        ledger.artifact_add(rollup_builder.KIND, "{}", project_id=pid, meta={
            inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
            "valid_until": expiry,
        })
    clock, calls = [0], []
    monkeypatch.setattr(rollup_source_pages.time, "monotonic", lambda: clock[0])

    def slow(_db, pid, _now, *, deadline, **_shared):
        calls.append(pid)
        clock[0] = deadline
        return False

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", slow)
    scan = rollup_scan.scan_fair_dirty_projects(ledger, now=midnight, deadline=1)
    assert calls == [1]
    assert scan.dirty == (2, 3, 4)  # Includes a patient with no rollup yet.
    assert scan.unknown_deadline == (1,) and scan.next_project_id == 2
    assert not ledger.db.in_transaction


def test_scheduled_scan_does_not_confirm_removed_expiry_candidate(ledger, monkeypatch):
    ledger.artifact_add(rollup_builder.KIND, "{}", project_id=1, meta={
        inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
        "valid_until": 20,
    })
    clock = [0]
    monkeypatch.setattr(rollup_source_pages.time, "monotonic", lambda: clock[0])
    path = ledger.db.execute("PRAGMA database_list").fetchone()[2]

    def remove_then_stop(_db, _pid, _now, *, deadline, **_shared):
        with sqlite3.connect(path) as writer:
            writer.execute("DELETE FROM patients WHERE project_id=4")
        clock[0] = deadline
        return False

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", remove_then_stop)
    scan = rollup_scan.scan_fair_dirty_projects(ledger, now=10, deadline=1)
    assert scan.dirty == (2, 3)
    assert scan.unknown == (1, 4)
    assert dict(scan.unknown_reasons) == {"deadline": 1, "patient_removed": 1}


def test_slow_scan_and_rebuild_do_not_pin_first_expiry_candidate(ledger, monkeypatch):
    ledger.artifact_add(rollup_builder.KIND, "{}", project_id=1, meta={
        inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
        "valid_until": 20,
    })
    clock, attempted = [0], []
    monkeypatch.setattr(rollup_source_pages.time, "monotonic", lambda: clock[0])

    def slow_scan(_db, pid, _now, *, deadline, **_shared):
        assert pid == 1
        clock[0] = deadline
        return False

    def rebuild(_ledger, pid, *, cfg, deadline):
        attempted.append(pid)
        if pid in (2, 3):
            clock[0] = deadline
            raise rollup_source_pages.RollupDeadlineExceeded()
        clock[0] = deadline  # Fits, but leaves no time to start another rebuild.

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", slow_scan)
    monkeypatch.setattr(rollup, "rebuild", rebuild)
    rebuilt = 0
    for _ in range(4):
        clock[0] = 0
        scan = rollup_scan.scan_fair_dirty_projects(ledger, now=10, deadline=1, commit_deadline=2)
        rebuilt += rollup.rebuild_many(ledger, scan.dirty, deadline=2)
    assert attempted == [2, 3, 4, 2] and rebuilt == 1


def test_two_slow_detail_checks_cannot_pin_expiry_rebuild_order(ledger, monkeypatch):
    for pid in (1, 2, 3, 4):
        ledger.artifact_add(rollup_builder.KIND, "{}", project_id=pid, meta={
            inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
            "valid_until": 10 if pid in (1, 2) else 20,
        })
    clock, attempted, completed = [0], [], []
    monkeypatch.setattr(rollup_source_pages.time, "monotonic", lambda: clock[0])

    def slow_scan(_db, pid, _now, *, deadline, **_shared):
        assert pid in (3, 4)
        clock[0] = deadline
        return False

    def rebuild(_ledger, pid, *, cfg, deadline):
        attempted.append(pid)
        clock[0] = deadline
        if pid == 1:
            raise rollup_source_pages.RollupDeadlineExceeded()
        completed.append(pid)

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", slow_scan)
    monkeypatch.setattr(rollup, "rebuild", rebuild)
    scan_starts = []
    for _ in range(4):
        clock[0] = 0
        scan = rollup_scan.scan_fair_dirty_projects(ledger, now=10, deadline=1, commit_deadline=2)
        assert set(scan.dirty) == {1, 2}
        assert scan.unknown_deadline and set(scan.unknown_deadline) == {3, 4}
        scan_starts.append(scan.next_project_id)
        rollup.rebuild_many(ledger, scan.dirty, deadline=2)
    assert scan_starts == [4, 1, 4, 1]
    assert attempted == [1, 2, 1, 2] and completed == [2, 2]


def test_intermittent_detail_candidate_keeps_its_place_until_reconfirmed(ledger, monkeypatch):
    with ledger.db:
        ledger.db.execute("DELETE FROM patients WHERE project_id=4")
    for pid in (1, 2, 3):
        ledger.artifact_add(rollup_builder.KIND, "{}", project_id=pid, meta={
            inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
            "valid_until": 10 if pid in (1, 3) else 20,
        })
    clock, attempts, completed = [0], [], []
    monkeypatch.setattr(rollup_source_pages.time, "monotonic", lambda: clock[0])

    def check(_db, pid, _now, *, deadline, **_shared):
        assert pid == 2
        if tick % 2:
            clock[0] = deadline
        return True

    def rebuild(_ledger, pid, *, cfg, deadline):
        attempts.append(pid)
        clock[0] = deadline
        if pid != 2:
            raise rollup_source_pages.RollupDeadlineExceeded()
        completed.append(tick)

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", check)
    monkeypatch.setattr(rollup, "rebuild", rebuild)
    for tick in range(8):
        clock[0] = 0
        scan = rollup_scan.scan_fair_dirty_projects(ledger, now=10, deadline=1, commit_deadline=2)
        if tick % 2:
            assert scan.unknown == (2,) and 2 not in scan.dirty
            if tick in (1, 5):
                assert _stored_cursors(ledger)[0]["rebuild_waiting"][0] == 2
        else:
            assert set(scan.dirty) == {1, 2, 3}
        rollup.rebuild_many(ledger, scan.dirty, deadline=2)
    assert {1, 3} <= set(attempts)
    assert completed == [2, 6]


@pytest.mark.parametrize("rebuild_after", [None, 3])
def test_legacy_cursor_retains_first_order_and_candidates(ledger, scan_clock, rebuild_after):
    legacy = {"next": 3, "stalled": [[1, 2]]}
    first_id, waiting_id = (4, 3) if rebuild_after is not None else (3, 4)
    if rebuild_after is not None:
        legacy["rebuild_after"] = rebuild_after
    ledger.artifact_add("patient_walk_cursor_v1", json.dumps(legacy), meta={"stage": "rollup"})
    first = rollup_scan.scan_fair_dirty_projects(ledger, deadline=1, commit_deadline=5)
    assert scan_clock.calls == [3, 4, 1]
    assert first.dirty == (first_id, waiting_id)
    assert first.unknown_deadline == (1, 2)
    assert _stored_cursors(ledger) == [{"next": 2, "stalled": [[1, 3]], "rebuild_waiting": [waiting_id]}]

    scan_clock.mono = 0
    scan_clock.slow = False
    scan_clock.calls.clear()
    second = rollup_scan.scan_fair_dirty_projects(ledger, deadline=1, commit_deadline=5)
    assert scan_clock.calls == [2, 3, 4, 1]
    assert second.dirty == (waiting_id, 2, first_id, 1)
    assert second.unknown == ()
    assert _stored_cursors(ledger) == [{"next": 3, "stalled": [], "rebuild_waiting": [2, first_id, 1]}]


def test_waiting_order_drops_clean_and_removed_patients(ledger, monkeypatch):
    with ledger.db:
        ledger.db.execute("DELETE FROM patients WHERE project_id=4")
    ledger.artifact_add("patient_walk_cursor_v1", '{"next":1,"rebuild_waiting":[2,3,4]}',
                        meta={"stage": "rollup"})
    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", lambda db, pid, now, **_shared: pid == 3)
    scan = rollup_scan.scan_fair_dirty_projects(ledger, now=10)
    assert scan.dirty == (3,) and scan.unknown == ()
    assert _stored_cursors(ledger) == [{"next": 2, "stalled": [], "rebuild_waiting": []}]


def test_partial_expiry_pass_can_rotate_rebuilds_without_advancing_detail_cursor(ledger, monkeypatch):
    clock = [0]
    monkeypatch.setattr(rollup_source_pages.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(rollup_scan, "_EXPIRY_BATCH", 2)

    def expiries(_db, ids, _now):
        if 3 in ids:
            clock[0] = 1
        return set(ids)

    monkeypatch.setattr(rollup_scan, "_expired_rollup_projects", expiries)
    for order in ((1, 2), (2, 1)):
        clock[0] = 0
        scan = rollup_scan.scan_fair_dirty_projects(ledger, now=10, deadline=1, commit_deadline=2)
        assert scan.dirty == order
        assert scan.next_project_id is None and scan.unknown_deadline == (3, 4)
        assert _stored_cursors(ledger) == [{"next": None, "stalled": [], "rebuild_waiting": [order[1]]}]


@pytest.mark.parametrize(("patient_count", "slow_pid", "previously_stalled"), [
    (3, 2, False),
    (4, 3, True),
])
def test_expiry_at_front_does_not_rewind_cursor_after_timeout(
        ledger, monkeypatch, patient_count, slow_pid, previously_stalled):
    with ledger.db:
        ledger.db.execute("DELETE FROM patients WHERE project_id>?", (patient_count,))
    for pid in range(1, patient_count + 1):
        ledger.artifact_add(rollup_builder.KIND, "{}", project_id=pid, meta={
            inference_version.VERSION_KEY: inference_version.CURRENT_VERSION,
            "valid_until": 10 if pid == 1 else 20,
        })
    if previously_stalled:
        ledger.artifact_add("patient_walk_cursor_v1", json.dumps({
            "next": 1, "stalled": [[slow_pid, 1]],
        }), meta={"stage": "rollup"})
    clock, calls = [0], []
    monkeypatch.setattr(rollup_source_pages.time, "monotonic", lambda: clock[0])
    following = slow_pid + 1

    def scan_patient(_db, pid, _now, *, deadline, **_shared):
        calls.append(pid)
        if pid == slow_pid:
            clock[0] = deadline
        return pid == following

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", scan_patient)
    first = rollup_scan.scan_fair_dirty_projects(ledger, now=10, deadline=1, commit_deadline=2)
    assert calls == list(range(2, slow_pid + 1))
    assert first.dirty == (1,) and first.interrupted == slow_pid
    assert first.next_project_id == following and _cursor(ledger) == [following]

    clock[0] = 0
    calls.clear()
    second = rollup_scan.scan_fair_dirty_projects(ledger, now=10, deadline=1, commit_deadline=2)
    assert calls[0] == following
    assert second.dirty == (following, 1)


def test_persisted_cursor_lets_later_patients_progress_and_revisits_timeout(ledger, scan_clock):
    first = rollup_scan.scan_fair_dirty_projects(ledger, deadline=1.0, commit_deadline=10.0)
    assert scan_clock.calls == [1]
    assert first.incomplete and 1 in first.unknown
    assert first.dirty == () and first.next_project_id == 2
    assert _cursor(ledger) == [2]
    assert not ledger.db.in_transaction

    # A fresh tick starts at the stored position. The slow first patient is
    # revisited only after the affordable siblings have each been checked.
    scan_clock.mono = 0.0
    scan_clock.calls.clear()
    second = rollup_scan.scan_fair_dirty_projects(ledger, deadline=1.0, commit_deadline=10.0)
    assert scan_clock.calls == [2, 3, 4, 1]
    assert set(second.dirty) == {2, 3, 4}
    assert second.incomplete and second.unknown == (1,)
    assert second.next_project_id == 2 and _cursor(ledger) == [2]
    assert not ledger.db.in_transaction

    # If the formerly slow input becomes affordable, it is not forgotten.
    scan_clock.slow = False
    scan_clock.mono = 0.0
    scan_clock.calls.clear()
    third = rollup_scan.scan_fair_dirty_projects(ledger, deadline=1.0, commit_deadline=10.0)
    assert scan_clock.calls == [2, 3, 4, 1]
    assert set(third.dirty) == {1, 2, 3, 4}
    assert not third.incomplete and third.unknown == ()
    assert third.next_project_id == 3 and _cursor(ledger) == [3]

    scan_clock.mono = 0.0
    scan_clock.calls.clear()
    fourth = rollup_scan.scan_fair_dirty_projects(ledger, deadline=1.0, commit_deadline=10.0)
    assert scan_clock.calls == [3, 4, 1, 2]
    assert set(fourth.dirty) == {1, 2, 3, 4}
    assert not fourth.incomplete and fourth.next_project_id == 4
    assert _cursor(ledger) == [4]
    assert not ledger.db.in_transaction
    assert not ledger.artifacts(rollup_builder.KIND)  # A scan is not a completed rebuild.


def test_cursor_commit_deadline_retains_scan_without_persisting(ledger, scan_clock):
    scan_clock.slow = False
    # The scan finishes while the cursor write's independent budget expires.
    scan = rollup_scan.scan_fair_dirty_projects(ledger, deadline=5.0, commit_deadline=0.3)
    assert scan_clock.calls == [1, 2, 3, 4]
    assert set(scan.dirty) == {1, 2, 3, 4}
    assert not scan.incomplete and scan.unknown == ()
    assert scan.next_project_id == 2
    assert _cursor(ledger) == []
    assert not ledger.db.in_transaction


@pytest.mark.parametrize("existing", [False, True])
def test_cursor_writer_contention_retains_scan_and_restores_timeout(ledger, scan_clock, existing):
    scan_clock.slow = False
    if existing:
        ledger.artifact_add("patient_walk_cursor_v1", '{"next":2}', meta={"stage": "rollup"})
    before = _cursor(ledger)
    ledger.db.execute("PRAGMA busy_timeout=517")
    path = ledger.db.execute("PRAGMA database_list").fetchone()[2]
    writer = sqlite3.connect(path)
    try:
        writer.execute("BEGIN IMMEDIATE")
        scan = rollup_scan.scan_fair_dirty_projects(ledger, deadline=5.0, commit_deadline=0.41)
        assert set(scan.dirty) == {1, 2, 3, 4}
        assert not scan.incomplete and scan.unknown == ()
        assert _cursor(ledger) == before
        assert not ledger.db.in_transaction
        assert ledger.db.execute("PRAGMA busy_timeout").fetchone()[0] == 517
    finally:
        writer.rollback()
        writer.close()


@pytest.mark.parametrize(("code", "message", "retryable"), [
    (6, "synthetic locked", True),
    (517, "synthetic busy snapshot", True),
    (262, "synthetic locked shared cache", True),
    (None, "database is locked", True),
    (None, "database table is locked", True),
    (None, "synthetic cursor SQL failure", False),
    (1, "database is locked", False),
    (10, "synthetic cursor I/O failure", False),
])
def test_cursor_only_tolerates_classified_contention(ledger, scan_clock, monkeypatch,
                                                    code, message, retryable):
    scan_clock.slow = False
    ledger.db.execute("PRAGMA busy_timeout=517")
    error = sqlite3.OperationalError(message)
    if code is not None:
        error.sqlite_errorcode = code

    def failed_write(*args, **kwargs):
        raise error

    monkeypatch.setattr(ledger, "artifact_add_tx", failed_write)
    if retryable:
        scan = rollup_scan.scan_fair_dirty_projects(ledger, deadline=5.0, commit_deadline=0.41)
        assert set(scan.dirty) == {1, 2, 3, 4}
    else:
        with pytest.raises(sqlite3.OperationalError) as caught:
            rollup_scan.scan_fair_dirty_projects(ledger, deadline=5.0, commit_deadline=0.41)
        assert caught.value is error
    assert _cursor(ledger) == []
    assert not ledger.db.in_transaction
    assert ledger.db.execute("PRAGMA busy_timeout").fetchone()[0] == 517


def test_cursor_insert_is_rolled_back_if_deadline_expires_after_write(ledger, scan_clock, monkeypatch):
    scan_clock.slow = False
    original_add = ledger.artifact_add_tx
    inserted = []

    def add_then_expire(kind, *args, **kwargs):
        artifact_id = original_add(kind, *args, **kwargs)
        if kind == "patient_walk_cursor_v1":
            assert ledger.db.in_transaction
            assert ledger.db.execute("SELECT 1 FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
            inserted.append(artifact_id)
            scan_clock.mono = 11.0
        return artifact_id

    monkeypatch.setattr(ledger, "artifact_add_tx", add_then_expire)
    scan = rollup_scan.scan_fair_dirty_projects(ledger, deadline=5.0, commit_deadline=10.0)
    assert inserted
    assert set(scan.dirty) == {1, 2, 3, 4}
    assert not scan.incomplete and scan.next_project_id == 2
    assert not ledger.db.execute("SELECT 1 FROM artifacts WHERE artifact_id=?", (inserted[0],)).fetchone()
    assert _cursor(ledger) == []
    assert not ledger.db.in_transaction


def test_cursor_refuses_caller_owned_transaction_without_touching_it(ledger, scan_clock):
    ledger.db.execute("BEGIN IMMEDIATE")
    ledger.db.execute("UPDATE patients SET patient_name='synthetic-pending' WHERE project_id=1")
    try:
        with pytest.raises(RuntimeError, match="rollup_cursor_requires_closed_transaction"):
            rollup_scan.scan_fair_dirty_projects(ledger, deadline=10.0, commit_deadline=10.0)
        assert ledger.db.in_transaction
        assert ledger.db.execute("SELECT patient_name FROM patients WHERE project_id=1").fetchone()[0] == "synthetic-pending"
        assert _cursor(ledger) == []
        assert scan_clock.calls == []
    finally:
        ledger.db.rollback()
    assert ledger.db.execute("SELECT patient_name FROM patients WHERE project_id=1").fetchone()[0] != "synthetic-pending"


def test_corrupt_cursor_is_only_an_ordering_hint(ledger, scan_clock):
    ledger.artifact_add("patient_walk_cursor_v1", "{", meta={"stage": "rollup"})
    scan_clock.slow = False
    scan = rollup_scan.scan_fair_dirty_projects(ledger, deadline=10.0, commit_deadline=10.0)
    assert scan_clock.calls == [1, 2, 3, 4]
    assert set(scan.dirty) == {1, 2, 3, 4}
    assert not scan.incomplete and scan.unknown == ()
    assert scan.next_project_id == 2 and _cursor(ledger) == [2]


def test_deleted_cursor_target_and_new_patient_are_included_on_next_pass(ledger, scan_clock):
    scan_clock.slow = False
    first = rollup_scan.scan_fair_dirty_projects(ledger, deadline=10.0, commit_deadline=10.0)
    assert first.next_project_id == 2 and _cursor(ledger) == [2]
    with ledger.db:
        ledger.db.execute("DELETE FROM patients WHERE project_id=2")
    ledger.ensure_patient(5)
    scan_clock.mono = 0.0
    scan_clock.calls.clear()
    second = rollup_scan.scan_fair_dirty_projects(ledger, deadline=10.0, commit_deadline=10.0)
    assert scan_clock.calls == [3, 4, 5, 1]
    assert set(second.dirty) == {1, 3, 4, 5}
    assert not second.incomplete and second.unknown == ()
    assert second.next_project_id == 4 and _cursor(ledger) == [4]


def test_cursor_does_not_reuse_clean_status_or_modify_rollup(ledger, monkeypatch):
    previous = ledger.artifact_add(rollup_builder.KIND, '{"synthetic":"old"}', project_id=1,
                                   meta={"synthetic":"old"})
    before = dict(ledger.artifacts(rollup_builder.KIND, message_id=None)[-1])
    changed = set()
    calls = []

    def dirty(_db, pid, _now, *, deadline=None, **_shared):
        calls.append(pid)
        return pid in changed

    monkeypatch.setattr(rollup_scan, "_dirty_project_snapshot", dirty)
    first = rollup_scan.scan_fair_dirty_projects(ledger)
    assert first.dirty == () and not first.incomplete
    assert first.next_project_id == 2
    # A newer synthetic source generation changes the next scan's result,
    # even though this patient was clean in the preceding pass.
    changed.add(1)
    calls.clear()
    second = rollup_scan.scan_fair_dirty_projects(ledger)
    assert calls == [2, 3, 4, 1]
    assert second.dirty == (1,) and not second.incomplete
    after = dict(ledger.artifacts(rollup_builder.KIND, message_id=None)[-1])
    assert after["artifact_id"] == previous
    assert after == before
    assert not ledger.db.in_transaction


def test_real_cursor_write_does_not_change_rollup_generation_or_coverage(tmp_path):
    from contextlib import closing
    from test_inference_v1_rollup import _seed

    with closing(_seed(tmp_path)) as store:
        with store.db:
            store.db.execute("INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state,attempts,next_try,created_at) "
                             "VALUES('semantic_sched',0,0,'{}','pending',0,0,0)")
        rollup.rebuild(store, 1)
        before = [dict(row) for row in store.artifacts(rollup_builder.KIND, project_id=1)]
        assert len(before) == 1
        coverage = rollup_coverage.inference_coverage(store.db, 1)
        assert coverage["current"]
        assert rollup_scan.scan_dirty_projects(store).dirty == ()
        generation = rollup.generation_signature(store.db)
        epoch = store.db.execute("SELECT payload FROM fetch_jobs WHERE kind='semantic_sched' "
                                 "AND project_id=0 AND message_id=0").fetchone()[0]

        fair = rollup_scan.scan_fair_dirty_projects(store)
        assert fair.dirty == () and not fair.incomplete
        assert fair.next_project_id == 1 and _cursor(store) == [1]
        assert rollup.generation_signature(store.db) == generation
        assert store.db.execute("SELECT payload FROM fetch_jobs WHERE kind='semantic_sched' "
                                "AND project_id=0 AND message_id=0").fetchone()[0] == epoch
        assert [dict(row) for row in store.artifacts(rollup_builder.KIND, project_id=1)] == before
        assert rollup_coverage.inference_coverage(store.db, 1) == coverage
        after = rollup_scan.scan_dirty_projects(store)
        assert after.dirty == () and not after.incomplete
        assert not store.db.in_transaction
