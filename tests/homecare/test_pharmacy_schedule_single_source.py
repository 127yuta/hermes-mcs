"""#1782 前回の定期に同じ製品が1行だけのときの、試算の中止照合。合成処方だけを使う。

前回は夕1行、今回の手入力は朝夕1行のように一対一で対応しない場合も、保存された中止が
重なる服用予定の回数は出さない。照合と、前回行の採用・手入力の保存は分けて確かめる。
"""
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_medication_review as review
import pharmacy_regular_continuation as continuation
from test_pharmacy_medication_changes import _drug, _item, _ref
import test_pharmacy_schedule_proposal as proposal


USAGES = {"morning": ("１日１回朝食後　服用", "1011000400000000"),
          "evening": ("１日１回夕食後　服用", "1011040000000000")}


def _line(rp=1, *, key="A", amount="1", slot="evening", **extra):
    usage, code = USAGES[slot]
    return _drug(key, rp, amount=amount, slots=(slot,), usage=usage, code=code, **extra)


def _row(rp=1, **extra):
    return _line(rp, days=14, started_on="2026-12-18", ended_on="2026-12-31", **extra)


def _new(**extra):
    return _line(started_on="2027-01-01", **extra)


_bid, _request = proposal._bid, proposal._request
HELD, DAILY, TWICE = (None, None), (28, 14), (56, 28)


class SingleSourceStop(TestCase):
    # `lookup` は下書きの不変とDB書込み0も確かめる。
    setUp, lookup = proposal.ScheduleProposal.setUp, proposal.ScheduleProposal.lookup

    def scenario(self, current, *, previous=None, relation="stop", start="2027-01-01"):
        """前回の定期(既定は夕1行)の1行目を、別の臨時処方で中止・休止・切替してから今回を手入力する。"""
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        old = self.w.create("2026-12-18", previous or [_row()])
        self.values = self.w.values("2027-01-01", current)
        other = None
        if relation:
            event = ({"role": "new"} if relation == "switch" else {"timings": ["evening"]})
            other = self.w.create("2026-12-30", [_line(key="C", days=1)], kind="temporary",
                                  changes=[_item(relation, previous=_ref(old), start=start, **event)])
        return old, other

    def planned(self, position=1):
        row = self.lookup(_request(dict(position=position, days=14)))["lines"][position - 1]
        return row["before"]["planned_doses"], row["after"]["planned_doses"]

    def references(self, *, for_schedule):
        """試算が照合に渡す正規化後の下書きで、元行の照合結果を読み直す。"""
        with patch.object(review, "preview_references", wraps=review.preview_references) as spy:
            self.lookup(self.changes)
        return review.preview_references(self.db, spy.call_args.args[1], {}, for_schedule=for_schedule)

    # 前回が夕1行で、今回が一対一で対応しない場合。

    def test_a_stopped_evening_holds_a_morning_and_evening_row(self):
        for relation in ("stop", "hold", "switch"):
            with self.subTest(relation=relation):
                self.scenario([_bid()], relation=relation)
                self.assertEqual(self.planned(), HELD)

    def test_a_stopped_evening_holds_an_evening_row_with_another_dose(self):
        self.scenario([_new(amount="2")])
        self.assertEqual(self.planned(), HELD)

    def test_a_later_stop_holds_only_the_overlapping_period(self):
        self.scenario([_bid()], start="2027-01-20")
        self.assertEqual(self.planned(), (None, 28))

    def test_the_stopped_row_is_checked_for_the_schedule(self):
        old, _ = self.scenario([_bid()])
        found = self.references(for_schedule=True)
        self.assertEqual(found["schedule_sources"].get(1), [(old["prescription_id"], old["version"], 1)])

    def test_every_current_row_that_may_be_the_single_source_is_held(self):
        # 元1行に今回の複数行が対応しうる場合は、時点が重なる行だけを全て保留する。
        cases = {"same_slot": ([_new(), _new(rp=2, amount="2")], (HELD, HELD)),
                 "split_slots": ([_new(slot="morning"), _new(rp=2, amount="2")], (DAILY, HELD)),
                 "same_rows": ([_new(), _new(rp=2)], (HELD, HELD))}
        for name, (current, expected) in cases.items():
            with self.subTest(name=name):
                self.scenario(current)
                self.assertEqual((self.planned(1), self.planned(2)), expected)

    def test_a_general_name_row_without_a_one_to_one_key_is_held(self):
        code = {"code_system": "general_name", "drug_code": "1124017F1ZZZ"}
        self.scenario([dict(_new(), **code)], previous=[dict(_row(), **code)])
        self.assertEqual(self.planned(), HELD)

    def test_a_single_row_on_another_paper_of_the_same_day_is_checked(self):
        # 後に登録した別の薬の処方が通常の前回になり、夕1行の処方は同日の別紙として照合する。
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        old = self.w.create("2026-12-18", [_row()])
        self.w.create("2026-12-18", [_row(key="D")])
        self.values = self.w.values("2027-01-01", [_bid()])
        self.assertEqual(self.planned(), TWICE)
        self.w.create("2026-12-30", [_line(key="C", days=1)], kind="temporary",
                      changes=[_item("stop", previous=_ref(old), start="2027-01-01")])
        self.assertEqual(self.planned(), HELD)

    # 一対一の行と複数行の照合。

    def test_the_same_evening_row_is_held(self):
        for relation in ("stop", "hold", "switch"):
            with self.subTest(relation=relation):
                self.scenario([_new()], relation=relation)
                self.assertEqual(self.planned(), HELD)

    def test_two_previous_rows_of_the_product_are_checked(self):
        self.scenario([_bid()], previous=[_row(), _row(2, slot="morning")])
        self.assertEqual(self.planned(), HELD)

    # 回数を出す対照。

    def test_without_a_saved_change_the_course_is_counted(self):
        for name, current, expected in (("evening", _new(), DAILY), ("both", _bid(), TWICE)):
            with self.subTest(name=name):
                self.scenario([current], relation=None)
                self.assertEqual(self.planned(), expected)

    def test_a_morning_only_row_does_not_overlap_the_stopped_evening(self):
        self.scenario([_new(slot="morning")])
        self.assertEqual(self.planned(), DAILY)

    def test_another_product_is_not_stopped(self):
        for name, current in (("name", _bid("B")), ("same_name", dict(_bid("B"), drug_name="合成薬A"))):
            with self.subTest(name=name):
                self.scenario([current])
                self.assertEqual(self.planned(), TWICE)

    def test_a_stop_starting_after_the_course_is_counted(self):
        self.scenario([_bid()], start="2027-02-01")
        self.assertEqual(self.planned(), TWICE)

    def test_the_switch_destination_and_its_explicit_resume_are_counted(self):
        for name, current, expected in (("evening", _new(key="C"), DAILY), ("both", _bid("C"), TWICE)):
            with self.subTest(name=name):
                _, switched = self.scenario([current], relation="switch", start="2026-12-25")
                self.assertEqual(self.planned(), expected)
                self.values["medication_changes"] = [
                    _item("resume", role="continue", previous=_ref(switched), start="2027-01-01")]
                self.assertEqual(self.planned(), expected)

    def test_an_explicit_resume_of_the_stopped_row_is_counted(self):
        for name, current, expected in (("evening", _new(), DAILY), ("both", _bid(), TWICE)):
            with self.subTest(name=name):
                # 再開の前に休止した指示を使う。同じ日の休止と再開は矛盾として保留される。
                old, _ = self.scenario([current], relation="hold", start="2026-12-25")
                self.values["medication_changes"] = [
                    _item("resume", role="continue", previous=_ref(old), start="2027-01-01")]
                self.assertEqual(self.planned(), expected)

    def test_voiding_the_stop_releases_the_hold_and_restoring_holds_again(self):
        for name, current, expected in (("evening", _new(), DAILY), ("both", _bid(), TWICE)):
            with self.subTest(name=name):
                _, stop = self.scenario([current])
                self.assertEqual(self.planned(), HELD)
                voided = self.w.write("prescription.void", {
                    "id": stop["prescription_id"], "kind": "entry_error", "expected_version": stop["version"]})["record"]
                self.assertEqual(self.planned(), expected)
                self.w.write("prescription.restore", {
                    "id": stop["prescription_id"], "note": "合成の理由", "expected_version": voided["version"]})
                self.assertEqual(self.planned(), HELD)

    def test_withdrawing_the_stop_releases_the_hold(self):
        _, stop = self.scenario([_bid()])
        self.assertEqual(self.planned(), HELD)
        self.w.update(stop, medication_changes=[], medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])
        self.assertEqual(self.planned(), TWICE)

    # 照合の結果を、継続案、前回行の採用や手入力の保存に使わない。

    def test_the_continuation_proposal_is_the_same_apart_from_the_checked_sources(self):
        old, _ = self.scenario([_bid()])
        with patch.object(continuation, "read", wraps=continuation.read) as spy:
            self.lookup(self.changes)
        args = spy.call_args.args
        shown, checked = continuation.read(*args), continuation.read(*args, for_schedule=True)
        self.assertNotIn("schedule_sources", shown)
        self.assertEqual(checked.pop("schedule_sources"), {1: [(old["prescription_id"], old["version"], 1)]})
        for result in (shown, checked):
            result.pop("revision")
        self.assertEqual(checked, shown)

    def test_checking_never_adopts_the_previous_row(self):
        self.scenario([_bid()])
        adopted = self.references(for_schedule=False)
        self.assertNotIn("schedule_sources", adopted)
        match, = adopted["matches"]
        self.assertIsNone(match["source"])
        self.assertIn("no_unique_match", match["reasons"])
        self.assertEqual(self.references(for_schedule=True)["matches"], adopted["matches"])

    def test_manual_registration_keeps_the_entered_row(self):
        self.scenario([_bid()])
        saved = self.w.create("2027-01-01", [_bid()])
        line, = self.w.saved_course(saved)["lines"]
        self.assertEqual((sorted(line["timings"]), line["days"], line["started_on"], line.get("ended_on") or None),
                         (["evening", "morning"], 28, "2027-01-01", None))
