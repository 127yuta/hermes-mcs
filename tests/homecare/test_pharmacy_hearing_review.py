"""合成の聞き取りを別画面で訂正したとき、採用後の再確認と履歴を区別する。"""
import pytest

import homecare_memos
import pharmacy_chart_copy as chart
import pharmacy_records_reports as records
from homecare_store import Conflict, transaction
from test_pharmacy_reuse import BODY, choice, kit, post, save, select, sources
from test_pharmacy_visit_report import World


def setup_record(db):
    world = World(db)
    visit = world.visit()
    actor, patient, key = world.pharmacist, world.pid, visit["visit_id"]
    homecare_memos.add(db, key, BODY, actor=actor)
    memo, = sources(db, patient, key)["sources"]
    fact, = post(db, actor, patient, key, facts=[select(memo, 0, len(BODY), purposes=["record", "doctor"])])
    args = actor, patient, key, fact
    record = world.record(visit, confirm=False)
    receipt = save(db, choice(db, args, "record", "consultation", addition="合成の内部加筆"))
    return world, args, record["record_id"], receipt


def withdraw(db, args):
    actor, patient, visit, fact = args
    post(db, actor, patient, visit, op="withdraw", id=fact, expected_version=1, reason="合成の撤回")


def test_review_record_again_before_confirmation(db):
    world, args, key, _ = setup_record(db)
    withdraw(db, args)
    with pytest.raises(Conflict), transaction(db):
        records.confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=world.pharmacist)
    assert chart.state(db, key)["status"] == "draft"


def test_review_after_confirmation_does_not_rewrite_copy_history(db):
    world, args, key, _ = setup_record(db)
    with transaction(db):
        records.confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=world.pharmacist)
        options = dict(expected_version=3, expected_digest=chart.state(db, key)["digest"], actor=world.pharmacist)
        chart.copy_text_tx(db, key, **options)
        chart.mark_tx(db, key, **options)
    before = chart.state(db, key)
    withdraw(db, args)
    changes = db.total_changes
    for fn in (chart.copy_text_tx, chart.mark_tx):
        with pytest.raises(Conflict), transaction(db):
            fn(db, key, **options)
    assert db.total_changes == changes and chart.state(db, key) == before
