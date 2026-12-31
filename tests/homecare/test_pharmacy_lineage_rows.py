"""写した行を1行にまとめた場合の系譜を、別の薬の時点コードの有無で比べる（#1749・#1874）。すべて合成。"""
from unittest import TestCase

import test_pharmacy_copied_stop as copied
import test_pharmacy_lineage_changes as lineage
from rx_testkit import line
from test_pharmacy_medication_changes import _drug

FIRST, SECOND = copied.FIRST, copied.SECOND


def _uneven(position, start):
    """時点コードを持つ不均等投与の別の薬。"""
    return line("合成薬X", position, drug_code="690000024", amount="2", portions=["1.5", "0.5"], per_day=2,
                days=28, started_on=start)


def _origin(lines):
    """紙の原指示。時点コードは別の薬Xの行だけが持つ。"""
    rows = []
    for position, row in enumerate(lines, 1):
        dose = row["dosage"]
        rows.append({"origin_key": f"{position}:1", "origin_position": position, "rp_no": position, "seq": 1,
                     "drug_name": row["drug_name"], "drug_code": row["drug_code"], "code_system": row["code_system"],
                     "usage": row["usage"], "form": "1", "per_day": row["per_day"], "days": row["days"],
                     "amount": dose["amount"], "unit": dose["unit"], "portions": dose.get("portions") or [],
                     "portion_codes": ["C1", "C2"] if dose.get("portions") else []})
    return {"lines": rows}


class MergedRows(TestCase):
    setUp = copied.CopiedStop.setUp
    confirm = copied.CopiedStop.confirm
    send = copied.CopiedStop.send
    previous_do = copied.CopiedStop.previous_do
    stop = copied.CopiedStop.stop
    held = lineage.LineageChanges.held
    automatic = lineage.LineageChanges.automatic

    def source(self, coded, second):
        """前回の定期。1行目は朝のA、2行目は second のA、3行目は別の薬X。"""
        lines = [_drug("A", 1, started_on=FIRST), _drug("A", 2, started_on=FIRST, **second),
                 _uneven(3, FIRST) if coded else _drug("X", 3, started_on=FIRST)]
        old = self.w.create(FIRST, lines, **({"paper_origin": _origin(lines)} if coded else {}))
        self.assertEqual(old["lines"][2].get("portion_codes"), ["C1", "C2"] if coded else None)
        self.assertFalse(any(row.get("portion_codes") for row in old["lines"][:2]))
        return self.confirm(old)

    def merged(self, coded, *, slots=("morning", "evening"), second=None, amount="1"):
        """前回Doで1行目を slots に直し、2行目を消して登録する。時点コードがあれば画面と同じく元の行番号を送る。"""
        old = self.source(coded, second or {"slots": ("evening",)})
        row = _drug("A", 1, slots=slots, amount=amount, started_on=SECOND)
        other = dict(old["lines"][2]) if coded else _drug("X", 3, started_on=SECOND)
        other.update(rp_no=2, started_on=SECOND)
        other.pop("ended_on", None)
        other.pop("portion_codes", None)
        current = self.previous_do(old, SECOND, [row, other], **({"copy_row_ids": [1, 3]} if coded else {}))
        self.assertEqual(self.held(current), [])
        return old, current

    def test_each_source_row_holds_only_its_timing_with_or_without_another_drugs_codes(self):
        for coded in (False, True):
            for position, expected in ((2, ["evening"]), (1, ["morning"])):
                with self.subTest(coded=coded, stopped=position):
                    self.setUp()
                    old, current = self.merged(coded)
                    self.stop(old, position=position)
                    self.assertEqual(self.held(current), expected)

    def test_the_automatic_start_date_sees_the_stop_of_the_removed_row(self):
        for coded in (False, True):
            with self.subTest(coded=coded):
                self.setUp()
                old, current = self.merged(coded)
                current = self.confirm(current)
                lines = [_drug("A", 1, slots=("morning", "evening")), dict(current["lines"][1])]
                for name in ("started_on", "ended_on", "portion_codes"):
                    lines[1].pop(name, None)
                decisions = self.automatic(current, "2027-01-29", lines, **({"copy_row_ids": [1, 2]} if coded else {}))
                before = decisions()
                self.assertTrue(before[0], before)
                self.stop(old, position=2)
                self.assertFalse(decisions()[0])

    def test_a_timing_moved_off_the_declared_row_keeps_that_row(self):
        for position in (1, 2):
            with self.subTest(stopped=position):
                self.setUp()
                old, current = self.merged(True, slots=("evening",))
                self.stop(old, position=position)
                self.assertEqual(self.held(current), ["evening"])

    def test_the_declared_row_chooses_between_rows_of_the_same_timing(self):
        for position, expected in ((1, ["morning"]), (2, [])):
            with self.subTest(stopped=position):
                self.setUp()
                old, current = self.merged(True, slots=("morning",), second={"amount": "2"}, amount="3")
                self.stop(old, position=position)
                self.assertEqual(self.held(current), expected)

    def copied_rows(self, old, rows, positions):
        """時点コードのある前回分から、行と元の番号を指定して前回Doする。"""
        other = dict(old["lines"][2], rp_no=len(rows) + 1, started_on=SECOND)
        other.pop("ended_on", None)
        other.pop("portion_codes", None)
        return self.previous_do(old, SECOND, [*rows, other], copy_row_ids=[*positions, 3])

    def held_rows(self, rx):
        item, = [row for row in self.w.regular(copied.NEXT) if row["prescription_id"] == rx["prescription_id"]]
        return [[check["timing"] for check in row["checks"] if "continuation_unknown" in check["reasons"]]
                for row in item["rows"][:-1]]

    def test_both_rows_of_the_drug_kept_are_not_supplemented(self):
        for position, expected in ((2, [[], ["evening"]]), (1, [["morning", "evening"], []])):
            with self.subTest(stopped=position):
                self.setUp()
                old = self.source(True, {"slots": ("evening",)})
                current = self.copied_rows(old, [_drug("A", 1, slots=("morning", "evening"), started_on=SECOND),
                                                 _drug("A", 2, slots=("evening",), started_on=SECOND)], [1, 2])
                self.stop(old, position=position)
                self.assertEqual(self.held_rows(current), expected)

    def test_a_removed_row_is_not_pulled_in_without_its_timing_or_by_a_typed_row(self):
        for declared, position in ((1, 2), (None, 1), (None, 2)):
            with self.subTest(declared=declared, stopped=position):
                self.setUp()
                old = self.source(True, {"slots": ("evening",)})
                slots = ("morning",) if declared else ("morning", "evening")
                current = self.copied_rows(old, [_drug("A", 1, slots=slots, started_on=SECOND)], [declared])
                self.stop(old, position=position)
                self.assertEqual(self.held_rows(current), [[]])
