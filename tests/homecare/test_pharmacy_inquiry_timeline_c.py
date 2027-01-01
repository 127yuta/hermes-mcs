"""C01・C02・C06 の正解表を、照会、剤の分離、使用の取消と回収の現行 API と照合する。すべて合成。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import homecare_api
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
import rx_timeline_cases as catalog
from rx_testkit import line

CODES = {"A": "690000001", "B": "690000002", "Z": "690000791"}
DAY, END, SHORT_END = "2027-01-04", "2027-01-31", "2027-01-24"
RP = {"A": 1, "B": 1, "Z": 2}  # A と B は同じ剤、Z は別の剤。正解表の12剤の紙の Rp 番号は使わない。


class InquiryTimelineC(TestCase):
    def fresh(self, case_id, **fields):
        temp = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(temp) / "synthetic.db")))
        self.actor, self.pid = kit.staff_and_patient(self.db)
        self.case = catalog.replay(case_id)
        entry = self.case["entry"]
        started = entry.get("started_on", entry["issued_on"])
        lines = [line(item["name"], RP[key], amount=item["daily"], unit=item["unit"], drug_code=CODES[key],
                      days=item["days"], started_on=started, **fields) for key, item in self.case["lines"].items()]
        values = {"patient_id": self.pid, "prescription_kind": "regular", "lines": lines,
                  **{key: entry[key] for key in ("institution", "department", "issued_on")}}
        self.rx = prescriptions.create(self.db, values, actor=self.actor,
                                       expected_digest=prescriptions.draft(self.db, values)["digest"])

    def auth(self):
        return {"registry": kit.REGISTRY, "allowed": None,
                "actor_context": {"staff_id": self.actor, "auth_method": "session", "resident": True}}

    def write(self, op, **body):
        if op != "prescription.preview":
            body.setdefault("actor", self.actor)
        return homecare_api.write(self.db, "pharmacy/" + op, body, **self.auth())

    def read(self, route, **query):
        return homecare_api.read(self.db, "pharmacy/" + route, {"patient": str(self.pid), **query}, **self.auth())

    def reconciliation(self):
        """残薬の根拠の読取りが返す、照会を反映した処方と薬ごとの案。薬キーで引けるようにして返す。"""
        seen = self.read("residuals", part="evidence", prescription=str(self.rx["prescription_id"]))
        basis = seen["reconciliation"]["basis"]["effective_after_inquiry"]
        keys = {item["name"]: key for key, item in self.case["lines"].items()}
        effective = {keys[row["drug_name"]]: row for row in basis["lines"]}
        by_position = {row["position"]: keys[row["drug_name"]] for row in basis["lines"]}
        lines = {by_position[row["position"]]: row for row in seen["reconciliation"]["lines"]}
        return seen, basis, effective, lines

    def step(self, op, row, **body):
        return self.write("inquiry." + op, id=row["inquiry_id"], expected_version=row["version"], **body)["record"]

    def inquiry(self, content):
        return self.write("inquiry.save", values={
            "patient_id": self.pid, "prescription_id": self.rx["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": self.case["lines"]["A"]["name"], "content": content,
            "rationale": "合成の残薬", "to_whom": "合成医", "channel": "phone"})["record"]

    def by_drug(self, record):
        keys = {item["name"]: key for key, item in self.case["lines"].items()}
        return {keys[row["drug_name"]]: row for row in record["lines"]}

    def test_c01_a_pending_request_leaves_28_days(self):
        # 希望する減数日数の欄はないので、照会の本文に書く。未回答の結果確定と剤の分離の拒否は
        # test_pharmacy_inquiries.py と test_pharmacy_rp_split_review.py が確かめている。
        self.fresh("C01")
        request = self.case["events"][0]["detail"]
        row = self.inquiry(f"合成の希望: {request['reduce_days']}日分を減らす")
        for state in ("draft", "sent"):
            if state == "sent":
                row = self.step("send", row, sent_at=self.case["events"][0]["recorded"])
            with self.subTest(state):
                _, basis, effective, lines = self.reconciliation()
                self.assertEqual(basis["applied_inquiry_ids"], [])
                for key in self.case["lines"]:
                    self.assertEqual((effective[key]["days"], lines[key]["planned_days"]),
                                     (self.case["entry"]["days"], self.case["entry"]["days"]))
                self.assertEqual(prescriptions.prescription(self.db, self.rx["prescription_id"]), self.rx)
        listed = self.read("inquiries")
        self.assertEqual((listed["unanswered_count"], listed["items"][0]["status"]), (1, "sent"))

    def test_c02_the_chosen_shortening_ends_only_a_on_january_24(self):
        self.split_c02("shorten")

    def test_c02_without_a_choice_only_the_planned_period_waits_for_review(self):
        self.split_c02(None)

    def split_c02(self, action):
        # 回答が変わった後の保存拒否と監査の対応は test_pharmacy_rp_split_review.py が確かめている。
        # 期間を選べるように、正解表どおり朝1回の定期とし、元の終了日も明記する。
        self.fresh("C02", usage="1日1回朝食後", ended_on=END)
        answered, facts = self.case["events"][0], self.case["expected"]["facts"]
        days = answered["detail"]["days"]
        row = self.step("send", self.inquiry("合成の残薬調整"), sent_at=answered["recorded"])
        row = self.step("answer", row, answered_at=answered["recorded"], answer=f"合成薬Aのみ{days}日分へ変更",
                        answer_source="合成医に電話確認")
        base = {"id": self.rx["prescription_id"], "expected_version": self.rx["version"]}
        position = next(n for n, item in enumerate(self.rx["lines"], 1)
                        if item["drug_name"] == self.case["lines"]["A"]["name"])
        spec = {"inquiry_id": row["inquiry_id"], "expected_version": row["version"],
                "days_by_line": [{"position": position, "days": days}]}
        if action:
            shown = self.write("prescription.preview", **base, residual_course_preview={
                "position": position, "inquiry_id": row["inquiry_id"], "expected_version": row["version"],
                "days": days})["residual_course"]
            short = {"started_on": DAY, "ended_on": SHORT_END, "days": days}
            self.assertEqual(shown["periods"], {action: {"course": short, "supply": short}})
            spec["days_by_line"][0].update(course_action=action, course_revision=shown["revision"])
        plan = self.write("prescription.preview", **base, rp_split_preview=spec)["rp_split"]["plan"]
        # 分離案の対応。指定は A だけで、Z は剤番号が 2 から 3 に詰め直される。
        self.assertEqual({key: next((link["original_rp"], link["old_rp"], link["rp_no"]) for link in plan["trace"]
                                    if self.rx["lines"][link["old_line"] - 1]["drug_name"] == item["name"])
                          for key, item in self.case["lines"].items()},
                         {"A": (1, 1, 1), "B": (1, 1, 2), "Z": (2, 2, 3)})
        body = {**base, "values": {key: plan[key] for key in ("lines", "prep_groups", "mixes")}, "rp_split": spec}
        body["expected_digest"] = self.write("prescription.preview", **body)["digest"]
        saved = self.write("prescription.update", **body)["record"]

        before, after = self.by_drug(self.rx), self.by_drug(saved)
        self.assertEqual({key: after[key]["days"] for key in facts["days"]}, facts["days"])
        self.assertNotEqual(after["A"]["rp_no"], after["B"]["rp_no"])
        # 日数と剤番号のほかは、どの薬も保つ。短くした A の終了日は、選べば1/24、選ばなければ空になる。
        ends = {"A": SHORT_END if action else None, "B": END, "Z": END}
        for key in before:
            self.assertEqual(after[key], dict(before[key], days=after[key]["days"], rp_no=after[key]["rp_no"],
                                              ended_on=ends[key]), key)
        self.assertEqual((before["Z"]["rp_no"], after["Z"]["rp_no"], after["Z"]["days"]), (2, 3, 28))

        self.step("resolve", row, status="partial", reflected_prescription_id=saved["prescription_id"],
                  prescription_version=saved["version"], reflected_scope="合成薬Aのみ")
        seen, basis, effective, lines = self.reconciliation()
        self.assertEqual((basis["applied_inquiry_ids"], basis["conflicts"]), ([row["inquiry_id"]], []))
        self.assertEqual({key: effective[key]["applied_inquiry_id"] for key in effective},
                         {"A": row["inquiry_id"], "B": None, "Z": None})
        # Z は回答反映の対象外で、分離にも含まれない。分離後の版を読むので、元の剤番号は詰め直した 3 になる
        # （test_pharmacy_residual_adjustments.py の剤分割の契約）。分離前の 2 は上の分離案の対応にだけ出る。
        z = effective["Z"]
        self.assertEqual((z["rp_no"], z["original_rp_no"], z["split_from_original_rp"], z["days"], z["original_days"],
                          z["ended_on"], z["conflict"]), (3, 3, None, 28, 28, "2027-01-31", False))
        for key in ("B", "Z"):
            self.assertEqual((lines[key]["planned_days"], lines[key]["started_on"], lines[key]["ended_on"]),
                             (28, DAY, END), key)
        self.assertEqual({item["rp_no"]: item["split_original_rp"]
                          for item in seen["reconciliation"]["basis"]["dispensing_plan"]},
                         {after["A"]["rp_no"]: True, after["B"]["rp_no"]: True, after["Z"]["rp_no"]: False})
        for key in ("A", "B"):
            self.assertEqual((effective[key]["original_rp_no"], effective[key]["split_from_original_rp"]),
                             (facts["original_rp"], facts["original_rp"]))
        # 正解表の「Aは1/24まで、Bは1/31まで」。処方とeffectiveの日数・日付は、期間の選択によらない。
        self.assertEqual({key: (effective[key]["days"], effective[key]["ended_on"]) for key in ("A", "B")},
                         {"A": (21, SHORT_END), "B": (28, END)})
        self.assertEqual(prescriptions.prescription(self.db, self.rx["prescription_id"]), saved)
        # 服用予定は、薬剤師が期間の短縮を選んだ場合だけ1/24まで。選んでいなければ予定だけを要確認にする。
        a = lines["A"]
        self.assertEqual((a["planned_days"], a["started_on"], a["ended_on"]),
                         (21, DAY, SHORT_END) if action else (None, None, None))
        if not action:
            self.assertEqual(a.get("course_decision", {}).get("status"), "review")

    def test_c06_a_collected_quantity_is_not_restored(self):
        # 使用中の回収の拒否は test_pharmacy_residual_evidence.py の
        # test_use_cancellation_and_recount_do_not_sum_balances が確かめている。
        self.fresh("C06", usage="1日1回")  # 用法で連日と確かめられる場合だけ日数に換算する。
        stock, = self.case["stock"]
        used = self.case["previous"]["used"]["quantity"]
        row = self.write("residual.save", values={
            "patient_id": self.pid, "drug_name": self.case["lines"]["A"]["name"], "quantity": stock["amount"],
            "unit": stock["unit"], "reuse": True, "code_system": "mhlw_medicine",
            "drug_code": CODES["A"]})["record"]

        def use(op, record, **body):
            return self.write("residual." + op, item_key=record["item_key"], expected_version=record["version"],
                              prescription=self.rx["prescription_id"], **body)

        def check(remaining, reasons, active_days):
            seen, _, _, lines = self.reconciliation()
            count, = seen["counts"]
            self.assertEqual((count["remaining"], count["reasons"]), (remaining, reasons))
            self.assertEqual((lines["A"]["active_days"], lines["Z"]["active_days"]), (active_days, None))
            return seen["revision"]

        amount = {"prescription_version": 1, "line_no": 1, "used_quantity": used}
        row = use("use", row, **amount)["record"]
        in_use = check(stock["amount"] - used, ["in_use"], used)  # A は1日1錠
        row = use("cancel-use", row, reason="合成の取消")["record"]
        cancelled = check(stock["amount"], [], None)
        collected = self.case["events"][1]
        row = self.write("residual.take-back", item_key=row["item_key"], expected_version=row["version"], values={
            "taken_at": collected["effective"], "taken_by": self.actor,
            "taken_quantity": collected["detail"]["quantity"], "disposition": "kept_at_office",
            "disposition_to": "合成薬局"})["record"]
        taken = check(0, ["taken_back"], None)
        self.assertEqual(len({in_use, cancelled, taken}), 3)
        self.assertEqual(self.read("residuals", part="previsit")["items"], [])

        before = self.db.total_changes
        for op, body in (("preview", amount), ("use", amount), ("cancel-use", {"reason": "合成の再取消"})):
            with self.subTest(op), self.assertRaisesRegex(ValueError, "bad_transition"):
                use(op, row, **body)
        with self.assertRaisesRegex(ValueError, "bad_transition"):
            self.write("residual.save", item_key=row["item_key"], expected_version=row["version"],
                       values={"quantity": stock["amount"]})
        self.assertEqual(self.db.total_changes, before)
        kept, = self.read("residuals")["items"]
        self.assertEqual((kept["taken_quantity"], kept["remaining"], kept["taken_at"]),
                         (used, 0, collected["effective"]))
