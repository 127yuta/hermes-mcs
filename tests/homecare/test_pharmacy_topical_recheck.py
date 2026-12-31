"""#1735 J05。処方量を直したのに外用混合の原料が前の量のまま保存されないことを、公開APIで確かめる。

合成の一時DBだけを使う。画面とログインの流れは対象外。
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_history
import homecare_testkit as kit
from rx_testkit import line
from test_pharmacy_medication_changes import _world

DAY = "2027-01-04"
MIXES = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]


def _ointment(name, amount, code, unit="g"):
    return line("合成軟膏" + name, 1, form="3", amount=amount, unit=unit, mix_no=1, drug_code=f"69000002{code}")


def _quantity(amount, unit="g", meaning="preparation", basis="product"):
    return {"amount": amount, "unit": unit, "basis": basis, "meaning": meaning}


def _mix(*components, site="合成部位1", jar=1):
    """components は処方行の順。文字列は製剤の量(g)。"""
    parts = [{"line_no": n, "quantity": _quantity(part)} if isinstance(part, str) else {"line_no": n, **part}
             for n, part in enumerate(components, 1) if part is not None]
    return {"kind": "topical_mix", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "mix", "number": 1}],
            "value": {"method": "compound", "components": parts, "site": {"location": site},
                      "containers": {"count": jar, "kind": "jar"}}}


TWO_MIXES = [{"mix_no": n, "rp_no": n, "ratio_text": "", "note": ""} for n in (1, 2)]


def _in_mix(drug, number):
    return {**drug, "rp_no": number, "mix_no": number}


def _at(number, amounts, site, first_line):
    """混合 number の指示。原料は first_line から続く処方行。"""
    order = _mix(*amounts, site=site)
    parts = [{**part, "line_no": first_line + i} for i, part in enumerate(order["value"]["components"])]
    return {**order, "targets": [{"scope": "mix", "number": number}],
            "value": {**order["value"], "components": parts}}


class RecheckCase(TestCase):
    """合成の台帳と公開APIの呼出し。試験そのものは持たない。"""
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "recheck.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def save(self, drugs=None, instruction=None):
        drugs = drugs or [_ointment("A", "10", 1), _ointment("B", "20", 2)]
        instructions = [instruction or _mix("10", "20")]
        return self.w.create(DAY, drugs, mixes=MIXES, instructions=instructions)

    def body(self, record, drugs, *instructions, mixes=MIXES, **extra):
        values = {"lines": drugs, "mixes": mixes, "prep_groups": [], "instructions": list(instructions)}
        return {"id": record["prescription_id"], "expected_version": record["version"], "values": values, **extra}

    def preview(self, body, **kwargs):
        before = list(self.db.iterdump())
        shown = self.w.write("prescription.preview", body, **kwargs)
        self.assertEqual(list(self.db.iterdump()), before)
        return shown

    def update(self, body, decisions=None, **kwargs):
        body = {**body, "expected_digest": self.preview(body, **kwargs)["digest"]}
        if decisions is not None:
            body["mix_recheck"] = decisions
        return self.w.write("prescription.update", body, **kwargs)["record"]

    def refused(self, code, call):
        before = list(self.db.iterdump())
        with self.assertRaises(ValueError) as caught:
            call()
        self.assertEqual(getattr(caught.exception, "fields", [str(caught.exception)]), [code])
        self.assertEqual(list(self.db.iterdump()), before)

    def targets(self, body):
        return [(t["instruction_no"], t["line_no"], t["comparison"]) for t in self.preview(body).get("mix_recheck", [])]

    def decisions(self, body):
        return [{"instruction_no": t["instruction_no"], "line_no": t["line_no"], "binding": t["binding"],
                 "decision": "partial" if t["comparison"] == "partial" else "confirmed"}
                for t in self.preview(body)["mix_recheck"]]

    def audited(self, record):
        row = self.db.execute("SELECT actor_staff_id,after_json FROM audit_events WHERE kind='pharmacy.prescription.update' "
                              "AND entity_id=? ORDER BY event_id DESC", (record["prescription_id"],)).fetchone()
        return row[0], json.loads(row[1]).get("mix_recheck")

    def raised(self):
        """20g を 25g に直し、混合指示は 20g のまま。"""
        record = self.save()
        drugs = [_ointment("A", "10", 1), _ointment("B", "25", 2)]
        return record, self.body(record, drugs, _mix("10", "20"))


class TopicalRecheck(RecheckCase):
    def test_partial_use_needs_the_explicit_decision_from_clerk_and_pharmacist(self):
        for role in ("pharmacist", "clerk"):
            with self.subTest(role=role):
                record, body = self.raised()
                actor = self.w.actor if role == "pharmacist" else kit.staff(self.db, self.w.actor, "合成 事務" + role)["staff_id"]
                self.assertEqual(self.targets(body), [(1, 2, "partial")])
                self.refused("instructions.1.mix_recheck", lambda: self.update(body, actor=actor))
                decisions = self.decisions(body)
                saved = self.update(body, decisions, actor=actor)
                self.assertEqual(saved["version"], 2)
                self.assertEqual([c["quantity"]["amount"] for c in saved["instructions"][0]["value"]["components"]],
                                 ["10", "20"])
                self.assertEqual(self.audited(record), (actor, [
                    {"instruction_no": 1, "line_no": 2, "comparison": "partial", "decision": "partial"}]))
                # 再送は版の不一致。次の訂正で量が変わらなければ照合は要らず、古い値は使えない。
                stale = {**body, "expected_digest": "x", "mix_recheck": decisions}
                self.refused("version_conflict", lambda: self.w.write("prescription.update", stale, actor=actor))
                note = {"id": record["prescription_id"], "expected_version": 2, "values": {"note": "合成メモ"}}
                self.assertNotIn("mix_recheck", self.preview(note))
                self.refused("mix_recheck", lambda: self.update(note, decisions))
                self.assertEqual(self.update(note)["version"], 3)
                again = self.body({**record, "version": 3}, [_ointment("A", "10", 1), _ointment("B", "30", 2)],
                                  _mix("10", "20"))
                self.refused("mix_recheck", lambda: self.preview({**again, "mix_recheck": decisions}))

    def test_audit_names_the_changed_lines_and_mix_review_without_showing_the_decision_data(self):
        _, body = self.raised()
        self.update(body, self.decisions(body))
        entries = homecare_history.audit_log(self.db, kind="pharmacy.prescription.update", registry=kit.REGISTRY)
        entry, = entries["items"]
        self.assertEqual(entry["kind_label"], "処方の変更")
        self.assertEqual(entry["summary"], "変更: 明細・外用混合の配合量の確認")

    def test_audit_names_a_changed_instruction_alongside_the_other_ingredients_review(self):
        record = self.save()
        body = self.body(record, [_ointment("A", "15", 1), _ointment("B", "25", 2)], _mix("15", "20"))
        self.update(body, self.decisions(body))
        entries = homecare_history.audit_log(self.db, kind="pharmacy.prescription.update", registry=kit.REGISTRY)
        entry, = entries["items"]
        self.assertEqual(entry["summary"], "変更: 追加指示・明細・外用混合の配合量の確認")

    def test_wrong_extra_and_mistyped_decisions_are_refused(self):
        _, body = self.raised()
        good, = self.decisions(body)
        other, = self.decisions(self.raised()[1])
        for bad in ([{**good, "decision": "confirmed"}], [{**good, "line_no": 1}], [good, good], [], [other], "partial",
                    [{**good, "binding": "0" * 64}], [{**good, "line_no": "2"}], [{**good, "instruction_no": True}],
                    [{**good, "extra": 1}], [{k: v for k, v in good.items() if k != "binding"}]):
            with self.subTest(bad=bad):
                self.refused("mix_recheck", lambda: self.preview({**body, "mix_recheck": bad}))
                digest = self.preview(body)["digest"]
                self.refused("mix_recheck", lambda: self.w.write(
                    "prescription.update", {**body, "expected_digest": digest, "mix_recheck": bad}))
        self.assertIn("digest", self.preview({**body, "mix_recheck": [good]}))

    def test_comparison_for_each_kind_of_carried_amount(self):
        def pair(first, second):
            record = self.save([_ointment("A", "10", 1), _ointment("B", "20", 2)], _mix("10", second))
            return self.body(record, [_ointment("A", "10", 1), first], _mix("10", second))

        less = pair(_ointment("B", "15", 2), "20")
        self.assertEqual(self.targets(less), [(1, 2, "exceeds")])
        decision, = [{**d, "decision": "confirmed"} for d in self.decisions(less)]
        self.refused("mix_recheck", lambda: self.update(less, [decision]))
        self.refused("instructions.1.mix_recheck", lambda: self.update(less))

        for label, first, second, expected in (
                ("同量", _ointment("B", "20", 2), {"quantity": _quantity("20")}, []),
                ("増やして同量", _ointment("B", "25", 2), {"quantity": _quantity("25")}, ["equal"]),
                ("単位が違う", _ointment("B", "25", 2), {"quantity": _quantity("20", "mL")}, ["unknown"]),
                ("成分量", _ointment("B", "25", 2), {"quantity": _quantity("20", basis="ingredient")}, ["unknown"]),
                ("比だけ", _ointment("B", "25", 2), {"ratio": "2"}, ["unknown"]),
                ("容器の量と本数", _ointment("B", "25", 2),
                 {"tube_size": _quantity("10", meaning="container"), "tube_count": 2}, ["partial"])):
            with self.subTest(label):
                body = pair(first, second)
                self.assertEqual([c for _, _, c in self.targets(body)], expected)
                if expected:
                    self.assertEqual(self.update(body, self.decisions(body))["version"], 2)

        record = self.save([_ointment("A", "10", 1), _ointment("B", "30", 2)], _mix("10", "20"))
        equal = self.body(record, [_ointment("A", "10", 1), _ointment("B", "20", 2)], _mix("10", "20"))
        self.assertEqual(self.targets(equal), [(1, 2, "equal")])
        self.assertEqual(self.update(equal, self.decisions(equal))["version"], 2)

    def test_reentered_values_reorder_and_site_changes_need_no_recheck(self):
        record = self.save()
        a, b = _ointment("A", "10", 1), _ointment("B", "20", 2)
        for label, body in (
                ("並べ替え", self.body(record, [b, a], _mix("20", "10"))),
                ("部位と容器", self.body(record, [a, b], _mix("10", "20", site="合成部位2", jar=2))),
                ("指示も量も更新", self.body(record, [a, _ointment("B", "25", 2)], _mix("10", "25"))),
                ("一部だけ入れ直し", self.body(record, [a, _ointment("B", "25", 2)], _mix("10", "22")))):
            with self.subTest(label):
                self.assertNotIn("mix_recheck", self.preview(body))
        changed = self.body(record, [a, _ointment("B", "25", 2)], _mix("10", "20", site="合成部位2"))
        self.assertEqual(self.targets(changed), [(1, 2, "partial")])
        self.assertIsNone(self.audited_after_update(self.body(record, [a, b], _mix("10", "20", site="合成部位2"))))

    def audited_after_update(self, body):
        record = self.update(body)
        return self.audited(record)[1]

    def test_old_amounts_cannot_move_to_another_drug(self):
        record = self.save()
        a, b = _ointment("A", "10", 1), _ointment("B", "20", 2)
        for label, drugs, expected in (
                ("同名の別製品", [a, {**b, "drug_code": "690000029"}], [(1, 2, "unknown")]),
                ("別の薬", [a, _ointment("C", "25", 3)], [(1, 2, "unknown")]),
                ("別の薬で少ない", [a, _ointment("C", "15", 3)], [(1, 2, "exceeds")]),
                ("行だけ並べ替え", [b, a], [(1, 1, "unknown"), (1, 2, "exceeds")])):
            with self.subTest(label):
                body = self.body(record, drugs, _mix("10", "20", site="合成部位2"))
                self.assertEqual(self.targets(body), expected)
                self.refused("instructions.1.mix_recheck", lambda: self.update(body))

    def test_rows_of_one_drug_and_two_sided_orders_are_checked_one_by_one(self):
        rows = [_ointment("A", "10", 1), _ointment("A", "10", 1)]
        record = self.save(rows, _mix("10", "10"))
        body = self.body(record, [rows[0], _ointment("A", "15", 1)], _mix("10", "10"))
        self.assertEqual(self.targets(body), [(1, 2, "partial")])

        def side(name, instruction):
            return {**instruction, "value": {**instruction["value"],
                                             "site": {"location": "合成部位", "laterality": name}}}

        left, right = side("left", _mix("5", "10")), side("right", _mix("5", "10"))
        both = self.w.create(DAY, [_ointment("A", "10", 1), _ointment("B", "20", 2)], mixes=MIXES,
                             instructions=[left, right])
        body = self.body(both, [_ointment("A", "10", 1), _ointment("B", "25", 2)], left, right)
        self.assertEqual(self.targets(body), [(1, 2, "partial"), (2, 2, "partial")])
        decisions = self.decisions(body)
        self.refused("instructions.2.mix_recheck", lambda: self.update(body, decisions[:1]))
        self.assertEqual(self.update(body, decisions)["version"], 2)

    def test_registration_does_not_take_the_key_and_clinical_rule_is_unchanged(self):
        values = self.w.values(DAY, [_ointment("A", "10", 1), _ointment("B", "20", 2)], mixes=MIXES,
                               instructions=[_mix("10", "20")])
        self.refused("mix_recheck", lambda: self.preview({"values": values, "mix_recheck": [{}]}))
        request = self.w.request(values)
        self.refused("mix_recheck", lambda: self.w.write("prescription.create", {**request, "mix_recheck": [{}]}))
        record, body = self.raised()
        digest = self.preview(body)["digest"]
        launched = {**body, "actor": self.w.actor, "expected_digest": digest, "mix_recheck": self.decisions(body)}
        saved = homecare_api.write(self.db, "pharmacy/prescription.update", launched, registry=kit.REGISTRY,
                                   allowed=None, actor_context={"staff_id": None, "resident": False, "auth_method": "none"})
        self.assertEqual(saved["record"]["version"], record["version"] + 1)

    def two_mixes(self, first_b="20", second_b="25", sites=("合成部位1", "合成部位2"), partner="C"):
        """混合1は A+B(20g)、混合2は C+B(25g、原料は20gの部分使用)。"""
        drugs = [_in_mix(_ointment("A", "10", 1), 1), _in_mix(_ointment("B", first_b, 2), 1),
                 _in_mix(_ointment(partner, "10", {"A": 1, "C": 3}[partner]), 2),
                 _in_mix(_ointment("B", second_b, 2), 2)]
        orders = [_at(1, ("10", "20"), sites[0], 1), _at(2, ("10", "20"), sites[1], 3)]
        return drugs, orders

    def test_another_mix_of_the_same_drug_is_not_borrowed(self):
        for label, sites, partner in (("混合相手が違う", ("合成部位1", "合成部位2"), "C"),
                                      ("部位だけ違う", ("合成部位1", "合成部位2"), "A")):
            with self.subTest(label):
                drugs, orders = self.two_mixes(sites=sites, partner=partner)
                record = self.w.create(DAY, drugs, mixes=TWO_MIXES, instructions=orders)
                raised, _ = self.two_mixes(first_b="25", sites=sites, partner=partner)
                body = self.body(record, raised, *orders, mixes=TWO_MIXES)
                self.assertEqual(self.targets(body), [(1, 2, "partial")])
                reentered = self.body(record, raised, orders[0], _at(2, ("10", "25"), sites[1], 3), mixes=TWO_MIXES)
                self.assertEqual(self.targets(reentered), [(1, 2, "partial")])
                self.refused("instructions.1.mix_recheck", lambda: self.update(reentered))
                same = self.body(record, drugs, *orders, mixes=TWO_MIXES)
                self.assertNotIn("mix_recheck", self.preview(same))

    def test_only_the_changed_one_of_two_alike_mixes_is_asked(self):
        sites = ("合成部位", "合成部位")
        drugs, orders = self.two_mixes(sites=sites, partner="A")
        record = self.w.create(DAY, drugs, mixes=TWO_MIXES, instructions=orders)
        self.assertNotIn("mix_recheck", self.preview(self.body(record, drugs, *orders, mixes=TWO_MIXES)))
        raised, _ = self.two_mixes(first_b="25", partner="A")
        body = self.body(record, raised, *orders, mixes=TWO_MIXES)
        self.assertEqual(self.targets(body), [(1, 2, "partial")])
        self.refused("instructions.1.mix_recheck", lambda: self.update(body))
        self.assertEqual(self.update(body, self.decisions(body))["version"], 2)
        record = self.w.create(DAY, drugs, mixes=TWO_MIXES, instructions=orders)
        # 2つ目を外して1つ目の量を直した場合も、1つ目は確かめる。
        kept = self.body(record, raised[:2], orders[0], mixes=TWO_MIXES[:1])
        self.assertEqual(self.targets(kept), [(1, 2, "partial")])

    def test_site_fix_in_one_of_two_alike_mixes_needs_no_recheck(self):
        drugs, orders = self.two_mixes(partner="A")
        record = self.w.create(DAY, drugs, mixes=TWO_MIXES, instructions=orders)
        for number in (1, 2):
            fixed = list(orders)
            fixed[number - 1] = _at(number, ("10", "20"), "合成部位3", 2 * number - 1)
            self.assertNotIn("mix_recheck", self.preview(self.body(record, drugs, *fixed, mixes=TWO_MIXES)))

    def pair(self, unit, before, after, component):
        record = self.save([_ointment("A", "10", 1), _ointment("B", before, 2, unit)], _mix("10", component))
        return self.body(record, [_ointment("A", "10", 1), _ointment("B", after, 2, unit)], _mix("10", component))

    def test_only_totals_in_the_prescribed_unit_are_compared(self):
        tubes = {"quantity": _quantity("3", "本", "total"),
                 "tube_size": _quantity("10", meaning="container"), "tube_count": 3}
        sized = {"tube_size": _quantity("10", meaning="container"), "tube_count": 3}
        split = {"quantity": _quantity("30", meaning="total"), "tube_size": _quantity("3", "本", "total")}
        for label, unit, before, after, component, expected in (
                ("本とgの併記で超過", "本", "3", "2", tubes, "exceeds"),
                ("本とgの併記で部分使用", "本", "3", "4", tubes, "partial"),
                ("本数の欄で超過", "本", "3", "2", sized, "exceeds"),
                ("本数の欄で部分使用", "本", "3", "4", sized, "partial"),
                ("gと本の総量で超過", "g", "35", "25", split, "exceeds")):
            with self.subTest(label):
                body = self.pair(unit, before, after, component)
                self.assertEqual(self.targets(body), [(1, 2, expected)])

    def test_potency_amounts_are_not_compared_with_product_totals(self):
        def potency(amount):
            drug = _ointment("B", amount, 2)
            return {**drug, "dosage": {**drug["dosage"], "potency": "2"}}

        for label, before, after in (("力価を増やす", potency("1"), potency("2")),
                                     ("製剤量から力価へ", _ointment("B", "20", 2), potency("20"))):
            with self.subTest(label):
                record = self.save([_ointment("A", "10", 1), before], _mix("10", "20"))
                body = self.body(record, [_ointment("A", "10", 1), after], _mix("10", "20"))
                self.assertEqual(self.targets(body), [(1, 2, "unknown")])
                self.assertEqual(self.update(body, self.decisions(body))["version"], 2)

    def test_an_old_total_left_beside_new_fields_is_still_asked(self):
        record = self.save()
        drugs = [_ointment("A", "10", 1), _ointment("B", "25", 2)]
        tube = {"tube_size": _quantity("10", meaning="container"), "tube_count": 2}
        for label, component, expected in (
                ("チューブ欄を足す", {"quantity": _quantity("20"), **tube}, "partial"),
                ("意味だけ変える", {"quantity": _quantity("20", meaning="total")}, "partial"),
                ("根拠だけ変える", {"quantity": _quantity("20", basis="ingredient")}, "unknown"),
                ("総量をチューブ欄へ移す", tube, "partial")):
            with self.subTest(label):
                body = self.body(record, drugs, _mix("10", component))
                self.assertEqual(self.targets(body), [(1, 2, expected)])

    def test_unchanged_amounts_are_not_asked_again(self):
        drugs, orders = self.two_mixes()
        record = self.w.create(DAY, drugs, mixes=TWO_MIXES, instructions=orders)
        a, b, c, other = drugs
        swapped = [a, b, _in_mix(_ointment("D", "10", 4), 2), other]
        for label, body in (
                ("指示の順を入れ替え", self.body(record, drugs, orders[1], orders[0], mixes=TWO_MIXES)),
                ("別の混合を外す", self.body(record, [a, b], orders[0], mixes=TWO_MIXES[:1])),
                ("混合の中の行を入れ替え", self.body(record, [b, a, other, c], _at(1, ("20", "10"), "合成部位1", 1),
                                               _at(2, ("20", "10"), "合成部位2", 3), mixes=TWO_MIXES)),
                ("部位を直す", self.body(record, drugs, orders[0], _at(2, ("10", "20"), "合成部位3", 3),
                                       mixes=TWO_MIXES)),
                ("混合相手を差し替えて量も入れる", self.body(record, swapped, orders[0],
                                               _at(2, ("8", "20"), "合成部位2", 3), mixes=TWO_MIXES))):
            with self.subTest(label):
                self.assertNotIn("mix_recheck", self.preview(body))
        # 差し替えた薬に前の量が残っていれば、その原料だけを確かめる。
        moved = self.body(record, swapped, *orders, mixes=TWO_MIXES)
        self.assertEqual(self.targets(moved), [(2, 3, "unknown")])

    def test_a_row_cannot_borrow_the_value_of_another_row(self):
        tube = {"tube_size": _quantity("10", meaning="container"), "tube_count": 2}
        for label, amounts, second, after_second in (
                ("同じ値の行", ("20", "25"), "20", "25"),
                ("別の行の1本の量", ("10", "25"), tube, tube)):
            with self.subTest(label):
                rows = [_ointment("A", amounts[0], 1), _ointment("A", amounts[1], 1)]
                first = amounts[0]
                record = self.save(rows, _mix(first, second))
                body = self.body(record, [_ointment("A", "25", 1), rows[1]], _mix(first, after_second))
                self.assertEqual(self.targets(body), [(1, 1, "partial")])
                self.refused("instructions.1.mix_recheck", lambda: self.update(body))

    def test_a_mix_rewritten_to_look_like_another_is_still_asked(self):
        def order(number, first_line, amounts=("10", "20"), site="合成部位1", jar=1):
            placed = _at(number, amounts, site, first_line)
            return {**placed, "value": {**placed["value"], "containers": {"count": jar, "kind": "jar"}}}

        a, b, c = _ointment("A", "10", 1), _ointment("B", "20", 2), _ointment("C", "10", 3)
        more = _ointment("B", "25", 2)

        def saved(first, second):
            drugs = [_in_mix(first[0], 1), _in_mix(first[1], 1), _in_mix(second[0], 2), _in_mix(second[1], 2)]
            orders = [first[2], second[2]]
            return self.w.create(DAY, drugs, mixes=TWO_MIXES, instructions=orders)

        def body(record, first, second=None):
            pairs = [first] + ([second] if second else [])
            drugs = [_in_mix(drug, n) for n, pair in enumerate(pairs, 1) for drug in pair[:2]]
            return self.body(record, drugs, *[pair[2] for pair in pairs], mixes=TWO_MIXES[:len(pairs)])

        old1, old2 = (a, b, order(1, 1)), (c, more, order(2, 3, site="合成部位2"))
        moved = (c, more, order(1, 1))
        for label, second, expected in (
                ("相手を直してもう一方を削除", None, [(1, 1, "unknown"), (1, 2, "partial")]),
                ("相手を直してもう一方も入れ直す", (c, more, order(2, 3, ("10", "25"), "合成部位2")),
                 [(1, 1, "unknown"), (1, 2, "partial")])):
            with self.subTest(label):
                changed = body(saved(old1, old2), moved, second)
                self.assertEqual(self.targets(changed), expected)
                self.refused("instructions.1.mix_recheck", lambda: self.update(changed))
        with self.subTest("容器数まで同じ"):
            first, second = (a, b, order(1, 1)), (a, more, order(2, 3, jar=2))
            changed = body(saved(first, second), (a, more, order(1, 1, jar=2)),
                           (a, more, order(2, 3, ("10", "25"), jar=2)))
            self.assertEqual(self.targets(changed), [(1, 2, "partial")])

    def test_additions_and_reentries_are_not_asked(self):
        record = self.save()
        a, b, c = _ointment("A", "10", 1), _ointment("B", "20", 2), _ointment("C", "10", 3)
        self.assertNotIn("mix_recheck", self.preview(self.body(record, [a, b, c], _mix("10", "20", "10"))))

        def ratio(value):
            return {"ratio": value, "ratio_basis": "mass"}

        record = self.save([a, b], _mix(ratio("1"), ratio("2")))
        more = _ointment("B", "25", 2)
        self.assertNotIn("mix_recheck", self.preview(self.body(record, [a, more], _mix(ratio("1"), ratio("3")))))
        self.assertEqual(self.targets(self.body(record, [a, more], _mix(ratio("1"), ratio("2")))), [(1, 2, "unknown")])

    def test_an_untouched_mix_with_an_old_excess_is_not_asked(self):
        drugs, _ = self.two_mixes(second_b="15", partner="A")
        orders = [_at(n, ("10", "20"), "合成部位", first) for n, first in ((1, 1), (2, 3))]
        record = self.w.create(DAY, drugs, mixes=TWO_MIXES, instructions=orders)
        raised, _ = self.two_mixes(first_b="25", second_b="15", partner="A")
        body = self.body(record, raised, *orders, mixes=TWO_MIXES)
        self.assertEqual(self.targets(body), [(1, 2, "partial")])
        self.assertEqual(self.update(body, self.decisions(body))["version"], 2)

    def test_an_excess_cannot_be_confirmed_with_any_decision(self):
        record = self.save()
        body = self.body(record, [_ointment("A", "10", 1), _ointment("B", "15", 2)], _mix("10", "20"))
        target, = self.preview(body)["mix_recheck"]
        self.assertEqual(target["comparison"], "exceeds")
        for decision in (None, "confirmed", "partial", "exceeds"):
            with self.subTest(decision=decision):
                given = [{**{k: target[k] for k in ("instruction_no", "line_no", "binding")}, "decision": decision}]
                self.refused("mix_recheck", lambda: self.preview({**body, "mix_recheck": given}))
                digest = self.preview(body)["digest"]
                self.refused("mix_recheck", lambda: self.w.write(
                    "prescription.update", {**body, "expected_digest": digest, "mix_recheck": given}))

    def test_a_decision_is_bound_to_the_mix_it_was_shown_with(self):
        record, body = self.raised()
        decisions = self.decisions(body)
        a, b = _ointment("A", "10", 1), _ointment("B", "25", 2)
        for label, changed in (
                ("混合相手が違う", self.body(record, [_ointment("C", "10", 3), b], _mix("10", "20"))),
                ("相手の量が違う", self.body(record, [a, b], _mix("8", "20"))),
                ("部位が違う", self.body(record, [a, b], _mix("10", "20", site="合成部位2")))):
            with self.subTest(label):
                self.assertIn("mix_recheck", self.preview(changed))
                self.refused("mix_recheck", lambda: self.preview({**changed, "mix_recheck": decisions}))
