"""#1876 画面で一部の変更を別の指示へ結び付けないための識別情報を確認する。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_testkit as kit
from rx_testkit import line
from test_pharmacy_medication_changes import _drug, _world


def _cream(mark):
    return line("合成外用薬", form="3", unit="g", drug_code="690000011", mixing=mark)


def _mix(note, number=1):
    return {"kind": "mixing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": [{"scope": "line", "number": number}],
            "value": {"method": "compound", "mix_scope": "single_agent", "note": note}}


class EntryMethods(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def preview(self, body):
        writes, original = self.db.total_changes, deepcopy(body)
        plain = self.w.write("prescription.preview", body)
        result = self.w.write("prescription.preview", dict(body, entry_summary=True))
        self.assertEqual((body, self.db.total_changes), (original, writes))
        self.assertEqual(result["digest"], plain["digest"])
        self.assertNotIn("standalone_preparation_comparison", plain)
        for item in plain.get("instruction_comparison", {}).get("items", []):
            self.assertNotIn("current_number", item)
            self.assertNotIn("previous_number", item)
        return result

    def test_standalone_mark_and_mixing_supplement_can_change_together_or_separately(self):
        self.w.create("2026-12-01", [_cream(True)], instructions=[_mix("合成指示甲")])
        for mark, note in ((False, "合成指示乙"), (True, "合成指示乙"), (False, "合成指示甲")):
            with self.subTest(mark=mark, note=note):
                values = self.w.values("2026-12-08", [_cream(mark)], instructions=[_mix(note)])
                result = self.preview(dict(values=values))
                self.assertEqual(result["entry_summary"]["dispensing"]["changed_count"], 1)
                entry = result["entry_summary"]
                expected = set()
                if not mark:
                    expected.add("standalone_preparation_comparison")
                if note.endswith("乙"):
                    expected.add("instruction_comparison")
                groups = entry["grouped_changes"]["groups"]
                self.assertEqual({(g["comparison_item"]["collection"], g["comparison_item"]["number"])
                                  for g in groups}, {(k, 1) for k in expected})
                self.assertTrue(all(g["instruction_ref"] is None and not g["proved"] for g in groups))
                self.assertEqual(entry["change_summary"]["affected_drug_count"], 1)
                for rows in (groups, entry["change_references"], entry["change_navigation"]["reasons"]):
                    self.assertEqual(len(rows), len(expected))
                    self.assertEqual(len({r["group_key"] for r in rows}), len(expected))
                item, = result["instruction_comparison"]["items"]
                self.assertEqual((item["kind"], item["current_number"], item["previous_number"]), ("mixing", 1, 1))
                self.assertEqual(item["status"], "different" if note.endswith("乙") else "same")
                if not mark:
                    self.assertEqual(result["standalone_preparation_comparison"]["items"], [
                        {"kind": "mixing", "status": "different", "before": True, "after": False,
                         "previous_positions": [1], "current_positions": [1]}])
                else:
                    self.assertNotIn("standalone_preparation_comparison", result)

    def test_removed_exclusion_keeps_before_and_after_with_row_pair(self):
        self.w.create("2026-12-01", [_drug("A", pack_exclusion="preference"), _drug("B")])
        result = self.preview(dict(values=self.w.values("2026-12-08", [_drug("B"), _drug("A")])))
        self.assertIn([1, 2], result["line_pairs"])
        mark, = [m for m in result["marks"]["lines"] if m["position"] == 2]
        item, = [f for f in mark["fields"] if f["key"] == "pack_exclusion"]
        self.assertEqual((item["before"], item["after"]), ("本人や家族の希望", "（空）"))

    def test_two_instructions_follow_their_drugs_when_the_draft_order_changes(self):
        def cream(code, rp):
            return dict(_cream(False), drug_name="合成薬" + code, drug_code="69000001" + code, rp_no=rp)

        self.w.create("2026-12-01", [cream("1", 1), cream("2", 2)], instructions=[_mix("合成甲"), _mix("合成乙", 2)])
        values = self.w.values("2026-12-08", [cream("2", 1), cream("1", 2)],
                               instructions=[_mix("合成乙の変更"), _mix("合成甲", 2)])
        compared = self.preview(dict(values=values))["instruction_comparison"]["items"]
        self.assertEqual([(row["previous_number"], row["current_number"], row["current_positions"], row["status"])
                          for row in compared], [(2, 1, [1], "different"), (1, 2, [2], "same")])

    def test_added_and_removed_instructions_do_not_invent_a_number_on_the_other_side(self):
        old = self.w.create("2026-12-01", [_cream(False)])
        values = self.w.values("2026-12-08", [_cream(False)], instructions=[_mix("合成指示甲")])
        added, = self.preview(dict(values=values))["instruction_comparison"]["items"]
        self.assertEqual((added["previous_number"], added["current_number"]), (None, 1))
        self.w.update(old, instructions=values["instructions"])
        record = self.w.create("2026-12-08", [_cream(False)])
        edit = dict(id=record["prescription_id"], expected_version=record["version"], values={"note": "合成の訂正"})
        removed, = self.preview(edit)["instruction_comparison"]["items"]
        self.assertEqual((removed["previous_number"], removed["current_number"]), (1, None))
