"""残薬の充当、交付、予定、情報提供を一時台帳の合成データで分けて照合する。"""
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_api
import homecare_auth
import homecare_links
from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api as api
import pharmacy_change_impact as impact
import pharmacy_dispensing as dispensing
import pharmacy_home_observations as home
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as reports
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_reconciliation as reconciliation
import pharmacy_residuals as residuals
from rx_testkit import historical, line


DAY = "2027-01-04"
END = "2027-01-31"
DELIVERY = [{"position": 1, "days": 21}]
CHECKS = [{"position": 1, "regimen_unchanged": True, "notebook_used": True}]
INFORM = {"checks": CHECKS, "paper_source": {"residual_instruction": "reduce_inform"}}


def drug(**values):
    return line(**{"days": 28, "started_on": DAY, "ended_on": END, **values})


def draft(item, number=1, **values):
    return {"item_key": item["item_key"], "item_version": item["version"], "line_no": number, **values}


def alternate(count, *, amount="1", meaning="single", **period):
    return {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": 1}], **period,
            "value": {"pattern": "every_other_day", "start_basis": "first_dose", "dose_days": count,
                      "calendar_days": count * 2 - 1, "quantity": {"meaning": meaning, "basis": "product",
                                                                  "amount": amount, "unit": "錠"}}}


class ResidualReconciliation(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch("pharmacy_rx_products._lookup", return_value={}))
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.enterContext(patch.object(visits, "site_today", return_value="2027-01-12"))
        self.db = kit.connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.ctx = {"staff_id": self.actor, "auth_method": "session", "resident": True}
        self.count_sequence = 0

    def issue(self, *lines, **extra):
        values = {"patient_id": self.patient, "issued_on": DAY, "institution": "合成医院",
                  "lines": list(lines) or [drug()], **extra}
        return prescriptions.create(self.db, values, actor=self.actor,
                                    expected_digest=prescriptions.draft(self.db, values)["digest"])

    def count(self, amount=7, **extra):
        if "visit_id" not in extra:
            day = (date(2026, 12, 1) + timedelta(days=self.count_sequence)).isoformat()
            self.count_sequence += 1
            visit = visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "visit_date": day,
                                  "kind": "pharmacy.home_visit"}, actor=self.actor)
            extra["visit_id"] = visit["visit_id"]
        values = {"patient_id": self.patient, "drug_name": "合成薬A", "code_system": "mhlw_medicine",
                  "drug_code": "690000001", "quantity": amount, "unit": "錠", "reuse": True,
                  "storage": "合成の保管", "appearance": "合成の外観", "reason": "surplus", **extra}
        return api.write(self.db, "residual.save", {"values": values}, actor=self.actor)["record"]

    def use(self, rx, item, actor=None, *, preview=False, **values):
        body = {"item_key": item["item_key"], "expected_version": item["version"],
                "prescription": rx["prescription_id"], **values}
        if "reason" not in body:
            body["prescription_version"] = rx["version"]
        op = "cancel-use" if "reason" in body else "preview" if preview else "use"
        result = api.write(self.db, "residual." + op, body, actor=actor or self.actor, registry=kit.REGISTRY)
        return result["plan" if preview else "record"]

    def legacy_use(self, rx, item, *, line_no=1, used_quantity=None, days=None):
        """現在の上限導入前に記録され得た事実だけを台帳へ置く。新規API入力の代わりには使わない。"""
        line = rx["lines"][line_no - 1]
        amount = used_quantity if used_quantity is not None else line["daily_quantity"] * days
        ratio = amount / line["daily_quantity"] if line.get("daily_quantity") else None
        suggested_days = days if days is not None else int(ratio) if ratio and ratio == int(ratio) else None
        now = time.time()
        use_id = self.db.execute(
            "INSERT INTO pharmacy_residual_uses(patient_id,item_key,created_by,created_at,updated_at,"
            "prescription_id,prescription_version,line_no,rp_no,drug_system,drug_key,prescription_digest,"
            "used_quantity,suggested_days,started_on,suggested_end) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rx["patient_id"], item["item_key"], self.actor, now, now, rx["prescription_id"], rx["version"],
             line_no, line.get("rp_no"), line.get("code_system") or "", line.get("drug_code") or line["drug_name"],
             dispensing.content_digest(rx), amount, suggested_days, line.get("started_on"),
             prescriptions.period_end(line.get("started_on"), suggested_days))).lastrowid
        use = dict(self.db.execute("SELECT * FROM pharmacy_residual_uses WHERE use_id=?", (use_id,)).fetchone())
        residuals.audit(self.db, self.actor, "pharmacy.residual.use", use_id, None, use)
        self.db.execute("UPDATE pharmacy_residual_items SET version=version+1,updated_at=?,actor_staff_id=? WHERE item_key=?",
                        (now, self.actor, item["item_key"]))
        updated = residuals.item(self.db, item["item_key"])
        residuals.audit(self.db, self.actor, "pharmacy.residual.balance", item["item_key"], item,
                        {**updated, "use_id": use_id})
        return updated

    def read(self, rx, **values):
        options = {"actor": self.actor, "allowed": {11}, "registry": kit.REGISTRY, "expected_version": rx["version"]}
        before = self.db.total_changes
        try:
            with patch.object(residuals, "use_tx", side_effect=AssertionError("read called use_tx")):
                return reconciliation.read(self.db, self.patient, rx["prescription_id"], **(options | values))
        finally:
            self.assertEqual(before, self.db.total_changes)

    def evidence(self, rx, *, allowed=None, session=True, **values):
        params = {"patient": self.patient, "prescription": rx["prescription_id"], "part": "evidence",
                  **({"actor": str(self.actor)} if session else {}), **values}
        before = self.db.total_changes
        try:
            with homecare_auth.bounded("read_only"), patch.object(residuals, "use_tx", side_effect=AssertionError):
                return homecare_api.read(self.db, "pharmacy/residuals", params, allowed={11} if allowed is None else allowed,
                                         registry=kit.REGISTRY, actor_context=self.ctx if session else None)
        finally:
            self.assertEqual(before, self.db.total_changes)

    def candidates(self, **params):
        before = self.db.total_changes
        result = api.read(self.db, "prescriptions", {"patient": self.patient, "residual": "1", **params},
                          registry=kit.REGISTRY, allowed={11})
        self.assertEqual(before, self.db.total_changes)
        return {row["prescription_id"]: row["residual_day_reasons"] for row in result["items"]}

    def inquiry(self, action, row=None, **fields):
        if row:
            fields.update(id=row["inquiry_id"], expected_version=row["version"])
        with transaction(self.db):
            return inquiries.write_tx(self.db, "inquiry." + action, fields, actor=self.actor, registry=kit.REGISTRY)

    def ask(self, rx, **extra):
        row = self.inquiry("save", values={"patient_id": self.patient, "prescription_id": rx["prescription_id"],
                           "kind": "inquiry", "category": "residual", "target_drug": "合成薬A", "content": "合成の照会",
                           "rationale": "合成の調整理由", "to_whom": "合成先", "channel": "phone", **extra})
        return self.inquiry("send", row, sent_at=DAY + "T08:00")

    def resolve(self, rx, after, *, scope="", **extra):
        answer = self.inquiry("answer", self.ask(rx, **extra), answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        return self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=after["prescription_id"],
                            **({"reflected_scope": scope} if scope else {}))

    def hold(self, rx, position, start="2027-01-12", end="2027-01-13"):
        change = {"relation": "hold", "confirmation": "confirmed", "evidence": "prescription",
                  "previous": {"prescription_id": rx["prescription_id"], "version": rx["version"], "position": position},
                  "starts_on": start, "ends_on": end}
        return self.issue(institution=f"合成休止{start}-{rx['prescription_id']}", medication_changes=[change])

    def preview_and_register(self, rx, item, **amount):
        preview = self.read(rx, **INFORM, draft_uses=[draft(item, **amount)])
        self.assertEqual(preview["uses"], [])
        used = self.use(rx, item, line_no=1, **amount)
        saved = self.read(rx, **INFORM)
        self.assertEqual(saved["draft_uses"], [])
        self.assertEqual(saved["uses"][0]["use_id"], used["uses"][0]["use_id"])
        return preview, saved

    def visit(self, day=DAY):
        return visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "staff_id": self.actor,
                             "kind": "pharmacy.home_visit", "visit_date": day, "status": "done"}, actor=self.actor)

    def report(self, visit, role="physician"):
        with transaction(self.db):
            row = reports.create_tx(self.db, {"visit_id": visit["visit_id"], "patient_id": self.patient,
                                    "patient_specific": "合成の確認", "guidance": "合成の説明", "points": "合成の留意点"},
                                    actor=self.actor)
            reports.confirm_tx(self.db, kit.REGISTRY, row["record_id"], expected_version=row["version"], actor=self.actor)
            doc = reports.draft_report_tx(self.db, kit.REGISTRY, row["record_id"], role, recipient="合成先", actor=self.actor)
            return reports.confirm_report_tx(self.db, kit.REGISTRY, doc["report_id"], expected_version=doc["version"],
                                             actor=self.actor)

    def provide(self, doc):
        with transaction(self.db):
            reports.record_provided_tx(self.db, doc["report_id"], {"provided_method": "fax", "provided_on": "2027-01-06"},
                                       expected_version=doc["version"], actor=self.actor)

    def provide_on(self, doc, day):
        with transaction(self.db):
            return reports.record_provided_tx(self.db, doc["report_id"],
                                              {"provided_method": "fax", "provided_on": day},
                                              expected_version=doc["version"], actor=self.actor)

    def test_report_provision_before_the_target_visit_is_refused_without_writing(self):
        doc = self.report(self.visit("2027-01-09"))
        before = self.db.total_changes
        with self.assertRaises(Conflict) as refused:
            self.provide_on(doc, "2027-01-06")
        self.assertEqual(str(refused.exception), "provision_before_visit")
        self.assertEqual(refused.exception.fields, ["provided_on"])
        self.assertEqual(refused.exception.provision_target_date, "2027-01-09")
        self.assertEqual(self.db.total_changes, before)
        row = self.db.execute("SELECT provided_on,version FROM pharmacy_reports WHERE report_id=?",
                              (doc["report_id"],)).fetchone()
        self.assertEqual((row["provided_on"], row["version"]), ("", doc["version"]))

    def test_report_provision_accepts_the_visit_day_and_later_days(self):
        for day in ("2027-01-09", "2027-01-10"):
            with self.subTest(day=day):
                doc = self.report(self.visit("2027-01-09"))
                provided = self.provide_on(doc, day)
                self.assertEqual((provided["provided_on"], provided["provided_date_state"]), (day, "valid"))
                self.assertEqual(provided["provision_target_date"], "2027-01-09")

    def test_report_provision_uses_the_visit_day_frozen_at_confirmation(self):
        visit = self.visit("2027-01-09")
        doc = self.report(visit)
        visits.update(self.db, kit.REGISTRY, visit["visit_id"], {"visit_date": "2027-01-12"},
                      expected_version=visit["version"], actor=self.actor)
        with self.assertRaises(Conflict, msg="provision_before_visit"):
            self.provide_on(doc, "2027-01-08")
        self.assertEqual(self.provide_on(doc, "2027-01-09")["provided_on"], "2027-01-09")

    def test_report_provision_rereads_a_visit_corrected_before_confirmation(self):
        visit = self.visit("2027-01-09")
        moved = visits.update(self.db, kit.REGISTRY, visit["visit_id"], {"visit_date": "2027-01-10"},
                              expected_version=visit["version"], actor=self.actor)
        doc = self.report(moved)
        with self.assertRaises(Conflict, msg="provision_before_visit"):
            self.provide_on(doc, "2027-01-09")
        self.assertEqual(self.provide_on(doc, "2027-01-10")["provision_target_date"], "2027-01-10")

    def test_existing_legacy_date_mismatch_is_kept_but_not_counted_as_valid_evidence(self):
        import pharmacy_visit_report as visit_report

        doc = self.report(self.visit("2027-01-09"))
        self.db.execute("UPDATE pharmacy_reports SET provided_method='fax',provided_on='2027-01-06' WHERE report_id=?",
                        (doc["report_id"],))
        row = self.db.execute(
            f"SELECT provided_on,recorded_provided_on,provision_target_date,provided_date_state FROM {visit_report.report_rows(self.db)}"
        ).fetchone()
        self.assertEqual((row["provided_on"], row["recorded_provided_on"]), (None, "2027-01-06"))
        self.assertEqual((row["provision_target_date"], row["provided_date_state"]), ("2027-01-09", "before_visit"))
        shown = reports.reports_of_patient(self.db, self.patient, summary=True)[0]
        self.assertEqual((shown["provided_on"], shown["provided_date_state"]), ("2027-01-06", "before_visit"))

    def test_existing_legacy_impossible_date_is_unknown_not_valid_evidence(self):
        import pharmacy_visit_report as visit_report

        doc = self.report(self.visit("2027-01-09"))
        self.db.execute("UPDATE pharmacy_reports SET provided_method='fax',provided_on='2027-02-30' WHERE report_id=?",
                        (doc["report_id"],))
        row = self.db.execute(
            f"SELECT provided_on,recorded_provided_on,provision_target_date,provided_date_state FROM {visit_report.report_rows(self.db)}"
        ).fetchone()
        self.assertEqual((row["provided_on"], row["recorded_provided_on"]), (None, "2027-02-30"))
        self.assertEqual((row["provision_target_date"], row["provided_date_state"]), ("2027-01-09", "unknown"))
        shown = reports.reports_of_patient(self.db, self.patient, summary=True)[0]
        self.assertEqual((shown["provided_on"], shown["provided_date_state"]), ("2027-02-30", "unknown"))

    def test_unverifiable_legacy_provision_is_preserved_but_not_counted_as_valid_evidence(self):
        import pharmacy_visit_report as visit_report

        doc = self.report(self.visit("2027-01-09"))
        self.provide_on(doc, "2027-01-09")
        self.db.execute("DROP TRIGGER audit_events_append_only_delete")
        self.db.execute("DELETE FROM audit_events WHERE kind='report.confirm' AND entity_id=?", (doc["report_id"],))
        row = self.db.execute(
            f"SELECT provided_on,recorded_provided_on,provision_target_date,provided_date_state FROM {visit_report.report_rows(self.db)}"
        ).fetchone()
        self.assertEqual((row["provided_on"], row["recorded_provided_on"]), (None, "2027-01-09"))
        self.assertEqual((row["provision_target_date"], row["provided_date_state"]), (None, "unknown"))
        shown = reports.reports_of_patient(self.db, self.patient, summary=True)[0]
        self.assertEqual((shown["provided_on"], shown["provided_date_state"]), ("2027-01-09", "unknown"))
        other = self.report(self.visit("2027-01-09"))
        self.db.execute("DELETE FROM audit_events WHERE kind='report.confirm' AND entity_id=?", (other["report_id"],))
        with self.assertRaises(Conflict) as refused:
            self.provide_on(other, "2027-01-10")
        self.assertEqual(str(refused.exception), "provision_date_unknown")
        self.assertEqual(refused.exception.fields, ["provided_on"])

    def test_c03_c04_explicit_course_is_not_a_sum_or_difference(self):
        fixture = Path(__file__).resolve().parents[1] / "fixtures/rx_timeline_cases_a_d.json"
        cases = {r["id"]: r for r in json.loads(fixture.read_text(encoding="utf-8"))["cases"]}
        rx = self.issue(drug(), drug(drug_name="合成薬Z", drug_code="690000002"))
        rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                           actor=self.actor, registry=kit.REGISTRY)
        item = self.count()
        preview = self.read(rx, draft_uses=[draft(item, days=7)], explicit_deliveries=DELIVERY)
        self.assertEqual(preview["uses"], [])
        self.assertEqual(preview["draft_uses"][0]["days"], 7)
        self.assertIsNone(preview["lines"][0]["active_days"])
        used = self.use(rx, item, days=7)
        saved = self.read(rx, explicit_deliveries=DELIVERY)
        self.assertEqual(saved, self.read(rx, explicit_deliveries=DELIVERY))
        self.assertEqual(saved["draft_uses"], [])
        self.assertEqual(saved["lines"][0]["active_days"], 7)
        self.assertEqual(saved["uses"][0]["item_version"], item["version"])
        self.assertEqual(saved["uses"][0]["use_id"], used["uses"][0]["use_id"])
        for case, result in (("C03", preview), ("C04", saved)):
            a, z = result["lines"]
            facts = cases[case]["expected"]["facts"]
            self.assertEqual([a["original_days"], a["disp_days"], a["planned_days"]],
                             [facts["prescribed"], facts["delivered"], facts["course"]])
            self.assertEqual((a["started_on"], a["ended_on"], a["allocation"]), (DAY, END, None))
            self.assertTrue(a["double_reduction_guard"])
            self.assertEqual((z["planned_days"], z["use_id"], z["double_reduction_guard"]), (28, None, False))
            self.assertEqual(result["basis"]["dispensing_plan"][0]["days"], 28)
        self.assertEqual(prescriptions.prescription(self.db, rx["prescription_id"]), rx)

    def test_inquiry_reduction_is_not_applied_twice_even_with_quantity_only(self):
        for amount, days in ((7, 7), (6.5, None)):
            with self.subTest(amount=amount):
                rx = self.issue(drug(ended_on=None), institution=f"合成元{amount}")
                after = self.issue(drug(days=21, ended_on=None), institution=f"合成先{amount}")
                resolved = self.resolve(rx, after)
                self.use(rx, self.count(), used_quantity=amount)
                a, = self.read(rx, explicit_deliveries=DELIVERY)["lines"]
                self.assertEqual((a["original_days"], a["effective_days"], a["planned_days"]), (28, 21, 21))
                self.assertEqual((a["active_days"], a["disp_days"], a["prior_inquiry_id"]), (days, 21, resolved["inquiry_id"]))
                self.assertEqual((a["started_on"], a["ended_on"], a["allocation"]), (DAY, "2027-01-24", None))
                self.assertTrue(a["double_reduction_guard"])

    def test_confirmed_course_stays_explicit_with_a_reduced_inquiry_and_the_same_delivery(self):
        rx = self.issue()
        self.use(rx, self.count(), days=7)
        rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                           actor=self.actor, registry=kit.REGISTRY)
        after = self.issue(drug(days=21, ended_on=None), institution="合成別紙")
        self.resolve(rx, after)
        result = self.read(rx, explicit_deliveries=DELIVERY)
        use, = result["uses"]
        self.assertEqual((use["prescription_version"], use["current_version"], use["state"]), (1, 2, "active"))
        row, = result["lines"]
        self.assertEqual((row["effective_days"], row["active_days"], row["disp_days"]), (21, 7, 21))
        self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"]), (28, DAY, END))
        self.assertTrue(row["double_reduction_guard"])

    def test_reflected_supply_never_shortens_the_confirmed_period_or_its_hold_window(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue()
        rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                           actor=self.actor, registry=kit.REGISTRY)
        after = self.issue(drug(days=7, ended_on=None), institution="合成反映先")
        item = self.count(21)
        self.resolve(rx, after, residual_item_key=item["item_key"])
        used = self.use(after, item, days=21)
        for paper in (rx, after):
            row, = self.read(paper, **INFORM)["lines"]
            self.assertEqual((row["effective_days"], row["planned_days"], row["started_on"], row["ended_on"]),
                             (7, 28, DAY, END))
        reflected, = self.read(after, **INFORM)["lines"]
        self.assertEqual((reflected["active_days"], reflected["route"]), (21, "reduce_inform"))
        self.hold(rx, 1)
        for paper in (rx, after):
            row, = self.read(paper, **INFORM)["lines"]
            self.assertIn("medication_change", row["reasons"])
            self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"], row["active_days"], row["route"]),
                             (None, None, None, None, "review"))
        saved, = self.evidence(after)["reconciliation"]["lines"]
        self.assertEqual((saved["use_id"], saved["planned_days"], saved["active_days"]),
                         (used["uses"][0]["use_id"], None, None))

    def test_in_place_reduction_without_a_choice_keeps_the_use_but_holds_the_period(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002", days=7, ended_on="2027-01-10")
        rx = self.issue(other, drug(rp_no=2))
        rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                           actor=self.actor, registry=kit.REGISTRY)
        item = self.count(21)
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        revised = prescriptions.update(self.db, rx["prescription_id"], {
            "lines": [drug(days=7, ended_on=None), dict(other, rp_no=2)], "prep_groups": [], "mixes": []},
            expected_version=rx["version"], actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=revised["prescription_id"])
        used = self.use(revised, item, days=21)
        with self.subTest(stage="減数"):
            row, _ = self.read(revised, **INFORM)["lines"]
            self.assertEqual((row["effective_days"], row["planned_days"], row["started_on"], row["ended_on"]),
                             (7, None, None, None))
            self.assertEqual((row["course_decision"]["status"], row["course_decision"]["reason"]),
                             ("review", "course_unselected"))
            self.assertEqual((row["active_days"], row["route"]), (21, "reduce_inform"))
        self.hold(revised, 1)
        row, untouched = self.read(revised, **INFORM)["lines"]
        self.assertEqual((row["route"], row["reasons"], row["planned_days"], row["active_days"]),
                         ("review", ["medication_change"], None, None))
        self.assertEqual(untouched["planned_days"], 7)
        saved = self.evidence(revised)["reconciliation"]["lines"][0]
        self.assertEqual((saved["use_id"], saved["active_days"]), (used["uses"][0]["use_id"], None))

    def test_reflected_blank_start_uses_the_source_start_on_both_sides(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue()
        after = self.issue(drug(days=7, started_on=None, ended_on=None), institution="合成反映先")
        item = self.count(21)
        self.resolve(rx, after, residual_item_key=item["item_key"])
        self.hold(rx, 1)
        for paper in (rx, after):
            with self.subTest(prescription=paper["prescription_id"]):
                row, = self.read(paper, **INFORM, draft_uses=[draft(item, days=21)])["lines"]
                self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"], row["route"]),
                                 (7, DAY, "2027-01-10", "reduce_inform"))
        self.hold(after, 1, "2027-01-10", "2027-01-11")
        for paper in (rx, after):
            row, = self.read(paper)["lines"]
            self.assertEqual((row["planned_days"], row["reasons"]), (None, ["medication_change"]))
        self.assertIsNone(prescriptions.prescription(self.db, after["prescription_id"])["lines"][0]["started_on"])

    def test_packaging_alone_does_not_change_the_dose_or_repeat_the_deduction(self):
        self.issue(issued_on="2026-12-07")
        for kind, text in (("2", "一包化"), ("4", "粉砕")):
            with self.subTest(kind=kind):
                rx = self.issue(institution="合成元" + kind)
                packed = drug(days=7, ended_on=None, supplements=[{"kind": kind, "text": text}])
                after = self.issue(packed, institution="合成先" + kind)
                item = self.count(21)
                self.resolve(rx, after, residual_item_key=item["item_key"])
                for paper in (rx, after):
                    row, = self.read(paper, **INFORM, draft_uses=[draft(item, used_quantity=21)])["lines"]
                    self.assertEqual((row["zero_delivery_check"], row["route"], row["reasons"]), (False, "reduce_inform", []))
                    self.assertEqual(self.use(paper, item, preview=True, days=21)["used_quantity"], 21)
                self.use(after, item, days=21)
                saved, = self.read(after, **INFORM)["lines"]
                self.assertEqual((saved["active_days"], saved["zero_delivery_check"], saved["route"]),
                                 (21, False, "reduce_inform"))

    def test_packaging_does_not_hide_changes_to_the_dosing_instructions(self):
        self.issue(issued_on="2026-12-07")
        for kind, text in (("1", "漸減"), ("3", "隔日"), ("5", "指定曜日のみ")):
            with self.subTest(kind=kind):
                rx = self.issue(institution="合成元" + kind)
                after = self.issue(drug(supplements=[{"kind": "2", "text": "一包化"}, {"kind": kind, "text": text}]),
                                   institution="合成先" + kind)
                self.resolve(rx, after)
                item = self.count()
                for paper in (rx, after):
                    row, = self.read(paper, **INFORM, draft_uses=[draft(item, used_quantity=7)])["lines"]
                    self.assertEqual((row["route"], row["reasons"]), ("prior_inquiry", ["regimen_changed"]))
                    with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                        self.use(paper, item, days=7)

    def test_packaging_preserves_exact_row_matches_and_cannot_resolve_a_tie(self):
        pack = [{"kind": "2", "text": "一包化"}]
        for timing, preparation, applied in (("morning", [], True), ("evening", pack, True), ("morning", pack, False)):
            with self.subTest(timing=timing, packaging=bool(preparation)):
                label = timing + str(len(preparation))
                other = drug(rp_no=2, timings=[timing], supplements=pack)
                rx = self.issue(drug(timings=["morning"]), other, institution="合成元" + label)
                reduced = drug(days=7, ended_on=None, timings=["morning"], supplements=preparation)
                after = self.issue(reduced, other, institution="合成先" + label)
                self.resolve(rx, after, scope="pos:1")
                result = self.read(rx)
                inquiry, = result["basis"]["inquiries"]["items"]
                self.assertEqual(inquiry["reason"], None if applied else "ambiguous_target")
                self.assertEqual([r["effective_days"] for r in result["lines"]], [7 if applied else 28, 28])

    def test_reduced_supply_keeps_the_sent_quantity_when_only_the_other_row_fails(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        for same in (False, True):
            for competing in (False, True):
                with self.subTest(same=same, competing=competing):
                    label = str(same) + str(competing)
                    rx = self.issue(drug(), other, institution="合成元" + label)
                    rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                                       actor=self.actor, registry=kit.REGISTRY)
                    item = self.count(21)
                    asked = self.ask(rx, residual_item_key=item["item_key"])
                    rival = self.ask(rx, target_drug="合成薬B") if competing else None
                    revised = [drug(days=7, ended_on=None), other if competing else
                               drug(drug_name="合成薬B", drug_code="690000002", unit="g", rp_no=2)]
                    if same:
                        after = prescriptions.update(self.db, rx["prescription_id"],
                                                     {"lines": revised, "prep_groups": [], "mixes": []},
                                                     expected_version=rx["version"], actor=self.actor)
                    else:
                        after = self.issue(*revised, institution="合成先" + label)
                    for question, scope in ((asked, "合成薬A、合成薬B"), (rival, "合成薬B")):
                        if question:
                            answer = self.inquiry("answer", question, answered_at=DAY + "T09:00",
                                                  answer="合成回答", answer_source="合成先")
                            self.inquiry("resolve", answer, status="partial", reflected_scope=scope,
                                         reflected_prescription_id=after["prescription_id"])
                    options = dict(INFORM, explicit_deliveries=[{"position": 1, "days": 7}])
                    preview = self.read(after, **options, draft_uses=[draft(item, days=21)])
                    self.use(after, item, days=21)
                    for result in (preview, self.read(after, **options)):
                        a, b = result["lines"]
                        self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])
                        self.assertEqual(result["basis"]["explicit_deliveries"][0]["days_comparison"]["prescription"], 28)
                        self.assertEqual((a["original_days"], a["planned_days"], a["disp_days"]),
                                         (28, None if same else 28, 7))
                        if same:
                            self.assertEqual(a["course_decision"]["status"], "review")
                        else:
                            self.assertNotIn("course_decision", a)
                        self.assertEqual((a["zero_delivery_check"], a["double_reduction_guard"], a["route"]),
                                         (False, True, "reduce_inform"))
                        self.assertIsNone(a["prior_inquiry_id"])
                        self.assertIn("inquiry_conflict" if competing else "regimen_unconfirmed", b["reasons"])
                        self.assertEqual((b["zero_delivery_check"], b["route"]), (False, "review"))

    def test_unresolved_answer_only_holds_the_decreased_days_of_the_related_drug(self):
        self.issue(issued_on="2026-12-07")
        b = {"drug_name": "合成薬B", "drug_code": "690000002"}
        for case, held in (("unanswered", False), ("unchanged", False), ("increased", False),
                           ("moved", True), ("unrelated", False), ("empty_target", True),
                           ("no_version", False), ("not_residual", False)):
            with self.subTest(case=case):
                before = self.issue(drug(), drug(**b, rp_no=2), institution="合成元" + case)
                asked = self.ask(before, target_drug={"unrelated": "合成薬B", "empty_target": ""}.get(case, "合成薬A"),
                                 **({"category": "other"} if case == "not_residual" else {}))
                if case != "unanswered":
                    self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                if case == "no_version":
                    self.db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=NULL WHERE inquiry_id=?",
                                    (asked["inquiry_id"],))
                days = {"unchanged": 28, "increased": 35}.get(case, 7)
                revised = [drug(**b, rp_no=1), drug(days=days, ended_on=None, rp_no=2)]
                after = prescriptions.update(self.db, before["prescription_id"],
                                             {"lines": revised, "prep_groups": [], "mixes": []},
                                             expected_version=before["version"], actor=self.actor)
                item = self.count(max(days, 21))
                use = draft(item, 2, used_quantity=max(days, 21))
                options = dict(paper_source=INFORM["paper_source"], checks=[dict(CHECKS[0], position=2)])
                preview = self.read(after, **options, draft_uses=[use])
                if case in ("unanswered", "no_version", "not_residual"):
                    self.legacy_use(after, item, line_no=2, used_quantity=max(days, 21))
                else:
                    self.use(after, item, line_no=2, used_quantity=max(days, 21))
                for result in (preview, self.read(after, **options), self.evidence(after)["reconciliation"]):
                    other, line_a = result["lines"]
                    self.assertNotIn("residual_item_unconfirmed", other["reasons"])
                    self.assertEqual("residual_item_unconfirmed" in line_a["reasons"], held)
                    self.assertEqual(line_a["zero_delivery_check"], not held)
                    self.assertEqual(line_a["route"], "review" if held else "prior_inquiry")
                    self.assertIsNone(line_a["prior_inquiry_id"])
                    self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])

    def test_pending_answer_holds_shortened_line_without_an_active_use(self):
        for used in (False, True):
            with self.subTest(previous_use=used):
                rx = self.issue(drug(), institution="合成" + str(used))
                item = self.count(21)
                asked = self.ask(rx)
                if used:
                    self.use(rx, item, line_no=1, used_quantity=21)
                self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                after = prescriptions.update(self.db, rx["prescription_id"],
                                             {"lines": [drug(days=7, ended_on=None)], "prep_groups": [], "mixes": []},
                                             expected_version=1, actor=self.actor)
                for result in (self.read(after), self.evidence(after)["reconciliation"]):
                    row, = result["lines"]
                    self.assertIn("residual_item_unconfirmed", row["reasons"])
                    self.assertTrue(row["double_reduction_guard"])
                    self.assertEqual((row["route"], row["zero_delivery_check"]), ("review", False))
                    self.assertIsNone(row["prior_inquiry_id"])
                    self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])

    def test_pending_answer_checks_codes_without_resolving_from_a_name(self):
        for source, held in (({"code_system": "yj", "drug_code": "1111001F1020"}, True),
                             ({"drug_code": "690000099"}, False)):
            with self.subTest(source=source):
                rx = self.issue(drug(**source), institution="合成" + source["drug_code"])
                self.inquiry("answer", self.ask(rx), answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                after = prescriptions.update(self.db, rx["prescription_id"],
                                             {"lines": [drug(days=7, ended_on=None)], "prep_groups": [], "mixes": []},
                                             expected_version=1, actor=self.actor)
                item = self.count(21)
                preview = self.read(after, **INFORM, draft_uses=[draft(item, used_quantity=21)])
                self.use(after, item, line_no=1, used_quantity=21)
                for result in (preview, self.evidence(after)["reconciliation"]):
                    row, = result["lines"]
                    self.assertEqual("residual_item_unconfirmed" in row["reasons"], held)
                    self.assertEqual((row["route"], row["zero_delivery_check"]),
                                     ("review", False) if held else ("prior_inquiry", True))
                    self.assertIsNone(row["prior_inquiry_id"])
                    self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])

    def test_code_system_change_does_not_link_an_unrelated_new_drug_to_the_answer(self):
        new = {"drug_code": "690000003", "drug_name": "合成薬C"}
        for days in (28, 7):
            with self.subTest(days=days):
                rx = self.issue(drug(code_system="yj", drug_code="1111001F1020"), institution=f"合成{days}")
                self.inquiry("answer", self.ask(rx), answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                revised = [drug(days=days, ended_on=None), drug(**new, rp_no=2, days=5, ended_on=None)]
                after = prescriptions.update(self.db, rx["prescription_id"],
                                             {"lines": revised, "prep_groups": [], "mixes": []},
                                             expected_version=1, actor=self.actor)
                a, c = self.evidence(after)["reconciliation"]["lines"]
                self.assertEqual(a["double_reduction_guard"], days == 7)
                self.assertFalse(c["double_reduction_guard"])
                self.use(after, self.count(5, **new), line_no=2, used_quantity=5)
                a, c = self.evidence(after)["reconciliation"]["lines"]
                self.assertNotIn("residual_item_unconfirmed", c["reasons"])
                self.assertEqual((c["route"], c["zero_delivery_check"]), ("prior_inquiry", True))

    def test_pending_answer_treats_a_change_of_both_name_and_code_system_as_review_only(self):
        for kept in (False, True):
            with self.subTest(original_still_present=kept):
                old = {"code_system": "yj", "drug_code": "1111001F1020"}
                rx = self.issue(drug(**old), institution="合成" + str(kept))
                self.inquiry("answer", self.ask(rx), answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                revised = [drug(drug_name="合成薬A改", days=7, ended_on=None)]
                if kept:
                    revised.append(drug(**old, rp_no=2))
                after = prescriptions.update(self.db, rx["prescription_id"],
                                             {"lines": revised, "prep_groups": [], "mixes": []},
                                             expected_version=1, actor=self.actor)
                result = self.evidence(after)["reconciliation"]
                self.assertEqual([row["double_reduction_guard"] for row in result["lines"]],
                                 [False, False] if kept else [True])
                self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])

    def test_pending_answer_resolves_the_target_in_the_sent_edition_before_a_rename(self):
        b = {"drug_name": "合成薬B", "drug_code": "690000002"}
        rx = self.issue(drug(), drug(**b, rp_no=2))
        self.inquiry("answer", self.ask(rx), answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        revised = [drug(**b, days=7, ended_on=None), drug(drug_name="合成薬A改", rp_no=2)]
        after = prescriptions.update(self.db, rx["prescription_id"], {"lines": revised, "prep_groups": [], "mixes": []},
                                     expected_version=1, actor=self.actor)
        item = self.count(21, **b)
        self.use(after, item, line_no=1, used_quantity=21)
        row_b, row_a = self.evidence(after)["reconciliation"]["lines"]
        for row in (row_b, row_a):
            self.assertNotIn("residual_item_unconfirmed", row["reasons"])
        self.assertTrue(row_b["zero_delivery_check"])

    def test_pending_answer_does_not_use_a_new_brand_name_to_infer_full_stock(self):
        self.issue(issued_on="2026-12-07")
        for name in ("合成薬A「甲」", "合成薬A改"):
            for linked in (True, False):
                with self.subTest(name=name, linked=linked):
                    rx = self.issue(drug(), institution="合成先" + name + str(linked))
                    item = self.count(21)
                    question = self.ask(rx, **({"residual_item_key": item["item_key"]} if linked else {}))
                    after = prescriptions.update(self.db, rx["prescription_id"],
                                                 {"lines": [drug(drug_name=name, days=7, ended_on=None)],
                                                  "prep_groups": [], "mixes": []}, expected_version=1, actor=self.actor)
                    self.inquiry("answer", question, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                    preview = self.read(after, **INFORM, draft_uses=[draft(item, used_quantity=21)])
                    self.use(after, item, line_no=1, used_quantity=21)
                    for result in (preview, self.read(after, **INFORM), self.evidence(after)["reconciliation"]):
                        row, = result["lines"]
                        self.assertIn("residual_item_unconfirmed", row["reasons"])
                        self.assertFalse(row["zero_delivery_check"])
                        self.assertEqual(row["route"], "review")
                        self.assertIsNone(row["prior_inquiry_id"])
                        self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])

    def test_reflected_stock_identity(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        for same in (False, True):
            for case in ("scope", "recount", "partial_use", "proposal", "stale_proposal", "no_item", "renamed", "sent",
                         "blank", "free", "unlinked_rename", "brand"):
                with self.subTest(same=same, case=case):
                    label = case + str(same)
                    rx = self.issue(drug(), other, institution="合成元" + label)
                    item = self.count(21)
                    kind = "proposal" if "proposal" in case else "inquiry"
                    target = "" if case in ("blank", "free") else "合成薬A「甲」" if case == "brand" else "合成薬A"
                    link = {} if case in ("no_item", "blank", "free", "unlinked_rename", "brand") else {"residual_item_key": item["item_key"]}
                    asked = self.ask(rx, kind=kind, target_drug=target, **link)
                    reduced = drug(days=7, ended_on=None, drug_name="合成薬A改" if case in ("renamed", "unlinked_rename") else "合成薬A")
                    if same:
                        after = prescriptions.update(self.db, rx["prescription_id"],
                                                     {"lines": [reduced, other], "prep_groups": [], "mixes": []},
                                                     expected_version=rx["version"], actor=self.actor)
                    else:
                        after = self.issue(reduced, other, institution="合成先" + label)
                    answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                    if case in ("blank", "brand"):
                        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=after["prescription_id"])
                    elif case != "sent":
                        self.inquiry("resolve", answer, status="partial", reflected_prescription_id=after["prescription_id"],
                                     reflected_scope="7日分に変更" if case in ("scope", "free") else "合成薬A")
                    if case in ("no_item", "stale_proposal"):
                        self.db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=NULL WHERE inquiry_id=?",
                                        (asked["inquiry_id"],))
                    quantity = 6 if case == "partial_use" else 21
                    if case in ("recount", "partial_use"):
                        item = self.count(quantity)
                    b = self.count(28, drug_name="合成薬B", drug_code="690000002")
                    uses = [draft(item, used_quantity=quantity), draft(b, 2, used_quantity=28)]
                    results = []
                    for saved in (False, True):
                        if saved:
                            if case == "sent" and not same:
                                used = self.legacy_use(after, item, line_no=1, used_quantity=quantity)
                                self.legacy_use(after, b, line_no=2, used_quantity=28)
                            else:
                                used = self.use(after, item, line_no=1, used_quantity=quantity)
                                self.use(after, b, line_no=2, used_quantity=28)
                        for delivery in ([], [{"position": 1, "days": 7}]):
                            results.append((self.read(after, **INFORM, explicit_deliveries=delivery,
                                                      draft_uses=[] if saved else uses), bool(delivery)))
                    evidence = self.evidence(after)["reconciliation"]
                    for result, positive_delivery in (*results, (evidence, False)):
                        first, second = result["lines"]
                        self.assertTrue(second["zero_delivery_check"])
                        self.assertNotIn("residual_item_unconfirmed", second["reasons"])
                        self.assertIsNone(first["prior_inquiry_id"])
                        unlinked_answer = case == "sent" and not same
                        self.assertEqual(first["zero_delivery_check"], unlinked_answer and not positive_delivery)
                        must_review = case != "proposal" and not unlinked_answer
                        self.assertEqual("residual_item_unconfirmed" in first["reasons"], must_review)
                        if must_review:
                            self.assertEqual(first["route"], "review")
                            self.assertTrue(first["double_reduction_guard"])
                        elif case == "proposal":
                            self.assertEqual(first["original_days"], 28)
                            if result is not evidence:
                                self.assertEqual(first["route"], "reduce_inform")

                    if case == "partial_use":
                        self.use(after, used, reason="合成の取消")
                        cancelled = self.read(after, **INFORM)
                        self.assertIsNone(cancelled["lines"][0]["use_id"])
                        self.assertNotIn("residual_item_unconfirmed", cancelled["lines"][0]["reasons"])
                        self.assertIn("cancelled", [u["state"] for u in cancelled["uses"]])

    def test_unverified_multi_drug_scope_includes_rows_beyond_the_linked_item(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        for same in (False, True):
            for stale in (False, True):
                with self.subTest(same=same, stale=stale):
                    label = str(same) + str(stale)
                    rx = self.issue(drug(), other, institution="合成元" + label)
                    a = self.count(21)
                    asked = self.ask(rx, residual_item_key=a["item_key"])
                    lines = [drug(days=7, ended_on=None), drug(drug_name="合成薬B", drug_code="690000002",
                                                             rp_no=2, days=7, ended_on=None)]
                    if same:
                        after = prescriptions.update(self.db, rx["prescription_id"],
                                                     {"lines": lines, "prep_groups": [], "mixes": []},
                                                     expected_version=rx["version"], actor=self.actor)
                    else:
                        after = self.issue(*lines, institution="合成先" + label)
                    answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                    self.inquiry("resolve", answer, status="partial", reflected_scope="合成薬A、合成薬B",
                                 reflected_prescription_id=after["prescription_id"])
                    if stale:
                        after = prescriptions.update(self.db, after["prescription_id"],
                                                     {"lines": [drug(days=6, ended_on=None), lines[1]], "prep_groups": [], "mixes": []},
                                                     expected_version=after["version"], actor=self.actor)
                    else:
                        self.db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=NULL WHERE inquiry_id=?",
                                        (asked["inquiry_id"],))
                    b = self.count(21, drug_name="合成薬B", drug_code="690000002")
                    for saved in (False, True):
                        if saved:
                            self.use(after, b, line_no=2, used_quantity=21)
                        for delivery in ([], [{"position": 2, "days": 7}]):
                            result = self.read(after, paper_source=INFORM["paper_source"], explicit_deliveries=delivery,
                                               checks=[{"position": 2, "regimen_unchanged": True}],
                                               draft_uses=[] if saved else [draft(b, 2, used_quantity=21)])
                            row = result["lines"][1]
                            self.assertEqual((row["zero_delivery_check"], row["route"], row["reasons"]),
                                             (False, "review", ["residual_item_unconfirmed"]))

    def test_unscoped_reduction_checks_both_editions_before_excluding_unchanged_drugs(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        rx = self.issue(drug(), other)
        after = self.issue(drug(days=7, ended_on=None), other, institution="合成反映先")
        question = self.resolve(rx, after, target_drug="")
        uses = [draft(self.count(6), used_quantity=6),
                draft(self.count(28, drug_name="合成薬B", drug_code="690000002"), 2, used_quantity=28)]
        revised = prescriptions.update(self.db, after["prescription_id"],
                                       {"lines": [drug(), other], "prep_groups": [], "mixes": []},
                                       expected_version=after["version"], actor=self.actor)
        for paper in (rx, revised):
            first, second = self.read(paper, **INFORM, draft_uses=uses)["lines"]
            self.assertEqual((first["route"], first["reasons"]), ("review", ["residual_item_unconfirmed"]))
            self.assertTrue(second["zero_delivery_check"])
        self.db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=NULL WHERE inquiry_id=?",
                        (question["inquiry_id"],))
        for row in self.read(revised, **INFORM, draft_uses=uses)["lines"]:
            self.assertFalse(row["zero_delivery_check"])
            self.assertIn("residual_item_unconfirmed", row["reasons"])

    def test_missing_sent_edition_holds_only_the_linked_item(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue()
        after = self.issue(drug(days=7, ended_on=None), institution="合成先")
        item = self.count(21)
        question = self.resolve(rx, after, residual_item_key=item["item_key"])
        self.db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=NULL WHERE inquiry_id=?",
                        (question["inquiry_id"],))
        row, = self.read(after, **INFORM, draft_uses=[draft(item, used_quantity=21)])["lines"]
        self.assertEqual((row["zero_delivery_check"], row["route"], row["reasons"]),
                         (False, "review", ["residual_item_unconfirmed"]))
        self.assertTrue(row["double_reduction_guard"])

    def test_unidentified_stock_cannot_turn_reduced_supply_into_zero_delivery(self):
        self.issue(issued_on="2026-12-07")
        for wrong in (False, True):
            rx = self.issue(institution="合成元" + str(wrong))
            after = self.issue(drug(days=7, ended_on=None), institution="合成先" + str(wrong))
            self.resolve(rx, after, **({"residual_item_key": self.count(21)["item_key"]} if wrong else {}))
            item = self.count(21)
            for paper in (rx, after):
                for amount in ({"days": 21}, {"used_quantity": 6}):
                    row, = self.read(paper, **INFORM, explicit_deliveries=[{"position": 1, "days": 7}],
                                     draft_uses=[draft(item, **amount)])["lines"]
                    self.assertEqual((row["zero_delivery_check"], row["route"], row["reasons"]),
                                     (False, "review", ["residual_item_unconfirmed"]))

    def test_residual_already_deducted_by_inquiry_is_not_compared_to_the_smaller_supply(self):
        self.issue(issued_on="2026-12-07")
        for supplied in (7, 14):
            with self.subTest(supplied=supplied):
                rx = self.issue(institution=f"合成元{supplied}")
                rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                                   actor=self.actor, registry=kit.REGISTRY)
                after = self.issue(drug(days=supplied, ended_on=None), institution=f"合成先{supplied}")
                item = self.count(28 - supplied)
                inquiry = self.resolve(rx, after, residual_item_key=item["item_key"])
                delivery = [{"position": 1, "days": supplied}]
                request = [draft(item, days=28 - supplied)]
                preview = self.read(rx, **INFORM, explicit_deliveries=delivery, draft_uses=request)
                reflected, = self.read(after, **INFORM, draft_uses=request)["lines"]
                self.assertEqual((reflected["zero_delivery_check"], reflected["route"]), (False, "reduce_inform"))
                self.use(rx, item, days=28 - supplied)
                saved = self.read(rx, **INFORM, explicit_deliveries=delivery)
                for result in (preview, saved):
                    row, = result["lines"]
                    self.assertEqual((row["planned_days"], row["effective_days"], row["disp_days"]), (28, supplied, supplied))
                    self.assertEqual((row["zero_delivery_check"], row["route"]), (False, "reduce_inform"))
                    self.assertEqual((row["double_reduction_guard"], row["prior_inquiry_id"]), (True, inquiry["inquiry_id"]))
                self.assertFalse(self.evidence(rx)["reconciliation"]["lines"][0]["zero_delivery_check"])
                zero, = self.read(rx, **INFORM, explicit_deliveries=[{"position": 1, "days": 0}])["lines"]
                self.assertEqual((zero["zero_delivery_check"], zero["route"]), (True, "prior_inquiry"))
                other = self.count(supplied)
                separate, = self.read(after, **INFORM, draft_uses=[draft(other, used_quantity=supplied)])["lines"]
                self.assertEqual((separate["prior_inquiry_id"], separate["zero_delivery_check"]), (None, False))
                self.assertEqual(separate["reasons"], ["residual_item_unconfirmed"])

    def test_stop_and_hold_override_the_course_only_on_affected_rows_and_dates(self):
        self.issue(issued_on="2026-12-07")
        for relation in ("stop", "hold"):
            with self.subTest(relation=relation):
                change = {"relation": relation, "previous": {"position": 1}, "starts_on": DAY,
                          "confirmation": "confirmed", "evidence": "prescription"}
                later = dict(change, previous={"position": 2}, starts_on="2027-02-01")
                rx = self.issue(drug(timings=["morning"]), drug(rp_no=2, timings=["evening"]),
                                institution="合成" + relation, medication_changes=[change, later])
                rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                                   actor=self.actor, registry=kit.REGISTRY)
                item = self.count(28)
                full = self.read(rx, **INFORM, draft_uses=[draft(item, used_quantity=28)])["lines"][0]
                self.assertEqual((full["route"], full["zero_delivery_check"]), ("review", False))
                self.assertEqual(self.candidates(id=rx["prescription_id"])[rx["prescription_id"]], ["unconfirmed", ""])
                with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                    self.read(rx, **INFORM, draft_uses=[draft(item, days=7)])
                self.assertEqual(self.use(rx, item, preview=True, line_no=2, days=7)["used_quantity"], 7)
                for result in self.preview_and_register(rx, item, used_quantity=7):
                    row, other = result["lines"]
                    self.assertEqual((row["route"], row["reasons"]), ("review", ["medication_change"]))
                    self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"], row["active_days"]),
                                     (None, None, None, None))
                    self.assertEqual((row["original_days"], row["effective_days"], row["not_dispensed"]), (28, 28, False))
                    self.assertEqual((other["planned_days"], other["started_on"], other["ended_on"]), (28, DAY, END))
                self.assertIsNone(self.evidence(rx)["reconciliation"]["lines"][0]["planned_days"])

    def test_hold_after_day_registration_keeps_the_original_use_without_assigning_days(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue()
        preview, saved = self.preview_and_register(rx, self.count(), days=7)
        self.assertEqual((preview["draft_uses"][0]["days"], saved["lines"][0]["active_days"]), (7, 7))
        self.hold(rx, 1)
        result = self.read(rx, **INFORM)
        self.assertEqual(result["uses"], saved["uses"])
        row, = result["lines"]
        self.assertEqual((row["planned_days"], row["active_days"], row["reasons"]), (None, None, ["medication_change"]))

    def test_shorter_daily_schedule_preserves_confirmed_course_and_information_route(self):
        def daily(days):
            return [{"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                     "targets": [{"scope": "line", "number": 1}],
                     "value": {"pattern": "daily", "dose_days": days, "calendar_days": days}}]

        self.issue(issued_on="2026-12-07")
        rx = self.issue(instructions=daily(28))
        rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                           actor=self.actor, registry=kit.REGISTRY)
        after = self.issue(drug(days=21, ended_on=None), institution="合成反映先", instructions=daily(21))
        item = self.count()
        self.resolve(rx, after, residual_item_key=item["item_key"])
        for result, active in zip(self.preview_and_register(rx, item, days=7), (None, 7), strict=True):
            row, = result["lines"]
            self.assertEqual((row["effective_days"], row["active_days"], row["planned_days"]), (21, active, 28))
            self.assertEqual((row["route"], row["double_reduction_guard"]), ("reduce_inform", True))
        row, = self.read(rx, **INFORM, explicit_deliveries=DELIVERY)["lines"]
        self.assertEqual((row["disp_days"], row["planned_days"], row["started_on"], row["ended_on"]), (21, 28, DAY, END))

    def test_mid_course_hold_on_reflected_row_and_withdrawal_preserve_the_use(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue()
        after = self.issue(drug(drug_name="合成薬B", drug_code="690000002"), drug(), institution="合成反映先")
        self.resolve(rx, after)
        used = self.use(rx, self.count(), days=7)
        order = self.hold(after, 2)
        row, = self.read(rx, **INFORM)["lines"]
        self.assertEqual((row["route"], row["planned_days"], row["active_days"]), ("review", None, None))
        self.assertEqual(row["use_id"], used["uses"][0]["use_id"])
        edit = {"medication_changes": [], "medication_withdrawals": [{"number": 1, "reason": "withdrawn"}]}
        key = order["prescription_id"]
        preview = prescriptions.draft(self.db, edit, prescription_id=key)
        prescriptions.update(self.db, key, edit, actor=self.actor, expected_version=1, expected_digest=preview["digest"])
        restored, = self.read(rx, **INFORM)["lines"]
        self.assertEqual((restored["route"], restored["planned_days"], restored["active_days"]), ("reduce_inform", 28, 7))
        self.assertEqual(restored["use_id"], row["use_id"])

    def test_reflected_read_checks_the_source_ordinal_when_the_lines_are_reordered(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(other, drug())
        after = self.issue(drug(), other, institution="合成反映先")
        self.resolve(rx, after)
        used = self.use(after, self.count(), days=7)
        self.hold(rx, 2)
        self.assertIsNone(self.read(rx, **INFORM)["lines"][1]["planned_days"])
        row, unaffected = self.read(after, **INFORM)["lines"]
        self.assertEqual((row["route"], row["planned_days"], row["active_days"]), ("review", None, None))
        self.assertEqual((row["reasons"], row["use_id"]), (["medication_change"], used["uses"][0]["use_id"]))
        self.assertEqual(unaffected["planned_days"], 28)
        self.assertIsNone(self.evidence(after)["reconciliation"]["lines"][0]["planned_days"])

    def test_confirmed_non_daily_total_is_not_a_consecutive_day_estimate(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue(drug(days=7, ended_on=None), instructions=[alternate(7)])
        item = self.count()
        with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
            self.read(rx, draft_uses=[draft(item, days=7)])
        partial = self.read(rx, **INFORM, draft_uses=[draft(item, used_quantity=6)])["lines"][0]
        self.assertEqual((partial["route"], partial["zero_delivery_check"]), ("reduce_inform", False))
        for result in self.preview_and_register(rx, item, used_quantity=7):
            row, = result["lines"]
            self.assertEqual((row["route"], row["zero_delivery_check"], row["not_dispensed"]), ("prior_inquiry", True, False))
            self.assertEqual((row["active_days"], row["allocation"], row["ended_on"]), (None, None, "2027-01-16"))
        self.assertTrue(self.evidence(rx)["reconciliation"]["lines"][0]["zero_delivery_check"])

    def test_applied_dose_and_timing_changes_override_unchanged_check_and_old_day_estimate(self):
        self.issue(issued_on="2026-12-07")
        for label, before, after, amount, full in (
                ("減量", drug(amount="2"), drug(), 28, True), ("増量", drug(), drug(amount="2"), 28, False),
                ("時点", drug(timings=["morning"]), drug(timings=["evening"]), 7, False)):
            with self.subTest(label=label):
                rx = self.issue(before, institution="合成元" + label)
                target = self.issue(after, institution="合成先" + label)
                resolved = self.resolve(rx, target)
                item = self.count(amount)
                with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                    self.read(rx, **INFORM, draft_uses=[draft(item, days=7)])
                for result in self.preview_and_register(rx, item, used_quantity=amount):
                    row, = result["lines"]
                    self.assertEqual((row["route"], row["active_days"]), ("prior_inquiry", None))
                    self.assertIn("regimen_changed", row["reasons"])
                    self.assertEqual(row["zero_delivery_check"], full)
                    self.assertEqual(row["prior_inquiry_id"], resolved["inquiry_id"])
                    self.assertNotIn("follow_up", row)
                self.assertIn("regimen_changed", self.read(target, **INFORM)["lines"][0]["reasons"])
                self.assertIsNone(self.evidence(rx)["reconciliation"]["lines"][0]["active_days"])

    def test_draft_checks_entered_dose_and_pharmacist_confirmation_before_converting_days(self):
        rx, item = self.issue(drug(amount="2")), self.count(14)
        request = [draft(item, days=7)]
        same = [{"position": 1, "amount": "2.0", "unit": "錠"}]
        preview = self.read(rx, **INFORM, entered_values=same, draft_uses=request)
        self.assertEqual(preview["draft_uses"][0]["used_quantity"], 14)
        for inputs in ({"entered_values": [{"position": 1, "amount": "1", "unit": "錠"}], **INFORM},
                       {"checks": [{"position": 1, "regimen_unchanged": False}]}):
            with self.subTest(inputs=inputs):
                with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                    self.read(rx, **inputs, draft_uses=request)
                result = self.read(rx, **inputs, draft_uses=[draft(item, used_quantity=7)])
                self.assertEqual((result["draft_uses"][0]["used_quantity"], result["lines"][0]["route"]), (7, "prior_inquiry"))
                self.assertIn("regimen_changed", result["lines"][0]["reasons"])

    def test_applied_change_blocks_day_conversion_for_draft_preview_and_use_on_both_prescriptions(self):
        extra = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(amount="2"), extra)
        after = self.issue(extra, drug(), institution="合成反映先")
        item = self.count(28)
        other = self.count(drug_name="合成薬B", drug_code="690000002")
        self.assertEqual(self.use(rx, item, preview=True, days=7)["used_quantity"], 14)
        self.resolve(rx, after)
        for paper, number in ((rx, 1), (after, 2)):
            with self.subTest(prescription=paper["prescription_id"]):
                before = self.db.total_changes
                self.assertEqual(self.use(paper, other, preview=True, days=7)["used_quantity"], 7)
                with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                    self.read(paper, draft_uses=[draft(item, number, days=7)])
                for preview in (True, False):
                    with self.subTest(preview=preview), self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                        self.use(paper, item, preview=preview, days=7)
                self.assertEqual(before, self.db.total_changes)
                plan = self.use(paper, item, preview=True, used_quantity=7)
                item = self.use(paper, item, used_quantity=7)
                for use in (plan, item["uses"][0]):
                    self.assertEqual((use["used_quantity"], use["suggested_days"], use["suggested_end"]), (7, None, None))
                self.assertIsNone(self.read(paper)["lines"][number - 1]["active_days"])

    def test_candidate_page_and_detail_follow_applied_changes_on_the_matching_row_only(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(amount="2"), other)
        after = self.issue(other, drug(), institution="合成反映先")
        source, target = rx["prescription_id"], after["prescription_id"]
        self.assertEqual(self.candidates(), {source: ["", ""], target: ["", ""]})
        self.resolve(rx, after)
        expected = {source: ["unconfirmed", ""], target: ["", "unconfirmed"]}
        self.assertEqual(self.candidates(), expected)
        for key, reasons in expected.items():
            self.assertEqual(self.candidates(id=key), {key: reasons})
        ordinary, = api.read(self.db, "prescriptions", {"patient": self.patient, "id": source})["items"]
        self.assertNotIn("residual_day_reasons", ordinary)

    def test_competing_inquiries_block_days_but_allow_measured_quantity_on_each_side(self):
        for case, dose in (("増減", "3"), ("同量", "1"), ("同じ反映先", None)):
            with self.subTest(case=case):
                rx = self.issue(drug(amount="2"), institution="合成元" + case)
                first = self.issue(institution="合成先" + case)
                second = self.issue(drug(amount=dose), institution="合成別紙" + case) if dose else first
                self.resolve(rx, first)
                self.resolve(rx, second)
                for paper in ((rx, first, second) if dose else (rx, first)):
                    with self.subTest(prescription=paper["prescription_id"]):
                        item = self.count(28)
                        key = paper["prescription_id"]
                        before = self.db.total_changes
                        self.assertEqual(self.candidates(id=key), {key: ["unconfirmed"]})
                        with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                            self.read(paper, **INFORM, draft_uses=[draft(item, days=7)])
                        for preview in (True, False):
                            with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                                self.use(paper, item, preview=preview, days=7)
                        plan = self.use(paper, item, preview=True, used_quantity=6)
                        self.assertEqual(self.db.total_changes, before)
                        used = self.use(paper, item, used_quantity=6)
                        for use in (plan, used["uses"][0]):
                            self.assertEqual((use["used_quantity"], use["suggested_days"], use["suggested_end"]),
                                             (6, None, None))
                        row, = self.read(paper)["lines"]
                        self.assertEqual((row["route"], row["reasons"]), ("review", ["inquiry_conflict"]))
                        self.assertEqual((row["planned_days"], row["active_days"]), (None, None))

    def register_quantity_only(self, rx, item, number, *, days=7, quantity=6):
        before = self.db.total_changes
        review = dict(INFORM, checks=[dict(CHECKS[0], position=number)])
        with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
            self.read(rx, **review, draft_uses=[draft(item, number, days=days)])
        for preview in (True, False):
            with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                self.use(rx, item, line_no=number, days=days, preview=preview)
        summary = self.read(rx, **review, draft_uses=[draft(item, number, used_quantity=quantity)])
        proposal, = summary["draft_uses"]
        self.assertEqual((proposal["days"], proposal["used_quantity"]), (None, quantity))
        plan = self.use(rx, item, line_no=number, used_quantity=quantity, preview=True)
        self.assertEqual(before, self.db.total_changes)
        used = self.use(rx, item, line_no=number, used_quantity=quantity)
        for use in (plan, used["uses"][0]):
            self.assertEqual((use["used_quantity"], use["suggested_days"], use["suggested_end"]), (quantity, None, None))
        page = self.evidence(rx)["reconciliation"]
        row = page["lines"][number - 1]
        self.assertEqual((row["use_id"], row["active_days"]), (used["uses"][0]["use_id"], None))
        return used, row

    def assert_quantity_only(self, rx, item, number):
        _, row = self.register_quantity_only(rx, item, number)
        self.assertEqual((row["route"], row["prior_inquiry_id"]), ("review", None))
        self.assertEqual(row["reasons"], ["regimen_unconfirmed"])
        review = dict(INFORM, checks=[dict(CHECKS[0], position=number)])
        saved = self.read(rx, **review)["lines"][number - 1]
        self.assertEqual((saved["route"], saved["reasons"]), ("review", ["regimen_unconfirmed"]))

    def test_reordered_same_product_uses_the_unique_timing_even_when_its_dose_changed(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue(drug(amount="2", timings=["morning"]), drug(rp_no=2, timings=["evening"]))
        after = self.issue(drug(timings=["evening"]), drug(rp_no=2, timings=["morning"]), institution="合成反映先")
        self.resolve(rx, after, scope="pos:1")
        candidates = self.candidates()
        for paper, number in ((rx, 1), (after, 2)):
            with self.subTest(number=number):
                reasons = candidates[paper["prescription_id"]]
                self.assertEqual((reasons[number - 1], reasons[2 - number]), ("unconfirmed", ""))
                item = self.count(14)
                self.assertEqual(self.use(paper, item, preview=True, line_no=3 - number, days=7)["used_quantity"], 7)
                _, row = self.register_quantity_only(paper, item, number)
                self.assertEqual((row["route"], row["reasons"]), ("prior_inquiry", ["regimen_changed"]))

    def test_indistinguishable_repeated_rows_cannot_fall_back_to_position_or_old_dose(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        rx = self.issue(drug(amount="2"), drug(amount="2"), other)
        after = self.issue(drug(), drug(), other, institution="合成反映先")
        self.resolve(rx, after, scope="pos:1")
        for paper, expected in ((rx, ["unconfirmed", "", ""]), (after, ["unconfirmed", "unconfirmed", ""])):
            pid = paper["prescription_id"]
            self.assertEqual(self.candidates(id=pid)[pid], expected)
            inquiry, = self.read(paper)["basis"]["inquiries"]["items"]
            self.assertEqual((inquiry["resolution"], inquiry["reason"]), ("unapplied", "ambiguous_target"))
            self.assert_quantity_only(paper, self.count(14), 1)
        self.resolve(rx, after, scope="合成薬B、合成薬A")
        for paper in (rx, after):
            pid = paper["prescription_id"]
            self.assertEqual(self.candidates(id=pid)[pid], ["unconfirmed", "unconfirmed", ""])

    def test_conflict_elsewhere_keeps_a_matched_rows_confirmed_period_and_hold(self):
        self.issue(issued_on="2026-12-07")
        other = {"drug_name": "合成薬B", "drug_code": "690000002"}
        rx = self.issue(drug(), drug(**other))
        rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                           actor=self.actor, registry=kit.REGISTRY)
        after = self.issue(drug(**other, days=21, ended_on=None), drug(rp_no=2), institution="合成反映先")
        second = self.issue(drug(amount="2"), institution="合成別紙")
        self.resolve(rx, after, scope="合成薬A、合成薬B")
        self.use(after, self.count(7, **other), days=7)
        self.hold(rx, 2, "2027-01-26", "2027-01-27")
        self.assertIn("medication_change", self.read(after)["lines"][0]["reasons"])
        self.resolve(rx, second)
        for paper, number in ((rx, 2), (after, 1)):
            result = self.read(paper, **INFORM)
            basis = result["basis"]["effective_after_inquiry"]
            self.assertEqual(basis["applied_inquiry_ids"], [])
            matched = basis["lines"][number - 1]
            self.assertEqual((matched["source_ordinal"], matched["effective_ordinal"]), (2, 1))
            self.assertEqual(matched["sent_period"], {"days": 28, "started_on": DAY, "ended_on": END})
            row = result["lines"][number - 1]
            self.assertIn("medication_change", row["reasons"])
            self.assertEqual((row["planned_days"], row["active_days"], row["route"]), (None, None, "review"))
            self.assertEqual(self.candidates(id=paper["prescription_id"])[paper["prescription_id"]], ["unconfirmed"] * 2)
        self.register_quantity_only(rx, self.count(7, **other), 2)

    def test_hold_before_conversion_blocks_the_sent_course_on_both_papers_and_in_place(self):
        self.issue(issued_on="2026-12-07")
        for same in (False, True):
            rx = self.issue(institution="合成元" + str(same))
            rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                               actor=self.actor, registry=kit.REGISTRY)
            reduced = drug(days=7, ended_on=None)
            if same:
                answer = self.inquiry("answer", self.ask(rx), answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                after = prescriptions.update(self.db, rx["prescription_id"], {"lines": [reduced], "prep_groups": [], "mixes": []},
                                             expected_version=rx["version"], actor=self.actor)
                self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=after["prescription_id"])
            else:
                after = self.issue(reduced, institution="合成反映先")
                self.resolve(rx, after)
            self.hold(after, 1)
            for paper in ((after,) if same else (rx, after)):
                pid = paper["prescription_id"]
                with self.subTest(same=same, pid=pid):
                    self.assertEqual(self.candidates(id=pid), {pid: ["unconfirmed"]})
                    _, row = self.register_quantity_only(paper, self.count(21), 1, days=21, quantity=21)
                    self.assertEqual((row["reasons"], row["planned_days"], row["zero_delivery_check"]),
                                     (["medication_change"], None, False))

    def test_untranscribed_paper_holds_only_the_matched_row_before_and_after_inquiry(self):
        other = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        paper = {"lines": [{"drug_name": "合成薬A", "drug_code": "690000001", "rp_no": 1,
                            "code_system": "mhlw_medicine", "origin_position": 1, "origin_key": "1:1", "usage": "朝食後 隔日"},
                           {"drug_name": "合成薬B", "drug_code": "690000002", "rp_no": 2,
                            "code_system": "mhlw_medicine", "origin_position": 2, "origin_key": "2:1"}]}
        rx = self.issue(drug(), other, paper_origin=paper)
        expected = ["paper_schedule_untranscribed", ""]
        self.assertEqual(self.candidates(id=rx["prescription_id"])[rx["prescription_id"]], expected)
        self.register_quantity_only(rx, self.count(), 1)
        after = self.issue(drug(days=7, ended_on=None), other, institution="合成先")
        item = self.count(21)
        self.resolve(rx, after, residual_item_key=item["item_key"])
        for record in (rx, after):
            pid = record["prescription_id"]
            self.assertEqual(self.candidates(id=pid)[pid], expected)
        _, row = self.register_quantity_only(after, item, 1, days=21, quantity=21)
        self.assertEqual((row["original_days"], row["zero_delivery_check"]), (28, False))

    def test_new_schedule_beyond_delivery_is_checked_through_confirmed_or_proposed_days(self):
        self.issue(issued_on="2026-12-07")
        for confirmed in (True, False):
            reduced = drug(days=7, ended_on=None)
            rx = self.issue(drug() if confirmed else reduced, institution="合成元" + str(confirmed))
            if confirmed:
                rx = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                                   actor=self.actor, registry=kit.REGISTRY)
            after = self.issue(reduced, institution="合成反映先" + str(confirmed),
                               instructions=[alternate(7, starts_on="2027-01-12")])
            item = self.count(42)
            self.resolve(rx, after, residual_item_key=item["item_key"])
            shared_use = None
            for paper in (rx, after):
                pid = paper["prescription_id"]
                with self.subTest(confirmed=confirmed, pid=pid):
                    if confirmed:
                        self.assertEqual(self.candidates(id=pid), {pid: ["unconfirmed"]})
                    else:
                        self.assertEqual(self.use(paper, item, preview=True, days=7)["suggested_end"], "2027-01-10")
                    if shared_use is None:
                        used, row = self.register_quantity_only(paper, item, 1, days=21, quantity=21)
                        item = used
                        shared_use = used["uses"][0]["use_id"]
                    else:
                        row = self.evidence(paper)["reconciliation"]["lines"][0]
                        self.assertEqual(row["use_id"], shared_use)
                    if confirmed:
                        self.assertEqual((row["route"], row["planned_days"]), ("prior_inquiry", 28))
                        self.assertIn("regimen_changed", row["reasons"])

    def test_alternate_day_reduction_uses_original_count_and_keeps_single_dose_changes(self):
        self.issue(issued_on="2026-12-07")
        for meaning, before, amount, changed in (("single", "1", "1", False), ("single", "1", "2", True),
                                                 ("total", "14", "7", False)):
            rx = self.issue(drug(days=14, ended_on=None), instructions=[alternate(14, meaning=meaning, amount=before)],
                            institution="合成元" + amount)
            after = self.issue(drug(days=7, ended_on=None), instructions=[alternate(7, meaning=meaning, amount=amount)],
                               institution="合成反映先" + amount)
            item = self.count(14)
            self.resolve(rx, after, residual_item_key=item["item_key"])
            shared_use = None
            for paper in (rx, after):
                with self.subTest(amount=amount, pid=paper["prescription_id"]):
                    preview = self.read(paper, **INFORM, draft_uses=[draft(item, used_quantity=7)])
                    effective, = preview["basis"]["effective_after_inquiry"]["lines"]
                    self.assertEqual(effective["regimen_changed"], changed)
                    self.assertEqual((effective["original_total_quantity"], effective["total_quantity"]), ("14", "7"))
                    if shared_use is None:
                        used, _ = self.register_quantity_only(paper, item, 1, quantity=7)
                        item = used
                        shared_use = used["uses"][0]["use_id"]
                    else:
                        self.assertEqual(self.evidence(paper)["reconciliation"]["lines"][0]["use_id"], shared_use)
                    for result in (preview, self.read(paper, **INFORM)):
                        row, = result["lines"]
                        self.assertIsNone(row["active_days"])
                        self.assertTrue(row["double_reduction_guard"])
                        if not changed:
                            self.assertEqual((row["zero_delivery_check"], row["route"], row["reasons"]),
                                             (False, "reduce_inform", []))
                        else:
                            self.assertIn("regimen_changed", row["reasons"])

    def test_conflict_on_one_row_keeps_other_dose_changes_blocked(self):
        self.issue(issued_on="2026-12-07")
        other = {"drug_name": "合成薬B", "drug_code": "690000002"}
        extra = drug(drug_name="合成薬C", drug_code="690000003")
        rx = self.issue(drug(amount="2"), drug(**other, amount="2"), extra)
        after = self.issue(drug(**other), drug(), extra, institution="合成反映先")
        second = self.issue(drug(amount="3"), institution="合成別紙")
        self.resolve(rx, after, scope="合成薬A、合成薬B")
        self.resolve(rx, second)
        for paper, number in ((rx, 2), (after, 1)):
            with self.subTest(prescription=paper["prescription_id"]):
                result = self.read(paper)
                self.assertEqual(result["basis"]["inquiries"]["items"][0]["resolution"], "conflict")
                self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])
                self.assert_quantity_only(paper, self.count(28, **other), number)
                pid = paper["prescription_id"]
                self.assertEqual(self.candidates(id=pid), {pid: ["unconfirmed", "unconfirmed", ""]})

    def test_incompatible_units_and_potencies_block_only_the_matched_rows(self):
        self.issue(issued_on="2026-12-07")
        other = drug(drug_name="合成薬B", drug_code="690000002")
        for unit, potency, reason in (("mg", "2", "potency_mismatch"), ("g", "1", "unit_mismatch")):
            rx = self.issue(drug(amount="2", unit="mg"), other, institution="合成元" + unit)
            after = self.issue(other, drug(unit=unit, potency=potency), institution="合成先" + unit)
            self.resolve(rx, after)
            for paper, number, measured in ((rx, 1, "mg"), (after, 2, unit)):
                with self.subTest(reason=reason, prescription=paper["prescription_id"]):
                    result = self.read(paper)
                    inquiry, = result["basis"]["inquiries"]["items"]
                    self.assertEqual((inquiry["resolution"], inquiry["reason"]), ("unapplied", reason))
                    self.assert_quantity_only(paper, self.count(28, unit=measured), number)
                    pid = paper["prescription_id"]
                    self.assertEqual(self.candidates(id=pid)[pid], ["unconfirmed", ""] if number == 1 else ["", "unconfirmed"])

    def test_failed_comparison_keeps_other_changed_rows_and_the_original_use(self):
        other = {"drug_name": "合成薬B", "drug_code": "690000002"}
        extra = drug(drug_name="合成薬C", drug_code="690000003")
        rx = self.issue(drug(), drug(**other, amount="2"), extra)
        after = self.issue(drug(unit="mg"), drug(**other), extra, institution="合成反映先")
        used = self.use(rx, self.count(14, **other), days=7)
        self.assertEqual(self.read(rx)["lines"][1]["active_days"], 7)
        self.resolve(rx, after, scope="合成薬A、合成薬B、合成薬C")
        for paper in (rx, after):
            pid = paper["prescription_id"]
            self.assertEqual(self.candidates(id=pid)[pid], ["unconfirmed", "unconfirmed", ""])
            result = self.read(paper)
            self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])
            self.assertEqual(result["lines"][1]["reasons"], ["regimen_unconfirmed"])
        saved = self.evidence(rx)["reconciliation"]
        self.assertEqual((saved["uses"][0]["used_quantity"], saved["lines"][1]["active_days"]), (14, None))
        self.assertEqual(saved["lines"][1]["use_id"], used["uses"][0]["use_id"])

    def test_in_place_reflection_uses_the_sent_edition_for_dose_comparison(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue(drug(amount="2"))
        answer = self.inquiry("answer", self.ask(rx), answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        changed = prescriptions.update(self.db, rx["prescription_id"], {"lines": [drug()], "prep_groups": [], "mixes": []},
                                       expected_version=rx["version"], actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        for result in self.preview_and_register(changed, self.count(), used_quantity=7):
            row, = result["lines"]
            self.assertIn("regimen_changed", row["reasons"])
            self.assertEqual((row["route"], row["active_days"], row["zero_delivery_check"]), ("prior_inquiry", None, False))

    def test_topical_totals_and_prn_counts_guard_reduction_without_changing_regimen(self):
        self.issue(issued_on="2026-12-07")
        for unit, before, after, delivery in (
                ("g", line(form="3", amount="28", unit="g"), line(form="3", amount="21", unit="g"),
                 {"amount": "21", "unit": "g"}),
                ("錠", line(form="2", amount="2", times=10), line(form="2", amount="2", times=7), {"times": 7})):
            with self.subTest(unit=unit):
                rx = self.issue(before, institution="合成元" + unit)
                self.assertFalse(self.read(rx)["lines"][0]["double_reduction_guard"])
                supplied = self.read(rx, explicit_deliveries=[{"position": 1, **delivery}])
                self.assertTrue(supplied["lines"][0]["double_reduction_guard"])
                target = self.issue(after, institution="合成先" + unit)
                item = self.count(unit=unit)
                self.resolve(rx, target, residual_item_key=item["item_key"])
                for paper in (rx, target):
                    self.assertTrue(self.read(paper)["lines"][0]["double_reduction_guard"])
                for result in self.preview_and_register(rx, item, used_quantity=7):
                    row, = result["lines"]
                    self.assertEqual((row["route"], row["active_days"], row["double_reduction_guard"]),
                                     ("reduce_inform", None, True))

    def test_prior_inquiry_checks_item_and_line_independently_of_registered_use(self):
        rx = self.issue()
        item = self.count(28)
        resolved = self.resolve(rx, rx, residual_item_key=item["item_key"])
        zero = {"explicit_deliveries": [{"position": 1, "days": 0}]}
        before = self.read(rx, **zero)
        preview = self.read(rx, **zero, draft_uses=[draft(item, days=28)])
        used = self.use(rx, item, days=28)
        saved = self.read(rx, **zero)
        self.use(rx, used, reason="合成の取消理由")
        for result in (before, preview, saved, self.read(rx, **zero)):
            row, = result["lines"]
            self.assertEqual((row["route"], row["prior_inquiry_id"]), ("prior_inquiry", resolved["inquiry_id"]))
        other = self.count()
        mismatch = self.read(rx, **zero, draft_uses=[draft(other, days=7)])
        self.assertIsNone(mismatch["lines"][0]["prior_inquiry_id"])
        unrelated = self.count(drug_name="合成薬B", drug_code="690000002")
        two = self.issue(drug(), drug(drug_name="合成薬B", drug_code="690000002"), institution="合成別紙")
        self.resolve(two, two, residual_item_key=unrelated["item_key"])
        self.assertIsNone(self.read(two, **zero)["lines"][0]["prior_inquiry_id"])

    def test_an_unordered_recount_draft_stays_a_recheck_fact_instead_of_stopping_the_read(self):
        rx = self.issue()
        first = self.count(14, visit_id=None)
        second = self.count(14, visit_id=None)
        for item in (first, second):
            result = self.read(rx, draft_uses=[draft(item, used_quantity=7)])
            use, = result["draft_uses"]
            self.assertEqual((use["state"], use["used_quantity"]), ("recheck", 7))
            self.assertIn("recounted", use["reasons"])

    def test_prn_delivery_is_compared_to_the_reflected_count(self):
        rx = self.issue(line(form="2", times=7))
        after = self.issue(line(form="2", times=10), institution="合成反映先")
        self.resolve(rx, after)
        for times, reduced in ((10, False), (7, True)):
            result = self.read(rx, explicit_deliveries=[{"position": 1, "times": times}])
            self.assertEqual(result["lines"][0]["double_reduction_guard"], reduced)

    def test_prn_entered_count_is_not_a_change_in_single_dose(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue(line(form="2", amount="2", times=10))
        item = self.count(6)
        count = [{"position": 1, "times": 7}]
        request = [draft(item, used_quantity=6)]
        for field in ("entered_values", "explicit_deliveries"):
            with self.subTest(field=field):
                row, = self.read(rx, **INFORM, draft_uses=request, **{field: count})["lines"]
                self.assertEqual((row["route"], row["reasons"], row["active_days"]), ("reduce_inform", [], None))
        changed = [dict(count[0], amount="1", unit="錠")]
        row, = self.read(rx, **INFORM, draft_uses=request, entered_values=changed)["lines"]
        self.assertEqual((row["route"], row["reasons"]), ("prior_inquiry", ["regimen_changed"]))

    def test_name_only_use_stays_recheck_while_a_code_match_can_cover_the_course(self):
        for coded in (False, True):
            with self.subTest(coded=coded):
                rx = self.issue(institution="合成名称照合" + str(coded))
                identity = {} if coded else {"code_system": "", "drug_code": ""}
                item = self.count(28, **identity)
                if coded:
                    self.assertEqual(self.use(rx, item, preview=True, days=7)["used_quantity"], 7)
                else:
                    with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                        self.use(rx, item, preview=True, days=7)
                plan = self.use(rx, item, preview=True, used_quantity=28)
                self.assertEqual(plan["suggested_days"], 28 if coded else None)
                used = self.use(rx, item, used_quantity=28)
                self.assertEqual((used["remaining"], used["uses"][0]["suggested_days"]), (0, 28 if coded else None))
                result = self.read(rx)
                use, = result["uses"]
                self.assertEqual((use["state"], use["reasons"]), ("active" if coded else "recheck",
                                                                  [] if coded else ["name_only"]))
                row, = result["lines"]
                self.assertEqual((row["active_days"], row["zero_delivery_check"]), (28 if coded else None, coded))
                self.assertTrue(row["double_reduction_guard"])
                self.assertEqual("name_only" in row["reasons"], not coded)
                recovered = self.use(rx, used, reason="合成の訂正")
                self.assertEqual(recovered["remaining"], 28)

    def test_coded_use_follows_the_same_product_after_a_same_prescription_reorder(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(), dict(other, rp_no=2))
        item = self.count()
        used = self.use(rx, item, line_no=1, used_quantity=7)
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        edit = {"lines": [other, drug(days=21, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        result = self.read(revised)
        use, = result["uses"]
        self.assertEqual((use["state"], use["reasons"], use["line_no"], use["rp_no"]),
                         ("recheck", ["target_changed"], 1, 1))
        self.assertEqual((use["line_key"], use["prescription_version"], use["current_version"]), (None, 1, 2))
        self.assertEqual(use["use_id"], used["uses"][0]["use_id"])
        other_row, changed = result["lines"]
        self.assertEqual(use["resolved_line_key"], changed["line_key"])
        self.assertIsNone(other_row["use_id"])
        self.assertFalse(other_row["double_reduction_guard"])
        self.assertIsNone(changed["use_id"])
        self.assertIsNone(changed["active_days"])
        self.assertTrue(changed["double_reduction_guard"])
        self.assertNotIn("residual_item_unconfirmed", changed["reasons"])

    def test_use_registered_after_the_inquiry_was_sent_can_still_match_the_reflected_reduction(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(), dict(other, rp_no=2))
        item = self.count()
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        middle_edit = {"lines": [drug(), drug(drug_name="合成薬B", drug_code="690000002", days=27, rp_no=2)],
                       "prep_groups": [], "mixes": []}
        middle = prescriptions.update(self.db, rx["prescription_id"], middle_edit, expected_version=rx["version"],
                                      actor=self.actor)
        self.use(middle, item, line_no=1, used_quantity=7)
        edit = {"lines": [drug(drug_name="合成薬B", drug_code="690000002", days=27),
                          drug(days=21, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=middle["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        result = self.read(revised)
        use, = result["uses"]
        _, changed = result["lines"]
        self.assertEqual((use["prescription_version"], use["state"], use["line_key"]), (2, "recheck", None))
        self.assertEqual(use["resolved_line_key"], changed["line_key"])
        self.assertNotIn("residual_item_unconfirmed", changed["reasons"])

    def test_supply_change_after_sending_only_holds_the_drug_whose_total_changed_before_use(self):
        drugs = [dict(drug_name="合成薬" + name, drug_code=f"69000000{n}") for n, name in enumerate("ABC", 1)]

        def lines(days, *, reversed_order=False):
            entries = list(zip(drugs, days, strict=True))
            if reversed_order:
                entries.reverse()
            return [drug(rp_no=n, days=count, ended_on=None, **meta)
                    for n, (meta, count) in enumerate(entries, 1)]

        def edit(rx, rows):
            return prescriptions.update(self.db, rx["prescription_id"], {"lines": rows, "prep_groups": [], "mixes": []},
                                        expected_version=rx["version"], actor=self.actor)

        rx = self.issue(*lines([28, 28, 28]))
        items = [self.count(21, **meta) for meta in drugs]
        asks = [self.ask(rx, target_drug=meta["drug_name"], residual_item_key=item["item_key"])
                for meta, item in zip(drugs, items, strict=True)]
        answers = [self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                   for asked in asks]
        # Aは使用時に21日分、Bは途中で21日分に減らして28日分に戻す。Cは送信から使用まで28日分のまま。
        middle = edit(rx, lines([21, 21, 28]))
        before_use = edit(middle, lines([21, 28, 28]))
        for n, item in enumerate(items, 1):
            self.use(before_use, item, line_no=n, used_quantity=21)
        current = edit(before_use, lines([7, 7, 7], reversed_order=True))
        for answer in answers:
            self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=current["prescription_id"])

        result = self.read(current)
        uses = {use["item_key"]: use for use in result["uses"]}
        for n, item in enumerate(items):
            old = uses[item["item_key"]]
            target = result["lines"][2 - n]
            self.assertEqual((old["state"], old["line_key"], old["prescription_version"]), ("recheck", None, 3))
            self.assertIsNone(target["active_days"])
            self.assertFalse(target["zero_delivery_check"])
            self.assertEqual(old.get("resolved_line_key"), target["line_key"] if n == 2 else None)
            self.assertEqual("residual_item_unconfirmed" in target["reasons"], n != 2)

    def test_supply_change_between_use_and_inquiry_keeps_the_reduction_unconfirmed(self):
        for case in ("reduction", "restoration"):
            with self.subTest(case=case):
                other = drug(drug_name="合成薬B", drug_code="690000002")
                rx = self.issue(drug(), dict(other, rp_no=2), institution="合成区間" + case)
                item = self.count()
                self.use(rx, item, line_no=1, used_quantity=7)
                first_edit = {"lines": [drug(days=21, ended_on=None), drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)],
                              "prep_groups": [], "mixes": []}
                middle = prescriptions.update(self.db, rx["prescription_id"], first_edit,
                                              expected_version=rx["version"], actor=self.actor)
                sent_source = middle
                if case == "restoration":
                    restore_edit = {"lines": [drug(), drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)],
                                    "prep_groups": [], "mixes": []}
                    sent_source = prescriptions.update(self.db, rx["prescription_id"], restore_edit,
                                                       expected_version=middle["version"], actor=self.actor)
                asked = self.ask(sent_source, residual_item_key=item["item_key"])
                answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                final_days = 14 if case == "reduction" else 21
                edit = {"lines": [drug(drug_name="合成薬B", drug_code="690000002"),
                                  drug(days=final_days, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
                revised = prescriptions.update(self.db, rx["prescription_id"], edit,
                                               expected_version=sent_source["version"], actor=self.actor)
                self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
                result = self.read(revised)
                use, = result["uses"]
                _, changed = result["lines"]
                self.assertNotIn("resolved_line_key", use)
                self.assertIn("residual_item_unconfirmed", changed["reasons"])

    def test_header_or_other_drug_correction_between_use_and_inquiry_does_not_block_the_match(self):
        for case in ("note", "other"):
            with self.subTest(case=case):
                other = drug(drug_name="合成薬B", drug_code="690000002")
                rx = self.issue(drug(), dict(other, rp_no=2), institution="合成無関係" + case)
                item = self.count()
                self.use(rx, item, line_no=1, used_quantity=7)
                lines = [drug(), drug(drug_name="合成薬B", drug_code="690000002",
                                      days=27 if case == "other" else 28, rp_no=2)]
                edit = {"lines": lines, "prep_groups": [], "mixes": []}
                if case == "note":
                    edit["note"] = "合成メモ"
                middle = prescriptions.update(self.db, rx["prescription_id"], edit,
                                              expected_version=rx["version"], actor=self.actor)
                asked = self.ask(middle, residual_item_key=item["item_key"])
                answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                final = {"lines": [drug(drug_name="合成薬B", drug_code="690000002",
                                        days=27 if case == "other" else 28),
                                   drug(days=21, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
                revised = prescriptions.update(self.db, rx["prescription_id"], final,
                                               expected_version=middle["version"], actor=self.actor)
                self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
                result = self.read(revised)
                use, = result["uses"]
                _, changed = result["lines"]
                self.assertEqual(use["resolved_line_key"], changed["line_key"])
                self.assertNotIn("residual_item_unconfirmed", changed["reasons"])

    def test_topical_total_only_reduction_can_match_the_same_residual_item(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(line(form="3", amount="28", unit="g"), dict(other, rp_no=2))
        item = self.count(unit="g")
        self.use(rx, item, line_no=1, used_quantity=7)
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        edit = {"lines": [other, line(form="3", amount="21", unit="g", rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        result = self.read(revised)
        use, = result["uses"]
        _, changed = result["lines"]
        self.assertEqual(use["resolved_line_key"], changed["line_key"])
        self.assertNotIn("residual_item_unconfirmed", changed["reasons"])

    def test_topical_usage_change_blocks_the_match_even_when_the_total_reduction_matches(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(line(form="3", amount="28", unit="g"), dict(other, rp_no=2))
        item = self.count(unit="g")
        self.use(rx, item, line_no=1, used_quantity=7)
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        changed = line(form="3", amount="21", unit="g", usage="合成用法変更", rp_no=2)
        edit = {"lines": [other, changed], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        result = self.read(revised)
        use, = result["uses"]
        _, changed_row = result["lines"]
        self.assertNotIn("resolved_line_key", use)
        self.assertIn("regimen_changed", changed_row["reasons"])
        self.assertFalse(changed_row["zero_delivery_check"])

    def test_partial_use_does_not_confirm_a_larger_reflected_reduction(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(), dict(other, rp_no=2))
        item = self.count()
        self.use(rx, item, line_no=1, used_quantity=7)
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        edit = {"lines": [other, drug(days=7, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        result = self.read(revised)
        use, = result["uses"]
        _, changed = result["lines"]
        self.assertNotIn("resolved_line_key", use)
        self.assertIn("residual_item_unconfirmed", changed["reasons"])
        self.assertFalse(changed["zero_delivery_check"])

    def test_full_original_use_does_not_confirm_a_smaller_reflected_reduction(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(), dict(other, rp_no=2))
        item = self.count(28)
        self.use(rx, item, line_no=1, used_quantity=28)
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        edit = {"lines": [other, drug(days=7, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        result = self.read(revised)
        use, = result["uses"]
        _, changed = result["lines"]
        self.assertNotIn("resolved_line_key", use)
        self.assertIn("residual_item_unconfirmed", changed["reasons"])
        self.assertFalse(changed["zero_delivery_check"])

    def test_reordered_use_accepts_a_matching_proposal_as_supply_evidence_without_upgrading_it(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(), dict(other, rp_no=2))
        item = self.count()
        self.use(rx, item, line_no=1, used_quantity=7)
        asked = self.ask(rx, kind="proposal", target_drug="合成薬A", residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        edit = {"lines": [other, drug(days=21, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="partial", reflected_prescription_id=rx["prescription_id"],
                     reflected_scope="合成薬A")
        result = self.read(revised)
        use, = result["uses"]
        _, changed = result["lines"]
        self.assertEqual(use["resolved_line_key"], changed["line_key"])
        self.assertNotIn("residual_item_unconfirmed", changed["reasons"])
        self.assertIsNone(changed["prior_inquiry_id"])

    def test_reordered_use_accepts_a_verified_row_when_another_drug_blocks_the_inquiry(self):
        missing = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        rx = self.issue(drug(), missing)
        item = self.count()
        self.use(rx, item, line_no=1, used_quantity=7)
        asked = self.ask(rx, target_drug="合成薬A", residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        added = drug(drug_name="合成薬C", drug_code="690000003")
        moved = drug(days=21, ended_on=None, rp_no=2)
        edit = {"lines": [added, moved], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"],
                     reflected_scope="合成薬A、合成薬B")
        result = self.read(revised)
        evaluation, = result["basis"]["inquiries"]["items"]
        self.assertEqual(evaluation["resolution"], "unapplied")
        self.assertEqual(result["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])
        use, = result["uses"]
        _, changed = result["lines"]
        self.assertEqual(use["resolved_line_key"], changed["line_key"])
        self.assertNotIn("residual_item_unconfirmed", changed["reasons"])
        self.assertIsNone(changed["prior_inquiry_id"])

    def test_changed_use_does_not_use_a_reflection_on_another_prescription_as_supply_evidence(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(), dict(other, rp_no=2))
        target = self.issue(drug(), institution="合成別紙")
        item = self.count()
        self.use(rx, item, line_no=1, used_quantity=7)
        self.resolve(rx, target, residual_item_key=item["item_key"])
        edit = {"lines": [drug(days=7, ended_on=None), dict(other, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        result = self.read(revised)
        use, = result["uses"]
        changed, _ = result["lines"]
        self.assertNotIn("resolved_line_key", use)
        self.assertIn("residual_item_unconfirmed", changed["reasons"])

    def test_reordered_coded_use_is_checked_against_the_unit_of_the_matched_line(self):
        other = drug(drug_name="合成薬B", drug_code="690000002", unit="g")
        rx = self.issue(drug(), dict(other, rp_no=2))
        item = self.count()
        self.use(rx, item, line_no=1, used_quantity=7)
        edit = {"lines": [other, drug(rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        result = self.read(revised)
        use, = result["uses"]
        self.assertEqual((use["state"], use["reasons"]), ("recheck", ["target_changed"]))
        _, moved = result["lines"]
        self.assertEqual((moved["use_id"], moved["active_days"]), (None, None))
        self.assertTrue(moved["double_reduction_guard"])
        self.assertNotIn("residual_item_unconfirmed", moved["reasons"])

    def test_earlier_stock_requires_the_same_product_dose_and_a_complete_history(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")

        def update(rx, *lines):
            return prescriptions.update(self.db, rx["prescription_id"], dict(lines=list(lines), mixes=[], prep_groups=[]),
                                        expected_version=rx["version"], actor=self.actor)

        for case in ("other_line", "unit", "potency", "dose", "balance", "audit", "missing", "broken", "digest", "void", "removed"):
            with self.subTest(case=case):
                rx = self.issue(drug(), dict(other, rp_no=2), institution="合成" + case)
                pid = rx["prescription_id"]
                item = self.count(21)
                if case == "audit":
                    digest = self.read(rx)["basis"]["original_prescription"]["content_digest"]
                    self.db.execute("""
                        INSERT INTO pharmacy_residual_uses(item_key,patient_id,prescription_id,prescription_version,
                            prescription_digest,line_no,rp_no,drug_system,drug_key,used_quantity,created_by,created_at,updated_at)
                        VALUES(?,?,?,1,?,1,1,'mhlw_medicine','690000001',21,?,1,1)""",
                        (item["item_key"], self.patient, pid, digest, self.actor))
                else:
                    used = self.use(rx, item, line_no=1, used_quantity=21)
                if case == "void":
                    prescriptions.void(self.db, pid, "entry_error", "合成の取消", expected_version=1, actor=self.actor)
                    rx = prescriptions.restore(self.db, pid, "合成の復元", expected_version=2, actor=self.actor)
                if case == "removed":
                    rx = update(rx, other)
                detail = {"unit": dict(unit="g"), "dose": dict(amount="2"), "potency": dict(potency="2")}.get(case, {})
                source = update(rx, other, drug(rp_no=2, **detail))
                question = self.ask(source, residual_item_key=item["item_key"])
                answer = self.inquiry("answer", question, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
                current = update(source, other, drug(rp_no=2, days=7, ended_on=None, **detail))
                self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=pid)
                if case == "balance":
                    self.db.execute("UPDATE pharmacy_residual_items SET quantity=20 WHERE item_key=?", (item["item_key"],))
                if case == "digest":
                    self.db.execute("UPDATE pharmacy_residual_uses SET prescription_digest='' WHERE use_id=?",
                                    (used["uses"][0]["use_id"],))
                if case == "missing":
                    editions = impact.audited_prescriptions(self.db, current, current["version"])
                    del editions[1]
                    with patch.object(impact, "audited_prescriptions", return_value=editions):
                        result = self.read(current)
                elif case == "broken":
                    revisions = adjustments._revision_events

                    def broken_history(db, record, version):
                        for event in revisions(db, record, version):
                            if json.loads(event["after_json"])["version"] == 2:
                                yield dict(event, before_json="{}")
                            else:
                                yield event

                    with patch.object(adjustments, "_revision_events", broken_history):
                        result = self.read(current)
                else:
                    result = self.read(current)
                history, = result["uses"]
                self.assertEqual((history["state"], history["line_no"], history["line_key"]), ("recheck", 1, None))
                first, second = result["lines"]
                self.assertFalse(first["double_reduction_guard"])
                self.assertTrue(second["double_reduction_guard"])
                self.assertFalse(second["zero_delivery_check"])
                self.assertIsNone(second["active_days"])
                self.assertEqual("residual_item_unconfirmed" in second["reasons"], case != "other_line")
                self.assertEqual(history.get("resolved_line_key"), second["line_key"] if case == "other_line" else None)

    def test_repeated_product_lines_keep_a_reordered_use_unallocated_and_the_reduction_unconfirmed(self):
        morning = drug(timings=["morning"])
        evening = drug(drug_name="合成薬A夕方", timings=["evening"], rp_no=2)
        rx = self.issue(morning, evening)
        item = self.count()
        self.use(rx, item, line_no=1, used_quantity=7)
        asked = self.ask(rx, residual_item_key=item["item_key"])
        answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00", answer="合成回答", answer_source="合成先")
        edit = {"lines": [drug(drug_name="合成薬A夕方", timings=["evening"]),
                          drug(days=21, ended_on=None, timings=["morning"], rp_no=2)],
                "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.inquiry("resolve", answer, status="reflected", reflected_prescription_id=rx["prescription_id"])
        result = self.read(revised)
        use, = result["uses"]
        self.assertEqual((use["state"], use["line_key"]), ("recheck", None))
        self.assertIn("target_changed", use["reasons"])
        evening_row, morning_row = result["lines"]
        self.assertIsNone(evening_row["use_id"])
        self.assertNotIn("residual_item_unconfirmed", evening_row["reasons"])
        self.assertIsNone(morning_row["use_id"])
        self.assertIn("residual_item_unconfirmed", morning_row["reasons"])
        self.assertTrue(morning_row["double_reduction_guard"])

    def test_cancelled_coded_use_is_not_rebound_after_a_reorder(self):
        other = drug(drug_name="合成薬B", drug_code="690000002")
        rx = self.issue(drug(), dict(other, rp_no=2))
        item = self.count()
        used = self.use(rx, item, line_no=1, used_quantity=7)
        edit = {"lines": [other, drug(days=21, ended_on=None, rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        self.use(revised, used, reason="合成の取消理由")
        result = self.read(revised)
        use, = result["uses"]
        self.assertEqual((use["state"], use["line_key"]), ("cancelled", None))
        _, changed = result["lines"]
        self.assertIsNone(changed["use_id"])
        self.assertNotIn("residual_item_unconfirmed", changed["reasons"])

    def test_name_only_guard_follows_the_product_when_a_different_product_is_inserted(self):
        rx = self.issue()
        used = self.use(rx, self.count(code_system="", drug_code=""), used_quantity=7)
        edit = {"lines": [drug(drug_code="690000002"), drug(rp_no=2)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, rx["prescription_id"], edit, expected_version=rx["version"],
                                       actor=self.actor)
        result = self.read(revised)
        self.assertIsNone(result["uses"][0]["line_key"])
        other, moved = result["lines"]
        self.assertFalse(other["double_reduction_guard"])
        self.assertNotIn("name_only", other["reasons"])
        self.assertTrue(moved["double_reduction_guard"])
        self.assertIn("name_only", moved["reasons"])
        self.assertIsNone(moved["active_days"])
        self.use(revised, used, reason="合成の訂正")
        self.assertFalse(any(r["double_reduction_guard"] for r in self.read(revised)["lines"]))

    def test_legacy_name_only_guard_survives_a_code_addition_and_a_change_in_order(self):
        self.issue(issued_on="2026-12-07")
        old = historical(self.db, {"patient_id": self.patient, "issued_on": DAY,
                         "lines": [{"drug_name": "合成薬A"}]}, actor=self.actor)
        self.use(old, self.count(code_system="", drug_code=""), used_quantity=7)
        edit = {"lines": [drug(drug_code="690000002", drug_name="合成薬B"), drug(rp_no=2)],
                "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, old["prescription_id"], edit, expected_version=old["version"],
                                       actor=self.actor)
        first, moved = self.read(revised)["lines"]
        self.assertEqual((first["double_reduction_guard"], moved["double_reduction_guard"]), (False, True))
        self.assertIsNone(moved["use_id"])

    def test_name_only_guard_with_a_current_line_key_does_not_cover_the_same_product_twice(self):
        rx = self.issue(drug(timings=["morning"]), drug(rp_no=2, timings=["evening"]))
        self.use(rx, self.count(code_system="", drug_code=""), used_quantity=7, line_no=2)
        first, second = self.read(rx)["lines"]
        self.assertEqual((first["double_reduction_guard"], second["double_reduction_guard"]), (False, True))

    def test_name_only_draft_is_visible_but_not_a_trial_allocation(self):
        rx = self.issue(institution="合成名称下書き")
        item = self.count(28, code_system="", drug_code="")
        with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
            self.read(rx, draft_uses=[draft(item, days=7)])
        result = self.read(rx, draft_uses=[draft(item, used_quantity=28)])
        proposal, = result["draft_uses"]
        self.assertEqual((proposal["state"], proposal["reasons"], proposal["days"], proposal["used_quantity"]),
                         ("recheck", ["name_only"], None, 28))
        row, = result["lines"]
        self.assertEqual((row["use_id"], row["active_days"], row["zero_delivery_check"]), (None, None, False))
        self.assertFalse(row["double_reduction_guard"])
        self.assertIn("name_only", row["reasons"])

    def test_unknown_legacy_unit_never_qualifies_a_draft_or_a_saved_use(self):
        self.issue(issued_on="2026-12-07")
        old = historical(self.db, {"patient_id": self.patient, "issued_on": DAY,
                         "lines": [{"drug_name": "合成薬A"}]}, actor=self.actor)
        item = self.count(unit="日分", code_system="", drug_code="")
        for result in self.preview_and_register(old, item, used_quantity=7):
            use, = result["draft_uses"] or result["uses"]
            self.assertEqual((use["state"], use["reasons"]), ("recheck", ["name_only", "check_unit"]))
            row, = result["lines"]
            self.assertEqual((row["route"], row["active_days"], row["zero_delivery_check"]), ("review", None, False))
            self.assertIn("check_unit", row["reasons"])

    def test_units_measurements_and_inexact_balance_alone_never_change_a_plan(self):
        rx = self.issue(drug(amount="2", started_on=None, ended_on=None))
        day_item = self.count(unit="日分")
        with self.assertRaises(InvalidFields):
            self.read(rx, draft_uses=[draft(day_item, days=7)])
        item = self.count()
        a, = self.read(rx)["lines"]
        self.assertEqual((a["planned_days"], a["active_days"], a["disp_days"], a["started_on"]), (28, None, None, None))
        plain = self.read(rx, draft_uses=[draft(item, used_quantity=7)])
        self.assertIsNone(plain["draft_uses"][0]["days"])
        self.assertEqual(plain["basis"]["dispensing_plan"][0]["days"], 28)
        for request in (draft(item, days=7), draft(item, used_quantity=1.1234567890123456),
                        draft(item, used_quantity=1e-30)):
            with self.assertRaises(InvalidFields):
                self.read(rx, draft_uses=[request])
        uncertain = self.count(7.123456789012345)
        self.assertEqual(self.read(rx)["check_balance"], [uncertain["item_key"]])
        with self.assertRaises(InvalidFields):
            self.read(rx, draft_uses=[draft(uncertain, used_quantity=1)])
        last = self.count()
        self.use(rx, last, used_quantity=7)
        self.db.execute("UPDATE pharmacy_residual_items SET quantity=6 WHERE item_key=?", (last["item_key"],))
        row, = self.read(rx)["uses"]
        self.assertEqual((row["state"], row["reasons"]), ("recheck", ["check_balance"]))

    def test_duplicate_product_two_places_and_cancellation_by_another_pharmacist(self):
        rx = self.issue(drug(timings=["morning"]), drug(rp_no=2, timings=["evening"]))
        visit = self.visit()
        item = self.count(14, visit_id=visit["visit_id"])
        choices = api.read(self.db, "home-observations", {"patient": self.patient}, registry=kit.REGISTRY)["targets"]
        targets = [{k: t[k] for k in (*home._IDS, "digest")} for t in choices if t.get("item_key") == item["item_key"]]
        for source, place in (("self", "合成の自宅"), ("facility", "合成の施設")):
            values = dict(patient_id=self.patient, visit_id=visit["visit_id"], visit_version=visit["version"],
                          place_kind="bag", place=place, timing="morning", starts_on=DAY, ends_on=END, result="set",
                          source=source, precision="minute", observed_at=DAY + "T10:00", targets=targets)
            api.write(self.db, "home-observation.save", {"actor": self.actor, "values": values, "expected_version": 0,
                      "request_key": f"{int(time.time()*1000)}-{uuid.uuid4().hex}"}, actor=self.actor,
                      staff_id=self.actor, registry=kit.REGISTRY)
        with self.assertRaisesRegex(Conflict, "residual_duplicate"):
            self.read(rx, draft_uses=[draft(item, n, days=7) for n in (1, 2)])
        used = self.use(rx, item, line_no=2, days=7)
        page = self.evidence(rx)
        self.assertEqual(len(page["places"]), 2)
        self.assertEqual([r["active_days"] for r in page["reconciliation"]["lines"]], [None, 7])
        self.assertEqual(page["counts"][0]["remaining"], 7)
        with self.assertRaisesRegex(Conflict, "residual_duplicate"):
            self.read(rx, draft_uses=[draft(used, days=7)])
        with self.assertRaisesRegex(Conflict, "residual_duplicate"):
            self.use(rx, used, line_no=1, days=7)
        other = kit.staff(self.db, self.actor, codes=("pharmacy.pharmacist",))["staff_id"]
        self.use(rx, used, actor=other, reason="合成の取消理由")
        after = self.evidence(rx)
        cancelled, = after["reconciliation"]["uses"]
        self.assertEqual((cancelled["cancelled_by"], cancelled["reason"], cancelled["version"]), (other, "合成の取消理由", 2))
        self.assertEqual((cancelled["item_version"], cancelled["current_item_version"], cancelled["state"]), (1, 3, "cancelled"))
        self.assertEqual(after["counts"][0]["remaining"], 14)
        self.assertTrue(all(r["use_id"] is None for r in after["reconciliation"]["lines"]))
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.residual.cancel-use' "
                                       "AND actor_staff_id=? AND entity_id=?", (other, cancelled["use_id"])).fetchone()[0], 1)
        changed = api.write(self.db, "residual.save", {"item_key": item["item_key"], "expected_version": 3,
                            "values": {"quantity": 7, "unit": "日分"}}, actor=self.actor)["record"]
        history, = self.read(rx)["uses"]
        self.assertEqual((history["unit"], history["item_version"], history["current_item_version"]),
                         ("錠", 1, changed["version"]))

    def test_failed_registration_and_withdrawal_do_not_consume_a_draft(self):
        rx, item = self.issue(), self.count()
        preview = [draft(item, days=7)]
        self.read(rx, draft_uses=preview)
        with self.assertRaises(InvalidFields):
            self.use(rx, item, days=8)
        self.inquiry("withdraw", self.ask(rx), reason="合成の取下げ")
        result = self.read(rx, draft_uses=preview)
        self.assertEqual(result["uses"], [])
        self.assertEqual(self.evidence(rx)["counts"][0]["remaining"], 7)
        self.assertIsNone(result["lines"][0]["prior_inquiry_id"])

    def test_legacy_name_and_stale_edition_cannot_reassign_a_use(self):
        old = historical(self.db, {"patient_id": self.patient, "issued_on": DAY,
                         "lines": [{"drug_name": "合成薬A"}]}, actor=self.actor)
        item = self.count(code_system="", drug_code="")
        used = self.use(old, item, used_quantity=2)
        self.assertIsNone(self.read(old)["lines"][0]["planned_days"])
        with self.assertRaises(Conflict):
            self.read(old, draft_uses=[draft(item, used_quantity=2)])
        updated = prescriptions.update(self.db, old["prescription_id"], {"lines": [drug()], "prep_groups": [], "mixes": []},
                                       expected_version=1, actor=self.actor)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(old, explicit_deliveries=DELIVERY)
        with self.assertRaisesRegex(Conflict, "residual_duplicate"):
            self.read(updated, draft_uses=[draft(self.count(), days=2)])
        result = self.read(updated)
        row, = result["uses"]
        self.assertEqual((row["state"], row["line_key"], row["prescription_version"], row["current_version"]),
                         ("recheck", None, 1, 2))
        self.assertIn("name_only", row["reasons"])
        self.assertEqual(row["use_id"], used["uses"][0]["use_id"])
        self.assertIsNone(result["lines"][0]["active_days"])
        self.assertIn("name_only", result["lines"][0]["reasons"])
        self.assertTrue(result["lines"][0]["double_reduction_guard"])

    def test_inform_checks_history_condition_and_only_linked_provided_reports(self):
        rx = self.issue()
        visit = self.visit()
        item = self.count(visit_id=visit["visit_id"])
        options = {"paper_source": {"residual_instruction": "reduce_inform"}, "explicit_deliveries": DELIVERY}
        first, = self.read(rx, **options)["lines"]
        self.assertEqual(first["route"], "review")
        self.assertIn("medication_history_unconfirmed", first["reasons"])
        self.assertIn("regimen_unconfirmed", first["reasons"])
        self.use(rx, item, days=7)
        report = self.report(visit)
        self.provide(self.report(self.visit("2027-01-05")))
        self.assertIn("medication_history_unconfirmed", self.read(rx, **options)["lines"][0]["reasons"])
        self.provide(self.report(self.visit("2026-12-25")))
        options["checks"] = CHECKS
        row, = self.read(rx, **options)["lines"]
        self.assertEqual((row["route"], row["reasons"]), ("reduce_inform", []))
        info = row["follow_up"]
        self.assertEqual((info["reason"], info["delivery"]["days"]), ("surplus", 21))
        self.assertEqual(info["explanation_records"], [report["record_id"]])
        self.assertEqual(info["next_visit_prompt_records"], [report["record_id"]])
        self.assertEqual((info["notebook_used"], info["notebook_sources"]), (True, []))
        self.assertEqual((info["deadline_rule"], info["due_on"]), ("next_business_day", None))
        self.assertFalse(info["provision_recorded"])
        self.provide(report)
        info = self.read(rx, **options)["lines"][0]["follow_up"]
        self.assertTrue(info["provision_recorded"])
        self.assertEqual(info["records"][0]["provisions"][0]["report_id"], report["report_id"])
        changed, = self.read(rx, **options, entered_values=[{"position": 1, "amount": "2", "unit": "錠"}])["lines"]
        self.assertEqual(changed["route"], "prior_inquiry")
        self.assertIn("regimen_changed", changed["reasons"])

    def test_whitespace_storage_appearance_and_legacy_instruction(self):
        self.issue(issued_on="2026-12-07")
        rx = self.issue()
        item = self.count(storage="　 ", appearance="")
        self.use(rx, item, days=7)
        self.db.execute("UPDATE pharmacy_residual_items SET storage='　 ' WHERE item_key=?", (item["item_key"],))
        result = self.read(rx, checks=CHECKS, paper_source={"residual_instruction": "reduce_inform"})
        self.assertTrue(result["history"]["previous_prescription"])
        row, = result["lines"]
        self.assertEqual(row["route"], "review")
        self.assertTrue({"storage_unconfirmed", "appearance_unconfirmed"} <= set(row["reasons"]))
        legacy, = self.read(rx, paper_source={"residual_instruction": "inform"})["lines"]
        self.assertEqual(legacy["route"], "review")
        self.assertNotIn("follow_up", legacy)

    def test_full_stock_zero_delivery_and_non_delivery_after_prior_inquiry(self):
        rx = self.issue()
        item = self.count(28)
        options = {"paper_source": {"residual_instruction": "reduce_inform"}}
        preview, = self.read(rx, **options, draft_uses=[draft(item, days=28)])["lines"]
        self.assertEqual((preview["route"], preview["not_dispensed"], preview["disp_days"]), ("prior_inquiry", False, None))
        self.use(rx, item, days=28)
        self.assertEqual(self.read(rx, **options)["lines"][0]["route"], "prior_inquiry")
        evidence, = self.evidence(rx)["reconciliation"]["lines"]
        self.assertEqual((evidence["route"], evidence["zero_delivery_check"], evidence["not_dispensed"],
                          evidence["prior_inquiry_id"]), ("prior_inquiry", True, False, None))
        resolved = self.resolve(rx, rx)
        evidence, = self.evidence(rx)["reconciliation"]["lines"]
        self.assertEqual(evidence["prior_inquiry_id"], resolved["inquiry_id"])
        self.assertTrue(evidence["double_reduction_guard"])
        for zero in ({"position": 1, "days": 0}, {"position": 1, "amount": "0", "unit": "錠"}):
            result = self.read(rx, **options, explicit_deliveries=[zero])
            a, = result["lines"]
            self.assertEqual((a["route"], a["prior_inquiry_id"]), ("prior_inquiry", resolved["inquiry_id"]))
            self.assertTrue(a["not_dispensed"])
            self.assertNotIn("follow_up", a)
            self.assertEqual((a["planned_days"], a["started_on"], a["ended_on"]), (28, DAY, END))
            self.assertEqual(result["basis"]["explicit_deliveries"], [])
            self.assertEqual(result["non_deliveries"][0]["position"], 1)
        for bad in ([{"position": 1, "days": False}], [{"position": 1, "days": 0}, *DELIVERY],
                    [{"position": 1, "days": 0, "amount": "1", "unit": "錠"}]):
            with self.assertRaises(InvalidFields):
                self.read(rx, explicit_deliveries=bad)

    def test_quantity_only_zero_never_implies_a_day_or_a_use(self):
        rx = self.issue(line(form="3", unit="g", amount="7"))
        item = self.count(unit="g")
        options = {"paper_source": {"residual_instruction": "reduce_inform"}}
        self.assertFalse(self.read(rx, **options)["lines"][0]["zero_delivery_check"])
        for extra in ({"draft_uses": [draft(item, used_quantity=7)]},
                      {"explicit_deliveries": [{"position": 1, "amount": "0", "unit": "g"}]}):
            row, = self.read(rx, **options, **extra)["lines"]
            self.assertEqual((row["route"], row["use_id"], row["planned_days"]), ("prior_inquiry", None, None))
        self.use(rx, item, used_quantity=7)
        row, = self.read(rx, **options)["lines"]
        self.assertEqual((row["route"], row["active_days"], row["disp_days"]), ("prior_inquiry", None, None))

    def test_mixed_and_unreadable_books_never_authorize_non_delivery(self):
        rx = self.issue()
        key = self.read(rx)["lines"][0]["line_key"]
        missing = {"line_key": key, "not_dispensed": True, "source": None, "recheck_required": False}
        recorded = dict(missing, source={"days": 21}, not_dispensed=False)
        with patch("pharmacy_residual_dispensing._records", return_value=([missing, recorded], [])):
            row, = self.read(rx)["lines"]
            self.assertTrue(row["delivery_conflict"])
            self.assertFalse(row["not_dispensed"])
            conflict, = self.evidence(rx)["reconciliation"]["lines"]
            self.assertEqual((conflict["reasons"], conflict["planned_days"]), (["delivery_conflict"], 28))
            self.assertFalse(conflict["zero_delivery_check"])
        with patch("pharmacy_residual_dispensing._records", return_value=([missing], [])):
            row, = self.read(rx)["lines"]
            self.assertTrue(row["not_dispensed"])
            self.assertEqual((row["route"], row["disp_days"]), ("prior_inquiry", None))
            absent, = self.evidence(rx)["reconciliation"]["lines"]
            self.assertEqual((absent["not_dispensed"], absent["zero_delivery_check"], absent["delivery_conflict"]),
                             (True, True, False))
        with patch("pharmacy_residual_dispensing._records", side_effect=InvalidFields(["unreadable"])):
            page = self.evidence(rx)
            self.assertTrue(page["reconciliation"]["unavailable"])
            self.assertEqual(page["counts"], self.evidence(rx, reconcile="0")["counts"])

    def test_full_stock_use_and_positive_delivery_are_a_quantity_conflict(self):
        rx = self.issue(drug(amount="2"))
        item = self.count(56)
        self.use(rx, item, days=28)
        row, = self.read(rx, explicit_deliveries=DELIVERY)["lines"]
        self.assertEqual(row["delivery_quantity"]["used"], "56")
        self.assertEqual(row["delivery_quantity"]["delivered"], "42")
        self.assertEqual(row["delivery_quantity_state"], "overlap")
        self.assertTrue(row["delivery_conflict"])
        self.assertFalse(row["zero_delivery_check"])
        self.assertFalse(row["not_dispensed"])
        self.assertIn("delivery_conflict", row["reasons"])
        self.assertIn("delivery_overlap", row["reasons"])

    def test_partial_stock_use_and_delivery_compare_their_combined_quantity(self):
        cases = (([{"position": 1, "days": 21}], "matched", False, []),
                 ([{"position": 1, "amount": "41", "unit": "錠"}], "shortage", False, ["delivery_shortage"]),
                 ([{"position": 1, "amount": "43", "unit": "錠"}], "excess", True, ["delivery_conflict", "delivery_excess"]))
        for index, (delivery, state, conflict, expected) in enumerate(cases):
            with self.subTest(state=state):
                rx = self.issue(drug(amount="2"), institution=f"合成数量{index}")
                item = self.count(56)
                self.use(rx, item, days=7)
                row, = self.read(rx, explicit_deliveries=delivery)["lines"]
                self.assertEqual(row["delivery_quantity_state"], state)
                self.assertEqual(row["delivery_conflict"], conflict)
                self.assertFalse(row["zero_delivery_check"])
                self.assertEqual(row["planned_days"], 28)
                for reason in expected:
                    self.assertIn(reason, row["reasons"])

    def test_full_stock_use_and_explicit_zero_delivery_are_not_a_conflict(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=28)
        row, = self.read(rx, explicit_deliveries=[{"position": 1, "days": 0}])["lines"]
        self.assertEqual(row["delivery_quantity_state"], "matched")
        self.assertEqual(row["delivery_quantity"]["delivered"], "0")
        self.assertEqual(row["delivery_quantity"]["total"], "56")
        self.assertFalse(row["delivery_conflict"])
        self.assertTrue(row["zero_delivery_check"])
        self.assertTrue(row["not_dispensed"])

    def test_partial_stock_use_and_explicit_zero_delivery_are_a_shortage_not_a_conflict(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=7)
        row, = self.read(rx, explicit_deliveries=[{"position": 1, "days": 0}])["lines"]
        self.assertEqual(row["delivery_quantity_state"], "shortage")
        self.assertEqual(row["delivery_quantity"]["delivered"], "0")
        self.assertEqual(row["delivery_quantity"]["total"], "14")
        self.assertFalse(row["delivery_conflict"])
        self.assertTrue(row["zero_delivery_check"])
        self.assertTrue(row["not_dispensed"])
        self.assertIn("delivery_shortage", row["reasons"])

    def test_discarding_an_unsaved_use_preview_returns_to_the_saved_quantity_result(self):
        rx = self.issue(drug(amount="2"))
        item = self.count(56)
        saved = self.read(rx, explicit_deliveries=DELIVERY)
        preview = self.read(rx, explicit_deliveries=DELIVERY, draft_uses=[draft(item, days=7)])
        discarded = self.read(rx, explicit_deliveries=DELIVERY)
        self.assertIsNone(saved["lines"][0]["delivery_quantity_state"])
        self.assertEqual(preview["lines"][0]["delivery_quantity_state"], "matched")
        self.assertEqual(discarded["lines"][0]["delivery_quantity_state"], saved["lines"][0]["delivery_quantity_state"])
        self.assertEqual(discarded["revision"], saved["revision"])

    def test_late_notebook_delivery_changes_the_quantity_judgment_and_revision(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=7)
        key = self.read(rx)["lines"][0]["line_key"]
        source = {"drug_name": "合成薬A", "code_type": "2", "drug_code": "690000001",
                  "strength": "5mg", "form": "1", "amount": "2", "unit": "錠",
                  "quantity": 21, "quantity_unit": "日分", "amount_basis": "daily",
                  "usage": "合成用法", "unknown_reasons": []}
        book = {"line_key": key, "not_dispensed": False, "source": source, "recheck_required": False,
                "days": 21, "dispensed_on": "2027-01-05", "source_position": 1}
        with patch("pharmacy_residual_dispensing._records", return_value=([], [])):
            before = self.read(rx)
        with patch("pharmacy_residual_dispensing._records", return_value=([book], [])):
            after = self.read(rx)
        self.assertIsNone(before["lines"][0]["delivery_quantity_state"])
        self.assertEqual(after["lines"][0]["delivery_quantity_state"], "matched")
        self.assertNotEqual(before["revision"], after["revision"])

    def test_delivery_quantity_review_is_limited_to_the_matching_line(self):
        extra = drug(drug_name="合成薬B", drug_code="690000002", rp_no=2)
        rx = self.issue(drug(amount="2"), extra)
        self.use(rx, self.count(56), days=7)
        first, second = self.read(rx, explicit_deliveries=DELIVERY)["lines"]
        self.assertEqual(first["delivery_quantity_state"], "matched")
        self.assertIsNone(second["delivery_quantity_state"])
        self.assertNotIn("delivery_quantity", second)
        self.assertFalse(second["delivery_conflict"])

    def test_cancelling_the_stock_use_removes_the_quantity_judgment_and_changes_the_revision(self):
        rx = self.issue(drug(amount="2"))
        item = self.count(56)
        used = self.use(rx, item, days=7)
        before = self.read(rx, explicit_deliveries=DELIVERY)
        self.assertEqual(before["lines"][0]["delivery_quantity_state"], "matched")
        self.use(rx, used, reason="合成の取消理由")
        after = self.read(rx, explicit_deliveries=DELIVERY)
        row, = after["lines"]
        self.assertIsNone(row["delivery_quantity_state"])
        self.assertNotIn("delivery_quantity", row)
        self.assertFalse(row["delivery_conflict"])
        self.assertNotEqual(before["revision"], after["revision"])

    def test_confirmed_zero_and_positive_notebook_delivery_are_separate_reasons(self):
        rx = self.issue(drug(amount="2"))
        key = self.read(rx)["lines"][0]["line_key"]
        source = {"drug_name": "合成薬A", "code_type": "2", "drug_code": "690000001",
                  "strength": "5mg", "form": "1", "amount": "2", "unit": "錠",
                  "quantity": 21, "quantity_unit": "日分", "amount_basis": "daily",
                  "usage": "合成用法", "unknown_reasons": []}
        book = {"line_key": key, "not_dispensed": False, "source": source, "recheck_required": False,
                "days": 21, "dispensed_on": "2027-01-05", "source_position": 1}
        with patch("pharmacy_residual_dispensing._records", return_value=([book], [])):
            row, = self.read(rx, explicit_deliveries=[{"position": 1, "days": 0}])["lines"]
        self.assertTrue(row["delivery_conflict"])
        self.assertTrue(row["zero_positive_conflict"])
        self.assertFalse(row["zero_delivery_check"])
        self.assertFalse(row["not_dispensed"])
        self.assertIn("delivery_zero_positive", row["reasons"])

    def test_delivery_quantity_with_another_unit_is_unconfirmed_not_a_shortage(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=7)
        row, = self.read(rx, explicit_deliveries=[{"position": 1, "amount": "43", "unit": "g"}])["lines"]
        self.assertEqual(row["delivery_quantity_state"], "unconfirmed")
        self.assertEqual(row["delivery_quantity_detail"], "unit")
        self.assertFalse(row["delivery_conflict"])
        self.assertIn("delivery_unit_incomparable", row["reasons"])

    def test_notebook_delivery_outside_the_course_period_is_not_counted(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=7)
        key = self.read(rx)["lines"][0]["line_key"]
        source = {"drug_name": "合成薬A", "code_type": "2", "drug_code": "690000001",
                  "strength": "5mg", "form": "1", "amount": "2", "unit": "錠",
                  "quantity": 21, "quantity_unit": "日分", "amount_basis": "daily",
                  "usage": "合成用法", "unknown_reasons": []}
        book = {"line_key": key, "not_dispensed": False, "source": source, "recheck_required": False,
                "days": 21, "dispensed_on": "2027-02-05", "source_position": 1}
        with patch("pharmacy_residual_dispensing._records", return_value=([book], [])):
            row, = self.read(rx)["lines"]
        self.assertIsNone(row["delivery_quantity_state"])
        self.assertNotIn("delivery_quantity", row)
        self.assertFalse(row["delivery_conflict"])

    def test_delivery_days_use_the_changed_effective_dose_not_the_old_denominator(self):
        rx = self.issue(drug(amount="2"))
        after = self.issue(drug(), institution="合成減量先")
        self.resolve(rx, after)
        self.use(rx, self.count(14), used_quantity=14)
        row, = self.read(rx, explicit_deliveries=[{"position": 1, "days": 14}])["lines"]
        self.assertEqual(row["delivery_quantity_state"], "matched")
        self.assertEqual(row["delivery_quantity"]["delivered"], "14")
        self.assertEqual(row["delivery_quantity"]["total"], "28")
        self.assertFalse(row["delivery_conflict"])

    def test_delivery_without_a_quantity_basis_is_unconfirmed_not_ignored(self):
        rx = historical(self.db, {"patient_id": self.patient, "issued_on": DAY, "lines": [
            {"drug_name": "合成薬A", "code_system": "mhlw_medicine", "drug_code": "690000001",
             "line_kind": "regular", "days": 28, "quantity_unit": "錠", "started_on": DAY, "ended_on": END}]}, actor=self.actor)
        self.use(rx, self.count(56), used_quantity=14)
        row, = self.read(rx, explicit_deliveries=DELIVERY)["lines"]
        self.assertEqual(row["delivery_quantity_state"], "unconfirmed")
        self.assertEqual(row["delivery_quantity_detail"], "missing")
        self.assertFalse(row["delivery_conflict"])
        self.assertIn("delivery_detail_missing", row["reasons"])

    def test_notebook_delivery_with_unknown_quantity_basis_is_not_estimated(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=7)
        key = self.read(rx)["lines"][0]["line_key"]
        source = {"drug_name": "合成薬A", "code_type": "2", "drug_code": "690000001",
                  "strength": "5mg", "form": "1", "amount": "2", "unit": "錠",
                  "quantity": 21, "quantity_unit": "日分", "amount_basis": "unknown",
                  "usage": "合成用法", "unknown_reasons": ["quantity", "amount_basis"]}
        book = {"line_key": key, "not_dispensed": False, "source": source, "recheck_required": False,
                "days": 21, "dispensed_on": "2027-01-05", "source_position": 1}
        with patch("pharmacy_residual_dispensing._records", return_value=([book], [])):
            row, = self.read(rx)["lines"]
        self.assertEqual(row["delivery_quantity_state"], "unconfirmed")
        self.assertEqual(row["delivery_quantity_detail"], "missing")
        self.assertFalse(row["delivery_conflict"])
        self.assertIn("delivery_detail_missing", row["reasons"])

    def test_delivery_amount_and_days_that_disagree_are_unconfirmed(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=7)
        row, = self.read(rx, explicit_deliveries=[{"position": 1, "days": 21, "amount": "43", "unit": "錠"}])["lines"]
        self.assertEqual(row["delivery_quantity_state"], "unconfirmed")
        self.assertEqual(row["delivery_quantity_detail"], "inconsistent")
        self.assertFalse(row["delivery_conflict"])
        self.assertIn("delivery_detail_inconsistent", row["reasons"])

    def test_notebook_delivery_quantity_uses_the_recorded_dose_basis(self):
        rx = self.issue(drug(amount="2"))
        self.use(rx, self.count(56), days=7)
        key = self.read(rx)["lines"][0]["line_key"]
        source = {"drug_name": "合成薬A", "code_type": "2", "drug_code": "690000001",
                  "strength": "5mg", "form": "1", "amount": "1", "unit": "錠",
                  "quantity": 21, "quantity_unit": "日分", "amount_basis": "daily",
                  "usage": "合成用法", "unknown_reasons": []}
        book = {"line_key": key, "not_dispensed": False, "source": source, "recheck_required": False,
                "days": 21, "dispensed_on": "2027-01-05", "source_position": 1}
        with patch("pharmacy_residual_dispensing._records", return_value=([book], [])):
            row, = self.read(rx)["lines"]
        self.assertEqual(row["delivery_quantity_state"], "shortage")
        self.assertEqual(row["delivery_quantity"]["delivered"], "21")
        self.assertEqual(row["delivery_quantity"]["total"], "35")
        self.assertFalse(row["delivery_conflict"])

    def test_duplicate_delivery_facts_are_counted_once_and_split_delivery_is_summed(self):
        def book(key, days, date, position=1):
            source = {"drug_name": "合成薬A", "code_type": "2", "drug_code": "690000001",
                      "strength": "5mg", "form": "1", "amount": "2", "unit": "錠",
                      "quantity": days, "quantity_unit": "日分", "amount_basis": "daily", "usage": "合成用法", "unknown_reasons": []}
            return {"line_key": key, "not_dispensed": False, "source": source, "recheck_required": False,
                    "days": days, "dispensed_on": date, "source_position": position}
        cases = (
            (lambda key: [book(key, 21, "2027-01-05"), book(key, 21, "2027-01-05")], "matched", "42"),
            (lambda key: [book(key, 10, "2027-01-05"), book(key, 11, "2027-01-06")], "matched", "42"),
            (lambda key: [book(key, 10, "2027-01-05"), book(key, 10, "2027-01-06")], "split_incomplete", "40"),
        )
        for index, (books_for, state, delivered) in enumerate(cases):
            with self.subTest(case=index):
                rx = self.issue(drug(amount="2"), institution=f"合成二重読{index}")
                self.use(rx, self.count(56), days=7)
                key = self.read(rx)["lines"][0]["line_key"]
                books = books_for(key)
                with patch("pharmacy_residual_dispensing._records", return_value=(books, [])):
                    row, = self.read(rx)["lines"]
                self.assertEqual(row["delivery_quantity_state"], state)
                self.assertEqual(row["delivery_quantity"]["delivered"], delivered)
                self.assertFalse(row["delivery_conflict"])
                if state == "split_incomplete":
                    self.assertIn("delivery_split_incomplete", row["reasons"])

    def test_draft_does_not_link_an_unrelated_visit_or_provision(self):
        rx = self.issue()
        visit = self.visit()
        item = self.count(visit_id=visit["visit_id"])
        self.provide(self.report(visit))
        options = {"paper_source": {"residual_instruction": "reduce_inform"}}
        row, = self.read(rx, **options, draft_uses=[draft(item, days=7)])["lines"]
        self.assertEqual(row["follow_up"]["records"], [])
        self.assertFalse(row["follow_up"]["provision_recorded"])
        other = self.issue(institution="合成別院")
        self.use(other, item, days=7)
        self.assertEqual(self.read(rx, **options)["uses"], [])
        page = self.evidence(rx)
        self.assertEqual(page["counts"][0]["uses"][0]["scope"], "other_source")
        self.assertIsNone(page["reconciliation"]["lines"][0]["use_id"])

    def test_receipt_visit_does_not_credit_an_untouched_line(self):
        rx = self.issue(drug(), drug(drug_name="合成薬Z", drug_code="690000002"))
        visit = self.visit()
        self.provide(self.report(visit))
        receipt = api.write(self.db, "receipt.record", {"values": {"patient_id": self.patient, "channel": "visit_family",
                            "visit_id": visit["visit_id"], "received_at": DAY + "T08:00",
                            "residual_instruction": "reduce_inform"}}, actor=self.actor)["record"]
        api.write(self.db, "receipt.link", {"id": receipt["receipt_id"], "expected_version": receipt["version"],
                  "prescription": rx["prescription_id"]}, actor=self.actor)
        rx = prescriptions.prescription(self.db, rx["prescription_id"])
        self.use(rx, self.count(), days=7)
        a, z = self.evidence(rx)["reconciliation"]["lines"]
        self.assertTrue(a["follow_up"]["provision_recorded"])
        self.assertFalse(z["follow_up"]["provision_recorded"])

    def test_read_only_api_scope_restore_and_role_checks(self):
        rx = self.issue()
        receipt = api.write(self.db, "receipt.record", {"values": {"patient_id": self.patient, "channel": "original",
                            "received_at": DAY + "T08:00", "residual_instruction": "reduce_inform"}}, actor=self.actor)["record"]
        api.write(self.db, "receipt.link", {"id": receipt["receipt_id"], "expected_version": receipt["version"],
                  "prescription": rx["prescription_id"]}, actor=self.actor)
        rx = prescriptions.prescription(self.db, rx["prescription_id"])
        item = self.count()
        self.use(rx, item, days=7)
        original = self.evidence(rx, session=False)
        self.assertEqual(self.evidence(rx, reconcile="0"), original)
        page = self.evidence(rx)
        self.assertEqual(page, self.evidence(rx))
        self.assertEqual(page["reconciliation"], self.read(rx))
        self.assertEqual(page["reconciliation"]["basis"]["original_instructions"]["status"], "reduce_inform")
        for key in original.keys() - {"revision"}:
            self.assertEqual(page[key], original[key])
        with self.assertRaisesRegex(ValueError, "bad_request"):
            self.evidence(rx, actor="998")
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.evidence(rx, allowed={12})
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(rx, allowed={12})
        clerk = kit.staff(self.db, self.actor)["staff_id"]
        with self.assertRaisesRegex(ValueError, "pharmacist_required"):
            self.read(rx, actor=clerk, draft_uses=[draft(item, days=7)])
        other = kit.patient(self.db, self.actor)["patient_id"]
        homecare_links.link(self.db, other, 12, actor=self.actor)
        foreign = self.issue(patient_id=other)
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(foreign)
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.evidence(foreign)
        with self.assertRaises(InvalidFields):
            self.read(rx, draft_uses=[draft(self.count(patient_id=other), days=7)])
        self.assertEqual(page, self.evidence(rx))

    def test_same_inquiry_use_is_shared_and_existing_duplicates_are_recheck_history(self):
        rx = self.issue(drug(ended_on=None), institution="合成元")
        after = self.issue(drug(days=21, ended_on=None), institution="合成先")
        resolved = self.resolve(rx, after)
        item = self.count(14)
        first_item = self.use(rx, item, used_quantity=7)
        first_id = first_item["uses"][0]["use_id"]

        for record in (rx, after):
            with self.subTest(prescription=record["prescription_id"], stage="single"):
                result = self.read(record)
                row, = result["lines"]
                self.assertEqual([u["use_id"] for u in result["uses"]], [first_id])
                self.assertEqual(row["use_id"], first_id)
                self.assertEqual(row["prior_inquiry_id"], resolved["inquiry_id"])
                self.assertEqual(result["uses"][0].get("linked_inquiry_id"), resolved["inquiry_id"])
                self.assertEqual(self.evidence(record)["counts"][0]["remaining"], 7)

        duplicate_item = self.legacy_use(after, first_item, used_quantity=7)
        duplicate_id = self.db.execute("SELECT max(use_id) FROM pharmacy_residual_uses").fetchone()[0]
        self.assertNotEqual(duplicate_id, first_id)
        for record in (rx, after):
            with self.subTest(prescription=record["prescription_id"], stage="duplicate"):
                result = self.read(record)
                row, = result["lines"]
                self.assertEqual({u["use_id"] for u in result["uses"]}, {first_id, duplicate_id})
                self.assertIsNone(row["use_id"])
                self.assertIn("linked_use_conflict", row["reasons"])
                self.assertTrue(row["double_reduction_guard"])
                self.assertEqual({u["state"] for u in result["uses"]}, {"recheck"})

        self.use(after, duplicate_item, reason="合成の取消")
        for record in (rx, after):
            with self.subTest(prescription=record["prescription_id"], stage="cancelled"):
                result = self.read(record)
                row, = result["lines"]
                states = {u["use_id"]: u["state"] for u in result["uses"]}
                self.assertEqual(states[first_id], "active")
                self.assertEqual(states[duplicate_id], "cancelled")
                self.assertEqual(row["use_id"], first_id)
                self.assertNotIn("linked_use_conflict", row["reasons"])

    def test_same_inquiry_use_is_shared_when_the_reflected_use_is_first(self):
        rx = self.issue(drug(ended_on=None), institution="合成元逆順")
        after = self.issue(drug(days=21, ended_on=None), institution="合成先逆順")
        resolved = self.resolve(rx, after)
        item = self.count(14)
        used = self.use(after, item, used_quantity=7)
        use_id = used["uses"][0]["use_id"]
        for record in (rx, after):
            with self.subTest(prescription=record["prescription_id"]):
                result = self.read(record)
                row, = result["lines"]
                use, = result["uses"]
                self.assertEqual((use["use_id"], use["state"], use["linked_inquiry_id"]),
                                 (use_id, "active", resolved["inquiry_id"]))
                self.assertEqual(row["use_id"], use_id)
                self.assertEqual(row["prior_inquiry_id"], resolved["inquiry_id"])
                self.assertEqual(self.evidence(record)["counts"][0]["remaining"], 7)

    def test_cross_use_is_recheck_when_the_reflected_line_is_corrected(self):
        rx = self.issue(drug(ended_on=None), institution="合成元訂正")
        after = self.issue(drug(days=21, ended_on=None), institution="合成先訂正")
        self.resolve(rx, after)
        item = self.count(14)
        used = self.use(rx, item, used_quantity=7)
        use_id = used["uses"][0]["use_id"]
        result = self.read(after)
        self.assertEqual(result["lines"][0]["use_id"], use_id)
        edit = {"lines": [drug(days=14, ended_on=None)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, after["prescription_id"], edit, expected_version=after["version"],
                                       actor=self.actor)
        result = self.read(revised)
        use, = result["uses"]
        row, = result["lines"]
        self.assertEqual((use["use_id"], use["state"], use["line_key"]), (use_id, "recheck", None))
        self.assertIn("target_changed", use["reasons"])
        self.assertIsNone(row["use_id"])
        self.assertTrue(row["double_reduction_guard"])

    def test_cross_use_survives_an_unrelated_reflected_line_correction(self):
        def first():
            return drug(ended_on=None)
        def second(days=28):
            return drug(drug_name="合成薬B", drug_code="690000002", rp_no=2, days=days, ended_on=None)
        rx = self.issue(first(), institution="合成元無関係訂正")
        after = self.issue(first(), second(), institution="合成先無関係訂正")
        resolved = self.resolve(rx, after)
        item = self.count(14)
        used = self.use(rx, item, used_quantity=7)
        use_id = used["uses"][0]["use_id"]
        edit = {"lines": [first(), second(days=14)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, after["prescription_id"], edit, expected_version=after["version"],
                                       actor=self.actor)
        result = self.read(revised, **INFORM)
        use, = result["uses"]
        row = result["lines"][0]
        self.assertEqual((use["use_id"], use["state"], use["line_key"]), (use_id, "active", row["line_key"]))
        self.assertEqual(row["use_id"], use_id)
        self.assertTrue(row["double_reduction_guard"])
        self.assertNotIn("residual_item_unconfirmed", row["reasons"])
        self.assertEqual(row["prior_inquiry_id"], resolved["inquiry_id"])

    def test_reflected_use_is_recheck_after_the_reflected_prescription_is_corrected(self):
        def first():
            return drug(ended_on=None)
        def second(days=28):
            return drug(drug_name="合成薬B", drug_code="690000002", rp_no=2, days=days, ended_on=None)
        rx = self.issue(first(), institution="合成元無関係逆")
        after = self.issue(first(), second(), institution="合成先無関係逆")
        resolved = self.resolve(rx, after)
        item = self.count(14)
        used = self.use(after, item, used_quantity=7)
        use_id = used["uses"][0]["use_id"]
        edit = {"lines": [first(), second(days=14)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, after["prescription_id"], edit, expected_version=after["version"],
                                       actor=self.actor)
        for record in (rx, revised):
            with self.subTest(prescription=record["prescription_id"]):
                result = self.read(record)
                row = result["lines"][0]
                use, = result["uses"]
                self.assertEqual((use["use_id"], use["state"], use["linked_inquiry_id"]),
                                 (use_id, "recheck", resolved["inquiry_id"]))
                self.assertIn("target_changed", use["reasons"])
                self.assertIsNone(row["use_id"])

    def test_separate_inquiries_for_repeated_product_survive_an_unrelated_correction(self):
        def repeated(days, amount):
            timing = "morning" if amount == "1" else "evening"
            return drug(days=days, amount=amount, timings=[timing], ended_on=None)
        def third(days, suffix):
            return drug(drug_name="合成薬C" + suffix, drug_code="690000003", rp_no=2, days=days, ended_on=None)
        pairs = []
        for amount in ("1", "2"):
            source = self.issue(repeated(28, amount), institution="合成元同名分割" + amount)
            reflected = self.issue(repeated(21, amount), third(28, amount), institution="合成先同名分割" + amount)
            pairs.append((source, reflected, amount))

        def settle(source, reflected):
            asked = self.ask(source)
            answer = self.inquiry("answer", asked, answered_at=DAY + "T09:00",
                                  answer="合成回答", answer_source="合成先")
            return self.inquiry("resolve", answer, status="reflected",
                                reflected_prescription_id=reflected["prescription_id"])

        inquiries = [settle(source, reflected) for source, reflected, _ in pairs]
        uses = []
        for source, _, _ in pairs:
            item = self.count(14)
            used = self.use(source, item, used_quantity=7)
            uses.append(used["uses"][0]["use_id"])
        for index, (source, reflected, amount) in enumerate(pairs):
            edit = {"lines": [repeated(21, amount), third(7, amount)], "prep_groups": [], "mixes": []}
            revised = prescriptions.update(self.db, reflected["prescription_id"], edit,
                                           expected_version=reflected["version"], actor=self.actor)
            result = self.read(revised)
            row = result["lines"][0]
            use_id = uses[index]
            self.assertEqual(row["use_id"], use_id)
            use, = result["uses"]
            self.assertEqual((use["use_id"], use["state"], use["linked_inquiry_id"]),
                             (use_id, "active", inquiries[index]["inquiry_id"]))
            self.assertNotEqual(use["linked_inquiry_id"], inquiries[1 - index]["inquiry_id"])

    def test_order_review_uses_one_linked_use_from_either_endpoint(self):
        for direction in ("source", "reflected"):
            with self.subTest(direction=direction):
                rx = self.issue(drug(ended_on=None), institution="合成元" + direction)
                after = self.issue(drug(days=21, ended_on=None), institution="合成先" + direction)
                resolved = self.resolve(rx, after)
                item = self.count(14)
                recorded = rx if direction == "source" else after
                other = after if direction == "source" else rx
                used = self.use(recorded, item, used_quantity=7)
                use_id = used["uses"][0]["use_id"]
                order = api.write(self.db, "dispensing.create",
                                  {"prescription": other["prescription_id"], "expected_version": other["version"]},
                                  actor=self.actor, registry=kit.REGISTRY)["record"]
                order_id = order["order_id"]
                reply = homecare_api.read(self.db, "pharmacy/dispensing.order",
                                          {"id": order_id, "part": "pharmacist-diff"},
                                          registry=kit.REGISTRY, actor_context=self.ctx)
                diff = reply["record"]["pharmacist_diff"]
                use, = diff["residual_uses"]
                self.assertEqual((use["use_id"], use["line_no"], use["inquiry_id"]), (use_id, 1, resolved["inquiry_id"]))
                self.assertFalse(use["needs_recheck"])
                self.assertEqual([row["use_id"] for row in diff["targets"][0]["residual_links"]], [use_id])
                self.assertEqual(diff["deduplicated_inquiry_ids"], [resolved["inquiry_id"]])

    def test_order_review_keeps_a_linked_use_after_an_unrelated_reflected_correction(self):
        def first():
            return drug(ended_on=None)
        def second(days=28):
            return drug(drug_name="合成薬B", drug_code="690000002", rp_no=2, days=days, ended_on=None)
        rx = self.issue(first(), institution="合成元指図訂正")
        after = self.issue(first(), second(), institution="合成先指図訂正")
        resolved = self.resolve(rx, after)
        item = self.count(14)
        used = self.use(rx, item, used_quantity=7)
        use_id = used["uses"][0]["use_id"]
        edit = {"lines": [first(), second(days=14)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, after["prescription_id"], edit, expected_version=after["version"],
                                       actor=self.actor)
        order = api.write(self.db, "dispensing.create",
                          {"prescription": revised["prescription_id"], "expected_version": revised["version"]},
                          actor=self.actor, registry=kit.REGISTRY)["record"]
        reply = homecare_api.read(self.db, "pharmacy/dispensing.order",
                                  {"id": order["order_id"], "part": "pharmacist-diff"},
                                  registry=kit.REGISTRY, actor_context=self.ctx)
        diff = reply["record"]["pharmacist_diff"]
        use, = diff["residual_uses"]
        self.assertEqual((use["use_id"], use["line_no"], use["inquiry_id"]), (use_id, 1, resolved["inquiry_id"]))
        self.assertFalse(use["needs_recheck"])
        self.assertEqual([row["use_id"] for row in diff["targets"][0]["residual_links"]], [use_id])

    def test_order_review_marks_a_linked_use_for_recheck_after_the_target_line_is_corrected(self):
        rx = self.issue(drug(ended_on=None), institution="合成元指図対象訂正")
        after = self.issue(drug(days=21, ended_on=None), institution="合成先指図対象訂正")
        self.resolve(rx, after)
        item = self.count(14)
        used = self.use(rx, item, used_quantity=7)
        use_id = used["uses"][0]["use_id"]
        edit = {"lines": [drug(days=14, ended_on=None)], "prep_groups": [], "mixes": []}
        revised = prescriptions.update(self.db, after["prescription_id"], edit, expected_version=after["version"],
                                       actor=self.actor)
        order = api.write(self.db, "dispensing.create",
                          {"prescription": revised["prescription_id"], "expected_version": revised["version"]},
                          actor=self.actor, registry=kit.REGISTRY)["record"]
        reply = homecare_api.read(self.db, "pharmacy/dispensing.order",
                                  {"id": order["order_id"], "part": "pharmacist-diff"},
                                  registry=kit.REGISTRY, actor_context=self.ctx)
        diff = reply["record"]["pharmacist_diff"]
        use, = diff["residual_uses"]
        self.assertEqual((use["use_id"], use["line_no"]), (use_id, None))
        self.assertTrue(use["needs_recheck"])
        self.assertEqual(diff["targets"][0]["residual_links"], [])

    def test_order_review_keeps_duplicate_linked_uses_for_recheck(self):
        rx = self.issue(drug(ended_on=None), institution="合成元重複")
        after = self.issue(drug(days=21, ended_on=None), institution="合成先重複")
        self.resolve(rx, after)
        item = self.count(14)
        first_item = self.use(rx, item, used_quantity=7)
        first_id = first_item["uses"][0]["use_id"]
        duplicate_item = self.legacy_use(after, first_item, used_quantity=7)
        duplicate_id = self.db.execute("SELECT max(use_id) FROM pharmacy_residual_uses").fetchone()[0]
        order = api.write(self.db, "dispensing.create",
                          {"prescription": after["prescription_id"], "expected_version": after["version"]},
                          actor=self.actor, registry=kit.REGISTRY)["record"]
        reply = homecare_api.read(self.db, "pharmacy/dispensing.order",
                                  {"id": order["order_id"], "part": "pharmacist-diff"},
                                  registry=kit.REGISTRY, actor_context=self.ctx)
        diff = reply["record"]["pharmacist_diff"]
        self.assertEqual({row["use_id"] for row in diff["residual_uses"]}, {first_id, duplicate_id})
        self.assertEqual({row["line_no"] for row in diff["residual_uses"]}, {None})
        self.assertTrue(all(row["needs_recheck"] for row in diff["residual_uses"]))
        self.assertEqual(diff["targets"][0]["residual_links"], [])
        self.use(after, duplicate_item, reason="合成の取消")
        reply = homecare_api.read(self.db, "pharmacy/dispensing.order",
                                  {"id": order["order_id"], "part": "pharmacist-diff"},
                                  registry=kit.REGISTRY, actor_context=self.ctx)
        uses = {row["use_id"]: row for row in reply["record"]["pharmacist_diff"]["residual_uses"]}
        self.assertEqual((uses[first_id]["line_no"], uses[first_id]["needs_recheck"]), (1, False))
        self.assertTrue(uses[duplicate_id]["cancelled"])

    def test_untraceable_old_use_is_retained_and_still_blocks_a_duplicate(self):
        rx, item = self.issue(), self.count()
        self.db.execute("""
            INSERT INTO pharmacy_residual_uses(item_key,patient_id,prescription_id,prescription_version,
                prescription_digest,line_no,drug_system,drug_key,used_quantity,created_by,created_at,updated_at)
            VALUES(?,?,?,1,'',1,'mhlw_medicine','690000001',2,?,1,1)""",
            (item["item_key"], self.patient, rx["prescription_id"], self.actor))
        page = self.evidence(rx)
        row, = page["reconciliation"]["uses"]
        self.assertEqual((row["state"], row["item_version"], row["line_key"]), ("recheck", None, None))
        self.assertIn("item_version_unknown", row["reasons"])
        self.assertEqual(page["counts"][0]["remaining"], 5)
        with self.assertRaisesRegex(Conflict, "residual_duplicate"):
            self.read(rx, draft_uses=[draft(item, days=2)])
