"""Why a room waits for staff, and which quiet rooms are listed. Synthetic charts, ledger and snapshot only."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_mcs_import
import homecare_records as records
import homecare_store
import homecare_visits
import ledger
import local_chat_homecare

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
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    now = datetime.now().timestamp()

    def add(project, *, age, kind="medical", chart=None, name=None, state="complete"):
        store.db.execute("INSERT INTO patients(project_id,patient_name,project_type,karte_id,fetch_state,is_archived) "
                         "VALUES(?,?,?,?,?,0)", (project, name or f"合成 {project}", kind, chart or 900 + project, state))
        if age is not None:
            store.db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts,body_text,body_state,content_hash,"
                             "first_seen) VALUES(?,?,?,'合成','full',?,?)",
                             (project * 10, project, now - age * DAY, "ab" * 32, now - 5 * DAY))

    def read(allowed=None):
        store.db.commit()
        snapshot = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
        server = SimpleNamespace(homecare=office.path, homecare_registry=REGISTRY, snapshot=snapshot, allowed=allowed,
                                 read_only=False, route_settings=None)
        server.patient_import = local_chat_homecare.PatientImport(server)
        local_chat_homecare.refresh_import(server)
        return local_chat_homecare.answer(server, "GET", "link-candidates", "")

    yield SimpleNamespace(add=add, read=read, store=store, generated_at=now)
    store.close()


def listed(result):
    return [row["project_id"] for row in result["quiet"]["rooms"]]


def test_exact_quiet_threshold_includes_sixty_days_without_rounding(office, quiet):
    for project, days in enumerate((59, 60, 61), start=1):
        quiet.add(project, age=days)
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
