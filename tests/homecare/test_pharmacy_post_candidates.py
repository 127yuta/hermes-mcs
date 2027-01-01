"""MCS の投稿からの候補（#652）— 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import pharmacy_post_candidates as candidates

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    db.execute("INSERT INTO staff(staff_id, name, created_at, updated_at) VALUES(1, '職員', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者', '000', 0, 0)")
    db.commit()


def test_observe_kinds_and_negation():
    posts = [
        {"post_id": "p1", "patient_id": 1, "text": "臨時の薬が出ました", "date": "2026-06-01"},
        {"post_id": "p2", "patient_id": 1, "text": "残薬がたくさん残っています", "date": "2026-06-01"},
        {"post_id": "p3", "patient_id": 1, "text": "残薬はなしです", "date": "2026-06-01"},
        {"post_id": "p4", "patient_id": 1, "text": "来週は午前が希望です", "date": "2026-06-01"},
    ]
    found = candidates.observe(posts)
    kinds = [item["kind"] for item in found]
    assert "extra_prescription" in kinds and "residual_report" in kinds and "visit_time_request" in kinds
    assert sum(1 for item in found if item["post_id"] == "p3") == 0, "否定は候補にしない"
    assert sum(1 for item in found if item["post_id"] == "p1") == 1, "1つの投稿から1つまで"


def test_record_dedup_and_decide(db):
    _setup(db)
    posts = [{"post_id": "p1", "patient_id": 1, "text": "臨時の薬が出ました", "date": "2026-06-01"}]
    first = candidates.record(db, candidates.observe(posts), actor=1)
    assert first["recorded"] == 1
    again = candidates.record(db, candidates.observe(posts), actor=1)
    assert again["recorded"] == 0, "同じ投稿・種類は二重に置かない"
    cid = first["candidate_ids"][0]
    out = candidates.decide(db, cid, "adopted", actor=1)
    assert "台帳の変更ではありません" in out["note"], "採用は変更ではないと明記"
    with pytest.raises(Exception):
        candidates.decide(db, cid, "dismissed", actor=1), "決めた候補は動かせない"


def test_unknown_subject_stays_for_human(db):
    _setup(db)
    posts = [{"post_id": "p9", "patient_id": None, "text": "残薬が残っています", "date": "2026-06-01"}]
    candidates.record(db, candidates.observe(posts), actor=1)
    found = candidates.open_items(db)
    assert found["unknown_subject"] == 1 and "人が患者を確かめてください" in found["note"]
    assert "変更ではありません" in found["note"]
