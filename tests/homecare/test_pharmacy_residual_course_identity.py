"""#1865 C02 薬ごとに選んだ期間を、後の訂正版でも同じ薬だけに読み直す。すべて合成。

通信ソケットを開かず、常駐画面の HTTP 処理にセッション Cookie と CSRF を渡す。画面の操作と認証基盤は確かめない。
準備は test_pharmacy_residual_course_partition と同じ。同じ剤の A(1日2錠)と B(1日1錠)、A の手持ち15錠、回答21日。
選択を保存した後に薬剤師が訂正し、行と剤の番号が変わっても同じ薬を追う。対応が定まらないときは、その薬だけ
要確認にして、別の行へ移さない。読み直しは処方の行を書き換えない。"""
from unittest import TestCase

import pharmacy_prescriptions as prescriptions
import test_pharmacy_residual_course_partition as partition
import test_pharmacy_residual_course_session as session

A, B = partition.A, partition.B
SHARED = ("setUp", "ok", "ledger", "reading", "refused", "stored", "evidence", "decisions", "register",
          "answer_21_days", "course", "choice", "split")
# A の服用を毎日と確かめられなくする備考と、期間内の 1/5〜8 だけの日程指示。
CONDITIONAL_NOTES = ("不定期", "デイサービスの日のみ服用")
INSIDE = ("2027-01-05", "2027-01-08")
# 対照。服薬の条件ではない備考と、服用全体の始まる前や終わった後の日程指示。
PLAIN_NOTE = "受診は不定期"
BEFORE, AFTER = ("2026-12-20", "2027-01-03"), ("2027-02-01", "2027-02-05")
ORDERS = ("非連日", "未確認")


def _schedule(position, kind, starts_on, ends_on):
    """指定の行の日程指示。「未確認」は内容を確かめていない指示。"""
    item = {"kind": "schedule", "targets": [{"scope": "line", "number": position}], "origin": {"kind": "manual"},
            "status": "confirmed", "starts_on": starts_on, "ends_on": ends_on,
            "value": {"pattern": "every_other_day"}}
    if kind == "未確認":
        del item["value"]
        item["status"] = "unknown"
    return item


def _line(drug, rp, **changes):
    """保存した行を訂正の入力に戻す。"""
    values = {key: drug[key] for key in prescriptions.LINE_FIELDS if key in drug}
    return {**values, "rp_no": rp, **changes}


class ResidualCourseIdentity(TestCase):
    def choose(self, actions):
        """``actions`` は行の番号と扱い。薬剤師が保存し、保存した版を返す。回答の反映は確定しない。"""
        self.register(A, B)
        self.answer_21_days(f"{A}、{B}" if len(actions) > 1 else A)
        target, spec, answer = self.split([self.choice(pos, action) for pos, action in actions.items()])
        self.assertIsNone(answer["error"], answer)
        body = {**target, "rp_split": spec,
                "values": {key: answer["plan"][key] for key in ("lines", "prep_groups", "mixes")}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        saved = self.ok("薬剤師", "prescription.update", body)["record"]
        self.assertEqual([row["drug_name"] for row in saved["lines"]], [A, B])
        self.at_save = self.read_decisions()[1]
        return saved

    def correct(self, lines, instructions=()):
        body = {"id": self.rx["prescription_id"], "expected_version": self.stored()["version"],
                "values": {"lines": lines, "prep_groups": [], "mixes": [], "instructions": list(instructions)}}
        body["expected_digest"] = self.reading("薬剤師", "prescription.preview", body)["digest"]
        return self.ok("薬剤師", "prescription.update", body)["record"]

    def chosen(self):
        """保存直後の A の選択。"""
        return self.at_save.get(1, {})

    def read_decisions(self):
        """読み直しは何も書かない(reading が全表を照合する)。行の番号ごとの照合行と選択を返す。"""
        seen = self.evidence()
        return {row["position"]: row for row in seen["lines"]}, self.decisions(seen)

    def assert_selected(self, rows, decisions, position, expected, action):
        """選んだ内容と根拠は保存直後のまま、訂正後の行の番号に付く。"""
        self.assertEqual(decisions.get(position), expected, (position, action))
        self.assertEqual((expected["status"], expected["action"]), ("selected", action))
        row, course = rows[position], partition.COURSE[action]
        self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"]), course)

    def assert_review(self, rows, decisions, position):
        self.assertEqual(decisions.get(position, {}).get("status"), "review", position)
        row = rows[position]
        self.assertEqual((row["planned_days"], row["started_on"], row["ended_on"]), (None, None, None))

    # ---- 対応が確かな訂正 ----
    def test_a_note_on_the_other_drug_keeps_the_choice_of_a(self):
        for action in partition.SUPPLY:
            with self.subTest(action=action):
                self.setUp()
                saved = self.choose({1: action})
                _, before = self.read_decisions()
                a, b = saved["lines"]
                noted = self.correct([_line(a, a["rp_no"]), _line(b, b["rp_no"], comment="合成のBのメモ")])
                self.assertEqual(noted["lines"][0], a)
                rows, decisions = self.read_decisions()
                self.assertEqual(set(decisions), {1})
                self.assert_selected(rows, decisions, 1, before.get(1, {}), action)

    def test_reordering_the_drugs_moves_each_choice_with_its_own_drug(self):
        saved = self.choose({1: "residual_first", 2: "shorten"})
        _, before = self.read_decisions()
        a, b = saved["lines"]
        moved = self.correct([_line(b, 1), _line(a, 2)])
        self.assertEqual([(row["drug_name"], row["rp_no"]) for row in moved["lines"]], [(B, 1), (A, 2)])
        rows, decisions = self.read_decisions()
        self.assertEqual(set(decisions), {1, 2})
        self.assert_selected(rows, decisions, 2, before.get(1, {}), "residual_first")
        self.assert_selected(rows, decisions, 1, before.get(2, {}), "shorten")
        # 根拠に残る元の行の番号は、並べ替え後も回答を受けた版のもの。
        self.assertEqual({pos: item["original_position"] for pos, item in decisions.items()}, {2: 1, 1: 2})

    # ---- 同じ薬の内容が変わる訂正 ----
    def test_a_later_change_to_the_period_or_dose_reviews_only_that_drug(self):
        changes = {
            "期間": lambda drug: _line(drug, drug["rp_no"], days=14, ended_on="2027-01-17", started_on="2027-01-04"),
            "用量": lambda drug: _line(session.line(
                drug["drug_name"], drug["rp_no"], amount="3", drug_code=drug["drug_code"], usage=drug["usage"],
                days=drug["days"],
                started_on=drug["started_on"], ended_on=drug["ended_on"]), drug["rp_no"]),
        }
        for name, change in changes.items():
            for changed in (1, 2):
                with self.subTest(name, changed=changed):
                    self.setUp()
                    saved = self.choose({1: "residual_first", 2: "shorten"})
                    _, before = self.read_decisions()
                    lines = [change(drug) if pos == changed else _line(drug, drug["rp_no"])
                             for pos, drug in enumerate(saved["lines"], 1)]
                    corrected = self.correct(lines)
                    self.assertNotEqual(corrected["lines"][changed - 1], saved["lines"][changed - 1])
                    rows, decisions = self.read_decisions()
                    self.assert_review(rows, decisions, changed)
                    other = 3 - changed
                    self.assert_selected(rows, decisions, other, before.get(other, {}),
                                         "residual_first" if other == 1 else "shorten")
                    # 訂正した内容を、選んだときの今回分へ戻さない。
                    self.assertEqual(self.stored()["lines"], corrected["lines"])

    # ---- 別の薬、定まらない対応、欠けた履歴 ----
    def test_another_drug_in_the_same_place_does_not_inherit_the_choice(self):
        saved = self.choose({1: "residual_first", 2: "shorten"})
        _, before = self.read_decisions()
        a, b = saved["lines"]
        # C は A と同じ行・剤・量・期間で、薬だけが違う。
        other = _line(a, a["rp_no"], drug_name="合成薬C", drug_code="690000003")
        corrected = self.correct([other, _line(b, b["rp_no"])])
        rows, decisions = self.read_decisions()
        self.assertNotIn(1, decisions)
        self.assert_selected(rows, decisions, 2, before.get(2, {}), "shorten")
        self.assertEqual(self.stored()["lines"], corrected["lines"])

    def test_a_drug_listed_twice_is_reviewed_without_picking_a_row(self):
        saved = self.choose({1: "residual_first", 2: "shorten"})
        _, before = self.read_decisions()
        a, b = saved["lines"]
        corrected = self.correct([_line(a, 1), _line(b, 2), _line(a, 3)])
        _, decisions = self.read_decisions()
        self.assertEqual({decisions[pos]["status"] for pos in (1, 3) if pos in decisions}, {"review"})
        self.assertEqual(decisions.get(2), before.get(2))
        self.assertEqual(before.get(2, {}).get("status"), "selected")
        self.assertEqual(self.stored()["lines"], corrected["lines"])

    def test_a_missing_edition_in_the_history_reviews_only_the_chosen_drug(self):
        saved = self.choose({1: "residual_first"})
        a, b = saved["lines"]
        for note in ("合成のメモ1", "合成のメモ2"):
            corrected = self.correct([_line(a, a["rp_no"]), _line(b, b["rp_no"], comment=note)])
        rows, decisions = self.read_decisions()
        self.assertEqual(decisions.get(1, {}).get("status"), "selected")
        planned_b = (rows[2]["planned_days"], rows[2]["started_on"], rows[2]["ended_on"])
        # 製品の経路では監査記録を消せない。欠けた状態は、一時DBの保護を外して中間の版の記録を除いて作る。
        events = [row[0] for row in self.db.execute(
            "SELECT rowid FROM audit_events WHERE kind='pharmacy.prescription.update' AND entity_id=? ORDER BY rowid",
            (self.rx["prescription_id"],))]
        self.assertEqual(len(events), 3)
        with self.db:
            self.db.execute("DROP TRIGGER audit_events_append_only_delete")
            self.db.execute("DELETE FROM audit_events WHERE rowid=?", (events[1],))
        rows, decisions = self.read_decisions()
        self.assertEqual(set(decisions), {1})
        self.assert_review(rows, decisions, 1)
        self.assertEqual((rows[2]["planned_days"], rows[2]["started_on"], rows[2]["ended_on"]), planned_b)
        self.assertEqual(self.stored()["lines"], corrected["lines"])

    # ---- 行の日数と量を変えずに、服用する日が変わる訂正 ----
    def correct_one(self, position, *, note=None, order=None, dates=INSIDE):
        """A(1行目)か B(2行目)だけに、備考か日程指示を足す。日数、期間、量は変えない。"""
        saved = self.choose({1: "residual_first"})
        lines = [_line(drug, drug["rp_no"], **({"comment": note} if note and pos == position else {}))
                 for pos, drug in enumerate(saved["lines"], 1)]
        return saved, self.correct(lines, [_schedule(position, order, *dates)] if order else ())

    def use_seven_days(self, corrected):
        """薬剤師が手持ち14錠(7日分)の使用を試算して記録する。入力した量は残る。開始日と終了日の案を返す。"""
        body = {"item_key": self.stock["item_key"], "expected_version": self.stock["version"],
                "prescription": corrected["prescription_id"], "prescription_version": corrected["version"],
                "line_no": 1, "used_quantity": 14}
        plan = self.reading("薬剤師", "residual.preview", body)["plan"]
        used, = self.ok("薬剤師", "residual.use", body)["record"]["uses"]
        for found in (plan, used):
            self.assertEqual(found["used_quantity"], 14)
        self.assertEqual((used["started_on"], used["suggested_end"]), (plan["started_on"], plan["suggested_end"]))
        self.assertEqual(self.stored()["lines"], corrected["lines"])
        return plan["started_on"], plan["suggested_end"]

    def assert_a_held(self, saved, corrected):
        rows, decisions = self.read_decisions()
        with self.subTest("Aの予定"):
            self.assert_review(rows, decisions, 1)
        with self.subTest("B"):
            self.assertNotIn(2, decisions)
            self.assertEqual((rows[2]["planned_days"], rows[2]["started_on"], rows[2]["ended_on"]),
                             (28, session.DAY, session.END))
            self.assertEqual(corrected["lines"][1], saved["lines"][1])
        with self.subTest("手持ちの使用案"):
            self.assertEqual(self.use_seven_days(corrected), (None, None))

    def assert_a_kept(self, expected, corrected):
        rows, decisions = self.read_decisions()
        with self.subTest("Aの予定"):
            self.assert_selected(rows, decisions, 1, expected, "residual_first")
        with self.subTest("手持ちの使用案"):
            self.assertEqual(self.use_seven_days(corrected), (session.DAY, "2027-01-10"))

    def test_a_conditional_note_on_the_chosen_drug_holds_its_plan_and_dates(self):
        for note in CONDITIONAL_NOTES:
            with self.subTest(note=note):
                self.setUp()
                self.assert_a_held(*self.correct_one(1, note=note))

    def test_a_schedule_inside_the_course_of_the_chosen_drug_holds_its_plan_and_dates(self):
        for order in ORDERS:
            with self.subTest(order=order):
                self.setUp()
                self.assert_a_held(*self.correct_one(1, order=order))

    def test_the_same_change_on_the_other_drug_keeps_the_choice(self):
        changes = [{"note": note} for note in CONDITIONAL_NOTES] + [{"order": order} for order in ORDERS]
        for change in changes:
            with self.subTest(**change):
                self.setUp()
                saved, corrected = self.correct_one(2, **change)
                self.assert_a_kept(self.chosen(), corrected)
                self.assertEqual(corrected["lines"][0], saved["lines"][0])

    def test_a_note_or_schedule_that_does_not_touch_the_course_keeps_the_choice(self):
        changes = [{"note": PLAIN_NOTE}] + [{"order": order, "dates": dates}
                                            for order in ORDERS for dates in (BEFORE, AFTER)]
        for change in changes:
            with self.subTest(**change):
                self.setUp()
                _, corrected = self.correct_one(1, **change)
                self.assert_a_kept(self.chosen(), corrected)


for _name in SHARED:
    setattr(ResidualCourseIdentity, _name, getattr(partition.ResidualCoursePartition, _name))
