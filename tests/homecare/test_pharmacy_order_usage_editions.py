"""#1819 #1791 残薬の使用後に行番号が別の薬へ移っても、指図の差分が別の行に結ばないことを読む。すべて合成。"""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
import pharmacy_dispensing_order_review as order_review
from test_pharmacy_medication_changes import _drug, _world

# 読取りで増えてはならない工程・台帳・担当者・監査。
_TABLES = ("pharmacy_dispensing_orders", "pharmacy_dispensing_events", "pharmacy_residual_items",
           "pharmacy_residual_uses", "staff", "audit_events")


class OrderUsageEditions(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        lines = [_drug("A", days=21), _drug("B", 2, days=21)]
        body = self.w.request(self.w.values("2026-12-05", lines))
        self.rx = self.w.write("prescription.create", body, actor=self.clerk)["record"]
        self.order_id, = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders").fetchone()
        self.workflow = self.steps()

        stock = dict(patient_id=self.w.pid, drug_name="合成薬A", quantity=7, unit="錠", reuse=True)
        saved = self.w.write("residual.save", {"values": stock})["record"]
        self.key = dict(item_key=saved["item_key"], prescription=self.rx["prescription_id"])
        use = dict(self.key, expected_version=saved["version"], used_quantity=3,
                   prescription_version=self.rx["version"])
        # 事務は使用を記録できず、何も残らない。記録は薬剤師が行う。
        before = list(self.db.iterdump())
        with self.assertRaisesRegex(ValueError, "pharmacist_required"):
            self.w.write("residual.use", use, actor=self.clerk)
        self.assertEqual(list(self.db.iterdump()), before)
        self.used = self.w.write("residual.use", use)["record"]

    def steps(self):
        order = self.db.execute("SELECT step,status,version,content_version FROM pharmacy_dispensing_orders").fetchall()
        events = self.db.execute("SELECT * FROM pharmacy_dispensing_events").fetchall()
        return [tuple(row) for row in order], [tuple(row) for row in events]

    def rows(self):
        return {table: [tuple(row) for row in self.db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in _TABLES}

    def read(self):
        session = dict(staff_id=self.w.actor, auth_method="session", resident=True)
        return homecare_api.read(self.db, "pharmacy/dispensing.order", dict(id=self.order_id, part="pharmacist-diff"),
                                 registry=kit.REGISTRY, actor_context=session)["record"]

    def diff(self):
        """同じ差分を2回読み、読取りが何も足さないことも確かめる。"""
        before, writes = self.rows(), self.db.total_changes
        first, second = self.read()["pharmacist_diff"], self.read()["pharmacist_diff"]
        self.assertEqual(first, second)
        self.assertEqual(self.db.total_changes, writes)
        self.assertEqual(self.rows(), before)
        return first

    def assert_bound_to_first_line(self):
        first, second = self.diff()["targets"]
        self.assertIn("residual_use_added", first["recheck_points"])
        self.assertEqual([use["line_no"] for use in first["residual_links"]], [1])
        self.assertNotIn("residual_use_added", second["recheck_points"])
        self.assertEqual(second["residual_links"], [])

    def assert_unbound(self, names, *, cancelled):
        diff = self.diff()
        self.assertEqual([t["effective_instruction"]["drug_name"] for t in diff["targets"]], names)
        for target in diff["targets"]:
            self.assertEqual(target["residual_links"], [])
            self.assertFalse({"residual_use_added", "residual_use_cancelled"} & set(target["recheck_points"]))
        use, = diff["residual_uses"]
        self.assertEqual((use["line_no"], use["cancelled"], use["needs_recheck"]), (None, cancelled, True))
        self.assertEqual(diff["review_status"], "partial_unavailable")
        self.assertIn(f"residual_use:{use['use_id']}", diff["unavailable_sources"])
        self.assertIn("late_evidence", diff["status_flags"])
        for flag in ("evidence_corrected", "residual_use_cancelled"):
            self.assertEqual(flag in diff["status_flags"], cancelled)

    def check(self, lines, names):
        self.assert_bound_to_first_line()
        changed = self.w.update(self.rx, lines=lines, prep_groups=[], mixes=[])
        self.assertGreater(changed["version"], self.rx["version"])
        self.assert_unbound(names, cancelled=False)
        self.w.write("residual.cancel-use", dict(self.key, expected_version=self.used["version"], reason="合成の訂正"))
        self.assert_unbound(names, cancelled=True)
        self.assertEqual(self.steps(), self.workflow)

    def test_removed_drug_moves_another_drug_to_the_used_line_number(self):
        self.check([_drug("B", days=21)], ["合成薬B"])

    def test_replaced_drug_reuses_the_used_line_number(self):
        self.check([_drug("C", days=21), _drug("B", 2, days=21)], ["合成薬C", "合成薬B"])

    def test_failed_evidence_read_never_returns_a_resolved_diff(self):
        for reader in ("_use_rows", "_inquiry_rows"):
            with self.subTest(reader=reader):
                before, writes = self.rows(), self.db.total_changes
                with patch.object(order_review, reader,
                                  side_effect=sqlite3.OperationalError("synthetic")) as failed:
                    with self.assertRaisesRegex(sqlite3.OperationalError, "synthetic"):
                        self.read()
                failed.assert_called_once()
                self.assertEqual(self.db.total_changes, writes)
                self.assertEqual(self.rows(), before)
