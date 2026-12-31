"""処方せんの登録は電子式だけを受け付け、旧記録の自由記載は内容を推定せずに表示する。"""
import pytest

import homecare_catalog
import homecare_records as records
import pharmacy_api
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical, line as rx_line

REGISTRY = homecare_catalog.registry(["pharmacy"])


def test_retired_free_text_routes_reject_even_formerly_valid_input(db):
    before = db.total_changes
    for body in ({"dose": "1回1錠", "usage": "1日3回"}, {"dose": "X" * 61}, {"usage": "X" * 101},
                 {"usage": ["朝"]}, {"dose": 0}):
        with pytest.raises(ValueError, match="^bad_request$"):
            pharmacy_api.write(db, "usage.preview", body, actor=None, registry=REGISTRY)
        with pytest.raises(ValueError, match="^bad_request$"):
            pharmacy_api.read(db, "usage", body, registry=REGISTRY)
    assert before == db.total_changes


def test_legacy_review_reads_only_stored_inputs_and_does_not_change_them(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    historical(db, {"patient_id": patient, "issued_on": "2026-12-05",
                    "lines": [{"drug_name": "合成錠", "dose": "1回1錠", "usage": "1日3回 朝昼夕食後"}]},
               actor=actor)
    before = db.total_changes
    row, = pharmacy_api.read(db, "usage-review", {}, registry=REGISTRY)["items"]
    assert row["drug_name"] == "合成錠" and row["dose"] == "1回1錠" and row["usage"] == "1日3回 朝昼夕食後"
    assert "read" not in row and "readable" not in row
    restricted = pharmacy_api.read(db, "usage-review", {}, registry=REGISTRY, allowed=set())
    assert restricted["items"] == [] and restricted["truncated"] is False
    assert restricted["limit"] == pharmacy_api.OFFICE_LIST_LIMIT
    assert db.total_changes == before


def test_office_lists_link_only_to_the_revision_and_displayed_line_they_read(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    common = {"patient_id": patient, "issued_on": "2026-12-05", "institution": "合成医院"}
    names = ("合成錠", "同名錠", "同名錠")
    made = [historical(db, {**common, "lines": [{"drug_name": name} for name in names]}, actor=actor)
            for _ in range(3)]
    second, third = [record["prescription_id"] for record in made[1:]]
    # An old stored position can differ from the line's ordinal in the register.
    db.execute("UPDATE pharmacy_prescription_lines SET position=position+3 WHERE prescription_id=? AND position>1",
               (third,))
    db.execute("UPDATE pharmacy_prescriptions SET version=4 WHERE prescription_id=?", (third,))
    before = db.total_changes
    missing = pharmacy_api.read(db, "missing-starts", {}, registry=REGISTRY)["items"]
    usage = pharmacy_api.read(db, "usage-review", {}, registry=REGISTRY)["items"]
    assert [(row["prescription_id"], row["version"]) for row in missing[:2]] == [(third, 4), (second, 1)]
    assert [(row["prescription_id"], row["version"], row["position"], row["line_number"]) for row in usage[:4]] == [
        (third, 4, 1, 1), (third, 4, 5, 2), (third, 4, 6, 3), (second, 1, 1, 1)]
    assert db.total_changes == before


def _staff(db):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor):
    return records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor, registry=REGISTRY)["patient_id"]


def test_lines_carry_the_fields_and_validate(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    entered = rx_line("合成錠", usage="１日３回朝昼夕食後　服用", code="1013044400000000", amount="3",
                      timings=["evening", "morning", "morning", "noon"], days=7)
    rx = prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-20", "lines": [entered]}, actor=actor)
    line = prescriptions.prescription(db, rx["prescription_id"])["lines"][0]
    assert line["timings"] == ["evening", "morning", "noon"]  # sorted, deduplicated
    assert line["line_kind"] == "regular" and line["usage_read"] == "manual"
    assert line["per_day"] == 3 and line["daily_quantity"] == 3 and line["quantity_unit"] == "錠"
    # Rows without a code can only be read back from earlier ledgers.
    old = {"patient_id": patient, "issued_on": "2026-11-21", "lines": [{"drug_name": "合成錠B"}]}
    with pytest.raises(records.InvalidFields):
        prescriptions.create(db, old, actor=actor)
    plain = historical(db, old, actor=actor)
    line = prescriptions.prescription(db, plain["prescription_id"])["lines"][0]
    assert line["line_kind"] == "" and line["timings"] == [] and line["per_day"] is None and line["usage_read"] == ""
    # validation
    for bad_line, field in (({"drug_name": "x", "line_kind": "unknown"}, "line_kind"),
                            ({"drug_name": "x", "timings": ["midnight"]}, "timings"),
                            ({"drug_name": "x", "per_day": 0}, "per_day"),
                            ({"drug_name": "x", "per_day": 25}, "per_day"),
                            ({"drug_name": "x", "daily_quantity": -1}, "daily_quantity"),
                            ({"drug_name": "x", "daily_quantity": 3.0, "quantity_unit": ""}, "quantity_unit"),
                            ({"drug_name": "x", "interval_days": 0}, "interval_days"),
                            ({"drug_name": "x", "usage_read": "auto"}, "usage_read"),
                            ({"drug_name": "x", "usage_read": "rule"}, "usage_read")):
        with pytest.raises(records.InvalidFields) as error:
            prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-11-22", "lines": [entered | bad_line]}, actor=actor)
        assert any(field in name for name in error.value.fields)


# Each pair previously exercised free-text inference. They now exercise the boundary:
# an old dose/usage never makes a new line valid, and no interpretation is returned for display.
_WRITTEN = [
    ("", "1日3回 朝昼夕食後に服用"), ("1回2錠", "1日3回 朝昼夕食後"), ("", "1日4錠 2回に分けて"),
    ("", "疼痛時 1回1錠 頓服"), ("", "1日1回 貼付"), ("", "週1回 自己注射"), ("", "隔日 1回1錠"),
    ("", "だんだん減らして"), ("", ""), ("1回1錠", "毎食後"), ("1回1錠", "頓服 1日3回まで"),
    ("1回2錠まで", "1日3回"), ("1回2錠を上限", "1日3回"), ("1回2錠", "1日3回 1日5錠を上限"),
    ("1日4錠", "2回に分けて"), ("1回1錠", "朝食後 発熱時のみ 1日1回"), ("1日2錠", "1日2回 1日3錠まで"),
    ("", "11日1錠"), ("1回1錠", "2日1回"), ("1回1錠", "3 日 2回"), ("1日1錠", "2日1回"),
    ("1回1錠", "1日2回または夜のみ3回"), ("1回1錠", "毎週月曜日1回"), ("1回1錠", "隔日1回"),
    ("1回1錠", "1日2回・1日3回"), ("1回1錠", "1日2回又は3回"), ("1回1錠", "1日2-3回に分けて"),
    ("1回1錠", "1日2回〜1日3回"), ("1回1錠", "1日2回、3回"), ("1回1錠", "11回ずつ"), ("1回1錠", "1日25回"),
    ("1回1錠", "1日0回"), ("", "1日2錠 1日3錠"), ("", "1日2mg/kg"), ("1回0.1錠", "1日3回"),
    ("1回0.1錠 1日0.3錠", "1日3回 毎日3回"), ("1回1錠 1回1.0錠", "1 日 2回"),
    ("１回０．１ｍＬ", "１日３回 朝昼夕食後"), ("1回0.1mL", "1日3回 朝昼夕食後"), ("", "週１回 自己注射"),
    *((u, "1日2回") for u in ("11回2錠", "0.1回2錠", "1回1錠 1回2錠", "1回2錠〜3錠", "1回0錠", "1回1錠 1回1包", "1日3錠 1回2錠")),
    *(("", t) for t in ("１１日１錠", "１日２～３回", "１日２ｍｇ／ｋｇ", "１日２回まで")),
    *(("１回１錠", t) for t in ("1日2回 朝は飲まない", "夕食後は服用しない", "毎食後 昼を除く", "朝夕以外 1日3回",
                                "１日２回　朝食後は中止", "頓用不要", "毎日朝食後、金曜は休薬", "朝はなし")),
    *(("1回1錠", t) for t in ("不眠時 1日3回まで", "1日3回 以内", "1日3回以下", "1日3回を上限",
                              "1日3錠まで 疼痛時頓用", "頓服 1日2錠", "最大 1日2回", "1日2回を限度に不眠時", "1日3回まで",
                              "1日2〜3回に分けて", "発熱時 1日2回", "必要に応じて 1日3錠", "1日1.5mL 以内", "1日3錠（上限）")),
]


def test_old_text_never_supplies_a_direction_or_dose(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    ids = []
    for offset in range(0, len(_WRITTEN), prescriptions.MAX_LINES):
        group = _WRITTEN[offset:offset + prescriptions.MAX_LINES]
        original = [{"drug_name": "合成錠", "dose": amount, "usage": text} for amount, text in group]
        values = {"patient_id": patient, "issued_on": "2026-12-01", "lines": original}
        with pytest.raises(records.InvalidFields) as refused:
            prescriptions.create(db, values, actor=actor)
        assert all(f"lines.{i}.{key}" in refused.value.fields for i in range(1, len(group) + 1) for key in ("direction", "dosage"))
        saved = historical(db, values, actor=actor)
        ids.append(saved["prescription_id"])
    before = db.total_changes
    rows = pharmacy_api.read(db, "usage-review", {}, registry=REGISTRY)["items"]
    assert sorted({item["prescription_id"] for item in rows}) == ids
    assert not any({"read", "readable", "timings", "per_day", "daily_quantity"} & item.keys() for item in rows)
    rows.sort(key=lambda item: (item["prescription_id"], item["position"]))
    assert [(item["dose"], item["usage"]) for item in rows] == _WRITTEN
    for key in ids:
        for item in prescriptions.prescription(db, key)["lines"]:
            assert item["direction"] is None and item["dosage"] is None and item["per_day"] is None
            assert item["timings"] == [] and item["line_kind"] == "" and item["daily_quantity"] is None
    assert db.total_changes == before
