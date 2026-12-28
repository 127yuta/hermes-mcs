"""処方全体・RP・薬品・調製単位の追加指示を版付きで保存・更新・参照できることを合成台帳で確認する。"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import sqlite3

import pytest

from homecare_records import InvalidFields
from homecare_store import Conflict
from homecare_testkit import REGISTRY, connect, first_staff, patient, staff
import pharmacy_api
import pharmacy_dispensing as dispensing
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


@pytest.fixture
def env(tmp_path):
    with closing(connect(tmp_path / "instructions.db")) as db:
        actor = first_staff(db)["staff_id"]
        pid = patient(db, actor, birth_date="1950-04-01")["patient_id"]
        other = patient(db, actor, birth_date="1952-08-10")["patient_id"]
        yield {"db": db, "actor": actor, "patient": pid, "other": other}


def _two_lines(patient_id, **extra):
    return {
        "patient_id": patient_id,
        "issued_on": "2026-12-20",
        "prescription_kind": "regular",
        "institution": "合成中央病院",
        "department": "内科",
        "lines": [
            line("合成A錠10mg", 1, amount="1", unit="錠", days=14),
            line("合成B錠20mg", 2, amount="1", unit="錠", days=14),
        ],
        "prep_groups": [],
        "mixes": [],
        **extra,
    }


def _crush(target_no, *, origin=None, amount="1"):
    return {
        "kind": "processing",
        "status": "confirmed",
        "origin": origin or {"kind": "manual"},
        "targets": [{"scope": "line", "number": target_no}],
        "starts_on": "2026-12-20",
        "ends_on": "2027-01-02",
        "timings": ["morning"],
        "value": {
            "method": "crush",
            "quantity": {"amount": amount, "unit": "錠", "basis": "product", "meaning": "single"},
        },
    }


def test_prescription_without_instructions_keeps_null_pointer_and_clean_shape(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    created = prescriptions.create(db, _two_lines(pid), actor=actor)
    assert "instructions" not in created
    assert "instruction_version" not in created
    row = db.execute("SELECT instruction_version FROM pharmacy_prescriptions WHERE prescription_id=?",
                     (created["prescription_id"],)).fetchone()
    assert row["instruction_version"] is None
    assert db.execute("SELECT count(*) FROM pharmacy_instruction_versions").fetchone()[0] == 0


def _create_confirmed(db, values, *, actor):
    preview = prescriptions.draft(db, values)
    return prescriptions.create(db, values, actor=actor, expected_digest=preview["digest"])


def test_create_update_reorder_remove_and_content_digest_follow_instruction_versions(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    first = _crush(1)
    base_values = _two_lines(pid, instructions=[first])
    with pytest.raises(InvalidFields) as err:
        prescriptions.create(db, base_values, actor=actor)
    assert err.value.fields == ["expected_digest"]
    created = _create_confirmed(db, base_values, actor=actor)
    assert created["version"] == 1
    assert created["instructions"] == [first]
    assert "instruction_version" not in created
    digest_v1 = dispensing.content_digest(created)

    # ヘッダのみの更新は既存の指示を引き継ぐ。
    noted = prescriptions.update(db, created["prescription_id"], {"note": "申し送りあり"},
                                 expected_version=1, actor=actor)
    assert noted["version"] == 2
    assert noted["instructions"] == [first]
    assert dispensing.content_digest(noted) == digest_v1

    # 薬の行を送るのに instructions を省略する旧クライアントは拒否される。
    swapped_lines = [created["lines"][1], created["lines"][0]]
    swapped_payload = {
        "lines": [
            line("合成B錠20mg", 1, amount="1", unit="錠", days=14),
            line("合成A錠10mg", 2, amount="1", unit="錠", days=14),
        ],
        "prep_groups": [],
        "mixes": [],
    }
    assert len(swapped_lines) == 2
    with pytest.raises(ValueError, match="stale_client"):
        prescriptions.update(db, created["prescription_id"], swapped_payload,
                             expected_version=2, actor=actor)

    # instructions を変える更新は事前確認ダイジェストが必須。
    moved = _crush(2, origin={"kind": "prescription", "id": created["prescription_id"], "version": 2})
    with pytest.raises(InvalidFields) as err:
        prescriptions.update(db, created["prescription_id"], {**swapped_payload, "instructions": [moved]},
                             expected_version=2, actor=actor)
    assert err.value.fields == ["expected_digest"]

    preview = prescriptions.draft(db, {**swapped_payload, "instructions": [moved]},
                                  prescription_id=created["prescription_id"])
    assert preview["instructions"] == [moved]
    updated = prescriptions.update(db, created["prescription_id"], {**swapped_payload, "instructions": [moved]},
                                   expected_version=2, actor=actor, expected_digest=preview["digest"])
    assert updated["version"] == 3
    assert updated["instructions"] == [moved]
    assert dispensing.content_digest(updated) != digest_v1

    # 空配列を明示すると削除版が記録され、履歴は追記専用で残る。
    clear_preview = prescriptions.draft(db, {**swapped_payload, "instructions": []},
                                        prescription_id=created["prescription_id"])
    cleared = prescriptions.update(db, created["prescription_id"], {**swapped_payload, "instructions": []},
                                   expected_version=3, actor=actor, expected_digest=clear_preview["digest"])
    assert cleared["version"] == 4
    assert "instructions" not in cleared
    versions = [tuple(r) for r in db.execute(
        "SELECT version, instruction_count FROM pharmacy_instruction_versions "
        "WHERE owner_kind='prescription' AND owner_id=? ORDER BY version",
        (created["prescription_id"],))]
    assert versions == [(1, 1), (2, 1), (3, 1), (4, 0)]


def test_copy_requires_instructions_and_validates_origin_patient_and_version(env):
    db, actor, pid, other = env["db"], env["actor"], env["patient"], env["other"]
    first = _create_confirmed(db, _two_lines(pid, instructions=[_crush(1)]), actor=actor)
    other_rx = prescriptions.create(db, _two_lines(other), actor=actor)

    with pytest.raises(ValueError, match="stale_client"):
        prescriptions.create(db, {**_two_lines(pid, issued_on="2026-12-27"),
                                  "copied_from": first["prescription_id"]}, actor=actor)

    # 別患者の処方や存在しない版を由来に指定すると拒否される。
    bad_origin = _crush(1, origin={"kind": "prescription", "id": first["prescription_id"], "version": 9})
    with pytest.raises(Conflict, match="version_conflict"):
        prescriptions.create(db, {**_two_lines(pid, issued_on="2026-12-27"),
                                  "copied_from": first["prescription_id"],
                                  "instructions": [bad_origin]}, actor=actor)
    wrong_id = _crush(1, origin={"kind": "prescription", "id": other_rx["prescription_id"], "version": 1})
    with pytest.raises(InvalidFields):
        prescriptions.create(db, {**_two_lines(pid, issued_on="2026-12-27"),
                                  "copied_from": first["prescription_id"],
                                  "instructions": [wrong_id]}, actor=actor)

    carried = _crush(1, origin={"kind": "prescription", "id": first["prescription_id"], "version": 1})
    copied = _create_confirmed(db, {**_two_lines(pid, issued_on="2026-12-27"),
                                    "copied_from": first["prescription_id"],
                                    "instructions": [carried]}, actor=actor)
    assert copied["instructions"] == [carried]


def test_instruction_tables_enforce_append_only_and_sealing_triggers(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    created = _create_confirmed(db, _two_lines(pid, instructions=[_crush(1)]), actor=actor)
    rx_id = created["prescription_id"]

    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("UPDATE pharmacy_instructions SET status='none' WHERE owner_id=?", (rx_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_instruction_targets WHERE owner_id=?", (rx_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_instruction_versions WHERE owner_id=?", (rx_id,))
    with pytest.raises(sqlite3.IntegrityError, match="sealed_instructions"):
        db.execute("""
            INSERT INTO pharmacy_instructions(owner_kind,owner_id,version,ordinal,kind,status,origin,
                source_id,source_version,starts_on,ends_on,timings,details)
            VALUES('prescription',?,1,2,'processing','none','manual',NULL,NULL,NULL,NULL,'[]','{}')
        """, (rx_id,))


# --- X03 (#1633): schedule ---------------------------------------------------


def _schedule_item(target_no, value, *, status="confirmed", starts_on=None, ends_on=None, timings=None):
    item = {
        "kind": "schedule",
        "status": status,
        "origin": {"kind": "manual"},
        "targets": [{"scope": "line", "number": target_no}],
    }
    if starts_on is not None:
        item["starts_on"] = starts_on
    if ends_on is not None:
        item["ends_on"] = ends_on
    if timings is not None:
        item["timings"] = timings
    if value is not None:
        item["value"] = value
    return item


def _qty(amount="1", unit="錠", basis="product", meaning="single"):
    return {"amount": amount, "unit": unit, "basis": basis, "meaning": meaning}


def test_x03_schedule_patterns_preserve_dose_days_vs_calendar_days_and_no_auto_fill(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    # 隔日7回分（暦13日）と連続7日（暦7日）を区別し、開始日不明でも starts_on を自動補完しない。
    every_other = _schedule_item(
        1,
        {"pattern": "every_other_day", "start_basis": "unknown", "dose_days": 7, "calendar_days": 13,
         "quantity": _qty("1")},
    )
    daily = _schedule_item(
        2,
        {"pattern": "daily", "start_basis": "specified_date", "dose_days": 7, "calendar_days": 7,
         "quantity": _qty("1")},
        starts_on="2026-12-20", ends_on="2026-12-26",
    )
    created = _create_confirmed(db, _two_lines(pid, instructions=[every_other, daily]), actor=actor)
    assert created["instructions"] == [every_other, daily]
    assert "starts_on" not in created["instructions"][0]
    assert "ends_on" not in created["instructions"][0]


def test_x03_weekdays_specific_dates_cycle_alternating_titration_and_prn(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    items = [
        _schedule_item(
            1,
            {"pattern": "weekdays", "weekdays": ["fri", "mon", "wed"], "dose_days": 3, "calendar_days": 7,
             "quantity": _qty("1")},
            starts_on="2026-12-21", ends_on="2026-12-27", timings=["morning"],
        ),
        _schedule_item(
            1,
            {"pattern": "specific_dates", "dates": ["2026-12-24", "2026-12-21"], "dose_days": 2,
             "quantity": _qty("0.5")},
            starts_on="2026-12-21", ends_on="2026-12-27", timings=["evening"],
        ),
        _schedule_item(
            2,
            {"pattern": "cycle", "on_days": 21, "off_days": 7, "cycles": 1, "phase": "unknown",
             "dose_days": 21, "calendar_days": 28},
            starts_on="2026-12-20", ends_on="2027-01-16",
        ),
        _schedule_item(
            2,
            {"pattern": "alternating", "steps": [
                {"quantity": _qty("1"), "per_day": 1},
                {"quantity": _qty("1/2"), "per_day": 1},
            ]},
            starts_on="2027-01-17", ends_on="2027-01-30",
        ),
        _schedule_item(
            2,
            {"pattern": "titration", "direction": "decrease", "steps": [
                {"quantity": _qty("2"), "days": 3, "starts_on": "2027-02-01", "ends_on": "2027-02-03"},
                # 2027-02-04 は欠落期間でも勝手に休薬段階を作らずそのまま保持する。
                {"quantity": _qty("1"), "days": 3, "starts_on": "2027-02-05", "ends_on": "2027-02-07"},
            ]},
            starts_on="2027-02-01", ends_on="2027-02-07",
        ),
        _schedule_item(
            2,
            {"pattern": "prn_conditional", "condition": "発熱38.5度以上のとき",
             "max_times": 5, "max_per_day": 3, "min_interval_hours": 6, "quantity": _qty("1")},
            starts_on="2027-02-08", ends_on="2027-02-28",
        ),
    ]
    created = _create_confirmed(db, _two_lines(pid, instructions=items), actor=actor)
    saved = created["instructions"]
    assert saved[0]["value"]["weekdays"] == ["mon", "wed", "fri"]
    assert saved[1]["value"]["dates"] == ["2026-12-21", "2026-12-24"]
    assert saved[2]["value"]["phase"] == "unknown"
    assert len(saved[3]["value"]["steps"]) == 2
    assert len(saved[4]["value"]["steps"]) == 2
    assert saved[5]["value"]["min_interval_hours"] == 6


def test_x03_schedule_rejects_inconsistent_days_overlaps_and_prn_contradictions(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    invalid_cases = [
        # 投与日数 > 暦日数
        [_schedule_item(1, {"pattern": "every_other_day", "dose_days": 8, "calendar_days": 7})],
        # 隔日7回分に対して暦日数10日は物理的に収まらない
        [_schedule_item(1, {"pattern": "every_other_day", "dose_days": 7, "calendar_days": 10})],
        # start_basis=unknown なのに starts_on を指定
        [_schedule_item(1, {"pattern": "every_other_day", "start_basis": "unknown"}, starts_on="2026-12-20")],
        # start_basis=specified_date なのに starts_on が欠落
        [_schedule_item(1, {"pattern": "every_other_day", "start_basis": "specified_date"})],
        # 期間内に該当曜日が0日
        [_schedule_item(1, {"pattern": "weekdays", "weekdays": ["mon"]},
                        starts_on="2026-12-22", ends_on="2026-12-22")],
        # specific_dates の件数と dose_days が不一致
        [_schedule_item(1, {"pattern": "specific_dates", "dates": ["2026-12-21"], "dose_days": 2})],
        # titration 段階同士の期間重複
        [_schedule_item(1, {"pattern": "titration", "steps": [
            {"quantity": _qty("2"), "starts_on": "2026-12-20", "ends_on": "2026-12-23"},
            {"quantity": _qty("1"), "starts_on": "2026-12-23", "ends_on": "2026-12-26"},
        ]})],
        # 頓用の間隔と1日上限回数の矛盾（8時間おきで1日4回は24時間に収まらない）
        [_schedule_item(1, {"pattern": "prn_conditional", "condition": "疼痛時",
                            "max_per_day": 4, "min_interval_hours": 8})],
        # 同一薬・同期間・同時点での複数 schedule 指示の重複矛盾
        [
            _schedule_item(1, {"pattern": "every_other_day"}, starts_on="2026-12-20", ends_on="2026-12-30",
                           timings=["morning"]),
            _schedule_item(1, {"pattern": "weekdays", "weekdays": ["mon", "wed"]},
                           starts_on="2026-12-25", ends_on="2027-01-05", timings=["morning"]),
        ],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _two_lines(pid, instructions=bad))

    # 重なる比較対象を status='conflict' として記録する場合は許可される。
    conflict_pair = [
        _schedule_item(1, {"pattern": "every_other_day"}, starts_on="2026-12-20", ends_on="2026-12-30"),
        _schedule_item(1, None, status="conflict", starts_on="2026-12-25", ends_on="2027-01-05"),
    ]
    created = _create_confirmed(db, _two_lines(pid, instructions=conflict_pair), actor=actor)
    assert created["instructions"][1]["status"] == "conflict"


# --- X04 (#1634): packing ----------------------------------------------------


def _packing_item(targets, value, *, starts_on=None, ends_on=None, timings=None):
    item = {
        "kind": "packing",
        "status": "confirmed",
        "origin": {"kind": "manual"},
        "targets": targets,
        "value": value,
    }
    if starts_on is not None:
        item["starts_on"] = starts_on
    if ends_on is not None:
        item["ends_on"] = ends_on
    if timings is not None:
        item["timings"] = timings
    return item


def test_x04_packing_by_timing_date_cross_rp_and_coexistence_with_crush(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    # 朝は別RPの1・2を一包化、夕は1を粉砕後別包、2を吸湿のため包外、さらに1に粉砕を併用する。
    items = [
        _packing_item(
            [{"scope": "line", "number": 1}, {"scope": "line", "number": 2}],
            {"method": "one_pack", "group_label": "朝一包"},
            starts_on="2026-12-20", ends_on="2027-01-02", timings=["morning"],
        ),
        _packing_item(
            [{"scope": "line", "number": 1}],
            {"method": "separate", "reason": "crushed_separate", "group_label": "夕粉砕別包"},
            starts_on="2026-12-20", ends_on="2027-01-02", timings=["evening"],
        ),
        _packing_item(
            [{"scope": "line", "number": 2}],
            {"method": "excluded", "exclusion_reason": "moisture"},
            starts_on="2026-12-20", ends_on="2027-01-02", timings=["evening"],
        ),
        _crush(1),
    ]
    created = _create_confirmed(db, _two_lines(pid, instructions=items), actor=actor)
    assert created["instructions"] == items


def test_x04_packing_rejects_conflicts_and_invalid_exclusion_reasons(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    line1 = [{"scope": "line", "number": 1}]
    invalid_cases = [
        # 同一時点での一包化と包外の矛盾
        [
            _packing_item(line1, {"method": "one_pack"}, timings=["morning"]),
            _packing_item(line1, {"method": "excluded", "exclusion_reason": "light"}, timings=["morning"]),
        ],
        # 同一時点での一包化と別包の矛盾
        [
            _packing_item(line1, {"method": "one_pack"}, timings=["morning"]),
            _packing_item(line1, {"method": "separate", "reason": "powder"}, timings=["morning"]),
        ],
        # 同一時点の二重包含（期間が一部重複）
        [
            _packing_item(line1, {"method": "one_pack", "group_label": "A"},
                          starts_on="2026-12-20", ends_on="2026-12-26", timings=["morning"]),
            _packing_item(line1, {"method": "one_pack", "group_label": "B"},
                          starts_on="2026-12-26", ends_on="2027-01-02", timings=["morning"]),
        ],
        # 包外理由 other で exclusion_note 未入力
        [_packing_item(line1, {"method": "excluded", "exclusion_reason": "other"})],
        # exclusion_reason なしで exclusion_note のみ
        [_packing_item(line1, {"method": "excluded", "exclusion_note": "詳細のみ"})],
        # one_pack に exclusion_reason を付ける
        [_packing_item(line1, {"method": "one_pack", "exclusion_reason": "moisture"})],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _two_lines(pid, instructions=bad))

    # 朝限定の one_pack グループと夕限定の excluded 追加指示は共存できるが、朝 excluded は矛盾する。
    with_morning_group = _two_lines(
        pid,
        prep_groups=[{"group_no": 1, "kind": "one_pack", "label": "朝", "timings": ["morning"],
                      "note": "", "positions": [1]}],
    )
    ok_evening = _packing_item(line1, {"method": "excluded", "exclusion_reason": "light"}, timings=["evening"])
    created = _create_confirmed(db, {**with_morning_group, "instructions": [ok_evening]}, actor=actor)
    assert created["instructions"] == [ok_evening]

    bad_morning = _packing_item(line1, {"method": "excluded", "exclusion_reason": "light"}, timings=["morning"])
    with pytest.raises(InvalidFields):
        prescriptions.draft(db, {**with_morning_group, "instructions": [bad_morning]})


# --- X05 (#1635): processing & pharmacist confirmation -----------------------


def _processing_item(target_no, value, *, timings=None):
    item = {
        "kind": "processing",
        "status": "confirmed",
        "origin": {"kind": "manual"},
        "targets": [{"scope": "line", "number": target_no}],
        "value": value,
    }
    if timings is not None:
        item["timings"] = timings
    return item


def _checked_group(pid, actor):
    proof = dict(status="confirmed", evidence_version="合成版1", evidence_date="2026-12-20", confirmed_by=actor)
    item = _processing_item(1, {"method": "crush", "confirmation": proof})
    item["targets"] = [{"scope": "group", "number": 1}]
    return _two_lines(pid, instructions=[item], prep_groups=[{"group_no": 1, "kind": "crush", "positions": [1]}])


def _save_edit(db, before, values, actor):
    key = before["prescription_id"]
    preview = prescriptions.draft(db, values, prescription_id=key, expected_version=before["version"])
    return pharmacy_api.write(db, "prescription.update", {
        "id": key, "values": values, "expected_version": before["version"], "expected_digest": preview["digest"]},
        registry=REGISTRY, actor=actor)["record"]


def test_changed_group_cannot_transfer_confirmation_to_another_drug(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    values = _checked_group(pid, actor)
    original = _create_confirmed(db, values, actor=actor)
    key = original["prescription_id"]
    changed = deepcopy(values)
    del changed["patient_id"]
    changed["prep_groups"][0]["positions"] = [2]
    with pytest.raises(InvalidFields) as preview:
        prescriptions.draft(db, changed, prescription_id=key)
    with pytest.raises(InvalidFields) as save:
        pharmacy_api.write(db, "prescription.update", {
            "id": key, "values": changed, "expected_version": 1, "expected_digest": "合成の旧確認"},
            registry=REGISTRY, actor=actor)
    assert preview.value.fields == save.value.fields == ["instructions.1.reconfirm"]
    assert prescriptions.prescription(db, key) == original
    changed["instructions"][0]["value"]["confirmation"] = {"status": "unconfirmed"}
    held = _save_edit(db, original, changed, actor)
    assert dispensing._instruction_blockers(held) == [
        {"kind": "processing", "reason": "processing_unconfirmed", "targets": [{"scope": "group", "number": 1}]}]
    changed["instructions"] = values["instructions"]
    checked = _save_edit(db, held, changed, actor)
    assert not dispensing._instruction_blockers(checked)
    assert checked["version"] == 3


def test_current_actor_may_keep_an_equivalent_confirmation_but_not_make_one_for_someone_else(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    other = staff(db, actor, codes=("pharmacy.pharmacist",))["staff_id"]
    values = _checked_group(pid, actor)
    with pytest.raises(InvalidFields) as new:
        _create_confirmed(db, values, actor=other)
    assert new.value.fields == ["instructions.1.confirmed_by"]
    original = _create_confirmed(db, values, actor=actor)
    reordered = deepcopy(values)
    del reordered["patient_id"]
    reordered["lines"] = [dict(row, rp_no=n) for n, row in enumerate(reversed(values["lines"]), 1)]
    reordered["prep_groups"][0]["positions"] = [2]
    retained = _save_edit(db, original, reordered, other)
    assert retained["instructions"] == original["instructions"]
    proof = reordered["instructions"][0]["value"]["confirmation"]
    proof["evidence_version"] = "合成版2"
    with pytest.raises(InvalidFields) as changed:
        _save_edit(db, retained, reordered, other)
    assert changed.value.fields == ["instructions.1.confirmed_by"]
    proof["confirmed_by"] = other
    assert _save_edit(db, retained, reordered, other)["instructions"] == reordered["instructions"]


def test_saved_unconfirmed_target_can_be_checked_with_a_siblings_evidence(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    values = _checked_group(pid, actor)
    sibling = _processing_item(2, {"method": "crush", "confirmation": {"status": "unconfirmed"}})
    values["instructions"].append(sibling)
    held = _create_confirmed(db, values, actor=actor)
    sibling["value"]["confirmation"] = deepcopy(values["instructions"][0]["value"]["confirmation"])
    checked = _save_edit(db, held, {"instructions": values["instructions"]}, actor)
    assert not dispensing._instruction_blockers(checked)


@pytest.mark.parametrize("scope", ["line", "rp", "group", "prescription"])
def test_same_number_with_substituted_product_cannot_reuse_confirmation_on_edit_or_copy(env, scope):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    values = _checked_group(pid, actor)
    item = values["instructions"][0]
    item["targets"] = [{"scope": scope}] if scope == "prescription" else [{"scope": scope, "number": 1}]
    original = _create_confirmed(db, values, actor=actor)
    del values["patient_id"]
    values["lines"][0]["drug_name"] = "合成薬の変更"
    with pytest.raises(InvalidFields) as edit:
        _save_edit(db, original, values, actor)
    copied = dict(values, patient_id=pid, issued_on="2026-12-28", copied_from=original["prescription_id"])
    item["origin"] = {"kind": "prescription", "id": original["prescription_id"], "version": 1}
    with pytest.raises(InvalidFields) as copy:
        prescriptions.draft(db, copied)
    assert edit.value.fields == copy.value.fields == ["instructions.1.reconfirm"]


def test_copy_origin_survives_full_memo_resubmission_but_not_a_forged_reference(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    values = _checked_group(pid, actor)
    first = _create_confirmed(db, values, actor=actor)
    copied = deepcopy(values)
    copied.update(issued_on="2026-12-27", copied_from=first["prescription_id"])
    item = copied["instructions"][0]
    item["origin"] = {"kind": "prescription", "id": first["prescription_id"], "version": first["version"]}
    item["value"]["confirmation"] = {"status": "unconfirmed"}
    second = _create_confirmed(db, copied, actor=actor)
    prescriptions.update(db, first["prescription_id"], {"note": "合成の追記"}, expected_version=1, actor=actor)
    del copied["patient_id"], copied["copied_from"]
    copied["note"] = "合成のメモ訂正"
    retained = _save_edit(db, second, copied, actor)
    assert retained["instructions"] == second["instructions"]
    assert retained["note"] == copied["note"]
    for changed in ({"prep_groups": [{"group_no": 1, "kind": "crush", "positions": [2]}]},
                    {"instructions": [{**item, "origin": {**item["origin"], "version": 2}}]},
                    {"instructions": [{**item, "value": {**item["value"], "note": "合成の変更"}}]}):
        with pytest.raises(InvalidFields) as err:
            _save_edit(db, retained, {**copied, **changed}, actor)
        assert err.value.fields == ["instructions.1.origin"]
    item["origin"] = {"kind": "corrected"}
    item["value"]["note"] = "合成の変更"
    assert _save_edit(db, retained, copied, actor)["instructions"] == [item]


def test_x05_processing_separates_instruction_from_pharmacist_confirmation(env):
    db, pharmacist_id, pid = env["db"], env["actor"], env["patient"]
    items = [
        # 未確認（confirmation 省略・unconfirmed・unknown・contraindicated）は自動可判定しない。
        _processing_item(1, {
            "method": "crush",
            "product_digest": "prod-synthetic-a-10mg",
            "route": "oral",
            "quantity": _qty("1/2"),
            "confirmation": {"status": "unconfirmed"},
        }, timings=["morning"]),
        _processing_item(1, {
            "method": "divide",
            "product_digest": "prod-synthetic-a-10mg",
            "quantity": _qty("1/2"),
            "confirmation": {"status": "unknown", "note": "添付文書確認待ち"},
        }, timings=["evening"]),
        _processing_item(2, {
            "method": "suspend",
            "product_digest": "prod-synthetic-b-20mg",
            "route": "enteral_tube",
            "confirmation": {
                "status": "confirmed",
                "evidence_source": "電子添文",
                "evidence_version": "2026年10月改訂(第5版)",
                "evidence_date": "2026-12-20",
                "confirmed_by": pharmacist_id,
            },
        }),
        _processing_item(2, {
            "method": "decapsulate",
            "product_digest": "prod-synthetic-b-20mg",
            "confirmation": {
                "status": "contraindicated",
                "evidence_source": "電子添文",
                "evidence_version": "2026年10月改訂(第5版)",
                "evidence_date": "2026-12-20",
                "confirmed_by": pharmacist_id,
                "note": "徐放性製剤のため脱カプセル不可",
            },
        }),
    ]
    created = _create_confirmed(db, _two_lines(pid, instructions=items), actor=pharmacist_id)
    saved = created["instructions"]
    assert saved == items
    assert instructions.is_processing_confirmed(saved[0]) is False
    assert instructions.is_processing_confirmed(saved[1]) is False
    assert instructions.is_processing_confirmed(saved[2]) is True
    assert instructions.is_processing_confirmed(saved[3]) is False
    assert instructions.is_processing_confirmed(_crush(1)) is False


def test_x05_processing_rejects_clerk_confirmation_and_missing_evidence(env):
    db, pharmacist_id, pid = env["db"], env["actor"], env["patient"]
    clerk_id = staff(db, pharmacist_id, name="合成 事務", codes=("core.clerk",))["staff_id"]
    base_confirm = {
        "status": "confirmed",
        "evidence_version": "第3版",
        "evidence_date": "2026-12-20",
        "confirmed_by": pharmacist_id,
    }
    invalid_cases = [
        # 事務職員の staff_id では薬剤師確認を成立させない
        [_processing_item(1, {"method": "crush", "confirmation": {**base_confirm, "confirmed_by": clerk_id}})],
        # 根拠版が欠落
        [_processing_item(1, {"method": "crush", "confirmation": {
            k: v for k, v in base_confirm.items() if k != "evidence_version"}})],
        # 根拠日が欠落
        [_processing_item(1, {"method": "crush", "confirmation": {
            k: v for k, v in base_confirm.items() if k != "evidence_date"}})],
        # 確認者が欠落
        [_processing_item(1, {"method": "crush", "confirmation": {
            k: v for k, v in base_confirm.items() if k != "confirmed_by"}})],
        # unconfirmed なのに confirmed_by が入っている矛盾
        [_processing_item(1, {"method": "crush", "confirmation": {
            "status": "unconfirmed", "confirmed_by": pharmacist_id}})],
        # 同一行・同時点での同一加工 method 重複
        [
            _processing_item(1, {"method": "crush", "confirmation": {"status": "unconfirmed"}}, timings=["morning"]),
            _processing_item(1, {"method": "crush", "confirmation": {"status": "unknown"}}, timings=["morning"]),
        ],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _two_lines(pid, instructions=bad))
