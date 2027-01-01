"""残薬の用法本文も、試算・保存・下書きで同じ日数換算条件にする。すべて合成。"""
from unittest import TestCase

from homecare_store import Conflict
import test_pharmacy_residual_reconciliation as fixture
from test_pharmacy_residual_reconciliation import draft, drug


class ResidualUsage(TestCase):
    def ledger(self):
        case = fixture.ResidualReconciliation()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_non_daily_text_blocks_days_but_keeps_the_measured_quantity(self):
        for text in ("隔日朝食後", "週１回月曜日", "２日ごとに服用", "月 服用", "月 服用、金 服用"):
            with self.subTest(text=text):
                case = self.ledger()
                rx = case.issue(drug(usage=text))
                item = case.count()
                with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                    case.read(rx, draft_uses=[draft(item, days=7)])
                for preview in (True, False):
                    with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                        case.use(rx, item, preview=preview, days=7)
                used = case.use(rx, item, used_quantity=7)
                self.assertIsNone(used["uses"][0]["suggested_days"])
                self.assertIsNone(used["uses"][0]["suggested_end"])

    def test_unread_manual_usage_holds_candidates_drafts_and_writes(self):
        for usage in ("不定期", "合成用法"):
            with self.subTest(usage=usage):
                case = self.ledger()
                rx = case.issue(drug(usage=usage, amount="2"))
                item = case.count(15)
                before = list(case.db.iterdump())
                self.assertEqual(case.candidates()[rx["prescription_id"]], ["unconfirmed"])
                with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                    case.read(rx, draft_uses=[draft(item, days=3)])
                for preview in (True, False):
                    with self.assertRaisesRegex(Conflict, "residual_days_unavailable"):
                        case.use(rx, item, preview=preview, days=3)
                self.assertEqual(list(case.db.iterdump()), before)
                saved = case.use(rx, item, used_quantity=6)
                self.assertEqual(saved["remaining"], 9)
                self.assertIsNone(saved["uses"][0]["suggested_days"])
                self.assertIsNone(saved["uses"][0]["suggested_end"])

    def test_without_a_start_only_explicit_days_are_days(self):
        case = self.ledger()
        rx = case.issue(drug(amount="2", started_on=None, ended_on=None))
        item = case.count(14)
        explicit = case.use(rx, item, preview=True, days=7)
        self.assertEqual((explicit["suggested_days"], explicit["suggested_end"]), (7, None))
        for plan in (case.use(rx, item, preview=True, used_quantity=14),
                     case.use(rx, item, used_quantity=14)["uses"][0]):
            self.assertEqual((plan["used_quantity"], plan["suggested_days"], plan["suggested_end"]), (14, None, None))

    def test_morning_evening_dosing_is_still_daily(self):
        case = self.ledger()
        rx = case.issue(drug(usage="1日2回朝夕食後", amount="2"))
        plan = case.use(rx, case.count(14), preview=True, days=7)
        self.assertEqual((plan["used_quantity"], plan["suggested_end"]), (14, "2027-01-10"))
