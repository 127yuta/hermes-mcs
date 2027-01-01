"""#1865 回答を撤回しても、日数を減らしたままの薬から同じ手持ちをもう一度引かないこと。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
準備は test_pharmacy_residual_course_partition と同じで、A(1日2錠)の手持ちは15錠(7日分と1錠)、回答は21日。"""
from itertools import product
from unittest import TestCase

import pharmacy_prescriptions as prescriptions
from rx_testkit import line
import test_pharmacy_residual_course_partition as partition
import test_pharmacy_residual_course_session as session
import test_pharmacy_residual_course_use as use

A, B, C = partition.A, partition.B, "合成薬C"
DAY, END, SHORT_END = session.DAY, session.END, session.SHORT_END
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "register",
          "answer_21_days", "course", "choice", "split", "save")
USE_SHARED = ("use_body", "use_and_check", "damage_audit")


def _line(drug, rp, **changes):
    """保存した行を訂正の入力に戻す。"""
    values = {key: drug[key] for key in prescriptions.LINE_FIELDS if key in drug}
    return {**values, "rp_no": rp, **changes}


class ResidualCourseWithdrawal(TestCase):
    def preview(self, position):
        """照会を指定しない期間の試算。何も書かない。"""
        return self.reading("薬剤師", "prescription.preview", {
            "id": self.rx["prescription_id"], "expected_version": self.stored()["version"],
            "residual_course_preview": {"position": position}})["residual_course"]

    def assert_held(self, position=1):
        shown = self.preview(position)
        self.assertEqual((shown["status"], shown["on_hand_days"], shown["requested_days"], shown["periods"]),
                         ("review", None, None, {}), shown["reason"])

    def correct(self, lines):
        """薬剤師の通常の訂正。分離案と期間の選択は使わない。"""
        body = {"id": self.rx["prescription_id"], "expected_version": self.stored()["version"],
                "values": {"lines": lines, "prep_groups": [], "mixes": []}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        return self.ok("薬剤師", "prescription.update", body)["record"]

    def confirm_current(self):
        current = self.stored()
        self.rx = self.ok("薬剤師", "prescription.confirm-periods",
                          {"id": current["prescription_id"], "expected_version": current["version"]})["record"]

    def withdraw(self):
        self.ok("薬剤師", "inquiry.withdraw", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "reason": "合成の取消"})

    def shorten_by_hand(self, names):
        """照会の回答どおり、通常の訂正で A だけを21日にする。"""
        self.register(*names)
        self.answer_21_days(A)
        a, *others = self.stored()["lines"]
        saved = self.correct([_line(a, 1, days=21, ended_on=SHORT_END),
                              *(_line(row, 2) for row in others)])
        self.assertEqual((saved["lines"][0]["days"], saved["lines"][0]["ended_on"]), (21, SHORT_END))

    # ---- P2-A: 通常の訂正の後に撤回する ----
    def test_a_withdrawal_after_an_ordinary_correction_does_not_deduct_the_stock_again(self):
        for names, confirmed in ((n, c) for n in ((A,), (A, B)) for c in (False, True)):
            with self.subTest(drugs=len(names), confirmed=confirmed):
                self.setUp()
                self.shorten_by_hand(names)
                if confirmed:
                    self.confirm_current()
                self.assert_held()
                other = self.preview(2)["reason"] if B in names else None
                self.withdraw()
                if B in names:
                    # 回答の対象でない薬の判定は、撤回の前後で変わらない。
                    self.assertEqual((other, self.preview(2)["reason"]), ("no_item", "no_item"))
                self.assert_held()

    def test_restoring_28_days_after_the_withdrawal_allows_a_new_answer(self):
        """対照。元の日数に戻せば、手持ちの案と再照会の選択が使える。"""
        self.shorten_by_hand((A, B))
        self.withdraw()
        a, b = self.stored()["lines"]
        self.correct([_line(a, 1, days=28, ended_on=END), _line(b, 1)])
        self.confirm_current()
        shown = self.preview(1)
        self.assertEqual((shown["status"], shown["on_hand_days"], shown["requested_days"], set(shown["periods"])),
                         ("proposed", 7, 21, {"residual_first", "shorten"}))
        self.answer_21_days(A)
        saved = self.save({1: "shorten"})
        self.assertEqual((saved["lines"][1]["days"], saved["lines"][1]["ended_on"]), (28, END))

    def test_original_days_restored_after_a_split_with_a_new_start(self):
        """分けた薬の開始日をずらして28日に戻しても、後で再び21日にすれば要確認。"""
        self.register(A, B)
        self.answer_21_days(A)
        self.save({1: "residual_first"})
        self.withdraw()
        a, b = self.stored()["lines"]
        self.correct([_line(a, 1, days=28, started_on="2027-01-05", ended_on="2027-02-01"), _line(b, 2)])
        self.confirm_current()
        shown = self.preview(1)
        self.assertEqual((shown["status"], shown["on_hand_days"], shown["requested_days"]), ("proposed", 7, 21))
        self.assertEqual(shown["periods"]["residual_first"]["supply"]["started_on"], "2027-01-12")
        a, b = self.stored()["lines"]
        self.correct([_line(a, 1, days=21, ended_on="2027-01-25"), _line(b, 2)])
        self.assert_held()
        self.assertEqual(self.preview(2)["reason"], "no_item")

    # ---- P3: 二つの照会がどちらも撤回済み ----
    def reduce_without_choice(self, days_by_position):
        """回答を受けた日数を、期間の扱いを選ばない分離案で保存する。"""
        entries = [{"position": position, "days": days} for position, days in days_by_position.items()]
        target, spec, answer = self.split(entries)
        self.assertIsNone(answer["error"], answer)
        body = {**target, "rp_split": spec,
                "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        return self.ok("薬剤師", "prescription.update", body)["record"]

    def register_three(self):
        lines = [line(name, 1, amount=amount, drug_code=code, usage=session.USAGE, days=28, started_on=DAY,
                      ended_on=END)
                 for name, amount, code in ((A, "2", "690000001"), (B, "1", "690000002"), (C, "1", "690000003"))]
        self.register(A)  # 手持ち15錠を登録してから、3薬の処方に差し替える。
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成病院",
                  "department": "合成内科", "issued_on": DAY, "lines": lines, "prep_groups": [], "mixes": []}
        digest = self.reading("事務", "prescription.preview", {"values": values})["digest"]
        rx = self.ok("事務", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(session.time.time() * 1000)}-{session.uuid.uuid4().hex}"})["record"]
        self.rx = rx
        self.confirm_current()

    def test_two_withdrawn_reductions_of_a_keep_the_stock_held(self):
        for withdrawn in ((1,), (2,), (1, 2)):
            with self.subTest(withdrawn=withdrawn):
                self.setUp()
                self.register_three()
                self.answer_21_days(f"{A}、{B}")
                first = self.inquiry["inquiry_id"]
                self.reduce_without_choice({1: 21, 2: 21})
                self.rx = self.stored()
                self.answer_21_days(A)
                second = self.inquiry["inquiry_id"]
                saved = self.reduce_without_choice({1: 14})
                self.assertEqual([row["days"] for row in saved["lines"]], [14, 21, 28])
                self.assert_held()
                for number in withdrawn:
                    inquiry = {1: first, 2: second}[number]
                    version, = self.db.execute("SELECT version FROM pharmacy_inquiries WHERE inquiry_id=?",
                                               (inquiry,)).fetchone()
                    self.ok("薬剤師", "inquiry.withdraw",
                            {"id": inquiry, "expected_version": version, "reason": "合成の取消"})
                self.assert_held()
                self.assertEqual(self.stored()["lines"], saved["lines"])

    # ---- P3: 撤回の後に監査が欠ける、重複する ----
    def test_a_withdrawn_choice_with_a_damaged_audit_proposes_no_dates(self):
        cases = [("壊さない", None)] + [(how, edition) for edition in ("照会の送信版", "回答からの訂正版")
                                      for how in ("欠落", "重複")]
        for how, edition in cases:
            with self.subTest(how=how, edition=edition):
                self.setUp()
                self.register(A, B)
                self.answer_21_days(A)
                self.saved = self.save({1: "residual_first"})
                self.withdraw()
                if edition:
                    self.damage_audit(self.rx["version"] if edition == "照会の送信版" else self.saved["version"], how)
                seen = self.evidence()
                a = seen["lines"][0]
                with self.subTest("選択"):
                    self.assertEqual(self.decisions(seen).get(1, {}).get("status"), "review")
                with self.subTest("予定"):
                    self.assertEqual((a["planned_days"], a["started_on"], a["ended_on"]), (None, None, None))
                with self.subTest("依頼の案"):
                    self.assert_held()
                # 14錠は記録できるが、今回分の 1/11 を使用開始日にしない。
                self.use_and_check({"used_quantity": 14}, 14, 7, use.NO_DATES)

    # ---- 終了した照会の後の、次の回答と通常の訂正 ----
    def close(self, how):
        """回答済みの照会を、撤回か「採用しない」の確定で終える。処方は変えない。"""
        if how == "withdraw":
            self.withdraw()
        else:
            self.ok("薬剤師", "inquiry.resolve", {
                "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "rejected"})

    def test_a_new_answer_after_moving_the_start_date_keeps_the_chosen_periods(self):
        """A の開始日だけを1/5に直してから照会を終える。次の回答の選択は、前の照会と競合しない。"""
        start, end, short_end = "2027-01-05", "2027-02-01", "2027-01-25"
        shortened = {"started_on": start, "ended_on": short_end, "days": 21}
        expected = {"shorten": {"course": shortened, "supply": shortened},
                    "residual_first": {"course": {"started_on": start, "ended_on": end, "days": 28},
                                       "supply": {"started_on": "2027-01-12", "ended_on": end, "days": 21}}}
        for names, how, action in ((n, h, a) for n in ((A,), (A, B)) for h in ("withdraw", "rejected")
                                   for a in expected):
            with self.subTest(drugs=len(names), close=how, action=action):
                self.setUp()
                self.register(*names)
                self.answer_21_days(A)
                a, *others = self.stored()["lines"]
                moved = self.correct([_line(a, 1, started_on=start, ended_on=end),
                                      *(_line(row, 2) for row in others)])["lines"][0]
                self.assertEqual((moved["days"], moved["started_on"], moved["ended_on"]), (28, start, end))
                self.close(how)
                self.confirm_current()
                self.answer_21_days(A)
                shown = self.course(1)
                self.assertEqual((shown["status"], shown["on_hand_days"], shown["periods"]),
                                 ("proposed", 7, expected), shown["reason"])
                target, spec, answer = self.split([self.choice(1, action)])
                self.assertIsNone(answer["error"], answer)
                body = {**target, "rp_split": spec,
                        "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
                body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
                self.ok("薬剤師", "prescription.update", body)
                seen = self.evidence()
                decision = self.decisions(seen).get(1, {})
                self.assertEqual((decision.get("status"), decision.get("reason"), decision.get("action")),
                                 ("selected", None, action))
                planned, supply = seen["lines"][0], self.stored()["lines"][0]
                course = expected[action]["course"]
                self.assertEqual((planned["planned_days"], planned["started_on"], planned["ended_on"]),
                                 (course["days"], course["started_on"], course["ended_on"]))
                self.assertEqual({key: supply[key] for key in ("days", "started_on", "ended_on")},
                                 expected[action]["supply"])

    def test_a_correction_to_21_days_after_closing_at_28_does_not_offer_14_days(self):
        """28日のまま照会を終え、次の回答を受けずに通常の訂正で21日にした場合も、手持ちを重ねて引かない。"""
        for names, how, confirmed in ((n, h, c) for n in ((A,), (A, B)) for h in ("withdraw", "rejected")
                                      for c in (False, True)):
            with self.subTest(drugs=len(names), close=how, confirmed=confirmed):
                self.setUp()
                self.register(*names)
                self.answer_21_days(A)
                self.close(how)
                self.assertEqual(self.stored(), self.rx)
                a, *others = self.stored()["lines"]
                saved = self.correct([_line(a, 1, days=21, ended_on=SHORT_END), *(_line(row, 2) for row in others)])
                self.assertEqual((saved["lines"][0]["days"], saved["lines"][0]["ended_on"]), (21, SHORT_END))
                if confirmed:
                    self.confirm_current()
                self.assert_held()

    # ---- 使用を記録せず照会を終えた後の、同じコードの薬の表記の訂正 ----
    def rewrite_a(self, **changes):
        """A の行だけを通常の訂正で書き換える。訂正前の B の行と訂正版を返す。"""
        a, b = self.stored()["lines"]
        saved = self.correct([_line(a, 1, **changes), _line(b, 2)])
        return b, saved

    def assert_b_apart(self, before, saved):
        seen = self.evidence()
        row = seen["lines"][1]
        self.assertEqual(saved["lines"][1], before)
        self.assertNotIn(2, self.decisions(seen))
        self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"]), (28, DAY, END))
        self.assertEqual(self.preview(2)["reason"], "no_item")
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)

    def test_respelling_a_after_closing_the_inquiry_keeps_the_stock_held(self):
        for action, how in ((a, h) for a in partition.SUPPLY for h in ("withdraw", "rejected")):
            with self.subTest(action=action, close=how):
                self.setUp()
                self.register(A, B)
                self.answer_21_days(A)
                self.save({1: action})
                self.close(how)
                self.assert_held()
                b, saved = self.rewrite_a(drug_name=f"{A}「合成屋」")
                self.assert_b_apart(b, saved)
                self.assert_held()

    def test_respelling_a_while_the_inquiry_is_open_does_not_reuse_the_choice(self):
        for action in partition.SUPPLY:
            with self.subTest(action=action):
                self.setUp()
                self.register(A, B)
                self.answer_21_days(A)
                self.save({1: action})
                b, saved = self.rewrite_a(drug_name=f"{A}「合成屋」")
                self.assert_b_apart(b, saved)
                seen = self.evidence()
                a = seen["lines"][0]
                with self.subTest("選択"):
                    self.assertEqual(self.decisions(seen).get(1, {}).get("status"), "review")
                with self.subTest("予定"):
                    self.assertEqual((a["planned_days"], a["started_on"], a["ended_on"]), (None, None, None))
                with self.subTest("依頼の案"):
                    self.assert_held()

    def test_changing_code_system_after_closing_does_not_deduct_the_same_stock_again(self):
        for how in ("withdraw", "rejected"):
            with self.subTest(close=how):
                self.setUp()
                self.register(A, B)
                a, b = self.stored()["lines"]
                self.rx = self.correct([_line(a, 1, drug_code="1111001F1020", code_system="yj"), _line(b, 1)])
                self.confirm_current()
                self.answer_21_days(A)
                self.save({1: "shorten"})
                self.close(how)
                b, saved = self.rewrite_a(drug_code=a["drug_code"], code_system=a["code_system"])
                self.assert_b_apart(b, saved)
                self.assertEqual(self.decisions(self.evidence())[1]["status"], "review")
                self.assert_held()

    def test_an_unselected_split_of_a_is_not_lost_when_the_inquiry_named_b(self):
        """照会で名指ししたのは B でも、薬剤師が実際に日数を減らしたのは A。"""
        for how in ("withdraw", "rejected"):
            with self.subTest(close=how):
                self.setUp()
                self.register(A, B)
                self.answer_21_days(B)
                target, spec, answer = self.split([{"position": 1, "days": 21}])
                self.assertIsNone(answer["error"], answer)
                body = {**target, "rp_split": spec,
                        "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
                body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
                self.ok("薬剤師", "prescription.update", body)
                self.assertEqual(self.stored()["lines"][0]["days"], 21)
                self.assert_held()
                self.rewrite_a(drug_name=f"{A}「合成屋」")
                with self.subTest("回答あり"):
                    self.assert_held()
                self.close(how)
                self.assert_held()
                self.assertEqual(self.decisions(self.evidence())[1]["reason"], "course_unselected")

    def test_reflecting_only_b_does_not_release_the_stock_of_renamed_a(self):
        self.register(A, B)
        self.answer_21_days(A)
        saved = self.save({1: "residual_first"})
        self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
            "status": "partial", "reflected_scope": B,
            "reflected_prescription_id": saved["prescription_id"], "prescription_version": saved["version"]})
        self.rewrite_a(drug_name=f"{A}「合成屋」")
        self.assert_held()
        self.assertEqual(self.decisions(self.evidence())[1]["status"], "review")

    def test_restoring_a_after_closure_does_not_release_a_second_shorter_row(self):
        self.register(A, B)
        self.answer_21_days(A)
        self.save({1: "shorten"})
        self.withdraw()
        a, b = self.stored()["lines"]
        self.correct([_line(a, 1, days=28, ended_on=END), _line(b, 2),
                      _line(a, 3, drug_name=f"{A}「合成屋」")])
        decisions = self.decisions(self.evidence())
        self.assertNotIn(1, decisions)
        self.assertNotIn(2, decisions)
        self.assertEqual(decisions[3]["status"], "review")
        self.assert_held(3)

    def test_a_split_does_not_hide_an_ordinary_correction_of_a_second_target(self):
        for how, damage, both in product(("withdraw", "rejected"), (None, "欠落", "重複"), (True, False)):
            named = f"{A}、{B}" if both else A
            with self.subTest(close=how, both=both, damage=damage):
                self.setUp()
                self.register(A, B)
                self.ok("事務", "residual.save", {"values": {
                    "patient_id": self.pid, "drug_name": B, "code_system": "mhlw_medicine",
                    "drug_code": partition.DRUGS[B][1], "quantity": 7, "unit": "錠", "reuse": True}})
                self.answer_21_days(named)
                self.saved = self.save({1: "shorten"})
                a, b = self.stored()["lines"]
                self.correct([_line(a, 1), _line(b, 2, days=21, ended_on=SHORT_END)])
                if both:
                    self.assert_held(2)
                self.close(how)
                if damage:
                    self.damage_audit(self.rx["version"], damage)
                self.assert_held()
                if both:
                    self.assert_held(2)
                else:
                    self.assertNotIn(2, self.decisions(self.evidence()))
                    self.assertEqual(self.preview(2)["requested_days"], 14)

    def test_missing_sent_version_does_not_hold_the_unrelated_third_drug(self):
        self.register_three()
        self.answer_21_days(f"{A}、{B}")
        self.saved = self.reduce_without_choice({1: 21})
        a, b, c = self.stored()["lines"]
        self.correct([_line(a, 1, drug_name=f"{A}「合成屋」"), _line(b, 2, days=21, ended_on=SHORT_END),
                      _line(c, 3, days=21, ended_on=SHORT_END)])
        self.withdraw()
        self.assertEqual(set(self.decisions(self.evidence())), {1, 2})
        self.damage_audit(self.rx["version"], "欠落")
        self.assertEqual(set(self.decisions(self.evidence())), {1, 2})

    def test_a_new_choice_of_b_after_closing_a_split_of_a_is_not_a_second_deduction(self):
        self.register(A, B)
        self.answer_21_days(f"{A}、{B}")
        self.save({1: "shorten"})
        self.withdraw()
        self.confirm_current()
        self.answer_21_days(B)
        target, spec, answer = self.split([self.choice(2, "shorten")])
        self.assertIsNone(answer["error"], answer)
        body = {**target, "rp_split": spec,
                "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        self.ok("薬剤師", "prescription.update", body)
        decisions = self.decisions(self.evidence())
        self.assertEqual((decisions[1]["status"], decisions[2]["status"]), ("review", "selected"))
        self.assertEqual(decisions[2]["inquiry_id"], self.inquiry["inquiry_id"])

    def test_missing_source_after_closure_does_not_make_a_shortened_row_eligible(self):
        for how in ("欠落", "重複"):
            for split in (True, False):
                with self.subTest(damage=how, split=split):
                    self.setUp()
                    self.register(A, B)
                    self.answer_21_days(A)
                    if split:
                        self.saved = self.save({1: "shorten"})
                        self.rewrite_a(drug_name=f"{A}「合成屋」")
                    else:
                        _, self.saved = self.rewrite_a(days=21, ended_on=SHORT_END)
                    self.withdraw()
                    self.damage_audit(self.rx["version"], how)
                    self.assert_held()
                    self.assertNotIn(2, self.decisions(self.evidence()))

    def test_closed_inquiry_without_a_sent_version_cannot_prove_the_original_days(self):
        self.shorten_by_hand((A, B))
        self.withdraw()
        # 移行前の照会には送信版が無い。旧版を現在の版で補ってはいけない。
        with self.db:
            self.db.execute("UPDATE pharmacy_inquiries SET sent_prescription_version=NULL WHERE inquiry_id=?",
                            (self.inquiry["inquiry_id"],))
        self.assert_held()
        self.assertNotIn(2, self.decisions(self.evidence()))

    def test_another_code_after_closing_the_inquiry_does_not_inherit_the_hold(self):
        """対照。別の薬コードへの差し替えには、A の選択も保留も引き継がない。"""
        for action, how in ((a, h) for a in partition.SUPPLY for h in ("withdraw", "rejected")):
            with self.subTest(action=action, close=how):
                self.setUp()
                self.register(A, B)
                self.answer_21_days(A)
                self.save({1: action})
                self.close(how)
                b, saved = self.rewrite_a(drug_name=C, drug_code="690000003")
                self.assert_b_apart(b, saved)
                self.assertNotIn(1, self.decisions(self.evidence()))
                self.assertEqual(self.preview(1)["reason"], "no_item")


for _name in SHARED:
    setattr(ResidualCourseWithdrawal, _name, getattr(partition.ResidualCoursePartition, _name))
for _name in USE_SHARED:
    setattr(ResidualCourseWithdrawal, _name, getattr(use.ResidualCourseUse, _name))
