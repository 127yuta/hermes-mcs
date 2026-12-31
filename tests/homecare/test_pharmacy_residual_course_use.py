"""#1735 C02「残薬を先に使う」を選んで保存した後の、残薬使用の日付の案。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
準備は test_pharmacy_residual_course_session と同じ。A は1日2錠、手持ち15錠(7日分と1錠)、回答21日、今回分は1/11から。
手持ちを使う 1/4〜1/10 の案は、選んだ明細が選んだときのままで、7日分を使う場合に限る。それ以外の割当内の量は入力した量を
そのまま記録し、今回分の開始日を使用開始日に流用せず、開始日と終了日の案を出さない。確定した7日分を超える量は記録しない。
活用量、日付の案、処方、選択は別の subTest で確かめる。"""
from unittest import TestCase

import pharmacy_prescriptions as prescriptions
import test_pharmacy_residual_course_session as session

DAY, END, A, ROOM = session.DAY, session.END, session.A, session.ROOM
CHOSEN = session.PERIODS["residual_first"]
FIRST_SEVEN = (DAY, "2027-01-10")
NO_DATES = (None, None)
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "register",
          "answer_21_days", "request", "answered_request", "course", "split_body", "assert_b_unchanged")


class ResidualCourseUse(TestCase):
    def choose_residual_first(self):
        """薬剤師が A の「残薬を先に使う」を選んで保存する。回答の反映は確定しない。"""
        self.register()
        self.answer_21_days()
        body = self.split_body("residual_first", self.course()["revision"])
        self.saved = self.ok("薬剤師", "prescription.update", body)["record"]
        a = self.saved["lines"][0]
        self.assertEqual((a["days"], a["started_on"], a["ended_on"]), (21, session.SUPPLY_START, END))

    def recount(self, quantity):
        """事務が同じ明細を数え直す。"""
        self.stock = self.ok("事務", "residual.save", {
            "item_key": self.stock["item_key"], "expected_version": self.stock["version"],
            "values": {"quantity": quantity}})["record"]

    def use_body(self, item, amount):
        return {"item_key": item["item_key"], "expected_version": item["version"],
                "prescription": self.saved["prescription_id"], "prescription_version": self.saved["version"],
                "line_no": 1, **amount}

    def use_and_check(self, amount, used, days, dates):
        """薬剤師が試算して記録する。試算、応答、DB の行、一覧の読取りが同じ量と日付を持つ。"""
        body = self.use_body(self.stock, amount)
        for op in ("residual.preview", "residual.use"):
            self.refused("事務", op, body, "pharmacist_required")
            self.screens["薬剤師"].server.allowed = {ROOM + 1}
            self.refused("薬剤師", op, body, "project_not_allowed")
            self.screens["薬剤師"].server.allowed = {ROOM}
        plan = self.reading("薬剤師", "residual.preview", body)["plan"]
        recorded, = self.ok("薬剤師", "residual.use", body)["record"]["uses"]
        row, = [dict(found) for found in self.db.execute("SELECT * FROM pharmacy_residual_uses")]
        items = self.reading("薬剤師", f"residuals?patient={self.pid}&actor={self.pharmacist}")["items"]
        listed, = [use for item in items for use in item["uses"]]
        sources = (("試算", plan), ("応答", recorded), ("DB", row), ("一覧", listed))
        with self.subTest("活用量"):
            for name, found in sources:
                self.assertEqual((found["used_quantity"], found["suggested_days"]), (used, days), name)
            self.assertEqual((row["item_key"], row["prescription_version"]),
                             (self.stock["item_key"], self.saved["version"]))
        with self.subTest("日付の案"):
            for name, found in sources:
                self.assertEqual((found["started_on"], found["suggested_end"]), dates, name)
        with self.subTest("処方"):
            self.assertEqual((self.stored()["version"], self.stored()["lines"]),
                             (self.saved["version"], self.saved["lines"]))

    def assert_choice_kept(self):
        """残薬を使っても、手持ちが後で変わっても、薬剤師が選んだ内容は残る。B は変わらない。"""
        seen = self.evidence()
        with self.subTest("選択"):
            decision = self.decisions(seen).get(1, {})
            self.assertEqual({key: decision.get(key) for key in ("status", "action", "course", "supply")},
                             {"status": "selected", "action": "residual_first", **CHOSEN})
        with self.subTest("B"):
            self.assert_b_unchanged(self.saved, seen)

    def test_seven_days_entered_as_tablets_from_the_chosen_count_start_on_january_4(self):
        self.choose_residual_first()
        self.use_and_check({"used_quantity": 14}, 14, 7, FIRST_SEVEN)
        self.assert_choice_kept()

    def test_another_amount_from_the_chosen_count_proposes_no_dates(self):
        for amount, used, days in (({"days": 6}, 12, 6), ({"used_quantity": 12}, 12, 6)):
            with self.subTest(amount=amount):
                self.setUp()
                self.choose_residual_first()
                self.use_and_check(amount, used, days, NO_DATES)
                self.assert_choice_kept()

    def test_amount_beyond_the_chosen_allocation_is_refused_with_the_comparison(self):
        for amount, field in (({"used_quantity": 15}, "used_quantity"), ({"days": 8}, "days")):
            with self.subTest(amount=amount):
                self.setUp()
                self.choose_residual_first()
                body = self.use_body(self.stock, amount)
                before = self.ledger()
                code, data = self.screens["薬剤師"].call("residual.preview", body)
                self.assertEqual(code, 409, data)
                self.assertEqual(data["error"], "residual_amount_exceeds")
                self.assertEqual(data["fields"], [field])
                self.assertEqual(data["comparison"], {"limit_days": 7, "limit_quantity": 14.0,
                                                       "unit": "錠", "basis": "residual_allocation"})
                self.assertEqual(self.ledger(), before)

    def test_a_recount_after_the_choice_proposes_no_dates(self):
        # 16錠は7日分を使えるが、薬剤師が選んだときの15錠の記録ではない。
        for count, days in ((13, 6), (16, 7)):
            with self.subTest(count=count):
                self.setUp()
                self.choose_residual_first()
                self.recount(count)
                self.use_and_check({"days": days}, days * 2, days, NO_DATES)
                self.assert_choice_kept()

    def test_another_record_of_the_same_product_proposes_no_dates(self):
        self.choose_residual_first()
        chosen = self.stock
        self.stock = self.ok("事務", "residual.save", {"values": {
            "patient_id": self.pid, "drug_name": A, "code_system": "mhlw_medicine", "drug_code": "690000001",
            "quantity": 15, "unit": "錠", "reuse": True}})["record"]
        self.assertNotEqual(self.stock["item_key"], chosen["item_key"])
        # 後から数えた明細があると、選んだ元の明細は使えない。
        self.refused("薬剤師", "residual.preview", self.use_body(chosen, {"days": 7}), "residual_recounted")
        self.use_and_check({"days": 7}, 14, 7, NO_DATES)
        self.assert_choice_kept()

    def test_an_answer_rewritten_before_the_use_proposes_no_dates(self):
        self.choose_residual_first()
        self.ok("薬剤師", "inquiry.answer", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
            "answered_at": DAY + "T11:00", "answer": "合成薬Aは14日分へ変更", "answer_source": "合成医に再確認",
            "reason": "合成の聞き直し"})
        self.use_and_check({"days": 7}, 14, 7, NO_DATES)
        seen = self.evidence()
        with self.subTest("選択"):
            self.assertEqual(self.decisions(seen).get(1, {}).get("status"), "review")
        with self.subTest("B"):
            self.assert_b_unchanged(self.saved, seen)

    def damage_audit(self, version, how):
        """製品の経路では監査記録を欠落も重複もさせられないので、一時DBで1版分の記録だけを直接壊す。"""
        rowid, = [found[0] for found in self.db.execute(
            "SELECT rowid FROM audit_events WHERE kind LIKE 'pharmacy.prescription.%' AND entity_id=? "
            "AND json_extract(after_json,'$.version')=?", (self.saved["prescription_id"], version))]
        with self.db:
            if how == "欠落":
                self.db.execute("DROP TRIGGER audit_events_append_only_delete")
                self.db.execute("DELETE FROM audit_events WHERE rowid=?", (rowid,))
                return
            columns = ",".join(column["name"] for column in self.db.execute("PRAGMA table_info(audit_events)")
                               if not column["pk"])
            self.db.execute(f"INSERT INTO audit_events({columns}) SELECT {columns} FROM audit_events WHERE rowid=?",
                            (rowid,))

    def assert_a_under_review(self):
        """根拠を読めない A は予定を出さず要確認。選択のない B には広げない。"""
        seen = self.evidence()
        decisions, a = self.decisions(seen), seen["lines"][0]
        with self.subTest("選択"):
            self.assertEqual(decisions.get(1, {}).get("status"), "review")
        with self.subTest("予定"):
            self.assertEqual((a["planned_days"], a["started_on"], a["ended_on"]), (None, None, None))
        with self.subTest("B"):
            self.assertEqual(set(decisions) - {1}, set())
            self.assert_b_unchanged(self.saved, seen)

    def test_a_missing_or_doubled_audit_of_the_choice_proposes_no_dates(self):
        for edition, how in ((edition, how) for edition in ("照会の送信版", "回答からの訂正版")
                             for how in ("欠落", "重複")):
            with self.subTest(edition=edition, how=how):
                self.setUp()
                self.choose_residual_first()
                self.assertEqual(self.decisions(self.evidence())[1]["status"], "selected")
                sent = edition == "照会の送信版"
                self.damage_audit(self.rx["version"] if sent else self.saved["version"], how)
                self.assert_a_under_review()
                # 量と日数は入力どおり。今回分の 1/11 を使用開始日にしない。処方の行も変えない。
                self.use_and_check({"used_quantity": 14}, 14, 7, NO_DATES)
                self.assert_a_under_review()


    def test_linked_separate_reflection_cannot_use_the_same_stock_back_on_the_original(self):
        self.register()
        self.answer_21_days()
        reflected = prescriptions.create(self.db, {
            "patient_id": self.pid, "prescription_kind": "regular", "institution": "合成反映先", "issued_on": DAY,
            "lines": [session.line(A, 1, amount="2", usage=session.USAGE, days=21, started_on=DAY,
                                   ended_on="2027-01-24", drug_code="690000001")],
            "prep_groups": [], "mixes": []}, actor=self.pharmacist)
        resolved = self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "reflected",
            "reflected_prescription_id": reflected["prescription_id"], "prescription_version": reflected["version"]})["record"]

        def body(target, item, amount):
            return {"item_key": item["item_key"], "expected_version": item["version"],
                    "prescription": target["prescription_id"], "prescription_version": target["version"],
                    "line_no": 1, **amount}

        used = self.ok("薬剤師", "residual.use", body(reflected, self.stock, {"used_quantity": 14}))["record"]
        self.assertEqual(used["remaining"], 1)
        before = self.ledger()
        for op in ("residual.preview", "residual.use"):
            with self.subTest(op=op):
                code, data = self.screens["薬剤師"].call(op, body(self.rx, used, {"used_quantity": 1}))
                self.assertEqual(code, 409, data)
                self.assertEqual(data["error"], "residual_duplicate")
                self.assertEqual(data["comparison"]["inquiry_ids"], [resolved["inquiry_id"]])
                existing = data["comparison"]["existing_uses"][0]
                self.assertEqual((existing["use_id"], existing["item_key"], existing["prescription_version"]),
                                 (used["uses"][0]["use_id"], used["item_key"], reflected["version"]))
        self.assertEqual(self.ledger(), before)
        recovered = self.ok("薬剤師", "residual.cancel-use", {
            "item_key": used["item_key"], "expected_version": used["version"],
            "prescription": reflected["prescription_id"], "reason": "合成の取消"})["record"]
        self.assertEqual(recovered["remaining"], 15)


for _name in SHARED:
    setattr(ResidualCourseUse, _name, getattr(session.ResidualCourseSession, _name))
