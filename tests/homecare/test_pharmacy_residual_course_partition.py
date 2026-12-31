"""#1865 薬剤師が照会の日数と期間の扱いを薬ごとに明示したときの、剤の分け方。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
A(1日2錠)と B(1日1錠)は同じ剤で、1/4開始28日(1/31まで)。回答は category=residual で残薬の明細を結ばない。
日数が同じでも期間が違えば剤を分け、単剤や全剤が同じ期間になる場合は分けずに案を作る。"""
import time
from unittest import TestCase
import uuid

from rx_testkit import line
import test_pharmacy_residual_course_session as session

DAY, END, A = session.DAY, session.END, session.A
B = "合成薬B"
# (days, started_on, ended_on)。保存する行は今回の分、照合の予定は服用全体。
SUPPLY = {"residual_first": (21, session.SUPPLY_START, END), "shorten": (21, DAY, session.SHORT_END)}
COURSE = {"residual_first": (28, DAY, END), "shorten": (21, DAY, session.SHORT_END)}
DRUGS = {A: ("2", "690000001"), B: ("1", "690000002")}


def _period(row, days="days"):
    return row[days], row["started_on"], row["ended_on"]


class ResidualCoursePartition(TestCase):
    # 常駐画面の準備と台帳の照合は session の試験と同じ。モジュール経由なので、向こうの試験は集めない。
    setUp = session.ResidualCourseSession.setUp
    ok = session.ResidualCourseSession.ok
    ledger = session.ResidualCourseSession.ledger
    reading = session.ResidualCourseSession.reading
    refused = session.ResidualCourseSession.refused
    stored = session.ResidualCourseSession.stored
    evidence = session.ResidualCourseSession.evidence
    decisions = session.ResidualCourseSession.decisions

    def register(self, *names):
        """事務が原本と A の手持ち15錠を登録し、薬剤師が期間を確認する。"""
        lines = [line(name, 1, amount=DRUGS[name][0], drug_code=DRUGS[name][1], usage=session.USAGE, days=28,
                      started_on=DAY, ended_on=END) for name in names]
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成診療所",
                  "department": "合成内科", "issued_on": DAY, "lines": lines, "prep_groups": [], "mixes": []}
        digest = self.reading("事務", "prescription.preview", {"values": values})["digest"]
        rx = self.ok("事務", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"})["record"]
        self.rx = self.ok("薬剤師", "prescription.confirm-periods",
                          {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]
        self.stock = self.ok("事務", "residual.save", {"values": {
            "patient_id": self.pid, "drug_name": A, "code_system": "mhlw_medicine", "drug_code": DRUGS[A][1],
            "quantity": 15, "unit": "錠", "reuse": True}})["record"]

    def answer_21_days(self, target_drug):
        row = self.ok("薬剤師", "inquiry.save", {"values": {
            "patient_id": self.pid, "prescription_id": self.rx["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": target_drug, "content": "合成の残薬調整",
            "rationale": "合成の残薬", "to_whom": "合成医", "channel": "phone"}})["record"]
        row = self.ok("薬剤師", "inquiry.send", {
            "id": row["inquiry_id"], "expected_version": row["version"], "sent_at": DAY + "T09:00",
            "prescription_version": self.rx["version"]})["record"]
        self.inquiry = self.ok("薬剤師", "inquiry.answer", {
            "id": row["inquiry_id"], "expected_version": row["version"], "answered_at": DAY + "T10:00",
            "answer": "21日分へ変更", "answer_source": "合成医に電話確認"})["record"]

    def course(self, position):
        return self.reading("薬剤師", "prescription.preview", {
            "id": self.rx["prescription_id"], "expected_version": self.rx["version"],
            "residual_course_preview": {"position": position, "inquiry_id": self.inquiry["inquiry_id"],
                                        "expected_version": self.inquiry["version"], "days": 21}})["residual_course"]

    def choice(self, position, action):
        """薬剤師がその薬の試算を開き、扱いを1つ選ぶ。"""
        shown = self.course(position)
        self.assertIn(action, shown["periods"])
        return {"position": position, "days": 21, "course_action": action, "course_revision": shown["revision"]}

    def split(self, entries):
        target = {"id": self.rx["prescription_id"], "expected_version": self.rx["version"]}
        spec = {"inquiry_id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
                "days_by_line": entries}
        return target, spec, self.reading("薬剤師", "prescription.preview",
                                          {**target, "rp_split_preview": spec})["rp_split"]

    def save(self, actions):
        """``actions`` は行の番号と扱い。案の行のまま薬剤師が保存し、行と照合の読取りを返す。"""
        target, spec, answer = self.split([self.choice(position, action) for position, action in actions.items()])
        self.assertIsNone(answer["error"], answer)
        body = {**target, "rp_split": spec,
                "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        self.refused("事務", "prescription.update", body, "pharmacist_required")
        saved = self.ok("薬剤師", "prescription.update", body)["record"]
        self.assertEqual(saved["version"], self.rx["version"] + 1)
        seen = self.evidence()
        for position, action in actions.items():
            for row in (saved["lines"][position - 1], self.stored()["lines"][position - 1]):
                self.assertEqual(_period(row), SUPPLY[action], (position, action))
            self.assertEqual(_period(seen["lines"][position - 1], "planned_days"), COURSE[action], (position, action))
            decision = self.decisions(seen)[position]
            self.assertEqual((decision["status"], decision["action"]), ("selected", action))
        self.assertEqual(set(self.decisions(seen)), set(actions))
        self.assertEqual(self.db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0], 0)
        return saved

    def test_the_same_days_with_different_periods_split_the_rp(self):
        self.register(A, B)
        self.answer_21_days(f"{A}、{B}")
        # B は手持ちが無いので、選べるのは短縮だけ。
        other = self.course(2)
        self.assertEqual((other["item_key"], set(other["periods"])), (None, {"shorten"}))
        saved = self.save({1: "residual_first", 2: "shorten"})
        self.assertEqual([(row["drug_name"], row["rp_no"]) for row in saved["lines"]], [(A, 1), (B, 2)])

    def test_both_drugs_on_the_same_shortened_period_stay_in_one_rp(self):
        self.register(A, B)
        self.answer_21_days("")
        saved = self.save({1: "shorten", 2: "shorten"})
        self.assertEqual([(row["drug_name"], row["rp_no"]) for row in saved["lines"]], [(A, 1), (B, 1)])

    def test_a_single_drug_with_an_explicit_choice_needs_no_split(self):
        for action in ("residual_first", "shorten"):
            with self.subTest(action=action):
                self.setUp()
                self.register(A)
                self.answer_21_days("")
                saved = self.save({1: action})
                self.assertEqual([(row["drug_name"], row["rp_no"]) for row in saved["lines"]], [(A, 1)])

    def test_a_single_drug_without_a_choice_is_still_not_saved(self):
        self.register(A)
        self.answer_21_days("")
        target, spec, answer = self.split([{"position": 1, "days": 21}])
        self.assertEqual(answer, {"plan": None, "error": "answer.targets"})
        lines = [{key: value for key, value in line_.items() if key != "ended_on"}
                 for line_ in (line(A, 1, amount="2", drug_code=DRUGS[A][1], usage=session.USAGE, days=21,
                                    started_on=DAY),)]
        body = {**target, "rp_split": spec, "values": {"lines": lines, "prep_groups": [], "mixes": []},
                "expected_digest": "0" * 64}
        before = self.ledger()
        code, data = self.screens["薬剤師"].call("prescription.update", body)
        self.assertEqual((code, data), (400, {"error": "invalid_fields", "fields": ["answer.targets"]}))
        self.assertEqual(self.ledger(), before)
        self.assertEqual(self.stored(), self.rx)
