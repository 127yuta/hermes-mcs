"""「今日」と予定行の件数・戻り先を、同じ合成台帳の正本と照合する。"""
from contextlib import closing
import json
import sqlite3
import pytest

from contact_topic_testkit import Calls
import homecare_api
import homecare_carryovers
import homecare_contacts
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_change_documents
import pharmacy_prescriptions
from rx_testkit import line
from test_pharmacy_outcomes import USE, append, proposal
from test_pharmacy_visit_report import TODAY, VISIT_DAY, drafted, world as world

DAY = "2026-12-23"


def work(db, actor, *, allowed=None, **params):
    return homecare_api.read(db, "pharmacy/change-worklist", {"date": DAY, "actor": actor, **params},
                             actor_context={"auth_method": "session", "staff_id": actor, "resident": True},
                             registry=kit.REGISTRY, allowed=allowed)


@pytest.fixture
def calls(tmp_path):
    with closing(kit.connect(tmp_path / "work.db")) as db:
        yield Calls(db)


def test_other_scope_neither_identifies_nor_counts_patients(calls):
    c = calls
    c.start(patient=c.other, result="callback", due_date=DAY, due_time="14:00")
    c.start(due_date="2026-12-24")
    c.start()
    assert work(c.db, c.actor, allowed={11}) == {
        "items": [], "patients": 0, "visits": 0, "total": 0, "date": DAY, "more": False}
    assert work(c.db, c.actor, allowed={11}, date="2026-12-24")["total"] == 1
    assert work(c.db, c.actor, allowed={12}, owner="unassigned")["items"][0]["time"] == "14:00"
    assert not work(c.db, c.actor, allowed={12}, owner="mine")["items"]
    clerk = kit.staff(c.db, c.actor)["staff_id"]
    with pytest.raises(ValueError, match="pharmacist_required"):
        work(c.db, clerk)
    with pytest.raises(ValueError):
        homecare_api.read(c.db, "pharmacy/change-worklist", {"date": DAY, "actor": clerk}, registry=kit.REGISTRY,
                          actor_context=c.session)
    for invalid in [{"date": "2026-02-29"}, {"owner": "office"}, {"visits": "1," * 500 + "1"}, {"offset": -1}]:
        with pytest.raises(ValueError):
            work(c.db, c.actor, **invalid)


def test_filter_before_limit_and_refresh_after_entire_first_page_reversed(calls):
    c = calls
    with homecare_store.transaction(c.db):
        for _ in range(homecare_contacts.FOLLOWUPS_SHOWN + 1):
            c.start(due_date="2026-12-22")
        assigned = [c.start(due_date=DAY, due_time="14:00", next_staff_id=c.actor) for _ in range(27)]
    assert homecare_contacts.open_followups(c.db, kit.REGISTRY, today=DAY)["omitted"] == 28
    before = c.db.total_changes
    first = work(c.db, c.actor, owner="mine")
    second = work(c.db, c.actor, owner="mine", offset="25")
    assert first["more"] and not second["more"] and first["total"] == 27
    assert [r["id"] for r in first["items"] + second["items"]] == [x["thread_id"] for x in assigned]
    assert c.db.total_changes == before and "合成の確認" not in json.dumps(first, ensure_ascii=False)
    with homecare_store.transaction(c.db):
        for row in assigned[:25]:
            c.write("contact.reverse", id=row["contact_id"], reason="合成の取消し")
    assert work(c.db, c.actor, owner="mine")["items"] == second["items"]


def test_two_visits_reference_one_call_and_keep_the_dates_independent(calls):
    c = calls

    def visit(day, start, status):
        return homecare_visits.create(c.db, kit.REGISTRY, {
            "patient_id": c.patient, "staff_id": c.actor, "kind": "pharmacy.home_visit",
            "visit_date": day, "start_time": start, "status": status}, actor=c.actor)

    source = visit("2026-12-19", "10:00", "done")
    homecare_carryovers.add(c.db, source["visit_id"], {"body": "申し送りの原文"}, actor=c.actor)
    ids = [visit(DAY, t, "planned")["visit_id"] for t in ("08:00", "14:00")]
    first = c.start(due_date="2026-12-22", due_time="14:00", result="callback")
    page = work(c.db, c.actor)
    assert page["patients"] == 1 and page["visits"] == 2 and page["total"] == 2
    assert [r["id"] for r in page["items"] if r["kind"] == "contact"] == [first["thread_id"]]
    assert "申し送りの原文" not in json.dumps(page, ensure_ascii=False)
    schedule = work(c.db, c.actor, visits=",".join(map(str, ids)))
    assert [r["for_visit"] for r in schedule["items"]] == ids
    assert [r["kind"] for r in schedule["items"]] == ["contact", "contact"]
    assert not work(c.db, c.actor, allowed={12}, visits=str(ids[0]))["items"]
    tomorrow = work(c.db, c.actor, date="2026-12-24")
    assert tomorrow["visits"] == 0 and tomorrow["items"] == [page["items"][0]]


def test_open_order_only_when_its_instructions_changed(calls):
    c = calls
    key = pharmacy_prescriptions.create(c.db, {"patient_id": c.patient, "issued_on": DAY,
        "institution": "合成医院", "lines": [line("合成薬A錠5mg", days=7)]}, actor=c.actor)["prescription_id"]
    order = c.write("pharmacy/dispensing.create", prescription=key, expected_version=1)
    c.write("pharmacy/dispensing.step", id=order["order_id"], step="input", action="done", expected_version=1)
    assert not work(c.db, c.actor)["items"]
    pharmacy_prescriptions.update(c.db, key, {"lines": [line("合成薬A錠5mg", days=14)], "prep_groups": [], "mixes": []},
                                  expected_version=1, actor=c.actor)
    row, = work(c.db, c.actor)["items"]
    assert row["kind"] == "order" and row["prescription"] == key and row["current_version"] == 2
    assert row["due"] == "" and not work(c.db, c.actor, allowed={12})["items"]


def test_corrected_edition_needs_its_own_provision(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    doc = world.confirm(drafted(world)[2])
    did = doc["document_id"]

    def provide(edition):
        with homecare_store.transaction(world.db):
            return delivery.provide_tx(world.db, kit.REGISTRY, did, edition, {"method": "hand", "provided_on": TODAY},
                                       expected_version=doc["version"], actor=world.clerk)

    provide(1)
    with homecare_store.transaction(world.db):
        correction = lifecycle.start_correction_tx(world.db, kit.REGISTRY, did, "合成の訂正", actor=world.pharmacist,
                                                    expected_version=doc["version"], today=TODAY)
    doc = world.confirm(correction)
    item, = work(world.db, world.pharmacist)["items"]
    assert item["id"] == did and item["edition"] == 2 and item["organization"] == world.physician
    later = world.visit(day=VISIT_DAY, status="planned", start_time="15:00")
    assert item["visit_id"] == doc["visit_id"]
    assert not work(world.db, world.pharmacist, date=later["visit_date"], visits=str(later["visit_id"]))["items"]
    latest = provide(2)
    assert not work(world.db, world.pharmacist)["items"]
    with homecare_store.transaction(world.db):
        delivery.reverse_provision_tx(world.db, kit.REGISTRY, latest["provision_id"], actor=world.clerk)
    assert item["provision_events"] == 0
    assert work(world.db, world.pharmacist)["items"] == [dict(item, provision_events=2)]


def test_preserve_other_work_on_evidence_failure(calls, monkeypatch):
    def missing(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic")

    monkeypatch.setattr(pharmacy_change_documents, "stale_documents", missing)
    calls.start(due_date="2026-12-22", result="callback")
    page = work(calls.db, calls.actor)
    assert page["gaps"] == ["document"]
    assert [row["kind"] for row in page["items"]] == ["contact"]


def test_distinct_assessments_return_the_exact_use(calls):
    c = calls
    key = pharmacy_prescriptions.create(c.db, {"patient_id": c.patient, "issued_on": "2026-12-10",
        "institution": "合成医院", "lines": [line("合成薬A錠5mg", days=7)]}, actor=c.actor)["prescription_id"]
    ident = proposal(c.db, c.actor, c.patient, key)
    case = (c.actor, c.patient, key, ident)
    uses = [append(c.db, case, i, dict(USE, observed_at="2026-12-10T" + time, review_on=DAY))
            for i, time in enumerate(("11:30", "14:00"))]
    rows = work(c.db, c.actor)["items"]
    assert [(r["id"], r["version"], r["observed_at"]) for r in rows] == [
        (u["outcome_id"], u["version"], u["observed_at"]) for u in uses]
    assert all(r["direct_use"] and r["prescription_id"] == key and r["position"] == 1 for r in rows)
