"""印のない処方の登録後に中止・休薬・切替が届いた場合の、次回の参考表示と実際の複製。

合成処方と一時DBだけを使う。前回Do・定期の複製は公開APIの確認と登録を通す。
``onetime_carry`` は包装の案だけを表し、薬を続けてよいかの判定ではない。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _item, _ref, _world
from test_pharmacy_onetime_store import FIRST, ONE_PACK, SECOND, THIRD, _lines

LATE = "2026-11-10"
RELATIONS = ("stop", "hold", "switch")


class UnmarkedCopyAfterLaterChange(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def later_change(self, relation):
        """A+Bの一包を印なしで2回登録した後、別の臨時処方でBだけを止める。"""
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        first = self.w.create(FIRST, _lines(FIRST), prep_groups=ONE_PACK)
        partner, = self.w.regular(SECOND)
        values = self.w.values(SECOND, _lines(SECOND), prep_groups=ONE_PACK, copied_from=first["prescription_id"])
        second = self.w.write("prescription.create", self.w.request(
            values, expected_source_version=partner["version"], expected_previous_key=partner["source_key"]))["record"]
        self.assertNotIn("onetime", second)
        self.w.create(LATE, _lines(LATE, names="C"), kind="temporary", institution="合成別院",
                      changes=[_item(relation, start=LATE, previous=_ref(second, 2),
                                     **({"role": "new"} if relation == "switch" else {}))])
        regular, = self.w.regular(THIRD)
        self.assertEqual((regular["prescription_id"], regular["positions"]), (second["prescription_id"], [1]))
        return second, regular

    def preview(self, body):
        before = self.db.total_changes
        shown = self.w.write("prescription.preview", dict(body, next_regular_outlook=True))
        self.assertEqual(self.db.total_changes, before)
        outlook = shown.pop("next_regular_outlook")
        self.assertEqual(outlook["status"], "ready")
        reasons = {}
        for row in outlook["details"]:
            reasons.setdefault(row["position"], set()).update(row["reasons"])
        return shown, {row["text"] for row in outlook["current"]}, reasons

    def register(self, body):
        return self.w.write("prescription.create", self.w.request(**body))["record"]

    def saved(self, record):
        rx = prescriptions.prescription(self.db, record["prescription_id"])
        return ([(line["drug_name"], line.get("started_on"), line.get("ended_on"), line["days"]) for line in rx["lines"]],
                [group["positions"] for group in rx["prep_groups"]])

    def test_full_copies_hold_the_outlook_but_still_register_every_line(self):
        for relation in RELATIONS:
            for route in ("previous_do", "history"):
                with self.subTest(relation=relation, route=route):
                    second, regular = self.later_change(relation)
                    original = prescriptions.prescription(self.db, second["prescription_id"])
                    # 画面の「前回Do（全行）」と同じく、開始日と終了日は写さない。
                    lines = [{k: v for k, v in line.items() if k != "started_on"} for line in _lines(THIRD)]
                    values = self.w.values(THIRD, lines, prep_groups=ONE_PACK, copied_from=second["prescription_id"])
                    body = {"values": values, "expected_source_version": second["version"]}
                    if route == "previous_do":
                        body["expected_previous_key"] = regular["source_key"]
                    shown, texts, reasons = self.preview(body)
                    # 包装の案は通常の引き継ぎのまま。薬の要確認は試算の側だけに出る。
                    self.assertEqual(shown.get("onetime_carry"),
                                     {"action": "carry"} if route == "previous_do" else None)
                    self.assertEqual(texts, {"今回の朝は一包化。次回は要確認", "今回の夕は一包化。次回は要確認"})
                    self.assertIn("copack_member_departed", reasons[1])
                    self.assertNotIn("medication_change_recheck", reasons[1])
                    self.assertIn("medication_change_recheck", reasons[2])
                    third = self.register(body)
                    self.assertEqual(third["copy_origin"]["kind"], route)
                    self.assertEqual(self.saved(third),
                                     ([("合成薬A", None, None, 28), ("合成薬B", None, None, 28)], [[1, 2]]))
                    self.assertEqual(prescriptions.prescription(self.db, second["prescription_id"]), original)

    def test_regular_copy_leaves_out_the_stopped_line_and_keeps_its_packing_partner_a_candidate(self):
        for relation in RELATIONS:
            with self.subTest(relation=relation):
                second, regular = self.later_change(relation)
                values = self.w.values(THIRD, _lines(THIRD, names="A"), copied_from=second["prescription_id"])
                values["regular_copy"] = {"on": THIRD, "through": THIRD, "revision": regular["revision"],
                                          "positions": [1]}
                body = {"values": values, "expected_source_version": second["version"],
                        "expected_previous_key": regular["source_key"]}
                shown, texts, reasons = self.preview(body)
                self.assertEqual(shown["onetime_carry"], {"action": "carry"})
                self.assertEqual(texts, {f"今回の{time}は包装指定なし。次回は同じ構成なら包装指定なしが候補"
                                         for time in ("朝", "夕")})
                self.assertEqual(set(reasons), {1})
                self.assertIn("same_composition_candidate", reasons[1])
                self.assertNotIn("medication_change_recheck", reasons[1])
                third = self.register(body)
                self.assertEqual(self.saved(third), ([("合成薬A", THIRD, None, 28)], []))
                after, = self.w.regular("2027-01-04")
                self.assertEqual((after["prescription_id"], after["positions"]), (third["prescription_id"], [1]))
