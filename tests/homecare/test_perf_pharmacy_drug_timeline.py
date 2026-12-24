"""薬の年表の性能: 2年・処方104件・各20薬でも、問い合わせ数は増えず時間は線形まで — 完全合成（#1425）。

処方を倍にしたときの問い合わせ数と時間の増え方を検査する。pull-request CI では perf marker で外れる。"""
import datetime
import json
import time

import pytest

import homecare_catalog
import homecare_records
import homecare_store
import pharmacy_drug_timeline as timeline
import pharmacy_prescriptions as prescriptions
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])
DRUGS = 20


def _world(tmp_path, count):
    db = homecare_store.connect(tmp_path / f"homecare-{count}.db", REGISTRY.modules)
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor,
                                  registry=REGISTRY)["patient_id"]
    first = datetime.date(2025, 1, 6)
    step = 730 // count
    for number in range(count):
        day = (first + datetime.timedelta(days=step * number)).isoformat()
        lines = [line(f"合成薬{drug:02d}錠", drug + 1, amount=str(1 + number % 2), days=step, started_on=day,
                      drug_code=f"6900001{drug:02d}") for drug in range(DRUGS)]
        prescriptions.create(db, {"patient_id": pid, "issued_on": day, "institution": "合成医院", "lines": lines},
                             actor=actor)
    return db, pid


def _measure(db, pid, count):
    statements = []
    db.set_trace_callback(statements.append)
    started = time.perf_counter()
    try:
        result = timeline.timeline(db, pid, start="2025-01-01", end="2026-12-31", today="2026-12-24")
    finally:
        db.set_trace_callback(None)
    stats = {"prescriptions": count, "ms": round((time.perf_counter() - started) * 1000, 1),
             "queries": len(statements), "rows": len(result["rows"])}
    print("pharmacy_drug_timeline " + json.dumps(stats, sort_keys=True))
    return stats, result


@pytest.mark.perf
def test_two_years_of_twenty_drugs_stay_usable(tmp_path):
    small_db, small_pid = _world(tmp_path, 52)
    large_db, large_pid = _world(tmp_path, 104)
    try:
        small, _ = _measure(small_db, small_pid, 52)
        large, result = _measure(large_db, large_pid, 104)
    finally:
        small_db.close()
        large_db.close()
    assert large["rows"] == DRUGS and all(len(row["items"]) == 104 for row in result["rows"])
    # Every other course doubles the dose: each one after the first is marked, none is silently skipped.
    assert all(sum(1 for item in row["items"] if item["changes"]) == 103 for row in result["rows"])
    assert large["queries"] == small["queries"]
    assert large["ms"] <= small["ms"] * 2.5 + 200
    assert large["ms"] < 10000
