"""指示書の型（#1182）: 有効期間の上限・医師名・1取引での保存・職種ごとの項目 — 完全合成の2つの職種モジュールで確かめる。"""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_notices as notices
import homecare_orders as orders
import homecare_organizations as organizations
import homecare_received_documents as received
import homecare_records as records
import homecare_schema_contract as contract
import homecare_store
from homecare_modules import Module, ReceivedKind, Registry

TODAY = "2026-06-10"
SPECIAL, REGULAR = "nursing.special_order", "nursing.regular_order"


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    for module in (received, notices):
        monkeypatch.setattr(module, "site_today", lambda: TODAY)


def _module(name, folder, kinds, extra):
    """A synthetic occupation that keeps one item of its own beside each order it records."""
    table = f"{name}_order_items"
    folder = folder / name
    folder.mkdir()
    (folder / "0001_order_items.sql").write_text(
        f"CREATE TABLE {table} (receipt_id INTEGER PRIMARY KEY REFERENCES received_orders(receipt_id), "
        f"{extra} TEXT NOT NULL CHECK (length({extra}) > 0));", encoding="utf-8")
    settings = {f"{name}.order_warn_days": {"label": "合成の知らせる日数", "type": "int", "default": 7, "min": 0, "max": 60}}
    return Module(name, f"合成の{name}", migrations=folder, tables={table: contract.Table(contract.CHILD)},
                  settings=settings, received_kinds=kinds)


@pytest.fixture
def world(tmp_path):
    nursing = _module("nursing", tmp_path, {
        SPECIAL: ReceivedKind("合成の特別な指示書", order=True, max_days=14, warn_days="nursing.order_warn_days"),
        REGULAR: ReceivedKind("合成の指示書", order=True, max_months=6, warn_days="nursing.order_warn_days"),
        "nursing.letter": ReceivedKind("合成の情報提供書")}, "devices")
    clinic = _module("clinic", tmp_path, {"clinic.order": ReceivedKind("合成の別の指示書", order=True)}, "reply")
    registry = Registry([nursing, clinic])
    with closing(homecare_store.connect(tmp_path / "care.db", registry.modules)) as db:
        actor = records.create(db, "staff", {"name": "合成 甲"}, actor=None, registry=registry)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=registry)["patient_id"]
        links.link(db, patient, 11, actor=actor)
        office = organizations.create(db, {"name": "合成医院", "kind": "other", "phone": "000"}, actor=actor)
        with homecare_store.transaction(db):
            organizations.link_tx(db, {"patient_id": patient, "organization_id": office["organization_id"],
                                       "relation": "other", "started_on": "2026-01-01"}, actor=actor)
        yield SimpleNamespace(db=db, registry=registry, actor=actor, patient=patient, office=office["organization_id"],
                              modules=[nursing, clinic])


def _values(world, **values):
    return {"patient_id": world.patient, "kind": SPECIAL, "received_on": "2026-06-02", "organization_id": world.office,
            "physician_name": "合成 医師", "issued_on": "2026-06-01", "valid_from": "2026-06-01",
            "valid_until": "2026-06-14", **values}


def _receive(world, registry=None, **values):
    return homecare_api.write(world.db, "received-document.record", {"actor": world.actor, "values": _values(world, **values)},
                              registry=registry or world.registry, allowed=None)["record"]


def _page(world, registry=None):
    return homecare_api.read(world.db, "received-documents", {"patient": str(world.patient)},
                             registry=registry or world.registry, allowed=None)


def _stored(db):
    """Everything one recorded order leaves behind."""
    return [db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("received_documents", "received_orders")] + [
        db.execute("SELECT COUNT(*) FROM audit_events WHERE kind LIKE 'received_document.%'").fetchone()[0]]


def _told(world, today):
    return [(row["rule"], row["key"]) for row in notices.compute(world.db, world.registry, today) if "received" in row["rule"]]


# ---- the length of a period ----

@pytest.mark.parametrize(("first", "limit", "last"), [
    ("2026-06-01", {"max_days": 14}, "2026-06-14"),
    ("2026-06-01", {"max_days": 1}, "2026-06-01"),
    ("2026-06-25", {"max_days": 14}, "2026-07-08"),
    ("2026-02-20", {"max_days": 14}, "2026-03-05"),
    ("2028-02-20", {"max_days": 14}, "2028-03-04"),  # through February 29
    ("2026-04-01", {"max_months": 6}, "2026-09-30"),
    ("2026-01-15", {"max_months": 6}, "2026-07-14"),
    ("2026-08-29", {"max_months": 6}, "2027-02-28"),  # February has no 29th, 30th or 31st: its last day
    ("2026-08-31", {"max_months": 6}, "2027-02-28"),
    ("2027-08-29", {"max_months": 6}, "2028-02-28"),
    ("2027-08-30", {"max_months": 6}, "2028-02-29"),
    ("2027-08-31", {"max_months": 6}, "2028-02-29"),
    ("2028-02-29", {"max_months": 6}, "2028-08-28"),
    ("2026-03-31", {"max_months": 6}, "2026-09-30"),
    ("2026-12-01", {"max_months": 1}, "2026-12-31"),
    ("9999-12-31", {"max_days": 14}, "9999-12-31"), ("9999-12-01", {"max_months": 6}, "9999-12-31")])
def test_a_period_may_last_until_its_last_day_and_no_longer(first, limit, last):
    assert orders.last_day(first, **limit) == last
    assert orders.period_problems(first, last, **limit) == []
    if last < "9999-12-31":
        following = orders.last_day(last, max_days=2)
        assert orders.period_problems(first, following, **limit) == ["valid_until"]


def test_a_period_without_a_limit_only_has_to_end_on_or_after_its_start():
    assert orders.last_day("2026-06-01") is None
    assert orders.period_problems("2026-06-01", "2036-06-01") == orders.period_problems("2026-06-01", "2026-06-01") == []
    assert orders.period_problems("2026-06-01", "2026-05-31") == ["valid_until"]


@pytest.mark.parametrize(("today", "standing"), [
    ("2026-06-23", ""), ("2026-06-24", "soon"), ("2026-07-01", "soon"), ("2026-07-02", "expired")])
def test_the_last_day_itself_is_still_valid(today, standing):
    assert orders.standing("2026-07-01", 7, today) == standing


# ---- recording an order ----

def test_the_audit_says_that_a_physician_was_named_without_the_name(world):
    _receive(world, physician_name="合成 監査に出さない医師")
    (after,) = [row[0] for row in world.db.execute(
        "SELECT after_json FROM audit_events WHERE kind='received_document.record'")]
    assert "監査に出さない" not in after and json.loads(after)["filled"] == ["physician_name"]


def test_an_order_keeps_its_physician_and_a_letter_has_none(world):
    order = _receive(world)
    letter = _receive(world, kind="nursing.letter", physician_name="", issued_on="", valid_from="", valid_until="")
    page = _page(world)
    assert {row["receipt_id"]: row["physician_name"] for row in page["items"]} == {
        order["receipt_id"]: "合成 医師", letter["receipt_id"]: None}
    assert page["orders"] == {SPECIAL: {"max_days": 14, "max_months": None}, REGULAR: {"max_days": None, "max_months": 6},
                              "clinic.order": {"max_days": None, "max_months": None}}


@pytest.mark.parametrize(("fields", "values"), [
    (["physician_name"], {"physician_name": " "}), (["physician_name"], {"physician_name": "医" * 61}),
    (["issued_on", "valid_from", "valid_until"], {"issued_on": "", "valid_from": None, "valid_until": ""}),
    (["valid_until"], {"valid_until": "2026-06-15"}), (["valid_until"], {"valid_until": "2026-05-31"}),
    (["valid_until"], {"kind": REGULAR, "valid_until": "2026-12-01"}),
    (["physician_name"], {"kind": "nursing.letter"})])
def test_an_order_without_what_it_needs_is_refused(world, fields, values):
    with pytest.raises(records.InvalidFields) as refused:
        _receive(world, **values)
    assert refused.value.fields == fields and _stored(world.db) == [0, 0, 0]


def test_the_longest_period_of_each_kind_is_accepted(world):
    assert _receive(world)["valid_until"] == "2026-06-14"
    assert _receive(world, kind=REGULAR, valid_until="2026-11-30")["valid_until"] == "2026-11-30"


def test_neither_half_of_an_order_stays_when_the_other_fails(world):
    world.db.execute("CREATE TEMP TRIGGER synthetic_failure BEFORE INSERT ON received_orders "
                     "BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic"):
        _receive(world)
    assert _stored(world.db) == [0, 0, 0]


def test_two_modules_keep_their_own_items_beside_the_same_type(world):
    def write(table, column, item, **values):
        with homecare_store.transaction(world.db):  # as a module's own route does
            row = received.record_tx(world.db, world.registry, _values(world, **values), actor=world.actor)
            world.db.execute(f"INSERT INTO {table}(receipt_id,{column}) VALUES(?,?)", (row["receipt_id"], item))
        return row["receipt_id"]
    ours = write("nursing_order_items", "devices", "合成の機器")
    theirs = write("clinic_order_items", "reply", "合成の返事", kind="clinic.order")
    rows = {row["receipt_id"]: (row["physician_name"], row["devices"], row["reply"]) for row in world.db.execute(
        "SELECT * FROM received_orders LEFT JOIN nursing_order_items USING(receipt_id) "
        "LEFT JOIN clinic_order_items USING(receipt_id)")}
    assert rows == {ours: ("合成 医師", "合成の機器", None), theirs: ("合成 医師", None, "合成の返事")}
    before = _stored(world.db)
    with pytest.raises(sqlite3.IntegrityError):
        write("nursing_order_items", "devices", "")  # the module's own item is refused, so nothing stays
    assert _stored(world.db) == before


# ---- versions, reversals and the notices ----

def test_the_warning_follows_the_order_in_force(world):
    first = _receive(world)
    key = f"received:{first['receipt_id']}"
    assert _told(world, "2026-06-06") == []
    assert _told(world, "2026-06-07") == _told(world, "2026-06-14") == [("core.received_soon", key)]
    assert _told(world, "2026-06-15") == [("core.received_expired", key)]
    second = _receive(world, supersedes=first["receipt_id"], valid_from="2026-06-02", valid_until="2026-06-15",
                      physician_name="合成 別医師")
    assert _told(world, "2026-06-15") == [("core.received_soon", f"received:{second['receipt_id']}")]
    undo = homecare_api.write(world.db, "received-document.reverse", {"actor": world.actor, "id": second["receipt_id"]},
                              registry=world.registry, allowed=None)["record"]
    assert _told(world, "2026-06-15") == [("core.received_expired", f"{key}/{undo['receipt_id']}")]
    # The reversal is a receipt's row alone; both orders keep the physician they were recorded with.
    assert {row["receipt_id"]: (row["state"], row["physician_name"]) for row in _page(world)["items"]} == {
        first["receipt_id"]: ("current", "合成 医師"), second["receipt_id"]: ("reversed", "合成 別医師")}
    assert _stored(world.db) == [3, 2, 3]


@pytest.mark.parametrize("sql", ["DELETE FROM received_orders", "UPDATE received_orders SET physician_name='x'"])
def test_the_table_itself_refuses_a_change(world, sql):
    _receive(world)
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        world.db.execute(sql)


def test_the_table_itself_refuses_an_order_without_a_period(world):
    letter = _receive(world, kind="nursing.letter", physician_name="", valid_until="")
    with pytest.raises(sqlite3.IntegrityError, match="order_without_period"):
        world.db.execute("INSERT INTO received_orders(receipt_id,physician_name) VALUES(?,'合成')", (letter["receipt_id"],))


# ---- declarations ----

def test_a_disabled_modules_orders_stay_readable_and_take_no_new_one(world):
    _receive(world)
    off = Registry([], bundled=world.modules)
    page = _page(world, off)
    assert page["orders"] == {} and [row["physician_name"] for row in page["items"]] == ["合成 医師"]
    with pytest.raises(ValueError, match="module_disabled"):
        _receive(world, off)


@pytest.mark.parametrize("limit", [{"max_days": 14}, {"max_months": 6}])
def test_only_an_order_declares_the_length_of_its_period(limit):
    assert ReceivedKind("合成", order=True, **limit).order
    with pytest.raises(ValueError, match="malformed received kind"):
        ReceivedKind("合成", **limit)


def test_pharmacy_alone_declares_no_order():
    pharmacy = homecare_catalog.registry(["pharmacy"])
    assert pharmacy.known_received_kinds == {} and "received_kinds" not in pharmacy.describe()
