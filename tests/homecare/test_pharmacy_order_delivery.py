"""薬剤師の指図に、後から届いた合成手帳の記録と欠落を別々に示す。"""
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_testkit as kit
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_lifecycle as lifecycle
import pharmacy_prescriptions as prescriptions
from techo_testkit import oral_rp
from test_pharmacy_dispensing_ordered_pairs import _pairs
import test_pharmacy_dispensing_order_review as orders
import test_pharmacy_residual_dispensing as books
from test_pharmacy_medication_changes import _drug


class Delivery(TestCase):
    def setUp(self):
        self.c = books.ResidualDispensing()
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.pid = self.c.issue(books._drug(), books._drug(2))
        with transaction(self.c.db):
            order = dispensing.from_registration_tx(self.c.db, prescriptions.prescription(self.c.db, self.pid), self.c.actor)
        self.params = dict(id=order["order_id"], patient=self.c.patient, prescription=self.pid,
                           prescription_version=1, part="handoff", version=order["version"])

    def read(self):
        before = self.c.db.total_changes
        data = homecare_api.read(self.c.db, "pharmacy/dispensing.order", self.params, registry=kit.REGISTRY,
                                 allowed={11}, actor_context=dict(staff_id=self.c.actor, resident=True, auth_method="session"))
        self.assertEqual(before, self.c.db.total_changes)
        self.assertFalse(any(row["kind"] == "not_dispensed" for row in data["handoff"]["links"]))
        return data["handoff"]["diff"]["targets"]

    def test_add_and_unlink_never_infer_zero_for_the_other_drug(self):
        first = self.read()
        self.assertEqual([t["delivery"]["state"] for t in first], ["unlinked"] * 2)
        key = self.c.link(self.pid, lines=oral_rp(days=19),
                          pairs=[*_pairs(1), {"prescription_position": 2, "unmatched_reason": "missing"}])
        a, b = self.read()
        self.assertEqual([a, b], self.read())
        self.assertFalse(a["non_dispensed"] or b["non_dispensed"])
        self.assertNotEqual(a["delivery"]["revision"], first[0]["delivery"]["revision"])
        self.assertEqual([a["delivery"]["state"], b["delivery"]["state"]], ["recorded", "missing"])
        row, = a["delivery"]["records"]
        self.assertGreater(row["read_at"], 0)
        self.assertEqual((row["read_source_id"], row["version"], row["days"]), (key, 2, 19))
        self.assertEqual((a["effective_instruction"]["days"], a["delivery"]["planned_days"]), (28, 28))
        self.assertIn("delivery_missing", b["recheck_points"])
        self.assertNotIn("source", row)
        with transaction(self.c.db):
            lifecycle.change_tx(self.c.db, kit.REGISTRY, self.c.patient, key, **self.c.access,
                                expected_patient_version=1, action="unlink", expected_version=2, reason="wrong_link")
        self.assertEqual(self.read(), first)

    def test_prescribed_reflected_book_and_unsaved_days_do_not_replace_each_other(self):
        answer = self.c.answered(self.pid, books._drug()["drug_name"])
        reflected = self.c.issue(books._drug(days=21), books._drug(2, rp=2), institution="合成反映先")
        self.c.inquiry("resolve", answer, status="partial", reflected_prescription_id=reflected, reflected_scope="pos:1")
        self.c.link(self.pid, lines=oral_rp(days=19),
                    pairs=[*_pairs(1), {"prescription_position": 2, "unmatched_reason": "missing"}])
        before = self.read()
        preview = self.c.read(self.pid, expected_version=1, explicit_deliveries=[{"position": 1, "days": 20}])
        self.assertEqual(preview["explicit_deliveries"][0]["days"], 20)
        self.assertEqual(before, self.read())
        a, b = before
        delivery = a["delivery"]
        self.assertEqual((delivery["original_days"], delivery["effective_days"], delivery["records"][0]["days"]),
                         (28, 21, 19))
        self.assertEqual((a["effective_instruction"]["days"], b["effective_instruction"]["days"]), (21, 28))
        self.assertEqual((b["delivery"]["state"], b["non_dispensed"]), ("missing", False))
        self.assertNotIn("reported_quantity", delivery)

    def test_missing_and_failed_are_distinct(self):
        with patch("pharmacy_order_delivery.reconciliation.read", side_effect=InvalidFields(["unreadable"])):
            self.assertEqual([t["delivery"]["state"] for t in self.read()], ["unavailable"] * 2)


class BatchReading(TestCase):
    def test_one_and_sixty_use_the_same_number_of_queries(self):
        counts = []
        for size in (1, 60):
            case = orders.RealEvidence()
            self.addCleanup(case.doCleanups)
            case.setUp()
            rows = [dict(_drug("A", started_on="2026-12-29", ended_on="2027-01-25"),
                         drug_code=f"69000{i:04}", drug_name=f"合成薬{i}") for i in range(1, size + 1)]
            rx = case.w.create("2026-12-29", rows)
            before, trace = case.db.total_changes, []
            case.db.set_trace_callback(trace.append)
            try:
                diff = case.diff(rx)
            finally:
                case.db.set_trace_callback(None)
            self.assertEqual(before, case.db.total_changes)
            self.assertEqual([t["delivery"]["state"] for t in diff["targets"]], ["unlinked"] * size)
            counts.append(len(trace))
        self.assertEqual(counts[0], counts[1])


class SharedRecords(TestCase):
    def handoff(self, case, order, rx):
        before = case.db.total_changes
        params = dict(id=order["order_id"], patient=case.patient, prescription=rx["prescription_id"],
                      prescription_version=rx["version"], part="handoff", version=order["version"])
        view = homecare_api.read(case.db, "pharmacy/dispensing.order", params, registry=kit.REGISTRY,
                                 allowed={11}, actor_context=case.ctx)["handoff"]
        self.assertEqual(case.db.total_changes, before)
        return view

    def test_period_confirmation_preserves_the_use_version_without_a_current_line_link(self):
        import test_pharmacy_residual_reconciliation as cases

        case = cases.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        rx = case.issue()
        with transaction(case.db):
            order = dispensing.from_registration_tx(case.db, rx, case.actor)
        used = case.use(rx, case.count(), used_quantity=7)
        current = prescriptions.confirm_periods(case.db, rx["prescription_id"], expected_version=1,
                                                actor=case.actor, registry=kit.REGISTRY)
        self.assertEqual(current["version"], 2)
        view = self.handoff(case, order, current)
        link, = [r for r in view["links"] if r["kind"] == "on_hand"]
        self.assertEqual((link["destination"], link["line"], link["target_key"]), ("residual", None, None))
        self.assertEqual(link["target"]["prescriptionVersion"], 1)
        self.assertEqual(link["use_id"], used["uses"][0]["use_id"])
        target, = view["diff"]["targets"]
        self.assertEqual(target["delivery"]["use_id"], link["use_id"])
        self.assertEqual(target["residual_links"], [])

    def test_nonadjacent_members_of_a_reflected_rp_match_only_by_unique_line_key(self):
        import test_pharmacy_residual_reconciliation as cases

        case = cases.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        a, b, c = [cases.drug(drug_name=f"合成薬{name}", drug_code=f"69000000{i}") for i, name in enumerate("ABC", 1)]
        rx = case.issue(a, b, c)
        with transaction(case.db):
            order = dispensing.from_registration_tx(case.db, rx, case.actor)
        other = case.issue(dict(a, days=21, ended_on=None), dict(c, days=21, ended_on=None),
                           dict(b, rp_no=2), institution="合成反映先")
        answer = case.inquiry("answer", case.ask(rx), answered_at="2027-01-04T09:00", answer="合成回答", answer_source="合成先")
        case.inquiry("resolve", answer, status="partial", reflected_prescription_id=other["prescription_id"],
                     reflected_scope="pos:1,pos:3")
        review = case.read(rx)
        rows = review["basis"]["effective_after_inquiry"]["lines"]
        self.assertEqual([r["position"] for r in rows], [1, 3, 2])
        targets = self.handoff(case, order, rx)["diff"]["targets"]
        self.assertEqual([(t["target_key"], t["delivery"]["effective_days"]) for t in targets],
                         [("line:1", 21), ("line:2", 28), ("line:3", 21)])
        self.assertEqual([r["applied_inquiry_id"] for r in rows],
                         [answer["inquiry_id"], answer["inquiry_id"], None])
        for broken in (rows[:-1], [rows[0], rows[1], rows[1]]):
            effective = dict(review["basis"]["effective_after_inquiry"], lines=broken)
            basis = dict(review["basis"], effective_after_inquiry=effective)
            with patch("pharmacy_order_delivery.reconciliation.read", return_value=dict(review, basis=basis)):
                targets = self.handoff(case, order, rx)["diff"]["targets"]
                self.assertEqual([t["delivery"]["state"] for t in targets], ["unavailable"] * 3)

    def test_both_orders_open_one_use_until_cancellation(self):
        import test_pharmacy_residual_reconciliation as cases

        case = cases.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        source = case.issue()
        other = case.issue(cases.drug(days=21, ended_on="2027-01-24"), institution="合成反映先")
        item = case.count(14)
        case.resolve(source, other, residual_item_key=item["item_key"])
        with transaction(case.db):
            orders = [dispensing.from_registration_tx(case.db, rx, case.actor) for rx in (source, other)]

        def links():
            seen = []
            for order, rx in zip(orders, (source, other), strict=True):
                view = self.handoff(case, order, rx)
                for row in view["links"]:
                    if row["kind"] == "on_hand":
                        self.assertEqual(view["diff"]["targets"][0]["delivery"]["use_id"], row["use_id"])
                        seen.append((row["use_id"], row["target"]["prescription"], row["line"]))
            return seen

        self.assertEqual(links(), [])
        used = case.use(source, item, used_quantity=7)
        ident = used["uses"][0]["use_id"]
        self.assertEqual(links(), [(ident, source["prescription_id"], 1), (ident, source["prescription_id"], None)])
        case.use(source, used, reason="合成取消")
        self.assertEqual(links(), [])

    def test_instruction_dates_cover_the_entire_course(self):
        import test_pharmacy_residual_course_session as cases

        for action, periods in cases.PERIODS.items():
            with self.subTest(action=action):
                case = cases.ResidualCourseSession()
                self.addCleanup(case.doCleanups)
                case.setUp()
                case.register()
                case.answer_21_days()
                spec = case.split_body(action, case.course()["revision"])
                rx = case.ok("薬剤師", "prescription.update", spec)["record"]
                order = case.db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                                        (rx["prescription_id"],)).fetchone()[0]
                session = dict(staff_id=case.pharmacist, auth_method="session", resident=True)
                before = case.db.total_changes
                data = homecare_api.read(case.db, "pharmacy/dispensing.order", dict(id=order, part="pharmacist-diff"),
                                         registry=kit.REGISTRY, allowed={11}, actor_context=session)
                self.assertEqual(before, case.db.total_changes)
                a, b, z = data["record"]["pharmacist_diff"]["targets"]  # 処方の3剤。期間の選択があるのは A だけ。
                self.assertEqual({k: a["effective_instruction"][k] for k in periods["course"]}, periods["course"])
                self.assertEqual(a["delivery"]["course"]["supply"], periods["supply"])
                self.assertNotIn("course", b["delivery"])
                self.assertNotIn("course", z["delivery"])
                if action == "residual_first":
                    self.assertIn("residual_planned", a["recheck_points"])
                    self.assertEqual(a["delivery"]["allocation"]["outstanding_quantity"], 14)
