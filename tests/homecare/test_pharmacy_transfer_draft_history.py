"""#1871 #1749 前回Doを重ねた後、服用時点のない薬、手入力の継続で、見通しの転院と中止が落ちないか。

公開の処方APIだけを使う完全合成の一時DB。実行者は常駐ログインの職員一人。見通しは登録・訂正の確認で読み、
何も書かないことは読取りの補助が確かめる。``control`` を名に含む試験は、今の版で成り立つ対照。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import test_pharmacy_transfer_continuation as base
import test_pharmacy_transfer_continued_rows as continued_rows
from rx_testkit import line
from test_pharmacy_medication_changes import _drug, _item, _ref, _world

# 転院の発効日は base.MOVED(2/1)。P1、P2、P3 の処方日と、P3 より後または前に始まる中止。
P1, P2, P3 = base.ISSUED, "2026-01-12", "2026-01-19"
STOP_ISSUED, STOP_FROM = "2026-01-24", "2026-01-25"
EARLY_ISSUED, EARLY_FROM = "2026-01-14", "2026-01-15"
A, B, CANDIDATE, RECHECK, MOVED = base.A, base.B, base.CANDIDATE, base.RECHECK, base.MOVED


def timed(day, amount="1"):
    return [_drug("A", 1, amount=amount, started_on=day), _drug("B", 2, started_on=day)]


def untimed(day, amount="1"):
    """A は服用時点のない頓用。B は朝の定期。"""
    a = line(A, 1, form="2", times=10, amount=amount, drug_code="690000001", started_on=day)
    return [a, _drug("B", 2, started_on=day)]


class TransferDraftHistory(TestCase):
    confirmed = base.TransferContinuation.confirmed
    edit = base.TransferContinuation.edit
    record = base.TransferContinuation.record
    candidates = base.TransferContinuation.candidates
    rows = base.TransferContinuation.rows
    outlook = base.TransferContinuation.outlook
    saved_outlook = base.TransferContinuation.saved_outlook
    assert_transfer = base.TransferContinuation.assert_transfer
    assert_no_transfer = base.TransferContinuation.assert_no_transfer
    reread = continued_rows.ContinuedRows.reread
    mark = continued_rows.ContinuedRows.mark
    reset = continued_rows.ContinuedRows.reset

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "draft.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    # ---- 公開 API の操作 ----
    def first(self, lines=timed):
        # 見通しは比較する前の処方がないと開かないので、同じ内容の一つ前を置く。
        self.w.create(base.EARLIER, lines(base.EARLIER))
        return self.confirmed(self.w.create(P1, lines(P1)))

    def draft(self, source, day, lines, **fields):
        """前回Do の下書き。"""
        return dict(values=self.w.values(day, lines, copied_from=source["prescription_id"], **fields),
                    expected_source_version=source["version"],
                    expected_previous_key=f"source:{source['source_id']}")

    def copy(self, source, day, lines):
        request = self.w.request(**self.draft(source, day, lines))
        return self.confirmed(self.w.write("prescription.create", request)["record"])

    def draft_outlook(self, body):
        body = dict(body)
        return self.outlook(body.pop("values"), **body)

    def stop(self, target, *, issued=STOP_ISSUED, start=STOP_FROM):
        """別の処方元の臨時処方が、target の A を中止する。"""
        self.w.create(issued, [_drug("C", started_on=issued)], kind="temporary", institution="合成別院",
                      changes=[_item("stop", start=start, previous=_ref(target, 1), timings=[])])

    def assert_stopped(self, rows):
        self.assertIn("medication_change_recheck", rows[A]["reasons"], rows[A])
        self.assertEqual(rows[A]["classification"], RECHECK, rows[A])
        self.assertNotIn("medication_change_recheck", rows[B]["reasons"], rows[B])

    def chain(self):
        p1 = self.first()
        p2 = self.copy(p1, P2, timed(P2))
        return p1, p2

    # ---- 1. 写し元のさらに元へ届いた中止 ----
    def test_correcting_a_copy_back_to_its_original_dose_matches_the_next_regular_outlook(self):
        original = self.mark(self.first())
        copied = self.copy(original, P2, timed(P2))

        def dose(amount):
            return dict(lines=timed(P2, amount), prep_groups=[], mixes=[])

        altered = self.w.update(copied, **dose("2"))
        self.assert_no_transfer(self.saved_outlook(altered)[A])
        before_save = self.outlook(dose("1"), editing=altered)
        restored = self.w.update(altered, **dose("1"))
        self.assert_transfer(self.saved_outlook(restored)[A])
        self.assertIn("care_transfer", self.rows(MOVED, restored)[A][1])
        self.assert_transfer(before_save[A])
        self.assert_no_transfer(before_save[B])

    def test_same_day_total_targeting_the_edited_prescription_keeps_only_that_row_on_hold(self):
        original = self.first()
        self.w.create(P1, [_drug("A", amount="2", started_on=P1, days=3)],
                      kind="temporary", institution="合成別院",
                      changes=[_item("total", previous=_ref(original), start=P1, ends_on="2026-01-07")])
        self.assert_stopped(self.saved_outlook(original))
        moved = [_drug("B", 1, started_on=P1), _drug("A", 2, started_on=P1)]
        self.assert_stopped(self.outlook(dict(lines=moved, prep_groups=[], mixes=[]), editing=original))

    def test_control_a_stop_of_the_direct_source_reaches_the_saved_and_changed_drafts(self):
        _, p2 = self.chain()
        self.stop(p2)
        for amount in ("1", "2"):
            with self.subTest(amount=amount):
                self.assert_stopped(self.draft_outlook(self.draft(p2, P3, timed(P3, amount))))
        self.assert_stopped(self.saved_outlook(self.copy(p2, P3, timed(P3))))

    def test_control_the_regular_candidate_holds_the_stop_of_the_first_prescription(self):
        p1, p2 = self.chain()
        p3 = self.copy(p2, P3, timed(P3))
        self.stop(p1)
        current, rows = self.candidates(MOVED, p3)
        self.assertEqual((rows[A][0], rows[B][0], current["positions"]), ("review", "eligible", [2]), rows)

    def test_a_stop_of_the_first_prescription_starting_after_this_issue_date_reaches_the_outlook(self):
        p1, p2 = self.chain()
        p3 = self.copy(p2, P3, timed(P3))
        self.stop(p1)
        self.assert_stopped(self.saved_outlook(p3))

    def test_a_stop_of_the_first_prescription_reaches_a_draft_with_another_dose(self):
        p1, p2 = self.chain()
        self.stop(p1)
        # 処方日が中止の開始後の下書き。同じ用量は保留になり、用量だけを変えた対照との差を見る。
        for amount in ("1", "2"):
            with self.subTest(amount=amount):
                self.assert_stopped(self.draft_outlook(self.draft(p2, STOP_FROM, timed(STOP_FROM, amount))))

    # ---- 2. 服用時点のない薬 ----
    def test_control_an_untimed_drug_shows_the_transfer_on_its_own_prescription(self):
        p1 = self.mark(self.first(untimed))
        self.assert_transfer(self.saved_outlook(p1)[A])

    def test_an_unchanged_untimed_drug_keeps_the_transfer_on_the_copy(self):
        p1 = self.mark(self.first(untimed))
        body = self.draft(p1, P2, untimed(P2))
        with self.subTest("登録前"):
            self.assert_transfer(self.draft_outlook(body)[A])
        p2 = self.copy(p1, P2, untimed(P2))
        with self.subTest("登録後"):
            rows = self.saved_outlook(p2)
            self.assert_transfer(rows[A])
            self.assert_no_transfer(rows[B])

    def test_control_a_new_dose_of_an_untimed_drug_receives_no_transfer(self):
        p1 = self.mark(self.first(untimed))
        p2 = self.copy(p1, P2, untimed(P2, "2"))
        self.assert_no_transfer(self.saved_outlook(p2)[A])

    def stopped_two_copies_later(self, lines, amount):
        """P1→P2→P3 と写した後、P3 の処方日より前に始まる中止が P1 に届く。P3 を開き直す。"""
        p1 = self.first(lines)
        p2 = self.copy(p1, P2, lines(P2, amount))
        p3 = self.copy(p2, P3, lines(P3, amount))
        self.stop(p1, issued=EARLY_ISSUED, start=EARLY_FROM)
        return self.saved_outlook(p3)

    def test_control_a_timed_drug_keeps_a_stop_from_two_copies_back(self):
        self.assert_stopped(self.stopped_two_copies_later(timed, "1"))

    def test_an_untimed_drug_keeps_a_stop_from_two_copies_back(self):
        for label, amount in (("同じ内容", "1"), ("用量変更", "2")):
            with self.subTest(label):
                self.reset()
                self.assert_stopped(self.stopped_two_copies_later(untimed, amount))

    # ---- 3. 手入力の継続を含む、登録前の見通し ----
    def manual(self, source, day, on):
        """``source`` の A の継続を ``on`` 付けで確認した、写し元のない新規の下書き。"""
        return dict(values=self.w.values(day, timed(day), changes=[continued_rows.continued(source, on=on)]))

    def save(self, body):
        record = self.w.write("prescription.create", self.w.request(**body))["record"]
        return self.reread(self.confirmed(record))

    def test_control_a_saved_manual_continuation_before_the_date_shows_the_transfer(self):
        p1 = self.mark(self.first())
        self.assert_transfer(self.saved_outlook(self.save(self.manual(p1, "2026-01-20", "2026-01-20")))[A])

    def test_a_new_manual_continuation_before_the_date_shows_the_transfer_before_saving(self):
        p1 = self.mark(self.first())
        rows = self.draft_outlook(self.manual(p1, "2026-01-20", "2026-01-20"))
        self.assert_transfer(rows[A])
        self.assert_no_transfer(rows[B])

    def test_control_a_saved_previous_do_continued_after_the_date_releases_the_transfer(self):
        p1 = self.mark(self.first())
        after = "2026-02-05"
        body = self.draft(p1, after, timed(after), changes=[continued_rows.continued(p1, on=after)])
        self.assert_no_transfer(self.saved_outlook(self.save(body))[A])

    def test_a_previous_do_continued_after_the_date_releases_the_transfer_before_saving(self):
        p1 = self.mark(self.first())
        after = "2026-02-05"
        body = self.draft(p1, after, timed(after), changes=[continued_rows.continued(p1, on=after)])
        self.assert_no_transfer(self.draft_outlook(body)[A])

    # ---- 4. 転院の記録がなく、写し元が手入力の継続・総量変更である見通し ----
    def unrelated(self, *, marked):
        """対象とつながらない処方の B。``marked`` だけがその転院の記録を変える。"""
        rx = self.w.create(base.EARLIER, [_drug("B", 1, started_on=base.EARLIER)],
                           kind="temporary", institution="合成別院")
        if marked:
            self.record(rx, base.transfer(1))

    def manual_change(self, source, change):
        """写し元を指定せず、``source`` の A への扱いを確認して手入力で登録する。"""
        return self.save(dict(values=self.w.values(P2, timed(P2), changes=[change])))

    def assert_only_a_stopped(self, outlooks):
        """``outlooks()`` を B の転院の有無で読み、A はどちらも要確認、他の薬は同じであることを見る。"""
        seen = {}
        for marked in (False, True):
            self.reset()
            self.unrelated(marked=marked)
            for label, rows in outlooks():
                with self.subTest(label, b_transfer=marked):
                    self.assert_stopped(rows)
                others = {name: row for name, row in rows.items() if name != A}
                seen.setdefault(label, []).append({
                    name: (row["classification"], sorted(row["reasons"]), row.get("transfer_on"))
                    for name, row in others.items()})
        for label, (without, with_b) in seen.items():
            with self.subTest(f"{label} の他の薬"):
                self.assertEqual(without, with_b)

    def copied_after_manual(self, change):
        """P1 → 手入力の P2 の後に P1 の A が中止され、P2 を前回Do した P3 を登録前後で読む。"""
        p1 = self.first()
        p2 = self.manual_change(p1, change(p1))
        self.stop(p1)
        yield "下書き", self.draft_outlook(self.draft(p2, P3, timed(P3)))
        yield "保存後", self.saved_outlook(self.copy(p2, P3, timed(P3)))

    def test_a_previous_do_of_a_manual_continuation_keeps_the_stop_of_the_first_prescription(self):
        self.assert_only_a_stopped(lambda: self.copied_after_manual(
            lambda p1: continued_rows.continued(p1, on=P2)))

    def test_a_previous_do_of_a_manual_total_change_keeps_the_stop_of_the_first_prescription(self):
        self.assert_only_a_stopped(lambda: self.copied_after_manual(
            lambda p1: _item("total", previous=_ref(p1, 1), role="continue", start=P2, ends_on="2026-02-08")))

    def manual_after_copy(self):
        """P1 → 前回Do の P2 の後に P1 の A が中止され、P2 を手入力で継続した P3 を登録前後で読む。"""
        _, p2 = chain = self.chain()
        self.stop(chain[0])
        body = self.manual(p2, P3, P3)
        yield "下書き", self.draft_outlook(body)
        yield "保存後", self.saved_outlook(self.save(body))

    def test_a_manual_continuation_of_a_previous_do_keeps_the_stop_of_the_first_prescription(self):
        self.assert_only_a_stopped(self.manual_after_copy)
