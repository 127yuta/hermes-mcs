"""現地で開く訪問記録と処方差分の対象・権限・既定の全件表示を合成台帳で照合する。"""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import homecare_api
import homecare_store
import homecare_testkit as kit
import pharmacy_records_reports as reports


class OnsiteReads(unittest.TestCase):
    def setUp(self):
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "homecare.db")
        self.addCleanup(self.db.close)
        self.actor, self.pid = kit.staff_and_patient(self.db)
        kit.links.link(self.db, self.pid, 11, actor=self.actor)

    def visit(self, day, *, patient=None, kind="pharmacy.home_visit"):
        return kit.visits.create(self.db, kit.REGISTRY, {
            "patient_id": patient or self.pid, "staff_id": self.actor, "kind": kind,
            "visit_date": day, "status": "done"}, actor=self.actor)["visit_id"]

    def record(self, visit, *, confirm=False):
        with homecare_store.transaction(self.db):
            row = reports.create_tx(self.db, {"patient_id": self.pid, "visit_id": visit,
                                              "patient_specific": "合成の留意点"}, actor=self.actor)
            if confirm:
                reports.confirm_tx(self.db, kit.REGISTRY, row["record_id"],
                                   expected_version=row["version"], actor=self.actor)

    def read(self, route, *, allowed=(11,), **params):
        return homecare_api.read(self.db, "pharmacy/" + route, {k: str(v) for k, v in params.items()},
                                 registry=kit.REGISTRY, allowed=set(allowed) if allowed is not None else None)

    def test_lost_draft_receipt_checks_the_writer_of_that_version_not_the_assignee(self):
        visit = self.visit("2026-01-01")
        other = kit.staff(self.db, self.actor, name="合成 応援", codes=("pharmacy.pharmacist",))["staff_id"]
        params = {"patient_id": self.pid, "visit": visit}

        def saved_by(actor):
            return self.read("visit-records", **params, verify_writer=actor)["saved_by_actor"]

        self.assertFalse(saved_by(self.actor))
        text = {"patient_specific": "合成の留意点"}
        with homecare_store.transaction(self.db):
            row = reports.create_tx(self.db, {"patient_id": self.pid, "visit_id": visit, **text}, actor=other)
        normal = self.read("visit-records", **params)
        self.assertEqual(normal["records"][0]["staff_id"], self.actor)
        self.assertNotIn("saved_by_actor", normal)
        self.assertEqual(self.read("visit-records", **params, verify_writer=other), {**normal, "saved_by_actor": True})
        self.assertFalse(saved_by(self.actor))
        for writer in (self.actor, other):
            with homecare_store.transaction(self.db):
                row = reports.update_tx(self.db, row["record_id"], text, expected_version=row["version"], actor=writer)
            self.assertEqual([saved_by(self.actor), saved_by(other)], [writer == self.actor, writer == other])
        with homecare_store.transaction(self.db):
            reports.confirm_tx(self.db, kit.REGISTRY, row["record_id"], expected_version=row["version"], actor=self.actor)
        self.assertFalse(saved_by(self.actor))
        self.assertFalse(saved_by(other))

    def test_verifying_a_draft_writer_requires_a_single_visit_in_scope_and_the_signed_in_actor(self):
        visit = self.visit("2026-01-01")
        self.record(visit)
        other = kit.staff(self.db, self.actor, name="合成 応援", codes=("pharmacy.pharmacist",))["staff_id"]
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.read("visit-records", patient_id=self.pid, verify_writer=self.actor)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read("visit-records", patient_id=self.pid, visit=visit, verify_writer=self.actor, allowed=())
        with self.assertRaisesRegex(ValueError, "auth_required"):
            homecare_api.read(self.db, "pharmacy/visit-records",
                              {"patient_id": str(self.pid), "visit": str(visit), "verify_writer": str(self.actor)},
                              registry=kit.REGISTRY, allowed={11},
                              actor_context={"staff_id": other, "auth_method": "session", "resident": True})

    def test_only_requested_record_with_full_versions_and_limits(self):
        past = self.visit("2026-01-01")
        current = self.visit("2026-02-01")
        self.record(past, confirm=True)
        self.assertEqual(self.read("visit-records", patient_id=self.pid, visit=current)["records"], [])
        self.record(current)
        full = self.read("visit-records", patient_id=self.pid)
        self.assertEqual([r["visit_id"] for r in full["records"]], [current, past])
        for row in full["records"]:
            self.assertEqual(self.read("visit-records", patient_id=self.pid, visit=row["visit_id"]),
                             {**full, "records": [row]})
        self.db.execute("UPDATE pharmacy_visit_records SET contact_team=CAST(X'FF' AS TEXT) WHERE visit_id=?", (past,))
        self.assertEqual(self.read("visit-records", patient_id=self.pid, visit=current)["records"], full["records"][:1])
        self.assertEqual(self.read("previsit-sheet", patient=self.pid, part="prescription_diff")
                         ["sheet"]["prescription_diff"]["state"], "none")
        for route, params in [("visit-records", {"patient_id": self.pid}),
                              ("visit-records", {"patient_id": self.pid, "visit": past}),
                              ("previsit-sheet", {"patient": self.pid})]:
            with self.assertRaises(sqlite3.OperationalError):
                self.read(route, **params)

    def test_carryover_record_after_change_of_visit_kind(self):
        older = self.visit("2026-01-01")
        self.record(older, confirm=True)
        current = self.visit("2026-02-02")
        self.record(current, confirm=True)
        visit = kit.visits.visit(self.db, current)
        kit.visits.update(self.db, kit.REGISTRY, current, {"kind": "core.other"},
                          expected_version=visit["version"], actor=self.actor)
        sheet = self.read("previsit-sheet", patient=self.pid)["sheet"]
        source, = sheet["carryover"]["evidence"]
        self.assertEqual(source["visit_id"], current)
        full = self.read("visit-records", patient_id=self.pid)
        row = full["records"][0]
        self.assertEqual(row["visit_kind"], "core.other")
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read("visit-records", patient_id=self.pid, visit=current)
        self.db.execute("UPDATE pharmacy_visit_records SET guidance=CAST(X'FF' AS TEXT) WHERE visit_id=?", (older,))
        self.assertEqual(self.read("visit-records", patient_id=self.pid, record_id=source["record_id"]),
                         {**full, "records": [row]})
        with self.assertRaises(sqlite3.OperationalError):
            self.read("previsit-sheet", patient=self.pid)

    def test_record_selector_requires_both_scopes_and_exact_patient(self):
        self.record(self.visit("2026-01-01"), confirm=True)
        row, = self.read("visit-records", patient_id=self.pid)["records"]
        other = kit.patient(self.db, self.actor)["patient_id"]
        kit.links.link(self.db, other, 12, actor=self.actor)
        record = row["record_id"]
        for allowed in (None, (11, 12)):
            self.assertEqual(self.read("visit-records", patient_id=other, record_id=record, allowed=allowed)["records"], [])
        for allowed in ((11,), (12,)):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                self.read("visit-records", patient_id=other, record_id=record, allowed=allowed)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read("visit-records", patient_id=self.pid, record_id=record + 1)
        for params in ({"record_id": ""}, {"record_id": 0}, {"record_id": record, "visit": row["visit_id"]}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.read("visit-records", patient_id=self.pid, **params)

    def test_visit_and_patient_must_both_be_in_scope_and_match(self):
        other = kit.patient(self.db, self.actor)["patient_id"]
        kit.links.link(self.db, other, 12, actor=self.actor)
        wrong = self.visit("2026-01-01", patient=other)
        errand = self.visit("2026-01-02", kind="pharmacy.task.collection")
        for patient, visit in [(self.pid, wrong), (other, wrong), (self.pid, 99999)]:
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                self.read("visit-records", patient_id=patient, visit=visit)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read("previsit-sheet", patient=other, part="prescription_diff")
        for allowed in (None, (11, 12)):
            for visit in (wrong, errand):
                with self.assertRaisesRegex(ValueError, "not_found"):
                    self.read("visit-records", patient_id=self.pid, visit=visit, allowed=allowed)
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.read("visit-records", patient_id=self.pid, visit="")
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.read("previsit-sheet", patient=self.pid, part="unknown")

    def test_diff_includes_same_source_evidence_and_unreadable_state(self):
        def check(state):
            full = self.read("previsit-sheet", patient=self.pid)["sheet"]
            self.assertEqual(full["prescription_diff"]["state"], state)
            self.assertEqual(self.read("previsit-sheet", patient=self.pid, part="prescription_diff"),
                             {"sheet": {"patient_id": self.pid, "prescription_diff": full["prescription_diff"]}})

        check("none")
        for day, days, state in [("2026-01-01", 7, "first"), ("2026-01-08", 14, "ok")]:
            row = kit.prescriptions.create(self.db, {"patient_id": self.pid, "issued_on": day, "institution": "合成医院",
                                                     "prescription_kind": "regular", "lines": [kit.rx_line(days=days)]},
                                           actor=self.actor)
            check(state)
        self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?",
                        (row["prescription_id"],))
        check("unreadable_direction")
