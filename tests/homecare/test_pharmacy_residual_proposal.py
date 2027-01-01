"""残薬の錠数から依頼日数の案と期間を求める。一時DBと合成の処方・残薬だけを使う。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_api
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_proposal as subject
import pharmacy_residual_regimen as regimen
import pharmacy_residuals as residuals
from rx_testkit import line
from test_pharmacy_medication_changes import _item, _ref, _world

NAME, CODE = "合成薬A", "690000001"


DAILY_USAGE = "1日2回朝夕食後"  # 読み取れる連日の用法。読めない文は対照の試験で扱う。


def _drug(*, amount="2", days=28, **fields):
    return line(NAME, amount=amount, days=days, **{"usage": DAILY_USAGE, **fields})


class ResidualProposal(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.fresh()

    def fresh(self):
        self.minute = -2
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = kit.connect(folder / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def prescription(self, *drugs, instructions=None):
        values = {"patient_id": self.w.pid, "issued_on": "2027-01-04", "lines": list(drugs or (_drug(),))}
        if instructions is not None:
            values["instructions"] = instructions
        return prescriptions.create(self.db, values, actor=self.w.actor,
                                    expected_digest=prescriptions.draft(self.db, values)["digest"])

    def count(self, quantity=15, **fields):
        self.minute += 2
        if not fields.get("visit_id"):
            fields.setdefault("counted_at", f"2027-01-04T08:{self.minute:02d}")
        values = {"patient_id": self.w.pid, "drug_name": NAME, "quantity": quantity, "unit": "錠", "reuse": True,
                  "code_system": "mhlw_medicine", "drug_code": CODE, **fields}
        return pharmacy_api.write(self.db, "residual.save", {"values": values}, actor=self.w.actor)["record"]

    def propose(self, rx, position=1, item=None):
        """親側と同じ順で読み、案の計算がDBへ何も書かないことを確かめる。"""
        rx = prescriptions.prescription(self.db, rx["prescription_id"], for_review=True,
                                        include_empty_instructions=True)
        if item is None:
            item, = residuals.related_items(self.db, self.w.pid, rx["prescription_id"])
        courses = adjustments.conversion_courses(self.db, rx)
        regimen.check_holds(self.db, self.w.pid, courses)
        before = self.db.total_changes
        result = subject.proposal(self.db, rx, item, position, courses=courses)
        self.assertEqual(self.db.total_changes, before)
        json.dumps(result, allow_nan=False)
        return result

    def assert_review(self, result, reason):
        self.assertEqual((result["status"], result["reason"], result["on_hand_days"], result["remainder_quantity"],
                          result["requested_days"]), ("review", reason, None, None, None))

    def test_whole_days_are_taken_from_stock_and_the_rest_is_kept(self):
        rx = self.prescription()
        item = self.count(15)
        self.assertEqual(self.propose(rx), {
            "status": "proposed", "reason": None, "unit": "錠", "daily_quantity": 2.0, "remaining_quantity": 15.0,
            "on_hand_days": 7, "remainder_quantity": 1.0, "original_days": 28, "requested_days": 21})
        self.assertEqual(residuals.item(self.db, item["item_key"])["quantity"], 15)

    def test_fractions_full_coverage_and_less_than_one_day(self):
        for amount, stock, expected in (("1.5", 7, (4, 1.0, 24)), ("0.5", 1.25, (2, 0.25, 26)),
                                        ("2", 60, (30, 0.0, 0)), ("2", 1, (0, 1.0, 28))):
            with self.subTest(amount=amount, stock=stock):
                self.fresh()
                rx = self.prescription(_drug(amount=amount))
                self.count(stock)
                result = self.propose(rx)
                self.assertEqual(result["status"], "proposed")
                self.assertEqual((result["on_hand_days"], result["remainder_quantity"], result["requested_days"]),
                                 expected)

    def test_rows_that_cannot_take_a_day_estimate(self):
        cases = (("name_only", {}, {"drug_code": "", "code_system": ""}),
                 ("unit", {}, {"unit": "包"}),
                 ("unit", {"unit": "g"}, {"unit": "g"}),
                 ("not_regular_oral", {"form": "2", "times": 10, "days": None}, {}),
                 ("schedule", {"supplements": [{"kind": "3", "text": "隔日"}]}, {}),
                 ("product_mismatch", {}, {"drug_code": "690000002"}))
        for reason, drug, stock in cases:
            with self.subTest(reason=reason, drug=drug, stock=stock):
                self.fresh()
                rx = self.prescription(_drug(**drug))
                item = self.count(15, **stock)
                if reason == "product_mismatch":
                    item = dict(item, uses=[])
                    self.assert_review(self.propose(rx, item=item), reason)
                else:
                    self.assert_review(self.propose(rx), reason)

    def test_unfinished_schedule_instruction_is_held(self):
        rx = self.prescription(instructions=[{"kind": "schedule", "status": "unknown", "origin": {"kind": "manual"},
                                              "targets": [{"scope": "line", "number": 1}]}])
        self.count(15)
        self.assert_review(self.propose(rx), "unconfirmed")

    def test_weekday_dosing_is_held(self):
        rx = self.prescription(instructions=[{"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                                              "targets": [{"scope": "line", "number": 1}],
                                              "value": {"pattern": "weekdays", "weekdays": ["mon"]}}])
        self.count(15)
        self.assert_review(self.propose(rx), "schedule")

    def test_days_already_reduced_by_an_answer_are_not_reduced_twice(self):
        rx = self.prescription()
        item = self.count(15)
        current = prescriptions.prescription(self.db, rx["prescription_id"], for_review=True,
                                             include_empty_instructions=True)
        courses = adjustments.conversion_courses(self.db, current)
        # 照会の回答で有効な日数だけが21日になった状態を、読んだ日程の写しに作る。
        courses[0].effective = {**courses[0].effective, "days": 21}
        before = self.db.total_changes
        self.assert_review(subject.proposal(self.db, current, dict(item, uses=[]), 1, courses=courses),
                           "days_adjusted")
        self.assertEqual(self.db.total_changes, before)

    def test_two_rows_of_one_product_and_a_wrong_position(self):
        rx = self.prescription(_drug(), _drug(rp_no=2, amount="1", usage="1日1回朝食後"))
        self.count(15)
        self.assert_review(self.propose(rx), "duplicate_lines")
        for position in (0, 3, True):
            with self.subTest(position=position):
                self.assert_review(self.propose(rx, position=position), "position")

    def test_used_recounted_unknown_and_empty_stock(self):
        rx = self.prescription()
        item = self.count(20)
        used = pharmacy_api.write(self.db, "residual.use", {
            "item_key": item["item_key"], "expected_version": item["version"], "prescription": rx["prescription_id"],
            "prescription_version": rx["version"], "used_quantity": 4, "used_at": "2027-01-04T08:01"}, actor=self.w.actor,
            registry=kit.REGISTRY)["record"]
        self.assert_review(self.propose(rx), "already_used")
        # 別の処方で使った後は、残りの16錠を数え直して日数にする。
        later = self.prescription(_drug(days=14))
        result = self.propose(later)
        self.assertEqual((result["remaining_quantity"], result["on_hand_days"], result["requested_days"]),
                         (16.0, 8, 6))
        self.assert_review(self.propose(later, item=dict(used, quantity=None)), "balance_unknown")
        self.assert_review(self.propose(later, item=dict(used, quantity=4)), "no_remaining")
        self.assert_review(self.propose(later, item=dict(used, removed=1)), "item_unavailable")
        # 数え直した記録があれば、古い残薬は使わない。
        self.count(12)
        old, _ = residuals.related_items(self.db, self.w.pid, later["prescription_id"])
        self.assert_review(self.propose(later, item=old), "recounted")

    def test_unknown_days_or_dose_are_not_estimated(self):
        rx = self.prescription()
        item = self.count(15)
        current = prescriptions.prescription(self.db, rx["prescription_id"], for_review=True,
                                             include_empty_instructions=True)
        courses = adjustments.conversion_courses(self.db, current)
        before = self.db.total_changes
        for field in ("days", "daily_quantity"):
            with self.subTest(field=field):
                # 登録画面では作れない旧記録の形。読んだ処方の写しだけを欠けた値にする。
                missing = dict(current, lines=[dict(current["lines"][0], **{field: None})])
                self.assert_review(subject.proposal(self.db, missing, dict(item, uses=[]), 1, courses=courses),
                                   "quantity_unknown")
        self.assertEqual(self.db.total_changes, before)

    def test_stopped_or_reduced_course_is_not_deducted_again(self):
        rx = self.prescription()
        self.count(15)
        self.assertEqual(self.propose(rx)["status"], "proposed")
        self.w.create("2027-01-05", [line("合成薬Z", drug_code="690000026", days=3, amount="1")], kind="temporary",
                      changes=[_item("stop", previous=_ref(rx))])
        self.assert_review(self.propose(rx), "medication_change")

    def test_irregular_or_unread_directions_get_no_requested_days(self):
        for fields in ({"usage": "不定期"}, {"usage": "合成用法"}, {"usage": "隔日朝食後"}, {"comment": "不定期に服用"}):
            with self.subTest(fields=fields):
                self.fresh()
                rx = self.prescription(_drug(**fields))
                self.count(15)
                result = self.propose(rx)
                self.assertEqual((result["status"], result["on_hand_days"], result["requested_days"]),
                                 ("review", None, None))

    def assert_comments(self, comments, expected, **fields):
        for comment in comments:
            with self.subTest(comment=comment):
                self.fresh()
                rx = self.prescription(_drug(comment=comment, started_on="2027-01-04", ended_on="2027-01-31", **fields))
                self.count(15)
                result = self.propose(rx)
                self.assertEqual((result["status"], result["requested_days"]), expected)

    def test_conditional_directions_in_the_comment_get_no_requested_days(self):
        self.assert_comments(("デイサービスの日のみ服用", "症状のある時のみ服用", "飲めるときに服用", "デイサービスの日のみ",
                              "症状がある場合は服用", "体調をみて内服", "眠れない時に飲む", "時に服用", "朝食後に服用できるとき",
                              "不定期", "服用は不規則", "一包化、飲めるときに服用", "デイの日は飲まない", "デイの日を除く", "便秘時に使用", "雨の日は休み"), ("review", None))

    def test_contact_notes_and_manner_of_taking_stay_daily(self):
        self.assert_comments(("受診は不定期", "生活リズムが不規則", "水のみで服用", "水だけで服用してください", "噛まずに服用",
                              "かまずにそのまま飲んでください", "朝夕食後に服用", "1月31日まで服用", "一包化", "粉砕して服用", "眠気に注意",
                              "服用後の眠気に注意", "毎日服用すること", "朝夕食後に服用すること"), ("proposed", 21))

    def test_the_quantity_proposal_does_not_shorten_the_stated_course(self):
        self.assert_comments(("1/31で終了", "1/31に終了", "2027-01-31で終了", "薬局は7日休み", "薬局は1/3まで休み",
                              "1/31に内服終了", "１月３１日で投与を終了", "薬局は土日休み", "朝夕食後1/31まで",
                              "1/31まで服用してください", "1月3日休診"), ("proposed", 21))
        self.assert_comments(("1/24で終了", "1/24終了", "７日服用７日休止", "１日服用、１日休み", "7日投与7日休薬",
                              "7日投与7日お休み", "1/24服用終了", "デイサービスは7日休み、1/24投与終了",
                              "朝夕食後1/24まで", "夕食後1/31まで"), ("review", None))

    def test_a_timing_only_note_follows_the_recorded_timing(self):
        self.assert_comments(("朝のみ服用", "朝食後のみ"), ("proposed", 21), usage="1日1回朝食後")
        self.assert_comments(("朝のみ服用",), ("review", None))

    def test_an_end_date_without_a_start_keeps_matching_the_note(self):
        for comment, expected in (("1月31日まで", ("proposed", 21)), ("1月31日まで服用", ("proposed", 21)),
                                  ("1月24日まで", ("review", None))):
            with self.subTest(comment=comment):
                self.fresh()
                rx = self.prescription(_drug(comment=comment, ended_on="2027-01-31"))
                self.count(15)
                result = self.propose(rx)
                self.assertEqual((result["status"], result["requested_days"]), expected)

    def test_a_daily_course_without_dates_still_gets_requested_days(self):
        for fields in ({}, {"started_on": "2027-01-04"}, {"ended_on": "2027-01-31"}):
            with self.subTest(fields=fields):
                self.fresh()
                rx = self.prescription(_drug(**fields))
                self.count(15)
                result = self.propose(rx)
                self.assertEqual((result["status"], result["on_hand_days"], result["requested_days"]),
                                 ("proposed", 7, 21))

    def test_periods_for_both_choices(self):
        def span(start, end, days):
            return {"started_on": start, "ended_on": end, "days": days}

        expected = {"residual_first": {"course": span("2027-01-04", "2027-01-31", 28),
                                       "supply": span("2027-01-11", "2027-01-31", 21)},
                    "shorten": {"course": span("2027-01-04", "2027-01-24", 21),
                                "supply": span("2027-01-04", "2027-01-24", 21)}}
        for ended_on in (None, "", "2027-01-31"):
            with self.subTest(ended_on=ended_on):
                self.assertEqual(subject.periods("2027-01-04", ended_on, 28, 21), expected)

    def test_periods_refuse_other_end_dates_and_unshortened_days(self):
        for args in (("2027-01-04", "2027-01-30", 28, 21), ("2027-01-04", None, 28, 28), ("2027-01-04", None, 28, 29),
                     ("2027-01-04", None, 28, 0), ("2027-01-04", None, 28, -1), ("2027-01-04", None, 28, None),
                     ("2027-01-04", None, None, 21), ("", None, 28, 21), (None, None, 28, 21),
                     ("2027-02-30", None, 28, 21)):
            with self.subTest(args=args):
                self.assertEqual(subject.periods(*args), {})
