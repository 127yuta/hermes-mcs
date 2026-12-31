"""#1735 J05。処方量を直したのに外用混合の原料が前の量のまま保存されないことを、公開APIで確かめる。

合成の一時DBだけを使う。画面とログインの流れは対象外。
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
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


class TopicalRecheck(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "recheck.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def save(self, drugs=None, instruction=None):
        drugs = drugs or [_ointment("A", "10", 1), _ointment("B", "20", 2)]
        instructions = [instruction or _mix("10", "20")]
        return self.w.create(DAY, drugs, mixes=MIXES, instructions=instructions)

    def body(self, record, drugs, *instructions, **extra):
        values = {"lines": drugs, "mixes": MIXES, "prep_groups": [], "instructions": list(instructions)}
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
