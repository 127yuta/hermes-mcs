"""Exercise daily comparisons using only a disposable ledger and a fake GET."""

from contextlib import closing, contextmanager
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

from ledger import Ledger, LedgerReader, publish_snapshot
from mcs_contract import MCSError
from member_observations import account_generation, disable_team, read_team
import project_metadata as metadata
from project_metadata_contract import ARTIFACT_KIND, CARE_TEAM_DIRECTORY_KIND
from self_identity import record_self_profile

_DAY = 86400
_ROOMS = {1: dict(project_id=1, project_type="medical", karte_id=101)}


def _person(uid, station="S", jobs=("a", "b"), kind="medical"):
    return dict(id=uid, type=kind, station={"name": station}, first_name="NOT_STORED",
                specialist_categories=[dict(name=j) for j in jobs] if jobs is not None else None)


@contextmanager
def _source(path):
    with closing(Ledger(str(path / "source.db"))) as store:
        store.ensure_patient(1)
        db = store.db
        with db:
            db.execute("UPDATE patients SET project_type='medical',karte_id=101,is_archived=0")
            record_self_profile(db, {"sender_id": 99})
        clock = SimpleNamespace(now=1780000000., account=99)

        def read():
            return read_team(db, _ROOMS, now=clock.now)[1]

        def run(users, *, days=1, count=None, totals=True, hook=None):
            clock.now += days * _DAY

            def get(*args, **kwargs):
                assert not db.in_transaction
                assert kwargs == dict(extend_session=False, retries=0, cached_only=True)
                if hook:
                    hook()
                if users is None:
                    raise MCSError("network_error")
                result = dict(users=users, paginate=dict(has_next=False))
                if count is not None:
                    result["count"] = count
                if totals:
                    result["paginate"]["total_entries"] = len(users)
                return result

            metadata._directory_walk(store, SimpleNamespace(_get=get), 1, (101, "medical"),
                                     lambda: None, account_id=clock.account)
            return read()

        with patch.object(metadata, "time", SimpleNamespace(time=lambda: clock.now)):
            yield store, clock, run, read


def _changes(row):
    return {(item["id"], item["kind"]): item for item in row["changes"]}


def test_daily_episode_and_recurrence(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        members = [_person(1), _person(2)]
        first = run(members)
        assert first["state"] == "baseline" and not first["changes"]
        changed = [_person(1, "T", ("b", "a")), _person(3)]
        second = run(changed)
        assert second["state"] == "compared" and second["previous_at"] == first["last_success_at"]
        diff = _changes(second)
        assert set(diff) == {(1, "facility"), (2, "missing"), (3, "added")}
        assert diff[2, "missing"]["last_seen_at"] == first["last_success_at"]
        later = _changes(run(changed, days=31))
        for key, change in later.items():
            assert change["episode"] == diff[key]["episode"] and change["continued"]
            assert change["occurred_at"] == second["attempted_at"]
        returned = _changes(run(members))
        assert (1, "facility") not in returned and (2, "returned") in returned
        again = _changes(run(changed))
        assert again[1, "facility"]["episode"] != diff[1, "facility"]["episode"]
        assert again[2, "missing"]["episode"] != diff[2, "missing"]["episode"]
        assert not any("NOT_STORED" in str(r[0]) for r in store.db.execute(
            "SELECT content FROM artifacts UNION ALL SELECT content FROM member_directory_state"))
        assert not store.db.in_transaction


def test_identity_unknown_and_independent_fields(tmp_path):
    with _source(tmp_path) as (_, clock, run, read):
        run([_person(1)])
        changed = run([_person(1, "T", ("a", None))])
        assert set(_changes(changed)) == {(1, "facility")}
        resumed = _changes(run([_person(1, "S", ("a",))]))
        assert set(resumed) == {(1, "professions")}
        assert resumed[1, "professions"]["before"]["professions"] == ["a", "b"]
        assert resumed[1, "professions"]["after"]["professions"] == ["a"]
        assert (1, "professions") in _changes(run([_person(1, "S", ("a", "c"))]))
        for bad in ([_person(1, kind=None)], [_person(1, kind="patient")]):
            held = run(bad)
            assert held["last_complete_at"] == clock.now > held["last_success_at"]
            assert held["state"] == "held" and not held["changes"] and not held["rows"]
        for bad in ([_person(1), _person(1, kind="other")], [{"type": "medical"}]):
            assert run(bad)["state"] == "failed"
        assert run([_person(1)], count=2)["state"] == "failed"
        assert run([_person(1)], count=True)["state"] == "failed"


def test_zero_requires_two_supported_observations(tmp_path):
    with _source(tmp_path) as (_, clock, run, read):
        run([_person(1)])
        assert run([], totals=False)["state"] == "held"
        assert run([])["state"] == "held"
        assert run(None)["state"] == "failed"
        assert run([])["state"] == "held"
        assert run([], totals=False)["state"] == "held"
        assert run([], count=0)["state"] == "held"
        result = run([], count=0)
        assert result["state"] == "compared" and set(_changes(result)) == {(1, "missing")}
        assert _changes(run([]))[1, "missing"]["continued"]


def test_failure_and_stale_keep_only_historical_changes(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        second = run([_person(1, "T")])
        clock.now += _DAY
        stale = read()
        assert stale["state"] == "stale" and not stale["rows"] and not stale["changes"]
        assert stale["historical_changes"] == second["changes"]
        failed = run(None, days=0)
        assert failed["state"] == "failed" and not failed["rows"] and not failed["changes"]
        assert failed["last_success_at"] == second["attempted_at"] and failed["last_failed_at"] == clock.now
        assert failed["historical_changes"] == second["changes"]
        assert run([_person(1)], days=0) == failed
        with store.db:
            store.artifact_add_tx(ARTIFACT_KIND, '{"dataset":"care_team"}', project_id=1)
        after = run([_person(1, "T")])
        assert after["gap"] and after["last_failed_at"] == failed["attempted_at"]
        assert after["previous_at"] == second["attempted_at"]
        assert after["changes"][0]["episode"] == second["changes"][0]["episode"]
        assert after["attempt_finished_at"] == clock.now
        assert not run([_person(1)])["gap"]


def test_profile_change_rebinding_and_scope_loss(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        db = store.db
        run([_person(1)])
        with db:
            record_self_profile(db, dict(sender_id=99, name="Synthetic"))
        assert run([_person(1, "T")])["state"] == "compared"
        assert read_team(db, _ROOMS, now=clock.now, generation=account_generation(101))[1]["state"] == "unknown"
        for column, other, original in (("karte_id", 102, 101), ("is_archived", 1, 0),
                                        ("fetch_state", "forbidden", "ok"), ("project_type", "patient", "medical")):
            with db:
                for value in (other, original):
                    db.execute(f"UPDATE patients SET {column}=?", (value,))
            assert read()["state"] == "unknown"
            assert run([_person(1)])["state"] == "baseline"
        with db:
            for uid in (100, 99):
                record_self_profile(db, dict(sender_id=uid))
        assert read()["state"] == "unknown" and read()["reason"] == "unverified_head"
        assert run([_person(2)])["state"] == "baseline"
        clock.account = None
        assert run([_person(1)])["state"] == "unknown"
        clock.account = 99
        assert run([_person(2)])["state"] == "baseline"


def test_snapshot_and_restore(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        second = run([_person(1, "T")])
        dest = publish_snapshot(str(tmp_path / "source.db"), str(tmp_path / "published"))
        with closing(LedgerReader(dest)) as reader:
            assert read_team(reader, _ROOMS, now=clock.now)[1] == second
        with closing(sqlite3.connect(str(tmp_path / "restored.db"))) as other:
            store.db.backup(other)
        with closing(Ledger(str(tmp_path / "restored.db"))) as restored:
            assert read_team(restored, _ROOMS, now=clock.now)[1]["state"] == "unknown"
            assert len(list(restored.iter_artifacts(CARE_TEAM_DIRECTORY_KIND, project_id=1))) == 4
    with closing(Ledger(str(tmp_path / "source.db"))) as reopened:
        assert read_team(reopened, _ROOMS, now=clock.now)[1] == second


def test_interrupted_and_unverified_history(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        run([_person(1)])
        seen = []

        def during():
            seen.append(read())

        final = run([_person(2)], hook=during)
        assert seen[0]["state"] == "failed" and seen[0]["attempt_id"] == final["attempt_id"]
        assert not seen[0]["rows"] and not seen[0]["changes"]
        with store.db:
            store.artifact_add_tx(CARE_TEAM_DIRECTORY_KIND, json.dumps({"attempted_at": clock.now}), project_id=1)
        assert read()["state"] == "unknown"
        assert run([_person(1)])["state"] == "baseline"
        with store.db:
            store.db.execute("UPDATE member_directory_state SET content=x'FF' WHERE project_id=1")
        assert read()["state"] == "unknown" and read()["reason"] == "unverified_head"
        assert run([_person(2)])["state"] == "baseline"


def test_unresolved_absences_only_touch_new_and_returned_members(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        db = store.db
        run([_person(i) for i in range(1, 51)])
        for start in range(51, 352, 50):
            run([_person(i) for i in range(start, start + 50)])
        previous = _changes(read())
        assert len([k for k in previous if k[1] == "missing"]) == 350
        writes = []
        db.set_trace_callback(writes.append)
        try:
            latest = _changes(run([_person(i) for i in range(351, 401)]))
        finally:
            db.set_trace_callback(None)
        assert latest[1, "missing"]["episode"] == previous[1, "missing"]["episode"]
        assert latest[1, "missing"]["continued"]
        assert not any("INSERT INTO member_directory_missing" in sql or
                       "DELETE FROM member_directory_missing" in sql for sql in writes)
        assert run([_person(1, kind="other")])["reason"] == "identity_changed"
        assert not read()["historical_changes"]
        assert (1, "returned") in _changes(run([_person(1)]))
        with db:
            db.execute("UPDATE patients SET karte_id=102")
        assert db.execute("SELECT COUNT(*) FROM member_directory_missing").fetchone()[0] == 0


def test_round_budget_then_rotation(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        store.ensure_patient(2)
        with store.db:
            store.db.execute("UPDATE patients SET project_type='medical',karte_id=102,is_archived=0 WHERE project_id=2")
        rooms = {**_ROOMS, 2: dict(project_id=2, project_type="medical", karte_id=102)}
        client = SimpleNamespace(_token="stub", _rate_limited=0, _read_cache=lambda: "stub")
        elapsed = [0]
        transport = SimpleNamespace(fail=False, late=False, scan=3)
        enumerate_rooms = metadata._directory_rooms

        def census(db, project=None):
            if project is None and transport.scan:
                elapsed[0] += transport.scan
                clock.now += transport.scan
                transport.scan = 0
            return enumerate_rooms(db, project)

        def setup(adapter, stats, until, cap):
            def get(*args, **kwargs):
                stats["requests"] += 1
                elapsed[0] += 31 if transport.late else 1
                clock.now += 1
                if transport.fail:
                    raise MCSError("network_error")
                return {"users": [_person(1)], "paginate": {"has_next": False}}
            client._get = get
            return client

        def poll():
            elapsed[0] = 0
            with patch.object(metadata, "_scheduled_client", setup), patch.object(
                    metadata, "_directory_rooms", census), patch.object(
                    metadata, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: elapsed[0])):
                stats = metadata._sync_directory(store, client, "stub", lambda: True, 30, 5, 99)
            return stats, read_team(store, rooms, now=clock.now)

        stats, results = poll()
        assert stats["requests"] == 1 and stats["held"] == "budget"
        assert results[1]["carryover"] is False and results[2]["carryover"] is True
        assert results[1]["round_seconds"] == 4 and results[1]["attempt_finished_at"] == clock.now
        assert results[2]["state"] == "unknown" and not results[2]["attempted_at"]
        assert all(row["sweep_seconds"] is None for row in results.values())
        clock.now += 600
        stats, results = poll()
        assert stats["requests"] == 1 and not stats["held"]
        assert all(row["carryover"] is False for row in results.values())
        assert all(row["state"] == "baseline" for row in results.values())
        assert results[2]["attempted_at"] > results[1]["attempted_at"]
        assert results[2]["attempt_finished_at"] - results[1]["attempted_at"] == 602
        assert all(row["sweep_seconds"] == 605 for row in results.values())
        assert read()["sweep_seconds"] is None  # a restricted observer sees only room 1
        assert read_team(store, rooms, now=clock.now, generation=account_generation(8))[1]["sweep_seconds"] is None
        writes = store.db.total_changes
        stats, idle = poll()
        assert stats["requests"] == 0 and store.db.total_changes == writes
        assert results == idle
        assert read_team(store, _ROOMS, now=clock.now + _DAY)[1]["carryover"] is None
        clock.now += _DAY
        stats, partial = poll()
        assert all(row["sweep_seconds"] == 605 for row in partial.values())
        transport.fail = True
        clock.now += 35
        stats, finished = poll()
        assert stats["failed"] == 1 and all(row["sweep_seconds"] == 37 for row in finished.values())
        with store.db:
            store.db.execute("UPDATE patients SET karte_id=103 WHERE project_id=2")
        rooms[2]["karte_id"] = 103
        assert read_team(store, rooms, now=clock.now)[1]["sweep_seconds"] is None
        clock.now += _DAY
        transport.fail, transport.late = False, True
        stats, interrupted = poll()
        assert stats["held"] == "deadline" and not interrupted[1]["attempt_finished_at"]
        transport.late = False
        stats, partial = poll()
        assert all(row["sweep_seconds"] is None for row in partial.values())
        clock.now += _DAY
        _, done = poll()
        assert all(row["sweep_seconds"] == _DAY + 3 for row in done.values())

        # Starting the next sweep cannot erase the last completed one, or finish the interrupted room.
        clock.now += _DAY
        transport.late = True
        stats, interrupted = poll()
        assert stats["held"] == "deadline"
        stopped, = (row for row in interrupted.values() if row["reason"] == "interrupted")
        assert stopped["state"] == "failed" and stopped["attempt_finished_at"] is None
        assert all(row["sweep_seconds"] == _DAY + 3 for row in interrupted.values())
        assert read()["sweep_seconds"] is None
        assert read_team(store, rooms, now=clock.now, generation=account_generation(8))[1]["sweep_seconds"] is None
        with store.db:
            store.db.execute("INSERT INTO patients(project_id,karte_id,project_type,is_archived) VALUES(3,104,'medical',0)")
        assert all(r["sweep_seconds"] is None for r in read_team(store, rooms, now=clock.now).values())


def test_disabling_preserves_acquisition_and_requires_new_baseline(tmp_path):
    from notify_card_state import mark_snapshot_dirty, snapshot_dirty

    with _source(tmp_path) as (store, clock, run, read):
        db = store.db
        assert not disable_team(db) and not db.in_transaction
        run([_person(1)])
        run([_person(2)])
        assert (1, "missing") in _changes(read())
        original = list(store.iter_artifacts(CARE_TEAM_DIRECTORY_KIND, project_id=1))
        with db:
            assert disable_team(db)
            mark_snapshot_dirty(db)
        assert snapshot_dirty(store)
        assert not disable_team(db) and not db.in_transaction
        assert not db.execute("SELECT 1 FROM member_directory_missing").fetchone()
        assert list(store.iter_artifacts(CARE_TEAM_DIRECTORY_KIND, project_id=1)) == original
        assert read()["state"] == "unknown"
        assert run([_person(1)], days=0)["state"] == "unknown"
        assert run([_person(1)])["state"] == "baseline"


def test_field_gaps_preserve_distinct_evidence_until_resolved(tmp_path):
    with _source(tmp_path) as (_, clock, run, read):
        baseline = run([_person(1, "A", ("one",))])
        changed = _changes(run([_person(1, "B", ("two",))]))
        assert set(changed) == {(1, "facility"), (1, "professions")}
        for gap in (_person(1, None, ("two", None)), _person(1, " ", None)):
            held = run([gap])
            assert not held["changes"] and not held["historical_changes"]
            assert held["basis_id"] == baseline["attempt_id"]
            assert {c["episode"] for c in held["suspended_changes"]} == {c["episode"] for c in changed.values()}
            assert held["rows"][0]["facility"] == gap["station"]["name"]
            assert not read()["changes"]
        failed = run(None)
        assert not failed["historical_changes"] and len(failed["suspended_changes"]) == 2
        assert failed["basis_id"] == baseline["attempt_id"]
        resumed = _changes(run([_person(1, "B", ("two",))], days=31))
        assert not read()["suspended_changes"]
        for key, item in changed.items():
            assert resumed[key]["episode"] == item["episode"] and resumed[key]["continued"]
            assert resumed[key]["occurred_at"] == item["occurred_at"]
            assert resumed[key]["previous_at"] == baseline["attempted_at"]
        assert not run([_person(1, None, None)])["changes"]
        assert not run([_person(1, "A", ("one",))])["changes"]
        again = _changes(run([_person(1, "B", ("two",))]))
        for key, item in changed.items():
            assert again[key]["episode"] != item["episode"] and not again[key]["continued"]


def test_field_gaps_do_not_combine_rows_or_survive_absence(tmp_path):
    with _source(tmp_path) as (_, clock, run, read):
        first = run([_person(1, "A", ("one",)), _person(2)])
        later = run([_person(1, None, ("two",)), _person(2)])
        assert set(_changes(later)) == {(1, "professions")}
        other = run([_person(1, "B", None), _person(2)])
        assert set(_changes(other)) == {(1, "facility")}
        facility = _changes(other)[1, "facility"]
        assert facility["previous_at"] == first["attempted_at"]
        assert facility["before"]["professions"] == ["one"] and facility["after"]["professions"] is None
        final = _changes(run([_person(1, "B", ("three",)), _person(2)]))
        assert final[1, "facility"]["episode"] == facility["episode"]
        assert final[1, "professions"]["before"]["facility"] is None
        assert final[1, "professions"]["before"]["professions"] == ["two"]
        assert final[1, "professions"]["previous_at"] == later["attempted_at"]
        run([_person(1, None, None), _person(2)])
        assert set(_changes(run([_person(2)]))) == {(1, "missing")}
        assert set(_changes(run([_person(1, "B", ("three",)), _person(2)]))) == {(1, "returned")}


def test_room_denial_resets_basis_even_when_save_deadline_passed(tmp_path):
    with _source(tmp_path) as (store, clock, run, read):
        for late in (False, True):
            first = run([_person(1), _person(2)])
            run([_person(1, "B")])
            before = run([_person(1, None)])
            assert before["suspended_changes"] and (2, "missing") in _changes(before)
            clock.now += _DAY
            denied = []

            def get(*args, **kwargs):
                denied.append(True)
                raise MCSError("session_expired", status=403)

            def guard():
                if denied and late:
                    raise metadata._ClinicalHold("deadline")

            result = metadata._directory_walk(store, SimpleNamespace(_get=get), 1,
                                              (101, "medical"), guard, account_id=99)
            assert result == (False, "session_expired")
            failed = read()
            assert failed["state"] == "failed" and failed["reason"] == "forbidden"
            assert failed["last_failed_at"] == clock.now and failed["basis_id"] is None
            assert not failed["changes"] and not failed["historical_changes"] and not failed["suspended_changes"]
            assert not store.db.execute("SELECT 1 FROM member_directory_missing").fetchone()
            assert run([_person(3)], days=0) == failed
            after = run([_person(3)])
            assert after["state"] == "baseline" and not after["changes"]
            assert after["basis_id"] == after["attempt_id"] != first["basis_id"]


def test_changed_deferred_round_marks_publication_once_without_get(tmp_path):
    from notify_card_state import snapshot_dirty

    with _source(tmp_path) as (store, clock, run, read):
        client = SimpleNamespace(_token="stub", _rate_limited=0, _read_cache=lambda: "stub")
        elapsed = [0]
        original = metadata._directory_rooms

        def rooms(db):
            elapsed[0] = 31
            return original(db)

        def defer():
            elapsed[0] = 0
            with patch.object(metadata, "_scheduled_client", return_value=client), patch.object(
                    metadata, "_directory_rooms", rooms), patch.object(
                    metadata, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: elapsed[0])):
                stats = metadata._sync_directory(store, client, "stub", lambda: True, 30, 5, 99)
            assert stats["requests"] == 0 and stats["held"] == "deadline"

        assert not snapshot_dirty(store)
        defer()
        assert snapshot_dirty(store) == 1
        assert read()["carryover"] and read()["round_at"] == clock.now
        assert not store.artifacts(CARE_TEAM_DIRECTORY_KIND)
        writes = store.db.total_changes
        clock.now += 600
        defer()
        assert snapshot_dirty(store) == 1 and store.db.total_changes == writes
        clock.now += _DAY
        defer()
        assert snapshot_dirty(store) == 2 and read()["round_at"] == clock.now
