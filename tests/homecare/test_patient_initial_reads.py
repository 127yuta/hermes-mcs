"""Initial pages for a patient tab must match an individual read without becoming a generic batch API."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import homecare_api
import homecare_catalog
import homecare_conditions
import homecare_links
import homecare_modules
import homecare_records
import homecare_registry
import homecare_store
import homecare_team
import homecare_visits
import local_chat_homecare
import pharmacy_api
import pharmacy_coverages
import pharmacy_prescriptions
from rx_testkit import line


class PatientInitialReadsTest(unittest.TestCase):
    def setUp(self):
        self.registry = homecare_catalog.registry(["pharmacy"])
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "care.db"
        self.db = self.enterContext(closing(homecare_store.connect(self.path, self.registry.modules)))
        self.actor = homecare_records.create(self.db, "staff", {"name": "合成 職員"}, actor=None,
                                             registry=self.registry)["staff_id"]
        self.patients = [homecare_records.create(self.db, "patient", {"name": "合成 同名", "phone": "000"},
                                                 actor=self.actor, registry=self.registry)["patient_id"] for _ in range(2)]
        for patient in self.patients:
            homecare_visits.create(self.db, self.registry, {"patient_id": patient, "kind": "pharmacy.home_visit",
                                   "visit_date": "2026-12-17", "note": f"合成 訪問{patient}"}, actor=self.actor)

    def read(self, route, params, *, allowed=None):
        return homecare_api.read(self.db, route, params, registry=self.registry, mcs_patients=list, allowed=allowed)

    def test_prepared_pages_match_individual_reads_for_one_patient_in_one_transaction(self):
        patient, other = self.patients
        params = {"patient": str(patient)}
        single = self.read("patient", params)
        self.assertNotIn("register", single)
        self.db.execute("PRAGMA query_only=1")
        transactions = []
        self.db.set_trace_callback(lambda sql: transactions.append(sql) if sql in ("BEGIN", "ROLLBACK") else None)
        result = self.read("patient", {**params, "register": "1", "routes": "file", "patient_id": str(other)})
        self.db.set_trace_callback(None)
        self.assertEqual(transactions, ["BEGIN", "ROLLBACK"])
        pages = result.pop("register")
        self.assertEqual(single, result)
        self.assertEqual(len(pages), 23)
        self.assertNotIn("file", pages)
        for name, page in pages.items():
            with self.subTest(name=name):
                if name not in {"organizations", "pharmacy/sources"}:
                    self.assertEqual(page["params"].get("patient", page["params"].get("patient_id")), str(patient))
                self.assertEqual(page["data"], self.read(name, page["params"]))
        self.assertIn(f"合成 訪問{patient}", json.dumps(pages, ensure_ascii=False))
        self.assertNotIn(f"合成 訪問{other}", json.dumps(pages, ensure_ascii=False))
        self.registry = homecare_modules.Registry([])
        core = self.read("patient", {**params, "register": "1"})["register"]
        self.assertEqual(set(core), {key for key in pages if "/" not in key})

    def test_plan_readiness_uses_current_registration_without_sending_prescription_details_twice(self):
        patient, other = self.patients
        route = "pharmacy/care-plan-materials"
        params = {"patient": str(patient)}

        def check():
            full = self.read(route, params)["materials"]
            expected = {key: bool(full[key]) for key in ("conditions", "prescriptions", "coverage", "pharmacists")}
            with patch.object(pharmacy_prescriptions, "effective_for_patient",
                              side_effect=AssertionError("summary must not request line details")):
                summary = self.read(route, {**params, "summary": "1"})
            self.assertEqual(summary, {"available": expected})
            return full

        def create(pid):
            return pharmacy_prescriptions.create(self.db, {"patient_id": pid, "issued_on": "2026-10-02",
                                                 "lines": [line("合成確認用", days=14)]}, actor=self.actor)

        create(other)
        self.assertFalse(check()["prescriptions"])
        rx = create(patient)
        self.assertEqual(check()["prescriptions"][0]["lines"][0]["drug_name"], "合成確認用")
        initial = self.read("patient", {**params, "register": "1"})["register"][route]
        self.assertEqual(initial["params"], {**params, "summary": "1"})
        self.assertTrue(initial["data"]["available"]["prescriptions"])
        self.assertNotIn("合成確認用", json.dumps(initial, ensure_ascii=False))
        pharmacy_prescriptions.void(self.db, rx["prescription_id"], "duplicate", "",
                                    expected_version=rx["version"], actor=self.actor)
        self.assertFalse(check()["prescriptions"])
        staff = homecare_records.create(self.db, "staff", {"name": "合成 薬剤師",
                                         "qualifications": ["pharmacy.pharmacist"]},
                                        actor=self.actor, registry=self.registry)
        homecare_team.assign(self.db, self.registry, patient, staff["staff_id"], "pharmacy.primary_pharmacist",
                             expected_assignments=[], actor=self.actor)
        homecare_conditions.create_condition(self.db, patient, {"name": "合成病名", "source": "other"}, actor=self.actor)
        pharmacy_coverages.create(self.db, {"patient_id": patient, "kind": "care", "care_level": "要介護1",
                                  "started_on": "2026-10-01", "ended_on": "2026-12-01", "confirmed_on": "2026-09-30",
                                  "confirmed_method": "card", "cert_valid_until": "2027-09-30"}, actor=self.actor)
        with patch.object(homecare_visits, "site_today", return_value="2026-12-01"):
            full = check()
            self.assertTrue(full["conditions"] and full["coverage"] and full["pharmacists"])
        with patch.object(homecare_visits, "site_today", return_value="2026-12-02"):
            self.assertIsNone(check()["coverage"])

    def test_visits_tab_only_prepares_the_selected_patients_visits(self):
        patient, other = self.patients
        params = {"patient": str(patient)}
        single = self.read("patient", params)
        result = self.read("patient", {**params, "visits": "1", "patient_id": str(other)})
        pages = result.pop("register")
        self.assertEqual(single, result)
        self.assertEqual(pages, {"visits": {"params": params, "data": self.read("visits", params)}})
        self.assertNotIn(f"合成 訪問{other}", json.dumps(pages, ensure_ascii=False))

    def test_directory_limits_personal_data_without_changing_matches_or_pagination(self):
        for patient in range(33):
            homecare_records.create(self.db, "patient", {"name": f"合成 追加{patient}", "phone": "000"},
                                    actor=self.actor, registry=self.registry)
        for query, total in (("合成", 35), ("同名", 2), ("不存在", 0)):
            full = self.read("patients", {"q": query})["items"]
            short = self.read("patients", {"q": query, "directory": "1"})["items"]
            self.assertEqual(total, len(short))
            if full:
                self.assertIn("phone", full[0])
            keys = {"patient_id", "name", "kana", "status", "version", "next_visit", "project_id"}
            self.assertEqual(short, [{name: row[name] for name in keys} for row in full])
        self.assertEqual(len(self.read("patients", {"choices": "1"})["items"]), 30)

    def test_id_fragments_only_apply_to_directory_rows(self):
        for _ in range(10):
            homecare_records.create(self.db, "patient", {"name": "合成 同名", "phone": "000"},
                                    actor=self.actor, registry=self.registry)
        exact = {"directory": "1", "q": "同名 １"}
        self.assertEqual([p["patient_id"] for p in self.read("patients", exact)["items"]], [1])
        partial = self.read("patients", {**exact, "partial_id": "1"})["items"]
        self.assertEqual([p["patient_id"] for p in partial], [1, 10, 11, 12])
        self.assertNotIn("phone", partial[0])
        for options in ({}, {"choices": "1"}, {"choices": "1", "directory": "1", "id": "1"}):
            with self.assertRaisesRegex(ValueError, "bad_arguments"):
                self.read("patients", {"q": "1", "partial_id": "1", **options})

    def test_optional_failure_does_not_hide_the_patient_or_turn_into_an_empty_page(self):
        params = {"patient": "1", "register": "1"}

        def failed(*args):
            raise sqlite3.OperationalError("synthetic")

        with patch.dict(pharmacy_api.READS, {"care-plans": homecare_registry.read(failed, subject="patient")}):
            data = self.read("patient", params)
        self.assertNotIn("pharmacy/care-plans", data["register"])
        self.assertIn("pharmacy/coverages", data["register"])
        self.assertIn("visits", data["register"])
        self.assertIn("pharmacy/care-plans", self.read("patient", params)["register"])
        with patch.dict(pharmacy_api.READS, {"care-plans": homecare_registry.read(failed, actor="required", subject="patient")}):
            with self.assertRaisesRegex(RuntimeError, "invalid_initial_read"):
                self.read("patient", params)

    def test_contact_sources_still_respect_scope_and_are_logged_after_unlinking(self):
        homecare_links.link(self.db, 1, 22, actor=self.actor)
        self.db.execute(
            "INSERT INTO patient_professionals(patient_id,project_id,sender_id,sender_type,name,profession,"
            "organization,linked_by,linked_at) VALUES(1,22,50,'staff','合成 他職種','看護師','合成 訪問室',?,1)",
            (self.actor,))
        params = {"patient": "1", "register": "1"}
        homecare_links.unlink(self.db, 1, 22, actor=self.actor)
        for scope in ({11}, {22}):
            answer = self.read("patient", params, allowed=scope)
            self.assertTrue(answer["clinical_restricted"])
            self.assertNotIn("register", answer)
            self.assertNotIn("合成 他職種", repr(answer))
            self.assertIsNone(local_chat_homecare.mcs_subject("GET", "patient", "patient=1", None, answer))

        answer = self.read("patient", params)
        self.assertIn("合成 他職種", repr(answer))
        self.assertEqual(local_chat_homecare.mcs_subject("GET", "patient", "patient=1", None, answer), (22, [22]))

        # A different active room restores patient access. The old contact still
        # requires its own source in scope, even when no MCS history is visible.
        homecare_links.link(self.db, 1, 11, actor=self.actor)
        for scope, subject in (({11}, None), ({11, 22}, (22, [22]))):
            answer = self.read("patient", params, allowed=scope)
            self.assertEqual(local_chat_homecare.mcs_subject("GET", "patient", "patient=1", None, answer), subject)
            self.assertEqual("合成 他職種" in repr(answer), subject is not None)
