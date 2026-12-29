"""撤回済みの希望を原記録に残したまま検索の一致・件数・抜粋から外す。"""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

import care_search
import homecare_api
from homecare_document_context import ContextRequest, Recipient
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_memos
import homecare_organizations as organizations
from homecare_modules import Registry
import homecare_search
import homecare_store
import pharmacy_coverages
import pharmacy_evidence
import pharmacy_hearing_spans as spans
import pharmacy_hearings
import pharmacy_search
import pharmacy_visit_report
import pharmacy_records_reports as records
from wish_testkit import DAY, World, kit


WORDS = "合成の帰宅希望"
NOTE = "合成の訪問所見"


class SearchCase(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(closing(kit.connect(folder / "care.db")))
        self.world = world = World(self.db)
        self.clerk = kit.staff(self.db, world.actor)["staff_id"]

    def adopt(self, purpose, field):
        world = self.world
        options = dict(visit=self.visit, id=self.fact)
        data = world.read("hearing-reuse", **options)
        target = next(t for t in data["targets"] if t["purpose"] == purpose and t["field"] == field)
        return world.save("hearing-reuse.save", patient=world.patient, **options, expected_version=data["version"],
                          expected_visit_version=data["visit"]["version"], operation_id=uuid.uuid4().hex,
                          target=target["token"], start=0, end=len(WORDS), addition="", decision="saved")["target_id"]

    def search(self, term, *, actor=None, patient=None, registry=kit.REGISTRY, group="all"):
        results = care_search.Results(term, group=group)
        homecare_search.LedgerSearch(self.db, results, registry=registry, allowed=None, actor=actor,
                                     patients={patient} if patient else None, projects={11} if patient else None).run()
        response = results.response()
        for item in response["groups"]:
            if item["source"] in ("visits", "records", "plans", "reports", "profiles"):
                self.assertNotIn("problem", item)
                if term == WORDS and patient == self.world.patient:
                    self.assertEqual(item["count"], 0)
        return response["items"]

    def generate_report(self):
        db, actor, patient = self.db, self.world.actor, self.world.patient
        for key, value in (("core.office.name", "合成薬局"), ("pharmacy.report.document_form", True)):
            db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) VALUES(?,?,?,0,0) "
                       "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                       (key, key.split(".")[0], json.dumps(value)))
        office = organizations.create(db, {"name": "合成医院", "kind": "medical"}, actor=actor)["organization_id"]
        pharmacy_coverages.create(db, {"patient_id": patient, "kind": "care", "care_level": "要介護2",
                                       "started_on": DAY, "confirmed_on": DAY, "confirmed_method": "card"}, actor=actor)
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.enterContext(patch("pharmacy_report_review.pharmacy_drug_search.config", return_value={}))
        request = ContextRequest(patient, pharmacy_visit_report.KIND, 1, visit_id=self.visit,
                                 recipient=Recipient(office, None, "physician"))
        with homecare_store.transaction(db):
            organizations.link_tx(db, {"patient_id": patient, "organization_id": office, "relation": "physician",
                                       "contact_id": None, "started_on": DAY}, actor=actor)
            doc = documents.open_draft_tx(db, kit.REGISTRY, request, actor=actor, today=DAY)
        pipeline.generate(db, kit.REGISTRY, doc["document_id"], actor=actor, today=DAY)
        return doc


class WithdrawnSearch(SearchCase):
    def setUp(self):
        super().setUp()
        self.adopt_record()

    def adopt_record(self):
        world = self.world
        self.fact = world.hear(WORDS, purposes=["record", "profile", "plan", "doctor"])
        self.wish = world.wish(self.fact, sharing="selected", purposes=["record", "plan", "doctor"])
        self.visit = world.read()["items"][0]["visit_id"]
        self.key = self.adopt("record", "consultation")
        with homecare_store.transaction(self.db):
            values = records._snapshot(records._record(self.db, self.key)) | {"patient_specific": NOTE}
            records.update_tx(self.db, self.key, values, actor=world.actor, expected_version=1)

    def test_draft_does_not_disclose_the_quote_by_term_or_near_another_hit(self):
        world = self.world
        world.wish(None, self.wish, response="withdrawn")
        before = self.db.total_changes
        for actor in (world.actor, self.clerk, None):
            for patient in (None, world.patient):
                self.assertFalse(self.search(WORDS, actor=actor, patient=patient))
                item, = self.search(NOTE, actor=actor, patient=patient)
                self.assertNotIn(WORDS, item["excerpt"])
                self.assertEqual(item["record_id"], self.key)
        self.assertEqual(records._record(self.db, self.key)["consultation"], WORDS)
        self.assertEqual(homecare_memos.for_visits(self.db, [self.visit])[self.visit]["latest"]["body"], WORDS)
        self.assertEqual(self.db.total_changes, before)

    def test_withdrawing_the_fact_also_keeps_the_original_quote_out_of_search(self):
        self.world.save("hearing.withdraw", patient=self.world.patient, visit=self.visit,
                        id=self.fact, expected_version=1, expected_visit_version=1, reason="合成の撤回")
        self.assertFalse(self.search(WORDS))
        item, = self.search(NOTE, patient=self.world.patient)
        self.assertNotIn(WORDS, item["excerpt"])
        self.assertEqual(records._record(self.db, self.key)["consultation"], WORDS)

    def test_confirmed_record_and_its_patient_search_detail_do_not_republish_the_wish(self):
        with homecare_store.transaction(self.db):
            records.confirm_tx(self.db, kit.REGISTRY, self.key, actor=self.world.actor, expected_version=2)
        self.world.wish(None, self.wish, response="withdrawn")
        self.assertFalse(self.search(WORDS, group="records"))
        for detail, position in ((False, ()), (True, (DAY, self.key, 0))):
            row, = pharmacy_evidence.rows(self.db, self.world.patient, "records", DAY, DAY, position, detail=detail)
            self.assertNotIn(WORDS, str(row))
            self.assertIn(NOTE, str(row))
        self.assertEqual(records._record(self.db, self.key)["status"], "confirmed")
        kit.visits.update(self.db, kit.REGISTRY, self.visit, {"status": "cancelled"},
                          expected_version=1, actor=self.world.actor)
        self.assertFalse(self.search(WORDS))
        self.assertFalse(list(pharmacy_evidence.rows(self.db, self.world.patient, "records", DAY, DAY, (), detail=False)))

    def test_memo_survives_module_changes_without_exposing_the_withdrawn_quote(self):
        world = self.world
        world.wish(None, self.wish, response="withdrawn")
        homecare_memos.add(self.db, self.visit, WORDS + "\n" + NOTE, actor=world.actor)
        other = kit.patient(self.db, world.actor)["patient_id"]
        visit = kit.visits.create(self.db, kit.REGISTRY, dict(patient_id=other, visit_date=DAY, kind="core.other",
                                                             staff_id=world.actor), actor=world.actor)
        homecare_memos.add(self.db, visit["visit_id"], WORDS, actor=world.actor)
        for registry in (kit.REGISTRY, Registry([], bundled=kit.REGISTRY.modules), Registry([])):
            item, = self.search(WORDS, group="visits", registry=registry)
            self.assertEqual(item["patient_id"], other)
            self.assertFalse(self.search(WORDS, patient=world.patient, registry=registry))
            if "pharmacy.home_visit" in registry.visit_kind_labels:
                item, = self.search(NOTE, group="visits", registry=registry)
                self.assertNotIn(WORDS, item["excerpt"])

    def test_adopted_profile_and_plan_protect_only_the_restricted_text(self):
        world = self.world
        world.save("care-plan.create", values={"patient_id": world.patient, "policy": "合成計画"})
        self.adopt("profile", "supplies")
        self.adopt("plan", "policy")
        world.wish(None, self.wish, response="withdrawn")
        for registry in (kit.REGISTRY, Registry([], bundled=kit.REGISTRY.modules), Registry([])):
            self.assertFalse(self.search(WORDS, patient=world.patient, registry=registry))
        item, = self.search("合成計画", group="plans")
        self.assertNotIn(WORDS, item["excerpt"])

    def quoted_report(self):
        db, actor = self.db, self.world.actor
        with homecare_store.transaction(db):
            records.confirm_tx(db, kit.REGISTRY, self.key, actor=actor, expected_version=2)
        doc = self.generate_report()
        self.assertEqual(self.adopt("doctor", "key_message"), doc["document_id"])
        return doc["document_id"]

    def save_message(self, key, text):
        with homecare_store.transaction(self.db):
            return documents.save_draft_tx(self.db, kit.REGISTRY, key, {"key_message": text}, actor=self.world.actor,
                                           expected_version=documents.row(self.db, key)["version"])

    def test_withdrawn_quote_in_report_draft(self):
        key = self.quoted_report()
        self.world.wish(None, self.wish, response="withdrawn")
        self.assertFalse(self.search(WORDS, group="reports", actor=self.clerk))
        item, = self.search("合成医院", group="reports", actor=self.clerk)
        self.assertEqual(item["document_id"], key)
        self.assertNotIn(WORDS, item["excerpt"])

    def test_report_search_keeps_the_prefix_of_a_moved_quote_even_after_withdrawal(self):
        key = self.quoted_report()
        prefix = "合成の訪問時刻を調整"
        self.save_message(key, prefix + "\n" + WORDS)
        for withdrawn in (False, True):
            if withdrawn:
                self.world.wish(None, self.wish, response="withdrawn")
            before = self.db.total_changes
            options = dict(group="reports", actor=self.clerk, patient=self.world.patient)
            self.assertFalse(self.search(WORDS, **options))
            item, = self.search(prefix, **options)
            self.assertEqual(item["document_id"], key)
            self.assertIn(prefix, item["excerpt"])
            self.assertNotIn(WORDS, item["excerpt"])
            self.assertEqual(self.db.total_changes, before)
        self.assertEqual(documents.draft_values(documents.row(self.db, key))["key_message"], prefix + "\n" + WORDS)

    def test_ambiguous_report_quote_withholds_only_its_field(self):
        key = self.quoted_report()
        prefix = "合成の追記"
        self.save_message(key, prefix + "\n" + WORDS.replace("の", "の　") + "\n" + WORDS)
        self.assertFalse(self.search(WORDS, group="reports"))
        self.assertFalse(self.search(prefix, group="reports"))
        item, = self.search(NOTE, group="reports")
        self.assertNotIn(WORDS, item["excerpt"])

    def test_report_quote_preserves_its_full_receipt_at_whitespace_boundaries(self):
        for quote in ("　" + WORDS, WORDS + "\n", " " + WORDS + "　"):
            prefix = "合成の追記\n"
            receipt = dict(use_id=7, field="key_message", start=0, end=len(quote),
                           length=len(quote), inserted_digest=spans.digest(quote))
            positions = {7: dict(receipt, offset=len(prefix), removed=False)}
            result = pharmacy_search._searchable_report({"key_message": prefix + quote}, [receipt], positions)
            self.assertEqual(result.get("key_message"), prefix.strip())

    def test_unique_addition_cannot_make_a_repeated_quote_appear_unique(self):
        inserted = WORDS + "\n合成の補足"
        receipt = dict(use_id=8, field="key_message", start=0, end=len(WORDS),
                       length=len(inserted), inserted_digest=spans.digest(inserted))
        positions = {8: dict(receipt, offset=0, removed=False)}
        fields = {"key_message": inserted + "\n" + WORDS, "other": NOTE}
        self.assertEqual(pharmacy_search._searchable_report(fields, [receipt], positions), {"other": NOTE})

    def test_invalid_report_span_cannot_release_the_original_quote(self):
        key = self.quoted_report()
        prefix = "合成の前置き文"
        saved = self.save_message(key, prefix + "\n" + WORDS)
        use = self.db.execute("SELECT use_id FROM pharmacy_hearing_uses WHERE purpose='doctor'").fetchone()[0]
        for span in ([use, 0, 0, spans.digest(""), True], [use, 0, len(prefix), spans.digest(prefix), False], [use]):
            homecare_store.audit(self.db, self.world.actor, "document.save", key, None,
                                 {"version": saved["version"] + 1, "hearing_spans": [span]})
            self.assertFalse(self.search(WORDS, group="reports"))
            self.assertFalse(self.search(prefix, group="reports"))
            item, = self.search(NOTE, group="reports")
            self.assertNotIn(WORDS, item["excerpt"])

    def test_report_positions_are_batched_and_scoped_by_patient_and_document(self):
        def results():
            statements = []
            self.db.set_trace_callback(statements.append)
            try:
                items = self.search("合成の追記", group="reports")
            finally:
                self.db.set_trace_callback(None)
            return {i["document_id"] for i in items}, len(statements)

        patient = self.world.patient
        first = self.quoted_report()
        self.save_message(first, "合成の追記\n" + WORDS)
        ids, count = results()
        self.assertEqual(ids, {first})
        self.world.patient = kit.patient(self.db, self.world.actor)["patient_id"]
        kit.links.link(self.db, self.world.patient, 12, actor=self.world.actor)
        self.world.allowed = {12}
        self.adopt_record()
        second = self.quoted_report()
        self.save_message(second, "別の合成の追記\n" + WORDS)
        self.assertEqual(results(), ({first, second}, count))
        self.assertFalse(self.search(WORDS, group="reports"))
        self.assertFalse(self.search("別の合成の追記", group="reports", patient=patient))
        # A bad receipt in one document must not hide a different patient's result.
        homecare_store.audit(self.db, self.world.actor, "document.save", second, None,
                             {"version": 9, "hearing_spans": [[7]]})
        self.assertEqual(results()[0], {first})
        self.assertFalse(self.search(WORDS, group="reports"))

    def test_missing_module_after_kind_change(self):
        world = self.world
        self.adopt("profile", "supplies")
        world.wish(None, self.wish, response="withdrawn")
        kit.visits.update(self.db, kit.REGISTRY, self.visit, {"kind": "core.other"},
                          expected_version=1, actor=world.actor)
        registry = Registry([])
        self.assertFalse(self.search(WORDS, registry=registry))
        other = kit.patient(self.db, world.actor, profile={"supplies": NOTE})
        visit = kit.visits.create(self.db, kit.REGISTRY, dict(patient_id=world.patient, visit_date=DAY,
                                  kind="core.other", staff_id=world.actor), actor=world.actor)
        homecare_memos.add(self.db, visit["visit_id"], NOTE, actor=world.actor)
        profile, = self.search(NOTE, registry=registry, group="profiles")
        self.assertEqual(profile["patient_id"], other["patient_id"])
        memo, = self.search(NOTE, registry=registry, group="visits")
        self.assertEqual(memo["visit_id"], visit["visit_id"])

    def test_memo_search_is_batched(self):
        def queries():
            statements = []
            self.db.set_trace_callback(statements.append)
            try:
                self.assertFalse(self.search(WORDS, group="visits"))
            finally:
                self.db.set_trace_callback(None)
            return len(statements)

        before = queries()
        for _ in range(12):
            self.world.hear(NOTE)
        self.assertEqual(queries(), before)


class LaterRestriction(SearchCase):
    def test_automatic_copies_in_both_report_forms_before_registration(self):
        world = self.world
        self.visit = kit.visits.create(self.db, kit.REGISTRY, dict(
            patient_id=world.patient, visit_date=DAY, kind="pharmacy.home_visit", status="done",
            staff_id=world.actor), actor=world.actor)["visit_id"]
        homecare_memos.add(self.db, self.visit, WORDS, actor=world.actor)
        with homecare_store.transaction(self.db):
            record = records.create_tx(self.db, dict(visit_id=self.visit, patient_id=world.patient,
                                       consultation=WORDS, patient_specific=NOTE), actor=world.actor)
            key = record["record_id"]
            records.confirm_tx(self.db, kit.REGISTRY, key, actor=world.actor, expected_version=1)
            records.draft_report_tx(self.db, kit.REGISTRY, key, "physician", actor=world.actor)
        self.generate_report()
        self.assertEqual(len(self.search(WORDS, group="reports")), 2)
        fact = self.register()
        wish = world.wish(fact, sharing="internal", purposes=["record"])
        world.wish(None, wish, response="withdrawn")
        self.assertFalse(self.search(WORDS, group="reports"))
        items = self.search(NOTE, group="reports")
        self.assertEqual(len(items), 2)
        for item in items:
            self.assertNotIn(WORDS, item["excerpt"])

    def register(self, kind="memo", *, end=len(WORDS), **extra):
        data = self.world.read("hearings", visit=self.visit, sources="1")
        source = next(s for s in data["sources"] if s["source_kind"] == kind)
        fact = {k: source[k] for k in pharmacy_hearings.ORIGIN}
        fact.update(start=0, end=end, speaker="patient", subject="patient", kind="statement",
                    certainty="direct", observed_on=DAY, purposes=["record", "profile", "plan"], **extra)
        return self.world.save("hearing.save", patient=self.world.patient, visit=self.visit,
                               expected_visit_version=data["visit"]["version"], facts=[fact])["fact_ids"][0]

    def correct_and_withdraw(self, kind="memo", end=len(WORDS), version=1):
        corrected = self.register(kind, end=end, supersedes=self.fact, expected_version=version,
                                  speaker_name="合成本人", reason="発言者名の訂正")
        world = self.world
        wish = world.save("wish.record", patient=world.patient, expected_version=world.read()["revision"],
                          values=dict(response="stated", fact_id=corrected, fact_version=version + 1,
                                      sharing="internal", purposes=["plan"]))["wish_id"]
        world.wish(None, wish, response="withdrawn")

    def test_correction_before_wish_does_not_release_previous_adoptions(self):
        self.adopt_before_correction(append=False)

    def test_new_memo_version_keeps_previous_adoptions_private(self):
        self.adopt_before_correction(append=True)

    def adopt_before_correction(self, *, append):
        world = self.world
        self.fact = world.hear(WORDS, purposes=["record", "profile", "plan"])
        self.visit = self.db.execute("SELECT visit_id FROM pharmacy_hearing_facts WHERE fact_id=?",
                                     (self.fact,)).fetchone()[0]
        world.save("care-plan.create", values={"patient_id": world.patient, "policy": NOTE})
        self.adopt("profile", "supplies")
        self.adopt("plan", "policy")
        if append:
            homecare_memos.add(self.db, self.visit, WORDS + "\n合成の追記", actor=world.actor)
        self.correct_and_withdraw()
        self.assertFalse(self.search(WORDS))
        item, = self.search(NOTE, group="plans")
        self.assertNotIn(WORDS, item["excerpt"])

    def test_multiple_corrections_leave_another_visit_searchable(self):
        world = self.world
        self.fact = world.hear(WORDS, purposes=["profile", "plan"])
        self.visit = self.db.execute("SELECT visit_id FROM pharmacy_hearing_facts WHERE fact_id=?",
                                     (self.fact,)).fetchone()[0]
        self.adopt("profile", "supplies")
        homecare_memos.add(self.db, self.visit, WORDS + "\n" + NOTE, actor=world.actor)
        self.fact = self.register(supersedes=self.fact, expected_version=1, reason="合成の追記")
        self.correct_and_withdraw(version=2)
        world.hear(WORDS)
        item, = self.search(WORDS, actor=self.clerk)
        self.assertEqual(item["source"], "visits")
        self.assertNotEqual(item["visit_id"], self.visit)

    def test_partial_record_adoption_before_correction(self):
        self.check_record_after_correction("memo", WORDS + "を伝えた")

    def test_contact_record_adoption_before_correction(self):
        self.check_record_after_correction("contact", WORDS)

    def check_record_after_correction(self, kind, text):
        world = self.world
        self.visit = kit.visits.create(self.db, kit.REGISTRY, dict(
            patient_id=world.patient, visit_date=DAY, kind="pharmacy.home_visit", staff_id=world.actor,
            status="planned" if kind == "contact" else "done"), actor=world.actor)["visit_id"]
        if kind == "memo":
            homecare_memos.add(self.db, self.visit, text, actor=world.actor)
        else:
            homecare_api.write(self.db, "visit-contact.record", dict(
                actor=world.actor, visit=self.visit, expected_version=1, values=dict(
                    recipient_kind="patient", recipient_id=world.patient, channel="phone", direction="out",
                    result="reached", decision="confirmed", contacted_at=DAY + "T09:00", memo=text)),
                **world._context(world.actor))
            kit.visits.update(self.db, kit.REGISTRY, self.visit, {"status": "done"},
                              expected_version=kit.visits.visit(self.db, self.visit)["version"], actor=world.actor)
        self.fact = self.register(kind, end=len(text))
        key = self.adopt("record", "consultation")
        with homecare_store.transaction(self.db):
            values = records._snapshot(records._record(self.db, key)) | {"patient_specific": NOTE}
            records.update_tx(self.db, key, values, actor=world.actor, expected_version=1)
            records.confirm_tx(self.db, kit.REGISTRY, key, actor=world.actor, expected_version=2)
        self.correct_and_withdraw(kind, len(text))
        self.assertEqual(records._record(self.db, key)["consultation"], WORDS)
        with self.subTest(path="search"):
            self.assertFalse(self.search(WORDS, actor=self.clerk, group="records"))
        with self.subTest(path="excerpt"):
            item, = self.search(NOTE, actor=self.clerk, group="records")
            self.assertNotIn(WORDS, item["excerpt"])
        for detail, position in ((False, ()), (True, (DAY, key, 0))):
            with self.subTest(detail=detail):
                row, = pharmacy_evidence.rows(self.db, world.patient, "records", DAY, DAY, position, detail=detail)
                self.assertNotIn(WORDS, str(row))
                self.assertIn(NOTE, str(row))


class CoreSearch(unittest.TestCase):
    def test_fresh_core_ledger_preserves_memos_with_or_without_bundled_modules(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        registry = Registry([])
        db = self.enterContext(closing(homecare_store.connect(folder / "core.db", registry.modules)))
        actor = kit.records.create(db, "staff", {"name": "合成事務", "qualifications": ["core.clerk"]},
                                   actor=None, registry=registry)["staff_id"]
        patient = kit.records.create(db, "patient", {"name": "合成患者", "phone": "0"}, actor=actor, registry=registry)["patient_id"]
        visit = kit.visits.create(db, registry, dict(patient_id=patient, visit_date=DAY, kind="core.other",
                                                    staff_id=actor), actor=actor)
        homecare_memos.add(db, visit["visit_id"], WORDS, actor=actor)
        for modules in (registry, Registry([], bundled=kit.REGISTRY.modules)):
            results = care_search.Results(WORDS, group="visits")
            homecare_search.LedgerSearch(db, results, registry=modules, allowed=None, actor=actor,
                                         patients=None, projects=None).run()
            item, = results.response()["items"]
            self.assertIn(WORDS, item["excerpt"])
