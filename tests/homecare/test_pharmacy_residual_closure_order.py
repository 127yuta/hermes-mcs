"""#1865 照会の終了(撤回・却下)や反映と、薬の訂正の順番が入れ替わっても、選択と保留を取り違えない。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
準備は test_pharmacy_residual_course_partition と同じで、A(1日2錠)の手持ちは15錠(7日分と1錠)、回答は21日。"""
from unittest import TestCase

import test_pharmacy_residual_course_identity as identity
import test_pharmacy_residual_course_other_updates as other
import test_pharmacy_residual_course_partition as partition
import test_pharmacy_residual_course_session as session
import test_pharmacy_residual_course_withdrawal as withdrawal

A, B = partition.A, partition.B
DAY, END, SHORT_END = session.DAY, session.END, session.SHORT_END
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "register",
          "answer_21_days", "course", "choice", "split", "save")
WITHDRAWAL_SHARED = ("preview", "assert_held", "correct", "confirm_current", "withdraw")
REFLECTION_SHARED = ("choose", "chosen", "read_decisions", "assert_selected", "use_seven_days",
                     "resolve", "reflected", "note_on_b", "period_of_b", "assert_a_kept_after")


class ResidualClosureOrder(TestCase):
    def reject(self):
        """薬剤師が、回答を採用しないと確定する。処方は変えない。"""
        self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "rejected"})

    def change_a_days(self, days, ended_on):
        """薬剤師の通常の訂正で、A の日数だけを変える。"""
        a, b = self.stored()["lines"]
        saved = self.correct([identity._line(a, 1, days=days, ended_on=ended_on), identity._line(b, 2)])
        self.assertEqual((saved["lines"][0]["days"], saved["lines"][0]["ended_on"]), (days, ended_on))

    # ---- 日数を変えずに終了した照会の後、次の回答を保存する ----
    def test_a_closed_answer_that_left_28_days_does_not_conflict_with_the_next_one(self):
        for close in (self.withdraw.__name__, self.reject.__name__):
            for action in partition.SUPPLY:
                with self.subTest(close=close, action=action):
                    self.setUp()
                    self.register(A, B)
                    self.answer_21_days(A)
                    getattr(self, close)()
                    self.assertEqual(self.stored(), self.rx)
                    self.answer_21_days(A)
                    # save は保存直後の選択、今回分、服用全体の予定が新しい回答のものであることを確かめる。
                    self.save({1: action})

    # ---- B の訂正の後に A を短くして撤回する ----
    def test_a_withdrawal_after_correcting_b_then_a_does_not_deduct_the_stock_again(self):
        """B のメモを直して期間を確定した版には A の28日が残る。これを撤回後の復元と数えない。"""
        histories = {"Bの訂正→Aを21日": (True, (21,)),
                     "Bの訂正→21→28→21": (True, (21, 28, 21)),
                     "21→28→21": (False, (21, 28, 21))}
        for name, (note_first, days_of_a) in histories.items():
            for confirmed in (False, True):
                with self.subTest(name, confirmed=confirmed):
                    self.setUp()
                    self.register(A, B)
                    self.answer_21_days(A)
                    if note_first:
                        a, b = self.stored()["lines"]
                        self.correct([identity._line(a, 1), identity._line(b, 1, comment="合成のBのメモ")])
                        self.confirm_current()
                    for days in days_of_a:
                        self.change_a_days(days, {21: SHORT_END, 28: END}[days])
                    if confirmed:
                        self.confirm_current()
                    with self.subTest("撤回前"):
                        self.assert_held()
                    self.withdraw()
                    self.assert_held()

    # ---- 反映の後で B を変え、元の内容に戻す ----
    def test_an_unverified_withdrawal_does_not_release_the_earlier_reduction(self):
        self.register(A, B)
        self.answer_21_days(A)
        self.change_a_days(21, SHORT_END)
        self.withdraw()
        self.assert_held()
        other.ResidualCourseOtherUpdates.drop_audit(self, "pharmacy.inquiry.withdraw", self.inquiry["inquiry_id"], 0)
        self.assert_held()

    def test_reverting_b_after_reflection_keeps_a_without_reapplying_the_inquiry(self):
        for change in ("note_on_b", "period_of_b"):
            for action in partition.SUPPLY:
                for status in ("partial", "reflected"):
                    with self.subTest(change=change, action=action, status=status):
                        self.setUp()
                        self.reflected(action, status)
                        self.assert_a_kept_after(lambda: self.change_and_revert_b(change), action)

    def change_and_revert_b(self, change):
        original = self.stored()["lines"][1]
        changed = getattr(self, change)()
        self.assertNotEqual(changed["lines"][1], original)
        self.assert_not_applied()
        # 戻す前は A の選択が残る。以後の失敗は、元の内容に戻したことで起きる。
        rows, decisions = self.read_decisions()
        self.assertEqual(decisions.get(1), self.chosen())
        a, b = changed["lines"]
        reverted = self.correct([identity._line(a, a["rp_no"]), identity._line(original, b["rp_no"])])
        self.assertEqual(reverted["lines"][1], original)
        self.assert_not_applied()
        return reverted

    def assert_not_applied(self):
        self.assertEqual(self.evidence()["basis"]["effective_after_inquiry"]["applied_inquiry_ids"], [])


for _source, _names in ((partition.ResidualCoursePartition, SHARED),
                        (withdrawal.ResidualCourseWithdrawal, WITHDRAWAL_SHARED),
                        (other.ResidualCourseOtherUpdates, REFLECTION_SHARED)):
    for _name in _names:
        setattr(ResidualClosureOrder, _name, getattr(_source, _name))
del _source  # 残すと unittest が借用元の試験まで集める。
