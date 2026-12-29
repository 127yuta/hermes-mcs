"""Visit qualifications and checklists follow the owning occupation, even after reconfiguration. Synthetic only."""
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

import homecare_api as api
from homecare_modules import Registry
import homecare_records as records
import homecare_store as store
import homecare_visits as visits
from pharmacy_module import MODULE as PHARMACY
from test_homecare_composition import first_staff, nursing_module, patient


DAY = "2026-11-24"
KIND = "nursing.home_visit"
NURSING = replace(nursing_module(), companion_requires={KIND: ("nursing.nurse",)})


def _write(db, registry, op, actor, *, signed_in=True, **body):
    context = {"staff_id": actor, "auth_method": "session"} if signed_in else {"auth_method": "none"}
    return api.write(db, op, {"actor": actor, **body}, registry=registry, allowed=None, actor_context=context)["record"]


def _plan(db, registry, actor, pid, kind, **options):
    values = {"kind": kind, "visit_date": DAY, "staff_id": actor, "patient_id": pid}
    return _write(db, registry, "visit.create", actor, values=values, **options)


@pytest.mark.parametrize("owner,other,kind,qualification", [
    (NURSING, PHARMACY, KIND, "nursing.nurse"),
    (PHARMACY, NURSING, "pharmacy.home_visit", "pharmacy.pharmacist"),
])
def test_existing_visits_keep_their_clinical_requirements_after_disabling(db, owner, other, kind, qualification):
    enabled = Registry([owner, other])
    disabled = Registry([other], bundled=enabled.bundled)
    lead = first_staff(db, enabled, (qualification,), "合成 主担当")["staff_id"]
    mate = first_staff(db, enabled, (qualification,), "合成 同行")["staff_id"]
    clerk = first_staff(db, enabled, ("core.clerk",), "合成 事務")["staff_id"]
    pid = patient(db, enabled, lead)["patient_id"]
    planned = _plan(db, enabled, lead, pid, kind)

    def update(row, actor, *, signed_in=True, **values):
        return _write(db, disabled, "visit.update", actor, signed_in=signed_in, id=row["visit_id"],
                      expected_version=row["version"], values=values)

    assert "known_done_requires" not in enabled.describe()
    description = disabled.describe()
    assert kind not in description["visit_kinds"]
    assert kind not in description["done_requires"]
    assert description["known_done_requires"] == enabled.describe()["done_requires"]
    assert description["known_done_requires"][kind] == [qualification]
    with pytest.raises(records.InvalidFields):
        _plan(db, disabled, lead, pid, kind)
    planned = update(planned, clerk, note="合成の申し送り")
    with pytest.raises(ValueError, match="auth_required"):
        update(planned, lead, status="done", signed_in=False)
    with pytest.raises(ValueError, match="visit_not_qualified"):
        update(planned, clerk, status="done")
    with pytest.raises(ValueError, match="visit_not_qualified"):
        update(planned, lead, status="done", staff_id=clerk)
    if owner.companion_requires:
        with pytest.raises(ValueError, match="visit_not_qualified"):
            update(planned, lead, status="done", companions=[{"staff_id": clerk}])
    done = update(planned, lead, status="done", companions=[{"staff_id": mate}])
    assert done["companions"][0]["staff_id"] == mate
    if owner.companion_requires:
        with pytest.raises(ValueError, match="visit_not_qualified"):
            update(done, lead, companions=[{"staff_id": clerk}])
    for values in ({"note": "合成の訂正"}, {"status": "cancelled"}, {"kind": "core.other"}):
        with pytest.raises(ValueError, match="visit_not_qualified"):
            update(done, clerk, **values)
    with pytest.raises(ValueError, match="auth_required"):
        update(done, lead, status="cancelled", signed_in=False)
    assert update(done, lead, status="cancelled")["status"] == "cancelled"


def _nursing_with_tasks(*, include_other=False):
    def attach(db, items):
        for row in items:
            assert row["kind"] == KIND or include_other and row["kind"] == "core.other"
            row["visit_tasks"] = {"synthetic": True}

    tasks = SimpleNamespace(attach=attach, INCLUDE_CORE_OTHER=include_other,
                            at_creation=lambda db, visit, values, *, actor: {"synthetic": True},
                            before_change=lambda db, before, after, *, enabled: None)
    return replace(NURSING, api=SimpleNamespace(visit_tasks=tasks))


def _pages(db, registry, pid):
    for route, params, key in (("schedule", {"date": DAY}, "visits"), ("visits", {"date": DAY}, "items"),
                               ("visits", {"patient": pid}, "items")):
        yield {row["kind"]: row for row in api.read(db, route, params, registry=registry)[key]}


@pytest.mark.parametrize("reverse", [False, True])
def test_each_task_provider_gets_only_its_own_appointments_in_either_order(db, reverse):
    modules = [_nursing_with_tasks(), PHARMACY]
    registry = Registry(modules[::-1] if reverse else modules)
    actor = first_staff(db, registry, ("core.clerk",), "合成 事務")["staff_id"]
    pid = patient(db, registry, actor)["patient_id"]
    nursing = _plan(db, registry, actor, pid, KIND, visit_tasks={"module": "nursing", "values": {}})
    assert nursing["visit_tasks"] == {"synthetic": True}
    _plan(db, registry, actor, pid, "pharmacy.task.collection")
    _plan(db, registry, actor, pid, "core.other",
          visit_tasks={"module": "pharmacy", "values": {"paperwork": "pending"}})
    for page in _pages(db, registry, pid):
        assert page[KIND]["visit_tasks"] == {"synthetic": True}
        assert page["pharmacy.task.collection"]["visit_tasks"]["collection"] == "pending"
        assert page["core.other"]["visit_tasks"]["paperwork"] == "pending"
    for active in modules:
        fewer = Registry([active], bundled=modules)
        for page in _pages(db, fewer, pid):
            assert ("visit_tasks" in page[KIND]) == (active is not PHARMACY)
            for kind in ("core.other", "pharmacy.task.collection"):
                assert ("visit_tasks" in page[kind]) == (active is PHARMACY)


def test_one_occupation_can_offer_tasks_without_pharmacy_tables(tmp_path):
    nursing = _nursing_with_tasks(include_other=True)
    with pytest.raises(ValueError, match=r"two modules own tasks for core\.other"):
        Registry([nursing, PHARMACY])
    registry = Registry([nursing], bundled=[PHARMACY])
    with closing(store.connect(tmp_path / "nursing.db", registry.modules)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_visit_tasks'").fetchone()
        actor = first_staff(db, registry, ("nursing.nurse",), "合成 看護")["staff_id"]
        pid = patient(db, registry, actor)["patient_id"]
        for kind in (KIND, "core.other"):
            _plan(db, registry, actor, pid, kind)
        for page in _pages(db, registry, pid):
            assert set(page) == {KIND, "core.other"}
            assert all(row["visit_tasks"] == {"synthetic": True} for row in page.values())


def test_other_appointments_do_not_acquire_pharmacy_work_or_default_billing(db):
    registry = Registry([PHARMACY, NURSING])
    actor = first_staff(db, registry, ("core.clerk",), "合成 事務")["staff_id"]
    pid = patient(db, registry, actor)["patient_id"]
    request = {"module": "pharmacy", "values": {"collection": "pending"}}
    with pytest.raises(records.InvalidFields) as refused:
        _plan(db, registry, actor, pid, KIND, visit_tasks=request)
    assert refused.value.fields == ["visit_tasks"]
    assert not db.execute("SELECT 1 FROM visits").fetchone()
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='visit.create'").fetchone()
    row = _plan(db, registry, actor, pid, KIND)
    vid = row["visit_id"]
    for page in _pages(db, registry, pid):
        assert "visit_tasks" not in page[KIND]
    with pytest.raises(ValueError, match="invalid_visit_kind"):
        api.read(db, "pharmacy/visit-tasks", {"visit": vid}, registry=registry)
    with pytest.raises(ValueError, match="invalid_visit_kind"):
        _write(db, registry, "pharmacy/visit-tasks.save", actor, id=vid, expected_version=row["version"],
               values=request["values"])
    assert not db.execute("SELECT 1 FROM pharmacy_visit_tasks").fetchone()
    assert visits.visit(db, vid) == row


def test_a_legacy_payment_stays_available_for_settlement_but_cannot_grow_new_work(db):
    registry = Registry([NURSING, PHARMACY])
    actor = first_staff(db, registry, ("core.clerk",), "合成 事務")["staff_id"]
    pid = patient(db, registry, actor)["patient_id"]
    visit = _plan(db, registry, actor, pid, "core.other",
                  visit_tasks={"module": "pharmacy", "values": {"collection": "pending", "method": "cash"}})
    vid = visit["visit_id"]
    with pytest.raises(records.InvalidFields) as refused:
        _write(db, registry, "visit.update", actor, id=vid, expected_version=1, values={"kind": KIND})
    assert refused.value.fields == ["kind"]
    # Reproduce an old ledger where an appointment changed occupation with a pending collection.
    db.execute("UPDATE visits SET kind=? WHERE visit_id=?", (KIND, vid))
    for page in _pages(db, registry, pid):
        assert "visit_tasks" not in page[KIND]
    pending = api.read(db, "pharmacy/outstanding-visits", {"through": DAY}, registry=registry)
    assert [item["visit_id"] for item in pending["items"]] == [vid]
    with pytest.raises(ValueError, match="invalid_visit_kind"):
        _write(db, registry, "pharmacy/visit-tasks.save", actor, id=vid, expected_version=1,
               values={"prescription": "pending"})
    seen = api.read(db, "pharmacy/visit-tasks", {"visit": vid}, registry=registry)
    paid = _write(db, registry, "pharmacy/visit-tasks.save", actor, id=vid, expected_version=seen["version"],
                  expected_review=seen["visit_tasks"]["billing"]["revision"], values={"collection": "collected"})
    assert paid["visit_tasks"]["collection"] == "collected"
    history = api.read(db, "pharmacy/visit-tasks", {"visit": vid}, registry=registry)
    assert [row["collection"] for row in history["items"]] == ["collected", "pending"]
    disabled = Registry([NURSING], bundled=registry.bundled)
    with pytest.raises(ValueError, match="visit_settled"):
        _write(db, disabled, "visit.update", actor, id=vid, expected_version=paid["version"],
               values={"status": "cancelled"})
