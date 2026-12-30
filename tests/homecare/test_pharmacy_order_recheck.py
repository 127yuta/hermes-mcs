"""#1819 原本差と指図作成後の根拠を、一時DBと架空の薬で検査する。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_store import transaction
import homecare_testkit as kit
import pharmacy_dispensing as dispensing
import pharmacy_order_recheck as recheck
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _drug, _world


class OrderRecheck(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        w = self.enterContext(_world(self.db))
        drug = _drug("A", days=21)
        origin = {"lines": [{"drug_name": drug["drug_name"], "drug_code": drug["drug_code"],
                             "code_type": "receipt", "code_system": drug["code_system"],
                             "days": 28, "rp_no": 1, "origin_position": 1, "origin_key": "1:1"}]}
        saved = w.create("2026-12-05", [drug], note="合成の備考")
        self.origin = origin
        with transaction(self.db):
            recheck.paper.save_paper_origin_tx(self.db, saved["prescription_id"], 1, w.pid, w.actor, origin,
                                               basis="rx_original")
        self.rx = prescriptions.prescription(self.db, saved["prescription_id"])
        self.order = dict(self.db.execute("SELECT * FROM pharmacy_dispensing_orders").fetchone())
        self.order.update(current_version=self.rx["version"], current_digest=dispensing.content_digest(self.rx))
        self.w = w
        self.ids = dict(patient_id=w.pid, prescription_id=self.rx["prescription_id"])

    def evidence(self, *, orders=None, rx=None, uses=(), inquiries=()):
        data = {"inquiries": inquiries, "residual_uses": uses,
                "targets": [{"line_no": 1, "target_key": "line:1", "recheck_points": []}],
                "unavailable_sources": ["original_diff", "evidence_recheck"]}
        before = deepcopy((self.rx, self.order, uses, inquiries))
        writes = self.db.total_changes
        recheck.attach(self.db, orders or self.order, rx or self.rx, data)
        self.assertEqual(self.db.total_changes, writes)
        self.assertEqual((self.rx, self.order, uses, inquiries), before)
        return data

    def test_paper_comparison_never_copies_the_original_or_a_private_note(self):
        rx = {**self.rx, "lines": [dict(self.rx["lines"][0], position=42)]}
        changes = self.evidence(rx=rx)["targets"][0]["original_diff"]
        self.assertIn("days", changes["fields"])
        self.assertEqual(changes["original_version"], 1)
        self.assertEqual(set(changes), {"fields", "original_version"})
        self.assertNotIn("合成の備考", str(changes))

    def test_manual_origin_and_later_first_record_are_not_originals(self):
        manual = self.w.create("2026-12-06", [_drug("A", days=21)], paper_origin=self.origin)
        other = self.w.create("2026-12-07", [_drug("A", days=21)])
        later = self.w.update(other, paper_origin=self.origin)
        for version, rx in enumerate((manual, later), 1):
            with self.subTest(version=version):
                original = recheck.paper.original_paper_origin(self.db, rx["prescription_id"])
                self.assertEqual((original["version"], original["basis"]), (version, "corrected"))
                order = dict(self.order, prescription_id=rx["prescription_id"], current_version=rx["version"],
                             current_digest=dispensing.content_digest(rx))
                view = self.evidence(orders=order, rx=rx)
                self.assertIn("original_diff", view["unavailable_sources"])
                self.assertNotIn("original_diff", view["targets"][0])

    def test_replaced_drug_cannot_inherit_the_removed_rows_difference(self):
        rx = {**self.rx, "lines": [_drug("B")]}
        view = self.evidence(rx=rx)
        self.assertNotIn("original_diff", view["targets"][0])
        self.assertIn("original_line_unmatched", view["targets"][0]["recheck_points"])
        self.assertIn("original_diff", view["unavailable_sources"])

    def test_unavailable_paper_has_no_line_binding(self):
        for extra in (dict(stale=True), dict(status="cancelled"), dict(current_version=2)):
            with self.subTest(extra=extra):
                view = self.evidence(orders=dict(self.order, **extra))
                self.assertIn("original_diff", view["unavailable_sources"])
                self.assertNotIn("original_diff", view["targets"][0])
        with patch.object(recheck.paper, "original_paper_origin", return_value=None):
            self.assertNotIn("original_diff", self.evidence()["targets"][0])

    def test_historical_stop_is_not_counted_as_a_current_line(self):
        targets = [{"line_no": 1, "target_key": "line:1", "recheck_points": []},
                   {"line_no": None, "target_key": "change:1", "recheck_points": []}]
        ev = dict(inquiries=[], residual_uses=[], targets=targets, unavailable_sources=["original_diff"])
        stop = dict(relation="stop", confirmation="confirmed", starts_on="2026-12-07")
        rx = dict(self.rx, medication_changes=[stop])
        recheck.attach(self.db, self.order, rx, ev)
        self.assertEqual(targets[1]["change_first"], "2026-12-07")
        self.assertNotIn("change_first", targets[0])
        self.assertNotIn("original_diff", targets[1])
        self.assertIn("days", targets[0]["original_diff"]["fields"])
        self.assertTrue(targets[0]["period_unknown"])
        self.assertNotIn("period_unknown", targets[1])

    def test_change_date_and_unconfirmed_period_require_a_current_applicable_line(self):
        prior = dict(relation="switch", confirmation="confirmed", position=1, starts_on="2026-12-07")
        for changes, expected in (([prior], "2026-12-07"), ([dict(prior, confirmation="pending")], None),
                                  ([prior, dict(prior, starts_on="2026-12-09")], None)):
            rx = dict(self.rx, medication_changes=changes, period_confirmed_at=1, period_confirmed_by=self.w.actor)
            target, = self.evidence(rx=rx)["targets"]
            self.assertEqual(target.get("change_first"), expected)
            self.assertNotIn("period_unknown", target)

    def test_late_inquiry_does_not_select_a_line_from_free_text(self):
        sent = dict(self.ids, status="sent", updated_at=self.order["created_at"] + 1, target_drug="合成薬A")
        first = self.evidence(inquiries=[sent])
        self.assertTrue(first["late_evidence"])
        self.assertEqual(first["targets"][0]["recheck_points"], [])
        for fields in (dict(status="draft"), dict(patient_id=99999), dict(prescription_id=99999),
                       dict(updated_at=self.order["created_at"])):
            self.assertNotIn("late_evidence", self.evidence(inquiries=[dict(sent, **fields)]))

    def test_use_cancellation_must_not_target_a_reused_line_number(self):
        use = dict(self.ids, line_no=1, updated_at=self.order["created_at"] + 1, cancelled_at=1,
                   prescription_version=self.rx["version"], prescription_digest=self.order["current_digest"])
        late = self.evidence(uses=[use, use])
        self.assertTrue(late["evidence_corrected"])
        self.assertEqual(late["targets"][0]["recheck_points"], ["residual_use_cancelled"])
        for fields in (dict(prescription_version=2), dict(line_no=True), dict(unavailable=True), dict(line_no=2),
                       dict(prescription_digest="unrelated"), dict(prescription_digest=None)):
            old = self.evidence(uses=[dict(use, **fields)])
            self.assertIn("evidence_recheck", old["unavailable_sources"])
            self.assertEqual(old["targets"][0]["recheck_points"], [])
            self.assertIsNone(old["residual_uses"][0]["line_no"])
        for stale in (dict(stale=True), dict(current_version=2), dict(status="cancelled")):
            old = self.evidence(orders=dict(self.order, **stale), uses=[use])
            self.assertEqual(old["targets"][0]["recheck_points"], [])
            self.assertIsNone(old["residual_uses"][0]["line_no"])

    def test_detail_after_use_and_cancellation_is_read_only(self):
        def read(actor):
            session = dict(staff_id=actor, auth_method="session", resident=True)
            query = dict(id=self.order["order_id"], part="pharmacist-diff")
            before = self.db.total_changes
            record = homecare_api.read(self.db, "pharmacy/dispensing.order", query, registry=kit.REGISTRY,
                                       actor_context=session)["record"]
            self.assertEqual(before, self.db.total_changes)
            return record

        actor = self.w.actor
        clerk = kit.staff(self.db, actor)["staff_id"]
        stock = dict(patient_id=self.w.pid, drug_name="合成薬A", quantity=7, unit="錠", reuse=True)
        saved = self.w.write("residual.save", {"values": stock})["record"]
        req = dict(item_key=saved["item_key"], prescription=self.rx["prescription_id"])
        used = self.w.write("residual.use", dict(req, expected_version=saved["version"], used_quantity=3,
                                                 prescription_version=self.rx["version"]))["record"]
        self.assertNotIn("pharmacist_diff", read(clerk))
        first = read(actor)["pharmacist_diff"]
        target, = first["targets"]
        self.assertIn("days", target["original_diff"]["fields"])
        self.assertIn("residual_use_added", target["recheck_points"])
        self.assertIn("late_evidence", first["status_flags"])
        self.w.write("residual.cancel-use", dict(req, expected_version=used["version"], reason="合成の訂正"))
        second = read(actor)["pharmacist_diff"]
        self.assertIn("evidence_corrected", second["status_flags"])
        self.assertIn("residual_use_cancelled", second["targets"][0]["recheck_points"])
        self.assertNotIn("residual_use_added", second["targets"][0]["recheck_points"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_dispensing_orders").fetchone()[0], 1)
