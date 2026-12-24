"""電子式の用法と分量の移行。合成の旧台帳とそのバックアップを独立に更新して検証する。"""
from contextlib import closing
from dataclasses import replace
import shutil
import sqlite3

import pytest

import homecare_modules
import homecare_store
from homecare_testkit import connect, first_staff, patient
import pharmacy_module


def _header(db):
    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor)["patient_id"]
    db.execute("INSERT INTO pharmacy_prescriptions(patient_id, issued_on, period_confirmed_by, period_confirmed_at, "
               "created_at, updated_at) VALUES(?, '2026-12-01', ?, 3, 1, 2)", (pid, actor))


def _related(db, columns=None):
    """関係する表の行。columns を渡すと、その列だけを読む（後の migration が足した列は比べない）。"""
    tables = ("pharmacy_prescriptions", "pharmacy_prescription_prep_groups",
              "pharmacy_prescription_prep_members", "pharmacy_prescription_mixes")
    columns = columns or {table: [row["name"] for row in db.execute(f"PRAGMA table_info({table})")] for table in tables}
    return columns, {table: [tuple(row) for row in db.execute(
        f"SELECT {','.join(columns[table])} FROM {table} ORDER BY rowid")] for table in tables}


def test_0027_preserves_the_old_ledger_and_a_restored_copy(tmp_path):
    folder = tmp_path / "pharmacy-0026"
    folder.mkdir()
    for sql in pharmacy_module.MODULE.migrations.glob("*.sql"):
        if int(sql.name[:4]) <= 26:
            shutil.copyfile(sql, folder / sql.name)
    old = [homecare_modules.CORE, replace(pharmacy_module.MODULE, migrations=folder)]
    source, restored = tmp_path / "old.db", tmp_path / "restored.db"
    select = "SELECT rowid, * FROM pharmacy_prescription_lines ORDER BY position"
    with closing(homecare_store.connect(source, old)) as db:
        _header(db)
        db.executemany(
            "INSERT INTO pharmacy_prescription_lines(rowid, prescription_id, position, drug_name, code_system, drug_code, "
            "dose, usage, days, started_on, ended_on, line_kind, timings, per_day, daily_quantity, quantity_unit, "
            "interval_days, usage_read, one_pack, mixing, comment, rp_no, mix_no, kind_source) "
            "VALUES(?,1,?,?,'demo',?,'1錠','朝',7,'2026-12-01','2026-12-07','regular',?,1,1.0,'錠',1,'manual',1,1,?,1,1,'manual')",
            [(11, 1, "合成薬甲", "A", '["morning"]', "合成の注記"), (23, 2, "合成薬乙", "B", '["morning"]', "")])
        db.execute("INSERT INTO pharmacy_prescription_prep_groups(prescription_id,group_no,kind) VALUES(1,1,'one_pack')")
        db.executemany("INSERT INTO pharmacy_prescription_prep_members VALUES(1,1,?)", [(1,), (2,)])
        db.execute("INSERT INTO pharmacy_prescription_mixes VALUES(1,1,1,'1:2','合成混合')")
        lines = [dict(row) for row in db.execute(select)]
        columns, related = _related(db)
        with closing(sqlite3.connect(restored)) as copy:
            db.backup(copy)

    for path in (source, restored):
        with closing(connect(path)) as db:
            assert [dict(row) for row in db.execute(select)] == [dict(row, direction=None, dosage=None) for row in lines]
            assert _related(db, columns) == (columns, related)
            assert [r["name"] for r in db.execute("PRAGMA index_info(rx_lines_period)")] == ["started_on", "ended_on"]
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        with pytest.raises(RuntimeError, match="newer than this code: pharmacy"):
            homecare_store.connect(path, old)


def test_0027_only_paired_objects_enable_the_extended_limits(tmp_path):
    path = tmp_path / "ledger.db"
    with closing(connect(path)) as db:
        _header(db)
        db.execute("INSERT INTO pharmacy_prescription_lines(prescription_id,position,drug_name,days,per_day,usage,"
                   "quantity_unit,total_unit) VALUES(1,1,'合成薬',365,24,?,?,?)", ("a" * 100, "b" * 10, "c" * 10))

        def rejected(column, value):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(f"UPDATE pharmacy_prescription_lines SET {column}=?", (value,))

        for key, value in {"drug_name": "a" * 101, "days": 366, "per_day": 25, "usage": "a" * 101,
                           "quantity_unit": "b" * 11, "total_unit": "c" * 11}.items():
            rejected(key, value)
        for column in ("direction", "dosage"):
            rejected(column, "{}")
        db.execute("UPDATE pharmacy_prescription_lines SET direction=?, dosage=?", ('{"form":"1"}', '{"amount":"2"}'))
        for column in ("direction", "dosage"):
            for invalid in (None, "[]", "null", "123", '"text"', "{", "{}\x00", b"{}"):
                rejected(column, invalid)
        db.execute("UPDATE pharmacy_prescription_lines SET days=999, per_day=99, usage=?, quantity_unit=?, total_unit=?, drug_name=?",
                   ("a" * 150, "b" * 18, "c" * 18, "d" * 180))
        rejected("drug_name", "d" * 181)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE pharmacy_prescription_lines SET direction=NULL, dosage=NULL")
        for key, value in {"days": 1000, "per_day": 100, "usage": "a" * 151, "quantity_unit": "b" * 19,
                           "total_unit": "c" * 19, "position": 61, "drug_code": "A", "interval_days": 32,
                           "rp_no": 61, "mix_no": 21, "times": 0, "total_quantity": 0, "prescription_id": 2}.items():
            rejected(key, value)
    with closing(connect(path)) as db:
        assert tuple(db.execute("SELECT direction,dosage,days,per_day FROM pharmacy_prescription_lines").fetchone()) == (
            '{"form":"1"}', '{"amount":"2"}', 999, 99)
