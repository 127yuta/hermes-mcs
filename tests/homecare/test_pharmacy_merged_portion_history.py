"""前回Doの系譜を、写し元の取消と、行をまとめて服用時点を移した後の中止について確かめる（#1749・#1874）。すべて合成。

時点コードのある別の薬Xが処方にある場合は、画面と同じく元の行番号を送る。実行者は常駐ログインの職員一人。
"""
from unittest import TestCase

import pharmacy_prescriptions as prescriptions
import test_pharmacy_copied_stop as copied
import test_pharmacy_lineage_changes as lineage
import test_pharmacy_lineage_rows as lineage_rows
from test_pharmacy_medication_changes import _drug, _item, _ref

FIRST, SECOND, NEXT = copied.FIRST, copied.SECOND, copied.NEXT


class MergedPortionHistory(TestCase):
    setUp = copied.CopiedStop.setUp
    confirm = copied.CopiedStop.confirm
    send = copied.CopiedStop.send
    previous_do = copied.CopiedStop.previous_do
    stop = copied.CopiedStop.stop
    source = lineage_rows.MergedRows.source
    merged = lineage_rows.MergedRows.merged
    held = lineage.LineageChanges.held

    def rows(self, rx):
        """次の定期候補の行番号と、行ごとの (薬, 継続未確認の時点)。"""
        item, = [row for row in self.w.regular(NEXT) if row["prescription_id"] == rx["prescription_id"]]
        return item["positions"], [
            (row["line"]["drug_name"],
             [check["timing"] for check in row["checks"] if "continuation_unknown" in check["reasons"]])
            for row in item["rows"]]

    def test_a_wrong_patient_source_holds_every_copied_row_whatever_else_is_stopped(self):
        for relation in ("stop", "hold"):
            with self.subTest(relation=relation):
                self.setUp()
                old = self.source(True, {"slots": ("evening",)})
                other = dict(old["lines"][2], started_on=SECOND)
                for name in ("ended_on", "portion_codes"):
                    other.pop(name, None)
                # 4行目は写さずに足した薬。番号は None で送る。
                current = self.previous_do(old, SECOND, [
                    _drug("A", 1, started_on=SECOND), _drug("A", 2, slots=("evening",), started_on=SECOND),
                    other, _drug("D", 4, started_on=SECOND)], copy_row_ids=[1, 2, 3, None])
                positions, rows = self.rows(current)
                self.assertEqual(positions, [1, 2, 4])
                self.assertEqual([held for _, held in rows], [[], [], [], []])

                old = prescriptions.prescription(self.db, old["prescription_id"])
                self.w.write("prescription.void", {"id": old["prescription_id"], "expected_version": old["version"],
                                                   "kind": "wrong_patient"})
                voided = self.rows(current)
                self.assertEqual(voided[1][:3], [("合成薬A", ["morning"]), ("合成薬A", ["evening"]),
                                                 ("合成薬X", ["unknown"])])
                # 写し元とつながらない別の処方の別薬への指示は、保留の範囲を変えない。
                unrelated = self.w.create(FIRST, [_drug("Z")], institution="合成別院二")
                self.w.create(copied.STOPPED_ON, [_drug("C", days=3)], institution="合成別院",
                              changes=[_item(relation, start=copied.STARTS_ON, previous=_ref(unrelated))])
                self.assertEqual(self.rows(current), voided)

    def test_a_stop_of_the_removed_evening_row_reaches_the_timing_it_was_moved_to(self):
        """朝の番号を残して朝+眠前(または眠前)に直し、夕の行を消す。番号のない同じ編集では保留になる。"""
        for numbered in (False, True):
            for slots in (("morning", "bedtime"), ("bedtime",)):
                with self.subTest(numbered=numbered, slots=slots):
                    self.setUp()
                    # 番号の有無は、別の薬Xの時点コードの有無で画面と同じように決まる。
                    old, current = self.merged(numbered, slots=slots)
                    self.stop(old, position=2)
                    _, ((_, held), (_, other)) = self.rows(current)
                    self.assertEqual(other, [])
                    self.assertEqual(held, ["bedtime"])
