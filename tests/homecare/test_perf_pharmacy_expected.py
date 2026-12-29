"""見込み日のまとめ計算の性能: 患者300人で一覧の読取りが実用に足るか — 完全合成（#624）。

患者数を倍にしたときの処理時間の増え方と、300人の期限超過一覧を読む時間の上限を検査する。
pull-request CI では perf marker で外れる。計測の記録先は #624。"""
import json
import time

import pytest

import homecare_catalog
import homecare_records
import homecare_store
import pharmacy_holiday_prep as prep
import pharmacy_prescriptions as prescriptions
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _world(tmp_path, patients):
    db = homecare_store.connect(tmp_path / f"homecare-{patients}.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    with homecare_store.transaction(db):
        for number in range(patients):
            pid = homecare_records.create(db, "patient", {"name": f"合成 患者{number:03d}", "phone": "0"},
                                          actor=actor, registry=REGISTRY)["patient_id"]
            for month in (1, 2, 3):
                issued = f"2026-0{month}-01"
                prescriptions.create(db, {"patient_id": pid, "issued_on": issued, "institution": "合成医院",
                                          "lines": [line("合成薬A", days=28, started_on=issued),
                                                    line("合成薬B", 2, days=14, started_on=issued),
                                                    line("合成頓服", 3, form="2", times=60, started_on=issued)]},
                                     actor=actor)
    return db


def _measure(patients, db):
    started = time.perf_counter()
    result = prep.overdue(db, "2026-04-01")
    overdue_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    due = prep.due_during(db, "2026-03-20", "2026-04-15")
    due_ms = (time.perf_counter() - started) * 1000
    stats = {"patients": patients, "overdue_ms": round(overdue_ms, 1), "due_during_ms": round(due_ms, 1),
             "overdue_rows": len(result["patients"]), "due_rows": len(due["patients"])}
    print("pharmacy_expected " + json.dumps(stats, sort_keys=True))
    return stats, result, due


@pytest.mark.perf
def test_expected_lists_stay_usable_at_three_hundred_patients(tmp_path):
    small_db = _world(tmp_path, 150)
    large_db = _world(tmp_path, 300)
    try:
        small, small_overdue, _small_due = _measure(150, small_db)
        large, large_overdue, large_due = _measure(300, large_db)
    finally:
        small_db.close()
        large_db.close()
    # 正しさ: 全員が計算でき、行は出典つき。計算できない患者を混ぜていない。
    assert len(large_overdue["patients"]) == 300 and not large_overdue["uncomputable"]
    assert all(row["basis"] and row["basis"]["derivation"] == "started_days" for row in large_overdue["patients"])
    # 見込みは3月1日開始の28日分が3月28日に終わる翌3月29日。臨時・頓服は入らない。
    assert {row["expected"] for row in large_overdue["patients"]} == {"2026-03-29"}
    assert all(row["basis"]["days"] == 28 for row in large_due["patients"])
    # 件数が倍になっても1患者あたりのコストは跳ねない（線形まで）。
    assert large["overdue_ms"] <= small["overdue_ms"] * 2.5 + 200
    assert large["due_during_ms"] <= small["due_during_ms"] * 2.5 + 200
    # 実測の記録用に広い上限だけ置く（オフィスの操作待ちとして許容できない時間はこれよりずっと小さい）。
    assert large["overdue_ms"] < 5000
