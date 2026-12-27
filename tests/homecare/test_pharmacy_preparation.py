"""合成の訪問予定から、受取・調剤・配達の次の確認先を読む（#651）。"""
import sqlite3
from unittest.mock import patch

import homecare_api
import homecare_modules
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_episodes as episodes
import pharmacy_notices
import pharmacy_preparation
import pharmacy_prescriptions as prescriptions
import pharmacy_receipts as receipts
from rx_testkit import line

DAY = "2026-11-21"


def _visit(db, actor, patient, kind="pharmacy.home_visit"):
    return homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "kind": kind,
                                                      "visit_date": DAY, "start_time": "10:00"}, actor=actor)


def _day(db, registry=kit.REGISTRY):
    return homecare_api.read(db, "schedule", {"date": DAY}, registry=registry)["visits"]


def _write(db, actor, op, **values):
    return pharmacy_api.write(db, "dispensing." + op, values, actor=actor, registry=kit.REGISTRY)["record"]


def _step(db, actor, order, action="done", **values):
    return _write(db, actor, "step", id=order["order_id"], expected_version=order["version"], action=action,
                  **{"step": order["step"], **values})


def test_preparation_tracks_only_linked_evidence_and_never_writes(db):
    actor, patient = kit.staff_and_patient(db)
    auditor = kit.staff(db, actor, "合成 監査", ("pharmacy.pharmacist",))["staff_id"]
    visit = _visit(db, actor, patient)
    eid = episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)["episode_id"]

    def check(stage, order=None):
        before = db.total_changes
        assert _day(db)[0]["preparation"] == ({"stage": stage} if not order else
                                               {"stage": stage, "order_id": order["order_id"]})
        assert pharmacy_notices.rows(db, DAY) == []
        assert db.total_changes == before

    check("no_record")
    rx = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20", "lines": [line(days=7)]}, actor=actor)
    rid = rx["prescription_id"]
    check("receipt_unknown")
    with homecare_store.transaction(db):
        receipt = receipts.record_tx(db, dict(patient_id=patient, visit_id=visit["visit_id"], channel="visit_family",
                                               received_at=DAY + "T10:00"), actor=actor)
    check("entry")
    with homecare_store.transaction(db):
        receipts.link_tx(db, receipt["receipt_id"], rid, expected_version=1, actor=actor)
    check("unlinked")
    version = prescriptions.prescription(db, rid)["version"]
    order = _write(db, actor, "create", prescription=rid, expected_version=version, episode_id=eid)
    check("input", order)
    order = _step(db, actor, order)
    check("packaging", order)
    order = _step(db, actor, order, "not_applicable", reason="一包化なし")
    check("audit", order)
    checks = {key: {"staff_id": actor, "result": "done", "reason": ""}
              for key in ("prescription", "drug", "packaging", "label", "patient")}
    order = _step(db, auditor, order, checks=checks)
    check("stapling", order)
    order = _step(db, actor, order)
    check("set", order)
    order = _step(db, actor, order)
    check("delivery_unknown")
    work = [episodes.create_work_item(db, dict(episode_id=eid, kind="delivery", title=title), actor=actor)
            for title in ("合成前半", "合成後半")]
    for task in work:
        check("delivery")
        episodes.transition_work_item(db, kit.REGISTRY, task["work_item_id"], "done", reason="",
                                      expected_version=task["version"], actor=actor)
    check("delivery_done")
    # A second part for this prescription reopens work even when all delivery tasks were checked off.
    split = _write(db, actor, "create", prescription=rid, expected_version=version, episode_id=eid, kind="partial")
    check("input")
    _write(db, actor, "cancel", id=split["order_id"], expected_version=split["version"], reason="合成取消")
    check("delivery_done")
    order = _step(db, auditor, order, "remand", step="audit", reason="合成再確認")
    check("audit", order)
    prescriptions.update(db, rid, {"lines": [line(days=9)], "prep_groups": [], "mixes": []},
                         expected_version=version, actor=actor)
    check("corrected", order)
    _write(db, actor, "cancel", id=order["order_id"], expected_version=order["version"], reason="合成取消")
    check("unlinked")


def test_preparation_patient_boundary_and_unavailable_provider(db):
    actor, patient = kit.staff_and_patient(db)
    visit = _visit(db, actor, patient)
    other = kit.patient(db, actor)["patient_id"]
    second = _visit(db, actor, other, "pharmacy.delivery")
    with homecare_store.transaction(db):
        receipts.record_tx(db, dict(patient_id=patient, visit_id=visit["visit_id"], channel="visit_family",
                                    received_at=DAY + "T10:00"), actor=actor)
    assert {row["patient_id"]: row["preparation"]["stage"] for row in _day(db)} == {patient: "entry", other: "no_record"}
    scoped = homecare_api.read(db, "schedule", {"date": DAY, "scope": f"person:{other}"}, registry=kit.REGISTRY)
    assert [row["preparation"] for row in scoped["visits"]] == [{"stage": "no_record"}]
    assert all("preparation" not in row for row in _day(db, homecare_modules.Registry([], bundled=kit.REGISTRY.modules)))
    for view in ("board", "overview"):
        brief = homecare_api.read(db, "schedule", {"date": DAY, "view": view}, registry=kit.REGISTRY)
        assert all("preparation" not in row for row in brief["visits"])
    with patch.object(pharmacy_preparation, "_orders", side_effect=sqlite3.OperationalError("synthetic")):
        assert all(row["preparation"] == {"stage": "unavailable"} for row in _day(db))
    homecare_visits.update(db, kit.REGISTRY, second["visit_id"], {"status": "cancelled"}, expected_version=1, actor=actor)
    assert all("preparation" not in row for row in _day(db) if row["patient_id"] == other)


def test_a_linked_fax_is_not_proof_of_arrival_for_another_prescription(db):
    actor, patient = kit.staff_and_patient(db)
    auditor = kit.staff(db, actor, "合成 監査", ("pharmacy.pharmacist",))["staff_id"]
    visit = _visit(db, actor, patient)
    eid = episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)["episode_id"]
    checks = {key: {"staff_id": actor, "result": "done", "reason": ""}
              for key in ("prescription", "drug", "packaging", "label", "patient")}
    for days in (7, 14):
        rx = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20",
                                       "lines": [line(days=days)]}, actor=actor)
        rid = rx["prescription_id"]
        order = _write(db, actor, "create", prescription=rid, expected_version=rx["version"], episode_id=eid)
        order = _step(db, auditor, _step(db, actor, _step(db, actor, order)), checks=checks)
        _step(db, actor, _step(db, actor, order))
        assert _day(db)[0]["preparation"] == {"stage": "receipt_unknown"}
        with homecare_store.transaction(db):
            paper = receipts.record_tx(db, dict(patient_id=patient, channel="fax", received_at=DAY + "T08:00"), actor=actor)
            receipts.link_tx(db, paper["receipt_id"], rid, expected_version=1, actor=actor)
        assert _day(db)[0]["preparation"] == {"stage": "delivery_unknown"}
    with homecare_store.transaction(db):
        receipts.change_tx(db, "receipt.cancel", {"id": paper["receipt_id"], "expected_version": 2,
                                                   "reason": "合成の取消"}, actor=actor)
    assert _day(db)[0]["preparation"] == {"stage": "receipt_unknown"}


def test_preparation_reads_the_same_number_of_queries_for_one_or_two_hundred_visits(db):
    actor, patient = kit.staff_and_patient(db)
    rows = []
    counts = []
    for count in (1, 40, 200):
        while len(rows) < count:
            rows.append(_visit(db, actor, patient))
        queries = []
        db.set_trace_callback(queries.append)
        try:
            pharmacy_preparation.attach_preparation(db, rows)
        finally:
            db.set_trace_callback(None)
        assert all(row["preparation"]["stage"] == "no_record" for row in rows)
        counts.append(len(queries))
    assert counts[0] == counts[1] == counts[2] > 0
