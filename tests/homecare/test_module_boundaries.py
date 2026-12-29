"""The core owns launch scope even when a synthetic occupation implements no checks (#1713)."""
from dataclasses import replace
from types import ModuleType, SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
from homecare_modules import Module, Registry
import homecare_registry as routes
from homecare_store import transaction
from module_testkit import all_modules, first_staff, nursing_module, patient, route_tables
import pharmacy_api


@pytest.fixture
def people(db):
    registry = all_modules()
    actor = first_staff(db, registry, ["pharmacy.pharmacist"], "合成職員")["staff_id"]
    inside, outside = (patient(db, registry, actor)["patient_id"] for _ in range(2))
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    return actor, inside, outside


def test_empty_module_only_needs_a_catalog_entry(db, monkeypatch):
    monkeypatch.setitem(homecare_catalog.AVAILABLE, "example", Module("example", "合成職種"))
    registry = all_modules()
    meta = homecare_api.read(db, "meta", {}, registry=registry, allowed=set())
    assert {"name": "example", "label": "合成職種"} in meta["modules"]
    with pytest.raises(ValueError, match="^bad_request$"):
        homecare_api.read(db, "example/unknown", {}, registry=registry, allowed=set())
    with pytest.raises(ValueError, match="^bad_request$"):
        homecare_api.write(db, "example/unknown", {}, registry=registry, allowed=set())


@pytest.mark.parametrize("direct", [False, True])
def test_pharmacy_unknown_route_precedes_scope_and_scope_precedes_handler(db, people, direct):
    actor, _, outside = people
    registry = all_modules()

    def read(route):
        params = {"patient": outside}
        if direct:
            return pharmacy_api.read(db, route, params, registry=registry, allowed={11})
        return homecare_api.read(db, "pharmacy/" + route, params, registry=registry, allowed={11})

    def write(op, body):
        if direct:
            return pharmacy_api.write(db, op, body, actor=actor, registry=registry, allowed={11})
        return homecare_api.write(db, "pharmacy/" + op, body, registry=registry, allowed={11})

    with pytest.raises(ValueError, match="^bad_request$"):
        read("absent")
    with pytest.raises(ValueError, match="^bad_request$"):
        write("absent", {"patient_id": outside})
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        read("prescriptions")
    for op, body in (("coverage.create", {"values": {"patient_id": outside}}),
                     ("source.merge", {}), ("building.confirm", {"patient_b": outside}),
                     ("round.record", {"record": 999999}), ("outcome.record", {"record_id": 999999})):
        with pytest.raises(ValueError, match="^project_not_allowed$"):
            write(op, body)


def test_every_module_write_rejects_a_direct_reference_outside_the_launch(db, people):
    actor, _, outside = people
    registry = all_modules()
    before = db.total_changes
    for prefix, api in route_tables(registry):
        if not prefix:
            continue
        for op in getattr(api, "WRITES", {}):
            with pytest.raises(ValueError, match="^project_not_allowed$"):
                homecare_api.write(db, prefix + op, {"actor": actor, "patient_id": outside},
                                   registry=registry, allowed={11})
    assert db.total_changes == before


def test_scope_references_are_typed_and_indexed_only_from_route_declarations():
    for _, api in route_tables(all_modules()):
        if hasattr(api, "_WRITE_ROW_REFS"):
            assert routes.row_references(api.WRITES) == api._WRITE_ROW_REFS
    with pytest.raises(ValueError, match="snapshot"):
        routes.write(print, level="nonclinical_write", snapshot=True)
    with pytest.raises(ValueError, match="row reference"):
        routes.write(print, level="nonclinical_write", row_refs=("id", "patients", "patient_id", False))
    with pytest.raises(ValueError, match="row reference"):
        routes.read(print, subject="patient", row_refs=(("id", "patients", "patient_id", "no"),))


def test_module_permission_level_precedes_scope(db, people):
    _, _, outside = people
    with pytest.raises(ValueError, match="^auth_required$"):
        homecare_api.write(db, "pharmacy/round.record", {"patient": outside}, registry=all_modules(),
                           allowed={11}, actor_context={"auth_method": "normal"})


def test_no_module_context_opens_before_scope_is_checked(db, people, monkeypatch):
    _, _, outside = people

    def fail(db, op, ctx):
        pytest.fail("the module was reached before checking scope")

    monkeypatch.setattr(pharmacy_api, "ROUTES", replace(pharmacy_api.ROUTES, write_context=fail))
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        homecare_api.write(db, "pharmacy/prescription.create", {"patient": outside},
                           registry=all_modules(), allowed={11})


def test_pharmacy_preview_and_consumption_remain_at_the_outer_boundary(db, people, monkeypatch):
    actor, inside, _ = people
    used = []
    monkeypatch.setattr(pharmacy_api.read_session, "consume", lambda key: used.append((key, db.in_transaction)))

    def handle(db, body, op, ctx):
        assert db.in_transaction
        ctx.confirmed_reads.add("synthetic")
        return op

    def request(op):
        monkeypatch.setitem(pharmacy_api.WRITES[op], "handler", handle)
        return homecare_api.write(db, "pharmacy/" + op, {"patient_id": inside, "actor": actor},
                                  registry=all_modules(), allowed={11})

    assert request("prescription.preview") == "prescription.preview"
    with transaction(db):
        assert request("prescription.create") == "prescription.create"
    assert not used
    assert request("prescription.create") == "prescription.create"
    assert used == [("synthetic", False)]


@pytest.mark.parametrize("direct", [False, True])
def test_transcript_decision_receives_the_session_only_after_scope_validation(db, people, monkeypatch, direct):
    actor, inside, outside = people
    session = {"staff_id": actor, "resident": True, "auth_method": "session"}
    op = "transcript_candidate.decide"
    observed = []

    def handle(db, body, name, ctx):
        observed.append((name, ctx.actor_context, ctx.staff_id, ctx.allowed, db.in_transaction))

    def call(patient):
        body = {"actor": actor, "patient": patient}
        if direct:
            return pharmacy_api.write(db, op, body, actor=actor, registry=all_modules(), staff_id=actor,
                                      actor_context=session, allowed={11})
        return homecare_api.write(db, "pharmacy/" + op, body, registry=all_modules(), actor_context=session,
                                  allowed={11})

    monkeypatch.setitem(pharmacy_api.WRITES[op], "handler", handle)
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        call(outside)
    assert not observed
    call(inside)
    assert observed == [(op, session, actor, {11}, True)]


def test_scope_is_enforced_before_a_module_without_checks_runs(db, people):
    actor, inside, outside = people
    seen = []

    def run(db, name, values, **context):
        seen.append((name, db.in_transaction, context["allowed"]))
        return {"ok": True}

    refs = (("id", "patients", "patient_id", False),)
    api = SimpleNamespace(
        read=run, write=run,
        READS={"note": routes.read(run, subject="patient", row_refs=refs)},
        WRITES={"save": routes.write(run, level="nonclinical_write", row_refs=refs)})
    registry = Registry([*all_modules().modules[1:], replace(nursing_module(), api=api)])

    def get(params):
        return homecare_api.read(db, "nursing/note", params, registry=registry, allowed={11})

    def post(body):
        return homecare_api.write(db, "nursing/save", {"actor": actor, **body}, registry=registry, allowed={11})

    for request in (get, post):
        for params in ({"patient": outside}, {"patient_id": outside}, {"id": str(outside)}, {"id": 999999}):
            with pytest.raises(ValueError, match="^project_not_allowed$"):
                request(params)
    for values in ({"patient_id": outside}, {"patient_ids": [inside, outside]}):
        with pytest.raises(ValueError, match="^project_not_allowed$"):
            post({"values": values})
    assert not seen
    assert get({"id": inside}) == post({"patient": inside}) == {"ok": True}
    assert seen == [("note", True, {11}), ("save", True, {11})]


def test_legacy_module_without_read_table_still_checks_scope(db, people):
    _, _, outside = people
    registry = Registry([nursing_module()])
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        homecare_api.read(db, "nursing/ping", {"patient": outside}, registry=registry, allowed={11})


@pytest.mark.parametrize("enabled", [True, False])
def test_registry_rejects_core_only_subject_and_foreign_audit_kinds(enabled):
    def register(module):
        return Registry([module] if enabled else [], bundled=[module])

    module = nursing_module()
    module.api.READS = {"note": routes.read(module.api.read, subject="self")}
    with pytest.raises(ValueError, match="self"):
        register(module)
    module = nursing_module()
    # Even a mutable declaration changed after Module construction must be checked at startup.
    module.audit_kinds["other.note.create"] = "合成記録の作成"
    with pytest.raises(ValueError, match="namespace"):
        register(module)


@pytest.mark.parametrize("name, hook", [
    ("visit_prescription_exists", lambda db, patient_id: True),
    ("search_providers", False),
    ("restrict_search", lambda db, rows: rows),
    ("offboarding_work_items", lambda db, staff_id, *, required: []),
    ("schedule_progress", lambda db, items: {}),
    ("brief_supplement", lambda db, ctx, patient, channel, data: None),
])
def test_malformed_optional_callback_cannot_reach_dispatch(name, hook):
    module = nursing_module()
    setattr(module.api, name, hook)
    with pytest.raises(ValueError, match=name):
        Registry([module])


def test_registry_catches_misspelled_local_callbacks_but_allows_imports():
    api = ModuleType("nursing_api")
    api.helper = patient  # imported helper
    Registry([replace(nursing_module(), api=api)])

    def visit_presciption_exists(db, patient_id, prescription_id):
        return True

    visit_presciption_exists.__module__ = api.__name__
    api.visit_presciption_exists = visit_presciption_exists
    with pytest.raises(ValueError, match="visit_presciption_exists"):
        Registry([replace(nursing_module(), api=api)])
