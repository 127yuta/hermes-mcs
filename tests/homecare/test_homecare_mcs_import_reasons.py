"""Why a room waits for staff, and which quiet rooms are listed. Synthetic charts, ledger and snapshot only."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_mcs_import
import homecare_quiet_rooms
import homecare_records as records
import homecare_store
import homecare_visits
import ledger
import local_chat_homecare
import local_chat_requests
import mcs_requests

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400


def room(project_id, kind="medical", chart=90, name="合成 花子", **kw):
    return {"project_id": project_id, "project_type": kind, "karte_id": chart,
            "patient_name": name, "is_archived": 0, **kw}


PAIR = (room(1), room(2, "patient"))


@pytest.fixture
def office(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare" / "homecare.db", REGISTRY.modules)
    staff = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]

    def patient(name):
        return records.create(db, "patient", {"name": name, "phone": "000"}, actor=staff, registry=REGISTRY)["patient_id"]

    def sync(*rows):
        return homecare_mcs_import.sync(db, rows, registry=REGISTRY, generation="synthetic")

    yield SimpleNamespace(db=db, staff=staff, patient=patient, sync=sync, path=tmp_path / "homecare" / "homecare.db")
    db.close()


def _same_name(office):
    office.patient("合成 花子")
    return PAIR


def _changed(office):
    office.sync(room(1))
    return (room(1, chart=91),)


def _review(office):
    office.sync(*PAIR)
    office.sync(room(1), room(2, "patient", name="合成 別人"))
    return PAIR


def _linked(office):
    links.link(office.db, office.patient("合成 別名"), 1, actor=office.staff)
    return PAIR


def _shared(*names):
    def build(office):
        patients = [office.patient(name) for name in names]
        office.sync(room(1))
        for patient in patients:
            links.link(office.db, patient, 1, actor=office.staff, kind="facility_group")
        return PAIR
    return build


def _unlinked(office):
    office.sync(room(1))
    other = office.patient("合成 二")
    links.link(office.db, other, 2, actor=office.staff)
    links.unlink(office.db, other, 2, actor=office.staff)
    return PAIR


@pytest.mark.parametrize(("build", "reason"), [
    (lambda office: (room(1, chart=None),), "no_chart"),
    (lambda office: (room(1), room(3)), "duplicate_rooms"),
    (lambda office: (room(1), room(2, "patient", name="合成 別人")), "names_differ"),
    (lambda office: (room(1, name=None),), "no_name"),
    (_same_name, "same_name"), (_changed, "room_changed"), (_review, "under_review"), (_linked, "room_linked"),
    (_shared("合成 花子", "合成 二"), "patients_differ"), (_shared("合成 花子"), "shared_room"),
    (_unlinked, "room_unlinked"),
])
def test_each_deferred_chart_has_one_reason_and_reading_it_writes_nothing(office, build, reason):
    rows = build(office)
    before = office.db.total_changes
    found = homecare_mcs_import.deferrals(office.db, rows)
    assert {row["reason"] for row in found} == {reason}
    assert sorted(pid for row in found for pid in row["project_ids"]) == [row["project_id"] for row in rows]
    assert office.db.total_changes == before


def test_a_hidden_sibling_is_a_reason_and_never_an_id(office):
    office.sync(room(1))
    assert homecare_mcs_import.deferrals(office.db, PAIR, allowed={2}) == [
        {"project_ids": [2], "reason": "sibling_unavailable"}]


def test_registered_rooms_have_no_reason_and_the_list_agrees_with_the_import(office):
    waiting = homecare_mcs_import.deferrals(office.db, (*PAIR, room(3, chart=91, name=None)))
    result = office.sync(*PAIR, room(3, chart=91, name=None))
    assert result == {"created": 1, "rooms": 3, "deferred": len(waiting)}
    assert homecare_mcs_import.deferrals(office.db, PAIR) == []


def test_link_candidates_show_the_reason_beside_the_room_it_concerns(office):
    office.patient("合成 花子")
    rows = [*PAIR, room(5, chart=93, name="合成 甲"), room(6, chart=93, name="合成 甲")]
    office.sync(*rows)
    result = homecare_api.read(office.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
    reasons = {row["project_id"]: row.get("reason") for row in result["rooms"]}
    reasons.update({pid: row["reason"] for row in result["waiting"] for pid in row["project_ids"]})
    assert reasons[1] == "same_name" and reasons[5] == reasons[6] == "duplicate_rooms"
    assert "karte_id" not in str(result)


def test_a_room_without_a_chart_leaves_the_list_once_linked_and_returns_when_unlinked(office):
    rows = [room(8, chart=None)]

    def read():
        result = homecare_api.read(office.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
        return [(row["project_id"], row.get("reason")) for row in result["rooms"]], result["waiting"]

    patient = office.patient("合成 花子")
    assert read() == ([(8, "no_chart")], [])
    links.link(office.db, patient, 8, actor=office.staff)
    assert read() == ([], [])
    links.unlink(office.db, patient, 8, actor=office.staff)
    assert read() == ([(8, "no_chart")], [])


def test_a_linked_room_stays_listed_while_its_chart_is_in_dispute(office):
    rows = _changed(office)
    result = homecare_api.read(office.db, "link-candidates", {}, registry=REGISTRY, mcs_patients=lambda: rows)
    assert links.patient_of(office.db, 1) and result["rooms"] == []
    assert [(row["project_ids"], row["reason"]) for row in result["waiting"]] == [([1], "room_changed")]


@pytest.fixture
def quiet(office, tmp_path):
    path = office.path.with_name("ledger.db")
    store = ledger.Ledger(str(path))
    now = datetime.now().timestamp()

    def add(project, *, age, kind="medical", chart=None, name=None, state="complete"):
        store.db.execute("INSERT INTO patients(project_id,patient_name,project_type,karte_id,fetch_state,is_archived) "
                         "VALUES(?,?,?,?,?,0)", (project, name or f"合成 {project}", kind, chart or 900 + project, state))
        if age is not None:
            store.db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts,body_text,body_state,content_hash,"
                             "first_seen) VALUES(?,?,?,'合成','full',?,?)",
                             (project * 10, project, now - age * DAY, "ab" * 32, now - 5 * DAY))

    def read(allowed=None, query=""):
        store.db.commit()
        snapshot = ledger.publish_snapshot(str(path), str(tmp_path / "snapshots"))
        server = SimpleNamespace(homecare=office.path, homecare_registry=REGISTRY, snapshot=snapshot, allowed=allowed,
                                 read_only=False, route_settings=None)
        server.patient_import = local_chat_homecare.PatientImport(server)
        local_chat_homecare.refresh_import(server)
        return local_chat_homecare.answer(server, "GET", "link-candidates", query)

    yield SimpleNamespace(add=add, read=read, store=store, generated_at=now)
    store.close()


def listed(result):
    return [row["project_id"] for row in result["quiet"]["rooms"]]


def test_exact_quiet_threshold_includes_sixty_days_without_rounding(office, quiet):
    for project, days in enumerate((59, 60, 61), start=1):
        quiet.add(project, age=days)
        links.link(office.db, office.patient(f"合成 {project}"), project, actor=office.staff)
    view = SimpleNamespace(db=quiet.store.db, meta={"generated_at": quiet.generated_at})
    result = local_chat_homecare.quiet_rooms(office.db, view, None, days=60)
    assert [row["project_id"] for row in result["rooms"]] == [3, 2]


def test_only_rooms_past_sixty_days_with_nothing_planned_are_listed(office, quiet):
    quiet.add(1, age=61)
    quiet.add(2, age=59)
    quiet.add(3, age=90)
    quiet.add(4, age=90)
    quiet.store.db.execute("INSERT INTO patient_notify_levels(project_id,level,actor,reason,changed_at) "
                           "VALUES(4,'digest_only','actor','合成',1)")
    quiet.add(5, age=90, kind="group")
    assert listed(quiet.read()) == [3, 1]
    homecare_visits.create(office.db, REGISTRY, {
        "patient_id": links.patient_of(office.db, 3), "staff_id": office.staff, "kind": "pharmacy.home_visit",
        "visit_date": (homecare_visits.site_now().date() + timedelta(days=30)).isoformat(), "start_time": "10:00"},
        actor=office.staff)
    result = quiet.read()
    assert listed(result) == [1] and result["quiet"]["days"] == 60


def test_unfetched_and_undated_rooms_are_counted_apart_and_never_listed(quiet):
    quiet.add(1, age=90, state="incomplete")
    quiet.add(2, age=None)
    result = quiet.read()["quiet"]
    assert (result["rooms"], result["unfetched"], result["undated"]) == ([], 1, 1)


def test_a_pair_is_quiet_only_when_both_rooms_are(quiet):
    quiet.add(1, age=90, chart=91, name="合成 甲")
    quiet.add(2, age=1, kind="patient", chart=91, name="合成 甲")
    quiet.add(3, age=90, chart=92, name="合成 乙")
    quiet.add(4, age=70, kind="patient", chart=92, name="合成 乙")
    row, = quiet.read()["quiet"]["rooms"]
    assert sorted(row["change_ids"]) == [3, 4]


def test_a_room_whose_sibling_is_out_of_sight_is_counted_apart_and_never_listed(quiet):
    """見えないもう一方の部屋に新しい投稿があっても、片方だけで「投稿の記録がない」と言わない。"""
    quiet.add(1, age=90, chart=91, name="合成 甲")
    quiet.add(2, age=1, kind="patient", chart=91, name="合成 甲")
    quiet.add(3, age=90)
    quiet.add(4, age=1, chart=94, name="合成 乙")
    quiet.add(5, age=1, kind="patient", chart=94, name="合成 乙")
    result = quiet.read(allowed={1, 3, 4})
    assert listed(result) == [3] and result["quiet"]["unpaired"] == 1, "投稿が新しい部屋は、相手が見えなくても数えない"
    assert "karte_id" not in str(result), "見えない部屋があることだけを数え、手がかりは返さない"
    everything = quiet.read()["quiet"]
    assert ([row["project_id"] for row in everything["rooms"]], everything["unpaired"]) == ([3], 0)


def test_rooms_staff_linked_apart_are_listed_alone_in_any_launch_scope(office, quiet):
    """職員が別々に対応付けた部屋は組ではない。範囲を限っても、事業所全体と同じく1室だけで判断する。"""
    for project, chart, name in ((1, 91, "合成 甲"), (3, 92, "合成 乙"), (5, 93, "合成 丙")):
        quiet.add(project, age=90, chart=chart, name=name)
        quiet.add(project + 1, age=1, kind="patient", chart=chart, name=name)
    links.link(office.db, office.patient("合成 別の人"), 2, actor=office.staff)
    links.link(office.db, office.patient("合成 もう一人"), 3, actor=office.staff)
    result = quiet.read(allowed={1, 3, 5})
    assert listed(result) == [1, 3]
    assert result["quiet"]["unpaired"] == 1, "決定のない見えない部屋は、これまでどおり確認できないと数える"
    everything = quiet.read()
    assert (listed(everything), everything["quiet"]["unpaired"]) == ([1, 3], 0)


def test_rooms_outside_the_launch_scope_stay_out_of_every_part(quiet):
    quiet.add(1, age=90)
    quiet.add(2, age=90, name="合成 範囲外")
    result = quiet.read(allowed={1})
    assert listed(result) == [1] and "範囲外" not in str(result)


def test_unverified_quiet_rooms_cannot_be_selected_or_used_by_a_legacy_screen(office, quiet, monkeypatch):
    office.patient("合成 同名")
    quiet.add(1, age=60, name="合成 同名")
    quiet.add(2, age=61)
    result = quiet.read()
    assert listed(result) == [2] and result["quiet"]["unverified"] == 1
    assert quiet.read(query="quiet_only=1")["quiet"] is None
    assert listed(quiet.read(query="quiet_only=1&guarded=1")) == [2]

    def failed(*args):
        raise sqlite3.OperationalError("synthetic")

    monkeypatch.setattr(homecare_visits, "next_planned_dates", failed)
    result = quiet.read(query="quiet_only=1&guarded=1")
    assert not listed(result) and result["quiet"]["unverified"] == 2


@pytest.mark.parametrize("change", [
    "scheduled", "relinked", "held", "recent", "busy", "none", "deleted", "foreign", "copy", "legacy",
])
def test_a_quiet_batch_checks_every_patient_through_its_receipt(office, quiet, change):
    quiet.add(1, age=70)
    quiet.add(2, age=65, chart=902, name="合成 組")
    quiet.add(3, age=64, chart=902, name="合成 組", kind="patient")
    if change == "legacy":
        # Earlier reviews included the path alone. A pending confirmation must be renewed after upgrade.
        original = homecare_quiet_rooms.payload_hash
        with patch.object(homecare_quiet_rooms, "payload_hash", lambda data: original([data[0][0], *data[1:]])):
            rows = quiet.read(query="quiet_only=1&guarded=1")["quiet"]["rooms"]
    else:
        rows = quiet.read(query="quiet_only=1&guarded=1")["quiet"]["rooms"]
    assert [r["change_ids"] for r in rows] == [[1], [2, 3]]
    body = {"project_ids": [1, 2, 3], "reason": "合成の理由", "level": "digest_only",
            "quiet_checks": [r["quiet_check"] for r in rows for _ in r["change_ids"]]}
    handler = SimpleNamespace(user={"staff_id": office.staff}, server=SimpleNamespace(allowed=None))
    command, _ = local_chat_requests._notify_level_batch(handler, quiet.store, body)
    assert "quiet_guard" in command and "quiet_checks" not in command
    patient = links.patient_of(office.db, 2)
    if change == "scheduled":
        homecare_visits.create(office.db, REGISTRY, {
            "patient_id": patient, "staff_id": office.staff, "kind": "pharmacy.home_visit",
            "visit_date": homecare_visits.site_today(), "start_time": "10:00"}, actor=office.staff)
    elif change == "relinked":
        links.unlink(office.db, patient, 2, actor=office.staff, reason="合成の訂正")
        links.link(office.db, patient, 2, actor=office.staff)
    elif change == "held":
        office.db.execute("UPDATE mcs_patient_channels SET hold_reason='identity_changed' WHERE project_id=3")
    elif change == "recent":
        with quiet.store.db:
            quiet.store.db.execute("UPDATE messages SET posted_at_ts=? WHERE project_id=3", (quiet.generated_at,))
    elif change in {"deleted", "foreign", "copy"}:
        office.db.close()
        previous = office.path.rename(office.path.with_suffix(".original"))
        if change == "copy":
            office.path.write_bytes(previous.read_bytes())
        elif change == "foreign":
            wrong = sqlite3.connect(office.path)
            wrong.execute("CREATE TABLE unrelated (id INTEGER)")
            wrong.close()
            before = office.path.read_bytes()
    if change == "busy":
        with homecare_store.transaction(office.db):
            result = mcs_requests.apply_command(quiet.store, command)
    elif change == "none":
        # A concurrent schedule writer must still be excluded at the ledger's COMMIT.
        blocked = []

        def probe(sql):
            if sql.strip().upper() == "COMMIT":
                try:
                    office.db.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as error:
                    blocked.append(error.sqlite_errorcode)
                else:
                    office.db.rollback()

        office.db.execute("PRAGMA busy_timeout=0")
        quiet.store.db.set_trace_callback(probe)
        try:
            result = mcs_requests.apply_command(quiet.store, command)
        finally:
            quiet.store.db.set_trace_callback(None)
        assert blocked == [sqlite3.SQLITE_BUSY]
        with homecare_store.transaction(office.db):
            assert office.db.in_transaction
        # Losing the office ledger after COMMIT cannot change an already issued receipt.
        office.db.close()
        office.path.rename(office.path.with_suffix(".original"))
    else:
        result = mcs_requests.apply_command(quiet.store, command)
    assert mcs_requests.apply_command(quiet.store, command) == result
    count = quiet.store.db.execute("SELECT count(*) FROM patient_notify_levels").fetchone()[0]
    if change == "none":
        assert result["outcome"] == "applied" and count == 3
    else:
        assert result["outcome"] == "rejected" and result["error"] == "quiet_room_changed" and count == 0
    if change == "deleted":
        assert not office.path.exists()
    elif change == "foreign":
        assert office.path.read_bytes() == before


def test_locked_check_releases_on_interrupt_without_migration(office):
    with patch.object(homecare_store, "_migrate", side_effect=AssertionError), pytest.raises(KeyboardInterrupt):
        with homecare_store.locked_existing(office.path, timeout=0.25) as guard:
            assert guard.in_transaction and guard.execute("PRAGMA busy_timeout").fetchone()[0] == 250
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                guard.execute("DELETE FROM schema_migrations")
            raise KeyboardInterrupt
    with pytest.raises(sqlite3.ProgrammingError):
        guard.execute("SELECT 1")
    office.db.execute("PRAGMA busy_timeout=0")
    with homecare_store.transaction(office.db):
        assert office.db.in_transaction


def test_disappearance_during_open_does_not_create_an_empty_ledger(office):
    office.db.close()
    connect = sqlite3.connect

    def remove_before_open(name, **kwargs):
        if "mode=rw" in str(name):
            office.path.unlink()
        return connect(name, **kwargs)

    with patch.object(sqlite3, "connect", remove_before_open), pytest.raises(sqlite3.OperationalError):
        with homecare_store.locked_existing(office.path, timeout=0.25):
            raise AssertionError("opened a missing ledger")
    assert not office.path.exists()
