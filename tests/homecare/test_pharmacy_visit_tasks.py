"""訪問の用件、事務の集金、介護保険の保留と証の履歴を完全合成の一時台帳で検査する。"""
from dataclasses import replace
import sqlite3
from unittest.mock import patch

import homecare_api as api
import homecare_files as files
import homecare_modules
import homecare_outputs as outputs
import homecare_proposals as proposals
import homecare_records as records
import homecare_schema_contract as contract
import homecare_store as store
import homecare_visits as visits
import pharmacy_counting as counting
import pharmacy_coverages as periods
from test_homecare_visit_map import DAY, EAST, VisitMapCase


class VisitTasksTest(VisitMapCase):
    def setUp(self):
        super().setUp()
        clock = patch.object(visits, "site_today", return_value=DAY)
        clock.start()
        self.addCleanup(clock.stop)

    def read(self, op, *, allowed=None, **params):
        return api.read(self.db, op, params, registry=self.registry, allowed=allowed)

    def write(self, op, *, allowed=None, actor=None, **params):
        return api.write(self.db, op, {"actor": actor or self.clerk, **params}, registry=self.registry,
                         allowed=allowed)["record"]

    def appointment(self, kind="pharmacy.task.collection", patient=None, tasks=None, **values):
        inputs = {"patient_id": patient or self.a, "visit_date": DAY, "staff_id": self.clerk, "kind": kind,
                  "start_time": "10:00", "planned_minutes": 15}
        return self.write("visit.create", values=inputs | values,
                          **({"visit_tasks": {"module": "pharmacy", "values": tasks}} if tasks is not None else {}))

    def placement(self, kind):
        """The placed patients and the reasons for the others, from the proposal staff see."""
        result = proposals.propose(self.db, self.registry, DAY, [self.a], self.actor, kind)
        return ([item["patient_id"] for item in result["items"]],
                [reason["code"] for row in result["unplaceable"] for reason in row["reasons"]])

    def check(self, vid):
        return self.read("pharmacy/visit-tasks", visit=vid)

    def task(self, vid, **values):
        seen = self.check(vid)
        return self.write("pharmacy/visit-tasks.save", id=vid, expected_version=seen["version"],
                          expected_review=seen["visit_tasks"]["billing"]["revision"], values=values)

    def panel(self):
        return self.read("pharmacy/coverages", patient=self.a)

    def proof(self, start="2026-10-01", end="", patient=None):
        return periods.create(self.db, {"patient_id": patient or self.a, "kind": "care", "started_on": start,
                                        "ended_on": end, "care_level": "要介護1", "confirmed_on": DAY,
                                        "cert_valid_until": "2027-07-31", "confirmed_method": "card"}, actor=self.actor)

    def review(self, state, **values):
        return self.write("pharmacy/care-review.record", patient=self.a, expected_revision=self.panel()["billing"]["revision"],
                          values={"reviewed_on": DAY, "state": state, **values})

    def document(self, name, patient=None):
        return files.add(self.db, {"patient_id": patient or self.a, "kind": "document", "title": name},
                         b"%PDF-1.4\n% synthetic " + name.encode("utf-8"), actor=self.clerk)["file_id"]

    def test_delivery_and_errands_do_not_infer_a_purpose(self):
        for kind in ("pharmacy.delivery", "pharmacy.task.collection"):
            self.assertEqual(self.appointment(kind)["purposes"], [])

    def test_one_visit_can_have_several_marks_and_clerks_can_record_payment_without_clinical_edits(self):
        v = self.appointment("pharmacy.home_visit", staff_id=self.actor,
                             tasks={"collection": "pending", "method": "cash", "amount_yen": 1234,
                                    "prescription": "pending", "paperwork": "pending", "claim": "pending"})
        vid = v["visit_id"]
        day = self.read("schedule", date=DAY)["visits"]
        self.assertEqual(len(day), 1)
        self.assertEqual(day[0]["visit_tasks"]["prescription"], "pending")
        self.assertEqual(day[0]["visit_tasks"]["amount_yen"], 1234)
        with self.assertRaisesRegex(ValueError, "visit_not_qualified"):
            self.write("visit.update", id=vid, values={"status": "done"}, expected_version=1)
        self.write("visit.update", actor=self.actor, id=vid, values={"status": "done"}, expected_version=1)
        self.assertEqual(self.check(vid)["visit_tasks"]["collection"], "pending")
        self.task(vid, prescription="done", collection="collected", claim="submitted")
        saved = self.read("visits", patient=self.a)["items"][0]
        self.assertEqual(saved["visit_tasks"]["collection"], "collected")
        self.assertEqual(saved["visit_tasks"]["paperwork"], "pending")
        self.assertEqual(saved["status"], "done")
        self.assertEqual(len(self.check(vid)["items"]), 2)
        with self.assertRaisesRegex(ValueError, "visit_settled"):
            self.write("visit.update", actor=self.actor, id=vid, values={"status": "cancelled"}, expected_version=3)
        with self.assertRaises(store.Conflict):
            self.write("pharmacy/visit-tasks.save", id=vid, values={"paperwork": "done"}, expected_version=2)

    def test_bereavement_collection_does_not_reactivate_patient_route_to_old_home_or_count_as_care(self):
        self.save(self.a, EAST)
        records.update(self.db, "patient", self.a, {"status": "ended"}, expected_version=1,
                       actor=self.actor, registry=self.registry)
        v = self.appointment("pharmacy.task.bereavement", tasks={"method": "transfer", "service_on": "2026-11-12"})
        day = self.read("schedule", date=DAY)["visits"][0]
        self.assertTrue(day["manual_destination"])
        self.assertEqual(day["address"], "")
        self.assertEqual(day["visit_tasks"]["collection"], "pending")
        self.assertEqual(self.call()["items"], [])
        self.assertIsNone(visits.next_planned(self.db, DAY).get(self.a))
        self.assertEqual(records.get(self.db, "patient", self.a)["status"], "ended")
        self.write("visit.update", id=v["visit_id"], values={"status": "done"}, expected_version=1)
        self.assertEqual(self.task(v["visit_id"], collection="collected")["visit_tasks"]["method"], "transfer")
        self.assertFalse(visits.done(self.db, self.a))
        self.assertEqual(records.get(self.db, "patient", self.a)["status"], "ended")

    def test_clerk_collection_is_separate_from_regular_visit_and_uses_no_claim_or_medication_tasks(self):
        self.save(self.a, EAST)
        first = self.appointment()
        self.assertEqual(self.check(first["visit_id"])["visit_tasks"]["collection"], "pending")
        self.assertEqual(self.placement("pharmacy.home_visit"), ([self.a], []))
        self.assertEqual(self.placement("pharmacy.task.collection"), ([], ["already_planned"]))
        for method in ("cash", "transfer", "debit", "cashless", "other"):
            changed = self.task(first["visit_id"], method=method)
            self.assertEqual(changed["visit_tasks"]["method"], method)
        for invalid in ({"method": "1234"}, {"amount_yen": -100}, {"amount_yen": True}, {"amount_yen": 1.5},
                        {"claim": "pending"}, {"collection": "none"}, {"prescription": "pending"},
                        {"collection": "collected", "method": ""}, {"service_on": "2027-01-01"},
                        {"patient_id": self.b}, {"billing": {"no_claim": False}}):
            with self.assertRaises(records.InvalidFields):
                self.task(first["visit_id"], **invalid)
        self.write("visit.update", id=first["visit_id"], values={"status": "done"},
                   expected_version=self.check(first["visit_id"])["version"])
        self.assertEqual(self.check(first["visit_id"])["visit_tasks"]["collection"], "pending")
        self.assertEqual(counting.month_counts(self.db, self.registry.module("pharmacy"), self.a, DAY[:7])["per_kind"], {})

    def test_manual_destination_is_not_guessed_by_print_csv_round_or_route_even_if_pharmacy_is_disabled(self):
        self.save(self.a, EAST)
        kind = "pharmacy.task.bereavement"
        # The same patient, day and staff member are placeable: only the kind keeps the visit out of a proposal.
        self.assertEqual(self.placement("pharmacy.home_visit"), ([self.a], []))
        self.assertIn(kind, self.registry.visit_kinds)
        with self.assertRaisesRegex(ValueError, "bad_request"):
            proposals.propose(self.db, self.registry, DAY, [self.a], self.actor, kind)
        with self.assertRaises(records.InvalidFields):
            self.appointment(kind, round_id=1)
        visit = self.appointment(kind, tasks={"method": "cash"})
        paid = self.task(visit["visit_id"], collection="collected")
        self.appointment(patient=self.a, start_time="12:00")
        disabled = homecare_modules.Registry([], bundled=self.registry.bundled)
        for registry in (self.registry, disabled):
            rows = api.read(self.db, "schedule", {"date": DAY}, registry=registry, allowed={11})["visits"]
            self.assertTrue(rows[0]["manual_destination"])
            self.assertFalse(rows[0]["address"] or rows[0]["allergies"])
            self.assertEqual(rows[1]["address"], "合成住所1")
            body = {"report": "daily-visits", "scope": {"date": DAY}}
            for fieldset in ("standard", "address", "contact"):
                report = outputs.output(self.db, registry, body | {"format": "print", "fieldset": fieldset},
                                        actor=self.clerk, allowed={11})
                first, second = report["rows"]
                self.assertEqual(first[5], "訪問先を個別確認")
                self.assertFalse(any(first[6:]))
                self.assertEqual(len(first), len(report["columns"]))
                if fieldset != "standard":
                    self.assertTrue(second[6])
            csv = outputs.output(self.db, registry, body | {"format": "csv", "fieldset": "address"},
                                 actor=self.clerk, allowed={11}).data.decode("utf-8-sig")
            self.assertEqual(csv.count("合成住所1"), 1)
            with self.assertRaisesRegex(ValueError, "visit_settled"):
                visits.update(self.db, registry, visit["visit_id"], {"status": "cancelled"},
                              expected_version=paid["version"], actor=self.clerk)

    def test_existing_coverage_files_and_appointments_survive_pharmacy_migrations(self):
        folder = self.root / "old-pharmacy"
        folder.mkdir()
        module = self.registry.module("pharmacy")
        for number, name, sql, _ in store._compiled_migrations(module.migrations):
            if number <= 27:
                (folder / name).write_text(sql, encoding="utf-8")
        path = self.root / "upgrade.db"
        old = store.connect(path, (self.registry.modules[0], replace(module, migrations=folder)))
        try:
            actor = records.create(old, "staff", {"name": "合成 職員"}, actor=None, registry=self.registry)["staff_id"]
            pid = records.create(old, "patient", {"name": "合成 患者", "phone": "000"},
                                 actor=actor, registry=self.registry)["patient_id"]
            # 0050 の前の保険は薬局の表にある（#1186）。
            old.execute("INSERT INTO pharmacy_patient_coverages(patient_id,kind,started_on,confirmed_on,confirmed_method)"
                        " VALUES(?,'care','2026-10-01',?,'card')", (pid, DAY))
            coverage = dict(old.execute("SELECT * FROM pharmacy_patient_coverages").fetchone())
            files.add(old, {"patient_id": pid, "kind": "document", "title": "合成の旧証"},
                      b"%PDF-1.4\n% synthetic", actor=actor)
            documents = files.of_patient(old, pid)
            row = visits.create(old, self.registry, {"patient_id": pid, "visit_date": DAY, "kind": "pharmacy.home_visit"},
                                actor=actor)
        finally:
            old.close()
        upgraded = store.connect(path, self.registry.modules)
        self.addCleanup(upgraded.close)
        self.assertEqual(contract.schema_dump(self.db), contract.schema_dump(upgraded))
        self.assertEqual(periods.coverage(upgraded, coverage["coverage_id"]), coverage)
        self.assertEqual(files.of_patient(upgraded, pid), documents)
        self.assertEqual(visits.visit(upgraded, row["visit_id"]), row)
        self.assertEqual(api.read(upgraded, "pharmacy/coverages", {"patient": pid}, registry=self.registry)["reviews"], [])
        tasks = api.read(upgraded, "schedule", {"date": DAY}, registry=self.registry)["visits"][0]["visit_tasks"]
        self.assertEqual((tasks["collection"], tasks["billing"]["state"]), ("none", "unrecorded"))
        self.assertFalse(upgraded.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(upgraded.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_open_work_uses_latest_status_through_date_and_filters_scope_before_paging(self):
        def read(**options):
            return self.read("pharmacy/outstanding-visits", through=DAY, **options)

        self.appointment(patient=self.b)
        old = self.appointment(visit_date="2026-11-30", tasks={"method": "debit", "amount_yen": 1200})
        self.appointment(visit_date="2026-12-22")
        self.appointment(status="cancelled")
        vid = self.appointment("pharmacy.home_visit", staff_id=self.actor,
                               tasks={"claim": "pending", "prescription": "pending"})["visit_id"]
        self.task(old["visit_id"], collection="waiting")
        self.review("changing")
        data = read(allowed={11})
        self.assertEqual([r["visit_id"] for r in data["items"]], [old["visit_id"], vid])
        self.assertTrue(all(r["visit_tasks"]["billing"]["collection_hold"] for r in data["items"]))
        self.assertNotIn("address", data["items"][0])
        self.assertEqual(len(read(scope=f"person:{self.b}")["items"]), 1)
        self.assertFalse(read(allowed={11}, scope=f"person:{self.b}")["items"])
        self.assertFalse(read(allowed=set())["items"])
        self.assertFalse(read(staff="none")["items"])
        self.assertFalse(read(task="collection", method="cash")["items"])
        self.assertEqual(read(task="collection", method="debit")["items"][0]["visit_id"], old["visit_id"])
        self.assertEqual(len(read(staff=self.actor)["items"]), 1)
        self.assertEqual(len(read(task="claim")["items"]), 1)
        self.assertEqual(len(read(task="prescription")["items"]), 1)
        self.task(vid, prescription="done")
        self.assertFalse(read(task="prescription")["items"])
        self.assertNotEqual(read(allowed={11})["history_revision"], data["history_revision"])
        self.review("verified", coverage_id=self.proof()["coverage_id"], coverage_version=1, confirmed=True)
        self.task(old["visit_id"], collection="collected")
        self.assertFalse(read(allowed={11}, task="collection")["items"])
        for params in ({"task": "bad"}, {"method": "bad"}, {"staff": "bad"}, {"offset": -1},
                       {"task": "claim", "method": "cash"}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                read(**params)
        for _ in range(41):
            self.appointment(staff_id=None)
        page = read(allowed={11}, task="collection")
        more = read(allowed={11}, task="collection", offset=40)
        self.assertEqual((len(page["items"]), page["more"], len(more["items"]), more["more"]), (40, True, 1, False))
        self.assertEqual(page["history_revision"], more["history_revision"])
        self.assertEqual(len({r["visit_id"] for r in [*page["items"], *more["items"]]}), 41)

    def test_open_work_totals_cover_every_page_and_count_a_missing_amount_apart(self):
        def read(**options):
            return self.read("pharmacy/outstanding-visits", through=DAY, **options)

        for _ in range(41):
            self.appointment(tasks={"method": "cash", "amount_yen": 100})
        self.appointment()
        self.appointment(patient=self.b, tasks={"method": "debit", "amount_yen": 5000})
        both = self.appointment("pharmacy.home_visit", staff_id=self.actor,
                                tasks={"collection": "pending", "method": "cash", "amount_yen": 30,
                                       "prescription": "pending"})["visit_id"]
        page = read(allowed={11})
        more = read(allowed={11}, offset=40)
        self.assertEqual(len(page["items"]), 40)
        self.assertEqual(page["totals"], {"count": 43, "collections": 43, "amount_yen": 4130, "without_amount": 1})
        self.assertEqual((more["totals"], more["history_revision"]), (page["totals"], page["history_revision"]))
        self.assertEqual(read(task="collection", method="debit")["totals"],
                         {"count": 1, "collections": 1, "amount_yen": 5000, "without_amount": 0})
        self.assertEqual(read(staff=self.actor)["totals"]["amount_yen"], 30)
        # A received payment no longer belongs to the sum, even while another task keeps the visit listed.
        self.task(both, collection="collected")
        self.assertEqual(read(task="prescription")["totals"],
                         {"count": 1, "collections": 0, "amount_yen": 0, "without_amount": 0})
        self.assertEqual(read(allowed=set())["totals"]["count"], 0)

    def test_open_work_on_hold_is_filtered_by_service_day_before_paging(self):
        def held(**options):
            return self.read("pharmacy/outstanding-visits", through=DAY, task="hold", **options)

        self.review("applying")
        self.appointment(patient=self.b, tasks={"method": "cash", "amount_yen": 700})
        self.appointment("pharmacy.home_visit", staff_id=self.actor)  # on hold, but nothing is left to do
        late = self.appointment(tasks={"service_on": "2026-11-30", "method": "cash", "amount_yen": 200})["visit_id"]
        ids = [late, *(self.appointment(tasks={"method": "cash", "amount_yen": 100})["visit_id"] for _ in range(41))]
        page, more = held(), held(offset=40)
        self.assertEqual([v["visit_id"] for v in [*page["items"], *more["items"]]], ids)
        self.assertEqual((page["more"], more["more"]), (True, False))
        self.assertEqual(page["totals"], {"count": 42, "collections": 42, "amount_yen": 4300, "without_amount": 0})
        self.assertEqual(held(allowed={11}, scope=f"person:{self.b}")["items"], [])
        with self.assertRaisesRegex(ValueError, "bad_request"):
            held(method="cash")
        # Releasing the current period changes no visit, yet a half-read list must be read again.
        proof = self.proof(start="2026-12-01")
        self.review("verified", coverage_id=proof["coverage_id"], coverage_version=1, confirmed=True)
        self.assertEqual([v["visit_id"] for v in held()["items"]], [late])
        self.assertNotEqual(held()["history_revision"], page["history_revision"])

    def test_pending_blocks_both_actions_until_the_card_is_explicitly_checked_for_the_service_period(self):
        vid = self.visit(self.a, "09:00")
        self.write("visit.update", actor=self.actor, id=vid, values={"status": "done"}, expected_version=1)
        self.task(vid, collection="pending", method="debit", claim="pending", prescription="pending")
        for state in ("applying", "changing"):
            self.review(state)
            billing = self.read("visits", date=DAY)["items"][0]["visit_tasks"]["billing"]
            self.assertTrue(billing["no_claim"] and billing["collection_hold"])
            self.assertEqual(billing["state"], state)
            for values in ({"claim": "submitted"}, {"collection": "waiting"}, {"collection": "collected"}):
                with self.assertRaisesRegex(ValueError, "billing_on_hold"):
                    self.task(vid, **values)
        self.task(vid, prescription="done")
        held = self.check(vid)
        coverage = self.proof()
        card, share = self.document("合成保険証"), self.document("合成負担割合証")
        proof = {"coverage_id": coverage["coverage_id"], "coverage_version": 1, "certificate_id": card,
                 "share_card_id": share, "share_percent": 20}
        with self.assertRaises(records.InvalidFields):
            self.review("verified", **proof)
        self.review("archive", confirmed=True, **proof)
        self.assertTrue(self.panel()["billing"]["no_claim"])
        ok = self.review("verified", confirmed=True, **proof)
        self.assertFalse(ok["billing"]["no_claim"])
        self.assertEqual([item["state"] for item in self.panel()["reviews"]], ["verified", "archive", "changing", "applying"])
        self.assertEqual(self.panel()["reviews"][0]["share_percent"], 20)
        self.assertEqual(len(self.panel()["documents"]), 2)
        with self.assertRaises(store.Conflict):
            self.write("pharmacy/visit-tasks.save", id=vid, expected_version=held["version"],
                       expected_review=held["visit_tasks"]["billing"]["revision"], values={"collection": "collected"})
        self.task(vid, claim="submitted", collection="collected")
        self.review("changing")
        self.task(vid, paperwork="done")
        self.assertEqual(self.check(vid)["visit_tasks"]["collection"], "collected")
        with self.assertRaisesRegex(ValueError, "billing_on_hold"):
            self.task(vid, method="cash")

    def test_new_proof_does_not_release_an_uncovered_service_day_or_a_withdrawn_document(self):
        self.review("applying")
        proof = self.proof(start="2026-12-01")
        card = self.document("合成証")
        self.review("verified", coverage_id=proof["coverage_id"], coverage_version=1, certificate_id=card, confirmed=True)
        vid = self.appointment(tasks={"service_on": "2026-11-30", "method": "cash"})["visit_id"]
        with self.assertRaisesRegex(ValueError, "billing_on_hold"):
            self.task(vid, collection="collected")
        updated = self.task(vid, service_on="2026-12-01")
        self.assertFalse(updated["visit_tasks"]["billing"]["collection_hold"])
        files.withdraw(self.db, card, actor=self.clerk)
        self.assertEqual(self.panel()["billing"]["reason"], "document_withdrawn")
        self.assertFalse(self.panel()["documents"])
        with self.assertRaisesRegex(ValueError, "billing_on_hold"):
            self.task(vid, collection="collected")

    def test_a_late_review_of_a_closed_card_cannot_replace_another_period_or_bypass_a_withdrawal(self):
        old = self.proof("2026-01-01")
        self.review("verified", coverage_id=old["coverage_id"], coverage_version=1, confirmed=True)
        periods.update(self.db, old["coverage_id"], {"ended_on": "2026-06-30"}, expected_version=1, actor=self.clerk)
        current = self.proof("2026-07-01")
        self.review("verified", coverage_id=current["coverage_id"], coverage_version=1, confirmed=True)
        self.review("verified", coverage_id=old["coverage_id"], coverage_version=2, confirmed=True)
        self.assertFalse(self.panel()["billing"]["no_claim"])
        for day in ("2026-06-30", "2026-07-01"):
            vid = self.appointment(tasks={"service_on": day, "method": "cash"})["visit_id"]
            self.task(vid, collection="collected")
        # A later review for the same coverage supersedes older proof even if the new card is withdrawn.
        card = self.document("合成新証")
        self.review("verified", coverage_id=current["coverage_id"], coverage_version=1, certificate_id=card, confirmed=True)
        files.withdraw(self.db, card, actor=self.clerk)
        self.review("verified", coverage_id=old["coverage_id"], coverage_version=2, confirmed=True)
        self.assertEqual(self.panel()["billing"]["reason"], "document_withdrawn")
        self.assertFalse(self.read("pharmacy/coverage-on", patient=self.a, date="2026-06-30")["billing"]["no_claim"])
        self.review("changing")
        self.assertTrue(self.read("pharmacy/coverage-on", patient=self.a, date="2026-06-30")["billing"]["collection_hold"])

    def test_reviewing_an_old_period_does_not_release_a_new_application_on_an_earlier_proof(self):
        old = self.proof("2026-01-01", "2026-06-30")
        current = self.proof("2026-07-01")
        proof = {"coverage_id": current["coverage_id"], "coverage_version": 1, "confirmed": True}
        self.review("verified", **proof)
        self.review("changing", reviewed_on="2026-12-01")
        self.review("verified", coverage_id=old["coverage_id"], coverage_version=1, confirmed=True)
        self.assertEqual(self.panel()["billing"]["state"], "changing")
        self.assertTrue(self.panel()["billing"]["no_claim"])
        self.assertTrue(self.read("pharmacy/coverage-on", patient=self.a, date="2026-12-01")["billing"]["collection_hold"])
        self.assertFalse(self.read("pharmacy/coverage-on", patient=self.a, date="2026-06-30")["billing"]["no_claim"])
        # The entry date alone is insufficient when transcribing an earlier certificate check.
        self.review("verified", reviewed_on="2026-11-30", **proof)
        self.assertEqual(self.panel()["billing"]["reason"], "changing")
        self.assertTrue(self.panel()["billing"]["collection_hold"])
        self.assertFalse(self.read("pharmacy/coverage-on", patient=self.a, date="2026-11-30")["billing"]["no_claim"])
        self.review("verified", **proof)
        self.assertFalse(self.panel()["billing"]["collection_hold"])

    def test_backdated_application_cannot_hide_a_later_change_from_claims_or_collection(self):
        old = self.proof("2026-01-01", "2026-06-30")
        current = self.proof("2026-07-01")
        proof = {"coverage_id": current["coverage_id"], "coverage_version": 1, "confirmed": True}
        self.review("changing", reviewed_on="2026-12-10")
        self.review("applying", reviewed_on="2026-12-01")
        self.review("verified", reviewed_on="2026-12-05", **proof)
        self.review("verified", coverage_id=old["coverage_id"], coverage_version=1, confirmed=True)
        day = "2026-12-12"
        visit = self.appointment("pharmacy.home_visit", visit_date=day, staff_id=self.actor, tasks={"claim": "pending"})
        vid = visit["visit_id"]
        self.write("visit.update", actor=self.actor, id=vid, values={"status": "done"}, expected_version=1)
        later = self.appointment(tasks={"service_on": day, "method": "cash"})["visit_id"]
        for item, change in ((vid, {"claim": "submitted"}), (later, {"collection": "collected"})):
            before = self.check(item)
            with self.subTest(change=change):
                with self.assertRaisesRegex(ValueError, "billing_on_hold"):
                    self.task(item, **change)
                self.assertEqual(self.check(item), before)
                billing = before["visit_tasks"]["billing"]
                self.assertEqual(billing["state"], "changing")
                self.assertTrue(billing["no_claim"] and billing["collection_hold"])
        for date, held in (("2026-06-30", False), ("2026-12-09", False), ("2026-12-10", True)):
            billing = self.read("pharmacy/coverage-on", patient=self.a, date=date)["billing"]
            self.assertEqual((billing["no_claim"], billing["collection_hold"]), (held, held))
        self.review("verified", reviewed_on="2026-12-10", **proof)
        self.task(vid, claim="submitted")
        self.task(later, collection="collected")
        self.assertEqual(self.check(vid)["visit_tasks"]["claim"], "submitted")
        self.assertEqual(self.check(later)["visit_tasks"]["collection"], "collected")

    def test_history_preserves_previous_periods_and_rechecks_changes_and_expiration(self):
        old = self.proof("2026-01-01", "2026-05-31")
        self.review("verified", coverage_id=old["coverage_id"], coverage_version=1, confirmed=True)
        self.review("changing")
        later = self.proof("2026-06-01")
        self.review("verified", coverage_id=later["coverage_id"], coverage_version=1, confirmed=True)
        def status(day):
            return self.read("pharmacy/coverage-on", patient=self.a, date=day)["billing"]
        self.assertFalse(status("2026-05-31")["no_claim"])
        self.assertFalse(status("2026-06-01")["no_claim"])
        self.assertEqual(status("2027-08-01")["reason"], "outside_period")
        periods.update(self.db, later["coverage_id"], {"care_level": "要介護3"}, expected_version=1, actor=self.clerk)
        self.assertEqual(status(DAY)["reason"], "coverage_changed")
        self.assertEqual(self.panel()["reviews"][0]["care_level"], "要介護1")
        with self.assertRaises(store.Conflict):
            self.review("verified", coverage_id=later["coverage_id"], coverage_version=1, confirmed=True)
        with self.assertRaises(store.Conflict):
            self.write("pharmacy/care-review.record", patient=self.a, expected_revision=0,
                       values={"state": "changing", "reviewed_on": DAY})
        self.review("verified", coverage_id=later["coverage_id"], coverage_version=2, confirmed=True)
        self.assertFalse(status(DAY)["no_claim"])
        self.assertFalse(status("2026-05-31")["no_claim"])

    def test_a_day_under_medical_insurance_needs_no_care_card_but_keeps_an_open_application(self):
        def held(day):
            billing = self.read("pharmacy/coverage-on", patient=self.a, date=day)["billing"]
            self.assertEqual(billing["no_claim"], billing["collection_hold"])
            return billing["reason"]
        care = self.proof("2026-01-01", "2026-05-31")
        self.review("verified", coverage_id=care["coverage_id"], coverage_version=1, confirmed=True)
        self.assertEqual(held("2026-06-01"), "outside_period")  # nothing registered is never assumed to be medical
        periods.create(self.db, {"patient_id": self.a, "kind": "medical", "started_on": "2026-06-01",
                                 "ended_on": "2026-08-31", "confirmed_on": DAY, "confirmed_method": "card"}, actor=self.actor)
        self.assertEqual([held(day) for day in ("2026-05-31", "2026-06-01", "2026-08-31", "2026-09-01")],
                         [None, None, None, "outside_period"])
        vid = self.appointment(tasks={"service_on": "2026-07-15", "method": "cash"})["visit_id"]
        self.assertFalse(self.check(vid)["visit_tasks"]["billing"]["collection_hold"])
        self.task(vid, collection="collected")
        again = self.proof("2026-09-01")
        self.assertEqual(held("2026-09-01"), "outside_period")  # the next care period still needs its own card
        self.review("changing", reviewed_on="2026-08-01")
        self.assertEqual(held("2026-07-15"), "changing")
        # Checking the card that ended before the application does not answer it.
        self.review("verified", coverage_id=care["coverage_id"], coverage_version=1, confirmed=True)
        self.assertEqual([held(day) for day in ("2026-07-31", "2026-08-01")], [None, "changing"])
        late = self.appointment(tasks={"service_on": "2026-08-01", "method": "cash"})["visit_id"]
        with self.assertRaisesRegex(ValueError, "billing_on_hold"):
            self.task(late, collection="collected")
        self.review("verified", coverage_id=again["coverage_id"], coverage_version=1, confirmed=True)
        self.assertEqual([held(day) for day in ("2026-05-31", "2026-08-01", "2026-09-01")], [None, None, None])
        self.task(late, collection="collected")
        # A newer check of the same card replaces the older one, also after its copy is withdrawn.
        copy = self.document("写し")
        self.review("verified", coverage_id=again["coverage_id"], coverage_version=1, confirmed=True, certificate_id=copy)
        self.assertEqual([held(day) for day in ("2026-08-01", "2026-09-01")], [None, None])
        files.withdraw(self.db, copy, actor=self.clerk)
        self.assertEqual([held(day) for day in ("2026-07-15", "2026-08-01", "2026-09-01")],
                         [None, "changing", "document_withdrawn"])
        late = self.appointment(tasks={"service_on": "2026-08-01", "method": "cash"})["visit_id"]
        with self.assertRaisesRegex(ValueError, "billing_on_hold"):
            self.task(late, collection="collected")

    def test_days_freed_by_a_corrected_care_period_follow_the_medical_insurance_registered_for_them(self):
        def reason(day):
            return self.read("pharmacy/coverage-on", patient=self.a, date=day)["billing"]["reason"]
        care = self.proof("2026-07-01")
        self.review("verified", coverage_id=care["coverage_id"], coverage_version=1, confirmed=True)
        periods.update(self.db, care["coverage_id"], {"started_on": "2026-08-01"}, expected_version=1, actor=self.actor)
        self.assertEqual([reason(day) for day in ("2026-07-15", "2026-08-01")], ["coverage_changed"] * 2)
        periods.create(self.db, {"patient_id": self.a, "kind": "medical", "started_on": "2026-07-01",
                                 "ended_on": "2026-07-31", "confirmed_on": DAY, "confirmed_method": "card"}, actor=self.actor)
        self.assertEqual([reason(day) for day in ("2026-07-15", "2026-08-01")], [None, "coverage_changed"])
        vid = self.appointment(tasks={"service_on": "2026-07-15", "method": "cash"})["visit_id"]
        self.task(vid, collection="collected")

    def test_a_checked_period_corrected_to_medical_insurance_needs_no_care_card(self):
        def held(day):
            return self.read("pharmacy/coverage-on", patient=self.a, date=day)["billing"]["reason"]
        period = self.proof("2026-06-01")
        self.review("verified", coverage_id=period["coverage_id"], coverage_version=1, confirmed=True)
        periods.update(self.db, period["coverage_id"], {"kind": "medical", "care_level": ""}, expected_version=1,
                       actor=self.clerk)
        self.assertEqual([held(day) for day in ("2026-06-01", "2026-07-15")], [None, None])
        self.task(self.appointment(tasks={"service_on": "2026-07-15", "method": "cash"})["visit_id"], collection="collected")
        self.review("changing", reviewed_on="2026-08-01")
        self.assertEqual(held("2026-08-01"), "changing")

    def test_appointment_and_marks_are_atomic_and_do_not_bypass_scope_or_clinical_status(self):
        with self.assertRaises(records.InvalidFields):
            self.appointment(tasks={"method": "bad"})
        with self.assertRaises(store.Conflict):
            self.appointment(tasks={"method": "cash", "collection": "collected"})
        self.assertFalse(visits.for_day(self.db, DAY))
        vid = self.appointment(patient=self.b)["visit_id"]
        for op, params in (("pharmacy/visit-tasks", {"visit": vid}), ("pharmacy/coverages", {"patient": self.b})):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                self.read(op, allowed={11}, **params)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.write("pharmacy/visit-tasks.save", allowed={11}, id=vid, expected_version=1, values={"method": "cash"})
        proof = self.proof()
        doc = self.document("合成証", self.b)
        payload = {"reviewed_on": DAY, "coverage_id": proof["coverage_id"], "coverage_version": 1,
                   "state": "verified", "confirmed": True, "certificate_id": doc}
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.write("pharmacy/care-review.record", allowed={11}, patient=self.a, expected_revision=0, values=payload)
        with self.assertRaises(records.InvalidFields):
            self.write("pharmacy/care-review.record", patient=self.a, expected_revision=0, values=payload)
        self.assertFalse(self.panel()["reviews"])
        self.assertFalse(self.read("schedule", date=DAY, allowed={11})["visits"])

    def test_schema_and_append_only_history(self):
        self.assertEqual(contract.lint_tables(self.db, self.registry.modules), [])
        self.review("applying")
        self.appointment(tasks={"method": "cash"})
        for table, field in (("pharmacy_care_reviews", "state"), ("pharmacy_visit_tasks", "method")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(f"DELETE FROM {table}")
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(f"UPDATE {table} SET {field}={field}")
