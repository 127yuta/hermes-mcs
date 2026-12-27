"""施設の1枚（#1184）: モジュールの項目の合流、範囲外の入居者の有無、読めないモジュール、処方の変更点のまとめ読み — 完全合成。"""
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_facilities as facilities
import homecare_facility_sheet as facility_sheet
import homecare_links as links
import homecare_modules
import homecare_records as records
import homecare_store
import pharmacy_copy as copying
import pharmacy_facility_sheet
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources
from homecare_testkit import REGISTRY, connect, first_staff
from rx_testkit import historical

DAY = "2026-12-20"


def _module(name, hook):
    return homecare_modules.Module(name, f"合成{name}", api=SimpleNamespace(facility_sheet=hook, WRITES={}))


def _registry(*modules):
    return homecare_modules.Registry([*homecare_catalog.registry(["pharmacy"]).modules[1:], *modules])


def _item(value, name="nursing", **changed):
    return {"label": "合成の項目", "value": value, "started_on": DAY, "caution": "",
            "basis": [{"kind": f"{name}.row", "id": 1}], **changed}


def _resident(db, actor, facility, name, *, unit=None, room="", order=None, **values):
    patient_id = records.create(db, "patient", {"name": name, "phone": "000-0000-0000", **values}, actor=actor,
                                registry=REGISTRY)["patient_id"]
    facilities.start_residency(db, {"patient_id": patient_id, "facility_id": facility, "unit_id": unit,
                                    "started_on": "2026-01-01", "room_label": room, "round_order": order}, actor=actor)
    return patient_id


def _rx(db, actor, patient_id, day, lines, *, kind="regular", institution="合成クリニック"):
    return historical(db, {"patient_id": patient_id, "issued_on": day, "institution": institution,
                           "prescription_kind": kind, "lines": [
                               {"drug_name": name, "dose": dose, "usage": "朝食後", "days": 14, "started_on": day}
                               for name, dose in lines]}, actor=actor)["prescription_id"]


@pytest.fixture
def home(tmp_path):
    db = connect(tmp_path / "homecare.db")
    actor = first_staff(db)["staff_id"]
    facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
    yield db, actor, facility
    db.close()


def _read(db, facility, registry=REGISTRY, *, allowed=None, **params):
    return homecare_api.read(db, "facility-sheet", {"facility": str(facility), "day": DAY, **params},
                             registry=registry, allowed=allowed)


def test_two_modules_items_stand_beside_each_resident_in_round_order(home):
    db, actor, facility = home
    second = _resident(db, actor, facility, "見本 二郎", order=2)
    first = _resident(db, actor, facility, "合成 一郎", order=1)
    asked = []

    def nursing(db, patient_ids, day):
        asked.append((patient_ids, day))
        return {first: [_item("看護の項目")]}

    found = _read(db, facility, _registry(_module("nursing", nursing)))
    assert asked == [((first, second), DAY)], "one call for everyone"
    assert [row["patient_id"] for row in found["items"]] == [first, second]
    assert [row["module"] for row in found["modules"]] == ["pharmacy", "nursing"] and found["unavailable"] == []
    assert found["items"][0]["modules"]["nursing"] == [_item("看護の項目")]
    assert found["items"][0]["modules"]["pharmacy"][0]["value"] == "この日までの処方の登録がありません。"
    assert set(found["items"][1]["modules"]) == {"pharmacy"}


def test_residents_outside_the_launch_are_only_told_to_exist_and_never_reach_a_module(home):
    db, actor, facility = home
    inside = _resident(db, actor, facility, "合成 範囲内")
    links.link(db, inside, 11, actor=actor)
    for name, room in (("合成 範囲外目印", 12), ("見本 範囲外目印", 13)):
        links.link(db, _resident(db, actor, facility, name), room, actor=actor)
    asked = []
    registry = _registry(_module("nursing", lambda db, ids, day: asked.append(ids) or {}))
    found = _read(db, facility, registry, allowed={11})
    assert asked == [(inside,)] and found["outside"] is True, "neither who nor how many"
    assert _read(db, facility, registry)["outside"] is False
    assert "範囲外目印" not in str(found)
    # A shared family name is not hinted at either: only the residents shown are compared.
    assert [row["display_name"] for row in found["items"]] == ["合成 範囲内"]


def _failing(error):
    def hook(db, patient_ids, day):
        raise error
    return hook


@pytest.mark.parametrize("hook", [
    _failing(RuntimeError("synthetic")),
    _failing(AttributeError("synthetic")),
    _failing(IndexError("synthetic")),
    _failing(OSError("synthetic")),
    lambda db, ids, day: None,
    lambda db, ids, day: {ids[0]: _item("並びではない")},
    lambda db, ids, day: {ids[0] + 1000: []},
    lambda db, ids, day: {ids[0]: [_item("正しい項目"), _item("")]},
    lambda db, ids, day: {ids[0]: [_item("余分な欄", disease="合成")]},
    lambda db, ids, day: {ids[0]: [_item("日付", started_on="12/20")]},
    lambda db, ids, day: {ids[0]: [_item("ほかの職種の根拠", basis=[{"kind": "pharmacy.row", "id": 1}])]},
])
def test_a_module_that_fails_or_breaks_the_contract_is_named_unavailable(home, hook):
    db, actor, facility = home
    _resident(db, actor, facility, "合成 一郎")
    found = _read(db, facility, _registry(_module("nursing", hook)))
    assert found["unavailable"] == [{"module": "nursing", "label": "合成nursing"}]
    assert [row["module"] for row in found["modules"]] == ["pharmacy"]
    assert set(found["items"][0]["modules"]) == {"pharmacy"}


def test_the_unit_must_belong_to_the_facility_and_limits_the_residents(home):
    db, actor, facility = home
    other = facilities.create_facility(db, {"name": "合成ホーム2"}, actor=actor)["facility_id"]
    unit = facilities.create_unit(db, {"facility_id": facility, "name": "北棟"}, actor=actor)["unit_id"]
    _resident(db, actor, facility, "合成 一郎")
    north = _resident(db, actor, facility, "合成 二郎", unit=unit)
    assert [row["patient_id"] for row in _read(db, facility, unit=str(unit))["items"]] == [north]
    for params, code in (({"unit": str(unit)}, "not_found"), ({"day": "2026-02-31"}, "bad_request")):
        with pytest.raises(ValueError, match=code):
            _read(db, other, **params)
    with pytest.raises(ValueError, match="bad_request"):
        homecare_api.read(db, "facility-sheet", {}, registry=REGISTRY)


def test_residents_sharing_a_family_name_carry_the_room_and_what_tells_them_apart(home):
    db, actor, facility = home
    for name, values in (("合成 花子", {"room": "201", "kana": "ゴウセイ ハナコ"}),
                         ("合成 花子", {"room": "202", "kana": "ゴウセイ ハルコ"}),
                         ("合成 花代", {"kana": "ゴウセイ ハナヨ", "birth_date": "1940-01-02"}),
                         ("合成 花世", {"room": "204", "kana": "ゴウセイ ハナヨ", "birth_date": "1941-01-02"}),
                         ("見本 太郎", {"room": "205"})):
        _resident(db, actor, facility, name, order=int(values.get("room", "203")), **values)
    assert [row["display_name"] for row in _read(db, facility)["items"]] == [
        "合成 花子（201・ゴウセイ ハナコ）", "合成 花子（202・ゴウセイ ハルコ）", "合成 花代（居室未登録・1940-01-02生）",
        "合成 花世（204・1941-01-02生）", "見本 太郎"]


# --- the pharmacy's part --------------------------------------------------------------------------------------------

def _pharmacy(db, facility, **params):
    return [row["modules"]["pharmacy"] for row in _read(db, facility, **params)["items"]]


def test_the_pharmacy_lists_what_the_newest_prescription_of_the_day_changed(home):
    db, actor, facility = home
    patient = _resident(db, actor, facility, "合成 一郎")
    before = _rx(db, actor, patient, "2026-12-01", [("合成錠A", "1錠"), ("合成錠B", "1錠")])
    current = _rx(db, actor, patient, "2026-12-15", [("合成錠A", "2錠"), ("別物カプセル", "1C")])
    _rx(db, actor, patient, "2026-12-25", [("後日の薬", "1錠")])
    [items] = _pharmacy(db, facility)
    rx = prescriptions.prescription(db, current)
    assert [item["value"] for item in items] == copying.compare_course(prescriptions.prescription(db, before), rx)
    assert {item["label"] for item in items} == {"処方の変更点（処方日 2026-12-15）"}
    assert [item["started_on"] for item in items] == ["2026-12-15", "2026-12-15", None]
    assert items[0]["basis"] == [{"kind": "pharmacy.prescription", "id": current},
                                 {"kind": "pharmacy.prescription", "id": before}]


def test_a_difference_that_cannot_be_decided_is_never_shown_as_no_change(home, monkeypatch):
    db, actor, facility = home
    same, first, elsewhere, unlinked, broken, extra = (
        _resident(db, actor, facility, f"患者{n} 合成", order=n) for n in range(1, 7))
    for patient, institutions in ((same, ("合成", "合成")), (first, ("合成",)), (elsewhere, ("合成", "別の合成")),
                                  (unlinked, ("合成", "")), (broken, ("合成", "合成")), (extra, ("合成", "合成"))):
        for day, institution in zip(("2026-12-01", "2026-12-15")[-len(institutions):], institutions):
            _rx(db, actor, patient, day, [("合成錠A", "1錠")], institution=institution)
    temporary = _rx(db, actor, extra, "2026-12-18", [("臨時の合成錠", "1錠")], kind="temporary")
    readable = copying.comparable
    db.execute("UPDATE pharmacy_prescription_lines SET drug_name='読めない行' WHERE prescription_id IN "
               "(SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=?)", (broken,))
    monkeypatch.setattr(copying, "comparable", lambda line: line["drug_name"] != "読めない行" and readable(line))
    found = _pharmacy(db, facility)
    assert found[0] == [{**found[0][0], "value": "前回（2026-12-01）の処方から変わりはありません。", "caution": ""}]
    for items in found[1:5]:
        assert len(items) == 1 and "変わりはありません" not in items[0]["value"]
        assert items[0]["caution"] == pharmacy_facility_sheet.CHECK
    assert [item["value"] for item in found[5]] == [
        "前回（2026-12-01）の処方から変わりはありません。", "臨時の処方が1件あります。前回の処方とは比べていません。"]
    assert found[5][1]["caution"] == pharmacy_facility_sheet.CHECK
    assert found[5][1]["basis"] == [{"kind": "pharmacy.prescription", "id": temporary}]


def test_a_start_day_that_was_not_recorded_is_said(home):
    db, actor, facility = home
    patient = _resident(db, actor, facility, "合成 一郎")
    _rx(db, actor, patient, "2026-12-01", [("合成錠A", "1錠")])
    current = _rx(db, actor, patient, "2026-12-15", [("合成錠A", "2錠")])
    db.execute("UPDATE pharmacy_prescription_lines SET started_on=NULL WHERE prescription_id=?", (current,))
    [[item]] = _pharmacy(db, facility)
    assert item["started_on"] is None and "開始日の記録がありません" in item["caution"]


def test_the_batched_partner_is_the_one_the_prescription_detail_uses(home):
    """Two patients of one clinic, a merged source and a newer prescription elsewhere never mix their partners."""
    db, actor, facility = home
    for order, name in enumerate(("合成 一郎", "見本 二郎"), 1):
        patient = _resident(db, actor, facility, name, order=order)
        for day, institution in (("2026-11-01", "旧名の合成医院"), ("2026-11-10", "別の合成医院"),
                                 (f"2026-12-0{order}", "合成医院")):
            _rx(db, actor, patient, day, [("合成錠A", f"{order}錠")], institution=institution)
    old, new = sources.find(db, "旧名の合成医院"), sources.find(db, "合成医院")
    sources.merge(db, old, new, "合成の統合", expected_version=sources.get(db, old)["version"], actor=actor)
    for row in _read(db, facility)["items"]:
        [item] = row["modules"]["pharmacy"]
        current = copying.newest_comparable(db, row["patient_id"])
        previous = copying.select_comparison(db, current)["previous"]
        assert previous["issued_on"] == "2026-11-01"
        assert [entry["id"] for entry in item["basis"]] == [current["prescription_id"], previous["prescription_id"]]


def _statements(tmp_path, residents):
    db = connect(tmp_path / f"{residents}.db")
    try:
        actor = first_staff(db)["staff_id"]
        facility = facilities.create_facility(db, {"name": "合成ホーム"}, actor=actor)["facility_id"]
        for number in range(residents):
            patient = _resident(db, actor, facility, f"患者{number} 合成", order=number + 1)
            links.link(db, patient, number + 1, actor=actor)
            _rx(db, actor, patient, "2026-12-01", [("合成錠A", "1錠")])
            _rx(db, actor, patient, "2026-12-15", [("合成錠A", "2錠")])
        seen = []
        db.set_trace_callback(seen.append)
        found = _read(db, facility, allowed=set(range(1, residents + 1)))
        db.set_trace_callback(None)
        assert len(found["items"]) == residents
        assert all("2錠" in row["modules"]["pharmacy"][0]["value"] for row in found["items"])
        return len(seen)
    finally:
        db.close()


def test_the_number_of_queries_does_not_grow_with_the_residents(tmp_path):
    assert _statements(tmp_path, 5) == _statements(tmp_path, 30) <= 20


def test_nothing_is_written_by_the_read(home):
    db, actor, facility = home
    _resident(db, actor, facility, "合成 一郎")
    before = db.total_changes
    with homecare_store.read_snapshot(db):
        facility_sheet.compose(db, REGISTRY, facility, None, DAY)
    assert db.total_changes == before
