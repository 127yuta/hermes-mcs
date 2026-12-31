"""Initial pages for a patient tab must match an individual read without becoming a generic batch API."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from urllib.parse import quote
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
import local_chat_search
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
        self.assertEqual(len(pages), 22)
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

    def test_work_and_rest_partition_the_normal_register_without_changing_patient_data(self):
        params = {"patient": "1", "actor": str(self.actor), "profile": "1", "register": "1"}
        pharmacy_prescriptions.create(self.db, {"patient_id": 1, "issued_on": "2026-10-02",
                                               "lines": [line("合成確認用", days=14)]}, actor=self.actor)
        full = self.read("patient", params)
        work = self.read("patient", {**params, "register_focus": "work"})
        rest = self.read("patient", {**params, "register_focus": "rest"})
        self.assertEqual(work.pop("register_focus"), "work")
        first = work.pop("register")
        later = rest.pop("register")
        self.assertEqual(set(first), {"pharmacy/prescriptions", "pharmacy/sources",
                                      "pharmacy/reports"})
        self.assertEqual(len(later), 19)
        self.assertTrue(first.keys().isdisjoint(later))
        self.assertEqual(full.pop("register"), {**first, **later})
        self.assertEqual(full, work)
        self.assertEqual(full, rest)

    def test_selected_register_entry_uses_only_its_work_and_its_own_actor(self):
        params = {"patient": "1", "actor": str(self.actor), "register": "1"}
        rx = "pharmacy/prescriptions"
        report = "pharmacy/reports"
        legacy = self.read("patient", params)
        self.assertEqual(self.read("patient", {**params, "register_entry": "favorites"}), legacy)
        for resident in (False, True):
            def read(entry, phase=None):
                request = {**params, "register_entry": entry}
                if phase:
                    request["register_focus"] = phase
                return homecare_api.read(self.db, "patient", request, registry=self.registry, mcs_patients=list,
                                         actor_context={"auth_method": "session", "staff_id": self.actor} if resident else None)

            all_pages = read("all")["register"]
            self.assertEqual(set(all_pages), set(legacy["register"]) - {report})
            self.assertEqual(all_pages[rx]["params"].get("actor"), None if resident else str(self.actor))
            self.assertEqual(all_pages["visits"]["params"]["actor"], str(self.actor))
            for entry, first in (("prescriptions", {rx, "pharmacy/sources"}), ("records", set()), ("reports", {report})):
                work = read(entry, "work")
                self.assertEqual((work["register_focus"], work["register_entry"]), ("work", entry))
                pages = work["register"]
                self.assertEqual(set(pages), first)
                rest = read(entry, "rest")["register"]
                self.assertFalse(first & rest.keys())
                self.assertEqual({**pages, **rest}, {**all_pages, **({report: legacy["register"][report]} if report in first else {})})
                self.assertNotIn("pharmacy/visit-records", pages)
        # Unknown combinations and older providers keep the established work/rest protocol.
        for phase in ("work", "rest"):
            expected = self.read("patient", {**params, "register_focus": phase})
            for key in ("all", "pharmacy/sources", "documents"):
                self.assertEqual(expected, self.read("patient", {**params, "register_entry": key, "register_focus": phase}))
            with patch.object(pharmacy_api, "REGISTER_ENTRIES", None, create=True):
                other = self.read("patient", {**params, "register_entry": "records", "register_focus": phase})
                self.assertEqual(other, expected)

    def test_hidden_register_entries_do_not_run_their_queries(self):
        request = {"patient": "1", "register": "1", "register_focus": "work"}
        with patch.object(pharmacy_api.sources, "candidates", return_value=[]) as candidates, \
                patch.object(pharmacy_api.records_reports, "reports_of_patient", return_value=[]) as reports:
            for name in ("records", "reports", "prescriptions"):
                self.read("patient", {**request, "register_entry": name})
                self.assertEqual(candidates.call_count, int(name == "prescriptions"))
                self.assertEqual(reports.call_count, int(name == "reports"))
                reports.reset_mock()
                candidates.reset_mock()

    def test_register_focus_requires_register_permission_and_provider_support(self):
        params = {"patient": "1", "register": "1"}
        full = self.read("patient", params)
        self.assertEqual(full, self.read("patient", {**params, "register_focus": "unknown"}))
        restricted = self.read("patient", params, allowed={22})
        self.assertTrue(restricted["clinical_restricted"])
        for focus in ("work", "rest"):
            self.assertEqual(restricted, self.read("patient", {**params, "register_focus": focus}, allowed={22}))
            for query in ({"patient": "1"}, {"patient": "1", "visits": "1"}):
                self.assertEqual(self.read("patient", query), self.read("patient", {**query, "register_focus": focus}))
        legacy = homecare_modules.Module("legacy", "合成", api=SimpleNamespace(
            register_sections=lambda db, ctx, pid: {"example": {"params": {}, "data": {"id": pid}}}))
        for modules in ([], [legacy], [self.registry.module("pharmacy"), legacy]):
            self.registry = homecare_modules.Registry(modules)
            normal = self.read("patient", params)
            for focus in ("work", "rest"):
                self.assertEqual(normal, self.read("patient", {**params, "register_focus": focus}))

    def test_register_providers_accept_the_arguments_they_advertise(self):
        def register(hook, **options):
            module = homecare_modules.Module("example", "合成", api=SimpleNamespace(register_sections=hook, **options))
            return homecare_modules.Registry([module])

        def split(db, ctx, patient, *, focus=None):
            return {}

        flags = {"REGISTER_WORK_SECTIONS": {"work"}, "REGISTER_ENTRIES": {"all": (), "records": ()}}
        register(split, REGISTER_WORK_SECTIONS={"work"})
        register(pharmacy_api.register_sections, **flags)
        with self.assertRaisesRegex(ValueError, "invalid register_sections"):
            register(split, **flags)
        with self.assertRaisesRegex(ValueError, "invalid register_sections"):
            register(lambda db, ctx, patient, *, focus=None, entry=None: {}, **flags)

    def test_register_focus_only_runs_requested_pages_and_omits_failed_pages(self):
        params = {"patient": "1", "register": "1"}
        calls = []

        def failed(name):
            def read(*args):
                calls.append(name)
                raise sqlite3.OperationalError("synthetic")
            return homecare_registry.read(read, subject="patient")

        with patch.dict(pharmacy_api.READS, {key: failed(key) for key in ("reports", "care-plans", "visit-records")}):
            work = self.read("patient", {**params, "register_focus": "work"})
            self.assertEqual(calls, ["reports"])
            self.assertEqual(work["register_focus"], "work")
            self.assertNotIn("pharmacy/reports", work["register"])
            self.assertNotIn("pharmacy/visit-records", work["register"])
            rest = self.read("patient", {**params, "register_focus": "rest"})
            self.assertEqual(calls, ["reports", "care-plans"])
            self.assertNotIn("pharmacy/care-plans", rest["register"])
            self.assertIn("visits", rest["register"])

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

    def _professional(self, project=22, *, decision=None):
        if decision is None:
            decision = homecare_links.history_heads(self.db, patient_id=1)[1]
        self.db.execute(
            "INSERT INTO patient_professionals(patient_id,project_id,sender_id,sender_type,name,profession,"
            "organization,linked_by,linked_at,patient_link_id) "
            "VALUES(1,?,?,'staff','合成 他職種','看護師','合成 訪問室',?,9999999999,?)",
            (project, project + 50, self.actor, decision))

    def _search_contacts(self, rooms, *, allowed=None, projects=None, patients=None, reads=1):
        server = SimpleNamespace(tailnet_host=None, homecare=self.path, homecare_registry=self.registry,
                                 allowed=allowed, snapshot="synthetic")
        with patch.object(local_chat_homecare, "mcs_patients", return_value=rooms) as load:
            answer = local_chat_search.grouped(server, "group=contacts", [quote("訪問室")],
                                               user=None, projects=projects, patients=patients)
        self.assertEqual(load.call_count, reads)
        self.assertEqual(answer["missing"], [])
        self.assertEqual(len(answer["groups"]), 1)
        self.assertEqual(answer["groups"][0]["count"], len(answer["items"]))
        return answer

    def test_contact_sources_still_respect_scope_and_are_logged_after_unlinking(self):
        homecare_links.link(self.db, 1, 22, actor=self.actor)
        self._professional()
        params = {"patient": "1", "register": "1"}
        rooms = [{"project_id": 22, "karte_id": 2, "project_type": "medical", "is_archived": 0,
                  "patient_name": "合成 同名"}]
        initial = homecare_api.read(self.db, "patient", params, registry=self.registry, mcs_patients=lambda: rooms)
        self.assertIn("合成 他職種", repr(initial))
        self.assertEqual(local_chat_homecare.mcs_subject("GET", "patient", "patient=1", None, initial), (22, [22]))
        self.assertEqual([r["title"] for r in self._search_contacts(rooms)["items"]], ["合成 他職種"])
        for wrong in ({"is_archived": 1}, {"fetch_state": "forbidden"}, {"project_type": "group"}):
            self.assertEqual(self._search_contacts([{**rooms[0], **wrong}])["items"], [])
        self.assertEqual(self._search_contacts([])["groups"][0]["problem"], "incomplete")
        homecare_links.unlink(self.db, 1, 22, actor=self.actor)
        for scope in ({11}, {22}):
            answer = self.read("patient", params, allowed=scope)
            self.assertTrue(answer["clinical_restricted"])
            self.assertNotIn("register", answer)
            self.assertNotIn("合成 他職種", repr(answer))
            self.assertIsNone(local_chat_homecare.mcs_subject("GET", "patient", "patient=1", None, answer))

        # A visible history still needs an audit entry even though it confers no contact access.
        answer = self.read("patient", params)
        self.assertNotIn("合成 他職種", repr(answer))
        self.assertEqual(local_chat_homecare.mcs_subject("GET", "patient", "patient=1", None, answer), (22, [22]))
        self.assertEqual(self._search_contacts(rooms, reads=0)["items"], [])
        for project in (11, 22):
            homecare_links.link(self.db, 1, project, actor=self.actor)
            for scope in ({11}, {11, 22}):
                answer = homecare_api.read(self.db, "patient", params, registry=self.registry,
                                           allowed=scope, mcs_patients=lambda: rooms)
                self.assertNotIn("合成 他職種", repr(answer))
                self.assertEqual(local_chat_homecare.mcs_subject("GET", "patient", "patient=1", None, answer),
                                 (22, [22]) if 22 in scope else None)
                self.assertEqual(self._search_contacts(rooms, allowed=scope, projects=scope, reads=0)["items"], [])
            homecare_links.unlink(self.db, 1, project, actor=self.actor)

    def test_contact_search_checks_the_original_room_of_an_automatic_pair(self):
        rooms = []
        for project, kind, patient in ((11, "medical", 1), (22, "patient", None)):
            self.db.execute("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,"
                            "registered_patient_id,created_at) VALUES(?,2,?,?,1)", (project, kind, patient))
            rooms.append(dict(project_id=project, karte_id=2, project_type=kind, is_archived=0))
        self._professional()
        self._professional(11, decision=0)
        self._professional(33)
        rooms.append(dict(project_id=33, karte_id=3, project_type="medical", is_archived=0))
        self.assertEqual([r["project_id"] for r in self._search_contacts(rooms)["items"]], [22])
        for allowed, projects, patients in (({11}, None, None), (None, {11}, {1}), (None, {22}, {2})):
            self.assertEqual(self._search_contacts(rooms, allowed=allowed, projects=projects,
                                                   patients=patients, reads=0)["items"], [])
        self.assertEqual(self._search_contacts([rooms[0]])["items"], [])
        self.assertEqual(self._search_contacts([*rooms, {**rooms[1], "project_id": 44}])["items"], [])
        self.db.execute("UPDATE patient_professionals SET ended_by=?,ended_at=1", (self.actor,))
        self.assertEqual(self._search_contacts(rooms, reads=0)["items"], [])

    def test_contact_search_never_infers_an_older_ledgers_missing_link_from_time(self):
        homecare_links.link(self.db, 1, 22, actor=self.actor)
        self._professional()
        # The pre-0067 shape cannot establish the registration's decision.
        self.db.execute("DROP INDEX patient_professional_active")
        self.db.execute("ALTER TABLE patient_professionals DROP COLUMN patient_link_id")
        result = self._search_contacts([], reads=0)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["groups"][0]["problem"], "incomplete")

    def test_contact_search_uses_same_publication_for_mixed_results(self):
        homecare_links.link(self.db, 1, 22, actor=self.actor)
        self._professional()
        server = SimpleNamespace(tailnet_host=None, homecare=self.path, homecare_registry=self.registry,
                                 allowed={22}, snapshot="synthetic")
        rooms = [{"project_id": 22, "karte_id": 2, "project_type": "medical", "is_archived": 0}]
        with patch.object(local_chat_search, "View") as view, patch.object(
                local_chat_search.care_search_view.SnapshotSearch, "run", return_value={}), patch.object(
                local_chat_search.local_chat_view, "patient_names", return_value=rooms) as names, patch.object(
                local_chat_homecare, "mcs_patients") as reopen:
            answer = local_chat_search.grouped(server, "group=all", [quote("訪問室")],
                                               user=None, projects={22}, patients=None)
            names.assert_called_once_with(view.return_value, {22})
            reopen.assert_not_called()
        self.assertEqual([r["title"] for r in answer["items"] if r["source"] == "contacts"], ["合成 他職種"])
