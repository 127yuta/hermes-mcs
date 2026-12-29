"""合成処方の221の内訳と時点を、登録前の比較・履歴・写しで照合する。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, staff_and_patient
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_drug_timeline as timeline
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products as products
from rx_testkit import line

BEFORE = "1.5錠（時点コード C1）・0.5錠（時点コード C2）"
AFTER = "1.5錠（時点コード C2）・0.5錠（時点コード C1）"
CHANGE = f"変更 合成薬A（不均等 {BEFORE} → {AFTER}）"


def _row(**fields):
    return line(amount="2", portions=["1.5", "0.5"], per_day=2, days=7, **fields)


def _origin(codes):
    return {"lines": [{"drug_name": "合成薬A", "drug_code": "690000001", "code_system": "mhlw_medicine",
                       "rp_no": 1, "usage": "合成用法", "form": "1", "per_day": 2, "days": 7,
                       "amount": "2", "unit": "錠", "portions": ["1.5", "0.5"], "portion_codes": codes}]}


class TestPortionCompare(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(products, "_lookup", lambda codes: {}))
        self.enterContext(patch.object(copying, "generic_resolver", lambda: None))
        self.db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        self.actor, self.pid = staff_and_patient(self.db)

    def register(self, day, codes, *, extra=(), **fields):
        values = {"patient_id": self.pid, "institution": "合成診療所", "issued_on": f"2026-12-{day}",
                  "prescription_kind": "regular", "lines": [*extra, _row()], **fields}
        if codes:
            values["paper_origin"] = _origin(codes)
        shown = self.preview(values)
        rx = prescriptions.create(self.db, values, actor=self.actor, expected_digest=shown["digest"])
        return shown, rx

    def preview(self, values, **request):
        return pharmacy_api.write(self.db, "prescription.preview", {"values": values, **request},
                                  actor=self.actor, registry=REGISTRY)

    def copy(self, key, fmt):
        info = pharmacy_api.read(self.db, "prescription-copy", {"id": str(key), "format": fmt})
        self.assertNotIn("text", info)
        body = {"id": key, "format": fmt, "expected_digest": info["digest"]}
        result = pharmacy_api.write(self.db, "prescription.copy-text", body, actor=self.actor, registry=REGISTRY)
        return result["record"]["text"]

    def test_only_timing_changes_in_review_history_and_copy(self):
        _, old = self.register(17, ["C1", "C2"])
        shown, current = self.register(24, ["C2", "C1"])
        self.assertEqual(shown["previous"]["prescription_id"], old["prescription_id"])
        self.assertEqual(shown["differences"], [CHANGE])
        self.assertEqual(shown["marks"]["lines"], [
            {"position": 1, "previous_position": 1, "state": "changed", "fields": [
                {"key": "portions", "label": "不均等", "before": BEFORE, "after": AFTER}]}])
        self.assertEqual(copying.diff_lines(current, copying.select_comparison(self.db, current))[1:], [CHANGE])
        sheet = pharmacy_api.read(self.db, "previsit-sheet", {"patient": str(self.pid), "part": "prescription_diff"},
                                  registry=REGISTRY)["sheet"]["prescription_diff"]
        self.assertEqual((sheet["state"], sheet["items"]), ("ok", [CHANGE]))
        key = current["prescription_id"]
        self.assertEqual(self.copy(key, "diff").splitlines()[2:], [CHANGE])
        for text in (self.copy(key, "full"), self.copy(key, "line"), "\n".join(copying.document_lines(current))):
            self.assertEqual(text.count(AFTER), 1)
            self.assertNotIn(BEFORE, text)
            self.assertNotIn("690000001", text)

    def test_legacy_correction_uses_each_editions_own_unambiguous_slots_without_rewriting_rows(self):
        for day in (17, 24):
            _, rx = self.register(day, None)
            key = rx["prescription_id"]
            with transaction(self.db):
                paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, _origin(["C1", "C2"]))
        earlier = prescriptions.prescription(self.db, key)
        edit = {"paper_origin": _origin(["C2", "C1"])}
        shown = self.preview(edit, id=key, expected_version=1)
        self.assertEqual(shown["differences"], [CHANGE])
        updated = prescriptions.update(self.db, key, edit, actor=self.actor, expected_version=1,
                                       expected_digest=shown["digest"])
        self.assertEqual(earlier["lines"], updated["lines"])
        self.assertNotIn("portion_codes", updated["lines"][0])
        self.assertIn(BEFORE, copying.line_text(earlier, 1))
        self.assertIn(AFTER, self.copy(key, "line"))
        self.assertEqual(self.copy(key, "diff").splitlines()[2:], [CHANGE])
        view = timeline.timeline(self.db, self.pid, start="2026-12-01", end="2026-12-31", today="2026-12-25")
        item, = (item for row in view["rows"] for item in row["items"] if item["prescription_id"] == key)
        self.assertEqual(item["changes"], [CHANGE])
        row = updated["lines"][0]
        for rows in ([row, row], [dict(row, usage="別の合成用法")], [line(days=7)],
                     [dict(row, dosage={**row["dosage"], "portions": ["0.5", "1.5"]})]):
            self.assertNotIn("時点コード", copying.line_text({**updated, "lines": rows}, 1))

    def test_short_history_retains_timing_and_instruction_notice_but_does_not_reorder_review(self):
        self.register(17, ["C1", "C2"])
        extras = [line(f"別の合成薬{i}", drug_code=f"6900001{i:02d}", days=7, per_day=2) for i in range(8)]
        note = {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
                "targets": [{"scope": "line", "number": 9}], "value": {"method": "excluded"}}
        shown, current = self.register(24, ["C2", "C1"], extra=extras, instructions=[note])
        self.assertEqual(shown["differences"][-1], CHANGE)
        self.assertEqual([m["position"] for m in shown["marks"]["lines"]], list(range(1, 10)))
        event, = copying.timeline_events(self.db, self.pid, limit=1)["items"]
        self.assertEqual((len(event["differences"]), event["difference_count"]), (8, 10))
        self.assertIn("追加指示", event["differences"][0])
        self.assertIn(CHANGE, event["differences"])
        self.assertEqual(self.copy(current["prescription_id"], "diff").splitlines()[3:], shown["differences"])


class TestPortionSlots(TestCase):
    def test_legacy_timeline_resolves_the_original_product_before_a_join(self):
        old = _row(position=1)
        new = _row(position=1, drug_name="合成薬B", drug_code="690000002", portion_codes=["C2", "C1"])
        previous = {"lines": [old], "prep_groups": [], "mixes": [],
                    "paper_origin": paper.clean_paper_origin(_origin(["C1", "C2"]))}
        current = {"lines": [new], "prep_groups": [], "mixes": [], "course_changes": []}
        by_position, _ = timeline._course_changes(previous, current, {timeline.drug_key(old): new})
        self.assertEqual(by_position[1], ["薬 合成薬A → 合成薬B", f"変更 合成薬B（不均等 {BEFORE} → {AFTER}）"])
        self.assertNotIn("portion_codes", old)

    def test_empty_slots_preserve_order_and_all_empty_keeps_the_old_spelling(self):
        old = _row()
        empty = _row(portion_codes=["", ""])
        self.assertEqual(copying.compare_lines([old], [empty]), [])
        self.assertIn("不均等 1.5錠・0.5錠", copying.compare_lines([], [empty])[0])
        left = _row(portion_codes=["", "C1"])
        right = _row(portion_codes=["C1", ""])
        self.assertEqual(copying.compare_lines([left], [right]), [
            "変更 合成薬A（不均等 1.5錠（時点コード 空欄）・0.5錠（時点コード C1） → "
            "1.5錠（時点コード C1）・0.5錠（時点コード 空欄））"])
        self.assertTrue(copying.compare_lines([left], [_row(portion_codes=["空欄", "C1"])]))
        self.assertTrue(copying.compare_lines([left], [empty]))
        self.assertTrue(copying.compare_lines([old], [right]))

    def test_duplicate_drugs_pair_only_when_the_ordered_doses_identify_them(self):
        a, b = _row(portion_codes=["C1", "C2"]), _row(portion_codes=["C2", "C1"])
        c, d = _row(portion_codes=["C3", "C3"]), _row(portion_codes=["C4", "C4"])
        moved = copying.compare_details([a, b], [b, a], include_line_pairs=True)
        self.assertEqual((moved["differences"], moved["line_pairs"]), ([], {1: 2, 2: 1}))
        longer = copying.compare_details([a, b], [dict(b, days=14), dict(a, days=14)])
        self.assertEqual([m["previous_position"] for m in longer["marks"]["lines"]], [2, 1])
        self.assertTrue(all("日数 7 → 14" in text and "時点コード" not in text for text in longer["differences"]))
        changed = copying.compare_details([a, b], [b, c])
        mark, = changed["marks"]["lines"]
        self.assertEqual((mark["previous_position"], mark["position"]), (1, 2))
        self.assertIn("今回2行目", changed["differences"][0])
        self.assertEqual(changed["differences"][0].count("時点コード C3"), 2)
        unclear = copying.compare_details([a, b], [c, d], include_line_pairs=True)
        self.assertEqual(unclear["line_pairs"], {})
        self.assertEqual(len(unclear["differences"]), 4)
        self.assertTrue(all("対応未確定" in text and "時点コード" in text for text in unclear["differences"]))
        self.assertIn(BEFORE, copying.compare_lines([a], [])[0])
        self.assertIn(AFTER, copying.compare_lines([], [b])[0])
