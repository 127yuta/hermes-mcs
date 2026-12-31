"""#1871/#1865 転院の記録がある薬の日数を、照会の回答どおりに短縮して剤を分ける。

正規の処方APIと完全合成の一時DBを使う。転院の記録は次回の要確認だけに使い、短縮を妨げない。
"""
from unittest import TestCase

from test_pharmacy_care_transfer import transfer
from test_pharmacy_medication_changes import _item
import test_pharmacy_rp_split_review as split_cases

MOVED = "2026-12-15"


class TransferSplit(TestCase):
    # 同じ台帳の組立てを使う。継承すると元の試験まで二重に走るため、手順だけを借りる。
    setUp, create, write, inquiry, reply, preview, select = (getattr(split_cases.SplitReview, name) for name in (
        "setUp", "create", "write", "inquiry", "reply", "preview", "select"))

    def candidate(self, position):
        """転院を記録した処方で2行目を短縮する。戻り値は案と、番号を振り直した訂正の入力。"""
        self.rx = self.select(medication_changes=[transfer(position, MOVED)])
        result = self.preview()
        self.assertIsNone(result["error"])
        numbers = {row["old_line"]: row["line_no"] for row in result["plan"]["trace"]}
        values = {key: result["plan"][key] for key in ("lines", "prep_groups", "mixes")}
        values["medication_changes"] = [transfer(numbers[position], MOVED)]
        return result["plan"], dict(self.base, values=values, rp_split=self.spec)

    def save(self, body):
        digest = self.write("prescription.preview", **body)["digest"]
        return self.write("prescription.update", **body, expected_digest=digest)["record"]

    def assert_follows(self, saved, position):
        moved, = saved["medication_changes"]
        self.assertEqual(moved, transfer(moved["position"], MOVED))
        self.assertEqual(saved["lines"][moved["position"] - 1]["drug_name"], self.lines[position - 1]["drug_name"])

    def test_transfer_on_the_shortened_row_is_kept(self):
        plan, body = self.candidate(2)
        self.assertEqual(body["values"]["medication_changes"], [transfer(4, MOVED)])
        saved = self.save(body)
        self.assertEqual(saved["lines"][3]["days"], 21)
        self.assert_follows(saved, 2)

    def test_transfer_on_another_row_follows_its_drug(self):
        plan, body = self.candidate(3)
        before = self.db.total_changes
        wrong = [[transfer(3, MOVED)], [transfer(4, MOVED)], [transfer(2, "2026-12-16")], []]
        for items in wrong:
            with self.subTest(items=items), self.assertRaises(ValueError):
                self.save(dict(body, values=dict(body["values"], medication_changes=items)))
        with self.assertRaises(ValueError):
            self.save(dict(body, values=dict(body["values"], medication_changes=[],
                                             medication_withdrawals=[{"number": 1, "reason": "withdrawn"}])))
        for auth in (dict(staff=self.clerk), dict(session=False), dict(allowed=set())):
            with self.subTest(auth=auth), self.assertRaises(ValueError):
                self.write("prescription.preview", **body, **auth)
        self.assertEqual(self.db.total_changes, before)
        self.assert_follows(self.save(body), 3)

    def test_changed_answer_still_stops_the_save(self):
        plan, body = self.candidate(3)
        digest = self.write("prescription.preview", **body)["digest"]
        self.reply(dict(inquiry_id=self.spec["inquiry_id"], version=self.spec["expected_version"]), reason="合成の訂正")
        before = self.db.total_changes
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.write("prescription.update", **body, expected_digest=digest)
        self.assertEqual(self.db.total_changes, before)

    def test_an_ordinary_decision_on_the_shortened_row_is_still_refused(self):
        ordinary = _item(start="2026-12-01", role="continue", position=2)
        self.select(medication_changes=[ordinary, transfer(2, MOVED)])
        self.assertEqual(self.preview()["error"], "rp_split.medication_changes")
