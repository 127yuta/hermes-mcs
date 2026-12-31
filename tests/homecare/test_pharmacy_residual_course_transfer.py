"""#1865 #1871 転院の対象薬と指定した薬の、残薬を先に使う・短縮の選択。実 API の交差を確かめる。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
同じ剤の B・A・C(1/4開始28日、1/31まで)のうち A だけを21日にする。A の分離で行の番号が2から3へ移り、
転院の記録が同じ薬を追う。転院の指定は中止ではなく、次回の確認先を示すだけである。"""
import time
from unittest import TestCase
import uuid

from rx_testkit import line
import test_pharmacy_residual_course_session as session

DAY, END, A = session.DAY, session.END, session.A
MOVED = "2027-01-20"
NAMES, AFTER = ["合成薬B", A, "合成薬C"], ["合成薬B", "合成薬C", A]
DRUGS = {"合成薬B": ("1", "690000002"), A: ("2", "690000001"), "合成薬C": ("1", "690000003")}
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "answer_21_days",
          "course", "request")


def transfer(position):
    return {"relation": "care_transfer", "position": position, "starts_on": MOVED, "timings": [],
            "confirmation": "confirmed", "evidence": "pharmacist"}


def _period(row, days="days"):
    return row[days], row["started_on"], row["ended_on"]


def _dates(period):
    return period["days"], period["started_on"], period["ended_on"]


class ResidualCourseTransfer(TestCase):
    def create(self, issued, ended):
        lines = [line(name, 1, amount=DRUGS[name][0], drug_code=DRUGS[name][1], usage=session.USAGE, days=28,
                      started_on=issued, ended_on=ended) for name in NAMES]
        values = {"patient_id": self.pid, "prescription_kind": "regular", "institution": "合成診療所",
                  "department": "合成内科", "issued_on": issued, "lines": lines, "prep_groups": [], "mixes": []}
        digest = self.reading("事務", "prescription.preview", {"values": values})["digest"]
        return self.ok("事務", "prescription.create", {
            "values": values, "expected_digest": digest,
            "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"})["record"]

    def register(self):
        """事務が前回の定期と今回の原本、A の手持ち15錠を登録し、薬剤師が今回の期間を確認する。

        前回の定期は次回の見通しの比較元になる。"""
        self.create("2026-12-07", "2027-01-03")
        self.rx = self.confirm(self.create(DAY, END))
        self.stock = self.ok("事務", "residual.save", {"values": {
            "patient_id": self.pid, "drug_name": A, "code_system": "mhlw_medicine", "drug_code": DRUGS[A][1],
            "quantity": 15, "unit": "錠", "reuse": True}})["record"]

    def confirm(self, rx):
        return self.ok("薬剤師", "prescription.confirm-periods",
                       {"id": rx["prescription_id"], "expected_version": rx["version"]})["record"]

    def record_transfer(self, position):
        """薬剤師が転院の対象薬だけを追記する。事務の追記は拒否され、何も書かない。"""
        before = self.stored()
        body = {"id": before["prescription_id"], "expected_version": before["version"], "values": {
            "lines": [{key: value for key, value in row.items() if key in session.prescriptions.LINE_FIELDS}
                      for row in before["lines"]],
            "prep_groups": [], "mixes": [], "medication_changes": [transfer(position)]}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        self.refused("事務", "prescription.update", body, "pharmacist_required")
        saved = self.ok("薬剤師", "prescription.update", body)["record"]
        self.assertEqual((saved["version"], saved["lines"]), (before["version"] + 1, before["lines"]))
        self.assertEqual(saved["medication_changes"], [transfer(position)])
        self.assertEqual(saved["period_confirmed_at"], before["period_confirmed_at"])
        return saved

    def choose(self, action):
        """薬剤師が A(2行目)の扱いを選んで分ける。転院の記録があれば分離後の行番号で送る。"""
        shown = self.course(self.request(position=2, inquiry_id=self.inquiry["inquiry_id"],
                                         expected_version=self.inquiry["version"], days=21))
        self.assertEqual((shown["status"], set(shown["periods"])), ("proposed", set(session.PERIODS)))
        target = {"id": self.rx["prescription_id"], "expected_version": self.rx["version"]}
        spec = {"inquiry_id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"],
                "days_by_line": [{"position": 2, "days": 21, "course_action": action,
                                  "course_revision": shown["revision"]}]}
        answer = self.reading("薬剤師", "prescription.preview", {**target, "rp_split_preview": spec})["rp_split"]
        self.assertIsNone(answer["error"], answer)
        values = {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}
        numbers = {row["old_line"]: row["line_no"] for row in answer["plan"]["trace"]}
        self.assertEqual(numbers, {1: 1, 2: 3, 3: 2})
        if self.rx.get("medication_changes"):
            values["medication_changes"] = [transfer(numbers[2])]
        body = {**target, "rp_split": spec, "values": values}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        saved = self.ok("薬剤師", "prescription.update", body)["record"]
        self.assertEqual([row["drug_name"] for row in saved["lines"]], AFTER)
        return saved

    def assert_periods(self, saved, action):
        """A は照合が服用全体、保存行が今回分。B と C は元のまま。手持ちの使用は記録されない。"""
        seen = self.evidence()
        course, supply = session.PERIODS[action]["course"], session.PERIODS[action]["supply"]
        decision = self.decisions(seen)
        self.assertEqual(set(decision), {3})
        self.assertEqual({key: decision[3][key] for key in ("status", "action", "original_position", "course",
                                                            "supply")},
                         {"status": "selected", "action": action, "original_position": 2, "course": course,
                          "supply": supply})
        rows = {row["position"]: row for row in seen["lines"]}
        self.assertEqual(_period(rows[3], "planned_days"), _dates(course))
        self.assertEqual([_period(rows[n], "planned_days") for n in (1, 2)], [(28, DAY, END)] * 2)
        stored = self.stored()
        self.assertEqual(stored["lines"], saved["lines"])
        self.assertEqual(_period(stored["lines"][2]), _dates(supply))
        for old, new in ((self.original[0], stored["lines"][0]), (self.original[2], stored["lines"][1])):
            self.assertEqual({k: v for k, v in new.items() if k != "rp_no"},
                             {k: v for k, v in old.items() if k != "rp_no"}, new["drug_name"])
        self.assertEqual(seen["uses"], [])
        return decision[3]

    def next_visit(self):
        """保存済みの内容の次回の見通し。行番号ごとの区分と理由を読む。何も保存しない。"""
        rx = self.stored()
        values = {"lines": [{key: value for key, value in row.items() if key in session.prescriptions.LINE_FIELDS}
                            for row in rx["lines"]], "prep_groups": [], "mixes": []}
        if rx.get("medication_changes"):
            values["medication_changes"] = rx["medication_changes"]
        shown = self.reading("薬剤師", "prescription.preview", {
            "id": rx["prescription_id"], "expected_version": rx["version"], "values": values,
            "entry_summary": True, "next_regular_outlook": True})["next_regular_outlook"]
        self.assertEqual(shown["status"], "ready", shown)
        return {row["position"]: row for row in shown["details"]}

    def assert_only_a_asks_to_recheck_next_time(self):
        rows = self.next_visit()
        self.assertEqual((rows[3].get("transfer_on"), rows[3]["label"]), (MOVED, "次回要確認"))
        self.assertIn("care_transfer", rows[3]["reasons"])
        for position in (1, 2):
            self.assertNotIn("transfer_on", rows[position])
            self.assertNotIn("care_transfer", rows[position]["reasons"])
        self.assertNotIn("中止", str(rows))

    def resolve(self, saved):
        self.ok("薬剤師", "inquiry.resolve", {
            "id": self.inquiry["inquiry_id"], "expected_version": self.inquiry["version"], "status": "partial",
            "reflected_prescription_id": saved["prescription_id"], "prescription_version": saved["version"],
            "reflected_scope": A})

    def test_a_drug_marked_for_transfer_can_still_take_either_choice(self):
        for action in session.PERIODS:
            with self.subTest(action=action):
                self.setUp()
                self.register()
                self.rx = self.record_transfer(2)
                self.original = self.rx["lines"]
                self.answer_21_days()
                saved = self.choose(action)
                self.assertEqual(saved["medication_changes"], [transfer(3)])
                before = self.assert_periods(saved, action)
                self.assert_only_a_asks_to_recheck_next_time()
                self.resolve(saved)
                after = self.assert_periods(saved, action)
                self.assertEqual((after["course"], after["supply"]), (before["course"], before["supply"]))
                self.assert_only_a_asks_to_recheck_next_time()

    def test_a_transfer_added_after_the_choice_keeps_the_periods(self):
        for action in session.PERIODS:
            for confirmed_again in (False, True):
                with self.subTest(action=action, confirmed_again=confirmed_again):
                    self.setUp()
                    self.register()
                    self.original = self.rx["lines"]
                    self.answer_21_days()
                    saved = self.choose(action)
                    if confirmed_again:
                        saved = self.confirm(saved)
                    before = self.assert_periods(saved, action)
                    plain = self.next_visit()
                    self.assertNotIn("care_transfer", plain[3]["reasons"])
                    later = self.record_transfer(3)
                    # 期間と選択は不変の事実。次回の確認先だけが A に増える。
                    self.assertEqual(self.assert_periods(later, action), before)
                    self.assert_only_a_asks_to_recheck_next_time()
                    rows = self.next_visit()
                    self.assertEqual([rows[1], rows[2]], [plain[1], plain[2]])


for _name in SHARED:
    setattr(ResidualCourseTransfer, _name, getattr(session.ResidualCourseSession, _name))
