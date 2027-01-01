"""患者単位の抽出と利用停止・削除（#1195）— 完全合成、一時台帳。実データには触れない。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs/ops"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/homecare"))

import homecare_testkit  # noqa: E402
import patient_disclosure  # noqa: E402


def _ledger(tmp_path):
    db = homecare_testkit.connect(tmp_path / "homecare.db")
    db.execute("INSERT INTO patients(name,phone,created_at,updated_at) VALUES('合成 花子','000',0,0)")
    db.execute("INSERT INTO patients(name,phone,created_at,updated_at) VALUES('合成 太郎','000',0,0)")
    db.execute("INSERT INTO staff(name,created_at,updated_at) VALUES('合成 職員',0,0)")
    db.execute(
        "INSERT INTO referrals(name,referral_date,created_at,updated_at,patient_id,stage) "
        "VALUES('合成 花子','2026-06-01',0,0,1,'started')")
    db.execute("INSERT INTO referral_stages(referral_id,stage,on_date,actor_staff_id,at) VALUES(1,'started','2026-06-10',1,0)")
    db.commit()
    db.close()
    return str(tmp_path / "homecare.db")


def test_tables_discovery_and_inventory(tmp_path):
    path = _ledger(tmp_path)
    db = patient_disclosure._connect(path)
    tables = patient_disclosure.patient_tables(db)
    assert "patients" in tables and "referrals" in tables
    found = patient_disclosure.inventory(db, 1)
    assert found["tables"]["patients"][0]["name"] == "合成 花子"
    assert all(row["name"] != "合成 太郎" for rows in found["tables"].values() for row in rows), "別人は混ざらない"
    db.close()


def test_extract_writes_private_files(tmp_path):
    path = _ledger(tmp_path)
    out = tmp_path / "extract"
    manifest = patient_disclosure.extract(path, 1, str(out))
    assert manifest["total_rows"] >= 2
    patients_file = json.loads((out / "patients.json").read_text(encoding="utf-8"))
    assert len(patients_file) == 1 and patients_file[0]["name"] == "合成 花子"
    assert not (out / "staff.json").exists(), "患者に結ばない表は出ない"
    import os
    assert oct(os.stat(out).st_mode)[-3:] == "700"
    db = patient_disclosure._connect(path)
    assert db.execute("SELECT count(*) FROM patients").fetchone()[0] == 2, "抽出は読取り専用"
    db.close()


def test_erase_requires_human_confirmation(tmp_path):
    path = _ledger(tmp_path)
    with pytest.raises(ValueError, match="human_confirmation_required"):
        patient_disclosure.erase(path, 1, confirm_human=False, reason="合成の請求", receipt_dir=str(tmp_path))
    with pytest.raises(ValueError, match="human_confirmation_required"):
        patient_disclosure.erase(path, 1, confirm_human=True, reason="", receipt_dir=str(tmp_path))
    db = patient_disclosure._connect(path)
    assert db.execute("SELECT count(*) FROM patients WHERE patient_id=1").fetchone()[0] == 1, "承認なしでは何も消えない"
    db.close()


def test_erase_preview_matches_execution_and_protected_kept(tmp_path):
    path = _ledger(tmp_path)
    db = patient_disclosure._connect(path)
    preview = patient_disclosure.erase_preview(db, 1)
    db.close()
    assert preview["erase"].get("patients") == 1
    assert "referral_stages" not in preview["erase"], "追記専用は消さない"
    receipt = patient_disclosure.erase(path, 1, confirm_human=True, reason="合成の本人請求",
                                       receipt_dir=str(tmp_path / "receipts"))
    assert receipt["removed_total"] == preview["erase_total"], "プレビューと実行の件数が一致"
    db = patient_disclosure._connect(path)
    assert db.execute("SELECT count(*) FROM patients WHERE patient_id=1").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM patients WHERE patient_id=2").fetchone()[0] == 1, "もう1人は残る"
    assert db.execute("SELECT count(*) FROM referral_stages").fetchone()[0] == 1, "追記専用の記録は残る"
    assert db.execute("SELECT count(*) FROM referrals WHERE patient_id=1").fetchone()[0] == 0
    db.close()
    receipts = list((tmp_path / "receipts").glob("erase-receipt-*.json"))
    assert receipts, "実行の記録が残る"
    saved = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert saved["reason"] == "合成の本人請求" and saved["patient_id"] == 1


def test_erase_rolls_back_wholesale_on_failure(tmp_path):
    path = _ledger(tmp_path)
    # protected trigger table with patient_id erasable rows: simulate a mid-erasure failure by
    # dropping one erasable table's delete ability — simplest: make referrals read-only trigger
    db = patient_disclosure._connect(path, write=True)
    db.execute("CREATE TRIGGER no_delete_referrals BEFORE DELETE ON referrals BEGIN SELECT RAISE(ABORT, 'x'); END")
    db.commit()
    db.close()
    with pytest.raises(Exception):
        patient_disclosure.erase(path, 1, confirm_human=True, reason="合成", receipt_dir=str(tmp_path))
    db = patient_disclosure._connect(path)
    assert db.execute("SELECT count(*) FROM patients WHERE patient_id=1").fetchone()[0] == 1, "途中で失敗したら全体が戻る"
    db.close()
