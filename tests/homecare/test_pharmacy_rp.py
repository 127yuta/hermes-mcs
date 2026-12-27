"""剤（Rp）の保存形式 0020、剤の規則、旧頓用の回数の読み替え、登録と確定の1承認（#1084 グループ①）。

設計 rx_design_v4 の 2.1〜2.10・3.14・3.15。データはすべて完全合成。新しい記号は関数の中で import する
（赤確認で収集エラーにせず、テスト名ごとに失敗を出すため）。"""
from contextlib import closing
from dataclasses import replace
import shutil

import pytest

import homecare_api
import homecare_history
import homecare_modules
import homecare_records as records
import homecare_store
from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import pharmacy_api
import pharmacy_module
import pharmacy_prescriptions as rx
from rx_separate_testkit import separate_decision
from rx_testkit import historical, line as drug

OLD_COLUMNS = ("prescription_id", "position", "drug_name", "code_system", "drug_code", "dose", "usage", "days",
               "started_on", "ended_on", "line_kind", "timings", "per_day", "daily_quantity", "quantity_unit",
               "interval_days", "usage_read", "one_pack", "mixing", "comment")
NEW_DEFAULTS = {"rp_no": None, "times": None, "total_quantity": None, "total_unit": "", "route": "",
                "administration": "", "mix_no": None, "pack_exclusion": "", "pack_exclusion_note": "", "kind_source": "",
                "direction": None, "dosage": None}
NEW_TABLES = ("pharmacy_prescription_prep_groups", "pharmacy_prescription_prep_members", "pharmacy_prescription_mixes")


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    import drug_catalog
    import pharmacy_drug_search
    monkeypatch.setattr(pharmacy_drug_search, "config", lambda: {})
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {})
    monkeypatch.setattr(pharmacy_api.copying, "generic_resolver", lambda: None)
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def _rp_line(name, rp, *, amount="1", **fields):
    return drug(name, rp, amount=amount, single=amount, **{
        "usage": "合成朝食後", "timings": ["morning"], "per_day": 1, "days": 14, "started_on": "2026-12-02",
        "ended_on": "2026-12-15", **fields})


def _prn_line(name, rp, **fields):
    return drug(name, rp, form="2", **{"usage": "合成疼痛時", "times": 10, "started_on": "2026-12-02", **fields})


def _new(pid, lines, **fields):
    return {"patient_id": pid, "issued_on": "2026-12-01", "institution": "合成クリニック", "lines": lines,
            "prep_groups": [], "mixes": [], **fields}


def _before_0020(tmp_path):
    """The pharmacy migrations the code before this change knew: every file numbered below 0020."""
    folder = tmp_path / "pharmacy-before-0020"
    folder.mkdir()
    for sql in pharmacy_module.MODULE.migrations.glob("*.sql"):
        if int(sql.name[:4]) < 20:
            shutil.copyfile(sql, folder / sql.name)
    return [homecare_modules.CORE, replace(pharmacy_module.MODULE, migrations=folder)]


def _quoted(db, table, columns, order):
    """Each value as SQLite's own literal: the storage type and the bytes, not a Python reading of them."""
    return [tuple(row) for row in db.execute(
        f"SELECT {','.join(f'quote({column})' for column in columns)} FROM {table} ORDER BY {order}")]


def _stored(db, prescription_id, *columns):
    return [tuple(row) for row in db.execute(
        f"SELECT {','.join(columns)} FROM pharmacy_prescription_lines WHERE prescription_id=? ORDER BY position",
        (prescription_id,))]


def _counts(db, *tables):
    return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables}


# ---- 2.1・2.2・2.4・4.1: 一方通行の migration、既存の行は書き換えない ----

def test_0020_adds_columns_and_tables_without_rewriting_existing_rows_and_is_one_way(tmp_path):
    old = _before_0020(tmp_path)
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, old)) as db:
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor)["patient_id"]
        db.execute("INSERT INTO pharmacy_prescriptions(patient_id, issued_on, institution, period_confirmed_by, "
                   "period_confirmed_at, created_at, updated_at) VALUES(?, '2026-12-01', '合成旧医院', ?, 5, 1, 1)",
                   (pid, actor))
        db.executemany(
            "INSERT INTO pharmacy_prescription_lines(prescription_id, position, drug_name, dose, usage, days, started_on, "
            "ended_on, line_kind, timings, per_day, daily_quantity, quantity_unit, one_pack, mixing, comment) "
            "VALUES(1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(1, "合成錠A", "1錠", "朝食後", 14, "2026-12-02", "2026-12-15", "regular", '["morning"]', 1, 1.5, "錠", 1,
              None, ""),
             (2, "合成頓用薬", "1錠", "疼痛時", 10, "2026-12-02", None, "prn", "[]", None, None, "", None, 1, "合成メモ"),
             (3, "合成外用薬", "", "1日2回 塗布", None, None, None, "topical", "[]", 2, None, "", None, None, "")])
        lines = _quoted(db, "pharmacy_prescription_lines", OLD_COLUMNS, "prescription_id, position")
        header = _quoted(db, "pharmacy_prescriptions", ("prescription_id", "version", "period_confirmed_by",
                                                        "period_confirmed_at", "updated_at"), "prescription_id")
    with closing(connect(path)) as db:
        assert _quoted(db, "pharmacy_prescription_lines", OLD_COLUMNS, "prescription_id, position") == lines
        assert _quoted(db, "pharmacy_prescriptions", ("prescription_id", "version", "period_confirmed_by",
                                                      "period_confirmed_at", "updated_at"), "prescription_id") == header
        added = [dict(row) for row in db.execute(
            f"SELECT {','.join(NEW_DEFAULTS)} FROM pharmacy_prescription_lines ORDER BY position")]
        assert added == [NEW_DEFAULTS] * 3
        assert _counts(db, *NEW_TABLES) == dict.fromkeys(NEW_TABLES, 0)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        # Reading reinterprets the old as-needed days; the historical row itself stays as it was.
        assert _stored(db, 1, "days", "times") == [(14, None), (10, None), (None, None)]
        # The SQL checks bound the new columns and tables (enumerations stay in Python).
        for sql in ("UPDATE pharmacy_prescription_lines SET rp_no=61 WHERE position=1",
                    "UPDATE pharmacy_prescription_lines SET times=0 WHERE position=1",
                    "UPDATE pharmacy_prescription_lines SET mix_no=21 WHERE position=1",
                    "UPDATE pharmacy_prescription_lines SET total_quantity=0 WHERE position=1",
                    "INSERT INTO pharmacy_prescription_prep_groups(prescription_id, group_no, kind) VALUES(1, 0, 'one_pack')",
                    "INSERT INTO pharmacy_prescription_prep_members(prescription_id, group_no, position) VALUES(1, 1, 61)",
                    "INSERT INTO pharmacy_prescription_mixes(prescription_id, mix_no, rp_no) VALUES(1, 1, 0)"):
            with pytest.raises(Exception):
                db.execute(sql)
    with pytest.raises(RuntimeError, match="newer than this code: pharmacy"):
        homecare_store.connect(path, old)


# ---- 2.5: 剤の規則 ----

def test_the_shared_fields_of_an_rp_and_the_legacy_grouping():
    import pharmacy_rp
    assert pharmacy_rp.RP_SHARED == ("usage", "line_kind", "kind_source", "timings", "per_day", "interval_days", "days",
                                     "times", "started_on", "ended_on", "route", "administration", "direction")
    base = {field: None for field in pharmacy_rp.RP_SHARED} | {
        "usage": "朝食後", "line_kind": "regular", "kind_source": "", "timings": ["morning"], "days": 14,
        "route": "", "administration": "", "rp_no": None}
    lines = [dict(base, drug_name="合成A"), dict(base, drug_name="合成B"), dict(base, drug_name="合成C", usage="夕食後"),
             dict(base, drug_name="合成D")]
    # Neighbours with every shared field equal are one rp; the same usage further down is another rp.
    assert pharmacy_rp.rp_numbers(lines) == [1, 1, 2, 3]
    # usage_read and the daily quantity belong to each drug, not to the rp.
    lines[1].update(usage_read="rule", daily_quantity=2.0, quantity_unit="錠")
    assert pharmacy_rp.rp_numbers(lines) == [1, 1, 2, 3]
    # A stored number on some lines but not all reads as old data throughout.
    assert pharmacy_rp.rp_numbers([dict(lines[0], rp_no=5), *lines[1:]]) == [1, 1, 2, 3]
    assert pharmacy_rp.rp_numbers([dict(line, rp_no=n) for line, n in zip(lines, (1, 2, 3, 3))]) == [1, 2, 3, 3]


def test_rp_numbers_are_required_consecutive_and_share_the_usage(ledger):
    db, actor, pid = ledger
    evening = {"usage": "合成夕食後", "timings": ["evening"]}
    saved = rx.create(db, _new(pid, [_rp_line("合成錠A", 1), _rp_line("合成錠B", 1), _rp_line("合成錠C", 2, **evening)]),
                      actor=actor)
    assert [line["rp_no"] for line in saved["lines"]] == [1, 1, 2]
    assert saved["rp_numbers"] == [1, 1, 2]
    assert rx.prescription(db, saved["prescription_id"]) == saved
    for lines, field in (([_rp_line("合成A", 1), _rp_line("合成B", None)], "lines.2.rp_no"),
                         ([_rp_line("合成A", None), _rp_line("合成B", 1)], "lines.1.rp_no"),
                         ([_rp_line("合成A", 1), _rp_line("合成B", 3, **evening)], "lines.2.rp_no"),
                         ([_rp_line("合成A", 2)], "lines.1.rp_no"),
                         ([_rp_line("合成A", 1), _rp_line("合成B", 2, **evening), _rp_line("合成C", 1)], "lines.3.rp_no"),
                         ([_rp_line("合成A", 61)], "lines.1.rp_no"),
                         ([_rp_line("合成A", 1), _rp_line("合成B", 1, usage="合成夕食後")], "lines.2.usage"),
                         ([_rp_line("合成A", 1), _rp_line("合成B", 1, supplements=[{"kind": "4", "text": "粉砕"}])],
                          "lines.2.direction"),
                         ([_rp_line("合成A", 1), _rp_line("合成B", 1, days=7, ended_on="2026-12-08")], "lines.2.days")):
        with pytest.raises(records.InvalidFields) as error:
            rx.create(db, _new(pid, lines), actor=actor)
        assert field in error.value.fields, (lines, error.value.fields)
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1


def test_sixty_electronic_prescription_lines_round_trip(ledger):
    db, actor, pid = ledger
    lines = [_rp_line(f"合成薬{n}", n) for n in range(1, 61)]
    saved = rx.create(db, _new(pid, lines), actor=actor)
    assert saved["rp_numbers"] == list(range(1, 61))
    assert [row["drug_name"] for row in saved["lines"]] == [row["drug_name"] for row in lines]
    assert rx.prescription(db, saved["prescription_id"]) == saved
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, _new(pid, [*lines, _rp_line("合成追加", 60)]), actor=actor)
    assert error.value.fields == ["lines.61"]


@pytest.mark.parametrize("line, field", [
    *[(_rp_line("合成錠", 1, daily_quantity=n, quantity_unit="錠"), "lines.1.daily_quantity")
      for n in (float("nan"), float("inf"), 10**350)],
    *[(_prn_line("合成頓", 1, total_quantity=n), "lines.1.total_quantity")
      for n in (float("nan"), float("inf"), 10**350)],
    (_rp_line("合成錠", 1, times=3), "lines.1.times"),                                 # 回数は頓用だけ
    (_rp_line("合成錠", 1, total_quantity=14, total_unit="錠"), "lines.1.total_quantity"),  # 定時の内服に総量は無い
    (_rp_line("合成錠", 1, route="intravenous"), "lines.1.route"),                    # 経路は注射だけ
    (_rp_line("合成錠", 1, administration="持続"), "lines.1.administration"),
    (drug("合成注", 1, form="5", route="by_mouth"), "lines.1.route"),  # 経路は列挙から
    (_prn_line("合成頓", 1, total_unit=""), "lines.1.total_unit"),                     # 総量には単位
    (_prn_line("合成頓", 1, total_quantity=12), "lines.1.total_quantity"),             # 回数×1回量と食い違う
    (_prn_line("合成頓", 1, days=10), "lines.1.days"),                                 # 頓用は日数と回数を両方持たない
    (_prn_line("合成頓", 1, times=1000, total_quantity=None, total_unit=""), "lines.1.times"),
    (_rp_line("合成錠", 1, kind_source="guess"), "lines.1.kind_source"),
    (_rp_line("合成錠", 1, kind_source="usage"), "lines.1.kind_source"),
    (_rp_line("合成錠", 1, kind_source="master"), "lines.1.kind_source"),
    (_rp_line("合成錠", 1, pack_exclusion="damp"), "lines.1.pack_exclusion"),
    (_rp_line("合成錠", 1, pack_exclusion="other"), "lines.1.pack_exclusion_note"),    # 「その他」は補足が必須
    (_rp_line("合成錠", 1, pack_exclusion_note="理由だけ"), "lines.1.pack_exclusion_note"),
    (_rp_line("合成錠", 1, mix_no=21), "lines.1.mix_no"),
])
def test_each_kind_takes_only_its_own_fields(ledger, line, field):
    db, actor, pid = ledger
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, _new(pid, [line]), actor=actor)
    assert field in error.value.fields


def test_the_fields_each_kind_takes_are_saved(ledger):
    db, actor, pid = ledger
    lines = [_prn_line("合成頓用錠", 1, kind_source="manual", pack_exclusion="prn"),
             drug("合成軟膏", 2, form="3", usage="合成塗布", amount="50", unit="g", kind_source="manual",
                  started_on="2026-12-02"),
             drug("合成注射液", 3, form="5", unit="袋", route="central_venous", administration="持続 40mL/時",
                  days=14, kind_source="manual", started_on="2026-12-02"),
             _rp_line("合成錠", 4, pack_exclusion="other", pack_exclusion_note="合成の理由")]
    saved = rx.create(db, _new(pid, lines), actor=actor)
    assert [(line["times"], line["total_quantity"], line["total_unit"]) for line in saved["lines"]] == [
        (10, 10.0, "錠"), (None, 50.0, "g"), (None, 1.0, "袋"), (None, None, "")]
    assert [(line["route"], line["administration"]) for line in saved["lines"]][2] == ("central_venous", "持続 40mL/時")
    assert [line["kind_source"] for line in saved["lines"]] == ["manual", "manual", "manual", ""]
    assert [(line["pack_exclusion"], line["pack_exclusion_note"]) for line in saved["lines"]] == [
        ("prn", ""), ("", ""), ("", ""), ("other", "合成の理由")]


@pytest.mark.parametrize("route", ["peripheral_iv_drip", "continuous_iv", "epidural"])
def test_the_routes_added_after_the_pharmacist_review_are_saved_and_named(ledger, route):
    import pharmacy_copy
    import pharmacy_rp
    db, actor, pid = ledger
    line = drug("合成注射液", 1, form="5", unit="袋", route=route, days=14, kind_source="manual", started_on="2026-12-02")
    saved = rx.create(db, _new(pid, [line]), actor=actor)
    assert saved["lines"][0]["route"] == route
    assert pharmacy_copy._injection(saved["lines"][0]) == [pharmacy_rp.ROUTES[route]]


def test_free_text_never_supplies_a_missing_structured_dose(ledger):
    db, actor, pid = ledger
    row = _prn_line("合成錠", 1)
    del row["dosage"]
    for text in ("1錠", "0.5 錠", "２カプセル", "", "1〜2錠", "適量", "1錠 朝", "1錠まで", "1錠以下",
                 "1錠／回", "1錠と半錠", "1錠/日", "1mg/kg", "1mg/mL", "0錠", None):
        with pytest.raises(records.InvalidFields) as error:
            rx.create(db, _new(pid, [dict(row, dose=text)]), actor=actor)
        assert "lines.1.dosage" in error.value.fields
    assert not rx.for_patient(db, pid)


@pytest.mark.parametrize("amount, unit, normalized, exact, wrong", [
    ("0.00001", "mg", "mg", 0.00003, 0.0001), ("0.33333", "g", "g", 0.99999, 1),
    ("０．１", "ｍｇ", "mg", 0.3, 0.300001), ("1", "ｍｇ", "mg", 3, 9), ("1", "㎎", "mg", 3, 9),
    ("1", "組", "組", 3, 9), ("２", "カプセル", "カプセル", 6, 9), ("0.5", "錠", "錠", 1.5, 3),
])
def test_prn_total_uses_decimal_product_and_equivalent_units(ledger, amount, unit, normalized, exact, wrong):
    db, actor, pid = ledger
    line = _prn_line("合成薬", 1, amount=amount, unit=unit, times=3)
    with pytest.raises(records.InvalidFields) as exc:
        rx.create(db, _new(pid, [dict(line, total_quantity=wrong)]), actor=actor)
    assert "lines.1.total_quantity" in exc.value.fields
    saved = rx.create(db, _new(pid, [line]), actor=actor)
    assert saved["lines"][0]["total_quantity"] == exact
    assert saved["lines"][0]["total_unit"] == normalized


def test_legacy_prn_total_stays_readable_but_cannot_be_reused_as_a_structured_dose(ledger):
    db, actor, pid = ledger
    original = {"drug_name": "合成薬", "rp_no": 1, "line_kind": "prn", "usage": "合成疼痛時", "dose": "0.33333333g",
                "times": 3, "total_unit": "g", "total_quantity": 1, "code_system": "mhlw_medicine", "drug_code": "690000001"}
    other = {**original, "drug_code": "690000002", "total_quantity": 0.99999999}
    saved = historical(db, _new(pid, [original, other]), actor=actor)
    key = saved["prescription_id"]
    old, current = rx.prescription(db, key)["lines"]
    assert (old["total_quantity"], current["total_quantity"]) == (1, 0.99999999)
    for lines in ([current, old], [old, old], [{**old, "drug_code": other["drug_code"]}],
                  [{**old, "drug_name": "別の合成薬"}], [{**old, "dose": "0.33333332g"}],
                  [{**old, "times": 4}], [{**old, "total_quantity": 1.0000001}]):
        values = {"lines": lines, "prep_groups": [], "mixes": [], "note": "合成訂正"}
        with pytest.raises(records.InvalidFields):
            rx.draft(db, values, prescription_id=key)
        with pytest.raises(records.InvalidFields):
            rx.update(db, key, values, actor=actor, expected_version=saved["version"])
    with pytest.raises(records.InvalidFields):
        rx.create(db, _new(pid, [old]), actor=actor)
    # Even after transcription, a rounded historical total cannot override the product of the new amount and count.
    transcribed = _prn_line("合成薬", 1, amount="0.33333", unit="g", times=3)
    values = {"lines": [dict(transcribed, total_quantity=old["total_quantity"])], "prep_groups": [], "mixes": []}
    with pytest.raises(records.InvalidFields) as stale:
        rx.update(db, key, values, actor=actor, expected_version=saved["version"])
    assert "lines.1.total_quantity" in stale.value.fields
    for amount in ("0.00000001", "0.33333333"):
        with pytest.raises(records.InvalidFields) as invalid:
            rx.create(db, _new(pid, [_prn_line("合成薬", 1, amount=amount, unit="g", times=3)]), actor=actor)
        assert "lines.1.dosage.amount" in invalid.value.fields
    assert rx.prescription(db, key) == saved
    corrected = rx.update(db, key, dict(values, lines=[transcribed, dict(transcribed, drug_code=other["drug_code"])]),
                          actor=actor, expected_version=saved["version"])
    assert [(line["drug_code"], line["total_quantity"]) for line in corrected["lines"]] == [
        (original["drug_code"], 0.99999), (other["drug_code"], 0.99999)]


# ---- 2.5・2.7: 過去の処方は自動変換せず、訂正では全行を電子式にする ----

def test_a_legacy_prescription_needs_all_lines_transcribed_before_correction(ledger):
    db, actor, pid = ledger
    old = [{"drug_name": f"合成錠{i}", "dose": "1錠", "usage": usage, "days": 14, "line_kind": "regular",
            "started_on": "2026-12-02", "ended_on": "2026-12-15"}
           for i, usage in enumerate(("朝食後", "朝食後", "夕食後"))]
    with pytest.raises(records.InvalidFields):
        rx.create(db, _new(pid, old), actor=actor)
    legacy = historical(db, _new(pid, old), actor=actor)
    assert [line["rp_no"] for line in legacy["lines"]] == [None, None, None]
    assert legacy["rp_numbers"] == [1, 1, 2] and legacy["prep_groups"] == [] and legacy["mixes"] == []
    rid = legacy["prescription_id"]
    confirmed = rx.confirm_periods(db, rid, expected_version=1, actor=actor, registry=REGISTRY)
    lines = [_rp_line(row["drug_name"], number, usage="合成" + row["usage"])
             for row, number in zip(confirmed["lines"], confirmed["rp_numbers"])]
    for patch in ({"prescriber": "合成 医師"}, {"lines": [*lines[:2], old[2]], "prep_groups": [], "mixes": []}):
        with pytest.raises(records.InvalidFields):
            rx.update(db, rid, patch, expected_version=confirmed["version"], actor=actor)
    assert rx.prescription(db, rid) == confirmed
    saved = rx.update(db, rid, {"prescriber": "合成 医師", "lines": lines, "prep_groups": [], "mixes": []},
                      expected_version=confirmed["version"], actor=actor)
    assert _stored(db, rid, "rp_no") == [(1,), (1,), (2,)]
    assert saved["prescriber"] == "合成 医師"
    assert saved["period_confirmed_at"] == confirmed["period_confirmed_at"]


def test_old_prn_days_are_read_as_times_but_new_entries_require_times(ledger):
    db, actor, pid = ledger
    made = historical(db, _new(pid, [
        {"drug_name": "合成頓用薬", "line_kind": "prn", "dose": "1錠", "usage": "疼痛時", "days": 10,
         "started_on": "2026-12-02"},
        {"drug_name": "合成薬", "days": 5, "started_on": "2026-12-02"}]), actor=actor)
    rid = made["prescription_id"]
    read = rx.prescription(db, rid)
    assert [(line["days"], line["times"]) for line in read["lines"]] == [(None, 10), (5, None)]
    assert _stored(db, rid, "days", "times") == [(10, None), (5, None)]
    confirmed = rx.confirm_periods(db, rid, expected_version=read["version"], actor=actor, registry=REGISTRY)
    with pytest.raises(records.InvalidFields):
        rx.update(db, rid, {"note": "合成メモ"}, expected_version=confirmed["version"], actor=actor)
    assert _stored(db, rid, "days", "times") == [(10, None), (5, None)]
    lines = [_prn_line("合成頓用薬", 1), _rp_line("合成薬", 2, days=5, ended_on=None)]
    values = {"lines": lines, "prep_groups": [], "mixes": [], "note": "合成メモ"}
    kept = rx.update(db, rid, values, expected_version=confirmed["version"], actor=actor)
    assert _stored(db, rid, "days", "times") == [(None, 10), (5, None)]
    assert kept["period_confirmed_at"] == confirmed["period_confirmed_at"]
    sent = [dict(lines[0], days=10, times=None), lines[1]]
    with pytest.raises(records.InvalidFields) as error:
        rx.update(db, rid, dict(values, lines=sent), expected_version=kept["version"], actor=actor)
    assert "lines.1.times" in error.value.fields and rx.prescription(db, rid) == kept
    moved = [dict(lines[0], started_on="2026-12-03"), lines[1]]
    dropped = rx.update(db, rid, dict(values, lines=moved), expected_version=kept["version"], actor=actor)
    assert dropped["period_confirmed_at"] is None


def test_confirmation_survives_totals_counts_groups_and_drops_on_dates_and_days(ledger):
    db, actor, pid = ledger
    made = rx.create(db, _new(pid, [_rp_line("合成錠A", 1), _rp_line("合成錠B", 1), _prn_line("合成頓用錠", 2)]),
                     actor=actor)
    rid = made["prescription_id"]
    confirmed = rx.confirm_periods(db, rid, expected_version=1, actor=actor, registry=REGISTRY)
    lines = [dict(line) for line in confirmed["lines"]]
    lines[2] = _prn_line("合成頓用錠", 2, times=20)
    lines[1].update(pack_exclusion="moisture")
    group = {"group_no": 1, "kind": "one_pack", "label": "包A", "timings": ["morning"], "note": "", "positions": [1]}
    kept = rx.update(db, rid, {"lines": lines, "prep_groups": [group], "mixes": []},
                     expected_version=confirmed["version"], actor=actor)
    assert kept["period_confirmed_at"] == confirmed["period_confirmed_at"]
    assert kept["lines"][2]["times"] == 20 and kept["prep_groups"][0]["positions"] == [1]
    longer = [dict(line, days=28, ended_on="2026-12-29") if line["rp_no"] == 1 else line for line in kept["lines"]]
    dropped = rx.update(db, rid, {"lines": longer, "prep_groups": kept["prep_groups"], "mixes": []},
                        expected_version=kept["version"], actor=actor)
    assert dropped["period_confirmed_at"] is None and dropped["period_confirmed_by"] is None


def test_period_confirmation_follows_drugs_across_reordering_but_not_an_exchange(ledger):
    """剤移動で行順だけが変わっても確定を保ち、薬ごとの期間の入れ替えでは落とす。"""
    db, actor, pid = ledger
    first = _rp_line("合成錠A", 1, drug_code="690000001", started_on="2026-12-01", ended_on="2026-12-14")
    second = _rp_line("合成錠B", 2, drug_code="690000002", started_on="2026-12-15", ended_on="2026-12-28")
    made = rx.create(db, _new(pid, [first, second]), actor=actor)
    rid = made["prescription_id"]
    confirmed = rx.confirm_periods(db, rid, expected_version=1, actor=actor, registry=REGISTRY)
    reordered = [dict(second, rp_no=1), dict(first, rp_no=2)]
    kept = rx.update(db, rid, {"lines": reordered, "prep_groups": [], "mixes": []},
                     expected_version=confirmed["version"], actor=actor)
    assert kept["period_confirmed_at"] == confirmed["period_confirmed_at"]
    exchanged = [dict(second, rp_no=1, started_on=first["started_on"], ended_on=first["ended_on"]),
                 dict(first, rp_no=2, started_on=second["started_on"], ended_on=second["ended_on"])]
    dropped = rx.update(db, rid, {"lines": exchanged, "prep_groups": [], "mixes": []},
                        expected_version=kept["version"], actor=actor)
    assert dropped["period_confirmed_at"] is None and dropped["period_confirmed_by"] is None


def test_period_matching_does_not_trust_a_removed_product_code():
    """通常の訂正入力はコード必須だが、照合自身もコード消失を同名のまま信用しない。"""
    coded = {"drug_name": "合成錠A", "code_system": "mhlw_medicine", "drug_code": "690000001",
             "started_on": "2026-12-01", "ended_on": "2026-12-14", "days": 14,
             "usage": "合成朝食後", "line_kind": "regular", "timings": ["morning"], "per_day": 1,
             "direction": {}}
    uncoded = {**coded, "code_system": "", "drug_code": ""}
    assert not rx._same_periods([coded], [uncoded])
    # 逆方向（コードのない過去行をコード付きへ転記する）は同名なら同じ薬として追える。
    assert rx._same_periods([uncoded], [coded])


def test_period_confirmation_distinguishes_repeated_courses_of_one_product(ledger):
    """同じ薬が朝・夕の別経過で並ぶときも、期間の付け替えを確定済みのままにしない。"""
    db, actor, pid = ledger

    def course(usage, timing, rp_no, started, ended):
        return _rp_line("合成同一錠", rp_no, drug_code="690000009", usage=usage, timings=[timing],
                        started_on=started, ended_on=ended)

    morning = course("合成朝食後", "morning", 1, "2026-12-01", "2026-12-14")
    evening = course("合成夕食後", "evening", 2, "2026-12-15", "2026-12-28")
    made = rx.create(db, _new(pid, [morning, evening]), actor=actor)
    rid = made["prescription_id"]
    confirmed = rx.confirm_periods(db, rid, expected_version=1, actor=actor, registry=REGISTRY)
    reordered = [dict(evening, rp_no=1), dict(morning, rp_no=2)]
    kept = rx.update(db, rid, {"lines": reordered, "prep_groups": [], "mixes": []},
                     expected_version=confirmed["version"], actor=actor)
    assert kept["period_confirmed_at"] == confirmed["period_confirmed_at"]
    exchanged = [dict(evening, rp_no=1, started_on=morning["started_on"], ended_on=morning["ended_on"]),
                 dict(morning, rp_no=2, started_on=evening["started_on"], ended_on=evening["ended_on"])]
    dropped = rx.update(db, rid, {"lines": exchanged, "prep_groups": [], "mixes": []},
                        expected_version=kept["version"], actor=actor)
    assert dropped["period_confirmed_at"] is None and dropped["period_confirmed_by"] is None


def test_period_confirmation_tracks_repeated_doses_as_legacy_lines_gain_codes():
    """コード追加と同時に用量別の期間を入れ替えると再確認を求める。"""
    def line(day, amount, code=""):
        return {"drug_name": "合成錠", "drug_code": code, "code_system": "mhlw_medicine" if code else "",
                "started_on": day, "ended_on": day, "days": 1, "usage": "合成朝食後",
                "direction": {"form": "1"}, "dosage": {"amount": amount, "unit": "錠"}}

    first, second = "2026-12-01", "2026-12-02"
    before = [line(first, "1"), line(second, "2")]
    coded = [line(first, "1", "690000009"), line(second, "2", "690000009")]
    assert rx._same_periods(before, coded[::-1])
    assert rx._same_periods(before, [coded[0], line(second, "3", "690000009")])
    assert not rx._same_periods(before, [line(first, "2", "690000009"), line(second, "1", "690000009")])
    assert not rx._same_periods([before[0], coded[1]], [line(second, "1", "690000009"),
                                                        line(first, "2", "690000009")])
    other = dict(before[1], usage="合成夕食後")
    corrected = [dict(coded[0], usage="合成昼食後"), dict(other, drug_code="690000008", code_system="mhlw_medicine")]
    assert rx._same_periods([coded[0], other], corrected[::-1])
    assert not rx._same_periods([coded[0], other], [dict(corrected[0], started_on=second, ended_on=second),
                                                   dict(corrected[1], started_on=first, ended_on=first)])


def test_period_confirmation_distinguishes_doses_of_one_product_and_usage(ledger):
    """同じ薬・同じ用法で用量だけが違う剤の期間を入れ替えたら確定を外し、期間を変えない量の訂正では保つ。"""
    db, actor, pid = ledger

    def course(amount, rp_no, started, ended):
        return _rp_line("合成同一錠", rp_no, amount=amount, drug_code="690000009",
                        started_on=started, ended_on=ended)

    one = course("1", 1, "2026-12-01", "2026-12-14")
    two = course("2", 2, "2026-12-15", "2026-12-28")
    made = rx.create(db, _new(pid, [one, two]), actor=actor)
    rid = made["prescription_id"]
    confirmed = rx.confirm_periods(db, rid, expected_version=1, actor=actor, registry=REGISTRY)
    three = course("3", 2, two["started_on"], two["ended_on"])
    corrected = rx.update(db, rid, {"lines": [one, three], "prep_groups": [], "mixes": []},
                          expected_version=confirmed["version"], actor=actor)
    assert corrected["period_confirmed_at"] == confirmed["period_confirmed_at"]
    exchanged = [dict(one, started_on=three["started_on"], ended_on=three["ended_on"]),
                 dict(three, started_on=one["started_on"], ended_on=one["ended_on"])]
    dropped = rx.update(db, rid, {"lines": exchanged, "prep_groups": [], "mixes": []},
                        expected_version=corrected["version"], actor=actor)
    assert dropped["period_confirmed_at"] is None and dropped["period_confirmed_by"] is None


def test_period_confirmation_tells_apart_one_code_under_two_names():
    """同じ薬品コードで薬品名が違う2経過の期間を入れ替えたら、期間確認を残さない。"""
    def course(name, started, ended):
        return {"drug_name": name, "code_system": "mhlw_medicine", "drug_code": "690000009",
                "started_on": started, "ended_on": ended, "days": 14, "usage": "合成朝食後",
                "line_kind": "regular", "timings": ["morning"], "per_day": 1, "direction": {}}

    first = course("合成名錠N1", "2026-12-01", "2026-12-14")
    second = course("合成名錠N2", "2026-12-15", "2026-12-28")
    assert rx._same_periods([first, second], [second, first])
    exchanged = [dict(first, started_on=second["started_on"], ended_on=second["ended_on"]),
                 dict(second, started_on=first["started_on"], ended_on=first["ended_on"])]
    assert not rx._same_periods([first, second], exchanged)


def test_period_confirmation_ignores_a_total_only_correction_of_a_topical_drug():
    """外用薬の分量は総量なので、同じ外用薬・用法の2剤で総量だけを直しても期間確認を残す。内服の1日量は区別する。"""
    def course(form, amount, started, ended):
        return {"drug_name": "合成外用剤", "code_system": "mhlw_medicine", "drug_code": "690000010",
                "started_on": started, "ended_on": ended, "days": 14, "usage": "合成患部塗布",
                "line_kind": "topical" if form == "3" else "regular", "timings": [], "per_day": None,
                "direction": {"form": form, "form_name": "", "code": "0X0XXXXXXXXX0000", "edition": "20251101",
                              "supplements": []},
                "dosage": {"amount": amount, "unit": "g", "potency": "1", "standard_unit": "", "conversion": "",
                           "portions": [], "single": ""}}

    for form, kept in (("3", True), ("1", False)):
        before = [course(form, "10", "2026-12-01", "2026-12-14"), course(form, "20", "2026-12-15", "2026-12-28")]
        corrected = [course(form, "20", "2026-12-01", "2026-12-14"), course(form, "10", "2026-12-15", "2026-12-28")]
        assert rx._same_periods(before, corrected) is kept, form


# ---- 2.8: update の引継ぎ4通りと stale_client ----

def test_update_carries_groups_requires_both_keys_and_refuses_a_stale_screen(ledger):
    db, actor, pid = ledger
    group = {"group_no": 1, "kind": "one_pack", "label": "包A", "timings": ["morning"], "note": "", "positions": [1, 2]}
    made = rx.create(db, _new(pid, [_rp_line("合成錠A", 1), _rp_line("合成錠B", 1)], prep_groups=[group]), actor=actor)
    rid = made["prescription_id"]
    # Only the header changes: lines, groups and mixes carry over.
    head = rx.update(db, rid, {"prescriber": "合成 医師"}, expected_version=1, actor=actor)
    assert head["lines"] == made["lines"] and head["prep_groups"] == made["prep_groups"] == [group]
    assert head["mixes"] == []
    # Lines with rp numbers bring both keys (empty lists are fine); a missing one is never filled from before.
    for missing in ("prep_groups", "mixes"):
        values = {"lines": head["lines"], "prep_groups": [group], "mixes": []}
        del values[missing]
        with pytest.raises(records.InvalidFields) as error:
            rx.update(db, rid, values, expected_version=head["version"], actor=actor)
        assert error.value.fields == [missing]
    # Lines without rp numbers on a record of the new form: the screen is older than the record.
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, rid, {"lines": [dict(line, rp_no=None) for line in head["lines"]]},
                  expected_version=head["version"], actor=actor)
    assert rx.prescription(db, rid) == head
    # An old screen cannot write over historical lines. A fully transcribed correction is allowed.
    old = historical(db, _new(pid, [{"drug_name": "合成旧", "days": 7}]), actor=actor)
    with pytest.raises(records.InvalidFields):
        rx.update(db, old["prescription_id"], {"lines": [{"drug_name": "合成旧", "days": 14}]},
                  expected_version=1, actor=actor)
    edited = rx.update(db, old["prescription_id"], {"lines": [_rp_line("合成旧", 1)], "prep_groups": [], "mixes": []},
                       expected_version=1, actor=actor)
    assert edited["lines"][0]["days"] == 14 and edited["prep_groups"] == [] and edited["mixes"] == []

    assert "stale_client" in homecare_api.ERRORS


def test_empty_lines_are_invalid_fields_not_a_stale_screen(ledger):
    db, actor, pid = ledger
    group = {"group_no": 1, "kind": "one_pack", "label": "", "timings": ["morning"], "note": "", "positions": [1]}
    made = rx.create(db, _new(pid, [_rp_line("合成錠A", 1)], prep_groups=[group]), actor=actor)
    rid = made["prescription_id"]
    # An explicit empty array is malformed input, reported per-field. It is never an old screen,
    # even on a record of the rp form whose corrections normally refuse missing instructions.
    with pytest.raises(records.InvalidFields) as error:
        rx.update(db, rid, {"lines": []}, expected_version=1, actor=actor)
    assert error.value.fields == ["lines"]
    assert rx.prescription(db, rid) == made
    # Creation answers the same way.
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, _new(pid, []), actor=actor)
    assert error.value.fields == ["lines"]
    # A genuine old screen is still refused: lines without rp numbers on a record of the new form.
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, rid, {"lines": [dict(line, rp_no=None) for line in made["lines"]]},
                  expected_version=1, actor=actor)
    assert rx.prescription(db, rid) == made


# ---- 2.9: 登録と確定の1承認 ----

def test_registering_and_confirming_is_one_approval_and_all_or_nothing(ledger):
    db, actor, pid = ledger
    clerk = staff(db, actor)["staff_id"]
    tables = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_rx_sources", "audit_events")
    body = {"values": _new(pid, [_rp_line("合成錠A", 1)]), "confirm_periods": True}
    rx.create(db, _new(pid, [_rp_line("合成錠B", 1)]), actor=actor)
    body.update(separate_decision(rx.draft(db, body["values"])))
    before = _counts(db, *tables)
    with pytest.raises(ValueError, match="pharmacist_required"):
        pharmacy_api.write(db, "prescription.create", body, actor=clerk, registry=REGISTRY)
    assert _counts(db, *tables) == before
    no_start = {"values": _new(pid, [_rp_line("合成錠A", 1, started_on=None, ended_on=None)]), "confirm_periods": True}
    no_start.update(separate_decision(rx.draft(db, no_start["values"])))
    with pytest.raises(records.InvalidFields) as error:
        pharmacy_api.write(db, "prescription.create", no_start, actor=actor, registry=REGISTRY)
    assert error.value.fields == ["lines.1.started_on"]
    assert _counts(db, *tables) == before
    with pytest.raises(records.InvalidFields) as error:
        pharmacy_api.write(db, "prescription.create", dict(body, confirm_periods="yes"), actor=actor, registry=REGISTRY)
    assert error.value.fields == ["confirm_periods"]
    record = pharmacy_api.write(db, "prescription.create", body, actor=actor, registry=REGISTRY)["record"]
    assert record["period_confirmed_by"] == actor and record["version"] == 2
    rid = record["prescription_id"]
    order_id, = db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?", (rid,)).fetchone()
    assert rid != order_id

    def kinds(entity, prefix):
        return [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE entity_id=? AND kind LIKE ? "
                                             "ORDER BY event_id", (entity, prefix + ".%"))]

    assert kinds(rid, "pharmacy.prescription") == [
        "pharmacy.prescription.create", "pharmacy.prescription.separate", "pharmacy.prescription.confirm-periods"]
    assert kinds(order_id, "pharmacy.dispensing") == ["pharmacy.dispensing.create", "pharmacy.dispensing.done"]
    # The office clerk's registration stays a registration; the pharmacist confirms it later.
    decision = separate_decision(rx.draft(db, body["values"]))
    plain = pharmacy_api.write(db, "prescription.create", {"values": body["values"], **decision},
                               actor=clerk, registry=REGISTRY)
    assert plain["record"]["period_confirmed_at"] is None and plain["record"]["version"] == 1


# ---- 3.14・3.15: 確定待ちの一覧と、保存しない見通し ----

def test_pending_periods_lists_unconfirmed_prescriptions_and_which_need_a_start(ledger, monkeypatch):
    db, actor, pid = ledger

    def made(day, **line):
        return rx.create(db, {"patient_id": pid, "issued_on": f"2026-12-0{day}", "institution": "合成医院",
                              "lines": [drug("合成錠", days=7, **line)]}, actor=actor)
    ready = made(1, started_on="2026-12-01")
    needs_start = made(2)
    confirmed = made(3, started_on="2026-12-03")
    rx.confirm_periods(db, confirmed["prescription_id"], expected_version=1, actor=actor, registry=REGISTRY)
    voided = made(4)
    rx.void(db, voided["prescription_id"], "duplicate", "", expected_version=1, actor=actor)
    reply = pharmacy_api.read(db, "pending-periods", {})
    assert [(row["prescription_id"], row["missing_start"]) for row in reply["items"]] == [
        (needs_start["prescription_id"], True), (ready["prescription_id"], False)]
    assert reply["items"][0]["name"] == "合成 花子" and reply["items"][0]["institution"] == "合成医院"
    assert reply["truncated"] is False and reply["limit"] == pharmacy_api.OFFICE_LIST_LIMIT
    monkeypatch.setattr(pharmacy_api, "OFFICE_LIST_LIMIT", 1)
    cut = pharmacy_api.read(db, "pending-periods", {})
    assert cut["truncated"] is True and [row["prescription_id"] for row in cut["items"]] == [needs_start["prescription_id"]]
    scoped = pharmacy_api.read(db, "pending-periods", {}, allowed={987654})
    assert scoped["items"] == []  # 範囲に結ばれた患者がいない起動では行は返らない（#1206）


def test_the_preview_reads_a_draft_without_saving_anything(ledger):
    db, actor, pid = ledger
    previous = rx.create(db, {"patient_id": pid, "issued_on": "2026-11-17", "institution": "合成クリニック",
                              "prescription_kind": "regular",
                              "lines": [_rp_line("合成錠A", 1, started_on="2026-11-18", ended_on="2026-12-01")]},
                         actor=actor)

    tables = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_rx_sources", "audit_events",
              "output_events", *NEW_TABLES)
    before = _counts(db, *tables)
    draft = _new(pid, [_rp_line("合成錠A", 1, amount="2"), _prn_line("合成頓用錠", 2)], prescription_kind="regular")

    reply = pharmacy_api.write(db, "prescription.preview", {"values": draft}, actor=actor, registry=REGISTRY)
    assert _counts(db, *tables) == before
    assert (reply["lines"][1]["times"], reply["lines"][1]["days"]) == (10, None)
    assert reply["rp_numbers"] == [1, 2]
    assert reply["expected_next"] == "2026-12-16"
    assert reply["comparison_state"] == "ok" and reply["previous"]["prescription_id"] == previous["prescription_id"]
    assert "変更 合成錠A［今回1行目・合成朝食後］（1回量 1錠 → 2錠、1日量 1錠 → 2錠）" in reply["differences"]
    # A source never seen before is not created by a preview.
    other = pharmacy_api.write(db, "prescription.preview", {"values": dict(draft, institution="合成新規医院")},
                               actor=actor, registry=REGISTRY)
    assert other["comparison_state"] == "no_same_source" and _counts(db, *tables) == before
    with pytest.raises(records.InvalidFields):
        pharmacy_api.write(db, "prescription.preview", {"values": dict(draft, issued_on="")}, actor=actor,
                           registry=REGISTRY)
    assert _counts(db, *tables) == before


def test_the_preview_of_a_correction_compares_with_the_partner_its_save_will_have(ledger):
    # Review 2026-12-20 (medium 1): while a saved prescription is being corrected, the outlook still names its partner
    # and the difference. A correction is sent as an update is — the id with the values, never the patient — and a
    # patient in the values of a correction is refused, so the screen cannot move a prescription by previewing it.
    db, actor, pid = ledger
    previous = rx.create(db, _new(pid, [_rp_line("合成錠A", 1)], issued_on="2026-11-17", prescription_kind="regular"),
                         actor=actor)
    current = rx.create(db, _new(pid, [_rp_line("合成錠A", 1)], prescription_kind="regular"), actor=actor)
    values = {"lines": [_rp_line("合成錠A", 1, amount="2")], "prep_groups": [], "mixes": []}
    reply = pharmacy_api.write(db, "prescription.preview", {"id": current["prescription_id"], "values": values},
                               actor=actor, registry=REGISTRY)
    assert reply["comparison_state"] == "ok"
    assert reply["previous"]["prescription_id"] == previous["prescription_id"]
    assert "変更 合成錠A（1回量 1錠 → 2錠、1日量 1錠 → 2錠）" in reply["differences"]
    with pytest.raises(records.InvalidFields):
        pharmacy_api.write(db, "prescription.preview", {"id": current["prescription_id"],
                                                        "values": {**values, "patient_id": pid}},
                           actor=actor, registry=REGISTRY)


def test_dictionary_changes_to_the_presented_differences_need_a_new_review(ledger, monkeypatch):
    import pharmacy_copy

    db, actor, pid = ledger
    rx.create(db, _new(pid, [_rp_line("合成薬0", 1)], issued_on="2026-11-11"), actor=actor)
    current = _new(pid, [_rp_line("合成薬1", 1, drug_code="690000002")])

    def submit(action, **options):
        return pharmacy_api.write(db, "prescription." + action, {"values": current, **options},
                                  actor=actor, registry=REGISTRY)

    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: None)
    initial = submit("preview")
    monkeypatch.setattr(pharmacy_copy, "generic_resolver", lambda: lambda code: "合成共通名")
    changed = submit("preview")
    assert initial["previous"] == changed["previous"] and initial["differences"] != changed["differences"]
    with pytest.raises(records.InvalidFields) as error:
        submit("create", expected_digest=initial["digest"])
    assert error.value.fields == ["expected_digest"]
    assert submit("create", expected_digest=changed["digest"])["record"]["version"] == 1


@pytest.mark.parametrize("editing", [False, True])
def test_another_change_to_the_comparison_partner_requires_a_new_review(ledger, editing):
    db, actor, pid = ledger
    first = _new(pid, [_rp_line("合成錠A", 1)], issued_on="2026-11-11", prescription_kind="regular")
    previous = rx.create(db, first, actor=actor)
    values = _new(pid, [_rp_line("合成錠A", 1, amount="2")], prescription_kind="regular")
    request = {"values": values}
    if editing:
        record = rx.create(db, values, actor=actor)
        request = {"id": record["prescription_id"], "expected_version": record["version"], "values": {"note": "訂正"}}

    def send(action, **fields):
        return pharmacy_api.write(db, "prescription." + action, {**request, **fields}, actor=actor, registry=REGISTRY)

    for change in ("version", "partner", "void"):
        reviewed = send("preview")
        assert reviewed["previous"]["prescription_id"] == previous["prescription_id"]
        if change == "version":
            rx.update(db, previous["prescription_id"], {"note": "別の訂正"}, expected_version=1, actor=actor)
        elif change == "partner":
            previous = rx.create(db, dict(first, issued_on="2026-11-22"), actor=actor)
        else:
            rx.void(db, previous["prescription_id"], "entry_error", "", expected_version=1, actor=actor)
        with pytest.raises(records.InvalidFields) as error:
            send("update" if editing else "create", expected_digest=reviewed["digest"])
        assert error.value.fields == ["expected_digest"]
    accepted = send("update" if editing else "create", expected_digest=send("preview")["digest"])
    assert accepted["record"]["version"] == (2 if editing else 1)


def test_review_binds_selected_product_details_only(ledger, monkeypatch):
    import drug_catalog
    db, actor, pid = ledger
    values = _new(pid, [_rp_line("合成薬", 1)])
    item = {"name": "合成薬", "unit": "錠", "generic_name": "合成成分甲", "form_code": "1"}
    calls = []

    def lookup(cfg, codes):
        calls.append(codes)
        return {"690000001": item}

    monkeypatch.setattr(drug_catalog, "lookup_many", lookup)
    preview = rx.draft(db, values)
    assert "product_identities" not in preview
    item["generic_name"] = "合成成分乙"
    with pytest.raises(records.InvalidFields) as raised, homecare_store.transaction(db):
        rx.create_tx(db, values, actor=actor, expected_digest=preview["digest"])
    assert raised.value.fields == ["expected_digest"]
    assert calls == [{"690000001"}] * 2
    current = rx.draft(db, values)
    item["source_edition"] = {"dict_id": "別版"}
    with homecare_store.transaction(db):
        saved = rx.create_tx(db, values, actor=actor, expected_digest=current["digest"])
    assert saved["lines"] == current["lines"]


def test_review_covers_normalized_header_doses_and_verification_in_both_writes(ledger, monkeypatch):
    import drug_catalog
    db, actor, pid = ledger

    def send(action, **body):
        return pharmacy_api.write(db, "prescription." + action, body, actor=actor, registry=REGISTRY)

    values = _new(pid, [_rp_line("合成薬", 1, amount="１．０")], note=" 合成 ")
    known = {"690000001": {"name": "合成薬", "unit": "錠"}}
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: known)
    preview = send("preview", values=values)
    assert preview["header"]["note"] == "合成" and preview["header"]["patient_id"] == pid
    assert preview["header"]["received_at"] is None and preview["unverified_products"] == []
    digest = preview["digest"]
    equivalent = dict(values, lines=[_rp_line("合成薬", 1)], note="合成")
    assert len(digest) == 64 and digest == send("preview", values=equivalent)["digest"]
    before = _counts(db, "pharmacy_prescriptions", "pharmacy_rx_sources", "audit_events")
    for changed in (dict(values, department="合成科"), dict(values, lines=[_rp_line("合成薬", 1, amount="2")]),
                    dict(values, lines=[_rp_line("合成薬", 1, supplements=[{"kind": "6", "text": "左"}])])):
        with pytest.raises(records.InvalidFields) as raised:
            send("create", values=changed, expected_digest=digest)
        assert raised.value.fields == ["expected_digest"]
    known.clear()
    for old in (digest, None, ""):
        with pytest.raises(records.InvalidFields) as raised:
            send("create", values=values, expected_digest=old)
        assert raised.value.fields == ["expected_digest"]
    assert _counts(db, "pharmacy_prescriptions", "pharmacy_rx_sources", "audit_events") == before
    checked = send("preview", values=values)
    assert checked["unverified_products"] == [1] and checked["digest"] != digest
    new = send("create", values=equivalent, expected_digest=checked["digest"])["record"]
    assert new["lines"] == checked["lines"]
    edit = {"id": new["prescription_id"], "expected_version": new["version"], "values": {"note": "訂正"}}
    change = send("preview", **edit)
    with pytest.raises(records.InvalidFields):
        send("update", **edit, expected_digest=checked["digest"])
    assert rx.prescription(db, edit["id"]) == new
    assert send("update", **edit, expected_digest=change["digest"])["record"]["note"] == "訂正"
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        send("preview", **edit)
    voided = rx.void(db, edit["id"], "entry_error", "", expected_version=new["version"] + 1, actor=actor)
    with pytest.raises(ValueError, match="prescription_voided"):
        send("preview", **{**edit, "expected_version": voided["version"]})


def test_the_preview_pairs_a_brand_change_as_the_saved_comparison_does(ledger, monkeypatch):
    # #630: the saved comparison pairs a brand change through the approved dictionary; the preview the
    # workspace shows while typing must name the same difference, not a stop and an add.
    db, actor, pid = ledger
    rx.create(db, {"patient_id": pid, "issued_on": "2026-11-17", "institution": "合成クリニック",
                   "prescription_kind": "regular",
                   "lines": [_rp_line("合成先発錠X10mg", 1, started_on="2026-11-18", ended_on="2026-12-01",
                                      drug_code="690000001")]}, actor=actor)
    generics = {"690000001": "ごうせいそちーむ", "690000002": "ごうせいそちーむ"}

    monkeypatch.setattr(pharmacy_api.copying, "generic_resolver", lambda: generics.get)
    draft = _new(pid, [_rp_line("合成後発錠Y10mg", 1, drug_code="690000002")], prescription_kind="regular")
    reply = pharmacy_api.write(db, "prescription.preview", {"values": draft}, actor=actor, registry=REGISTRY)
    rows = reply["differences"]
    assert len(rows) == 1 and rows[0].startswith("変更 合成先発錠X10mg → 合成後発錠Y10mg（銘柄の変更"), rows


# ---- 4.2: 監査の呼び名 ----

def test_the_audit_names_of_the_prescription_series():
    assert homecare_history.kind_label("pharmacy.prescription.create", REGISTRY) == "処方の登録"
    assert homecare_history.kind_label("pharmacy.prescription.void", REGISTRY) == "処方の取消し"
    assert homecare_history.kind_label("pharmacy.prescription.confirm-periods", REGISTRY) == "服用期間の確定"
    assert homecare_history.kind_label("pharmacy.adopted-drug.add", REGISTRY) == "採用薬の追加"
    assert homecare_history.kind_label("pharmacy.usage-preset.reorder", REGISTRY) == "用法の候補の並べ替え"
    assert homecare_history.kind_label("pharmacy.source.merge", REGISTRY) == "薬局の記録の統合"


@pytest.mark.parametrize("section,field,value", [
    ("lines", "timings", [{}]), ("lines", "line_kind", ["regular"]), ("lines", "started_on", 123),
    ("lines", "started_on", False), ("lines", "ended_on", 0), ("lines", "line_kind", []),
    ("lines", "usage_read", False), ("lines", "drug_code", 0),
    ("prep_groups", "timings", [{}]), ("prep_groups", "kind", ["one_pack"]), ("prep_groups", "positions", [[1]]),
    # #1131: unhashable members and an integer too large for a float stay field errors, never an exception.
    ("lines", "timings", [[1]]), ("prep_groups", "timings", [[1]]), ("prep_groups", "kind", [1]),
    ("prep_groups", "positions", [1.0]), ("lines", "line_kind", [1]), ("lines", "daily_quantity", [1]),
    ("lines", "total_quantity", {}), ("lines", "daily_quantity", 10 ** 400), ("lines", "total_quantity", 10 ** 400),
])
def test_invalid_nested_input_reports_the_field(ledger, section, field, value):
    db, actor, pid = ledger
    values = _new(pid, [_rp_line("合成錠", 1)], prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1]}])
    values[section][0][field] = value
    with pytest.raises(records.InvalidFields) as exc:
        rx.create(db, values, actor=actor)
    assert f"{section}.1.{field}" in exc.value.fields
    assert not rx.for_patient(db, pid)


@pytest.mark.parametrize("blank", [None, ""])
def test_only_optional_fields_can_be_cleared_on_saved_lines(ledger, blank):
    db, actor, pid = ledger
    line = _rp_line("合成錠", 1, usage_read="manual")
    made = rx.create(db, _new(pid, [line]), actor=actor)
    rid = made["prescription_id"]
    values = {"prep_groups": [], "mixes": []}
    for invalid in ({"code_system": False, "drug_code": 0, "started_on": False, "ended_on": 0,
                     "line_kind": [], "usage_read": {}},
                    {"code_system": blank, "drug_code": blank}, {"line_kind": blank}):
        with pytest.raises(records.InvalidFields) as exc:
            rx.update(db, rid, {**values, "lines": [{**line, **invalid}]}, expected_version=1, actor=actor)
        assert set(exc.value.fields) == {f"lines.1.{name}" for name in invalid}
        assert rx.prescription(db, rid) == made
    values["lines"] = [dict(line, started_on=blank, ended_on=blank, usage_read=blank)]
    saved = rx.update(db, rid, values, expected_version=1, actor=actor)["lines"][0]
    assert saved["started_on"] is None and saved["ended_on"] is None
    assert saved["line_kind"] == "regular" and saved["usage_read"] == "manual"
    assert saved["code_system"] == line["code_system"] and saved["drug_code"] == line["drug_code"]


@pytest.mark.parametrize("line, missing, change", [
    (_prn_line("合成薬", 1), "times", {"times": 5}),
    (drug("合成薬", form="3", unit="g", amount="5"), "dosage", {"dosage": {"amount": "3", "unit": "g", "potency": "1"}}),
    (drug("合成薬", form="5", route="intravenous", administration="合成指示"), "administration", {"administration": ""}),
    (_rp_line("合成薬", 1, pack_exclusion="light", pack_exclusion_note="合成補足"), "pack_exclusion_note",
     {"pack_exclusion_note": ""}),
])
def test_saved_details_cannot_disappear_on_unnumbered_lines(ledger, line, missing, change):
    db, actor, pid = ledger
    made = rx.create(db, _new(pid, [line]), actor=actor)
    rid = made["prescription_id"]
    stale = {key: value for key, value in line.items() if key not in (missing, "rp_no")}
    values = {"lines": [stale]}
    with pytest.raises(ValueError, match="stale_client"):
        rx.draft(db, values, prescription_id=rid)
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, rid, values, expected_version=made["version"], actor=actor)
    # Registering a copy validates the new lines before consulting its source.
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, _new(pid, [stale], copied_from=rid), expected_source_version=made["version"], actor=actor)
    assert "lines.1.rp_no" in error.value.fields
    patch = {"lines": [{**stale, "rp_no": 1}], "prep_groups": [], "mixes": []}
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, rid, patch, expected_version=made["version"], actor=actor)
    if missing in ("administration", "pack_exclusion_note"):
        with pytest.raises(ValueError, match="stale_client"):
            rx.create(db, _new(pid, patch["lines"], copied_from=rid), expected_source_version=made["version"], actor=actor)
    else:
        with pytest.raises(records.InvalidFields) as error:
            rx.create(db, _new(pid, patch["lines"], copied_from=rid), expected_source_version=made["version"], actor=actor)
        assert f"lines.1.{missing}" in error.value.fields
    assert rx.for_patient(db, pid) == [made]
    edited = rx.update(db, rid, {**patch, "lines": [{**line, **change}]}, expected_version=made["version"], actor=actor)
    row = edited["lines"][0]
    if missing == "dosage":
        assert (row["total_quantity"], row["total_unit"]) == (3, "g")
    else:
        assert row[missing] == change[missing]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        rx.update(db, rid, values, expected_version=made["version"], actor=actor)
    assert rx.prescription(db, rid) == edited


def test_prn_counts_follow_numbered_rows_across_reordering_and_deletion(ledger):
    db, actor, pid = ledger
    other = _rp_line("合成薬", 2, days=7, ended_on="2026-12-08")
    made = rx.create(db, _new(pid, [_prn_line("合成薬", 1, times=5), other, _prn_line("合成薬", 3, times=8)]), actor=actor)
    rid = made["prescription_id"]
    other["rp_no"] = 1
    values = {"prep_groups": [], "mixes": []}
    stale = _prn_line("合成薬", 3)
    del stale["times"]
    reordered = [other, _prn_line("合成薬", 2, times=8), stale]
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, rid, dict(values, lines=reordered), expected_version=1, actor=actor)
    with pytest.raises(records.InvalidFields) as error:
        rx.update(db, rid, dict(values, lines=[other, _prn_line("合成薬", 2, days=8, times=None)]),
                  expected_version=1, actor=actor)
    assert "lines.2.times" in error.value.fields
    edited = rx.update(db, rid, dict(values, lines=reordered[:2]), expected_version=1, actor=actor)
    assert [(row["days"], row["times"]) for row in edited["lines"]] == [(7, None), (None, 8)]
    changed = rx.update(db, rid, dict(values, lines=[other]), expected_version=edited["version"], actor=actor)
    assert changed["lines"] == [edited["lines"][0]]


def test_copy_cannot_silently_flatten_an_rp_prescription(ledger):
    db, actor, pid = ledger
    group = {"group_no": 1, "kind": "separate", "positions": [1]}
    made = rx.create(db, _new(pid, [_prn_line("合成頓用", 1)], prep_groups=[group]), actor=actor)
    values = {"copied_from": made["prescription_id"], "patient_id": pid, "issued_on": "2026-12-08"}
    with pytest.raises(records.InvalidFields) as invalid:
        rx.create(db, {**values, "lines": [{"drug_name": "合成頓用", "line_kind": "prn", "times": 10}]},
                  expected_source_version=made["version"], actor=actor)
    assert {"lines.1.rp_no", "lines.1.direction", "lines.1.dosage"} <= set(invalid.value.fields)
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, {**values, "lines": made["lines"]}, actor=actor)
    assert error.value.fields == ["mixes", "prep_groups"]
    assert rx.for_patient(db, pid) == [made]
    copied = rx.create(db, {**values, "lines": made["lines"], "prep_groups": made["prep_groups"], "mixes": []},
                       expected_source_version=made["version"], actor=actor)
    assert copied["lines"] == made["lines"] and copied["prep_groups"] == made["prep_groups"]


def test_selection_before_first_preview_is_transient(ledger, monkeypatch):
    import drug_catalog
    db, actor, pid = ledger
    item = {"name": "合成薬", "unit": "錠", "generic_name": "合成成分甲", "form_code": "1"}
    monkeypatch.setattr(drug_catalog, "lookup_many", lambda cfg, codes: {"690000001": item})
    values = _new(pid, [_rp_line("合成薬", 1)])
    legacy = rx.draft(db, values)
    line = values["lines"][0]
    line["selection_digest"] = rx.products.selection_digest("mhlw_medicine", "690000001", item)
    item["generic_name"] = "合成成分乙"
    with pytest.raises(records.InvalidFields) as raised:
        rx.draft(db, values)
    assert raised.value.fields == ["lines.1.drug_name.selection"]
    item.update(generic_name="合成成分甲", source_edition={"dict_id": "別版"})
    current = rx.draft(db, values)
    assert current["digest"] == legacy["digest"]
    assert "selection_digest" not in current["lines"][0]
    with homecare_store.transaction(db):
        saved = rx.create_tx(db, values, actor=actor, expected_digest=current["digest"])
    assert saved["lines"] == current["lines"]
