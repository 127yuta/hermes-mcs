"""手持ちと交付の内訳を、合成の一時台帳で比較する。"""
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import test_pharmacy_residual_reconciliation as cases


class DeliveryBalance(TestCase):
    def setUp(self):
        self.case = cases.ResidualReconciliation()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.rx = self.case.issue(cases.drug(amount="2"), cases.drug(drug_code="690000002", drug_name="合成薬B", rp_no=2))

    def read(self, **delivery):
        rows = [{"position": 1, **delivery}] if delivery else []
        return self.case.read(self.rx, explicit_deliveries=rows)

    def test_full_stock_and_positive_delivery_require_only_this_line_to_be_reviewed(self):
        used = self.case.use(self.rx, self.case.count(56), used_quantity=56)
        before = self.read()
        a, b = before["lines"]
        self.assertTrue(a["full_stock"] and a["zero_delivery_check"])
        self.assertFalse(a["not_dispensed"])
        for delivery in ({"days": 21}, {"amount": "42", "unit": "錠"}):
            first, second = self.read(**delivery)["lines"]
            self.assertEqual(second, b)
            self.assertTrue(first["delivery_conflict"] and first["double_reduction_guard"])
            self.assertFalse(first["not_dispensed"] or first["zero_delivery_check"])
            self.assertEqual(first["delivery_reasons"], ["full_stock_and_delivery"])
            self.assertEqual(first["planned_days"], 28)
        zero = self.read(days=0)["lines"][0]
        self.assertTrue(zero["not_dispensed"] and zero["delivery_preview"])
        self.assertFalse(zero["delivery_conflict"])
        self.assertEqual(before, self.read())
        self.case.use(self.rx, used, reason="合成の取消")
        self.assertNotIn("full_stock_and_delivery", self.read(days=21)["lines"][0]["delivery_reasons"])

    def test_quantity_must_balance_without_altering_course_or_turning_unit_errors_into_zero(self):
        self.case.use(self.rx, self.case.count(14), used_quantity=14)
        for amount, unit, reason in (("42", "錠", None), ("41", "錠", "delivery_shortage"),
                                     ("43", "錠", "delivery_excess"), ("42", "g", "delivery_unit_mismatch")):
            with self.subTest(amount=amount, unit=unit):
                row = self.read(amount=amount, unit=unit)["lines"][0]
                self.assertEqual(row["delivery_reasons"], [reason] if reason else [])
                self.assertEqual(row["delivery_conflict"], reason in ("delivery_shortage", "delivery_excess"))
                self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"]), (28, cases.DAY, cases.END))
                self.assertFalse(row["not_dispensed"] or row["zero_delivery_check"])
        self.assertEqual(self.read(days=21)["lines"][0]["delivery_reasons"], [])

    def test_explicit_zero_with_only_partial_stock_is_short_even_without_a_book(self):
        self.case.use(self.rx, self.case.count(14), used_quantity=14)
        before = self.read()
        self.assertEqual(before["lines"][0]["delivery_reasons"], [])
        for inputs in (dict(days=0), dict(amount="0", unit="錠")):
            row, second = self.read(**inputs)["lines"]
            self.assertEqual(second, before["lines"][1])
            self.assertEqual(row["delivery_reasons"], ["delivery_shortage"])
            self.assertEqual(row["reported_quantity"], "0")
            self.assertTrue(row["delivery_conflict"])
            self.assertFalse(row["zero_delivery_check"] or row["not_dispensed"])
        self.assertEqual(self.read(), before)

    def test_repeated_record_and_report_describe_one_delivery_and_split_scope_stays_unknown(self):
        self.case.use(self.rx, self.case.count(14), used_quantity=14)
        key = self.read()["lines"][0]["line_key"]
        book = dict(line_key=key, read_source_id=1, dispensed_on=cases.DAY, days=21, same_daily_dose=True,
                    source={"amount": "2", "unit": "錠"}, not_dispensed=False, recheck_required=False)
        with patch("pharmacy_residual_dispensing._records", return_value=([book, dict(book, read_source_id=2)], [])):
            row = self.read(days=21)["lines"][0]
            self.assertEqual((row["recorded_quantity"], row["reported_quantity"], row["delivery_reasons"]), ("42", "42", []))
            zero = self.read(days=0)["lines"][0]
            self.assertTrue(zero["delivery_conflict"])
            self.assertIn("zero_and_delivery", zero["delivery_reasons"])
            self.assertFalse(zero["not_dispensed"])
        other = dict(book, read_source_id=2, days=20)
        with patch("pharmacy_residual_dispensing._records", return_value=([book, other], [])):
            self.assertEqual(self.read()["lines"][0]["delivery_reasons"], ["delivery_inconsistent"])
            other.update(dispensed_on="2027-01-05")
            partial = self.read()["lines"][0]
            self.assertEqual(partial["delivery_reasons"], ["delivery_incomplete"])
            self.assertEqual(partial["delivery_state"], "unverified")
            self.assertIsNone(partial["recorded_quantity"])

    def test_explicit_split_periods_cover_the_current_sources_once(self):
        self.case.use(self.rx, self.case.count(14), used_quantity=14)
        original = self.read()
        key = original["lines"][0]["line_key"]
        book = dict(line_key=key, version=2, source_position=1, read_source_id=1, dispensed_on=cases.DAY, days=7,
                    same_daily_dose=True, source={"amount": "2", "unit": "錠"}, not_dispensed=False, recheck_required=False)
        other = dict(book, read_source_id=2, dispensed_on="2027-01-17", days=14)
        first = dict(read_source_id=1, version=2, source_position=1, started_on="2027-01-11", ended_on="2027-01-17")
        last = dict(first, read_source_id=2, started_on="2027-01-18", ended_on=cases.END)
        with patch("pharmacy_residual_dispensing._records", return_value=([book, other], [])):
            before = self.read()
            row = self.read(days=21, delivery_periods=[last, first])["lines"][0]
            self.assertEqual((row["recorded_quantity"], row["reported_quantity"], row["delivery_reasons"]), ("42", "42", []))
            self.assertTrue(row["delivery_preview"])
            self.assertEqual(row["planned_days"], 28)
            for patch_first in (dict(version=1), dict(source_position=2),
                                dict(started_on="2027-01-12", ended_on="2027-01-18"),
                                dict(started_on="2027-01-10", ended_on="2027-01-16"),
                                dict(started_on="2026-12-31", ended_on="2027-01-06")):
                row = self.read(days=21, delivery_periods=[dict(first, **patch_first), last])["lines"][0]
                self.assertEqual((row["delivery_state"], row["recorded_quantity"]), ("unverified", None))
                self.assertIn("delivery_incomplete", row["delivery_reasons"])
            with self.assertRaises(InvalidFields):
                self.read(days=21, delivery_periods=[first, first])
            with patch("pharmacy_residual_dispensing._records", return_value=([book, dict(other, recheck_required=True)], [])):
                stale = self.read(days=21, delivery_periods=[first, last])["lines"][0]
                self.assertIn("delivery_stale", stale["delivery_reasons"])
                self.assertIsNone(stale["recorded_quantity"])
            self.assertEqual(self.read(), before)
