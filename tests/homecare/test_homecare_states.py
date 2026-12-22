"""The declared state tables: only the listed changes are allowed, and every visit edit asks its table (#934)."""
import itertools

import pytest

import homecare_catalog
import homecare_modules
import homecare_records
import homecare_states as states
import homecare_store
import homecare_suggestions as suggestions
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])
ALLOWED = {("core.suggestion", "pending", "adopted"), ("core.suggestion", "pending", "rejected"),
           ("core.visit", "planned", "done"), ("core.visit", "planned", "cancelled"),
           ("core.visit", "done", "planned"), ("core.visit", "done", "cancelled"),
           ("core.visit", "cancelled", "planned"), ("core.visit", "cancelled", "done"),
           ("pharmacy.prescription", "effective", "voided"), ("pharmacy.prescription", "voided", "effective"),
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
def db(tmp_path):
    conn = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield conn
    conn.close()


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
