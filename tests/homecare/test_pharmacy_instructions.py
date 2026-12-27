"""処方全体・RP・薬品・調製単位の追加指示を版付きで保存・更新・参照できることを合成台帳で確認する。"""
from __future__ import annotations

from contextlib import closing
import sqlite3

import pytest

from homecare_records import InvalidFields
from homecare_store import Conflict
from homecare_testkit import connect, first_staff, patient
import pharmacy_dispensing as dispensing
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
