"""#1865 C02 同じ処方に二つ目の残薬照会が来たとき、前の照会が別の選択の読み直しを止めないこと。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
準備は test_pharmacy_residual_course_partition と同じ。同じ剤の A(1日2錠)と B(1日1錠)、A の手持ち15錠、回答21日。"""
from unittest import TestCase

import pharmacy_prescriptions as prescriptions
import test_pharmacy_residual_course_partition as partition
import test_pharmacy_residual_course_session as session

A, B = partition.A, partition.B
DAY, END = session.DAY, session.END
ORIGINAL = (28, DAY, END)
UNSET = (None, None, None)
SHORT = partition.COURSE["shorten"]
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "register",
          "answer_21_days", "course", "choice", "split", "save")


def _line(drug, rp, **changes):
    """保存した行を訂正の入力に戻す。"""
    values = {key: drug[key] for key in prescriptions.LINE_FIELDS if key in drug}
    return {**values, "rp_no": rp, **changes}


class ResidualCourseRepeated(TestCase):
    def read_back(self):
        """薬ごとの (服用予定, 選択の状態, 理由, 扱い)。読み直しは何も書かない。"""
        seen = self.evidence()
        decisions = self.decisions(seen)
        return [((row["planned_days"], row["started_on"], row["ended_on"]),
                 *(decisions.get(row["position"], {}).get(key) for key in ("status", "reason", "action")))
                for row in seen["lines"]]

    def confirm_current(self):
        """次の照会を送る版を、薬剤師が期間を確認して用意する。"""
        current = self.stored()
        self.rx = self.ok("薬剤師", "prescription.confirm-periods",
                          {"id": current["prescription_id"], "expected_version": current["version"]})["record"]

    def test_a_withdrawn_choice_no_longer_holds_a_after_a_new_answer_is_chosen(self):
        for action in partition.SUPPLY:
            with self.subTest(first=action):
                self.setUp()
                self.register(A, B)
                self.answer_21_days(A)
                self.save({1: action})
                self.ok("薬剤師", "inquiry.withdraw", {
                    "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
                    "reason": "合成の取消"})
                # 撤回した回答の選択は使わず、A の予定だけを保留する。
                a, b = self.read_back()
                self.assertEqual(a[:2], (UNSET, "review"))
                self.assertEqual(b, (ORIGINAL, None, None, None))

                # 薬剤師が通常の訂正で A を元の28日に戻し、B と同じ剤にまとめる。
                saved_a, saved_b = self.stored()["lines"]
                body = {"id": self.rx["prescription_id"], "expected_version": self.stored()["version"], "values": {
                    "lines": [_line(saved_a, 1, days=28, started_on=DAY, ended_on=END), _line(saved_b, 1)],
                    "prep_groups": [], "mixes": []}}
                body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
                self.ok("薬剤師", "prescription.update", body)
                self.confirm_current()

                # 二つ目の照会と回答。試算と保存は通常どおりできる。
                self.answer_21_days(A)
                target, spec, answer = self.split([self.choice(1, "shorten")])
                self.assertIsNone(answer["error"], answer)
                body = {**target, "rp_split": spec,
                        "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
                body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
                saved = self.ok("薬剤師", "prescription.update", body)["record"]
                self.assertEqual([(row["days"], row["started_on"], row["ended_on"]) for row in saved["lines"]],
                                 [SHORT, ORIGINAL])
                a, b = self.read_back()
                self.assertEqual(b, (ORIGINAL, None, None, None))
                self.assertEqual(a, (SHORT, "selected", None, "shorten"))

    def choose_b_after_a(self, first_target, action):
        """一つ目の照会で A だけを訂正し(未反映)、二つ目の照会で B だけの短縮を選ぶ。"""
        self.register(A, B)
        self.answer_21_days(first_target)
        self.save({1: action})
        first_a, first_b = self.read_back()
        self.assertEqual(first_a, (partition.COURSE[action], "selected", None, action))
        self.assertEqual(first_b, (ORIGINAL, None, None, None))
        self.confirm_current()
        self.assertEqual(self.read_back(), [first_a, first_b])

        self.answer_21_days(B)
        target, spec, answer = self.split([self.choice(2, "shorten")])
        self.assertIsNone(answer["error"], answer)
        body = {**target, "rp_split": spec,
                "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        saved = self.ok("薬剤師", "prescription.update", body)["record"]
        self.assertEqual([row["drug_name"] for row in saved["lines"]], [A, B])
        self.assertEqual((saved["lines"][1]["days"], saved["lines"][1]["started_on"], saved["lines"][1]["ended_on"]),
                         SHORT)
        return first_a, self.read_back()

    def test_a_first_inquiry_naming_a_leaves_the_later_choice_of_b(self):
        """対照。一つ目の照会の対象が A と読める場合。"""
        for action in partition.SUPPLY:
            with self.subTest(first=action):
                self.setUp()
                first_a, (a, b) = self.choose_b_after_a(A, action)
                self.assertEqual(a, first_a)
                self.assertEqual(b, (SHORT, "selected", None, "shorten"))

    def test_a_free_text_first_inquiry_does_not_hold_the_later_choice_of_b(self):
        for action in partition.SUPPLY:
            with self.subTest(first=action):
                self.setUp()
                first_a, (a, b) = self.choose_b_after_a("残薬調整", action)
                self.assertEqual(a, first_a)
                self.assertEqual(b, (SHORT, "selected", None, "shorten"))


for _name in SHARED:
    setattr(ResidualCourseRepeated, _name, getattr(partition.ResidualCoursePartition, _name))
