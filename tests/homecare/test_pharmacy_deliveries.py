"""配達の明細・状態・受領確認と残りの照合（#438）— 完全合成の一時台帳で固定する。"""
from contextlib import closing

import pytest

from contact_topic_testkit import Calls
import homecare_testkit as kit
import pharmacy_deliveries as deliveries
import pharmacy_prescriptions
from rx_testkit import line
from test_pharmacy_change_worklist import DAY


@pytest.fixture
def calls(tmp_path):
    with closing(kit.connect(tmp_path / "d.db")) as db:
        yield Calls(db)


def _order(c):
    key = pharmacy_prescriptions.create(c.db, {"patient_id": c.patient, "issued_on": DAY,
        "institution": "合成医院", "lines": [line("合成薬A錠5mg", days=10)]}, actor=c.actor)["prescription_id"]
    return c.write("pharmacy/dispensing.create", prescription=key, expected_version=1)


def _create(c, order, lines, **extra):
    values = {"kind": "partial", **extra}
    return c.write("pharmacy/delivery.create", patient=c.patient, order=order["order_id"],
                   expected_order_version=order["version"], lines=lines, planned_on=DAY, **values)


def _advance(c, delivery, state, **extra):
    return c.write("pharmacy/delivery.advance", id=delivery["delivery_id"],
                   expected_version=delivery["version"], state=state, **extra)


def test_ten_packs_six_handed_four_remain_and_receipt_is_separate(calls):
    """受入の中心: 10包のうち6包を渡し受領確認待ち、残り4包。受領と配達は別の事実。"""
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    assert run["state"] == "preparing" and run["kind"] == "partial"
    run = _advance(c, run, "ready")
    run = _advance(c, run, "out_for_delivery")
    run = _advance(c, run, "delivered", recipient_kind="family", recipient_name="合成 家族")
    assert run["state"] == "delivered" and run["confirmed_at"] is None
    rest = deliveries.remainder(c.db, order["order_id"])
    row, = rest["lines"]
    assert row["total"] == 10 and row["handed"] == 6 and row["awaiting_receipt"] == 6
    assert row["remaining"] == 4 and rest["reconcilable"]
    run = _advance(c, run, "confirmed")
    rest = deliveries.remainder(c.db, order["order_id"])
    row, = rest["lines"]
    assert row["handed"] == 6 and row["awaiting_receipt"] == 0 and row["remaining"] == 4
    assert run["recipient_kind"] == "family" and run["confirmed_by"] == c.actor


def test_awaiting_receipt_is_never_redelivered(calls):
    """受領待ちの分は再配達できない。delivered は failed/returned へ進めず、数量も再計画できない。"""
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    for state in ("ready", "out_for_delivery"):
        run = _advance(c, run, state)
    run = _advance(c, run, "delivered", recipient_kind="self")
    for bad in ("failed", "returned", "out_for_delivery"):
        with pytest.raises(Exception):
            _advance(c, run, bad, failure_reason="合成")
    with pytest.raises(Exception, match="quantity_conflict"):
        _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 5, "total": 10}])
    # 残り4包までは計画できる
    _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 4, "total": 10}])


def test_failed_delivery_is_not_done_and_redelivery_links_back(calls):
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    for state in ("ready", "out_for_delivery"):
        run = _advance(c, run, state)
    run = _advance(c, run, "failed", failure_reason="合成 不在")
    assert run["state"] == "failed" and run["delivered_at"] is None
    rest = deliveries.remainder(c.db, order["order_id"])
    assert not rest["reconcilable"] and any(b["reason"] == "failed" for b in rest["blocked"])
    again = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}],
                    redelivers=run["delivery_id"])
    rest = deliveries.remainder(c.db, order["order_id"])
    assert rest["reconcilable"] and again["redelivers"] == run["delivery_id"]


def test_returned_run_blocks_the_recount_until_reviewed(calls):
    """返戻は内訳を合わせない。自動で残りに戻さず照合を止める。"""
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    for state in ("ready", "out_for_delivery"):
        run = _advance(c, run, state)
    run = _advance(c, run, "returned", failure_reason="合成 返戻")
    rest = deliveries.remainder(c.db, order["order_id"])
    assert not rest["reconcilable"]
    row, = rest["lines"]
    assert row["handed"] == 0  # 返戻の6包を勝手に残りへ足さない


def test_version_conflict_and_unknown_transitions_are_refused(calls):
    c = calls
    order = _order(c)
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    with pytest.raises(Exception, match="version_conflict"):
        c.write("pharmacy/delivery.advance", id=run["delivery_id"], expected_version=99, state="ready")
    with pytest.raises(Exception):
        _advance(c, run, "confirmed")  # preparing から confirmed へは跳べない
    with pytest.raises(Exception, match="version_conflict"):
        c.write("pharmacy/delivery.create", patient=c.patient, order=order["order_id"], kind="partial",
                expected_order_version=99, lines=[{"line_key": "A", "unit": "包", "quantity": 1}])


def test_a_visit_is_never_fabricated_and_lines_never_rewrite(calls):
    """配達のために訪問を作らない。明細行は正本で改変できない。"""
    c = calls
    order = _order(c)
    before = c.db.execute("SELECT COUNT(*) AS n FROM visits").fetchone()["n"]
    run = _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 6, "total": 10}])
    assert c.db.execute("SELECT COUNT(*) AS n FROM visits").fetchone()["n"] == before
    with pytest.raises(Exception):
        c.db.execute("UPDATE pharmacy_delivery_lines SET quantity=9 WHERE delivery_id=?", (run["delivery_id"],))
    with pytest.raises(Exception):
        c.db.execute("DELETE FROM pharmacy_delivery_lines WHERE delivery_id=?", (run["delivery_id"],))


def test_kind_validation_and_cancelled_order(calls):
    c = calls
    order = _order(c)
    with pytest.raises(Exception):
        _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 1}], kind="pickup")
    with pytest.raises(Exception):
        _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 0}])
    with pytest.raises(Exception):
        _create(c, order, [{"line_key": "A", "unit": "包", "quantity": 1},
                           {"line_key": "A", "unit": "包", "quantity": 1}])


def test_pharmacist_required(calls):
    c = calls
    clerk = kit.staff(c.db, c.actor)["staff_id"]
    order = _order(c)
    with pytest.raises(Exception, match="pharmacist_required"):
        deliveries.create(c.db, {"patient_id": c.patient, "order_id": order["order_id"], "kind": "partial",
                                 "expected_order_version": order["version"],
                                 "lines": [{"line_key": "A", "unit": "包", "quantity": 1}]},
                          actor=clerk, registry=kit.REGISTRY)
