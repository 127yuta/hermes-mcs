"""#1871/#1865 転院の記録がある薬の日数を、照会の回答どおりに短縮して剤を分ける。

正規の処方APIと完全合成の一時DBを使う。転院の記録は次回の要確認だけに使い、短縮を妨げない。
"""
from unittest import TestCase

from test_pharmacy_care_transfer import transfer
from test_pharmacy_medication_changes import _item
import pharmacy_medication_changes as medication
import test_pharmacy_rp_split_review as split_cases
from rx_testkit import line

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

    def separate_rps(self):
        """剤の中は日数と用法がそろうため、行ごとに別の剤にする。"""
        return [dict(row, rp_no=number) for number, row in enumerate(self.lines, 1)]

    def corrected(self, rows, position, *, marked=2, lines=None):
        """回答を使わない普通の訂正。lines の処方に転院を記録し、rows の順に直す。"""
        self.lines = lines or self.separate_rps()
        rows = [dict(row, rp_no=number) for number, row in enumerate(rows, 1)]
        rx = self.select(medication_changes=[transfer(marked, MOVED)])
        values = dict(lines=rows, prep_groups=[], mixes=[], medication_changes=[transfer(position, MOVED)])
        return self.save(dict(id=rx["prescription_id"], expected_version=rx["version"], values=values))

    def assert_refused(self, rows, position, **kwargs):
        with self.assertRaises(ValueError) as caught:
            self.corrected(rows, position, **kwargs)
        self.assertEqual(caught.exception.fields, ["medication_withdrawals"])

    def test_an_ordinary_correction_keeps_the_record_for_days_periods_and_moves(self):
        a, b, c, d = self.separate_rps()
        shorter = dict(b, days=14, ended_on="2026-12-14")
        later = dict(b, started_on="2026-12-02", ended_on="2026-12-29")
        for rows, position in (([a, shorter, c, d], 2), ([a, later, c, d], 2), ([shorter, a, c, d], 1)):
            with self.subTest(position=position, days=rows[position - 1]["days"]):
                self.assert_follows(self.corrected(rows, position), 2)

    def test_an_ordinary_correction_of_the_drug_dose_or_usage_is_refused(self):
        a, b, c, d = self.separate_rps()
        changed = dict(a_drug=line("合成薬E", days=28, started_on="2026-12-01", ended_on="2026-12-28"),
                       dose=dict(b, dosage=dict(b["dosage"], amount="2"), days=14),
                       usage=dict(b, usage="別の合成用法", days=14))
        for name, row in changed.items():
            with self.subTest(name):
                self.assert_refused([a, row, c, d], 2)

    def test_a_different_route_is_not_the_same_row(self):
        # 経口薬の行は投与経路を指定できないので、照合の関数を直接確かめる。
        row = line(days=28, route="intravenous")
        before = dict(lines=[row], medication_changes=[transfer(1, MOVED)])
        self.assertEqual(medication._retained(before, [transfer(1, MOVED)], [dict(row, days=14)], []), {0})
        with self.assertRaises(ValueError):
            medication._retained(before, [transfer(1, MOVED)], [dict(row, route="subcutaneous", days=14)], [])

    def test_rows_of_one_drug_that_differ_only_in_days(self):
        a, b, *_ = self.separate_rps()
        short = dict(b, days=14, ended_on="2026-12-14")
        lines = [a, b, dict(short, rp_no=3)]
        # 内容を変えない並べ替えは追う。
        self.assert_follows(self.corrected([short, b, a], 2, lines=lines), 2)
        # 日数を直すと、どの行が元の行か分からない。位置のままでも入れ替えても受け付けない。
        for rows, position in (([a, dict(b, days=21), short], 2), ([a, dict(b, days=14), dict(short, days=28)], 2),
                               ([a, dict(b, days=14), dict(short, days=28)], 3), ([a, b], 2)):
            with self.subTest(rows=[r["days"] for r in rows], position=position):
                self.assert_refused(rows, position, lines=lines)

    def test_splitting_one_drug_into_two_rows_does_not_move_the_record(self):
        a, b, c, d = self.separate_rps()
        rows = [a, dict(b, days=14), c, d, dict(b, days=7)]
        for position in (2, 5):
            with self.subTest(position=position):
                self.assert_refused(rows, position)

    def test_no_plan_is_returned_when_the_record_could_not_be_saved(self):
        # 同じ内容の2行は、片方を短縮するときも、別の薬の短縮で位置がずれるときも、記録を保てない。
        a, b, *_ = self.lines
        twins_after = [a, b, dict(b)]
        twins_move = [b, a, dict(a)]
        cases = (("marked_twin", twins_after, transfer(2, MOVED), 2),
                 ("other_twin", twins_after, transfer(3, MOVED), 2),
                 ("moved_twins", twins_move, transfer(2, MOVED), 1),
                 ("moved_twins_ordinary", twins_move, _item(start="2026-12-01", role="continue", position=2), 1))
        for name, lines, record, shortened in cases:
            with self.subTest(name):
                self.lines = lines
                self.spec["days_by_line"] = [dict(position=shortened, days=21)]
                self.select(medication_changes=[record])
                before = self.db.total_changes
                self.assertEqual(self.preview(), {"plan": None, "error": "rp_split.medication_changes"})
                self.assertEqual(self.db.total_changes, before)

    def test_twins_without_a_record_can_still_be_split(self):
        a, b, *_ = self.lines
        self.lines = [a, b, dict(b)]
        self.select()
        self.assertIsNone(self.preview()["error"])
