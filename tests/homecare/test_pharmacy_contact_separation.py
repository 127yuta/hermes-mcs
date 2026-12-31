"""緊急文書と在宅協力薬局の初回交付文書を別々に追う合成試験（#1344）。"""
from contextlib import closing
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import homecare_api
import homecare_links
import homecare_settings
import homecare_statistics
import homecare_store
import homecare_testkit as kit
import office_report
import pharmacy_cooperation as cooperation
import pharmacy_requirements as requirements
import pharmacy_settings
import pharmacy_statistics


class ContactSeparation(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(folder) / "synthetic.db")))
        self.actor = kit.first_staff(self.db, admin=True)["staff_id"]

    def write(self, action, *, allowed=None, **body):
        return homecare_api.write(self.db, action, {"actor": self.actor, **body},
                                  registry=kit.REGISTRY, allowed=allowed)["record"]

    def read(self, route, *, allowed=None, **params):
        return homecare_api.read(self.db, "pharmacy/" + route, params, registry=kit.REGISTRY, allowed=allowed)

    def enroll(self, status="active", **values):
        pid = kit.patient(self.db, self.actor)["patient_id"]
        self.write("pharmacy/cooperation/enrollment.save", values={
            "patient_id": pid, "status": status, "contracted": True, "patient_explained": True,
            "professions_explained": True, **values})
        return pid

    def deliver(self, pid):
        return self.write("delivered-document.record", values={
            "patient_id": pid, "doc_kind": pharmacy_settings.CONTACT_DOC_KIND, "delivered_on": "2025-01-01"})

    def test_office_counts_match_enrollment_rows_and_scoped_details(self):
        plan = self.enroll()
        self.write("pharmacy/care-plan.create", values={"patient_id": plan, "emergency_doc_on": "2025-01-02"})
        common = self.enroll("preparing")
        self.deliver(common)
        initial = self.enroll(initial_document_delivered=True)
        both = self.enroll(initial_document_delivered_on="2025-01-03")
        self.deliver(both)
        neither = self.enroll()
        self.enroll("suspended")
        self.enroll("ended")
        homecare_links.link(self.db, plan, 11, actor=self.actor)
        before = self.db.total_changes
        rows = self.read("cooperation/enrollments")["items"]
        missing = {r["patient_id"] for r in rows
                   if r["status"] in ("active", "preparing") and not r["contact_document_recorded"]}
        self.assertEqual(missing, {plan, common, neither})
        self.assertEqual(homecare_statistics.office_counts(self.db, kit.REGISTRY)["coop_doc"], len(missing))
        report = office_report.Report((date(2025, 1, 1), date(2025, 1, 31)), "", 0)
        pharmacy_statistics.cooperation(report, self.db)
        current = {label: value for label, value, _ in report.sections["協力薬局・現在"]}
        self.assertEqual(current["契約・説明・文書が揃う登録"], 2)
        self.assertEqual(current["登録のうち手続き完了率"], 50)
        for pid, source in ((plan, "care_plan"), (common, "delivered_documents"), (initial, ""),
                            (both, "delivered_documents"), (neither, "")):
            with self.subTest(pid=pid):
                detail = self.read("cooperation/enrollment", patient=pid)
                self.assertEqual(bool(detail["record"]["initial_document_delivered"]), pid in (initial, both))
                doc = detail["contact_document"]
                self.assertEqual(doc["source"], source)
                self.assertEqual(doc, self.read("care-plans", patient_id=pid)["contact_document"])
                self.assertEqual(doc, self.read("previsit-sheet", patient=pid, part="primary")["sheet"]["contact_document"])
                check = self.read("requirements", patient=pid, month="2025-01")["requirements"]
                self.assertEqual(doc, check["contact_document"])
        visible, = self.read("cooperation/enrollments", allowed={11})["items"]
        self.assertEqual((visible["patient_id"], visible["contact_document_recorded"]), (plan, 0))
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read("cooperation/enrollment", patient=both, allowed={11})
        self.assertEqual(self.db.total_changes, before)

    def test_only_the_common_ledger_can_supply_the_method_and_template(self):
        pid = self.enroll(initial_document_delivered_on="2025-01-01")
        self.write("pharmacy/care-plan.create", values={"patient_id": pid, "emergency_doc_on": "2025-01-02"})
        kind = pharmacy_settings.CONTACT_DOC_KIND

        def check(source, status, method="", label=""):
            before = self.db.total_changes
            info = self.read("cooperation/enrollment", patient=pid)
            doc = info["contact_document"]
            self.assertEqual(info["record"]["initial_document_delivered_on"], "2025-01-01")
            self.assertEqual((doc["source"], doc["status"], doc["method"], doc["method_label"]),
                             (source, status, method, label))
            if source == "care_plan":
                self.assertEqual((doc["delivery_id"], doc["delivered_version"], doc["delivered_on"]),
                                 (None, 0, "2025-01-02"))
            self.assertEqual(self.read("care-plans", patient_id=pid)["contact_document"], doc)
            self.assertEqual(self.read("requirements", patient=pid, month="2025-01")["requirements"]["contact_document"], doc)
            self.assertEqual(self.read("previsit-sheet", patient=pid, part="primary")["sheet"]["contact_document"], doc)
            self.assertEqual(self.db.total_changes, before)
            return doc["delivery_id"]

        check("care_plan", "delivered")
        with homecare_store.transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": "pharmacy.cooperation.default_backup_pharmacy_phone", "value": "0000000000",
                 "expected_version": 0}], reason="合成の変更", admin=True, resident=True)
        check("care_plan", "redelivery_candidate")
        self.assertEqual(homecare_api.read(self.db, "delivered-documents.redelivery", {"doc_kind": kind},
                                           registry=kit.REGISTRY, allowed=None)["items"], [])
        postal = self.write("delivered-document.record", values={
            "patient_id": pid, "doc_kind": kind, "delivered_on": "2025-01-03", "method": "mail"})
        self.assertEqual(check("delivered_documents", "delivered", "mail", "郵送"), postal["delivery_id"])
        second = self.deliver(pid)
        self.write("delivered-document.reverse", id=second["delivery_id"])
        self.assertEqual(check("delivered_documents", "delivered", "mail", "郵送"), postal["delivery_id"])
        self.write("delivered-document.reverse", id=postal["delivery_id"])
        check("care_plan", "redelivery_candidate")
        self.db.execute("UPDATE homecare_settings SET value_json='200000' WHERE key=?",
                        (pharmacy_settings.CONTACT_DOC_VERSION_KEY,))
        check("care_plan", "version_unknown")

    def test_corrections_and_reversal_change_only_their_own_document(self):
        pid = self.enroll(initial_document_delivered_on="2025-01-03")
        plan = self.write("pharmacy/care-plan.create", values={"patient_id": pid, "emergency_doc_on": "2025-01-02"})
        delivery = self.deliver(pid)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.write("delivered-document.reverse", id=delivery["delivery_id"], allowed=set())
        self.write("pharmacy/cooperation/enrollment.save", expected_version=1, values={
            "patient_id": pid, "initial_document_delivered": False, "initial_document_delivered_on": None})
        self.assertEqual(self.read("cooperation/enrollment", patient=pid)["contact_document"]["delivery_id"],
                         delivery["delivery_id"])
        self.assertEqual(cooperation.enrollment_for_sheet(self.db, pid)["contact_document_recorded"], 0)
        self.write("pharmacy/care-plan.update", id=plan["plan_id"], expected_version=1,
                   values={"emergency_doc_on": "2025-01-04"})
        self.write("delivered-document.reverse", id=delivery["delivery_id"])
        fallback = self.read("cooperation/enrollment", patient=pid)["contact_document"]
        self.assertEqual((fallback["source"], fallback["delivered_on"]), ("care_plan", "2025-01-04"))
        saved = self.write("pharmacy/cooperation/enrollment.save", expected_version=2, values={
            "patient_id": pid, "initial_document_delivered_on": "2025-01-05"})
        self.write("pharmacy/care-plan.update", id=plan["plan_id"], expected_version=2, values={"emergency_doc_on": ""})
        detail = self.read("cooperation/enrollment", patient=pid)
        self.assertEqual(detail["record"], saved)
        self.assertEqual(detail["contact_document"]["source"], "")
        self.assertEqual(homecare_statistics.office_counts(self.db, kit.REGISTRY)["coop_doc"], 0)
        changes = self.db.execute("SELECT before_json,after_json FROM audit_events "
                                  "WHERE kind='pharmacy.cooperation.enrollment.update' ORDER BY event_id").fetchall()
        removed, corrected = [(json.loads(before), json.loads(after)) for before, after in changes]
        self.assertEqual(removed[0]["initial_document_delivered_on"], "2025-01-03")
        self.assertIsNone(removed[1]["initial_document_delivered_on"])
        self.assertEqual(corrected, (removed[1], saved))
        self.assertNotIn("contact_document_recorded", saved)
        reversal, = self.db.execute("SELECT after_json FROM audit_events WHERE kind='delivered_document.reverse'")
        self.assertEqual(json.loads(reversal[0])["reverses"], delivery["delivery_id"])


class LegacyContactSeparation(unittest.TestCase):
    def test_flag_only_ledger_before_and_after_upgrade(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder / "synthetic.db"
        pharmacy = kit.through(kit.REGISTRY.modules[1], "cooperation", folder / "pharmacy-0014")
        with closing(homecare_store.connect(path, [kit.REGISTRY.modules[0], pharmacy])) as db:
            actor, initial = kit.staff_and_patient(db)
            plan = kit.patient(db, actor)["patient_id"]
            for pid in (initial, plan):
                kit.old_row(db, "pharmacy_cooperation_enrollments", patient_id=pid, status="active",
                            initial_document_delivered=int(pid == initial))
            kit.old_row(db, "pharmacy_care_plans", patient_id=plan, emergency_doc_on="2025-01-02")
            self.check_documents(db, initial, plan)
        with closing(homecare_store.connect(path, kit.REGISTRY.modules)) as db:
            self.check_documents(db, initial, plan)
            self.assertIsNone(cooperation.enrollment_of(db, initial)["initial_document_delivered_on"])

    def check_documents(self, db, initial, plan):
        self.assertEqual(homecare_statistics.office_counts(db, kit.REGISTRY)["coop_doc"], 1)
        for pid, recorded, source in ((initial, 1, ""), (plan, 0, "care_plan")):
            self.assertEqual(cooperation.enrollment_for_sheet(db, pid)["contact_document_recorded"], recorded)
            self.assertEqual(requirements.contact_document_status(db, kit.REGISTRY, pid)["source"], source)
