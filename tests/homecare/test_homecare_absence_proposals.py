"""入院の予告と確定の分離（#568）— 完全合成、一時台帳。"""
import pytest

import homecare_absence_proposals as proposals
import homecare_catalog
import homecare_records as records

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    records.create(db, "staff", {"name": "職員", "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                   registry=REGISTRY)
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者A', '000', 0, 0)")
    db.commit()


def test_acceptance_chain_admit_postpone_withdraw_admit_discharge(db):
    """入院予定→延期→撤回→実際の入院→退院。"""
    _setup(db)
    made = proposals.propose(db, 1, {"kind": "hospital", "planned_start": "2026-06-10"}, actor=1)
    pid = made["proposal_id"]
    assert db.execute("SELECT count(*) FROM patient_absences").fetchone()[0] == 0, "予告は確定の期間を作らない"
    proposals.postpone(db, pid, {"planned_start": "2026-06-20"}, expected_version=1, actor=1)
    row = db.execute("SELECT * FROM absence_proposals WHERE proposal_id=?", (pid,)).fetchone()
    assert row["planned_start"] == "2026-06-20" and row["status"] == "postponed"
    out = proposals.withdraw(db, pid, expected_version=2, actor=1)
    assert "自動で取消されません" in out["note"]
    with pytest.raises(Exception):
        proposals.postpone(db, pid, {"planned_start": "2026-07-01"}, expected_version=3, actor=1), "撤回後は動かない"
    # 実際の入院: 新しい候補を採用して確定期間にする
    actual = proposals.propose(db, 1, {"kind": "hospital", "planned_start": "2026-06-22"}, actor=1)
    adopted = proposals.adopt(db, actual["proposal_id"], expected_version=1, actor=1)
    assert db.execute("SELECT count(*) FROM patient_absences WHERE absence_id=?",
                      (adopted["absence_id"],)).fetchone()[0] == 1
    # 退院は不在期間の既存の操作（終了）で、候補の側は触らない
    view = proposals.of_patient(db, 1)
    assert len(view["items"]) == 2 and "確定の期間ではありません" in view["note"]


def test_stale_version_refused(db):
    _setup(db)
    made = proposals.propose(db, 1, {"kind": "hospital", "planned_start": "2026-06-10"}, actor=1)
    with pytest.raises(Exception):
        proposals.postpone(db, made["proposal_id"], {"planned_start": "2026-06-11"}, expected_version=9, actor=1)
    with pytest.raises(Exception):
        proposals.propose(db, 1, {"kind": "bogus", "planned_start": "2026-06-10"}, actor=1)
    with pytest.raises(ValueError):
        proposals.withdraw(db, 9999, expected_version=1, actor=1)


def test_adopt_twice_refused(db):
    _setup(db)
    made = proposals.propose(db, 1, {"kind": "overnight", "planned_start": "2026-06-10",
                                     "planned_end": "2026-06-11"}, actor=1)
    proposals.adopt(db, made["proposal_id"], expected_version=1, actor=1)
    with pytest.raises(Exception):
        proposals.adopt(db, made["proposal_id"], expected_version=2, actor=1), "二重の採用はしない"
