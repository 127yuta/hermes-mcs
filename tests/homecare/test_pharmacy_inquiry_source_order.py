"""処方せんQRの手修正と照会の順序が違っても、原本・照会時・現行・手帳を分けて示す。すべて合成。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_auth
import homecare_links
import homecare_testkit as kit
import pharmacy_copy
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_rx_products as products
from techo_testkit import encode, example, oral_rp

DAY = "2027-01-04"
NAMES = {"690000001": "合成薬A錠５ｍｇ", "690000002": "合成薬Z錠５ｍｇ"}
USAGE = "１日２回朝夕食後　服用"


def _lookup(codes):
    return {code: {"name": NAMES[code], "unit": "錠", "form_code": "1", "generic_name": "合成成分", "generic": False}
            for code in codes if code in NAMES}


def _paper_qr():
    rows = ["JAHIS11", "1,1,9100001,13,合成医療法人 合成病院", "4,1,,内科", "5,,,合成 医師", "11,,合成 花子,",
            "12,2", "13,3300101", "22,99989898", "23,SYNTH,SYNTH,1,01", "51,5090104", "62,1"]
    for rp, (code, name) in enumerate(NAMES.items(), 1):
        rows += [f"101,{rp},1,,28", f"111,{rp},1,,{USAGE},2", f"201,{rp},1,1,2,{code},{name},2,1,錠"]
    return ("\r\n".join(rows) + "\r\n\x1a").encode("cp932")


def _key():
    return f"{int(time.time() * 1000)}-aaaaaaaa-bbbb-4ccc-8ddd-{time.monotonic_ns() % 10 ** 12:012d}"


class InquirySourceOrder(TestCase):
    def setUp(self):
        for target, name, value in ((products, "_lookup", _lookup), (session, "_candidate_lookup", lambda c, n: {}),
                                    (pharmacy_copy, "generic_resolver", lambda: None)):
            self.enterContext(patch.object(target, name, value))
        self.enterContext(patch("mcs_util.load_config", return_value={}))

    def world(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(session, "STORE", session.Store()))
        self.db = kit.connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = kit.first_staff(self.db, admin=True)["staff_id"]
        self.addCleanup(session.STORE.discard_staff, self.actor)
        self.patient = kit.patient(self.db, self.actor, name="合成 花子", birth_date="1955-01-01")["patient_id"]
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.session = {"staff_id": self.actor, "auth_method": "session", "resident": True}
        homecare_api.write(self.db, "settings.update", {"actor": self.actor, "reason": "合成試験", "changes": [
            {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
            {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}]},
            registry=kit.REGISTRY, allowed=None, actor_context=self.session)

    # ---- 公開APIだけを通る書込みと読取り ----
    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": self.actor, **body}, registry=kit.REGISTRY,
                                  allowed={11}, actor_context=self.session)

    def read(self, route, **params):
        before = self.db.total_changes
        query = {"patient": str(self.patient), **params}
        with homecare_auth.bounded("read_only"):
            answers = [homecare_api.read(self.db, "pharmacy/" + route, dict(query), registry=kit.REGISTRY,
                                         allowed={11}, actor_context=self.session) for _ in range(2)]
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(self.db.total_changes, before)
        return answers[0]

    def scan(self, raw):
        draft, = self.write("prescription.scan", patient_id=self.patient, unreadable=0, symbols=[(raw, None)])["drafts"]
        return draft

    def register(self):
        draft = self.scan(_paper_qr())
        record = draft["record"]
        values = {key: record[key] for key in ("issued_on", "institution", "department", "prescriber", "lines")}
        values["patient_id"] = self.patient
        read = {"id": draft["read_id"], "row_ids": [1, 2], "excluded": []}
        digest = self.write("prescription.preview", values=values, read=read)["digest"]
        return self.write("prescription.create", values=values, read=read, expected_digest=digest,
                          request_key=_key())["record"]

    def shorten_a(self, rx):
        lines = [{key: line[key] for key in prescriptions.LINE_FIELDS if key in line} for line in rx["lines"]]
        lines[0].update(days=21, ended_on=None)
        values = {"issued_on": rx["issued_on"], "institution": rx["institution"],
                  "department": rx["department"], "prescriber": rx["prescriber"], "lines": lines,
                  "paper_origin": rx["paper_origin"], "prep_groups": [], "mixes": []}
        target = {"id": rx["prescription_id"], "expected_version": rx["version"], "values": values}
        digest = self.write("prescription.preview", **target)["digest"]
        return self.write("prescription.update", expected_digest=digest, **target)["record"]

    def inquiry(self, op, row=None, **fields):
        if row:
            fields.update(id=row["inquiry_id"], expected_version=row["version"])
        return self.write("inquiry." + op, **fields)["record"]

    def send(self, rx):
        row = self.inquiry("save", values={
            "patient_id": self.patient, "prescription_id": rx["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": NAMES["690000001"], "content": "合成の残薬照会",
            "rationale": "合成の調整理由", "to_whom": "合成医", "channel": "phone"})
        return self.inquiry("send", row, sent_at=DAY + "T09:00", prescription_version=rx["version"])

    def answer(self, sent):
        return self.inquiry("answer", sent, answered_at=DAY + "T10:00", answer="合成薬Aは21日", answer_source="合成医")

    def resolve(self, answered, rx):
        return self.inquiry("resolve", answered, status="partial", reflected_prescription_id=rx["prescription_id"],
                            prescription_version=rx["version"], reflected_scope=NAMES["690000001"])

    def link_book(self, rx):
        rows = example(date="R090104")[:7] + oral_rp(1, name=NAMES["690000001"], days=20)
        draft = self.scan(encode(rows))

        def reconcile(**body):
            body = {"patient_id": self.patient, "expected_patient_version": 1, **body}
            digest = self.write("prescription.reconcile-preview", **body)["digest"]
            return self.write("prescription.reconcile", expected_digest=digest, request_key=_key(), **body)["record"]

        held = reconcile(read_id=draft["read_id"], action="hold")
        reconcile(read_source_id=held["read_source_id"], expected_version=held["version"], action="link",
                  prescription_id=rx["prescription_id"], prescription_version=rx["version"],
                  pairs=[{"source_position": 1, "prescription_position": 1},
                         {"prescription_position": 2, "unmatched_reason": "partial"}])

    def views(self, rx, inquiry):
        evidence = self.read("residuals", part="evidence", prescription=str(rx["prescription_id"]),
                             actor=str(self.actor))
        compared = self.read("prescriptions", part="source-comparison", id=str(rx["prescription_id"]),
                             version=str(rx["version"]), actor=str(self.actor))
        item, = self.read("inquiries", part="sent-prescription", id=str(inquiry["inquiry_id"]))["items"]
        return item, evidence, compared

    def assert_unused(self, quantity, evidence, compared):
        """どの段階でも、現物の使用・交付を記録せず、手元の量から日数を引かず、全量残とも推定しない。

        二重減算がないことは防止フラグではなく、使用記録・現物の残・予定日数の実値で確かめる。
        """
        count, = evidence["counts"]
        self.assertEqual((count["quantity"], count["remaining"], count["uses"]), (quantity, quantity, []))
        self.assertEqual([order["status"] for order in evidence["orders"]], ["open"])
        review = evidence["reconciliation"]
        for key in ("uses", "draft_uses", "non_deliveries", "check_balance"):
            self.assertEqual(review[key], [], key)
        basis = review["basis"]
        self.assertEqual(basis["explicit_deliveries"], [])
        self.assertIs(basis["receipt_confirmed"], False)
        self.assertIs(basis["intake_confirmed"], False)
        for line in review["lines"]:
            self.assertEqual({key: line[key] for key in (
                "route", "use_id", "active_days", "disp_days", "zero_delivery_check", "not_dispensed",
                "delivery_conflict")}, {
                "route": "prior_inquiry", "use_id": None, "active_days": None, "disp_days": None,
                "zero_delivery_check": False, "not_dispensed": False, "delivery_conflict": False})
        self.assertEqual(review["lines"][1]["reasons"], ["delivery_incomplete"] if basis["dispensing_records"] else [])
        self.assertEqual(review["lines"][1]["planned_days"], 28)
        roles = {e["role"] for row in compared["rows"] for e in row["evidence"]}
        self.assertFalse(roles & {"actual", "residual_applied"}, roles)
        self.assertNotIn("交付済", str(compared))

    def days(self, row):
        return {e["role"]: (e["value"], e["state"]) for e in row["evidence"] if e["field"] == "days"}

    def assert_period_pending(self, line):
        """調剤案の日数から服用開始日や終了日を推定しない。"""
        choice = line["course_decision"]
        self.assertEqual((choice["status"], choice["reason"]), ("review", "course_unselected"))
        self.assertIsNone(choice["course"])
        self.assertEqual((line["planned_days"], line["started_on"], line["ended_on"]), (None, None, None))

    def assert_unresolved(self, quantity, views, *, sent_days, saved_days, held):
        """回答はあるが反映を確定していない段階。回答や手修正を、照会による減量として示さない。"""
        item, evidence, compared = views
        self.assert_unused(quantity, evidence, compared)
        self.assertEqual((item["status"], bool(item["answered_at"])), ("sent", True))
        self.assertEqual([line["days"] for line in item["sent_prescription"]["lines"]], [sent_days, 28])
        review = evidence["reconciliation"]
        basis = review["basis"]
        self.assertEqual(basis["inquiries"]["undecided_count"], 1)
        self.assertEqual([line["applied_inquiry_id"] for line in basis["effective_after_inquiry"]["lines"]],
                         [None, None])
        self.assertEqual(basis["dispensing_records"], [])
        # 手持ちを二度引かず、回答後に訂正した薬は期間を選ぶまで予定に入れない。
        self.assertEqual([row["days"] for row in basis["dispensing_plan"]], [saved_days, 28])
        if held:
            self.assert_period_pending(review["lines"][0])
        else:
            self.assertEqual(review["lines"][0]["planned_days"], saved_days)
        # 回答後に直した版は、反映を決めるまで提案を未確認として保留する。
        self.assertEqual(review["lines"][0]["reasons"], ["residual_item_unconfirmed"] if held else [])
        saved = {"paper_qr": (28, "recorded"), "original": (28, "recorded")}
        self.assertEqual(self.days(compared["rows"][0]), saved | {
            "saved": (saved_days, "recorded"), "proposal": (saved_days, "unconfirmed" if held else "recorded")})
        self.assertEqual(self.days(compared["rows"][1]), saved | {
            "saved": (28, "recorded"), "proposal": (28, "recorded")})

    def run_case(self, order, on_hand_days):
        self.world()
        rx = self.register()
        self.assertEqual([line["days"] for line in rx["lines"]], [28, 28])
        quantity = on_hand_days * 2
        self.write("residual.save", values={
            "patient_id": self.patient, "drug_name": NAMES["690000001"], "code_system": "mhlw_medicine",
            "drug_code": "690000001", "quantity": quantity, "unit": "錠", "reuse": True,
            "storage": "合成の保管", "appearance": "合成の外観", "reason": "surplus"})
        if order == "correct_then_ask":
            # 照会の送付前の手修正。回答による減量ではないので、比較の基準は送付した21日の版。
            current = self.shorten_a(rx)
            answered = self.answer(self.send(current))
            sent_days = 21
            self.assert_unresolved(quantity, self.views(current, answered), sent_days=21, saved_days=21, held=False)
        else:
            answered = self.answer(self.send(rx))
            sent_days = 28
            self.assert_unresolved(quantity, self.views(rx, answered), sent_days=28, saved_days=28, held=False)
            current = self.shorten_a(rx)
            self.assert_unresolved(quantity, self.views(current, answered), sent_days=28, saved_days=21, held=True)
        self.assertEqual(current["version"], 2)
        resolved = self.resolve(answered, current)
        self.assertEqual((resolved["sent_prescription_version"], resolved["reflected_version"]),
                         (1 if sent_days == 28 else 2, 2))
        _, before, unlinked = self.views(current, resolved)
        self.assert_unused(quantity, before, unlinked)
        self.assertEqual(before["reconciliation"]["basis"]["dispensing_records"], [])
        self.assertNotIn("notebook_actual", str(unlinked))
        self.link_book(current)
        item, evidence, compared = self.views(current, resolved)
        self.assert_unused(quantity, evidence, compared)

        # 照会時の版と現行の版。
        self.assertEqual([line["days"] for line in item["sent_prescription"]["lines"]], [sent_days, 28])
        self.assertEqual((item["status"], item["sent_prescription"]["version"], item["current_version"]),
                         ("partial", resolved["sent_prescription_version"], 2))

        review = evidence["reconciliation"]
        basis = review["basis"]
        originals = basis["original_prescription"]["lines"]
        self.assertEqual([line["paper_origin_line"]["days"] for line in originals], [28, 28])
        # 手帳にあるのはAだけ。Zは「一部のみ対応」で、調剤していないとも受け取ったとも扱わない。
        record, other = basis["dispensing_records"]
        self.assertEqual((record["position"], record["days"], record["receipt_confirmed"],
                          record["intake_confirmed"]), (1, 20, False, False))
        self.assertEqual({key: other[key] for key in (
            "position", "days", "unmatched_reason", "source_position", "source", "recheck_required",
            "not_dispensed", "receipt_confirmed", "intake_confirmed")}, {
            "position": 2, "days": None, "unmatched_reason": "partial", "source_position": None, "source": None,
            "recheck_required": False, "not_dispensed": False, "receipt_confirmed": False, "intake_confirmed": False})
        # 手帳の対応付けは、回答の反映と調剤予定を変えない。
        for key in ("effective_after_inquiry", "dispensing_plan", "inquiries"):
            self.assertEqual(basis[key], before["reconciliation"]["basis"][key], key)
        for after, prior in zip(review["lines"], before["reconciliation"]["lines"], strict=True):
            self.assertEqual({k: v for k, v in after.items() if k not in ("delivery_state", "delivery_reasons", "reasons")},
                             {k: v for k, v in prior.items() if k not in ("delivery_state", "delivery_reasons", "reasons")})

        applied, = basis["inquiries"]["items"]
        self.assertEqual((applied["resolution"], applied["reason"]), ("applied", None))
        # 「照会前の日数」は照会時の版に従う。先に手修正していれば21日で、減量を重ねない。
        self.assertEqual([(line["original_days"], line["days"], line["applied_inquiry_id"])
                          for line in basis["effective_after_inquiry"]["lines"]],
                         [(sent_days, 21, resolved["inquiry_id"]), (28, 28, None)])
        self.assertEqual([line["days"] for line in basis["dispensing_plan"]], [21, 28])
        self.assertEqual([line["reasons"] for line in review["lines"]], [["delivery_incomparable"], ["delivery_incomplete"]])
        self.assertEqual(review["lines"][1]["planned_days"], 28)
        if sent_days == 28:
            self.assert_period_pending(review["lines"][0])
            self.assertIs(review["lines"][0]["double_reduction_guard"], True)
        else:
            self.assertEqual(review["lines"][0]["planned_days"], 21)

        # 原本比較。紙の原本28日、現行21日、手帳20日を別の根拠として示す。
        expected_a = {"paper_qr": 28, "original": 28, "effective": 21, "saved": 21, "proposal": 21,
                      "notebook_actual": 20}
        if sent_days == 28:  # 照会で28日から21日になった場合だけ、照会による減量7日を示す。
            expected_a["supply_reduction"] = 7
        expected_z = {"paper_qr": 28, "original": 28, "saved": 28, "proposal": 28}
        self.assertEqual([self.days(row) for row in compared["rows"]],
                         [{role: (value, "recorded") for role, value in expected.items()}
                          for expected in (expected_a, expected_z)])

    def test_correct_before_inquiry_with_seven_days_on_hand(self):
        self.run_case("correct_then_ask", 7)

    def test_correct_before_inquiry_with_twenty_one_days_on_hand(self):
        self.run_case("correct_then_ask", 21)

    def test_correct_after_answer_with_seven_days_on_hand(self):
        self.run_case("ask_then_correct", 7)

    def test_correct_after_answer_with_twenty_one_days_on_hand(self):
        self.run_case("ask_then_correct", 21)
