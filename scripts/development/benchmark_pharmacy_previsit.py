"""Measure synthetic visit preparation in one process. No HTTP, models, or existing database.

Copy this harness to scripts/development/ in each source archive. Run only through
scripts/run_tests.sh --synthetic-benchmark with --csv-base SHA and --residual-view matching the UI.
The 2026-12-28 comparison used f932e58e3 (absent), c75ecbc7c (offset), and both
7bac1994e and 91a05ec12 (first-five).
'first' means a newly opened connection, without evicting OS caches. Each subsequent read
sequence uses that same connection. Timings include the API and JSON encoding only.
Residual checkpoints are cumulative within a trial. Do not sum them or count them as new trials.
"""
import argparse
from contextlib import closing
import csv
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import platform
import sqlite3
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mcs"), str(ROOT / "tests/homecare")]
import _mcs_path  # noqa: E402,F401
import homecare_testkit as kit  # noqa: E402
import homecare_store  # noqa: E402
import homecare_api  # noqa: E402
import homecare_organizations  # noqa: E402
import homecare_visits  # noqa: E402
import pharmacy_care_plans  # noqa: E402
import pharmacy_records_reports  # noqa: E402
import pharmacy_prescriptions  # noqa: E402
import pharmacy_residuals  # noqa: E402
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


def extend_visit(path, patient):
    """Two recipients for one confirmed visit, and two days on opposite sides of a month boundary."""
    with closing(kit.connect(path)) as db, homecare_store.transaction(db):
        actor = db.execute("SELECT staff_id FROM staff").fetchone()[0]
        for kind, relation in (("medical", "physician"), ("caremanager", "caremanager")):
            org = homecare_organizations.create_tx(db, {"name": "合成 " + kind, "kind": kind}, actor=actor)
            homecare_organizations.link_tx(db, {"patient_id": patient, "organization_id": org["organization_id"],
                                                 "relation": relation, "started_on": "2026-01-01"}, actor=actor)
        for day in BOUNDARY:
            homecare_visits.create_tx(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
                                       "visit_date": day, "kind": "pharmacy.home_visit", "start_time": "10:00"}, actor=actor)


def add_residuals(path, patient, previous, total):
    with closing(kit.connect(path)) as db, homecare_store.transaction(db):
        actor = db.execute("SELECT staff_id FROM staff").fetchone()[0]
        for i in range(previous, total):
            values = {"patient_id": patient, "drug_name": f"合成残薬{i + 1}", "unit": "錠", "quantity": 1}
            pharmacy_residuals.write_tx(db, "residual.save", {"values": values}, actor=actor)


class Probe:
    """One read sequence. Count Python-visible rows, not SQLite pages, and UTF-8 JSON, not HTTP framing."""

    def __init__(self, db):
        self.db = db
        self.selects = self.returned_rows = self.requests = self.json_bytes = self.inference_starts = self.ns = 0
        db.set_trace_callback(self.observe)
        db.row_factory = self.row

    def observe(self, sql):
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            self.selects += 1

    def row(self, cursor, values):
        self.returned_rows += 1
        return sqlite3.Row(cursor, values)

    def start(self, *args, **kwargs):
        self.inference_starts += 1
        raise AssertionError("inference requested by a read")

    suggest = start

    def read(self, route, **params):
        start = time.perf_counter_ns()
        payload = homecare_api.read(self.db, route, params, registry=kit.REGISTRY, inference_runs=self)
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        self.ns += time.perf_counter_ns() - start
        self.requests += 1
        self.json_bytes += len(encoded)
        assert self.inference_starts == 0
        return payload

    def checkpoint(self):
        return dict(selects=self.selects, returned_rows=self.returned_rows, json_bytes=self.json_bytes,
                    requests=self.requests, inference_starts=self.inference_starts, ms=round(self.ns / 1e6, 3))


BOUNDARY = ("2026-12-31", "2027-01-01")
MODES = ("first", "repeat")
TRIALS = 20


def ordinary(probe, patient, route, params):
    payload = probe.read(route, **params)
    request = params.get("part", route.removeprefix("pharmacy/"))
    if route == "pharmacy/previsit-sheet":
        sheet = payload["sheet"]
        assert sheet["patient_id"] == patient
        scope = "full-sheet" if "expected_next" in sheet else "diff-only"
    else:
        scope = "single"
    return {(request, scope): probe.checkpoint()}


def two_recipients(probe, record):
    data = probe.read("pharmacy/visit-report-materials", record_id=record)
    assert data["record"]["record_id"] == record
    assert sorted(row["relation"] for row in data["recipients"]) == ["caremanager", "physician"]
    return {("visit-report-materials", "two-recipients"): probe.checkpoint()}


def boundary(probe, patient):
    for day in BOUNDARY:
        visit, = probe.read("schedule", date=day)["visits"]
        assert visit["visit_date"] == day and visit["patient_id"] == patient
    return {("schedule", "two-days-month-boundary"): probe.checkpoint()}


def residuals(probe, patient, total, view):
    """Cumulative checkpoints. The offset view waits for its final page before showing anything."""
    route = "pharmacy/residuals"
    compact = view == "first-five"
    page = probe.read(route, patient=patient, **({"part": "previsit"} if compact else {"offset": 0}))
    rows = page["items"][:]
    first = count = None
    if compact:
        assert page["patient_id"] == patient and len(rows) == min(total, 5)
        first = probe.checkpoint()
        if page["more"]:
            summary = probe.read(route, patient=patient, part="previsit-count")
            assert summary["patient_id"] == patient and summary["revision"] == page["revision"] and summary["total"] == total
            count = probe.checkpoint()
    while page["more"]:
        assert page["items"] and len(rows) < total
        query = {"part": "previsit", "before": rows[-1]["item_key"]} if compact else {"offset": len(rows)}
        following = probe.read(route, patient=patient, **query)
        if compact:
            assert following["revision"] == page["revision"] and following["patient_id"] == patient
        page = following
        rows.extend(page["items"])
    assert all(row["patient_id"] == patient for row in rows)
    assert len(rows) == len({row["item_key"] for row in rows}) == total
    complete = probe.checkpoint()
    return {("residuals", "initial"): first or complete, ("residuals", "total"): count or complete,
            ("residuals", "all"): complete}


def measure(path, n, read, *args, residual_items=None):
    batches = {}
    for _ in range(TRIALS):
        with closing(homecare_store.connect_readonly(path)) as db:
            for mode in MODES:
                for (route, scope), trial in read(Probe(db), *args).items():
                    batches.setdefault((route, scope, mode), []).append(trial)
    for (route, scope, mode), trials in batches.items():
        assert len(trials) == TRIALS
        times = sorted(t["ms"] for t in trials)
        yield dict(records=n, route=route, scope=scope, mode=mode, residual_items=residual_items,
                   p95_ms=times[math.ceil(.95 * len(times)) - 1], trials=trials)


def run(folder, view):
    for n in (1, 100, 1000):
        path = folder / f"synthetic-{n}.db"
        patient = seed(path, n)
        record = None
        for route, params in routes(path, patient):
            yield from measure(path, n, ordinary, patient, route, params)
            if route == "pharmacy/visit-report-materials":
                record = params["record_id"]
        if not view:
            continue
        assert record is not None
        extend_visit(path, patient)
        yield from measure(path, n, two_recipients, record)
        yield from measure(path, n, boundary, patient)
        previous = 0
        for total in (1, 5, 6, 106):
            if view == "absent":
                for scope in ("initial", "total", "all"):
                    for mode in MODES:
                        yield dict(records=n, route="residuals", scope=scope, mode=mode, residual_items=total, trials=[])
                continue
            add_residuals(path, patient, previous, total)
            previous = total
            yield from measure(path, n, residuals, patient, total, view, residual_items=total)


def output_csv(rows, base, view, device):
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("base", "platform", "python", "sqlite", "prescriptions", "read_request", "connection", "trials",
                     "selects", "rows", "json_bytes_min", "json_bytes_max", "median_ms", "p95_ms", "measured_on_jst",
                     "scope", "residual_items", "residual_view", "outcome", "requests", "inference_starts", "p90_ms", "device"))
    system = (base, platform.system() + "-" + platform.machine(), platform.python_version(), sqlite3.sqlite_version)
    day = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    for row in rows:
        trials = row["trials"]
        prefix = (*system, row["records"], row["route"], row["mode"], len(trials))
        context = (day, row["scope"], row["residual_items"], view if row["route"] == "residuals" else "")
        if not trials:
            writer.writerow((*prefix, *[""] * 6, *context, "not-available", "", "", "", device))
            continue
        times = sorted(t["ms"] for t in trials)
        sizes = [t["json_bytes"] for t in trials]
        fields = ("selects", "returned_rows", "requests", "inference_starts")
        (selects, returned, requests, starts), = {tuple(t[key] for key in fields) for t in trials}
        writer.writerow((*prefix, selects, returned, min(sizes), max(sizes), round(statistics.median(times), 4), row["p95_ms"],
                         *context, "measured", requests, starts, times[math.ceil(.90 * len(times)) - 1], device))


def main():
    def offline(event, args):
        if event.startswith(("socket.", "subprocess.", "_thread.start")) or event == "os.system":
            raise RuntimeError("non-local operation during synthetic measurement")

    sys.addaudithook(offline)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--residual-view", choices=("absent", "offset", "first-five"),
                        help="Also measure extended cases, choosing the archived UI's actual previsit pathway.")
    parser.add_argument("--csv-base", help="Emit a CSV for this archived revision instead of individual JSON trials.")
    parser.add_argument("--device", default="", help="Non-identifying test hardware and OS label for the CSV.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        rows = run(Path(folder), args.residual_view)
        if args.csv_base:
            output_csv(rows, args.csv_base, args.residual_view, args.device)
        else:
            for row in rows:
                print(json.dumps(row))


if __name__ == "__main__":
    main()
