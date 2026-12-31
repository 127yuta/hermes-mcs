"""#1762 #1865 #1795 手元の残薬を数量・日数で使った処方を、電子お薬手帳QRから次回の前回Doまで通す。

照会による訂正の有無を分けて確かめる。登録、QRの読取りと関連付け、残薬の使用は公開APIだけを使う。すべて合成。
Aは1日2錠28日分(56錠)、対照のBは1日1錠28日分。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
import homecare_settings
from homecare_store import transaction
import homecare_testkit as kit
import pharmacy_read_session as session
from techo_testkit import encode, example, oral_rp
from test_pharmacy_medication_changes import _drug, _world

FIRST, LAST = "2027-01-04", "2027-01-31"
NEXT = ("2027-02-01", "2027-02-28")
TWICE = {"code": "1012040400000000", "usage": "１日２回朝夕食後　服用"}
ONCE = {"code": "1011000400000000", "usage": "１日１回朝食後　服用"}
PRODUCTS = {"690000001": "合成薬A", "690000002": "合成薬B"}
BOTH = {1: NEXT, 2: NEXT}
B_ONLY = {2: NEXT}


class CountedSupplyTransfer(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        # 手帳の薬を特定できる合成マスター。特定できない薬は内訳の照合に使われない。
        self.enterContext(patch("pharmacy_rx_products._lookup", lambda codes: {
            code: {"name": PRODUCTS[code], "unit": "錠", "form_code": "1", "generic_name": "", "generic": False}
            for code in codes if code in PRODUCTS}))
        store = session.Store()
        self.enterContext(patch.object(session, "STORE", store))
        self.enterContext(patch.object(session, "_candidate_lookup", lambda codes, names: {}))
        self.addCleanup(store.discard_staff, self.w.actor)
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.w.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0},
            ], reason="合成試験", admin=True, resident=True)

    def drugs(self, **period):
        return [_drug("A", 1, amount="2", slots=("morning", "evening"), **TWICE, **period),
                _drug("B", 2, **ONCE, **period)]

    def previous(self, a_days):
        """確定した前回処方に、自局の電子お薬手帳QRの調剤日数を行ごとに対応させる。"""
        # 手帳の氏名と生年月日が一致する患者。
        self.w.pid = kit.patient(self.db, self.w.actor, birth_date="1955-01-01")["patient_id"]
        rx = self.w.create(FIRST, self.drugs(started_on=FIRST, ended_on=LAST))
        rx = self.w.write("prescription.confirm-periods",
                          {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]
        if a_days is not None:
            self.link_record(rx, a_days)
        return rx

    def link_record(self, rx, a_days):
        book = example(date="R090104")[:7]
        for number, amount, days, usage in ((1, "2", a_days, TWICE["usage"]), (2, "1", 28, ONCE["usage"])):
            book += oral_rp(number, name="合成薬" + "AB"[number - 1], code=f"6900000{number:02}",
                            amount=amount, days=days, usage=usage)
        scanned = self.w.write("prescription.scan", {"patient_id": self.w.pid, "symbols": [(encode(book), None)]})
        draft, = scanned["drafts"]
        version, = self.db.execute("SELECT version FROM patients WHERE patient_id=?", (self.w.pid,)).fetchone()
        request = {"patient_id": self.w.pid, "expected_patient_version": version, "action": "link",
                   "read_id": draft["read_id"], "prescription_id": rx["prescription_id"],
                   "prescription_version": rx["version"],
                   "pairs": [{"source_position": n, "prescription_position": n} for n in (1, 2)]}
        preview = self.w.write("prescription.reconcile-preview", request)
        linked = self.w.write("prescription.reconcile", {
            **request, "request_key": f"{int(time.time() * 1000)}-synthetic-link-{self.w.pid:04}",
            "expected_digest": preview["digest"]})["record"]
        self.assertEqual(linked["state"], "linked")
        self.w.write("prescription.scan-discard", {"scan_id": scanned["scan_id"]})

    def prior_course(self, *, linked=True):
        """薬剤師が A の手持ちを先に使うと選び、回答を反映して期間を確定する。"""
        old = self.previous(None)
        item = self.count("A", 14)
        key = old["prescription_id"]
        row = self.w.write("inquiry.save", {"values": {
            "patient_id": self.w.pid, "prescription_id": key, "kind": "inquiry", "category": "residual",
            "target_drug": "合成薬A", "content": "合成の照会", "rationale": "合成の残薬",
            **({"residual_item_key": item["item_key"]} if linked else {}),
            "to_whom": "合成医", "channel": "phone"}})["record"]
        sent = self.w.write("inquiry.send", {
            "id": row["inquiry_id"], "expected_version": row["version"], "sent_at": FIRST + "T09:00",
            "prescription_version": old["version"]})["record"]
        answered = self.w.write("inquiry.answer", {
            "id": sent["inquiry_id"], "expected_version": sent["version"], "answered_at": FIRST + "T10:00",
            "answer": "合成薬Aのみ21日", "answer_source": "合成医"})["record"]
        target = {"id": key, "expected_version": old["version"]}
        basis = {"inquiry_id": answered["inquiry_id"], "expected_version": answered["version"]}
        offer = self.w.write("prescription.preview", {
            **target, "residual_course_preview": dict(basis, position=1, days=21)})["residual_course"]
        self.assertEqual((offer["requested_days"], offer["item_key"]), (21, item["item_key"]))
        req = dict(basis, days_by_line=[{"position": 1, "days": 21, "course_action": "residual_first",
                                         "course_revision": offer["revision"]}])
        split = self.w.write("prescription.preview", {**target, "rp_split_preview": req})["rp_split"]
        self.assertIsNone(split["error"], split)
        values = {name: split["plan"][name] for name in ("lines", "prep_groups", "mixes")}
        saved = self.w.write("prescription.update", self.w.request(values, editing=old, rp_split=req))["record"]
        self.w.write("inquiry.resolve", {
            "id": answered["inquiry_id"], "expected_version": answered["version"], "status": "reflected",
            "reflected_prescription_id": key, "prescription_version": saved["version"], "reflected_scope": "合成薬A"})
        return self.w.write("prescription.confirm-periods", {
            "id": key, "expected_version": saved["version"]})["record"], item

    def test_reconciled_selected_course_uses_the_full_end_only_with_exact_count_and_dispensing(self):
        rx, item = self.prior_course()
        self.assertEqual(self.next_starts(rx), B_ONLY)
        used = self.use(rx, item, days=7)
        self.assertEqual(self.next_starts(rx), B_ONLY)
        self.link_record(rx, 21)
        checked = self.evidence(rx)["reconciliation"]
        a, b = checked["lines"]
        self.assertEqual((a["planned_days"], a["effective_days"], a["active_days"]), (28, 21, 7))
        self.assertEqual((a["started_on"], a["ended_on"], b["ended_on"]), (FIRST, LAST, LAST))
        decision = a["course_decision"]
        self.assertEqual((decision["item_key"], decision["item_version"]), (item["item_key"], item["version"]))
        self.assertEqual((decision["action"], decision["status"], a["reasons"]), ("residual_first", "selected", []))
        self.assertEqual(used["remaining"], 0)
        self.assertEqual(self.next_starts(rx), BOTH)

    def test_an_unlinked_inquiry_does_not_explain_usage_by_day_count_alone(self):
        rx, item = self.prior_course(linked=False)
        self.use(rx, item, days=7)
        self.link_record(rx, 21)
        a, b = self.evidence(rx)["reconciliation"]["lines"]
        self.assertEqual(a["reasons"], ["residual_item_unconfirmed"])
        self.assertEqual(b["reasons"], [])
        self.assertEqual(self.next_starts(rx), B_ONLY)

    def test_a_different_dispensing_period_cannot_confirm_the_chosen_supply(self):
        rx, item = self.prior_course()
        self.use(rx, item, days=7)
        self.link_record(rx, 28)
        self.assertEqual(self.next_starts(rx), B_ONLY)

    def count(self, key, quantity, unit="錠"):
        return self.w.write("residual.save", {"values": {
            "patient_id": self.w.pid, "drug_name": "合成薬" + key, "code_system": "mhlw_medicine",
            "drug_code": f"6900000{ord(key) - 64:02}", "quantity": quantity, "unit": unit, "reuse": True}})["record"]

    def use(self, rx, item, op="use", **amount):
        result = self.w.write("residual." + op, {
            "item_key": item["item_key"], "expected_version": item["version"],
            "prescription": rx["prescription_id"], "prescription_version": rx["version"], **amount})
        return result["plan" if op == "preview" else "record"]

    def read(self, route, **params):
        """本人のセッションの読取りは、何も書かず、読み直しても同じ結果になる。"""
        context = {"staff_id": self.w.actor, "auth_method": "session", "resident": True}
        before = self.db.total_changes
        first, again = (homecare_api.read(self.db, "pharmacy/" + route, {"patient": str(self.w.pid), **params},
                                          registry=kit.REGISTRY, allowed=None, actor_context=context)
                        for _ in range(2))
        self.assertEqual(first, again)
        self.assertEqual(self.db.total_changes, before)
        return first

    def evidence(self, rx):
        return self.read("residuals", part="evidence", prescription=str(rx["prescription_id"]),
                         actor=str(self.w.actor))

    def comparison(self, rx, **params):
        return self.read("prescriptions", part="source-comparison", id=str(rx["prescription_id"]),
                         version=str(rx["version"]), **params)

    def next_starts(self, rx):
        """次回の前回Do。日付欄は空のまま、定期開始日の提案を読む。"""
        source_id, = self.db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?",
                                     (rx["prescription_id"],)).fetchone()
        values = self.w.values(NEXT[0], self.drugs(started_on=None, ended_on=None),
                               copied_from=rx["prescription_id"])
        before = self.db.total_changes
        shown = self.w.write("prescription.preview", {
            "values": values, "expected_source_version": rx["version"],
            "expected_previous_key": f"source:{source_id}", "regular_starts": True})
        self.assertEqual(self.db.total_changes, before)
        carried = shown["regular_starts"]["carryover"] or {}
        return {t["target"]["number"]: (t["on"], t["through"]) for t in carried.get("targets", ())}

    def check_records(self, rx, a_days, used, active_days):
        """残薬の使用と手帳の調剤日数は別の記録のまま並ぶ。足しも引きもしない。"""
        review = self.evidence(rx)["reconciliation"]
        self.assertEqual([(r["position"], r["days"]) for r in review["basis"]["dispensing_records"]],
                         [(1, a_days), (2, 28)])
        self.assertEqual([r["days"] for r in review["basis"]["dispensing_plan"]], [28, 28])
        self.assertEqual([(u["line_no"], u["used_quantity"], u["unit"], u["suggested_days"]) for u in review["uses"]],
                         [(1, used, "錠", active_days)])
        self.assertEqual([(r["original_days"], r["effective_days"], r["active_days"], r["planned_days"],
                           r["disp_days"], r["not_dispensed"]) for r in review["lines"]],
                         [(28, 28, active_days, 28, None, False), (28, 28, None, 28, None, False)])
        self.assertIsNone(review["lines"][1]["use_id"])

        compared = self.comparison(rx)
        self.assertEqual(compared, self.comparison(rx, revision=compared["revision"]))
        a, b = [{(e["role"], e["field"]): (e["value"], e["unit"], e["state"]) for e in row["evidence"]}
                for row in compared["rows"]]
        def saved(amount):
            return {("saved", "days"): (28, "日分", "recorded"), ("saved", "quantity"): (amount, "錠", "recorded")}

        self.assertEqual(a, {**saved("2"), ("notebook_actual", "days"): (a_days, "日分", "recorded"),
                             ("residual_applied", "quantity"): (used, "錠", "recorded")})
        self.assertEqual(b, {**saved("1"), ("notebook_actual", "days"): (28, "日分", "recorded")})

    def counted(self, amount, a_days, used, active_days, starts):
        rx = self.previous(a_days)
        item = self.count("A", used)
        plan = self.use(rx, item, "preview", **amount)
        self.assertEqual((plan["used_quantity"], plan["suggested_days"]), (used, active_days))
        self.use(rx, item, **amount)
        self.check_records(rx, a_days, used, active_days)
        self.assertEqual(self.next_starts(rx), starts)

    def test_seven_days_and_21_dispensed_days_explain_28_days(self):
        self.counted({"days": 7}, 21, 14, 7, BOTH)

    def test_seven_days_are_not_subtracted_from_28_dispensed_days(self):
        self.counted({"days": 7}, 28, 14, 7, B_ONLY)

    # 7錠は3.5日。4日に切り上げれば24日分と、7日と読めば21日分と一致してしまう。
    def test_seven_tablets_are_not_rounded_up_to_four_days(self):
        self.counted({"used_quantity": 7}, 24, 7, None, B_ONLY)

    def test_seven_tablets_are_not_read_as_seven_days(self):
        self.counted({"used_quantity": 7}, 21, 7, None, B_ONLY)

    def test_day_count_unit_is_not_tablets_and_does_not_reach_the_other_drug(self):
        rx = self.previous(21)
        wrong = self.count("A", 7, "日分")
        before = self.db.total_changes
        for op in ("preview", "use"):
            for amount in ({"days": 7}, {"used_quantity": 7}):
                with self.subTest(op=op, amount=amount), self.assertRaises(InvalidFields) as caught:
                    self.use(rx, wrong, op, **amount)
                self.assertEqual(caught.exception.fields, ["unit"])
        self.assertEqual(self.db.total_changes, before)

        data = self.evidence(rx)
        count, = data["counts"]
        self.assertEqual((count["unit"], count["remaining"], count["uses"], count["candidate_lines"]),
                         ("日分", 7, [], [1]))
        self.assertIn("check_unit", count["reasons"])
        self.assertEqual(data["reconciliation"]["uses"], [])
        self.assertEqual([r["active_days"] for r in data["reconciliation"]["lines"]], [None, None])
        self.assertNotIn("residual_applied", [e["role"] for row in self.comparison(rx)["rows"]
                                              for e in row["evidence"]])
        # 使えなかった数は残ったまま。残数がある薬の開始日は保留し、Bの提案は変えない。
        self.assertEqual(self.next_starts(rx), B_ONLY)

        # 単位が合うBの残薬は使える。Aの誤った単位は持ち込まない。
        self.use(rx, self.count("B", 7), days=7)
        review = self.evidence(rx)["reconciliation"]
        self.assertEqual([r["active_days"] for r in review["lines"]], [None, 7])
        self.assertEqual([(u["line_no"], u["used_quantity"], u["unit"]) for u in review["uses"]], [(2, 7, "錠")])
