"""Who may run each position, route and map operation (#1152). Synthetic temporary ledger; nothing is sent."""
from contextlib import closing
from datetime import datetime
import json
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_links as links
import homecare_map_downloads as map_downloads
import homecare_records as records
import homecare_route as route
import homecare_settings
import homecare_store
import homecare_team as team
import homecare_visits as visits
from homecare_testkit import REGISTRY, confirm_place, first_staff, patient, staff

DAY = "2026-12-21"
OFFICE, HOME = [135.0, 34.0], [135.01, 34.0]
NO_SESSION = {"staff_id": None, "resident": False, "auth_method": "none"}


@pytest.fixture
def world(db, tmp_path, monkeypatch):
    now = datetime.fromisoformat(DAY + "T07:30:00+09:00")
    monkeypatch.setattr(visits, "site_now", lambda: now)
    admin = first_staff(db)["staff_id"]
    pharmacist, other_admin, clerk = [
        staff(db, admin, name=name, codes=(code,), **extra)["staff_id"] for name, code, extra in (
            ("合成 担当", "pharmacy.pharmacist", {}), ("合成 管理者2", "core.clerk", {"admin": True}),
            ("合成 事務", "core.clerk", {}))]
    patients = []
    for name, room in (("合成 中", 11), ("合成 外", 12)):
        pid = patient(db, admin, name=name, address=f"合成市{room}")["patient_id"]
        links.link(db, pid, room, actor=admin)
        confirm_place(db, admin, f"p-{pid}", DAY, HOME)
        patients.append(pid)
    path = tmp_path / "route.json"
    path.write_text(json.dumps({"mode": "local", "origin": OFFICE}))
    path.chmod(0o600)
    with closing(map_downloads.MapDownloads(tmp_path / "homecare.db", REGISTRY)) as manager:
        yield SimpleNamespace(db=db, admin=admin, pharmacist=pharmacist, other_admin=other_admin, clerk=clerk,
                              inside=patients[0], outside=patients[1], settings=route.RouteSettings(path),
                              manager=manager)


def _call(w, op, body, *, actor, allowed=None, context=None):
    return homecare_api.write(w.db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed,
                              route_settings=w.settings, map_downloads=w.manager, actor_context=context)


def _place(w, pid):
    return {"date": DAY, "population": "patients", "target": f"p-{pid}"}


def _save_place(w, pid):
    shown = _call(w, "route.location", _place(w, pid), actor=w.admin)
    return {**_place(w, pid), "position": HOME, "purpose": "entrance", "confirmed": True,
            "expected_version": shown["version"]}


def _suggest(w, pid):
    return {"staff": w.pharmacist, "date": DAY, "module": "pharmacy", "urgent_patient_id": pid,
            "options": {"mode": "estimate"}}


def _apply(w, pid):
    body = _suggest(w, pid)
    shown = _call(w, "route.suggest", body, actor=w.pharmacist)
    return {**body, "review": shown["review"], "as_of": shown["as_of"], "confirmed": True}


def _preview(w, pid):
    return {"staff": w.pharmacist, "day": DAY, "kind": "pharmacy.home_visit", "patient_ids": [pid]}


def _confirm(w, pid):
    return {"proposal": _call(w, "visit-proposal.preview", _preview(w, pid), actor=w.pharmacist)["proposal"]}


def _day(w, _pid):
    return {"date": DAY, "staff": w.pharmacist}


# One request per operation. A new operation in these families has to be added here.
QUALIFIED = {  # staff who visit, and administrators
    "route.map": _day, "route.background": lambda w, _pid: {"generation": 1, "bounds": [134, 33, 136, 35]},
    "route.location": _place, "route.location.save": _save_place,
    "route.plan": lambda w, pid: {**_day(w, pid), "options": {"mode": "manual"}},
    "route.candidates": lambda w, pid: {**_day(w, pid), "module": "pharmacy"},
    "route.suggest": _suggest, "route.apply": _apply,
    "visit-proposal.preview": _preview, "visit-proposal.confirm": _confirm}
ADMIN = {  # the office's map, by an administrator of an unrestricted launch
    "map.download": lambda w, _pid: {"revision": "0", "confirmed": True, "radius": 25},
    "map.restore": lambda w, _pid: {"revision": "0", "confirmed": True, "update_id": 1},
    "map.cancel": lambda w, _pid: {"update_id": 1}}
OPERATIONS = {**QUALIFIED, **ADMIN}
# These name no patient in the request: a restricted launch leaves the others out of the answer instead.
LEFT_OUT = {"route.map": "p-{outside}", "route.plan": "合成 外", "route.candidates": "合成 外"}
NO_PATIENT = {"route.background"}  # public map lines only
# There is no map in the synthetic office, so these get past the permission and stop there.
NO_MAP = {"route.background", *ADMIN}


def _refused(w, op, body, code, **launch):
    before = list(w.db.iterdump())
    with pytest.raises(ValueError, match=f"^{code}$"):
        _call(w, op, body, **launch)
    assert list(w.db.iterdump()) == before, "拒否した操作は監査も含めて台帳を変えない"


def test_every_position_route_and_map_operation_is_in_the_table():
    declared = {op for op in homecare_api.WRITES if op.partition(".")[0] in ("route", "map", "visit-proposal")}
    assert declared == set(OPERATIONS)


@pytest.mark.parametrize("op", OPERATIONS)
def test_only_an_entitled_actor_of_a_writable_launch_passes(world, op):
    w = world
    entitled = w.admin if op in ADMIN else w.pharmacist
    body, code = OPERATIONS[op](w, w.inside), "admin_required" if op in ADMIN else "not_qualified"
    _refused(w, op, body, code, actor=w.clerk)
    if op in ADMIN:
        _refused(w, op, body, code, actor=w.pharmacist)
    with homecare_store.transaction(w.db):
        homecare_settings.update_tx(w.db, REGISTRY, w.admin, [
            {"key": "core.security.normal_mode_write_level", "value": "read_only", "expected_version": 0}],
            reason="合成", admin=True, resident=True)
    _refused(w, op, body, "auth_required", actor=entitled, context=NO_SESSION)
    # The same request passes from a signed-in launch, so each refusal above is about the permission alone.
    session = {"staff_id": entitled, "resident": True, "auth_method": "session"}
    if op in NO_MAP:
        with pytest.raises(ValueError, match="^(version_conflict|route_unavailable)$"):
            _call(w, op, body, actor=entitled, context=session)
    else:
        assert _call(w, op, body, actor=entitled, context=session)


@pytest.mark.parametrize("op", OPERATIONS)
def test_a_right_taken_away_after_the_screen_opened_stops_the_request(world, op):
    w = world
    entitled = w.admin if op in ADMIN else w.pharmacist
    body = OPERATIONS[op](w, w.inside)
    change = {"admin": False} if op in ADMIN else {"qualifications": ["core.clerk"]}
    records.update(w.db, "staff", entitled, change, actor=w.other_admin, registry=REGISTRY,
                   expected_version=records.get(w.db, "staff", entitled)["version"])
    _refused(w, op, body, "admin_required" if op in ADMIN else "not_qualified", actor=entitled)


@pytest.mark.parametrize("op", sorted(OPERATIONS.keys() - LEFT_OUT.keys() - NO_PATIENT))
def test_a_restricted_launch_refuses_a_patient_outside_it(world, op):
    w = world
    _refused(w, op, OPERATIONS[op](w, w.outside), "project_not_allowed",
             actor=w.admin if op in ADMIN else w.pharmacist, allowed={11})


@pytest.mark.parametrize("op", LEFT_OUT)
def test_a_restricted_launch_leaves_the_patients_outside_it_out_of_the_answer(world, op):
    w = world
    for pid in (w.inside, w.outside):
        team.assign(w.db, REGISTRY, pid, w.pharmacist, "pharmacy.primary_pharmacist", expected_assignments=[],
                    actor=w.admin)
        visits.create(w.db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "visit_date": DAY,
                                       "staff_id": None if op == "route.candidates" else w.pharmacist}, actor=w.admin)
    outside = LEFT_OUT[op].format(outside=w.outside)
    body = OPERATIONS[op](w, w.inside)
    assert outside in str(_call(w, op, body, actor=w.pharmacist))
    assert outside not in str(_call(w, op, body, actor=w.pharmacist, allowed={11}))
