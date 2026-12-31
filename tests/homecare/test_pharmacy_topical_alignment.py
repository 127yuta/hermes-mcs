"""#1735 J05。前の版の原料との対応付け。行番号がずれても別の混合の量を根拠にしないことを公開APIで確かめる。

合成の一時DBだけを使う。画面とログインの流れは対象外。
"""
from rx_testkit import line

from test_pharmacy_topical_recheck import DAY, RecheckCase, _mix, _ointment, _quantity

X = line("合成内服X", 1, drug_code="690000091", days=7)
A, B, C, N = (_ointment(name, amount, code) for name, amount, code in
              (("A", "10", 1), ("B", "20", 2), ("C", "10", 3), ("N", "7", 4)))
B25 = _ointment("B", "25", 2)


def rx(*groups, loose=(), site=("合成部位1", "合成部位2"), scope="mix", **fields):
    """groups は混合ごとの (薬, 原料の量) の列。loose は先頭に置く混合でない薬。"""
    drugs, orders, mixes = [{**drug, "rp_no": 1} for drug in loose], [], []
    for index, rows in enumerate(groups):
        number, rp_no = index + 1, index + 1 + bool(loose)
        first = len(drugs) + 1
        drugs += [{**drug, "rp_no": rp_no, "mix_no": number} for drug, _ in rows]
        order = _mix(*(amount for _, amount in rows), site=site[index])
        parts = [{**part, "line_no": first + i} for i, part in enumerate(order["value"]["components"])]
        target = {"scope": "mix", "number": number} if scope == "mix" else {"scope": "rp", "number": rp_no}
        orders.append({**order, **{key: value[index] for key, value in fields.items()}, "targets": [target],
                       "value": {**order["value"], "components": parts}})
        mixes.append({"mix_no": number, "rp_no": rp_no, "ratio_text": "", "note": ""})
    return {"lines": drugs, "mixes": mixes, "prep_groups": [], "instructions": orders}


ONE = [(A, "10"), (B, "20")]
TWO = [(C, "10"), (B25, "20")]
RAISED = [(A, "10"), (B25, "20")]


class Alignment(RecheckCase):
    def saved(self, *groups, **kwargs):
        values = rx(*groups, **kwargs)
        return self.w.create(DAY, values["lines"], mixes=values["mixes"], instructions=values["instructions"])

    def edit(self, record, *groups, **kwargs):
        return {"id": record["prescription_id"], "expected_version": record["version"],
                "values": rx(*groups, **kwargs)}

    def test_a_shifted_row_never_borrows_from_another_mix(self):
        record = self.saved(ONE, TWO, loose=[X])
        kept = [(C, "10"), (B25, "25")]
        for label, body, line_no in (
                ("別の薬の行を削除", self.edit(record, RAISED), 2),
                ("削除してもう一方も入れ直す", self.edit(record, RAISED, kept), 2),
                ("混合の先頭に薬を追加", self.edit(record, [(N, "7"), *RAISED], loose=[X]), 4),
                ("混合内の行を入れ替え", self.edit(record, [(B25, "20"), (A, "10")], loose=[X]), 2),
                ("対象の指定を mix から rp に変更", self.edit(record, RAISED, loose=[X], scope="rp"), 3),
                ("部位を省略しない指定で rp に変更", self.edit(record, RAISED, scope="rp"), 2)):
            with self.subTest(label):
                self.assertIn((1, line_no, "partial"), self.targets(body))
                self.refused("instructions.1.mix_recheck", lambda: self.update(body))

    def test_an_unconfirmed_mix_does_not_shift_the_alignment(self):
        record = self.saved(ONE, TWO)
        body = self.edit(record, RAISED)
        unknown = {key: entry for key, entry in body["values"]["instructions"][0].items() if key != "value"}
        unknown["status"] = "unknown"
        body["values"]["instructions"] = [unknown, *body["values"]["instructions"]]
        self.assertEqual(self.targets(body), [(2, 2, "partial")])

    def test_a_rewritten_mix_never_borrows_the_removed_one(self):
        record = self.saved([(B, "20"), (A, "10")], TWO)
        body = self.edit(record, TWO)
        self.assertEqual(self.targets(body), [(1, 1, "unknown"), (1, 2, "partial")])

    def test_same_drug_rows_after_a_row_is_removed(self):
        small, large = _ointment("A", "20", 1), _ointment("A", "25", 1)
        record = self.saved([(small, "20"), (large, "20")], loose=[X])
        body = self.edit(record, [(large, "20"), (large, "25")])
        self.assertEqual(self.targets(body), [(1, 1, "partial")])

    def test_swapped_amounts_are_asked_when_the_mixes_can_be_told_apart(self):
        first, second = [(A, "10"), (B, "20")], [(A, "10"), (B25, "20")]
        usage = {"usage": "合成 1日1回"}
        other = [({**drug, **usage}, amount) for drug, amount in second]
        swapped = ([(A, "10"), (B25, "20")], [({**A, **usage}, "10"), ({**B, **usage}, "20")])
        period = {"starts_on": ["2027-01-04", "2027-02-01"], "ends_on": ["2027-01-31", "2027-02-28"]}
        timed = {"timings": [["waking"], ["bedtime"]]}
        for label, before, after, fields in (
                ("用法が違う", (first, other), swapped, {}),
                ("期間が違う", (first, second), (second, first), period),
                ("時点が違う", (first, second), (second, first), timed)):
            with self.subTest(label):
                record = self.saved(*before, site=("合成部位", "合成部位"), **fields)
                body = self.edit(record, *after, site=("合成部位", "合成部位"), **fields)
                self.assertEqual([(i, c) for i, _, c in self.targets(body)], [(1, "partial"), (2, "equal")])

    def test_whole_mixes_that_move_are_not_asked(self):
        record = self.saved(ONE, TWO, loose=[X])
        moved = self.edit(record, TWO, ONE, site=("合成部位2", "合成部位1"))
        self.assertNotIn("mix_recheck", self.preview(moved))
        # 1組目を外して番号が詰まっても、残った混合は変わっていない。
        kept = self.edit(record, TWO, site=("合成部位2",))
        self.assertNotIn("mix_recheck", self.preview(kept))
        alike = self.saved(ONE, RAISED)
        self.assertNotIn("mix_recheck", self.preview(self.edit(alike, RAISED, site=("合成部位2",))))

    def test_reentered_tube_counts_are_not_asked(self):
        def tubes(count):
            return {"tube_size": _quantity("10", meaning="container"), "tube_count": count}

        record = self.saved([(A, "10"), (B, tubes(2))])
        half = _ointment("B", "10", 2)
        for label, amount in (("本数を減らす", tubes(1)), ("量で入れ直す", "10")):
            with self.subTest(label):
                self.assertNotIn("mix_recheck", self.preview(self.edit(record, [(A, "10"), (half, amount)])))
        self.assertEqual(self.targets(self.edit(record, [(A, "10"), (half, tubes(2))])), [(1, 2, "exceeds")])

    def test_an_explicit_null_is_refused_everywhere(self):
        record = self.saved(ONE)
        unchanged, raised = self.edit(record, ONE), self.edit(record, RAISED)
        new = {"values": self.w.values(DAY, [A, B], mixes=rx(ONE)["mixes"])}
        for label, body in (("対象なし", unchanged), ("対象あり", raised), ("新規の試算", new)):
            with self.subTest(label):
                self.refused("mix_recheck", lambda: self.preview({**body, "mix_recheck": None}))
        for body in (unchanged, raised):
            digest = self.preview(body)["digest"]
            self.refused("mix_recheck", lambda: self.w.write(
                "prescription.update", {**body, "expected_digest": digest, "mix_recheck": None}))

    def test_a_decision_is_bound_to_usage_dates_and_timings(self):
        def both(change):
            # 同じ Rp の薬は、用法と日付をそろえて送る。
            return [({**A, **change}, "10"), ({**B25, **change}, "20")]

        record = self.saved(ONE)
        body = self.edit(record, RAISED)
        decisions = self.decisions(body)
        for label, changed in (
                ("用法", self.edit(record, both({"usage": "合成 1日1回"}))),
                ("薬の開始日", self.edit(record, both({"started_on": DAY}))),
                ("指示の期間", self.edit(record, RAISED, starts_on=[DAY])),
                ("指示の時点", self.edit(record, RAISED, timings=[["bedtime"]]))):
            with self.subTest(label):
                self.assertEqual(self.targets(changed), [(1, 2, "partial")])
                self.refused("mix_recheck", lambda: self.preview({**changed, "mix_recheck": decisions}))

    def test_a_reused_mix_number_is_not_identification(self):
        # 量の多い混合1を削除し、混合2を番号1に詰めて部位も直し、量を20gから25gにする。
        record = self.saved([(A, "10"), (B25, "20")], ONE)
        body = self.edit(record, RAISED, site=("合成部位3",))
        self.assertEqual(self.targets(body), [(1, 2, "partial")])

    def test_a_reentered_amount_over_the_changed_prescription_is_refused(self):
        # 原料を18gに直してから処方量を15gに直すと、18gは前の版の値ではないが処方量を超える。
        record = self.saved(ONE)
        less = _ointment("B", "15", 2)
        body = self.edit(record, [(A, "10"), (less, "18")])
        self.assertEqual(self.targets(body), [(1, 2, "exceeds")])
        self.refused("instructions.1.mix_recheck", lambda: self.update(body))
        target, = self.preview(body)["mix_recheck"]
        for decision in ("partial", "confirmed", None):
            with self.subTest(decision=decision):
                given = [{**{k: target[k] for k in ("instruction_no", "line_no", "binding")}, "decision": decision}]
                self.refused("mix_recheck", lambda: self.update(body, given))
        for amount in ("15", "12"):
            with self.subTest(amount=amount):
                self.assertNotIn("mix_recheck", self.preview(self.edit(record, [(A, "10"), (less, amount)])))
        # 同じ薬の別の行と同じ処方量になる変更や、2つの混合の量の入れ替えでも見落とさない。
        rows = self.saved([(B, "5"), (B25, "6")])
        self.assertEqual(self.targets(self.edit(rows, [(B, "5"), (B, "22")])), [(1, 2, "exceeds")])
        pair = self.saved(ONE, RAISED)
        swapped = self.edit(pair, [(A, "10"), (B25, "22")], [(A, "10"), (B, "22")])
        self.assertEqual([c for _, _, c in self.targets(swapped) if c == "exceeds"], ["exceeds"])
