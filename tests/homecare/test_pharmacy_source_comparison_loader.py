"""合成の処方・照会・手帳を使い、根拠比較の公開範囲と失効を確かめる。"""
from types import SimpleNamespace
from unittest import TestCase

import homecare_api
import homecare_auth
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
import pharmacy_source_comparison_loader as loader
import test_pharmacy_residual_dispensing as dispensing
import test_pharmacy_residual_reconciliation as reconciliation


def _days(row):
    return {entry["role"]: entry["value"] for entry in row["evidence"] if entry["field"] == "days"}


class SourceComparisonLoaderTest(TestCase):
    def setUp(self):
        case = self.case = dispensing.ResidualDispensing()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.ctx = SimpleNamespace(allowed={11}, actor_context={"auth_method": "session", "staff_id": case.actor})

    def read(self, pid, **params):
        db = self.case.db
        query = {"part": "source-comparison", "patient": str(self.case.patient), "id": str(pid), "version": "1"}
        changes = db.total_changes
        try:
            with homecare_auth.bounded("read_only"):
                return homecare_api.read(db, "pharmacy/prescriptions", query | params, registry=kit.REGISTRY,
                                         actor_context=self.ctx.actor_context, allowed=self.ctx.allowed)
        finally:
            self.assertEqual(db.total_changes, changes)

    def test_late_notebook_invalidates_revision_without_overwriting_paper_or_saved_days(self):
        drug = dispensing._drug(days=21)
        paper = {"residual_instruction": "inquiry", "lines": [
            {"drug_name": drug["drug_name"], "drug_code": drug["drug_code"], "days": 28, "rp_no": 1,
             "origin_position": 1, "origin_key": "1:1"}]}
        pid = self.case.issue(drug, paper_origin=paper, note="合成の非公開備考")
        first = self.read(pid, actor=str(self.case.actor))
        self.assertEqual(first, self.read(pid, revision=first["revision"]))
        self.assertEqual((first["patient_id"], first["prescription_id"], first["version"]), (self.case.patient, pid, 1))
        self.assertEqual((first["unlisted_status"], first["unlisted"]), ("unfetched", []))
        self.assertNotIn("合成の非公開備考", str(first))
        self.assertEqual(_days(first["rows"][0]), {"paper_qr": 28, "original": 28, "saved": 21, "proposal": 21})
        self.assertIn("実績記録なし", first["rows"][0]["summary"])
        self.case.link(pid)
        with self.assertRaises(Conflict):
            self.read(pid, revision=first["revision"])
        latest = self.read(pid)
        self.assertNotEqual(first["revision"], latest["revision"])
        self.assertEqual(_days(latest["rows"][0]), {**_days(first["rows"][0]), "notebook_actual": 20})
        self.assertEqual("日数 原指示28日分→保存版21日分（電子お薬手帳の調剤記録20日分・交付実績は未確認）",
                         latest["rows"][0]["summary"])
        self.assertNotIn("actual", _days(latest["rows"][0]))
        self.assertNotIn("read_source_id", str(latest))

    def test_unresolved_answer_keeps_the_proposal_unconfirmed_but_retains_the_record(self):
        a, b = dispensing._drug(), dispensing._drug(2, rp=2)
        paper = {"residual_instruction": "inquiry", "lines": [
            {"drug_name": drug["drug_name"], "drug_code": drug["drug_code"], "days": 28, "rp_no": n,
             "origin_position": n, "origin_key": f"{n}:1"} for n, drug in enumerate((a, b), 1)]}
        pid = self.case.issue(a, b, paper_origin=paper)
        self.case.answered(pid, a["drug_name"])
        edit = {"lines": [dispensing._drug(days=7), b], "paper_origin": paper, "prep_groups": [], "mixes": []}
        preview = prescriptions.draft(self.case.db, edit, prescription_id=pid, expected_version=1)
        updated = prescriptions.update(self.case.db, pid, edit, expected_version=1, actor=self.case.actor,
                                       expected_digest=preview["digest"])
        rows = self.read(pid, version=str(updated["version"]))["rows"]
        for row, state in zip(rows, ("unconfirmed", "recorded"), strict=True):
            by_role = {e["role"]: e for e in row["evidence"] if e["field"] == "days"}
            self.assertEqual(by_role["proposal"]["state"], state)
            self.assertEqual(by_role["saved"]["state"], "recorded")
            self.assertNotIn("effective", by_role)
            self.assertNotIn("actual", by_role)
        self.assertEqual(_days(rows[0])["saved"], 7)

    def test_inquiry_text_is_private_and_answer_alone_is_not_effective(self):
        drug = dispensing._drug()
        pid = self.case.issue(drug)
        before = self.read(pid)
        self.assertEqual(before["rows"][0]["input_path"], "manual_only")
        answer = self.case.answered(pid, drug["drug_name"])
        answered = self.read(pid)
        self.assertNotEqual(before["revision"], answered["revision"])
        self.assertNotIn("effective", _days(answered["rows"][0]))
        after = self.case.issue(dispensing._drug(days=21), institution="合成診療所")
        self.case.inquiry("resolve", answer, status="partial", reflected_prescription_id=after, reflected_scope="pos:1")
        result = self.read(pid)
        self.assertNotEqual(answered["revision"], result["revision"])
        self.assertNotIn("合成の調整理由", str(result))
        self.assertNotIn("合成の照会", str(result))
        row, = result["rows"]
        self.assertEqual(_days(row)["effective"], 21)
        effective, = [e for e in row["evidence"] if e["role"] == "effective" and e["field"] == "days"]
        self.assertEqual(effective["prescription_id"], after)
        self.assertIn("other_prescription", effective["flags"])

    def test_stored_positions_not_ordinals(self):
        pid = self.case.issue(dispensing._drug(), dispensing._drug(2))
        self.case.db.execute("UPDATE pharmacy_prescription_lines SET position=5 WHERE prescription_id=? AND position=2",
                             (pid,))
        self.case.link(pid, pairs=[{"source_position": 1, "prescription_position": 5},
                                   {"prescription_position": 1, "unmatched_reason": "partial"}])
        data = self.read(pid)
        self.assertEqual(data["positions"], [1, 5])
        self.assertEqual([row["line_no"] for row in data["rows"]], [1, 5])
        self.assertNotIn("notebook_actual", _days(data["rows"][0]))
        self.assertEqual(_days(data["rows"][1])["notebook_actual"], 20)

    def test_rejects_wrong_scope_actor_version_and_void(self):
        pid = self.case.issue(dispensing._drug())
        with self.assertRaises(Conflict):
            self.read(pid, version="2")
        for params in ({"actor": self.case.actor + 1}, {"revision": 1}, {"draft": "21"}, {"version": True}):
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, "bad_request"):
                self.read(pid, **params)
        session = self.ctx.actor_context
        for invalid in (None, {"staff_id": self.case.actor}, dict(session, active=False), dict(session, staff_id=99999)):
            self.ctx.actor_context = invalid
            with self.assertRaisesRegex(ValueError, "actor_required"):
                self.read(pid)
        self.ctx.actor_context = session
        self.ctx.allowed = {12}
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(pid)
        self.ctx.allowed = None
        other = kit.patient(self.case.db, self.case.actor)["patient_id"]
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(pid, patient=other)
        prescriptions.void(self.case.db, pid, "wrong_patient", "", actor=self.case.actor, expected_version=1)
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(pid, version=2)


class ResidualComparisonTest(TestCase):
    def test_name_only_use_is_still_visible_after_a_reduction_without_an_item(self):
        case = reconciliation.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        rx = case.issue()
        used = case.use(rx, case.count(code_system="", drug_code=""), used_quantity=7)
        after = case.issue(reconciliation.drug(days=21, ended_on=None), institution="合成先")
        case.resolve(rx, after)
        query = dict(part="source-comparison", patient=case.patient, id=rx["prescription_id"], version=rx["version"])
        ctx = SimpleNamespace(allowed={11}, actor_context=case.ctx)

        def evidence():
            before = case.db.total_changes
            with homecare_auth.bounded("read_only"):
                row, = loader.read(case.db, query, ctx)["rows"]
            self.assertEqual(case.db.total_changes, before)
            return {e["role"]: e for e in row["evidence"] if e["field"] in ("days", "quantity")}

        entries = evidence()
        self.assertEqual(entries["proposal"]["state"], "unconfirmed")
        self.assertEqual(entries["saved"]["state"], "recorded")
        self.assertNotIn("actual", entries)
        use = entries["residual_applied"]
        self.assertEqual((use["state"], use["value"], use["unit"]), ("unconfirmed", 7, "錠"))
        case.use(rx, used, reason="合成の訂正")
        self.assertNotIn("residual_applied", evidence())

    def test_reordered_reduction_keeps_the_proposal_unconfirmed_without_reassigning_the_use(self):
        case = reconciliation.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        other = reconciliation.drug(drug_code="690000002", drug_name="合成薬B")
        rx = case.issue(reconciliation.drug(), dict(other, rp_no=2))
        case.use(rx, case.count(code_system="", drug_code=""), used_quantity=7, line_no=1)
        answer = case.inquiry("answer", case.ask(rx), answered_at=reconciliation.DAY + "T09:00",
                              answer="合成回答", answer_source="合成先")
        edit = {"lines": [other, reconciliation.drug(days=21, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(case.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=case.actor)
        case.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        query = dict(part="source-comparison", patient=case.patient, id=rx["prescription_id"], version=revised["version"])
        ctx = SimpleNamespace(allowed={11}, actor_context=case.ctx)
        before = case.db.total_changes
        with homecare_auth.bounded("read_only"):
            first, second = loader.read(case.db, query, ctx)["rows"]
        self.assertEqual(case.db.total_changes, before)
        self.assertEqual(_days(second)["effective"], 21)
        proposal, = [e for e in second["evidence"] if e["role"] == "proposal" and e["field"] == "days"]
        self.assertEqual(proposal["state"], "unconfirmed")
        for row in (first, second):
            self.assertFalse(any(e["role"] == "residual_applied" for e in row["evidence"]))
        other_row, changed = case.read(revised)["lines"]
        self.assertNotIn("name_only", other_row["reasons"])
        self.assertIn("residual_item_unconfirmed", changed["reasons"])
        self.assertIn("name_only", changed["reasons"])

    def test_reordered_reduction_keeps_a_coded_use_with_the_same_product(self):
        case = reconciliation.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        other = reconciliation.drug(drug_code="690000002", drug_name="合成薬B")
        rx = case.issue(reconciliation.drug(), dict(other, rp_no=2))
        item = case.count()
        case.use(rx, item, used_quantity=7, line_no=1)
        asked = case.ask(rx, residual_item_key=item["item_key"])
        answer = case.inquiry("answer", asked, answered_at=reconciliation.DAY + "T09:00",
                              answer="合成回答", answer_source="合成先")
        edit = {"lines": [other, reconciliation.drug(days=21, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(case.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=case.actor)
        case.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        query = dict(part="source-comparison", patient=case.patient, id=rx["prescription_id"], version=revised["version"])
        ctx = SimpleNamespace(allowed={11}, actor_context=case.ctx)
        before = case.db.total_changes
        with homecare_auth.bounded("read_only"):
            first, second = loader.read(case.db, query, ctx)["rows"]
        self.assertEqual(case.db.total_changes, before)
        self.assertFalse(any(e["role"] == "residual_applied" for e in first["evidence"]))
        proposal, = [e for e in second["evidence"] if e["role"] == "proposal" and e["field"] == "days"]
        self.assertEqual(proposal["state"], "recorded")
        use, = [e for e in second["evidence"] if e["role"] == "residual_applied"]
        self.assertEqual((use["state"], use["value"], use["unit"]), ("recorded", 7, "錠"))

    def test_repeated_product_lines_keep_the_reordered_proposal_unconfirmed(self):
        case = reconciliation.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        morning = reconciliation.drug(timings=["morning"])
        evening = reconciliation.drug(drug_name="合成薬A夕方", timings=["evening"], rp_no=2)
        rx = case.issue(morning, evening)
        item = case.count()
        case.use(rx, item, used_quantity=7, line_no=1)
        asked = case.ask(rx, residual_item_key=item["item_key"])
        answer = case.inquiry("answer", asked, answered_at=reconciliation.DAY + "T09:00",
                              answer="合成回答", answer_source="合成先")
        edit = {"lines": [reconciliation.drug(drug_name="合成薬A夕方", timings=["evening"]),
                          reconciliation.drug(days=21, ended_on=None, timings=["morning"], rp_no=2)],
                "prep_groups": [], "mixes": []}
        revised = prescriptions.update(case.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=case.actor)
        case.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        query = dict(part="source-comparison", patient=case.patient, id=rx["prescription_id"], version=revised["version"])
        ctx = SimpleNamespace(allowed={11}, actor_context=case.ctx)
        with homecare_auth.bounded("read_only"):
            evening_row, morning_row = loader.read(case.db, query, ctx)["rows"]
        proposal, = [e for e in morning_row["evidence"] if e["role"] == "proposal" and e["field"] == "days"]
        self.assertEqual(proposal["state"], "unconfirmed")
        for row in (evening_row, morning_row):
            self.assertFalse(any(e["role"] == "residual_applied" for e in row["evidence"]))

    def test_same_name_does_not_move_the_quantity_to_a_new_product_after_correction(self):
        case = reconciliation.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        rx = case.issue()
        case.use(rx, case.count(code_system="", drug_code=""), used_quantity=7)
        edit = {"lines": [reconciliation.drug(drug_code="690000002")], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(case.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=case.actor)
        query = dict(part="source-comparison", patient=case.patient, id=rx["prescription_id"], version=revised["version"])
        ctx = SimpleNamespace(allowed={11}, actor_context=case.ctx)
        with homecare_auth.bounded("read_only"):
            row, = loader.read(case.db, query, ctx)["rows"]
        self.assertFalse(any(e["role"] == "residual_applied" for e in row["evidence"]))
        saved, = case.read(revised)["uses"]
        self.assertIsNone(saved["line_key"])
        self.assertEqual((saved["state"], saved["used_quantity"]), ("recheck", 7))

    def test_saved_use_is_not_a_dispensing_result(self):
        case = reconciliation.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        rx = case.issue()
        case.use(rx, case.count(), used_quantity=7)
        query = dict(part="source-comparison", patient=case.patient, id=rx["prescription_id"], version=rx["version"])
        ctx = SimpleNamespace(allowed={11}, actor_context=case.ctx)
        with homecare_auth.bounded("read_only"):
            result = loader.read(case.db, query, ctx)
        row, = result["rows"]
        use, = [e for e in row["evidence"] if e["role"] == "residual_applied"]
        self.assertEqual((use["field"], use["value"], use["unit"]), ("quantity", 7, "錠"))
        self.assertFalse({"actual", "notebook_actual", "supply_reduction"} & set(_days(row)))
