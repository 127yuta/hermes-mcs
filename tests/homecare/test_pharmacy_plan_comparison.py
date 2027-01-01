"""計画の改訂・現況・出力記録を別々に照合する合成試験（#1583）。"""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import homecare_api
import homecare_precheck as precheck
import homecare_coverages as coverages
import homecare_records
import homecare_settings
import homecare_profiles as profiles
import homecare_store as store
import homecare_team as team
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api as api
import pharmacy_care_plans as plans
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records
from homecare_document_contract import ContractError
from rx_testkit import line


class CarePlanComparison(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = kit.connect(Path(temp.name) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.pid = kit.staff_and_patient(self.db)
        self.enterContext(patch("pharmacy_report_review.recogniser", return_value=None))
        self.enterContext(patch("homecare_visits.site_today", return_value="2026-12-27"))
        with store.transaction(self.db):
            row = plans.create_tx(self.db, {"patient_id": self.pid, "management": "合成の薬箱",
                                            "guidance": "朝の説明", "instructed_by": "合成 医師"}, actor=self.actor)
            self.plan = row["plan_id"]
            plans.confirm_tx(self.db, kit.REGISTRY, self.plan, expected_version=1, actor=self.actor)
        self.target = {"id": self.plan, "patient": self.pid, "expected_version": 2}

    def read(self, route, **params):
        return api.read(self.db, "care-plan-" + route, params, registry=kit.REGISTRY)

    def write(self, action, **body):
        return api.write(self.db, "care-plan." + action, body, actor=self.actor, registry=kit.REGISTRY)["record"]

    def preview(self, version=2, draft="0"):
        doc = self.read("document", patient_id=self.pid, plan_id=self.plan, version=version, draft=draft)["document"]
        self.assertEqual(doc["review"]["digest"], doc["digest"])
        self.assertEqual(bool(doc["watermark"]), draft == "1")
        return dict(patient=self.pid, plan_id=self.plan, expected_actor=self.actor, expected_version=version,
                    draft=draft == "1", expected_digest=doc["digest"], expected_check=doc["review"]["digest"],
                    issue_key=doc["issue_key"])

    def issue(self, request):
        return api.write(self.db, "care-plan-document.issue", request, actor=self.actor, registry=kit.REGISTRY)["document"]

    def prescription(self, day):
        return prescriptions.create(self.db, {"patient_id": self.pid, "issued_on": f"2026-11-{day:02d}",
                                              "lines": [line(f"合成薬{day}", days=14)]}, actor=self.actor)

    def test_history_is_separate_from_current_materials(self):
        for day in range(1, 7):
            self.prescription(day)
        with store.transaction(self.db):
            profiles.save_tx(self.db, self.pid, {"received_date": "2026-09-30"}, actor=self.actor, registry=kit.REGISTRY)
        team.assign(self.db, kit.REGISTRY, self.pid, self.actor, "pharmacy.primary_pharmacist",
                    expected_assignments=[], actor=self.actor)
        self.write("revise", **self.target, values={"management": "合成の新しい管理方法"}, reviewed_fields=["management"])
        before = self.db.total_changes
        query = {"patient_id": self.pid, "id": self.plan, "version": 3}
        meta, = self.read("revisions", **query)["revisions"]
        self.assertNotIn("fields", meta)
        data = self.read("revisions", **query, revision_id=meta["revision_id"])
        self.assertEqual(data["revision"]["fields"]["management"], "合成の薬箱")
        self.assertFalse(data["outputs"])
        current = self.read("materials", patient=self.pid, summary="review")["materials"]
        self.assertNotIn("draft", current)
        self.assertNotIn("plan", current)
        self.assertEqual(set(current["prescriptions"][0]["lines"][0]), {"drug_name"})
        self.assertEqual(current["as_of"], "2026-12-27")
        self.assertEqual(current["dates"], dict(received="2026-09-30", review=None, first_visit=None, next_visit=None))
        self.assertEqual([rx["issued_on"] for rx in current["prescriptions"]],
                         [f"2026-11-0{i}" for i in range(6, 1, -1)])
        self.assertEqual(current["pharmacists"][0]["staff_id"], self.actor)
        self.assertEqual(self.db.total_changes, before)

    def test_revision_requires_an_explicit_review(self):
        for body in ({}, {"reviewed_fields": None}, {"reviewed_fields": []}):
            with self.subTest(body=body), self.assertRaisesRegex(store.Conflict, "version_conflict"):
                self.write("revise", **self.target, values={"guidance": "合成の変更"}, **body)
            self.assertEqual(plans.versioned(self.db, self.plan, 2)["status"], "confirmed")

    def test_only_reviewed_fields_change(self):
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.write("revise", **{**self.target, "patient": self.pid + 1}, values={"guidance": ""})
        with self.assertRaises(store.Conflict):
            self.write("revise", **self.target, values={"guidance": "", "management": "未確認の変更"},
                       reviewed_fields=["guidance"])
        draft = self.write("revise", **self.target, values={"guidance": "", "management": "合成の薬箱"},
                           reviewed_fields=["guidance"])
        self.assertEqual(draft["management"], "合成の薬箱")
        self.assertEqual(draft["guidance"], "")
        with self.assertRaises(store.Conflict):
            self.write("revise", **self.target, values={"management": "他の案"}, reviewed_fields=["management"])
        draft = self.write("update", **{**self.target, "expected_version": 3}, values={"frequency": "月1回"})
        self.assertEqual(draft["instructed_by"], "合成 医師")
        self.assertEqual(self.issue(self.preview(4, "1"))["watermark"], "下書き")
        self.write("confirm", **{**self.target, "expected_version": 4})
        with self.assertRaises(store.Conflict):
            self.write("confirm", **{**self.target, "expected_version": 4})
        self.assertEqual([r["version"] for r in plans.revisions(self.db, self.plan)], [2, 5])

    def test_material_identity_checked_even_if_printed_text_did_not_change(self):
        values = {"patient_id": self.pid, "kind": "medical", "started_on": "2026-01-01",
                  "confirmed_on": "2026-01-02", "confirmed_method": "card"}
        coverage = coverages.create(self.db, values, actor=self.actor)
        request = self.preview()
        coverages.update(self.db, coverage["coverage_id"], {**values, "confirmed_method": "online"},
                         expected_version=1, actor=self.actor)
        with self.assertRaises(store.Conflict):
            self.issue(request)
        request = self.preview()
        team.assign(self.db, kit.REGISTRY, self.pid, self.actor, "pharmacy.primary_pharmacist",
                    expected_assignments=[], actor=self.actor)
        with self.assertRaises(store.Conflict):
            self.issue(request)
        request = self.preview()
        self.prescription(6)
        with self.assertRaises(store.Conflict):
            self.issue(request)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 0)

    def test_issue_receipt_is_bound_to_actor_patient_plan_and_review(self):
        request = self.preview()
        query = dict(patient_id=self.pid, plan_id=self.plan, version=2, actor=self.actor, issue_key=request["issue_key"])
        self.assertIsNone(self.read("document", **query)["receipt"])
        for change in ({"expected_actor": self.actor + 1}, {"expected_check": "0" * 64}):
            with self.assertRaises(store.Conflict):
                self.issue({**request, **change})
        event = self.issue(request)["output_id"]
        self.assertEqual(self.read("document", **query)["receipt"]["output_id"], event)
        with self.assertRaises(store.Conflict):
            self.read("document", **{**query, "actor": self.actor + 1})
        self.assertEqual(self.issue(request)["output_id"], event)
        scope, = self.db.execute("SELECT scope_json FROM output_events").fetchall()
        self.assertNotIn("合成の薬箱", scope[0])
        self.assertEqual(json.loads(scope[0])["issue_key"], request["issue_key"])
        self.write("revise", **self.target, values={"management": "改訂"}, reviewed_fields=["management"])
        self.assertEqual(self.read("document", **query)["receipt"]["output_id"], event)
        revision, = plans.revisions(self.db, self.plan)
        data = self.read("revisions", patient_id=self.pid, id=self.plan, version=3, revision_id=revision["revision_id"])
        self.assertEqual([row["output_id"] for row in data["outputs"]], [event])

    def test_print_rechecks_the_issuer_and_launch_even_when_paper_is_unchanged(self):
        issuer = kit.staff(self.db, self.actor, codes=("pharmacy.pharmacist",))
        actor = issuer["staff_id"]
        normal = {"staff_id": None, "resident": False, "auth_method": "none"}
        session = {"staff_id": actor, "resident": True, "auth_method": "session"}
        body = dict(self.preview(), actor=actor, expected_actor=actor)
        paper = homecare_api.write(self.db, "pharmacy/care-plan-document.issue", body,
                                   registry=kit.REGISTRY, allowed=None, actor_context=normal)["document"]
        query = dict(patient_id=self.pid, plan_id=self.plan, version=2, draft="0")

        def read(launch, **params):
            return homecare_api.read(self.db, "pharmacy/care-plan-document", {**query, **params},
                                     registry=kit.REGISTRY, actor_context=launch)

        changes = self.db.total_changes
        for launch in (normal, session):
            allowed = read(launch, print_actor=str(actor))
            self.assertEqual(allowed["print_actor"], actor)
            self.assertEqual(allowed["document"]["digest"], paper["digest"])
        with self.assertRaisesRegex(ValueError, "actor_required"):
            read(session, print_actor=self.actor)
        with self.assertRaisesRegex(ValueError, "bad_request"):
            read(session, print_actor=actor, issue_key=body["issue_key"])
        self.assertEqual(self.db.total_changes, changes)

        with store.transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                dict(key="core.security.normal_mode_write_level", value="read_only", expected_version=0)],
                reason="合成の閲覧制限", admin=True, resident=True)
        with self.assertRaisesRegex(ValueError, "auth_required"):
            read(normal, print_actor=actor)
        self.assertEqual(read(session, print_actor=actor)["print_actor"], actor)
        homecare_records.update(self.db, "staff", actor, {"active": False}, expected_version=issuer["version"],
                                actor=self.actor, registry=kit.REGISTRY)
        with self.assertRaisesRegex(ValueError, "actor_required"):
            read(session, print_actor=actor)
        preview = read(normal)
        self.assertNotIn("print_actor", preview)
        self.assertEqual(preview["document"]["digest"], paper["digest"])
        receipt = read(normal, actor=actor, issue_key=body["issue_key"])
        self.assertEqual(receipt["receipt"]["output_id"], paper["output_id"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 1)

    def test_incomplete_legacy_preview_cannot_issue_even_with_one_plan(self):
        request = self.preview()
        for missing in (("issue_key", "expected_actor", "expected_check"), ("issue_key", "expected_actor"),
                        ("issue_key",), ("expected_actor",), ("expected_check",)):
            with self.subTest(missing=missing):
                old = {key: value for key, value in request.items() if key not in missing}
                for _ in range(2):
                    with self.assertRaisesRegex(store.Conflict, "version_conflict"):
                        self.issue(old)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 0)
        first = self.issue(request)
        self.assertEqual(self.issue(request), first)
        self.assertNotEqual(self.issue(self.preview()), first)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 2)

    def test_mismatched_prescription_date_needs_its_own_answer(self):
        self.prescription(1)
        self.write("revise", **self.target, values={"guidance": "処方日 11月5日"}, reviewed_fields=["guidance"])
        request = self.preview(3, "1")
        with patch.dict(precheck.OUTPUT_DECLARATIONS):
            precheck.OUTPUT_DECLARATIONS.pop("care-plan-document", None)
            with self.assertRaisesRegex(ValueError, "unknown_output_kind"):
                self.preview(3, "1")
        with self.assertRaisesRegex(ContractError, "check_required"):
            self.issue(request)
        for checked in ({"kinds": []}, {"kinds": ["drug"]}, {"kinds": ["date", "party"]},
                        {"kinds": ["date", "date"]}, {"kinds": ["date"], "rows": {"extra": "yes"}}):
            with self.subTest(checked=checked), self.assertRaisesRegex(ContractError, "check_required"):
                self.issue({**request, "checked": checked})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 0)
        self.issue({**request, "checked": {"kinds": ["date"]}})
        scope = json.loads(self.db.execute("SELECT scope_json FROM output_events").fetchone()[0])
        self.assertEqual(scope["review"]["ok"], ["date"])

    def test_ambiguous_legacy_tab_or_invalid_key_cannot_issue(self):
        request = self.preview()
        with store.transaction(self.db):
            second = plans.create_tx(self.db, {"patient_id": self.pid}, actor=self.actor)
            plans.confirm_tx(self.db, kit.REGISTRY, second["plan_id"], expected_version=1, actor=self.actor)
        with self.assertRaises(store.Conflict):
            self.issue({"patient": self.pid, "draft": True})
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.issue({**request, "issue_key": "invalid"})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 0)

    def test_previous_answer_cannot_survive_disappearing_issue(self):
        self.prescription(1)
        self.write("revise", **self.target, values={"guidance": "処方日 11月5日"}, reviewed_fields=["guidance"])
        old = self.preview(3, "1")
        self.prescription(5)
        fresh = self.preview(3, "1")
        self.assertNotEqual(old["expected_check"], fresh["expected_check"])
        with self.assertRaises(store.Conflict):
            self.issue({**fresh, "expected_check": old["expected_check"], "checked": {"kinds": ["date"]}})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 0)
        self.issue(fresh)

    def test_review_uses_site_calendar_and_current_confirmation(self):
        for confirmed, due, first, last, overdue in (
                ("2028-01-31", "2028-02-29", "2028-02-21", "2028-02-22", "2028-03-01"),
                ("2027-01-31", "2027-02-28", "2027-02-20", "2027-02-21", "2027-03-01")):
            stamp = datetime.fromisoformat(confirmed + "T00:15:00+09:00").timestamp()
            self.db.execute("UPDATE pharmacy_care_plans SET confirmed_at=? WHERE plan_id=?", (stamp, self.plan))
            for day, state, days in ((first, "current", 8), (last, "due_soon", 7),
                                     (due, "due_soon", 0), (overdue, "overdue", -1)):
                with self.subTest(day=day):
                    result = plans.review_status(self.db, self.pid, as_of=day)
                    self.assertEqual((result["state"], result["deadline"], result["days"]), (state, due, days))
        self.write("revise", **self.target, values={"guidance": "変更"}, reviewed_fields=["guidance"])
        self.assertIsNone(plans.current(self.db, self.pid))
        self.assertEqual(plans.review_status(self.db, self.pid)["state"], "draft_open")

    def make_record(self, day):
        with store.transaction(self.db):
            visit = visits.create_tx(self.db, kit.REGISTRY, {
                "patient_id": self.pid, "staff_id": self.actor, "kind": "pharmacy.home_visit",
                "visit_date": f"2026-01-{day:02d}", "status": "done",
            }, actor=self.actor)
            row = records.create_tx(self.db, {"patient_id": self.pid, "visit_id": visit["visit_id"],
                                              "patient_specific": "合成の状況", "guidance": f"合成{day}"}, actor=self.actor)
            return records.confirm_tx(self.db, kit.REGISTRY, row["record_id"],
                                      expected_version=row["version"], actor=self.actor)

    def test_selected_draft_late_visit_correction_and_coverage_change(self):
        # #1415 第5場面。同じ患者に複数の計画があり、対象を見直すと別の確定計画が直近になる。
        with store.transaction(self.db):
            other = plans.create_tx(self.db, {"patient_id": self.pid, "management": "別の計画"}, actor=self.actor)
            plans.confirm_tx(self.db, kit.REGISTRY, other["plan_id"], expected_version=1, actor=self.actor)
        self.write("revise", **self.target, values={"management": "確定済みの方法"}, reviewed_fields=["management"])
        self.write("confirm", **{**self.target, "expected_version": 3})
        self.assertEqual(plans.current(self.db, self.pid)["plan_id"], self.plan)
        earlier = self.make_record(15)
        draft = self.write("revise", **{**self.target, "expected_version": 4}, values={"management": "新しい案"}, reviewed_fields=["management"])
        self.assertEqual(draft["plan_id"], self.plan)
        self.assertEqual(plans.current(self.db, self.pid)["plan_id"], other["plan_id"])
        with store.transaction(self.db):
            records.correct_tx(self.db, earlier["record_id"], {"patient_specific": "合成の状況", "guidance": "訂正"},
                               reason="合成の訂正", expected_version=earlier["version"], actor=self.actor)
        late = self.make_record(4)
        request = self.preview(5, "1")
        coverages.create(self.db, {"patient_id": self.pid, "kind": "care", "started_on": "2026-01-01",
                                    "confirmed_on": "2026-01-02", "confirmed_method": "card"}, actor=self.actor)
        query = {"patient_id": self.pid, "id": self.plan, "version": 5}
        before = self.db.total_changes
        review = self.read("review", **query)
        self.assertEqual(review["base"]["management"], "新しい案")
        item, = review["record_highlights"]
        self.assertEqual((item["record_id"], item["visit_id"], item["visit_date"]),
                         (late["record_id"], late["visit_id"], "2026-01-04"))
        meta = self.read("revisions", **query)["revisions"][-1]
        with self.assertRaises(store.Conflict):
            self.read("revisions", **{**query, "version": meta["version"]}, revision_id=meta["revision_id"])
        past = self.read("revisions", **query, revision_id=meta["revision_id"])
        self.assertEqual(past["revision"]["fields"]["management"], "確定済みの方法")
        self.assertEqual(self.db.total_changes, before)
        with self.assertRaises(store.Conflict):
            self.issue(request)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 0)
        paper = self.issue(self.preview(5, "1"))
        self.assertEqual(paper["plan_id"], self.plan)
        self.assertIn("新しい案", paper["html"])
        self.assertIn("介護保険", paper["html"])
        self.assertNotIn("別の計画", paper["html"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0], 1)

    def test_lost_scope_refuses_history_current_materials_issue_and_lookup(self):
        request = self.preview()
        meta, = plans.revisions(self.db, self.plan)
        routes = (
            ("care-plan-revisions", {"id": self.plan, "version": 2, "patient_id": self.pid,
                                     "revision_id": meta["revision_id"]}),
            ("care-plan-materials", {"patient": self.pid, "summary": "review"}),
            ("care-plan-document", {"plan_id": self.plan, "version": 2, "patient_id": self.pid,
                                    "actor": self.actor, "issue_key": request["issue_key"]}),
        )
        before = self.db.total_changes
        for route, params in routes:
            with self.subTest(route=route), self.assertRaisesRegex(ValueError, "project_not_allowed"):
                api.read(self.db, route, params, registry=kit.REGISTRY, allowed=set())
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            api.write(self.db, "care-plan-document.issue", request, actor=self.actor, registry=kit.REGISTRY, allowed=set())
        self.assertEqual(self.db.total_changes, before)
