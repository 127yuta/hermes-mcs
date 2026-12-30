"""#1754 指示の付いた行を並べ替える訂正と、服用期間の確定。すべて合成。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _drug, _item, _ref, _world

DAY = "2027-01-04"


def _line(key, rp, **extra):
    return _drug(key, rp, days=14, started_on=DAY, ended_on="2027-01-17", one_pack=None, **extra)


class PeriodReorder(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "reorder.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def confirmed(self, keys="ABCD", *, edit=None):
        """前回の A を今回の B が置換し、C は D に代わる臨時。指示は前回と今回の両方の行を指す。"""
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        old = self.w.create("2026-12-07", [_drug("A"), _drug("B", 2)])
        lines = [_line(key, n) for n, key in enumerate(keys, 1)]
        if edit:
            edit(lines)
        changes = [_item("replace", role="new", position=2, previous=_ref(old, 1), start=DAY, ends_on="2027-01-17"),
                   _item("replace", role="temporary", position=3, previous={"position": 4}, start=DAY,
                         ends_on="2027-01-10")]
        rx = self.w.create(DAY, lines, changes=changes)
        rx = self.w.write("prescription.confirm-periods", {
            "id": rx["prescription_id"], "expected_version": rx["version"]})["record"]
        rx = prescriptions.prescription(self.db, rx["prescription_id"])
        self.assertIsNotNone(rx["period_confirmed_at"])
        return old, rx

    def correct(self, rx, order, *, changes=None, note="", edit=None, withdraw=()):
        """order は訂正後の各行に置く元の行番号。指示の番号は、指定がなければ同じ行を追う。

        指す行や内容が変わる指示は、画面と同じく撤回して入れ直す(withdraw は指示の番号)。"""
        lines = [{k: v for k, v in rx["lines"][n - 1].items() if k in prescriptions.LINE_FIELDS} | {"rp_no": i}
                 for i, n in enumerate(order, 1)]
        if edit:
            edit(lines)
        if changes is None:
            moved = {was: now for now, was in enumerate(order, 1)}
            changes = [dict(item, position=moved[item["position"]]) for item in rx["medication_changes"]]
            for item in changes:
                if "prescription_id" not in item["previous"]:
                    item["previous"] = {"position": moved[item["previous"]["position"]]}
        fields = dict(lines=lines, medication_changes=changes, prep_groups=[], mixes=[], note=note)
        if withdraw:
            fields["medication_withdrawals"] = [{"number": n, "reason": "correction"} for n in withdraw]
        view = self.w.write("prescription.preview", {
            "values": fields, "id": rx["prescription_id"], "expected_version": rx["version"]})
        self.w.update(rx, **fields)
        saved = prescriptions.prescription(self.db, rx["prescription_id"])
        kept = view["period_confirmation_kept"]
        self.assertEqual((saved["version"], saved["period_confirmed_by"], saved["period_confirmed_at"]),
                         (rx["version"] + 1, *((rx["period_confirmed_by"], rx["period_confirmed_at"]) if kept
                                               else (None, None))))
        return kept

    def test_moving_instructed_lines_keeps_the_confirmation(self):
        for label, order, note in (("same", [1, 2, 3, 4], ""), ("note", [1, 2, 3, 4], "合成の注記"),
                                   ("B_and_C", [1, 3, 2, 4], ""), ("all", [4, 3, 2, 1], "合成の注記"),
                                   ("local_previous", [4, 2, 3, 1], "")):
            with self.subTest(label):
                _, rx = self.confirmed()
                self.assertTrue(self.correct(rx, order, note=note))

    def test_a_changed_instruction_or_target_drops_the_confirmation(self):
        def dose(lines):
            moved, = [line for line in lines if line["drug_name"] == "合成薬B"]
            moved.update(dosage=dict(moved["dosage"], amount="2"), daily_quantity=2.0)

        with self.subTest("moved_and_redosed"):
            _, rx = self.confirmed()
            self.assertFalse(self.correct(rx, [1, 3, 2, 4], edit=dose, withdraw=(1,)))
        with self.subTest("instruction_period"):
            _, rx = self.confirmed()
            first, second = rx["medication_changes"]
            self.assertFalse(self.correct(rx, [1, 2, 3, 4], changes=[dict(first, ends_on="2027-01-16"), second],
                                          withdraw=(1,)))
        with self.subTest("same_numbers_now_point_to_other_drugs"):
            _, rx = self.confirmed()
            self.assertFalse(self.correct(rx, [1, 3, 2, 4], changes=rx["medication_changes"], withdraw=(1, 2)))
        with self.subTest("local_previous_now_points_to_another_drug"):
            _, rx = self.confirmed()
            self.assertFalse(self.correct(rx, [4, 2, 3, 1], changes=rx["medication_changes"], withdraw=(2,)))
        with self.subTest("another_row_of_the_other_prescription"):
            old, rx = self.confirmed()
            first, second = rx["medication_changes"]
            self.assertFalse(self.correct(rx, [1, 2, 3, 4], changes=[dict(first, previous=_ref(old, 2)), second],
                                          withdraw=(1,)))

    def test_an_unmoved_single_drug_keeps_the_existing_dose_correction_rule(self):
        _, rx = self.confirmed()

        def dose(lines):
            lines[1].update(dosage=dict(lines[1]["dosage"], amount="2"), daily_quantity=2.0)

        self.assertTrue(self.correct(rx, [1, 2, 3, 4], edit=dose, withdraw=(1,)))

    def test_identical_rows_of_one_drug_are_not_renumbered(self):
        _, rx = self.confirmed("ABCB")
        self.assertTrue(self.correct(rx, [1, 2, 3, 4], note="合成の注記"))
        _, rx = self.confirmed("ABCB")
        self.assertFalse(self.correct(rx, [1, 4, 3, 2], withdraw=(1, 2)))

    def test_the_same_name_is_told_apart_by_the_product_code(self):
        """2行目と4行目は同じ名前。指示は2行目(今回の対象)と4行目(同じ処方の参照元)を指す。"""
        def namesake(lines):
            lines[3]["drug_name"] = lines[1]["drug_name"]

        def dose(lines):
            lines[1].update(dosage=dict(lines[1]["dosage"], amount="2"), daily_quantity=2.0)

        with self.subTest("corrected_in_place"):
            _, rx = self.confirmed(edit=namesake)
            self.assertTrue(self.correct(rx, [1, 2, 3, 4], edit=dose, withdraw=(1,)))
        with self.subTest("moved_and_redosed"):
            _, rx = self.confirmed(edit=namesake)

            def moved_dose(lines):
                lines[2].update(dosage=dict(lines[2]["dosage"], amount="2"), daily_quantity=2.0)

            self.assertFalse(self.correct(rx, [1, 3, 2, 4], edit=moved_dose, withdraw=(1,)))
        with self.subTest("same_number_now_another_product"):
            _, rx = self.confirmed(edit=namesake)
            self.assertFalse(self.correct(rx, [1, 4, 3, 2], changes=rx["medication_changes"], withdraw=(1, 2)))

    def test_a_legacy_namesake_without_a_product_code_is_not_told_apart(self):
        """コードのない行は現行の API では登録できないので、保存済みの形を作って比較だけを確かめる。"""
        _, rx = self.confirmed()
        for code, system, expected in (("690000004", "mhlw_medicine", True), ("", "", False)):
            with self.subTest(code=code):
                before = deepcopy(rx)
                before["lines"][3].update(drug_name=before["lines"][1]["drug_name"], drug_code=code,
                                          code_system=system)
                lines = deepcopy(before["lines"])
                lines[1]["dosage"]["amount"] = "2"
                self.assertEqual(prescriptions._same_medication_changes(before, lines, before["medication_changes"]),
                                 expected)

    def test_one_product_on_two_rows_is_not_followed_through_a_correction_in_place(self):
        def shorter(lines):
            lines[3].update(days=7, ended_on="2027-01-10")

        def dose(lines):
            lines[1].update(dosage=dict(lines[1]["dosage"], amount="2"), daily_quantity=2.0)

        _, rx = self.confirmed("ABCB", edit=shorter)
        self.assertFalse(self.correct(rx, [1, 2, 3, 4], edit=dose, withdraw=(1,)))
