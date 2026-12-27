"""Measure the synthetic ledger part of visit preparation. No HTTP, models, or existing database."""
from contextlib import closing
from datetime import date, timedelta
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mcs"), str(ROOT / "tests/homecare")]
import _mcs_path  # noqa: E402,F401
import homecare_testkit as kit  # noqa: E402
import homecare_store  # noqa: E402
import homecare_api  # noqa: E402
import homecare_visits  # noqa: E402
import pharmacy_care_plans  # noqa: E402
import pharmacy_records_reports  # noqa: E402
import pharmacy_prescriptions  # noqa: E402
from rx_testkit import line  # noqa: E402


def seed(path, n):
    with closing(kit.connect(path)) as db, homecare_store.transaction(db):
        actor, patient = kit.staff_and_patient(db)
        for i in range(n):
            amount = str(1 + i % 2)
            pharmacy_prescriptions.create_tx(db, {
                "patient_id": patient, "issued_on": (date(2023, 1, 1) + timedelta(days=i)).isoformat(),
                "institution": "合成医療機関", "prescription_kind": "regular",
                "lines": [line("合成薬A", amount=amount, single=amount, per_day=1, days=14)]}, actor=actor)
        return patient


def add_visit(path, patient):
    """One completed visit and a draft plan, before any recipient is assigned."""
    with closing(kit.connect(path)) as db, homecare_store.transaction(db):
        actor = db.execute("SELECT staff_id FROM staff").fetchone()[0]
        visit = homecare_visits.create_tx(db, kit.REGISTRY, {
            "patient_id": patient, "staff_id": actor, "visit_date": "2026-12-10",
            "kind": "pharmacy.home_visit", "start_time": "10:00", "status": "done"}, actor=actor)
        draft = pharmacy_records_reports.create_tx(db, {
            "patient_id": patient, "visit_id": visit["visit_id"], "patient_specific": "合成の留意点",
            "guidance": "合成の指導", "adherence": "合成の服用", "storage": "合成の保管",
            "leftover": "合成薬A 3錠", "points": "合成の確認"}, actor=actor)
        pharmacy_records_reports.confirm_tx(db, kit.REGISTRY, draft["record_id"],
                                            expected_version=draft["version"], actor=actor)
        pharmacy_care_plans.create_tx(db, {"patient_id": patient, "policy": "合成の方針"}, actor=actor)
        return draft["record_id"]


def routes(path, patient):
    # Complete the original three measurements before adding materials for the four other screens.
    yield "pharmacy/previsit-sheet", {"patient": patient}
    yield "pharmacy/previsit-sheet", {"patient": patient, "part": "prescription_diff"}
    yield "pharmacy/expected-next", {"patient_id": patient}
    record = add_visit(path, patient)
    yield "patient", {"patient": patient}
    yield "schedule", {"date": "2026-12-10"}
    yield "pharmacy/care-plans", {"patient_id": patient}
    yield "pharmacy/visit-report-materials", {"record_id": record}


def sample(db, patient, route, params):
    counts = {"selects": 0, "returned_rows": 0}

    def observe(sql):
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            counts["selects"] += 1

    def row(cursor, values):
        counts["returned_rows"] += 1
        return sqlite3.Row(cursor, values)

    db.set_trace_callback(observe)
    db.row_factory = row
    start = time.perf_counter_ns()
    payload = homecare_api.read(db, route, params, registry=kit.REGISTRY)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    elapsed = (time.perf_counter_ns() - start) / 1e6
    if route == "pharmacy/previsit-sheet":
        assert payload["sheet"]["patient_id"] == patient
    return dict(counts, json_bytes=len(encoded), ms=round(elapsed, 3))


def main():
    with tempfile.TemporaryDirectory() as folder:
        for n in (1, 100, 1000):
            path = Path(folder) / f"synthetic-{n}.db"
            patient = seed(path, n)
            for route, params in routes(path, patient):
                trials = {"first": [], "repeat": []}
                for _ in range(20):
                    with closing(homecare_store.connect_readonly(path)) as db:
                        for values in trials.values():
                            values.append(sample(db, patient, route, params))
                for mode, values in trials.items():
                    times = sorted(v["ms"] for v in values)
                    print(json.dumps(dict(records=n, route=params.get("part", route.removeprefix("pharmacy/")), mode=mode,
                                          p95_ms=times[math.ceil(.95 * len(times)) - 1], trials=values)))


if __name__ == "__main__":
    main()
