"""#1735 C02 選んで保存した期間を、後の残薬使用・照会の変化・期間確認・メモ訂正の後に読み直す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
準備は test_pharmacy_residual_course_session と同じ。1/4開始28日の A・B・Z で、A は手持ち15錠、回答21日。"""
from unittest import TestCase

import test_pharmacy_residual_course_session as session

DAY, END, A = session.DAY, session.END, session.A
PERIODS = session.PERIODS
DAILY = dict(usage="１日１回朝食後　服用", code="1011000400000000", per_day=1, timings=["morning"])
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "register",
          "answer_21_days", "request", "answered_request", "course", "split_body", "assert_b_unchanged")


def _period(row, days="days"):
    return row[days], row["started_on"], row["ended_on"]


def _dates(period):
    return period["days"], period["started_on"], period["ended_on"]


class ResidualCourseHistory(TestCase):
    def save_choice(self, action):
        """薬剤師が A の扱いを選び、剤を分けて保存する。回答の反映はまだ確定しない。"""
        self.register()
        self.answer_21_days()
        body = self.split_body(action, self.course()["revision"])
        return self.ok("薬剤師", "prescription.update", body)["record"]

    def assert_selected(self, seen, saved, action):
        """服用全体は照合の予定と選択に、今回の分は保存した行と選択に出る。B は変わらない。"""
        course, supply = PERIODS[action]["course"], PERIODS[action]["supply"]
        decision = self.decisions(seen)[1]
        self.assertEqual((decision["status"], decision["action"], decision["course"], decision["supply"]),
                         ("selected", action, course, supply))
        self.assertEqual(_period(seen["lines"][0], "planned_days"), _dates(course))
        self.assertEqual(_period(self.stored()["lines"][0]), _dates(supply))
        self.assert_b_unchanged(saved, seen)

    def test_using_the_seven_days_on_hand_proposes_january_4_to_10_and_keeps_the_choice(self):
        saved = self.save_choice("residual_first")
        use = {"item_key": self.stock["item_key"], "expected_version": self.stock["version"],
               "prescription": saved["prescription_id"], "prescription_version": saved["version"],
               "days": 7, "line_no": 1}
        self.refused("事務", "residual.use", use, "pharmacist_required")
        plan = self.reading("薬剤師", "residual.preview", use)["plan"]
        used = self.ok("薬剤師", "residual.use", use)["record"]
        recorded, = used["uses"]
        seen = self.evidence()
        # 使用の日付は残薬の一覧が返す。照合の uses には件数と日数だけがある。
        item, = self.reading("薬剤師", f"residuals?patient={self.pid}&actor={self.pharmacist}")["items"]
        listed, = item["uses"]
        self.assertEqual([(row["used_quantity"], row["suggested_days"]) for row in seen["uses"]], [(14, 7)])
        # 手持ちは今回の分より前の 1/4〜1/10 に使う。
        for name, row in (("試算", plan), ("保存", recorded), ("読取り", listed)):
            with self.subTest(name):
                self.assertEqual((row["used_quantity"], row["suggested_days"], row["started_on"],
                                  row["suggested_end"]), (14, 7, DAY, "2027-01-10"))
        self.assert_selected(seen, saved, "residual_first")

    # ---- 選んだ根拠の回答が変わる ----
    def withdraw(self, saved):
        self.ok("薬剤師", "inquiry.withdraw", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "reason": "合成の取消"})

    def reflect_elsewhere(self, saved):
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成病院",
                  "department": "合成内科", "issued_on": DAY, "prep_groups": [], "mixes": [],
                  "lines": [session.line(A, 1, amount="2", usage=session.USAGE, days=21, started_on=DAY, ended_on=session.SHORT_END,
                                         drug_code="690000001")]}
        digest = self.reading("薬剤師", "prescription.preview", {"values": values})["digest"]
        other = self.ok("薬剤師", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(session.time.time() * 1000)}-{session.uuid.uuid4().hex}"})["record"]
        self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "reflected",
            "reflected_prescription_id": other["prescription_id"], "prescription_version": other["version"]})

    def rewrite_answer(self, saved):
        self.ok("薬剤師", "inquiry.answer", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
            "answered_at": DAY + "T11:00", "answer": "合成薬Aは14日分へ変更", "answer_source": "合成医に再確認",
            "reason": "合成の聞き直し"})

    def test_withdrawing_an_answer_does_not_subtract_the_same_tablets_again(self):
        for action in PERIODS:
            with self.subTest(action=action):
                self.setUp()
                saved = self.save_choice(action)
                self.withdraw(saved)
                for position in (1, 2):
                    shown = self.course({**self.request(position=position), "expected_version": saved["version"]})
                    self.assertEqual((shown["status"], shown["requested_days"]), ("review", None))
                    if position == 1:
                        self.assertEqual(shown["reason"], "days_adjusted")
                    else:
                        self.assertNotEqual(shown["reason"], "days_adjusted")

    def test_a_changed_answer_asks_to_review_only_a(self):
        for change in (self.withdraw, self.reflect_elsewhere, self.rewrite_answer):
            for action in PERIODS:
                with self.subTest(change=change.__name__, action=action):
                    self.setUp()
                    saved = self.save_choice(action)
                    before = self.decisions(self.evidence())
                    change(saved)
                    seen = self.evidence()
                    self.assertEqual(before.get(1, {}).get("status"), "selected")
                    self.assertEqual(set(self.decisions(seen)), {1})
                    self.assertEqual(self.decisions(seen)[1]["status"], "review")
                    self.assertEqual(_period(seen["lines"][0], "planned_days"), (None, None, None))
                    # 処方の行は書き換えない。
                    self.assertEqual(self.stored()["lines"], saved["lines"])
                    self.assert_b_unchanged(saved, seen)

    def next_dates(self, previous):
        """手入力で「前回の続き」を指定した場合と前回Do。次回の日数は14日のまま。"""
        drugs = [session.line(name, rp, amount=amount, days=14, drug_code=code, **DAILY)
                 for name, rp, amount, code in ((A, 1, "2", "690000001"), ("合成薬B", 2, "1", "690000002"),
                                                ("合成薬Z", 3, "1", "690000791"))]
        values = dict(patient_id=self.pid, prescription_kind="regular", institution="合成診療所",
                      department="合成内科", issued_on="2027-01-20", lines=drugs, prep_groups=[], mixes=[])
        key = previous["prescription_id"]
        source, = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?", (key,)).fetchone()
        copied = dict(values=dict(values, copied_from=key), expected_source_version=previous["version"],
                      expected_previous_key=f"source:{source}")
        manual = dict(values=values, read_carryover={"entry_route": "manual", "protected": {}, "preview": True,
                      "previous": {"prescription_id": key, "version": previous["version"]}})
        for body in (copied, manual):
            shown = self.reading("事務", "prescription.preview", dict(body, regular_starts=True))
            plan = shown["regular_starts"]
            self.assertEqual(len(plan["lines"]), 3, plan)
            targets = (plan.get("carryover") or {}).get("targets", ())
            self.assertTrue(targets, [(row["position"], row["decision"], row["reasons"]) for row in plan["lines"]])
            yield {t["target"]["number"]: (t["on"], t["through"]) for t in targets}

    def test_next_course_uses_the_choice_for_a_only_even_after_the_dates_are_confirmed(self):
        for action, expected in [(None, None), ("shorten", ("2027-01-25", "2027-02-07")),
                                 ("residual_first", None)]:  # 根拠の手持ちを取り消したAは保留する
            with self.subTest(action=action):
                self.setUp()
                self.register(stock=14, **DAILY)
                self.answer_21_days()
                body = self.split_body(action, self.course()["revision"] if action else None)
                saved = self.ok("薬剤師", "prescription.update", body)["record"]
                self.ok("薬剤師", "inquiry.resolve", {
                    "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "reflected",
                    "reflected_prescription_id": saved["prescription_id"], "prescription_version": saved["version"],
                    "reflected_scope": A})
                confirmed = self.ok("薬剤師", "prescription.confirm-periods", {
                    "id": saved["prescription_id"], "expected_version": saved["version"]})["record"]
                # 現物の残りによる保留と、期間の選択による保留を分けて調べる。
                self.ok("薬剤師", "residual.remove", {
                    "item_key": self.stock["item_key"], "expected_version": self.stock["version"], "reason": "合成取消"})
                other = {n: ("2027-02-01", "2027-02-14") for n in (2, 3)}
                wanted = {1: expected, **other} if expected else other
                # 期間を選ばない場合と、残薬を先に使う根拠がなくなった場合はAの日付を出さない。
                self.assertEqual(list(self.next_dates(confirmed)), [wanted, wanted])

    def test_confirming_periods_and_correcting_only_the_note_keep_the_chosen_dates(self):
        for action in PERIODS:
            with self.subTest(action=action):
                self.setUp()
                saved = self.save_choice(action)
                confirmed = self.ok("薬剤師", "prescription.confirm-periods",
                                    {"id": saved["prescription_id"], "expected_version": saved["version"]})["record"]
                self.assertIsNotNone(confirmed["period_confirmed_at"])
                self.assert_selected(self.evidence(), saved, action)

                body = {"id": saved["prescription_id"], "expected_version": confirmed["version"],
                        "values": {"note": "合成メモ"}}
                body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
                noted = self.ok("薬剤師", "prescription.update", body)["record"]
                self.assertEqual((noted["note"], noted["version"]), ("合成メモ", confirmed["version"] + 1))
                self.assertEqual(noted["lines"], saved["lines"])
                self.assert_selected(self.evidence(), saved, action)


for _name in SHARED:
    setattr(ResidualCourseHistory, _name, getattr(session.ResidualCourseSession, _name))
