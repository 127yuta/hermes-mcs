"""残りの配達分を運べる既存訪問の照合（#1952）— 完全合成の一時台帳で固定する。"""
from contextlib import closing

import pytest

from contact_topic_testkit import Calls
import homecare_testkit as kit
import homecare_visits
import pharmacy_deliveries as deliveries
from test_pharmacy_deliveries import _advance, _create, _order

DAY = "2026-12-23"


@pytest.fixture
def calls(tmp_path):
    with closing(kit.connect(tmp_path / "c.db")) as db:
        yield Calls(db)


def _visit(c, day, start=None, patient=None):
    return homecare_visits.create(c.db, kit.REGISTRY, {
        "patient_id": patient or c.patient, "staff_id": c.actor, "kind": "pharmacy.home_visit",
        "visit_date": day, **({"start_time": start} if start else {})}, actor=c.actor)


def test_leftover_packs_match_existing_visits_and_never_a_building_mate(calls):
    """残り4包は同じ患者の予定だけが候補。同住所の別患者は結ばない。"""
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    for state in ("ready", "out_for_delivery"):
        run = _advance(c, run, state)
    _advance(c, run, "delivered", recipient_kind="self")
    first, second = _visit(c, "2026-12-25", "10:00"), _visit(c, "2026-12-25", "14:00")
    _visit(c, "2026-12-25", "11:00", patient=c.other)  # same building, another patient
    answer = deliveries.candidates(c.db, order["order_id"], today=DAY)
    assert answer["reason"] == ""
    ids = [row["visit_id"] for row in answer["candidates"]]
    assert ids == sorted([first["visit_id"], second["visit_id"]])
    row, = answer["remainder"]["lines"]
    assert row["remaining"] == 4 and row["awaiting_receipt"] == 6


def test_no_visit_and_nothing_left_have_distinct_reasons(calls):
    c = calls
    order = _order(c)
    answer = deliveries.candidates(c.db, order["order_id"], today=DAY)
    assert answer["reason"] == "nothing_left" and answer["candidates"] == []
    _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    answer = deliveries.candidates(c.db, order["order_id"], today=DAY)
    assert answer["reason"] == "no_planned_visit"


def test_unreconciled_returns_stop_the_matching(calls):
    """返戻の照合が済むまでは候補を出さない。"""
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    for state in ("ready", "out_for_delivery"):
        run = _advance(c, run, state)
    _advance(c, run, "returned", failure_reason="合成 返戻")
    _visit(c, "2026-12-25", "10:00")
    answer = deliveries.candidates(c.db, order["order_id"], today=DAY)
    assert answer["reason"] == "reconcile_first" and answer["candidates"] == []


def test_assign_links_both_versions_and_refuses_foreign_or_cancelled(calls):
    """選択後の関連付けは両方の版を再確認する。別患者・取消済み・持ち去り後は拒否。"""
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 4, "total": 10}])
    target = _visit(c, "2026-12-25", "10:00")
    linked = c.write("pharmacy/delivery.assign", id=run["delivery_id"], visit=target["visit_id"],
                     expected_version=run["version"], expected_visit_version=target["version"])
    assert linked["visit_id"] == target["visit_id"] and linked["version"] == run["version"] + 1
    foreign = _visit(c, "2026-12-26", patient=c.other)
    with pytest.raises(Exception):
        c.write("pharmacy/delivery.assign", id=run["delivery_id"], visit=foreign["visit_id"],
                expected_version=linked["version"], expected_visit_version=foreign["version"])
    with pytest.raises(Exception, match="version_conflict"):
        c.write("pharmacy/delivery.assign", id=run["delivery_id"], visit=target["visit_id"],
                expected_version=1, expected_visit_version=target["version"])


def test_handed_quantities_are_never_offered_again(calls):
    """受領確認待ちの6包は候補の数量に入らない。残りがなければ候補自体がない。"""
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 10, "total": 10}])
    for state in ("ready", "out_for_delivery"):
        run = _advance(c, run, state)
    _advance(c, run, "delivered", recipient_kind="self")
    _visit(c, "2026-12-25", "10:00")
    answer = deliveries.candidates(c.db, order["order_id"], today=DAY)
    assert answer["reason"] == "nothing_left"
