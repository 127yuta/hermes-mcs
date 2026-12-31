"""#1871 継続の確認を挟んだ行で、転院の引継ぎが漏れず、戻らず、別の用量へ移らない。

公開の処方APIだけを使う完全合成の一時DB。読取りの補助は test_pharmacy_transfer_continuation と同じ。
時点コードで区切る発効は別の試験が扱い、ここは日付だけの指定を扱う。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
import test_pharmacy_transfer_continuation as base
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world

# P1 の処方日、P2 の継続確認日、転院の発効日、発効日より後。
ISSUED, CONFIRMED_ON, MOVED, AFTER = base.ISSUED, "2026-01-20", base.MOVED, "2026-02-05"
A, B, CANDIDATE, RECHECK = base.A, base.B, base.CANDIDATE, base.RECHECK


def continued(source, *, on=CONFIRMED_ON, position=1, relation="none"):
    return _item(relation, role="continue", position=position, start=on, timings=[],
                 previous=_ref(source, position))


class ContinuedRows(TestCase):
    confirmed = base.TransferContinuation.confirmed
    edit = base.TransferContinuation.edit
    record = base.TransferContinuation.record
    candidates = base.TransferContinuation.candidates
    rows = base.TransferContinuation.rows
    outlook = base.TransferContinuation.outlook
    saved_outlook = base.TransferContinuation.saved_outlook
    assert_transfer = base.TransferContinuation.assert_transfer
    assert_no_transfer = base.TransferContinuation.assert_no_transfer

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "continued.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    # ---- 公開 API の操作 ----
    def reread(self, rx):
        stored, = self.w.read(id=rx["prescription_id"])["items"]
        return stored

    def first(self, amount="1"):
        """A と B の定期処方 P1。期間を確定する。"""
        return self.confirmed(self.w.create(ISSUED, [
            _drug("A", 1, amount=amount, started_on=ISSUED), _drug("B", 2, started_on=ISSUED)]))

    def mark(self, rx):
        """薬剤師が P の A に転院の発効日を記録し、保存した版を読み直す。"""
        self.record(rx, base.transfer(1))
        return self.reread(rx)

    def second(self, source, day, *changes, copied, lines=None):
        """継続を確認した次の処方。``copied`` は前回Do、そうでなければ手入力。"""
        lines = lines or base.drugs(day)
        fields = {"copied_from": source["prescription_id"]} if copied else {}
        params = dict(expected_source_version=source["version"],
                      expected_previous_key=f"source:{source['source_id']}") if copied else {}
        values = self.w.values(day, lines, changes=list(changes), **fields)
        saved = self.w.write("prescription.create", self.w.request(values, **params))["record"]
        self.confirmed(saved)
        return self.reread(saved)

    def again(self, source, day, lines=None):
        """前回Do でもう一度写す。扱いは引き継がない。"""
        return self.second(source, day, copied=True, lines=lines)

    # ---- 照合 ----
    def assert_moved(self, rx, on=AFTER, label=""):
        """前回定期は A だけ要確認で写せず、次回の見通しは発効日を示す。二つは別々に照合する。"""
        with self.subTest(f"{label} 前回定期"):
            current, rows = self.candidates(on, rx)
            self.assertEqual((rows[A][0], rows[B]), ("review", ("eligible", [])), rows)
            self.assertIn("care_transfer", rows[A][1], rows)
            a, other = current["rows"]
            self.assertEqual((a["transfer_on"], a["transfer_evidence"]), (MOVED, "pharmacist"))
            for field in ("transfer_on", "transfer_evidence"):
                self.assertNotIn(field, other)
            self.assertEqual(current["positions"], [2])
            before = self.db.total_changes
            with self.assertRaises(InvalidFields):
                self.w.request(**_copy(self.w, current, on, base.drugs(on), positions=[1, 2]))
            self.assertEqual(self.db.total_changes, before)
        with self.subTest(f"{label} 見通し"):
            outlook = self.saved_outlook(rx)
            self.assert_transfer(outlook[A])
            self.assert_no_transfer(outlook[B])

    def assert_released(self, rx, on=AFTER, label=""):
        """A と B の両方を写せて、次回の見通しにも転院は出ない。"""
        with self.subTest(f"{label} 前回定期"):
            current, rows = self.candidates(on, rx)
            self.assertEqual(rows, {A: ("eligible", []), B: ("eligible", [])})
            self.assertEqual(current["positions"], [1, 2])
            for row in current["rows"]:
                self.assertNotIn("transfer_on", row)
                self.assertNotIn("transfer_evidence", row)
        with self.subTest(f"{label} 見通し"):
            for row in self.saved_outlook(rx).values():
                self.assert_no_transfer(row)

    # ---- 漏れ: 発効前に確認した継続 ----
    def test_a_continuation_confirmed_before_the_effective_date_keeps_the_transfer(self):
        for label, copied in (("前回Do", True), ("手入力", False)):
            with self.subTest(label):
                self.reset()
                p1 = self.mark(self.first())
                p2 = self.second(p1, CONFIRMED_ON, continued(p1), copied=copied)
                self.assertEqual(self.rows("2026-01-31", p2)[A], ("eligible", []))
                self.assert_moved(p2, MOVED, f"{label} 当日")
                self.assert_moved(p2, AFTER, label)

    def test_the_transfer_survives_one_more_copy_of_that_continuation(self):
        p1 = self.mark(self.first())
        p2 = self.second(p1, CONFIRMED_ON, continued(p1), copied=True)
        self.assert_moved(self.again(p2, "2026-01-25"))

    def test_a_transfer_recorded_after_the_continuation_reaches_it(self):
        p1 = self.first()
        p2 = self.second(p1, CONFIRMED_ON, continued(p1), copied=True)
        self.mark(p1)
        self.assert_moved(self.reread(p2))

    # ---- 復活: 発効後に改めて確認した継続 ----
    def test_a_continuation_confirmed_after_the_effective_date_releases_the_old_record(self):
        for label, copied in (("前回Do", True), ("手入力", False)):
            with self.subTest(label):
                self.reset()
                p1 = self.mark(self.first())
                p2 = self.second(p1, AFTER, continued(p1, on=AFTER), copied=copied)
                self.assert_released(p2, label=f"{label} 直接")
                p3 = self.again(p2, AFTER)
                self.assert_released(p3, label=f"{label} 写し1回")
                self.assert_released(self.again(p3, AFTER), label=f"{label} 写し2回")

    def test_a_continuation_dated_the_effective_day_is_held(self):
        p1 = self.mark(self.first())
        p2 = self.second(p1, MOVED, continued(p1, on=MOVED), copied=True)

        def held(label, rx):
            with self.subTest(f"{label} 前回定期"):
                current, rows = self.candidates(AFTER, rx)
                self.assertEqual((rows[A][0], rows[B][0]), ("review", "eligible"), rows)
                self.assertEqual(current["positions"], [2])
            with self.subTest(f"{label} 見通し"):
                outlook = self.saved_outlook(rx)
                self.assertEqual(outlook[A]["classification"], RECHECK, outlook[A])
                self.assertEqual(outlook[B]["classification"], CANDIDATE, outlook[B])

        held("直接", p2)
        held("写し", self.again(p2, MOVED))

    # ---- 行の一致: 用量や時点が違う行へ移さない ----
    def assert_not_received(self, rx, label):
        with self.subTest(f"{label} 前回定期"):
            rows = self.rows(AFTER, rx)
            self.assertNotIn("care_transfer", rows[A][1], rows)
        with self.subTest(f"{label} 見通し"):
            self.assert_no_transfer(self.saved_outlook(rx)[A])

    def test_a_row_with_another_dose_or_timing_does_not_receive_the_transfer(self):
        """P1 の A（2錠・朝）を違う内容の行で継続した P2 と、その写し P3。"""
        for label, change in (("用量", {"amount": "1"}), ("時点", {"amount": "2", "slots": ("evening",)})):
            with self.subTest(label):
                self.reset()
                p1 = self.mark(self.first(amount="2"))

                def lines(day, change=change):
                    return [_drug("A", 1, started_on=day, **change), _drug("B", 2, started_on=day)]

                p2 = self.second(p1, CONFIRMED_ON, continued(p1, relation="total"), copied=False,
                                 lines=lines(CONFIRMED_ON))
                with self.subTest("直接"):
                    self.assert_not_received(p2, "直接")
                with self.subTest("写し"):
                    self.assert_not_received(self.again(p2, "2026-01-25", lines("2026-01-25")), "写し")

    # ---- 版の更新: 転院を示していない薬は変わらない ----
    def test_recording_the_transfer_later_does_not_hold_the_other_drug(self):
        p1 = self.first()
        p2 = self.second(p1, CONFIRMED_ON, continued(p1, position=2), copied=True)
        before = self.rows("2026-01-31", p2)[B]
        self.mark(p1)
        p2 = self.reread(p2)
        for day in ("2026-01-31", AFTER):
            with self.subTest(day):
                self.assertEqual(self.rows(day, p2)[B], before)
        self.assert_no_transfer(self.saved_outlook(p2)[B])
        with self.subTest("期間の確定"):
            self.confirmed(p2)

    def test_redated_and_withdrawn_marks_preserve_only_unchanged_references(self):
        p1 = self.first()
        p2 = self.second(p1, CONFIRMED_ON, continued(p1, position=2), copied=True)
        marked = self.mark(p1)
        revised = self.record(marked, base.transfer(1, "2026-02-02"),
                              medication_withdrawals=[{"number": 1, "reason": "correction"}])
        old_day, _ = self.candidates(MOVED, p2)
        self.assertEqual(old_day["positions"], [1, 2])
        self.assertNotIn("transfer_on", old_day["rows"][0])
        current, _ = self.candidates(AFTER, p2)
        self.assertEqual(current["positions"], [2])
        self.assertEqual(current["rows"][0]["transfer_on"], "2026-02-02")
        base.TransferContinuation.withdraw(self, revised)
        self.assert_released(p2)

        # 監査の原本は変更せず、途中の1版を取得できない場合を作る。
        from pharmacy_change_impact import audit_batch

        def missing(*args, **options):
            records = audit_batch(*args, **options)
            records.get(marked["prescription_id"], {}).pop(marked["version"], None)
            return records

        with patch("pharmacy_regular_history.audit_batch", missing):
            self.assertEqual(self.rows(AFTER, p2)[B], ("review", ["unavailable"]))

    def test_an_intermediate_correction_does_not_become_a_transfer_only_change(self):
        for what in ("用量", "メモを変更して戻す"):
            with self.subTest(what):
                self.reset()
                p1 = self.first()
                p2 = self.second(p1, CONFIRMED_ON, continued(p1, position=2), copied=True)
                if what == "用量":
                    other = _drug("B", 2, amount="2", started_on=ISSUED)
                    p1 = self.w.update(p1, lines=[p1["lines"][0], other], prep_groups=[], mixes=[])
                else:
                    p1 = self.w.update(p1, note="合成の追記")
                    p1 = self.w.update(p1, note="")
                self.mark(p1)
                self.assertEqual(self.rows(AFTER, p2)[B], ("review", ["unavailable"]))

    def test_recording_the_transfer_later_keeps_the_other_drug_stopped(self):
        p1 = self.first()
        stop = _item("stop", start="2026-01-10", previous=_ref(p1, 2), timings=[])
        self.w.create("2026-01-10", [_drug("C", 1, started_on="2026-01-10")], kind="temporary", changes=[stop])
        before = self.rows("2026-01-31", p1)[B]
        self.assertEqual(before[0], "excluded", before)
        p1 = self.mark(p1)
        self.assertEqual(self.rows("2026-01-31", p1)[B], before)

    def reset(self):
        """同じ試験の中で次の例を空のDBから始める。"""
        self.doCleanups()
        self.setUp()
