"""#2038 鍵つき未転記読取の検証。すべて合成の処方。"""
from unittest import TestCase

import pharmacy_untranscribed_reading as reading_mod


def _rx(text="隔日", paperless=False, with_paper=True, empty_paper=False, corrupt_trace=False):
    lines = [{"rp_no": n, "position": n, "line_kind": "regular", "daily_quantity": 1, "quantity_unit": "錠",
              "days": 14, "direction": {"form": "1", "supplements": []},
              "drug_code": f"99999999{n}", "code_system": "mhlw_medicine"} for n in (1, 2)]
    rx = {"lines": lines, "instructions": [], "prescription_kind": "regular", "issued_on": "2026-12-28",
          "patient_id": 1, "version": 1, "prescription_id": 1}
    if paperless:
        rx["paperless"] = True
        return rx
    if not with_paper:
        return rx
    original = [{"origin_position": n, "origin_key": f"synthetic-{n}", "drug_code": line["drug_code"],
                 "code_system": line["code_system"]} for n, line in enumerate(lines, 1)]
    original[0]["usage_supplements"] = [{"kind": "5", "text": text}]
    trace = {"row_ids": [1, 2] if not corrupt_trace else [1], "excluded": []}
    rx["paper_origin"] = {"lines": original if not empty_paper else [], "trace": trace, "version": 3}
    return rx


class TestUntranscribedReading(TestCase):
    def test_key_binds_patient_rx_and_paper_version(self):
        result = reading_mod.reading(_rx())
        key = result["key"]
        self.assertEqual(key["patient_id"], 1)
        self.assertEqual(key["prescription_id"], 1)
        self.assertEqual(key["version"], 1)
        self.assertEqual(key["paper_version"], 3)

    def test_untranscribed_row_is_classified_with_origin_key(self):
        result = reading_mod.reading(_rx("隔日"))
        rows = {row["position"]: row for row in result["rows"]}
        self.assertEqual(rows[1]["state"], "untranscribed")
        self.assertEqual(rows[1]["origin_key"], "synthetic-1")
        self.assertEqual(rows[2]["state"], "confirmed")

    def test_first_time_prescription_reads_without_fabricating_previous(self):
        # 初回（前回なし）でも前回データを作らず同じ読取を返す。
        result = reading_mod.reading(_rx("隔日"))
        self.assertEqual(result["material_state"], "ok")
        self.assertNotIn("previous", result)

    def test_no_paper_is_material_missing_or_out_of_scope(self):
        missing = reading_mod.reading(_rx(with_paper=False))
        self.assertEqual(missing["material_state"], "material_missing")
        self.assertEqual(missing["rows"], [])
        scope = reading_mod.reading(_rx(paperless=True, with_paper=False))
        self.assertEqual(scope["material_state"], "out_of_scope")

    def test_empty_paper_lines_is_material_missing(self):
        result = reading_mod.reading(_rx(empty_paper=True))
        self.assertEqual(result["material_state"], "material_missing")

    def test_corrupt_trace_is_correspondence_unknown_not_untranscribed(self):
        # 対応が読めない紙を未転記と断定しない。
        result = reading_mod.reading(_rx(corrupt_trace=True))
        states = {row["state"] for row in result["rows"]}
        self.assertEqual(states, {"correspondence_unknown"})
        self.assertEqual(reading_mod.positions(_rx(corrupt_trace=True)), [])

    def test_deleted_line_keeps_remaining_rows_identified(self):
        # 行削除後も、残った行は原本の行識別で判別できる。
        rx = _rx("隔日")
        rx["lines"] = rx["lines"][1:]
        rx["paper_origin"]["trace"] = {"row_ids": [None, 1], "excluded": []}
        result = reading_mod.reading(rx)
        self.assertEqual(len(result["rows"]), 1)

    def test_positions_projection_matches_legacy_shape(self):
        self.assertEqual(reading_mod.positions(_rx("隔日")), [1])
        self.assertEqual(reading_mod.positions(_rx("1日1回")), [])

    def test_unknown_correspondence_is_not_zero_not_holiday_not_unchanged(self):
        # 対応不明をゼロ・休薬・変更なしに変換しない: 状態語彙に残す。
        result = reading_mod.reading(_rx(corrupt_trace=True))
        for row in result["rows"]:
            self.assertIn(row["state"], reading_mod.ROW_STATES)
            self.assertNotEqual(row["state"], "confirmed")
