"""Usage parsing: fixed spellings read into line fields, everything else comes back empty and unread."""
import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical, line as rx_line
import pharmacy_usage as usage

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def test_retired_free_text_routes_reject_even_formerly_valid_input(db):
    before = db.total_changes
    assert "usage.preview" not in pharmacy_api.WRITES and "usage" not in pharmacy_api.READS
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
    assert row["read"] == usage.read("1回1錠", "1日3回 朝昼夕食後")
    assert row["readable"] and row["read"]["daily_quantity"] == 3
    assert db.total_changes == before


def test_the_rule_table_reads_the_fixed_spellings():
    # 1日の回数と時点
    out = usage.read("", "1日3回 朝昼夕食後に服用")
    assert out["line_kind"] == "regular" and out["per_day"] == 3
    assert out["timings"] == ["waking" if False else "morning", "noon", "evening"] or set(out["timings"]) == {"morning", "noon", "evening"}
    assert out["unread"] == []
    # 1回量×回数から1日の量
    out = usage.read("1回2錠", "1日3回 朝昼夕食後")
    assert out["daily_quantity"] == 6.0 and out["quantity_unit"] == "錠"
    # 1日量の直接の書き方
    out = usage.read("", "1日4錠 2回に分けて")
    assert out["daily_quantity"] == 4.0 and out["per_day"] == 2
    # 頓用は頓用であって毎日の薬ではない
    out = usage.read("", "疼痛時 1回1錠 頓服")
    assert out["line_kind"] == "prn" and out["timings"] == []
    # 外用と注射
    assert usage.read("", "1日1回 貼付").get("line_kind") == "topical"
    assert usage.read("", "週1回 自己注射").get("line_kind") == "injection"
    assert usage.read("", "週1回 自己注射").get("interval_days") == 7
    assert usage.read("", "隔日 1回1錠").get("interval_days") == 2
    # 読めない型は空で返る（推測で埋めない）
    out = usage.read("", "だんだん減らして")
    assert out["line_kind"] == "" and out["per_day"] is None and out["unread"]
    assert usage.read("", "")["unread"] == []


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


def test_every_meal_and_the_prn_ceiling():
    import pharmacy_usage
    every = pharmacy_usage.read("1回1錠", "毎食後")
    assert every["timings"] == ["morning", "noon", "evening"] and every["unread"] == []
    assert every["line_kind"] == "regular"
    prn = pharmacy_usage.read("1回1錠", "頓服 1日3回まで")
    assert prn["line_kind"] == "prn" and prn["per_day"] is None and prn["daily_quantity"] is None
    for ceiling in ("不眠時 1日3回まで", "1日3回 以内", "1日3回以下", "1日3回を上限"):
        limited = pharmacy_usage.read("1回1錠", ceiling)
        assert limited["per_day"] is None and limited["daily_quantity"] is None
        assert limited["unread"]


def test_quantity_limits_and_conditional_usage_are_left_for_review(db):
    before = db.total_changes
    for text, unread in (
            ("1日3錠まで 疼痛時頓用", "1日3錠まで"),
            ("頓服 1日2錠", "1日2錠"),
            ("最大 1日2回", "最大1日2回"),
            ("1日2回を限度に不眠時", "1日2回を限度"),
            ("1日3回まで", "1日3回まで"),
            ("1日2〜3回に分けて", "1日2〜3回に分けて"),
            ("発熱時 1日2回", "1日2回"),
            ("必要に応じて 1日3錠", "1日3錠"),
            ("1日1.5mL 以内", "1日1.5mL以内"),
            ("1日3錠（上限）", "1日3錠（上限）")):
        read = usage.read("1回1錠", text)
        assert read["per_day"] is None and read["daily_quantity"] is None and read["quantity_unit"] == ""
        assert unread in "".join(read["unread"])
    assert db.total_changes == before


def test_a_limited_amount_is_not_multiplied_or_replaced_by_a_derived_daily_amount():
    for dose, text in (("1回2錠まで", "1日3回"), ("1回2錠を上限", "1日3回"), ("1回2錠", "1日3回 1日5錠を上限")):
        read = usage.read(dose, text)
        assert read["per_day"] == 3 and read["daily_quantity"] is None
        assert read["quantity_unit"] == "" and read["unread"]
    daily = usage.read("1日4錠", "2回に分けて")
    assert daily["daily_quantity"] == 4 and daily["quantity_unit"] == "錠" and daily["per_day"] == 2
    limited = usage.read("1回1錠", "朝食後 発熱時のみ 1日1回")
    assert limited["timings"] == ["morning"] and limited["line_kind"] == "" and not limited["per_day"]

    mixed = usage.read("1日2錠", "1日2回 1日3錠まで")
    assert mixed["daily_quantity"] == 2 and mixed["per_day"] == 2 and mixed["unread"] == ["1日3錠まで"]


@pytest.mark.parametrize("dose, text, unread", [
    ("", "11日1錠", "11日1錠"), ("1回1錠", "2日1回", "2日1回"), ("1回1錠", "3 日 2回", "3日2回"),
    ("1日1錠", "2日1回", "2日1回"), ("1回1錠", "1日2回または夜のみ3回", "または"),
    ("1回1錠", "毎週月曜日1回", "1回"), ("1回1錠", "隔日1回", "1回"),
    ("1回1錠", "1日2回・1日3回", "1日2回1日3回"), ("1回1錠", "1日2回又は3回", "又は"),
    ("1回1錠", "1日2-3回に分けて", "2-3回"), ("1回1錠", "1日2回〜1日3回", "2回〜1日3回"),
    ("1回1錠", "1日2回、3回", "2回3回"), ("1回1錠", "11回ずつ", "11回ずつ"),
    ("1回1錠", "1日25回", "25回"), ("1回1錠", "1日0回", "0回"),
    ("", "1日2錠 1日3錠", "1日2錠1日3錠"), ("", "1日2mg/kg", "2mg"),
])
def test_variable_or_partial_counts_do_not_fill_a_daily_dose(dose, text, unread):
    read = usage.read(dose, text)
    assert read["per_day"] is None and read["daily_quantity"] is None and read["quantity_unit"] == ""
    assert unread in "".join(read["unread"])


@pytest.mark.parametrize("dose", ["11回2錠", "0.1回2錠", "1回1錠 1回2錠", "1回2錠〜3錠", "1回0錠",
                                  "1回1錠 1回1包", "1日3錠 1回2錠"])
def test_ambiguous_amount_leaves_an_independent_daily_count(dose):
    read = usage.read(dose, "1日2回")
    assert read["per_day"] == 2 and read["daily_quantity"] is None
    assert read["quantity_unit"] == "" and read["unread"]


def test_identical_or_consistent_counts_and_amounts_stay_readable():
    assert usage.read("1回0.1錠", "1日3回")["daily_quantity"] == 0.3
    read = usage.read("1回0.1錠 1日0.3錠", "1日3回 毎日3回")
    assert read["daily_quantity"] == 0.3 and read["per_day"] == 3 and read["unread"] == []
    other = usage.read("1回1錠 1回1.0錠", "1 日 2回")
    assert other["daily_quantity"] == 2 and other["per_day"] == 2 and other["unread"] == []


@pytest.mark.parametrize("text", ["1日2回 朝は飲まない", "夕食後は服用しない", "毎食後 昼を除く", "朝夕以外 1日3回",
                                  "１日２回　朝食後は中止", "頓用不要", "毎日朝食後、金曜は休薬", "朝はなし"])
def test_exceptions_are_left_for_manual_review(text):
    result = usage.read("１回１錠", text)
    assert result == {**usage.read("", ""), "unread": ["１回１錠 " + text]}


def test_fullwidth_instructions_keep_the_original_unread_text():
    assert usage.read("１回０．１ｍＬ", "１日３回 朝昼夕食後") == usage.read("1回0.1mL", "1日3回 朝昼夕食後")
    assert usage.read("", "週１回 自己注射") == usage.read("", "週1回 自己注射")
    for text in ("１１日１錠", "１日２～３回", "１日２ｍｇ／ｋｇ", "１日２回まで"):
        read = usage.read("", text)
        assert read["daily_quantity"] is None and read["per_day"] is None
        assert read["unread"] == [text]
