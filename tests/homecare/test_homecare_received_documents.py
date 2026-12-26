"""受け取った文書の台帳（#1181）: 版・打ち消し・名前の写し・期限の知らせ・患者の範囲 — 完全合成の職種モジュールで確かめる。"""
from contextlib import closing
import json
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_history
import homecare_links as links
import homecare_notices as notices
import homecare_organizations as organizations
import homecare_outlook
import homecare_received_documents as received
import homecare_records as records
import homecare_settings
import homecare_store
from homecare_modules import Module, ReceivedKind, Registry

WARN = "care.copy_warn_days"
SETTINGS = {WARN: {"label": "合成の知らせる日数", "type": "int", "default": 14, "min": 0, "max": 60}}
CARE = Module("care", "合成職種", settings=SETTINGS, received_kinds={
    "care.plan_copy": ReceivedKind("合成の計画の写し", warn_days=WARN), "care.letter": ReceivedKind("合成の情報提供書")})
REGISTRY = Registry([CARE])
TODAY = "2026-06-10"


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    for module in (received, notices):
        monkeypatch.setattr(module, "site_today", lambda: TODAY)


@pytest.fixture
def world(tmp_path):
    with closing(homecare_store.connect(tmp_path / "care.db", REGISTRY.modules)) as db:
        actor = records.create(db, "staff", {"name": "合成 甲"}, actor=None, registry=REGISTRY)["staff_id"]
        inside, outside = (records.create(db, "patient", {"name": name, "phone": "0"}, actor=actor,
                                          registry=REGISTRY)["patient_id"] for name in ("合成 中", "合成 外"))
        links.link(db, inside, 11, actor=actor)
        links.link(db, outside, 12, actor=actor)
        office = organizations.create(db, {"name": "合成事業所", "kind": "caremanager", "phone": "000"}, actor=actor)
        with homecare_store.transaction(db):
            for patient in (inside, outside):
                organizations.link_tx(db, {"patient_id": patient, "organization_id": office["organization_id"],
                                           "relation": "caremanager", "started_on": "2026-01-01"}, actor=actor)
        yield db, actor, inside, outside, office


def _write(db, op, *, registry=REGISTRY, allowed=None, **body):
    return homecare_api.write(db, op, body, registry=registry, allowed=allowed)["record"]


def _receive(db, actor, patient, office, *, allowed=None, registry=REGISTRY, **values):
    return _write(db, "received-document.record", actor=actor, allowed=allowed, registry=registry, values={
        "patient_id": patient, "kind": "care.plan_copy", "received_on": "2026-06-01",
        "organization_id": office["organization_id"], **values})


def _reverse(db, actor, row, **how):
    return _write(db, "received-document.reverse", actor=actor, id=row["receipt_id"], **how)


def _page(db, patient, *, registry=REGISTRY, allowed=None):
    return homecare_api.read(db, "received-documents", {"patient": str(patient)}, registry=registry, allowed=allowed)


def _states(db, patient):
    return {row["receipt_id"]: row["state"] for row in _page(db, patient)["items"]}


def _told(db, today, registry=REGISTRY):
    return [(row["rule"], row["key"]) for row in notices.compute(db, registry, today) if "received" in row["rule"]]


def _file(db, actor, patient, *, withdrawn=False):
    return db.execute(
        "INSERT INTO patient_files(patient_id,kind,title,taken_on,format,size,sha256,orientation,added_by,added_at,"
        "withdrawn_by,withdrawn_at) VALUES(?,'document','合成の写し','','pdf',1,?,1,?,1,?,?)",
        (patient, "0" * 64, actor, actor if withdrawn else None, 2 if withdrawn else None)).lastrowid


def _queries(db, run):
    seen = []
    db.set_trace_callback(seen.append)
    try:
        run()
    finally:
        db.set_trace_callback(None)
    return len(seen)


# ---- versions and reversals ----

def test_an_older_version_stays_listed_and_the_name_is_the_one_at_receipt(world):
    db, actor, patient, _outside, office = world
    first = _receive(db, actor, patient, office, document_version="第1版", note="合成のメモ")
    organizations.update(db, office["organization_id"], {"name": "改名した合成事業所"}, expected_version=1, actor=actor)
    second = _receive(db, actor, patient, office, document_version="第2版", supersedes=first["receipt_id"])
    shown = {row["receipt_id"]: row for row in _page(db, patient)["items"]}
    old, new = shown[first["receipt_id"]], shown[second["receipt_id"]]
    assert (old["state"], old["organization_name"], old["document_version"], old["note"]) == (
        "superseded", "合成事業所", "第1版", "合成のメモ")
    assert (new["state"], new["organization_name"]) == ("current", "改名した合成事業所")


def test_a_corrected_version_can_follow_the_one_a_reversal_put_back(world):
    db, actor, patient, _outside, office = world
    first = _receive(db, actor, patient, office)
    wrong = _receive(db, actor, patient, office, supersedes=first["receipt_id"])
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _receive(db, actor, patient, office, supersedes=first["receipt_id"])  # two screens showed the same version
    with pytest.raises(homecare_store.Conflict, match="not_reversible"):
        _reverse(db, actor, first)  # a newer one stands on it
    _reverse(db, actor, wrong)
    assert _states(db, patient) == {first["receipt_id"]: "current", wrong["receipt_id"]: "reversed"}
    right = _receive(db, actor, patient, office, supersedes=first["receipt_id"])
    assert _states(db, patient) == {first["receipt_id"]: "superseded", wrong["receipt_id"]: "reversed",
                                    right["receipt_id"]: "current"}
    with pytest.raises(homecare_store.Conflict, match="already_reversed"):
        _reverse(db, actor, wrong)
    undo = db.execute("SELECT receipt_id FROM received_documents WHERE reverses IS NOT NULL").fetchone()
    with pytest.raises(homecare_store.Conflict, match="not_reversible"):
        _reverse(db, actor, undo)


@pytest.mark.parametrize("sql", ["DELETE FROM received_documents", "UPDATE received_documents SET note='x'",
                                 "INSERT INTO received_documents(patient_id,kind,received_on,organization_id,"
                                 "organization_name,supersedes,actor,created_at) SELECT patient_id,kind,received_on,"
                                 "organization_id,organization_name,supersedes,actor,created_at FROM received_documents "
                                 "WHERE supersedes IS NOT NULL"])
def test_the_table_itself_refuses_a_change_and_a_second_successor(world, sql):
    db, actor, patient, _outside, office = world
    first = _receive(db, actor, patient, office)
    _receive(db, actor, patient, office, supersedes=first["receipt_id"])
    with pytest.raises(sqlite3.DatabaseError):
        db.execute(sql)


def test_the_audit_names_the_filled_items_without_their_free_text(world):
    db, actor, patient, _outside, office = world
    _reverse(db, actor, _receive(db, actor, patient, office, document_version="監査に出さない版", note="監査に出さないメモ"))
    rows = db.execute("SELECT * FROM audit_events WHERE kind LIKE 'received_document.%' ORDER BY event_id").fetchall()
    assert [homecare_history.kind_label(row["kind"]) for row in rows] == ["受け取った文書の記録", "受け取った文書の記録の打ち消し"]
    assert not any("監査に出さない" in row["after_json"] or office["name"] in row["after_json"] for row in rows)
    after = json.loads(rows[0]["after_json"])
    assert after["filled"] == ["document_version", "note"]
    shown = {field["field"]: field.get("after") for field in homecare_history._row({**rows[0], "actor_name": None})["fields"]}
    assert shown["記入のあった項目"] == "文書の版、備考"
    assert (after["patient_id"], after["kind"], after["received_on"]) == (patient, "care.plan_copy", "2026-06-01")


# ---- what is refused ----

@pytest.mark.parametrize(("field", "values"), [
    ("received_on", {"received_on": "2026-06-11"}), ("received_on", {"received_on": ""}),
    ("issued_on", {"issued_on": "2026-06-02"}), ("valid_until", {"valid_until": "2026-02-31"}),
    ("valid_until", {"valid_from": "2026-06-02", "valid_until": "2026-06-01"}),
    ("document_version", {"document_version": "版" * 61}), ("kind", {"kind": None}), ("values", {"unknown": 1})])
def test_a_field_that_cannot_be_right_is_refused(world, field, values):
    db, actor, patient, _outside, office = world
    with pytest.raises(records.InvalidFields) as refused:
        _receive(db, actor, patient, office, **values)
    assert refused.value.fields == [field]
    assert not db.execute("SELECT 1 FROM received_documents").fetchone()


def test_an_office_a_file_and_a_version_belong_to_the_same_patient(world):
    db, actor, patient, outside, office = world
    stranger = organizations.create(db, {"name": "合成の別事業所", "kind": "other", "phone": "000"}, actor=actor)
    theirs = _receive(db, actor, outside, office)
    letter = _receive(db, actor, patient, office, kind="care.letter")
    for field, value in (("organization_id", stranger["organization_id"]), ("file_id", _file(db, actor, outside)),
                         ("file_id", _file(db, actor, patient, withdrawn=True)), ("supersedes", theirs["receipt_id"]),
                         ("supersedes", letter["receipt_id"])):
        with pytest.raises(records.InvalidFields) as refused:
            _receive(db, actor, patient, office, **{field: value})
        assert refused.value.fields == [field]
    kept = _file(db, actor, patient)
    _receive(db, actor, patient, office, file_id=kept)
    db.execute("UPDATE patient_files SET withdrawn_by=?,withdrawn_at=2 WHERE file_id=?", (actor, kept))
    page = _page(db, patient)
    assert [row["file"]["withdrawn"] for row in page["items"] if row["file"]] == [True] and page["files"] == []


def test_a_patient_outside_the_scope_is_neither_read_nor_written(world):
    db, actor, patient, outside, office = world
    theirs = _receive(db, actor, outside, office)
    for refused in (lambda: _page(db, outside, allowed={11}), lambda: _receive(db, actor, outside, office, allowed={11}),
                    lambda: _reverse(db, actor, theirs, allowed={11})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            refused()
    assert _receive(db, actor, patient, office, allowed={11})["patient_id"] == patient
    assert {row["patient_id"] for row in _page(db, patient, allowed={11})["items"]} == {patient}


def test_a_resent_receipt_is_stored_once(world):
    db, actor, patient, _outside, office = world
    body = {"actor": actor, "request_key": "synthetic-request-key", "values": {
        "patient_id": patient, "kind": "care.letter", "received_on": TODAY, "organization_id": office["organization_id"]}}
    first, again = (homecare_api.write(db, "received-document.record", dict(body), registry=REGISTRY, allowed=None)
                    for _ in range(2))
    assert first == again and len(_page(db, patient)["items"]) == 1


# ---- the end of a period ----

def test_the_warning_goes_with_a_new_version_and_returns_with_its_reversal(world):
    db, actor, patient, _outside, office = world
    first = _receive(db, actor, patient, office, valid_until="2026-06-24")
    key = f"received:{first['receipt_id']}"
    assert _told(db, "2026-06-09") == []
    assert _told(db, "2026-06-10") == _told(db, "2026-06-24") == [("core.received_soon", key)]
    assert _told(db, "2026-06-25") == [("core.received_expired", key)]
    second = _receive(db, actor, patient, office, supersedes=first["receipt_id"], valid_until="2027-06-24")
    assert _told(db, "2026-06-25") == []
    key += f"/{_reverse(db, actor, second)['receipt_id']}"
    assert _told(db, "2026-06-25") == [("core.received_expired", key)]
    shown = next(row for row in notices.listing(db, REGISTRY, "2026-06-25")["items"] if row["key"] == key)
    assert shown["priority"] == "high" and "2026年6月24日まで" in shown["detail"] and shown["due"] == ""


def test_an_acknowledgement_ends_when_a_reversal_puts_the_version_back(world):
    db, actor, patient, _outside, office = world

    def shown():
        return [row["notice_id"] for row in notices.listing(db, REGISTRY, TODAY)["items"]
                if row["rule"] == "core.received_expired"]
    first = _receive(db, actor, patient, office, valid_until="2026-06-01")
    for _ in range(2):  # every return is a state of its own
        [notice] = shown()
        _write(db, "notice.ack", actor=actor, values={"notice_id": notice, "note": "合成"})
        assert shown() == []
        newer = _receive(db, actor, patient, office, supersedes=first["receipt_id"], valid_until="2027-06-01")
        assert shown() == []
        _reverse(db, actor, newer)
        assert len(shown()) == 1 and shown() != [notice]


def test_a_notice_outside_the_scope_is_neither_shown_nor_acknowledged(world):
    db, actor, patient, outside, office = world
    ours, theirs = (_receive(db, actor, who, office, valid_until="2026-06-01") for who in (patient, outside))

    def shown(allowed):
        items = homecare_api.read(db, "notices", {}, registry=REGISTRY, allowed=allowed)["items"]
        return {row["key"]: row["notice_id"] for row in items if row["rule"].startswith("core.received")}
    every, inside = shown(None), shown({11})
    our_key, their_key = f"received:{ours['receipt_id']}", f"received:{theirs['receipt_id']}"
    assert set(every) == {our_key, their_key} and set(inside) == {our_key}
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, "notice.ack", allowed={11}, actor=actor, values={"notice_id": every[their_key], "note": "合成"})
    _write(db, "notice.ack", allowed={11}, actor=actor, values={"notice_id": inside[our_key], "note": "合成"})
    assert shown({11}) == {} and set(shown(None)) == {their_key}


def test_the_days_before_the_warning_are_the_modules_setting(world):
    db, actor, patient, _outside, office = world
    _receive(db, actor, patient, office, valid_until="2026-06-13")
    _receive(db, actor, patient, office, kind="care.letter", valid_until="2026-06-11")
    assert len(_told(db, TODAY)) == 1  # the letter names no setting, so only its end is told
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, actor, [{"key": WARN, "value": 2, "expected_version": 0}],
                                    reason="合成", admin=True, resident=True)
    assert _told(db, TODAY) == [] and len(_told(db, "2026-06-11")) == 1


def test_the_nearest_end_joins_the_dates_of_the_patient_list(world):
    db, actor, patient, outside, office = world
    for until in ("2026-06-20", "2026-07-20"):
        _receive(db, actor, patient, office, valid_until=until)
    _receive(db, actor, outside, office)
    found, unavailable = homecare_outlook.for_patients(db, REGISTRY, [patient, outside], TODAY)
    assert (found, unavailable) == ({patient: {"outlook": [
        {"kind": "core.received_until", "date": "2026-06-20", "more": 1}]}}, [])
    assert homecare_outlook.for_patients(db, REGISTRY, [patient], "2026-06-21")[0][patient]["outlook"][0]["mark"] == "期限切れ"


def test_the_notices_take_the_same_number_of_queries_for_more_patients(world):
    db, actor, patient, outside, office = world
    _receive(db, actor, patient, office, valid_until="2026-06-01")
    one = _queries(db, lambda: received.alerts(db, REGISTRY, TODAY))
    for _ in range(5):
        _receive(db, actor, outside, office, valid_until="2026-06-01")
    assert _queries(db, lambda: received.alerts(db, REGISTRY, TODAY)) == one


# ---- declarations ----

def test_a_disabled_modules_receipts_stay_readable_and_offer_nothing(world):
    db, actor, patient, _outside, office = world
    row = _receive(db, actor, patient, office, valid_until="2026-06-01")
    off = Registry([], bundled=[CARE])
    page = _page(db, patient, registry=off)
    assert [(item["label"], item["enabled"], item["standing"]) for item in page["items"]] == [("合成の計画の写し", False, "")]
    assert page["kinds"] == {} and _told(db, TODAY, off) == [] and "received_kinds" in off.describe()
    for refused in (lambda: _receive(db, actor, patient, office, registry=off),
                    lambda: _reverse(db, actor, row, registry=off)):
        with pytest.raises(ValueError, match="module_disabled"):
            refused()


@pytest.mark.parametrize("declared", [
    {"other.copy": ReceivedKind("合成")}, {"care.Copy": ReceivedKind("合成")}, {"care.copy": "合成"},
    {"care.copy": ReceivedKind("合成", warn_days="care.unknown")}])
def test_a_malformed_declaration_is_refused(declared):
    with pytest.raises(ValueError):
        Module("care", "合成職種", settings=SETTINGS, received_kinds=declared)


@pytest.mark.parametrize("values", [{"label": ""}, {"label": "合成", "max_days": 14, "max_months": 6},
                                    {"label": "合成", "max_days": 0}, {"label": "合成", "order": 1}])
def test_a_malformed_kind_is_refused(values):
    with pytest.raises(ValueError, match="malformed received kind"):
        ReceivedKind(**values)


def test_pharmacy_alone_answers_as_before(db):
    pharmacy = homecare_catalog.registry(["pharmacy"])
    described = pharmacy.describe()
    assert "received_kinds" not in described and "core.received_until" not in described["outlook_kinds"]
    assert not [rule for rule in notices.listing(db, pharmacy, TODAY)["rules"] if "received" in rule]
