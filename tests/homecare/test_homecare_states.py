"""The declared state tables: only the listed changes are allowed, and every visit edit asks its table (#934)."""
import itertools
import json

import pytest

import homecare_catalog
import homecare_modules
import homecare_outputs
import homecare_records
import homecare_states as states
import homecare_store
import homecare_suggestions as suggestions
import homecare_visits as visits
import pharmacy_care_plans as plans
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as reports

REGISTRY = homecare_catalog.registry(["pharmacy"])
ALLOWED = {("core.suggestion", "pending", "adopted"), ("core.suggestion", "pending", "rejected"),
           ("core.visit", "planned", "done"), ("core.visit", "planned", "cancelled"),
           ("core.visit", "done", "planned"), ("core.visit", "done", "cancelled"),
           ("core.visit", "cancelled", "planned"), ("core.visit", "cancelled", "done"),
           ("core.document", "draft", "confirmed"), ("core.document", "draft", "discarded"),
           ("core.document", "confirmed", "correcting"), ("core.document", "correcting", "confirmed"),
           ("core.document_adaptation", "proposed", "approved"), ("core.document_adaptation", "proposed", "dismissed"),
           ("core.document_adaptation", "proposed", "expired"),
           ("pharmacy.prescription", "effective", "voided"), ("pharmacy.prescription", "voided", "effective"),
           ("pharmacy.visit_record", "draft", "confirmed"), ("pharmacy.report", "draft", "confirmed"),
           ("pharmacy.care_plan", "draft", "confirmed"), ("pharmacy.care_plan", "confirmed", "draft"),
           *(("pharmacy.inquiry", *change) for change in (
               ("draft", "sent"), ("draft", "withdrawn"), ("sent", "withdrawn"),
               ("sent", "reflected"), ("sent", "partial"), ("sent", "rejected"))),
           *(("pharmacy.episode", *change) for change in (
               ("planned", "departed"), ("planned", "cancelled"), ("departed", "onsite"), ("departed", "blocked"),
               ("departed", "cancelled"), ("onsite", "visit_finished"), ("onsite", "blocked"), ("blocked", "planned"),
               ("blocked", "cancelled"))),
           *(("pharmacy.work_item", *change) for change in (
               ("open", "in_progress"), ("open", "blocked"), ("open", "done"), ("open", "cancelled"),
               ("in_progress", "open"), ("in_progress", "blocked"), ("in_progress", "done"),
               ("in_progress", "cancelled"), ("blocked", "open"), ("blocked", "in_progress"),
               ("blocked", "cancelled")))}


def test_only_the_listed_changes_are_allowed():
    allowed = {(record, current, target) for record, table in REGISTRY.transitions.items()
               for current, target in itertools.product((*table, "unknown"), repeat=2)
               if states.allows(table, current, target)}
    assert allowed == ALLOWED


def test_the_browser_receives_the_same_changes_and_the_one_set_of_names():
    described = json.loads(json.dumps(REGISTRY.describe()))
    assert {(record, current, target) for record, table in described["transitions"].items()
            for current, targets in table.items() for target in targets} == ALLOWED
    # Targets follow the table's own order, so the answer does not change between processes.
    assert described["transitions"]["core.visit"] == {"planned": ["done", "cancelled"], "done": ["planned", "cancelled"],
                                                      "cancelled": ["planned", "done"]}
    labels = described["code_labels"]
    assert tuple(labels["core.visit.status"]) == visits.STATUSES
    assert labels["core.visit.status"] == homecare_outputs.STATUSES == {"planned": "予定", "done": "実施", "cancelled": "中止"}
    assert labels["pharmacy.prescription.void_kind"] == prescriptions.VOID_KINDS
    core_only = homecare_modules.Registry([]).describe()
    assert set(core_only["transitions"]) == set(states.CORE) and set(core_only["code_labels"]) == {"core.visit.status"}


def test_the_suggestion_table_names_the_states_the_screen_shows():
    assert set(states.SUGGESTION) == set(suggestions.STATUSES)


def test_a_module_adds_its_own_table_without_touching_the_core():
    table = {"draft": frozenset({"confirmed"}), "confirmed": frozenset()}
    nursing = homecare_modules.Module("nursing", "合成職種", transitions={"nursing.report": table})
    assert homecare_modules.Registry([nursing]).transitions == {**states.CORE, "nursing.report": table}


@pytest.mark.parametrize("name,table", [
    ("pharmacy.report", {"draft": frozenset()}),                 # another module's record
    ("nursing.report", {}),
    ("nursing.report", {"draft": frozenset({"confirmed"})}),     # a target the table does not list
    ("nursing.report", {"draft": frozenset({"draft"})}),
    ("nursing.report", {"draft": "draft"}),
])
def test_a_malformed_or_foreign_table_is_refused(name, table):
    with pytest.raises(ValueError, match="outside its namespace|malformed state table"):
        homecare_modules.Module("nursing", "合成職種", transitions={name: table})


@pytest.fixture
def planned(db):
    """An actor and a planned visit; the kind needs no qualification."""
    actor = homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=REGISTRY)["staff_id"]
    patient = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor,
                                      registry=REGISTRY)["patient_id"]
    return actor, visits.create(db, REGISTRY, {"patient_id": patient, "visit_date": "2026-06-01", "staff_id": actor,
                                               "kind": "core.other"}, actor=actor)


def test_every_change_between_visit_states_still_works(db, planned):
    actor, row = planned
    for status in ("done", "cancelled", "done", "planned", "cancelled", "planned"):
        row = visits.update(db, REGISTRY, row["visit_id"], {"status": status}, expected_version=row["version"], actor=actor)
        assert row["status"] == status


def test_a_change_the_visit_table_does_not_list_writes_nothing(db, planned, monkeypatch):
    actor, row = planned
    monkeypatch.setattr(states, "VISIT", {**states.VISIT, "planned": frozenset({"done"})})
    audited = db.execute("SELECT count(*) FROM audit_events").fetchone()[0]
    with pytest.raises(homecare_records.InvalidFields) as refused:
        visits.update(db, REGISTRY, row["visit_id"], {"status": "cancelled"}, expected_version=row["version"], actor=actor)
    assert refused.value.fields == ["status"]
    assert visits.visit(db, row["visit_id"]) == row
    assert db.execute("SELECT count(*) FROM audit_events").fetchone()[0] == audited
    # An edit that leaves the state alone is not a change between states.
    assert visits.update(db, REGISTRY, row["visit_id"], {"note": "合成の予定"}, expected_version=row["version"],
                         actor=actor)["status"] == "planned"


def test_confirming_and_revising_pharmacy_records_ask_their_table(db, planned, monkeypatch):
    """Without its entry in the table, each change is refused with the code the screen already knows and writes nothing."""
    clerk, _ = planned
    pharmacist = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                         actor=clerk, registry=REGISTRY)["staff_id"]
    patient = homecare_records.create(db, "patient", {"name": "合成 患者2", "phone": "0"}, actor=clerk,
                                      registry=REGISTRY)["patient_id"]
    visit = visits.create(db, REGISTRY, {"patient_id": patient, "visit_date": "2026-06-01", "staff_id": pharmacist,
                                         "kind": "pharmacy.home_visit"}, actor=clerk)["visit_id"]

    def run(change, *args, **values):
        with homecare_store.transaction(db):
            return change(db, *args, actor=pharmacist, **values)

    def refused(module, code, table, change, *args, **values):
        before = "\n".join(db.iterdump())
        with monkeypatch.context() as patch:
            patch.setattr(module, "TRANSITIONS", {state: frozenset() for state in module.TRANSITIONS})
            with pytest.raises(homecare_store.Conflict, match=code):
                run(change, *args, **values)
        assert "\n".join(db.iterdump()) == before, table

    record = run(reports.create_tx, {"visit_id": visit, "patient_id": patient, "patient_specific": "合成の確認"})["record_id"]
    refused(reports, "already_confirmed", "visit_record", reports.confirm_tx, REGISTRY, record, expected_version=1)
    run(reports.confirm_tx, REGISTRY, record, expected_version=1)
    report = run(reports.draft_report_tx, REGISTRY, record, "physician")["report_id"]
    refused(reports, "already_confirmed", "report", reports.confirm_report_tx, REGISTRY, report, expected_version=1)
    assert run(reports.confirm_report_tx, REGISTRY, report, expected_version=1)["status"] == "confirmed"
    plan = run(plans.create_tx, {"patient_id": patient})["plan_id"]
    refused(plans, "already_confirmed", "care_plan", plans.confirm_tx, REGISTRY, plan, expected_version=1)
    assert run(plans.confirm_tx, REGISTRY, plan, expected_version=1)["status"] == "confirmed"
    refused(plans, "not_confirmed", "care_plan", plans.revise_tx, plan, {}, expected_version=2)
    assert run(plans.revise_tx, plan, {}, expected_version=2)["status"] == "draft"
