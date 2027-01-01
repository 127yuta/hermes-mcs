"""1.5.4 の受付から次回の前回Doまでを、同じ合成患者と台帳で1本につなぐ。

事務の登録と再送（#1735 #1793）、臨時の別紙を次回の定期へ混ぜないこと（#1760）、同姓同名の別患者（#1965）、
同日別紙の残薬使用（#1966）、報告の提供と取消（#1967）、職員交代と権限（#1968）の継ぎ目だけを確かめる。
各工程の中身は個別の試験が持つ。画面・実機・職員の実測は含まない。
"""
from __future__ import annotations

import time

import pytest

import homecare_api
import homecare_document_delivery as delivery
import homecare_links
from homecare_records import InvalidFields
import homecare_records
import homecare_store
import homecare_visits
import pharmacy_rx_products
from homecare_store import Conflict
from test_pharmacy_medication_changes import _drug
from test_pharmacy_visit_report import REGISTRY, TODAY, VISIT_DAY, World, world as world  # noqa: F401

FIRST = "2026-12-01"
NEXT = "2026-12-15"  # FIRST から始まる14日分の翌日
ROOM_A, ROOM_B = 11, 12
TABLES = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_dispensing_orders",
          "pharmacy_dispensing_events", "pharmacy_residual_items", "pharmacy_residual_uses",
          "document_provisions", "write_requests", "audit_events")


def counts(db):
    return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in TABLES}


def api(w, route, params, *, who=None, allowed=frozenset({ROOM_A, ROOM_B})):
    actor = who or w.pharmacist
    return homecare_api.read(w.db, "pharmacy/" + route, params, registry=REGISTRY, allowed=set(allowed),
                             actor_context={"staff_id": actor, "auth_method": "session", "resident": True})


def post(w, op, body, *, who=None, allowed=frozenset({ROOM_A, ROOM_B})):
    actor = who or w.pharmacist
    return homecare_api.write(w.db, "pharmacy/" + op, {"actor": actor, **body}, registry=REGISTRY,
                              allowed=set(allowed),
                              actor_context={"staff_id": actor, "auth_method": "session", "resident": True})


def request_key(tail):
    return f"{int(time.time() * 1000)}-aaaaaaaa-bbbb-4ccc-8ddd-{tail:012d}"


def drug(key, rp=1, *, start, days=14):
    """朝夕で1日2錠の定期薬。開始日を持つので、期間を確定すれば次回の定期の元になる。"""
    return _drug(key, rp, amount="2", slots=("morning", "evening"), days=days, started_on=start)


def confirm_periods(w, record):
    return post(w, "prescription.confirm-periods",
                {"id": record["prescription_id"], "expected_version": record["version"]})["record"]


def rows(record):
    return [(r["drug_name"], r["dosage"]["amount"], r["days"]) for r in record["lines"]]


@pytest.fixture
def desk(world, monkeypatch):
    """同姓同名・同じ生年月日の2人。部屋と患者IDだけが違う。"""
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    monkeypatch.setattr(pharmacy_rx_products, "_lookup", lambda codes: {})
    world.twin = homecare_records.create(
        world.db, "patient", {"name": "合成 花子", "phone": "0", "birth_date": "1940-01-02"},
        actor=world.pharmacist, registry=REGISTRY)["patient_id"]
    homecare_links.link(world.db, world.pid, ROOM_A, actor=world.pharmacist)
    homecare_links.link(world.db, world.twin, ROOM_B, actor=world.pharmacist)
    return world


def register(w):
    """事務が受け付け、応答が届かず同じ要求を再送する。"""
    body = {"request_key": request_key(1), "confirm_periods": False, "values": {
        "patient_id": w.pid, "issued_on": FIRST, "institution": "合成 医院", "prescription_kind": "regular",
        "lines": [drug("A", start=FIRST), drug("B", 2, start=FIRST)]}}
    before = counts(w.db)
    with pytest.raises(ValueError, match="pharmacist_required"):
        post(w, "prescription.create", {**body, "confirm_periods": True}, who=w.clerk)
    assert counts(w.db) == before
    saved = post(w, "prescription.create", body, who=w.clerk)
    once = counts(w.db)
    assert post(w, "prescription.create", body, who=w.clerk) == saved
    assert counts(w.db) == once
    assert once["pharmacy_prescriptions"] == once["pharmacy_dispensing_orders"] == 1
    return body, saved["record"]


def count_stock(w, quantity=14):
    return post(w, "residual.save", {"values": {
        "patient_id": w.pid, "drug_name": "合成薬A", "quantity": quantity, "unit": "錠", "reuse": True,
        "code_system": "mhlw_medicine", "drug_code": "690000001", "counted_at": FIRST + "T09:00"}},
        who=w.clerk)["record"]


def stock(w, who=None):
    item, = api(w, "residuals", {"patient": w.pid}, who=who)["items"]
    return item


def use_body(row, record, **values):
    return {"item_key": row["item_key"], "expected_version": row["version"],
            "prescription": record["prescription_id"], "prescription_version": record["version"], **values}


def live_uses(db):
    return [tuple(row) for row in db.execute("SELECT prescription_id,used_quantity FROM pharmacy_residual_uses "
                                             "WHERE cancelled_at IS NULL ORDER BY use_id")]


def test_registration_to_next_do_keeps_one_patient_and_one_copy_of_each_fact(desk):
    w = desk
    _body, first = register(w)
    rid = first["prescription_id"]  # 指図、残薬の使用、次回の写しまで同じIDを追う
    assert first["period_confirmed_by"] is None
    # 薬剤師が同じ指図を開く。閲覧では何も増えない。
    before = counts(w.db)
    order, = api(w, "dispensing.board", {})["items"]
    assert (order["prescription_id"], order["patient_id"]) == (rid, w.pid)
    assert counts(w.db) == before
    first = confirm_periods(w, first)
    assert first["period_confirmed_by"] == w.pharmacist

    # 同じ薬の別院の別紙と、臨時の別紙。事務が開いたまま中断する。
    held = count_stock(w)
    other_sheet = w.rx(VISIT_DAY, drug("A", start=VISIT_DAY, days=5), institution="合成 別院")
    temporary = w.rx(VISIT_DAY, drug("C", start=VISIT_DAY, days=3), kind="temporary")
    clerk_view = stock(w, w.clerk)
    assert (clerk_view["item_key"], clerk_view["quantity"]) == (held["item_key"], 14)
    # 事務は使用を登録できない。
    with pytest.raises(ValueError, match="pharmacist_required"):
        post(w, "residual.use", use_body(clerk_view, first, used_quantity=7), who=w.clerk)
    assert live_uses(w.db) == []

    # 同姓同名の別患者には、残薬も処方も出ない。別患者の処方への充当もできない。
    assert api(w, "residuals", {"patient": w.twin})["items"] == []
    assert api(w, "prescriptions", {"patient": w.twin})["items"] == []
    twin_rx = post(w, "prescription.create", {"values": {
        "patient_id": w.twin, "issued_on": VISIT_DAY, "lines": [drug("A", start=VISIT_DAY, days=7)]}})["record"]
    with pytest.raises(InvalidFields) as refused:
        post(w, "residual.use", use_body(clerk_view, twin_rx, used_quantity=7))
    assert refused.value.fields == ["prescription_id"]
    assert live_uses(w.db) == []

    # 薬剤師が登録した処方に7錠を使う。中断していた古い画面と、同じ別紙への二度目は増えない。
    used = post(w, "residual.use", use_body(clerk_view, first, used_quantity=7))["record"]
    assert (used["quantity"], used["remaining"]) == (14, 7)
    assert live_uses(w.db) == [(first["prescription_id"], 7)]
    before = counts(w.db)
    with pytest.raises(Conflict, match="version_conflict"):
        post(w, "residual.use", use_body(clerk_view, other_sheet, used_quantity=7))
    with pytest.raises(Conflict, match="residual_duplicate"):
        post(w, "residual.use", use_body(used, first, used_quantity=7))
    # 残り7錠の範囲なら別院の別紙にも案を出せるが、14錠は出せない。案は何も書かない。
    assert post(w, "residual.preview", use_body(used, other_sheet, used_quantity=7))["plan"]
    with pytest.raises(InvalidFields) as refused:
        post(w, "residual.use", use_body(used, other_sheet, used_quantity=14))
    assert refused.value.fields == ["used_quantity"]
    assert counts(w.db) == before
    # 取り消すと14錠に戻り、あらためて1件だけ使える。
    restored = post(w, "residual.cancel-use", {
        "item_key": used["item_key"], "expected_version": used["version"],
        "prescription": first["prescription_id"], "reason": "合成の取消"})["record"]
    assert (restored["remaining"], live_uses(w.db)) == (14, [])
    used = post(w, "residual.use", use_body(restored, first, used_quantity=7))["record"]
    assert (used["remaining"], live_uses(w.db)) == (7, [(first["prescription_id"], 7)])

    # 訪問記録から報告を確定して提供し、取り消して読み直す。残薬と処方は動かない。
    visit = w.visit()
    w.record(visit, leftover="合成薬A 7錠")
    document = w.confirm(w.generate(w.open(visit)))
    ledger = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_dispensing_events",
              "pharmacy_residual_items", "pharmacy_residual_uses")
    before = {table: counts(w.db)[table] for table in ledger}
    with homecare_store.transaction(w.db):
        held_out = delivery.provide_tx(w.db, REGISTRY, document["document_id"], 1,
                                       {"method": "hand", "provided_on": TODAY},
                                       expected_version=document["version"], actor=w.clerk)
    report, = api(w, "report-status", {"from": VISIT_DAY, "to": VISIT_DAY})["items"]
    assert (report["document_id"], report["state"]) == (document["document_id"], "provided")
    with homecare_store.transaction(w.db):
        delivery.reverse_provision_tx(w.db, REGISTRY, held_out["provision_id"], actor=w.clerk)
    report, = api(w, "report-status", {"from": VISIT_DAY, "to": VISIT_DAY})["items"]
    assert report["state"] == "unrecorded"
    assert {table: counts(w.db)[table] for table in ledger} == before
    assert stock(w)["remaining"] == 7

    # 次の受付。前回の定期を開くだけでは何も書かない。臨時は候補に入れない。
    before = counts(w.db)
    previous = api(w, "prescriptions", {"patient": str(w.pid), "part": "previous-regular", "on": NEXT},
                   who=w.clerk)["items"]
    assert counts(w.db) == before
    assert temporary["prescription_id"] not in {item["prescription_id"] for item in previous}
    assert {item["prescription_id"] for item in previous} == {first["prescription_id"],
                                                             other_sheet["prescription_id"]}
    source = next(item for item in previous if item["prescription_id"] == first["prescription_id"])
    request = {"expected_source_version": first["version"], "expected_previous_key": source["source_key"],
               "expected_patient_version": 1, "values": {
                   "patient_id": w.pid, "issued_on": NEXT, "institution": "合成 医院",
                   "prescription_kind": "regular", "copied_from": first["prescription_id"],
                   "regular_copy": {"on": NEXT, "through": NEXT, "revision": source["revision"],
                                    "positions": [1, 2]},
                   "lines": [drug("A", start=NEXT), drug("B", 2, start=NEXT)], "prep_groups": [], "mixes": []}}
    shown = post(w, "prescription.preview", request, who=w.clerk)
    assert counts(w.db) == before
    following = post(w, "prescription.create", {
        **request, "request_key": request_key(2), "expected_digest": shown["digest"]}, who=w.clerk)["record"]
    used_on, = (row[0] for row in live_uses(w.db))
    assert following["copied_from"] == order["prescription_id"] == used_on == rid
    assert rows(following) == [("合成薬A", "2", 14), ("合成薬B", "2", 14)]
    assert [row["started_on"] for row in following["lines"]] == [NEXT, NEXT]
    assert following["period_confirmed_by"] is None
    # 前回Doの登録で残薬は再び減らず、使用も増えない。
    assert stock(w)["remaining"] == 7
    assert live_uses(w.db) == [(first["prescription_id"], 7)]


def test_staff_change_and_scope_loss_show_nothing_and_resend_nothing(desk):
    w = desk
    body, first = register(w)
    item = count_stock(w)
    assert item["quantity"] == 14
    before = counts(w.db)
    # 担当外の起動には、患者の処方も残薬も返らない。同姓同名の担当患者だけが読める。
    for route, params in (("prescriptions", {"patient": w.pid}), ("residuals", {"patient": w.pid}),
                          ("residual.history", {"item_key": item["item_key"]})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            api(w, route, params, allowed={ROOM_B})
    assert api(w, "prescriptions", {"patient": w.twin}, allowed={ROOM_B})["items"] == []
    assert api(w, "dispensing.board", {}, allowed={ROOM_B})["items"] == []
    # 別の職員は前の担当の要求を引き継いで再送できない。
    with pytest.raises(InvalidFields) as refused:
        post(w, "prescription.create", body)
    assert refused.value.fields == ["request_key"]
    # 失効した担当の再送は、登録済みでも答えを返さない。
    w.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (w.clerk,))
    with pytest.raises(ValueError, match="actor_required"):
        post(w, "prescription.create", body, who=w.clerk)
    assert counts(w.db) == before
    # 交代した薬剤師は、保存済みの同じ記録を読み直せる。
    current, = api(w, "prescriptions", {"patient": w.pid})["items"]
    assert current["prescription_id"] == first["prescription_id"]
    assert stock(w)["quantity"] == 14
    assert counts(w.db) == before
