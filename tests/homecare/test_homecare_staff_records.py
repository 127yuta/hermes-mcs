"""Synthetic staff directory, device logins, qualifications and care-team handovers."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_devices as devices
import homecare_duties
import homecare_identities
import homecare_modules
import homecare_records as records
import homecare_store
import homecare_team as team

import homecare_testkit
from homecare_testkit import REGISTRY, first_staff, patient, staff


def test_only_the_first_staff_member_needs_no_actor_and_becomes_administrator(db):
    me = first_staff(db, tailscale_login="Synthetic@Example.invalid")
    assert me["tailscale_login"] == "synthetic@example.invalid" and me["admin"] == 1
    assert me["qualifications"] == ["pharmacy.pharmacist"]
    with pytest.raises(ValueError, match="actor_required"):
        staff(db, None)
    clerk = staff(db, me["staff_id"])
    assert clerk["admin"] == 0
    with pytest.raises(ValueError, match="admin_required"):
        staff(db, clerk["staff_id"], name="合成 三人目")
    with pytest.raises(ValueError, match="actor_required"):
        patient(db, None)
    patient(db, clerk["staff_id"])
    events = db.execute("SELECT actor_staff_id, kind FROM audit_events ORDER BY event_id").fetchall()
    assert [tuple(row) for row in events] == [(me["staff_id"], "staff.create"), (me["staff_id"], "staff.create"),
                                             (clerk["staff_id"], "patient.create")]


def test_staff_directory_only_discloses_logins_to_their_owner_and_admins(db):
    admin = first_staff(db, tailscale_login="admin@example.invalid")["staff_id"]
    member = staff(db, admin, tailscale_login="member@example.invalid")["staff_id"]
    unregistered = staff(db, admin)["staff_id"]
    retired = staff(db, admin, active=False, tailscale_login="retired@example.invalid")["staff_id"]

    def directory(params):
        rows = homecare_api.read(db, "staff", params, registry=REGISTRY)["items"]
        return {row["staff_id"]: row for row in rows}

    limited = directory({"actor": str(member)})
    assert limited[member]["tailscale_login"] == "member@example.invalid"
    assert "tailscale_login" not in limited[admin] and limited[admin]["name"]
    assert "tailscale_login" not in limited[retired] and "tailscale_login" not in limited[unregistered]
    assert directory({"actor": unregistered})[unregistered]["tailscale_login"] is None
    for params in ({"actor": str(admin)}, {}, {"actor": ""}):
        full = directory(params)
        assert full[admin]["tailscale_login"] == "admin@example.invalid"
        assert full[member]["tailscale_login"] == "member@example.invalid"
        assert full[retired]["tailscale_login"] == "retired@example.invalid"
        assert full[unregistered]["tailscale_login"] is None
    for actor in (retired, 99999):
        with pytest.raises(ValueError, match="^actor_required$"):
            directory({"actor": actor})
    for actor in (True, "0", "bad", str(2**63)):
        with pytest.raises(ValueError, match="^bad_request$"):
            directory({"actor": actor})
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        homecare_api.read(db, "staff", {"actor": "bad", "patient": "123"}, registry=REGISTRY, allowed=set())


def test_staff_directory_keeps_each_members_codes_identity_history_and_open_duties(db):
    admin = first_staff(db, name="合成 A", kana="イ", qualifications=[])["staff_id"]
    member = staff(db, admin, "合成 B", kana="ア", codes=("pharmacy.pharmacist", "core.clerk"))["staff_id"]
    namesake = staff(db, admin, "合成 B", kana="ア", codes=())["staff_id"]
    first = staff(db, admin, "合成 A", kana="ア", codes=())["staff_id"]
    retired = staff(db, admin, "合成 元職員")["staff_id"]

    link = homecare_identities.create(db, member, "mcs_sender", "77", actor=admin)
    ended = homecare_identities.end(db, link["identity_id"], actor=admin)
    moved = homecare_identities.create(db, retired, "mcs_sender", "77", actor=admin)
    current = homecare_identities.create(db, member, "mcs_sender", "88", actor=admin)
    overnight = homecare_duties.create(db, member, 1380, 75, actor=admin)
    removed = homecare_duties.create(db, member, 480, 600, actor=admin)
    homecare_duties.end(db, removed["duty_id"], actor=admin)
    other = homecare_duties.create(db, retired, 120, 480, actor=admin)
    overlap = homecare_duties.create(db, member, 5, 60, actor=admin)
    records.update(db, "staff", retired, {"active": False}, expected_version=1, actor=admin, registry=REGISTRY)

    db.execute("PRAGMA reverse_unordered_selects=ON")
    items = homecare_api.read(db, "staff", {"actor": member}, registry=homecare_modules.Registry([]),
                              allowed=set())["items"]
    assert [row["staff_id"] for row in items] == [first, member, namesake, admin, retired]
    assert [row["qualifications"] for row in items] == [[], ["core.clerk", "pharmacy.pharmacist"], [], [], ["core.clerk"]]
    assert [row["identities"] for row in items] == [[], [current, ended], [], [], [moved]]
    assert [row["duties"] for row in items] == [[], [overnight, overlap], [], [], [other]]
    assert all(type(row["active"]) is int and type(row["admin"]) is int for row in items)
    fields = ("qualifications", "identities", "duties")
    assert len({id(row[key]) for row in items for key in fields}) == len(items) * len(fields)


@pytest.mark.parametrize("size, expected", [(0, 1), (12, 5), (1001, 5)])
def test_staff_directory_query_count_does_not_grow_with_staff(db, size, expected):
    params = {}
    if size:
        first_staff(db)
        with homecare_store.transaction(db):
            db.executemany("INSERT INTO staff(staff_id,name,created_at,updated_at) VALUES(?,'合成 職員',1,1)",
                           ((i,) for i in range(2, size + 1)))
            db.execute("INSERT INTO staff_qualifications(staff_id,code) VALUES(?,'core.clerk')", (size,))
        params["actor"] = str(size)
    db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 1)
    queries = []
    db.set_trace_callback(queries.append)
    try:
        items = homecare_api.read(db, "staff", params, registry=REGISTRY)["items"]
    finally:
        db.set_trace_callback(None)
    assert sum(sql.lstrip().upper().startswith(("SELECT", "WITH")) for sql in queries) == expected
    assert len(items) == size
    if size:
        assert next(row for row in items if row["staff_id"] == size)["qualifications"] == ["core.clerk"]


def test_staff_directory_uses_one_snapshot_for_the_actor_and_related_rows(db, tmp_path):
    admin = first_staff(db)["staff_id"]
    member = staff(db, admin)["staff_id"]
    link = homecare_identities.create(db, member, "mcs_sender", "77", actor=admin)
    shift = homecare_duties.create(db, member, 600, 720, actor=admin)

    def retire(sql):
        if "staff_qualifications" in sql.lower():
            changes = {"active": False, "qualifications": [], "end_identities": True, "end_duties": True}
            records.update(writer, "staff", member, changes, expected_version=1, actor=admin, registry=REGISTRY)

    with closing(homecare_testkit.connect(tmp_path / "homecare.db")) as writer:
        db.set_trace_callback(retire)
        try:
            items = homecare_api.read(db, "staff", {"actor": member}, registry=REGISTRY)["items"]
        finally:
            db.set_trace_callback(None)
    old = next(row for row in items if row["staff_id"] == member)
    assert old["active"] == 1 and old["qualifications"] == ["core.clerk"]
    assert old["identities"] == [link] and old["duties"] == [shift]
    with pytest.raises(ValueError, match="^actor_required$"):
        homecare_api.read(db, "staff", {"actor": member}, registry=REGISTRY)
    latest = homecare_api.read(db, "staff", {"actor": admin}, registry=REGISTRY)["items"][-1]
    assert latest["staff_id"] == member and latest["active"] == 0
    assert latest["qualifications"] == latest["duties"] == []
    assert latest["identities"][0]["ended_by"] == admin


@pytest.mark.parametrize("codes", [["nursing.nurse"], ["core.clerk", "core.clerk"], "core.clerk", [1]])
def test_staff_need_known_distinct_qualifications(db, codes):
    with pytest.raises(records.InvalidFields) as error:
        first_staff(db, qualifications=codes)
    assert error.value.fields == ["qualifications"]


def test_qualifications_of_a_disabled_module_survive_an_update(tmp_path):
    path = tmp_path / "homecare.db"
    db = homecare_store.connect(path, REGISTRY.modules)
    me = first_staff(db)
    core_only = homecare_modules.Registry([])
    after = records.update(db, "staff", me["staff_id"], {"kana": "ゴウセイ"}, expected_version=1,
                           actor=me["staff_id"], registry=core_only)
    assert after["qualifications"] == ["pharmacy.pharmacist"]
    db.close()


def test_a_handover_seen_on_an_old_screen_is_refused_even_when_the_same_person_holds_the_role_again(db):
    me = first_staff(db)
    other = staff(db, me["staff_id"], name="合成 薬剤師二", codes=("pharmacy.pharmacist",))
    third = staff(db, me["staff_id"], name="合成 薬剤師三", codes=("pharmacy.pharmacist",))
    row, role = patient(db, me["staff_id"]), "pharmacy.primary_pharmacist"
    first = team.assign(db, REGISTRY, row["patient_id"], me["staff_id"], role, expected_assignments=[],
                        actor=me["staff_id"])
    second = team.assign(db, REGISTRY, row["patient_id"], other["staff_id"], role, expected_assignments=[first],
                         actor=me["staff_id"])
    again = team.assign(db, REGISTRY, row["patient_id"], me["staff_id"], role, expected_assignments=[second],
                        actor=me["staff_id"])
    with pytest.raises(homecare_store.Conflict, match="team_changed"):  # the old screen still shows the first A
        team.assign(db, REGISTRY, row["patient_id"], third["staff_id"], role, expected_assignments=[first],
                    actor=me["staff_id"])
    assert [member["assignment_id"] for member in team.current(db, row["patient_id"])] == [again]


@pytest.mark.parametrize("change", [{"active": False}, {"admin": False}, {"tailscale_login": "two@example.invalid"},
                                    {"tailscale_login": None}])
def test_staff_cannot_lock_themselves_out_and_logins_are_unique(db, change):
    me = first_staff(db, tailscale_login="one@example.invalid")
    with pytest.raises(records.InvalidFields) as error:
        records.update(db, "staff", me["staff_id"], change, expected_version=1, actor=me["staff_id"], registry=REGISTRY)
    assert error.value.fields == list(change)
    with pytest.raises(records.InvalidFields) as error:
        staff(db, me["staff_id"], tailscale_login="ONE@example.invalid")
    assert error.value.fields == ["tailscale_login"]


def _peer(login):
    return SimpleNamespace(key="d" * 64, owner="a" * 64, label="synthetic", login=login, personal_owner=False)


def test_a_lone_administrator_adds_a_first_login_then_reaches_resident_mode(db):
    me = first_staff(db)
    assert me["tailscale_login"] is None
    saved = records.update(db, "staff", me["staff_id"], {"tailscale_login": "Admin@example.invalid"},
                           expected_version=1, actor=me["staff_id"], registry=REGISTRY)
    assert saved["tailscale_login"] == "admin@example.invalid"
    peer = _peer("admin@example.invalid")
    devices.approve(db, peer, shared=False)
    assert devices.policy(db, peer).staff_id == me["staff_id"]


def test_a_personal_device_needs_an_active_staff_member_with_its_login(db):
    me = first_staff(db, tailscale_login="admin@example.invalid")
    member = staff(db, me["staff_id"], tailscale_login="member@example.invalid")
    peer, other = _peer("member@example.invalid"), _peer("other@example.invalid")
    with pytest.raises(ValueError, match="enrollment_login_mismatch"):
        devices.approve(db, other, shared=False)
    devices.approve(db, peer, shared=False)
    assert devices.policy(db, peer).staff_id == member["staff_id"]
    with pytest.raises(ValueError, match="device_not_approved"):  # the approved node under another login
        devices.policy(db, other)
    records.update(db, "staff", member["staff_id"], {"active": False}, expected_version=1, actor=me["staff_id"],
                   registry=REGISTRY)
    with pytest.raises(ValueError, match="device_not_approved"):
        devices.policy(db, peer)
    with pytest.raises(ValueError, match="enrollment_login_mismatch"):
        devices.approve(db, peer, shared=False)


def test_care_team_roles_need_the_declared_qualification_and_hand_over(db):
    me = first_staff(db)
    other = staff(db, me["staff_id"], name="合成 薬剤師二", codes=("pharmacy.pharmacist",))
    clerk = staff(db, me["staff_id"])
    row = patient(db, me["staff_id"])
    role = "pharmacy.primary_pharmacist"
    with pytest.raises(ValueError, match="not_qualified"):
        team.assign(db, REGISTRY, row["patient_id"], clerk["staff_id"], role, expected_assignments=[], actor=me["staff_id"])
    with pytest.raises(ValueError, match="role_not_allowed"):
        team.assign(db, REGISTRY, row["patient_id"], me["staff_id"], "nursing.primary_nurse", expected_assignments=[],
                    actor=me["staff_id"])
    team.assign(db, REGISTRY, row["patient_id"], me["staff_id"], role, expected_assignments=[], actor=me["staff_id"])
    with pytest.raises(homecare_store.Conflict, match="already_assigned"):
        team.assign(db, REGISTRY, row["patient_id"], me["staff_id"], role, expected_assignments=[], actor=me["staff_id"])
    with pytest.raises(homecare_store.Conflict, match="team_changed"):
        # The client still shows the role as empty, so it must not silently end the current holder.
        team.assign(db, REGISTRY, row["patient_id"], other["staff_id"], role, expected_assignments=[], actor=clerk["staff_id"])
    mine = [member["assignment_id"] for member in team.current(db, row["patient_id"])]
    team.assign(db, REGISTRY, row["patient_id"], other["staff_id"], role, expected_assignments=mine,
                actor=clerk["staff_id"])
    assert [member["staff_id"] for member in team.current(db, row["patient_id"])] == [other["staff_id"]]
    ended = db.execute("SELECT ended_by FROM care_team WHERE staff_id=?", (me["staff_id"],)).fetchone()
    assert ended["ended_by"] == clerk["staff_id"]
    team.end(db, REGISTRY, team.current(db, row["patient_id"])[0]["assignment_id"], actor=me["staff_id"])
    assert team.current(db, row["patient_id"]) == []
    kinds = [r["kind"] for r in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'care_team.%' ORDER BY rowid")]
    assert kinds == ["care_team.assign", "care_team.end", "care_team.assign", "care_team.end"]


@pytest.mark.parametrize("change", [{"active": False}, {"qualifications": ["core.clerk"]}])
def test_staff_holding_a_role_must_hand_it_over_before_leaving_or_losing_its_qualification(db, change):
    me = first_staff(db)
    other = staff(db, me["staff_id"], name="合成 薬剤師二", codes=("pharmacy.pharmacist",))
    row = patient(db, me["staff_id"])
    team.assign(db, REGISTRY, row["patient_id"], other["staff_id"], "pharmacy.primary_pharmacist",
                expected_assignments=[], actor=me["staff_id"])
    with pytest.raises(ValueError, match="still_assigned"):
        records.update(db, "staff", other["staff_id"], change, expected_version=1, actor=me["staff_id"],
                       registry=REGISTRY)
    assert records.get(db, "staff", other["staff_id"])["version"] == 1
    team.end(db, REGISTRY, team.current(db, row["patient_id"])[0]["assignment_id"], actor=me["staff_id"])
    records.update(db, "staff", other["staff_id"], change, expected_version=1, actor=me["staff_id"],
                   registry=REGISTRY)
