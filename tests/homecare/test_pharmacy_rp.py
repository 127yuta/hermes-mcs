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

OLD_COLUMNS = ("prescription_id", "position", "drug_name", "code_system", "drug_code", "dose", "usage", "days",
               "started_on", "ended_on", "line_kind", "timings", "per_day", "daily_quantity", "quantity_unit",
               "interval_days", "usage_read", "one_pack", "mixing", "comment")
NEW_DEFAULTS = {"rp_no": None, "times": None, "total_quantity": None, "total_unit": "", "route": "",
                "administration": "", "mix_no": None, "pack_exclusion": "", "pack_exclusion_note": "", "kind_source": ""}
NEW_TABLES = ("pharmacy_prescription_prep_groups", "pharmacy_prescription_prep_members", "pharmacy_prescription_mixes")


@pytest.fixture
def ledger(tmp_path):
    with closing(connect(tmp_path / "homecare.db")) as db:
        actor = first_staff(db)["staff_id"]
        yield db, actor, patient(db, actor)["patient_id"]


def _rp_line(name, rp, **fields):
    return {"drug_name": name, "rp_no": rp, "dose": "1錠", "usage": "1日1回 朝食後", "line_kind": "regular",
            "timings": ["morning"], "per_day": 1, "days": 14, "started_on": "2026-12-02", "ended_on": "2026-12-15",
            **fields}


def _prn_line(name, rp, **fields):
    return {"drug_name": name, "rp_no": rp, "dose": "1錠", "usage": "疼痛時", "line_kind": "prn", "times": 10,
            "total_quantity": 10, "total_unit": "錠", "started_on": "2026-12-02", **fields}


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
        # Reading reinterprets the old as-needed days; the stored row stays as it was until the next save.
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
                                     "times", "started_on", "ended_on", "route", "administration")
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


def test_rp_numbers_are_all_or_none_consecutive_and_share_the_usage(ledger):
    db, actor, pid = ledger
    evening = {"usage": "1日1回 夕食後", "timings": ["evening"]}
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
                         ([_rp_line("合成A", 1), _rp_line("合成B", 1, usage="1日1回 夕食後")], "lines.2.usage"),
                         ([_rp_line("合成A", 1), _rp_line("合成B", 1, days=7, ended_on="2026-12-08")], "lines.2.days")):
        with pytest.raises(records.InvalidFields) as error:
            rx.create(db, _new(pid, lines), actor=actor)
        assert field in error.value.fields, (lines, error.value.fields)
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == 1


@pytest.mark.parametrize("line, field", [
    *[(_rp_line("合成錠", 1, daily_quantity=n, quantity_unit="錠"), "lines.1.daily_quantity")
      for n in (float("nan"), float("inf"), 10**350)],
    *[(_prn_line("合成頓", 1, total_quantity=n), "lines.1.total_quantity")
      for n in (float("nan"), float("inf"), 10**350)],
    (_rp_line("合成錠", 1, times=3), "lines.1.times"),                                 # 回数は頓用だけ
    (_rp_line("合成錠", 1, total_quantity=14, total_unit="錠"), "lines.1.total_quantity"),  # 定時の内服に総量は無い
    (_rp_line("合成錠", 1, route="intravenous"), "lines.1.route"),                    # 経路は注射だけ
    (_rp_line("合成錠", 1, administration="持続"), "lines.1.administration"),
    (_rp_line("合成注", 1, line_kind="injection", route="by_mouth"), "lines.1.route"),  # 経路は列挙から
    (_prn_line("合成頓", 1, total_unit=""), "lines.1.total_unit"),                     # 総量には単位
    (_prn_line("合成頓", 1, total_quantity=12), "lines.1.total_quantity"),             # 回数×1回量と食い違う
    (_prn_line("合成頓", 1, days=10), "lines.1.days"),                                 # 頓用は日数と回数を両方持たない
    (_prn_line("合成頓", 1, times=1000, total_quantity=None, total_unit=""), "lines.1.times"),
    (_rp_line("合成錠", 1, kind_source="guess"), "lines.1.kind_source"),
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
    lines = [_prn_line("合成頓用錠", 1, kind_source="usage", pack_exclusion="prn"),
             {"drug_name": "合成軟膏", "rp_no": 2, "usage": "1日2回 塗布", "line_kind": "topical", "total_quantity": 50,
              "total_unit": "g", "kind_source": "master", "started_on": "2026-12-02"},
             {"drug_name": "合成注射液", "rp_no": 3, "dose": "1袋", "line_kind": "injection", "route": "central_venous",
              "administration": "持続 40mL/時", "days": 14, "kind_source": "manual", "started_on": "2026-12-02"},
             _rp_line("合成錠", 4, pack_exclusion="other", pack_exclusion_note="合成の理由")]
    saved = rx.create(db, _new(pid, lines), actor=actor)
    assert [(line["times"], line["total_quantity"], line["total_unit"]) for line in saved["lines"]] == [
        (10, 10.0, "錠"), (None, 50.0, "g"), (None, None, ""), (None, None, "")]
    assert [(line["route"], line["administration"]) for line in saved["lines"]][2] == ("central_venous", "持続 40mL/時")
    assert [line["kind_source"] for line in saved["lines"]] == ["usage", "master", "manual", ""]
    assert [(line["pack_exclusion"], line["pack_exclusion_note"]) for line in saved["lines"]] == [
        ("prn", ""), ("", ""), ("", ""), ("other", "合成の理由")]


def test_dose_amounts_are_read_only_when_plain():
    import pharmacy_rp
    assert pharmacy_rp.dose_amount("1錠") == (1.0, "錠")
    assert pharmacy_rp.dose_amount("0.5 錠") == (0.5, "錠")
    assert pharmacy_rp.dose_amount("２カプセル") == (2.0, "カプセル")
    for unreadable in ("", "1〜2錠", "適量", "1錠 朝", "1錠まで", "1錠以下", "1錠／回", "1錠と半錠",
                       "1錠/日", "1mg/kg", "1mg/mL", "0錠", None):
        assert pharmacy_rp.dose_amount(unreadable) is None


@pytest.mark.parametrize("dose, unit, exact, wrong", [
    ("0.00000001mg", "mg", 3e-8, 1e-7), ("0.33333333g", "g", 0.99999999, 1),
    ("０．１ｍｇ", "mg", 0.3, 0.300001), ("1mg", "ｍｇ", 3, 9), ("1㎎", "㎎", 3, 9), ("1組", "組", 3, 9),
])
def test_prn_total_uses_decimal_product_and_equivalent_units(ledger, dose, unit, exact, wrong):
    db, actor, pid = ledger
    line = _prn_line("合成薬", 1, dose=dose, times=3, total_unit=unit, total_quantity=wrong)
    with pytest.raises(records.InvalidFields) as exc:
        rx.create(db, _new(pid, [line]), actor=actor)
    assert "lines.1.total_quantity" in exc.value.fields
    saved = rx.create(db, _new(pid, [{**line, "total_quantity": exact}]), actor=actor)
    assert saved["lines"][0]["total_quantity"] == exact
    assert saved["lines"][0]["total_unit"] == unit


def test_legacy_prn_total_stays_with_the_same_drug_and_cannot_be_duplicated(ledger):
    db, actor, pid = ledger
    original = _prn_line("合成薬", 1, dose="0.33333333g", times=3, total_unit="g", total_quantity=0.99999999,
                         code_system="mhlw_medicine", drug_code="900000001")
    other = {**original, "drug_code": "900000002"}
    key = rx.create(db, _new(pid, [original, other]), actor=actor)["prescription_id"]
    with homecare_store.transaction(db):
        db.execute("UPDATE pharmacy_prescription_lines SET total_quantity=1 WHERE prescription_id=? AND position=1", (key,))
    old, current = rx.prescription(db, key)["lines"]
    values = {"lines": [current, old], "prep_groups": [], "mixes": [], "note": "合成訂正"}
    assert rx.draft(db, values, prescription_id=key)["lines"][1]["total_quantity"] == 1
    saved = rx.update(db, key, values, actor=actor, expected_version=1)
    assert saved["lines"][1]["total_quantity"] == 1
    for lines in ([old, old], [{**old, "drug_code": other["drug_code"]}], [{**old, "drug_name": "別の合成薬"}],
                  [{**old, "dose": "0.33333332g"}], [{**old, "times": 4}], [{**old, "total_quantity": 1.0000001}]):
        changed = {**values, "lines": lines}
        with pytest.raises(records.InvalidFields):
            rx.draft(db, changed, prescription_id=key)
        with pytest.raises(records.InvalidFields):
            rx.update(db, key, changed, actor=actor, expected_version=saved["version"])
    with pytest.raises(records.InvalidFields):
        rx.create(db, _new(pid, [old]), actor=actor)
    assert rx.prescription(db, key) == saved


# ---- 2.5・2.7: 旧データの読み方と、保存での書き直し ----

def test_a_legacy_prescription_saves_with_rp_numbers_after_changing_only_the_prescriber(ledger):
    db, actor, pid = ledger
    old = [{"drug_name": f"合成錠{i}", "dose": "1錠", "usage": usage, "days": 14, "line_kind": "regular",
            "started_on": "2026-12-02", "ended_on": "2026-12-15"}
           for i, usage in enumerate(("朝食後", "朝食後", "夕食後"))]
    legacy = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-01", "lines": old}, actor=actor)
    assert [line["rp_no"] for line in legacy["lines"]] == [None, None, None]
    assert legacy["rp_numbers"] == [1, 1, 2] and legacy["prep_groups"] == [] and legacy["mixes"] == []
    confirmed = rx.confirm_periods(db, legacy["prescription_id"], expected_version=1, actor=actor, registry=REGISTRY)
    lines = [dict(line, rp_no=number) for line, number in zip(confirmed["lines"], confirmed["rp_numbers"])]
    saved = rx.update(db, legacy["prescription_id"], {"prescriber": "合成 医師", "lines": lines, "prep_groups": [],
                                                      "mixes": []}, expected_version=confirmed["version"], actor=actor)
    assert _stored(db, legacy["prescription_id"], "rp_no") == [(1,), (1,), (2,)]
    assert saved["prescriber"] == "合成 医師"
    assert saved["period_confirmed_at"] == confirmed["period_confirmed_at"]


def test_old_prn_days_read_as_times_move_on_save_and_keep_the_confirmation(ledger):
    db, actor, pid = ledger
    made = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-01", "lines": [
        {"drug_name": "合成頓用薬", "dose": "1錠", "usage": "疼痛時", "started_on": "2026-12-02"},
        {"drug_name": "合成薬", "days": 5, "started_on": "2026-12-02"}]}, actor=actor)
    rid = made["prescription_id"]
    # What the code before 0020 stored: an as-needed line counted in days. The second line has no kind.
    db.execute("UPDATE pharmacy_prescription_lines SET line_kind='prn', days=10 WHERE prescription_id=? AND position=1",
               (rid,))
    read = rx.prescription(db, rid)
    assert [(line["days"], line["times"]) for line in read["lines"]] == [(None, 10), (5, None)]
    assert _stored(db, rid, "days", "times") == [(10, None), (5, None)]  # reading writes nothing
    confirmed = rx.confirm_periods(db, rid, expected_version=read["version"], actor=actor, registry=REGISTRY)
    kept = rx.update(db, rid, {"note": "合成メモ"}, expected_version=confirmed["version"], actor=actor)
    assert _stored(db, rid, "days", "times") == [(None, 10), (5, None)]
    assert kept["period_confirmed_at"] == confirmed["period_confirmed_at"]
    # A screen that still sends the count as days goes through the same rule at the entry.
    sent = [dict(kept["lines"][0], days=10, times=None), kept["lines"][1]]
    again = rx.update(db, rid, {"lines": sent}, expected_version=kept["version"], actor=actor)
    assert _stored(db, rid, "days", "times") == [(None, 10), (5, None)]
    assert again["period_confirmed_at"] == confirmed["period_confirmed_at"]
    moved = [dict(again["lines"][0], started_on="2026-12-03"), again["lines"][1]]
    dropped = rx.update(db, rid, {"lines": moved}, expected_version=again["version"], actor=actor)
    assert dropped["period_confirmed_at"] is None


def test_confirmation_survives_totals_counts_groups_and_drops_on_dates_and_days(ledger):
    db, actor, pid = ledger
    made = rx.create(db, _new(pid, [_rp_line("合成錠A", 1), _rp_line("合成錠B", 1), _prn_line("合成頓用錠", 2)]),
                     actor=actor)
    rid = made["prescription_id"]
    confirmed = rx.confirm_periods(db, rid, expected_version=1, actor=actor, registry=REGISTRY)
    lines = [dict(line) for line in confirmed["lines"]]
    lines[2].update(times=20, total_quantity=20)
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
    # A record of the old form still takes an old screen's lines.
    old = rx.create(db, {"patient_id": pid, "issued_on": "2026-12-01", "lines": [{"drug_name": "合成旧", "days": 7}]},
                    actor=actor)
    edited = rx.update(db, old["prescription_id"], {"lines": [{"drug_name": "合成旧", "days": 14}]},
                       expected_version=1, actor=actor)
    assert edited["lines"][0]["days"] == 14 and edited["prep_groups"] == [] and edited["mixes"] == []
    assert "stale_client" in homecare_api.ERRORS


# ---- 2.9: 登録と確定の1承認 ----

def test_registering_and_confirming_is_one_approval_and_all_or_nothing(ledger):
    db, actor, pid = ledger
    clerk = staff(db, actor)["staff_id"]
    tables = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_rx_sources", "audit_events")
    body = {"values": _new(pid, [_rp_line("合成錠A", 1)]), "confirm_periods": True}
    before = _counts(db, *tables)
    with pytest.raises(ValueError, match="pharmacist_required"):
        pharmacy_api.write(db, "prescription.create", body, actor=clerk, registry=REGISTRY)
    assert _counts(db, *tables) == before
    no_start = {"values": _new(pid, [_rp_line("合成錠A", 1, started_on=None, ended_on=None)]), "confirm_periods": True}
    with pytest.raises(records.InvalidFields) as error:
        pharmacy_api.write(db, "prescription.create", no_start, actor=actor, registry=REGISTRY)
    assert error.value.fields == ["lines.1.started_on"]
    assert _counts(db, *tables) == before
    with pytest.raises(records.InvalidFields) as error:
        pharmacy_api.write(db, "prescription.create", dict(body, confirm_periods="yes"), actor=actor, registry=REGISTRY)
    assert error.value.fields == ["confirm_periods"]
    record = pharmacy_api.write(db, "prescription.create", body, actor=actor, registry=REGISTRY)["record"]
    assert record["period_confirmed_by"] == actor and record["version"] == 2
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE entity_id=? AND kind LIKE 'pharmacy.%' "
                                          "ORDER BY event_id", (record["prescription_id"],))]
    assert kinds == ["pharmacy.prescription.create", "pharmacy.prescription.confirm-periods"]
    # The office clerk's registration stays a registration; the pharmacist confirms it later.
    plain = pharmacy_api.write(db, "prescription.create", {"values": body["values"]}, actor=clerk, registry=REGISTRY)
    assert plain["record"]["period_confirmed_at"] is None and plain["record"]["version"] == 1


# ---- 3.14・3.15: 確定待ちの一覧と、保存しない見通し ----

def test_pending_periods_lists_unconfirmed_prescriptions_and_which_need_a_start(ledger, monkeypatch):
    db, actor, pid = ledger

    def made(day, **line):
        return rx.create(db, {"patient_id": pid, "issued_on": f"2026-12-0{day}", "institution": "合成医院",
                              "lines": [{"drug_name": "合成錠", "days": 7, **line}]}, actor=actor)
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
    assert [row["name"] for row in scoped["items"]] == [None]


def test_the_preview_reads_a_draft_without_saving_anything(ledger):
    db, actor, pid = ledger
    previous = rx.create(db, {"patient_id": pid, "issued_on": "2026-11-17", "institution": "合成クリニック",
                              "prescription_kind": "regular",
                              "lines": [{"drug_name": "合成錠A", "dose": "1錠", "usage": "1日1回 朝食後", "days": 14,
                                         "line_kind": "regular", "started_on": "2026-11-18"}]}, actor=actor)
    tables = ("pharmacy_prescriptions", "pharmacy_prescription_lines", "pharmacy_rx_sources", "audit_events",
              "output_events", *NEW_TABLES)
    before = _counts(db, *tables)
    draft = _new(pid, [_rp_line("合成錠A", 1, dose="2錠"),
                       {"drug_name": "合成頓用錠", "rp_no": 2, "dose": "1錠", "usage": "疼痛時", "line_kind": "prn",
                        "days": 10, "started_on": "2026-12-02"}], prescription_kind="regular")
    reply = pharmacy_api.write(db, "prescription.preview", {"values": draft}, actor=actor, registry=REGISTRY)
    assert _counts(db, *tables) == before
    assert (reply["lines"][1]["times"], reply["lines"][1]["days"]) == (10, None)
    assert reply["rp_numbers"] == [1, 2]
    assert reply["expected_next"] == "2026-12-16"
    assert reply["comparison_state"] == "ok" and reply["previous"]["prescription_id"] == previous["prescription_id"]
    assert "変更 合成錠A（用量 1錠 → 2錠）" in reply["differences"]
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
    values = {"lines": [_rp_line("合成錠A", 1, dose="2錠")], "prep_groups": [], "mixes": []}
    reply = pharmacy_api.write(db, "prescription.preview", {"id": current["prescription_id"], "values": values},
                               actor=actor, registry=REGISTRY)
    assert reply["comparison_state"] == "ok"
    assert reply["previous"]["prescription_id"] == previous["prescription_id"]
    assert "変更 合成錠A（用量 1錠 → 2錠）" in reply["differences"]
    with pytest.raises(records.InvalidFields):
        pharmacy_api.write(db, "prescription.preview", {"id": current["prescription_id"],
                                                        "values": {**values, "patient_id": pid}},
                           actor=actor, registry=REGISTRY)


def test_the_preview_pairs_a_brand_change_as_the_saved_comparison_does(ledger, monkeypatch):
    # #630: the saved comparison pairs a brand change through the approved dictionary; the preview the
    # workspace shows while typing must name the same difference, not a stop and an add.
    db, actor, pid = ledger
    code = {"code_system": "mhlw_medicine"}
    rx.create(db, {"patient_id": pid, "issued_on": "2026-11-17", "institution": "合成クリニック",
                   "prescription_kind": "regular",
                   "lines": [{"drug_name": "合成先発錠X10mg", "dose": "1錠", "usage": "1日1回 朝食後", "days": 14,
                              "line_kind": "regular", "started_on": "2026-11-18", "drug_code": "111111", **code}]},
              actor=actor)
    generics = {"111111": "ごうせいそちーむ", "222222": "ごうせいそちーむ"}
    monkeypatch.setattr(pharmacy_api.copying, "generic_resolver", lambda: generics.get)
    draft = _new(pid, [_rp_line("合成後発錠Y10mg", 1, drug_code="222222", **code)], prescription_kind="regular")
    reply = pharmacy_api.write(db, "prescription.preview", {"values": draft}, actor=actor, registry=REGISTRY)
    rows = reply["differences"]
    assert len(rows) == 1 and rows[0].startswith("変更 合成先発錠X10mg → 合成後発錠Y10mg（銘柄の変更"), rows


# ---- 4.2: 監査の呼び名 ----

def test_the_audit_names_of_the_prescription_series():
    assert homecare_history.kind_label("pharmacy.prescription.create") == "処方の登録"
    assert homecare_history.kind_label("pharmacy.prescription.void") == "処方の取消し"
    assert homecare_history.kind_label("pharmacy.prescription.confirm-periods") == "服用期間の確定"
    assert homecare_history.kind_label("pharmacy.adopted-drug.add") == "採用薬の追加"
    assert homecare_history.kind_label("pharmacy.usage-preset.reorder") == "用法の候補の並べ替え"
    assert homecare_history.kind_label("pharmacy.source.merge") == "薬局の記録の統合"


@pytest.mark.parametrize("section,field,value", [
    ("lines", "timings", [{}]), ("lines", "line_kind", ["regular"]), ("lines", "started_on", 123),
    ("lines", "started_on", False), ("lines", "ended_on", 0), ("lines", "line_kind", []),
    ("lines", "usage_read", False), ("lines", "drug_code", 0),
    ("prep_groups", "timings", [{}]), ("prep_groups", "kind", ["one_pack"]), ("prep_groups", "positions", [[1]]),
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
def test_only_text_blanks_or_null_can_clear_saved_line_details(ledger, blank):
    db, actor, pid = ledger
    line = _rp_line("合成錠", 1, code_system="demo", drug_code="X1", usage_read="manual")
    made = rx.create(db, _new(pid, [line]), actor=actor)
    rid = made["prescription_id"]
    values = {"prep_groups": [], "mixes": [], "lines": [{**line, "code_system": False, "drug_code": 0,
                                                          "started_on": False, "ended_on": 0, "line_kind": [], "usage_read": {}}]}
    with pytest.raises(records.InvalidFields) as exc:
        rx.update(db, rid, values, expected_version=1, actor=actor)
    assert set(exc.value.fields) == {f"lines.1.{name}" for name in ("drug_code", "started_on", "ended_on", "line_kind", "usage_read")}
    assert rx.prescription(db, rid) == made
    clear = dict.fromkeys(("code_system", "drug_code", "started_on", "ended_on", "line_kind", "usage_read"), blank)
    values["lines"] = [{**line, **clear}]
    saved = rx.update(db, rid, values, expected_version=1, actor=actor)["lines"][0]
    assert all(saved[key] is None for key in ("code_system", "drug_code", "started_on", "ended_on"))
    assert saved["line_kind"] == saved["usage_read"] == ""


@pytest.mark.parametrize("details, missing", [
    ({"line_kind": "prn", "times": 10}, ("times",)),
    ({"line_kind": "topical", "total_quantity": 5, "total_unit": "g"}, ("total_quantity", "total_unit")),
    ({"line_kind": "injection", "route": "intravenous", "administration": "合成指示"}, ("administration",)),
    ({"line_kind": "regular", "pack_exclusion": "light", "pack_exclusion_note": "合成補足"}, ("pack_exclusion_note",)),
])
def test_saved_details_cannot_disappear_on_unnumbered_lines(ledger, details, missing):
    db, actor, pid = ledger
    line = {"drug_name": "合成薬", "days": None, **details}
    made = rx.create(db, _new(pid, [line]), actor=actor)
    rid = made["prescription_id"]
    stale = {key: value for key, value in line.items() if key not in missing}
    values = {"lines": [stale]}
    with pytest.raises(ValueError, match="stale_client"):
        rx.draft(db, values, prescription_id=rid)
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, rid, values, expected_version=made["version"], actor=actor)
    with pytest.raises(ValueError, match="stale_client"):
        rx.create(db, _new(pid, [stale], copied_from=rid), expected_source_version=made["version"], actor=actor)
    assert rx.for_patient(db, pid) == [made]
    cleared = {**line, **{key: NEW_DEFAULTS[key] for key in missing}}
    edited = rx.update(db, rid, {"lines": [cleared]}, expected_version=made["version"], actor=actor)
    assert all(edited["lines"][0][key] == NEW_DEFAULTS[key] for key in missing)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        rx.update(db, rid, values, expected_version=made["version"], actor=actor)
    assert rx.prescription(db, rid) == edited


def test_unnumbered_counts_allow_days_and_explicit_row_changes(ledger):
    db, actor, pid = ledger
    line = {"drug_name": "合成薬", "line_kind": "prn"}
    other = {"drug_name": "合成薬", "line_kind": "regular", "days": 7}
    made = rx.create(db, _new(pid, [{**line, "times": 5}, other, {**line, "times": 8}]), actor=actor)
    rid = made["prescription_id"]
    with pytest.raises(ValueError, match="stale_client"):
        rx.update(db, rid, {"lines": [other, {**line, "times": 8}, line]}, expected_version=1, actor=actor)
    edited = rx.update(db, rid, {"lines": [other, {**line, "days": 8}]}, expected_version=1, actor=actor)
    assert [(row["days"], row["times"]) for row in edited["lines"]] == [(7, None), (None, 8)]
    changed = rx.update(db, rid, {"lines": [other]}, expected_version=edited["version"], actor=actor)
    assert changed["lines"] == [edited["lines"][0]]


def test_copy_cannot_silently_flatten_an_rp_prescription(ledger):
    db, actor, pid = ledger
    group = {"group_no": 1, "kind": "separate", "positions": [1]}
    made = rx.create(db, _new(pid, [_prn_line("合成頓用", 1)], prep_groups=[group]), actor=actor)
    values = {"copied_from": made["prescription_id"], "patient_id": pid, "issued_on": "2026-12-08"}
    with pytest.raises(ValueError, match="stale_client"):
        rx.create(db, {**values, "lines": [{"drug_name": "合成頓用", "line_kind": "prn", "times": 10}]},
                  expected_source_version=made["version"], actor=actor)
    with pytest.raises(records.InvalidFields) as error:
        rx.create(db, {**values, "lines": made["lines"]}, actor=actor)
    assert error.value.fields == ["mixes", "prep_groups"]
    assert rx.for_patient(db, pid) == [made]
    copied = rx.create(db, {**values, "lines": made["lines"], "prep_groups": made["prep_groups"], "mixes": []},
                       expected_source_version=made["version"], actor=actor)
    assert copied["lines"] == made["lines"] and copied["prep_groups"] == made["prep_groups"]
