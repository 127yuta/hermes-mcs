"""Scope privacy of the patient-read MCS channel shape and the staff-offboarding read (synthetic only)."""
import pytest

import homecare_api
import homecare_links as links

import homecare_testkit

REGISTRY = homecare_testkit.REGISTRY
ROOMS = [{"project_id": 11, "patient_name": "合成 花子", "project_type": "patient"},
         {"project_id": 13, "patient_name": "見本ホーム", "project_type": "group"}]


@pytest.fixture
def db(tmp_path):
    connection = homecare_testkit.connect(tmp_path / "homecare.db")
    yield connection
    connection.close()


def _read(db, route, params, *, allowed=None):
    return homecare_api.read(db, route, params, registry=REGISTRY, mcs_patients=lambda: ROOMS, allowed=allowed)


def test_out_of_scope_group_room_never_leaks_its_resident_count(db):
    """Finding: the patient read counted residents of a hidden room — a cross-patient aggregate of that room."""
    me = homecare_testkit.first_staff(db)["staff_id"]
    one = homecare_testkit.patient(db, me)["patient_id"]
    two = homecare_testkit.patient(db, me, name="合成 太郎", kana="ゴウセイ タロウ")["patient_id"]
    for patient in (one, two):
        links.link(db, patient, 13, actor=me, kind="facility_group")
    # The launch scope hides room 13 entirely: no aggregate of its residents may be built.
    scoped = _read(db, "patient", {"patient": str(one)}, allowed={11})["mcs"]
    assert scoped["project_id"] is None
    assert "residents" not in scoped
    assert scoped.get("out_of_scope") is True
    # Inside the launch scope the same room still reports its sharing.
    visible = _read(db, "patient", {"patient": str(one)}, allowed=None)["mcs"]
    assert visible["kind"] == "facility_group" and visible["residents"] == 2


def test_in_scope_but_snapshotless_group_room_still_counts(db):
    """A room inside the launch scope is the viewer's own scope even when the snapshot lacks it."""
    me = homecare_testkit.first_staff(db)["staff_id"]
    one = homecare_testkit.patient(db, me)["patient_id"]
    two = homecare_testkit.patient(db, me, name="合成 太郎", kana="ゴウセイ タロウ")["patient_id"]
    for patient in (one, two):
        links.link(db, patient, 13, actor=me, kind="facility_group")
    answer = homecare_api.read(db, "patient", {"patient": str(one)}, registry=REGISTRY,
                               mcs_patients=lambda: [], allowed={13})["mcs"]
    assert answer["residents"] == 2


def test_staff_offboarding_requires_an_admin_actor(db):
    """Finding: the offboarding read aggregates a staff member's remaining duties; it is an administrator read."""
    admin = homecare_testkit.first_staff(db)["staff_id"]
    member = homecare_testkit.staff(db, admin)["staff_id"]
    answer = _read(db, "staff-offboarding", {"actor": str(admin), "staff_id": str(member)})
    assert "upcoming_visits" in answer
    for actor, target in ((member, member), (member, admin)):
        with pytest.raises(ValueError, match="admin_required"):
            _read(db, "staff-offboarding", {"actor": str(actor), "staff_id": str(target)})
