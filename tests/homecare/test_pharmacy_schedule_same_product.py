"""#1782 前回の定期に同じ製品が複数行あっても、試算の中止照合を落とさない。合成処方だけを使う。"""
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_medication_review as review
import pharmacy_regular_history as history
import pharmacy_rx_exclusions as exclusions
from test_pharmacy_medication_changes import _drug, _item, _ref
import test_pharmacy_schedule_proposal as proposal


USAGES = {"morning": ("１日１回朝食後　服用", "1011000400000000"),
          "evening": ("１日１回夕食後　服用", "1011040000000000")}


def _line(rp=1, *, key="A", amount="1", slot="morning", **extra):
    usage, code = USAGES[slot]
    return _drug(key, rp, amount=amount, slots=(slot,), usage=usage, code=code, **extra)


def _row(rp=1, *, days=14, **extra):
    return _line(rp, days=days, started_on="2026-12-18", ended_on="2026-12-31", **extra)


def _new(**extra):
    return _line(started_on="2027-01-01", **extra)


_bid, _request = proposal._bid, proposal._request


class SameProductStop(TestCase):
    # `lookup` は下書きの不変とDB書込み0も確かめる。
    setUp, lookup = proposal.ScheduleProposal.setUp, proposal.ScheduleProposal.lookup

    def scenario(self, previous, current, *, stop=None, relation="stop", event=None):
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        old = self.w.create("2026-12-18", previous)
        self.values = self.w.values("2027-01-01", current)
        if stop:
            self.w.create("2026-12-30", [_drug("C", days=1)], kind="temporary",
                          changes=[_item(relation, previous=_ref(old, stop), start="2027-01-01", **(event or {}))])
        return old

    def references(self, *, for_schedule=True, **changes):
        """試算が照合に渡す正規化後の下書きで、元行の照合結果を読み直す。"""
        with patch.object(review, "preview_references", wraps=review.preview_references) as spy:
            self.lookup(self.changes)
        draft = dict(spy.call_args.args[1], **changes)
        return review.preview_references(self.db, draft, {}, for_schedule=for_schedule)

    def planned(self, position=1):
        row = self.lookup(_request(dict(position=position, days=14)))["lines"][position - 1]
        return row["before"]["planned_doses"], row["after"]["planned_doses"]

    def test_rows_that_differ_only_in_days_or_dose_hold_when_either_is_stopped(self):
        cases = {"days": [_row(amount="2", days=d) for d in (14, 7)],
                 "dose": [_row(amount=a) for a in ("1", "3")]}
        for name, rows in cases.items():
            # 朝夕の2回で、用法まで同じ2行にする。
            rows = [dict(row, rp_no=rp, per_day=2, timings=["morning", "evening"], usage=_bid()["usage"],
                         direction=_bid()["direction"]) for rp, row in enumerate(rows, 1)]
            for stop in (1, 2):
                for relation in ("stop", "hold"):
                    with self.subTest(name=name, stop=stop, relation=relation):
                        self.scenario(rows, [_bid(), _bid("B", 2)], stop=stop, relation=relation)
                        self.assertEqual(self.planned(), (None, None))
                        self.assertEqual(self.planned(2), (56, 28))
            with self.subTest(name=name, stop=None):
                self.scenario(rows, [_bid()])
                self.assertEqual(self.planned(), (56, 28))

    def test_a_pending_stop_on_the_sibling_also_holds(self):
        self.scenario([_row(), _row(2, days=7)], [_new()], stop=2,
                      event={"confirmation": "pending", "pending_reason": "timing"})
        self.assertEqual(self.planned(), (None, None))

    def test_stop_after_the_preview_makes_it_stale(self):
        old = self.scenario([_row(), _row(2, days=7)], [_new()])
        first = self.lookup(self.changes)
        self.assertEqual(first["lines"][0]["after"]["planned_doses"], 14)
        self.w.create("2026-12-30", [_drug("C", days=1)], kind="temporary",
                      changes=[_item("stop", previous=_ref(old, 2), start="2027-01-01")])
        again = self.lookup(dict(self.changes, expected_revision=first["revision"]))
        self.assertTrue(again["validation"]["stale"])
        self.assertFalse(again["validation"]["applicable"])
        self.assertIsNone(again["lines"][0]["after"]["planned_doses"])

    def test_same_day_regular_papers_with_two_rows_are_all_checked(self):
        # 後に登録した処方は通常の前回、先の処方は同日の別紙として照合する。両方の経路を通す。
        pair, single = [_row(), _row(2, days=7)], [_row(key="D")]
        for later in (False, True):
            for stop, expected in ((2, (None, None)), (None, (28, 14))):
                with self.subTest(later=later, stop=stop):
                    self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                    created = [self.w.create("2026-12-18", rows) for rows in ((single, pair) if later else (pair, single))]
                    self.values = self.w.values("2027-01-01", [_new()])
                    if stop:
                        self.w.create("2026-12-30", [_drug("C", days=1)], kind="temporary",
                                      changes=[_item("stop", previous=_ref(created[later], stop), start="2027-01-01")])
                    self.assertEqual(self.planned(), expected)

    def test_rows_with_the_same_general_name_code_are_also_checked(self):
        code = {"code_system": "general_name", "drug_code": "1124017F1ZZZ"}
        self.scenario([dict(_row(), **code), dict(_row(2, days=7), **code)], [dict(_new(), **code)], stop=2)
        self.assertEqual(self.planned(), (None, None))

    def test_an_evening_course_ignores_the_stopped_morning_row(self):
        rows = [_row(), _row(2, slot="evening")]
        for amount in ("1", "2"):
            current = [_new(amount=amount, slot="evening")]
            for stop, expected in ((1, (28, 14)), (2, (None, None))):
                with self.subTest(amount=amount, stop=stop):
                    self.scenario(rows, current, stop=stop)
                    self.assertEqual(self.planned(), expected)

    def test_another_product_with_the_same_name_is_not_stopped(self):
        rows = [_row(), dict(_row(2, key="B"), drug_name="合成薬A"), _row(3, days=7)]
        self.scenario(rows, [_new(amount="2")], stop=2)
        self.assertEqual(self.planned(), (28, 14))

    def test_a_declared_previous_row_and_an_explicit_resume_exclude_the_sibling(self):
        rows = [_row(), _row(2, days=7)]
        for relation in ("none", "resume"):
            with self.subTest(relation=relation):
                old = self.scenario(rows, [_new()], stop=2, relation="hold")
                self.assertEqual(self.planned(), (None, None))
                self.values["medication_changes"] = [
                    _item(relation, role="continue", previous=_ref(old, 1), start="2027-01-01")]
                self.assertEqual(self.planned(), (28, 14))
                # 明示した行だけを照合し、休止中の別の行は照合先に含めない。
                self.assertEqual([row for _, _, row in self.references()["schedule_sources"][1]], [1])

    def test_checking_both_rows_never_adopts_either_as_the_source(self):
        old = self.scenario([_row(), _row(2, days=7)], [_new()], stop=2)
        found = self.references()
        self.assertEqual(found["schedule_sources"][1],
                         [(old["prescription_id"], old["version"], row) for row in (1, 2)])
        match, = found["matches"]
        self.assertIsNone(match["source"])
        self.assertIn("no_unique_match", match["reasons"])
        # 中止を調べる元行は試算にだけ返し、引継ぎ元の照合結果は変えない。
        adopted = self.references(for_schedule=False)
        self.assertNotIn("schedule_sources", adopted)
        self.assertEqual(adopted["matches"], found["matches"])

    def test_a_stop_from_a_later_day_leaves_the_earlier_course(self):
        old = self.scenario([_row(), _row(2, days=7)], [_new()])
        self.w.create("2026-12-30", [_drug("C", days=1)], kind="temporary",
                      changes=[_item("stop", previous=_ref(old, 2), start="2027-01-20")])
        self.assertEqual(self.planned(), (None, 14))

    def test_a_missing_issue_date_checks_no_previous_rows(self):
        # 処方日がない照合は、引継ぎ元の行を読み出さない。同日の別紙がある場合も同じ。
        for papers in (1, 2):
            with self.subTest(papers=papers):
                self.scenario([_row(), _row(2, days=7)], [_new()])
                if papers == 2:
                    self.w.create("2026-12-18", [_row(key="D")])
                found = self.references(issued_on="")
                self.assertEqual(found["schedule_sources"], {})
                match, = found["matches"]
                self.assertIsNone(match["source"])
                self.assertIn("issued_on_required", match["reasons"])

    def test_a_patient_choice_code_is_not_a_shared_product(self):
        code = min(exclusions.unavailable_codes())
        for system, drug, expected in (("mhlw_medicine", code, ()), ("mhlw_material", code, ()),
                                       ("general_name", "1124017F1ZZZ", (1, 2))):
            with self.subTest(system=system):
                # 旧記録を想定し、登録を通さず照合する行だけを組み立てる。
                rows = [dict(row, code_system=system, drug_code=drug) for row in (_row(), _row(2, days=7))]
                current = [dict(_new(), code_system=system, drug_code=drug)]
                self.assertEqual(list(history._stop_positions(rows, current)), [expected])
