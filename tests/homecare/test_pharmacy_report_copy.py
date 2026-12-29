"""宛先別の報告書の転記。訪問記録の要点、提供、出力とは独立した合成試験。"""
import sqlite3

import pytest

import homecare_api
import homecare_document_lifecycle as lifecycle
import homecare_links
import homecare_organizations as organizations
import homecare_store
import homecare_visits
import pharmacy_chart_copy
from homecare_store import Conflict
from test_pharmacy_visit_report import REGISTRY, TODAY
from test_pharmacy_visit_report_set import document_of, done_record, prepare, succeed, world as world


@pytest.fixture
def pair(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    record = done_record(world)
    made = prepare(world, record)
    docs = [world.confirm(world.get({"document_id": document_of(made, key)})) for key in ("physician", "caremanager")]
    return record, *docs


def session(actor):
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


def state(w, doc, *, allowed=None, actor=None):
    return homecare_api.read(w.db, "pharmacy/report-copy", {"id": str(doc["document_id"])}, registry=REGISTRY,
                             allowed=allowed, actor_context=session(actor or w.pharmacist))["record"]


def submit(w, seen, *, undo=None, actor=None, allowed=None, **changes):
    actor = actor or w.pharmacist
    body = {"actor": actor, "id": seen["document_id"], "confirmed_version": seen["confirmed_version"],
            "expected_version": seen["version"], "expected_digest": seen["digest"], "expected_revision": seen["revision"]}
    body.update({"copy_id": undo} if undo else {"token": seen["token"]})
    op = "pharmacy/report-copy.reverse" if undo else "pharmacy/report-copy.mark"
    return homecare_api.write(w.db, op, body | changes, registry=REGISTRY, allowed=allowed,
                              actor_context=session(actor))["record"]


def status(w):
    answer = homecare_api.read(w.db, "pharmacy/report-status", {"from": "2026-12-01", "to": "2026-12-31"},
                               registry=REGISTRY)
    return {item["document_id"]: item for item in answer["items"]}


def test_a_visit_note_mark_never_marks_a_report_or_implies_printing_or_provision(world, pair):
    record, doctor, manager = pair
    rid = record["record_id"]
    with homecare_store.transaction(world.db):
        pharmacy_chart_copy.mark_tx(world.db, rid, expected_version=record["version"], actor=world.pharmacist,
                                    expected_digest=pharmacy_chart_copy.state(world.db, rid)["digest"])
    assert all(item["chart_copied"] and item["report_copied_on"] is None for item in status(world).values())
    first = state(world, doctor)
    second = state(world, doctor, actor=world.clerk)
    with pytest.raises(Conflict, match="version_conflict"):
        submit(world, first, id=manager["document_id"])
    with pytest.raises(Conflict, match="version_conflict"):
        submit(world, first, actor=world.clerk)
    mark = submit(world, first)
    for actor, stale in ((world.pharmacist, first), (world.clerk, second)):
        with pytest.raises(Conflict, match="version_conflict"):
            submit(world, stale, actor=actor)
    assert len(state(world, doctor)["marks"]) == 1
    assert state(world, manager)["marks"] == []
    assert status(world)[doctor["document_id"]]["report_copied_on"]
    assert status(world)[manager["document_id"]]["report_copied_on"] is None
    assert all(not row["output_version"] and not row["provided_on"] for row in status(world).values())
    with pytest.raises(ValueError, match="not_found"):
        submit(world, state(world, doctor, actor=world.clerk), undo=mark["copy_id"], actor=world.clerk)
    submit(world, state(world, doctor), undo=mark["copy_id"])
    assert all(item["chart_copied"] and item["report_copied_on"] is None for item in status(world).values())
    with pytest.raises(Conflict, match="version_conflict"):
        submit(world, first)
    assert submit(world, state(world, doctor))["copy_id"] > mark["copy_id"]
    for sql in ("DELETE FROM pharmacy_report_copies", "UPDATE pharmacy_report_copies SET created_at=0"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            world.db.execute(sql)


def test_an_earlier_mark_can_be_reversed_without_moving_it_to_a_correction(world, pair):
    _, doctor, _ = pair
    original = submit(world, state(world, doctor))
    before = state(world, doctor)
    with homecare_store.transaction(world.db):
        correction = lifecycle.start_correction_tx(world.db, REGISTRY, doctor["document_id"], "合成の訂正",
                                                    actor=world.pharmacist, expected_version=doctor["version"], today=TODAY)
    assert not state(world, doctor)["token"]
    with pytest.raises(Conflict, match="version_conflict"):
        submit(world, before, undo=original["copy_id"])
    latest = world.confirm(correction)
    assert status(world)[doctor["document_id"]]["report_copied_on"] is None
    new = submit(world, state(world, latest))
    seen = state(world, latest)
    old = next(mark for mark in seen["marks"] if mark["copy_id"] == original["copy_id"])
    assert old["patient_name"] == before["patient_name"] and old["recipient"] == before["recipient"]
    reversal = submit(world, seen, undo=original["copy_id"], confirmed_version=1)
    assert state(world, latest)["current"] == new["copy_id"]
    with pytest.raises(Conflict, match="already_reversed"):
        submit(world, state(world, latest), undo=original["copy_id"], confirmed_version=1)
    with pytest.raises(Conflict, match="not_reversible"):
        submit(world, state(world, latest), undo=reversal["copy_id"], confirmed_version=1)


def test_scope_recipient_change_and_relink_expire_the_decision(world, pair):
    _, doctor, manager = pair
    for doc in (doctor, {"document_id": 999999}):
        with pytest.raises(ValueError, match="project_not_allowed"):
            state(world, doc, allowed=set())
    held = state(world, manager)
    with pytest.raises(ValueError, match="project_not_allowed"):
        submit(world, held, allowed=set())
    succeed(world, world.manager)
    with pytest.raises(Conflict, match="version_conflict"):
        submit(world, held)
    assert not state(world, manager)["token"]
    prior = state(world, doctor)
    homecare_links.link(world.db, world.pid, 11, actor=world.pharmacist)
    with pytest.raises(Conflict, match="version_conflict"):
        submit(world, prior, allowed={11})
    assert not state(world, doctor, allowed={11})["token"]
    assert not world.db.execute("SELECT 1 FROM pharmacy_report_copies").fetchone()


def test_a_failed_audit_cannot_leave_a_mark(world, pair, monkeypatch):
    import pharmacy_report_copy

    def stop(*args):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(pharmacy_report_copy, "audit", stop)
    with pytest.raises(RuntimeError, match="synthetic"):
        submit(world, state(world, pair[1]))
    assert state(world, pair[1])["marks"] == []


def test_a_link_without_a_contact_does_not_keep_the_former_contacts_report_current(world, pair):
    _, _, manager = pair
    before = state(world, manager)
    assert before["token"]
    with homecare_store.transaction(world.db):
        link = world.db.execute("SELECT link_id,version FROM patient_organizations WHERE organization_id=?",
                                (world.manager,)).fetchone()
        organizations.end_link_tx(world.db, link["link_id"], "2026-12-14", expected_version=link["version"],
                                  actor=world.pharmacist)
        organizations.link_tx(world.db, {"patient_id": world.pid, "organization_id": world.manager,
                                          "relation": "caremanager", "started_on": "2026-12-15"}, actor=world.pharmacist)
    with pytest.raises(Conflict, match="version_conflict"):
        submit(world, before)
    assert not state(world, manager)["token"]
