"""印のない処方の登録後に中止・休薬・切替が届いた場合の、次回の参考表示と実際の複製。

合成処方と一時DBだけを使う。前回Do・定期の複製は公開APIの確認と登録を通す。実行者は
常駐ログインの職員一人。A+Bは同じ処方元(合成診療所・合成内科)、Bを止める指示は
11-10の臨時処方で記録する。
``onetime_carry`` は包装の案だけを表し、薬を続けてよいかの判定ではない。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
from homecare_store import Conflict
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

    def later_change(self, relation, institution="合成別院"):
        """A+Bの一包を印なしで2回登録した後、臨時処方でBだけを止める。"""
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        first = self.w.create(FIRST, _lines(FIRST), prep_groups=ONE_PACK)
        partner, = self.w.regular(SECOND)
        values = self.w.values(SECOND, _lines(SECOND), prep_groups=ONE_PACK, copied_from=first["prescription_id"])
        second = self.w.write("prescription.create", self.w.request(
            values, expected_source_version=partner["version"], expected_previous_key=partner["source_key"]))["record"]
        self.assertNotIn("onetime", second)
        self.w.create(LATE, _lines(LATE, names="C"), kind="temporary", institution=institution,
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

    def copy_all(self, source, day, route, *, started_on=None):
        """画面の全行複製と同じ本文。``previous_do`` だけが前回Doの鍵を持つ。"""
        lines = [{k: v for k, v in line.items() if k != "started_on"} for line in _lines(day)]
        if started_on:
            lines = [dict(line, started_on=started_on) for line in lines]
        values = self.w.values(day, lines, prep_groups=ONE_PACK, copied_from=source["prescription_id"])
        body = {"values": values, "expected_source_version": source["version"]}
        if route == "previous_do":
            candidate, = self.w.regular(day)
            body["expected_previous_key"] = candidate["source_key"]
        return body

    def candidate(self, on, source):
        item, = self.w.regular(on)
        self.assertEqual(item["prescription_id"], source["prescription_id"])
        rows = {row["position"]: (row["status"], {(c["timing"], c["status"], tuple(c["reasons"]))
                                                 for c in row["checks"]}) for row in item["rows"]}
        return item["positions"], rows

    def test_a_full_copy_does_not_revive_the_stopped_line_as_a_regular_candidate(self):
        eligible = ("eligible", {(time, "eligible", ()) for time in ("morning", "evening")})
        held = ("review", {(time, "review", ("continuation_unknown",)) for time in ("morning", "evening")})
        for relation in RELATIONS:
            for route in ("previous_do", "history"):
                for institution in ("合成別院", "合成診療所"):
                    with self.subTest(relation=relation, route=route, institution=institution):
                        second, _ = self.later_change(relation, institution)
                        if route == "previous_do" and institution == "合成診療所":
                            # 同じ処方元の臨時が最新になるため、前回の定期は前回Doで選べない。
                            with self.assertRaisesRegex(Conflict, "version_conflict"):
                                self.preview(self.copy_all(second, THIRD, route))
                            continue
                        third = self.register(self.copy_all(second, THIRD, route))
                        self.assertEqual(self.candidate("2027-01-04", third), ([1], {1: eligible, 2: held}))
                        # もう一度全行を写しても、系譜を辿って B の確認を引き継ぐ。
                        fourth = self.register(self.copy_all(third, "2027-01-04", route))
                        self.assertEqual(self.candidate("2027-02-01", fourth), ([1], {1: eligible, 2: held}))

    def test_typing_the_same_drugs_by_hand_is_a_separate_prescription(self):
        for relation in RELATIONS:
            with self.subTest(relation=relation):
                self.later_change(relation)
                third = self.w.create(THIRD, _lines(THIRD), prep_groups=ONE_PACK)
                positions, rows = self.candidate("2027-01-04", third)
                self.assertEqual(positions, [1, 2])
                self.assertEqual({status for status, _ in rows.values()}, {"eligible"})

    def test_the_outlook_of_the_next_copy_keeps_warning_about_the_stopped_line(self):
        for relation in RELATIONS:
            for route in ("previous_do", "history"):
                with self.subTest(relation=relation, route=route):
                    second, _ = self.later_change(relation)
                    third = self.register(self.copy_all(second, THIRD, route))
                    # 登録した版を開き直すと、直前の写し元を照合して B は要確認になる。
                    _, _, reopened = self.preview({"values": {}, "id": third["prescription_id"],
                                                   "expected_version": third["version"]})
                    self.assertIn("medication_change_recheck", reopened[2])
                    _, _, reasons = self.preview(
                        self.copy_all(third, "2027-01-04", route, started_on="2027-01-04"))
                    self.assertNotIn("medication_change_recheck", reasons[1])
                    # 同じ時点の定期候補は B を保留する(上の試験)。試算も同じく要確認にする。
                    self.assertIn("medication_change_recheck", reasons[2])
