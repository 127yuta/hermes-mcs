"""紙の原行との対応を保存していなかった処方を合成台帳で再現する。"""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, staff_and_patient
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_dispensing_comparison as comparison
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products as products
import pharmacy_sources as sources
from rx_testkit import line


def _row(days, rp_no=1):
    return line(rp_no=rp_no, amount="2", portions=["1.5", "0.5"], per_day=2, days=days)


def _origin(first_days=7):
    return paper.clean_paper_origin({"lines": [
        {"origin_key": f"{rp}:1", "origin_position": rp, "rp_no": rp, "seq": 1,
         "drug_name": "合成薬A", "drug_code": "690000001", "code_system": "mhlw_medicine",
         "usage": "合成用法", "form": "1", "per_day": 2, "days": days, "amount": "2", "unit": "錠",
         "portions": ["1.5", "0.5"], "portion_codes": codes}
        for rp, days, codes in ((1, first_days, ["C1", "C2"]), (2, 14, ["C2", "C1"]))
    ]})


class TestLegacyPortionCodes(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(products, "_lookup", lambda codes: {}))
        self.enterContext(patch.object(copying, "generic_resolver", lambda: None))
        self.db = self.enterContext(closing(connect(Path(folder) / "synthetic.db")))
        self.actor, self.pid = staff_and_patient(self.db)

    def _history(self, origin):
        # 旧版では原本の両行が残るが、登録明細には繰り上げたRP2の量だけが残る。
        values = {"patient_id": self.pid, "issued_on": "2026-12-17", "institution": "合成診療所",
                  "lines": [_row(14)]}
        key = prescriptions.create(self.db, values, actor=self.actor)["prescription_id"]
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, origin)
        record, = pharmacy_api.read(self.db, "prescriptions", {"patient": str(self.pid), "id": str(key)},
                                     registry=REGISTRY)["items"]
        self.assertNotIn("portion_codes", record["lines"][0])
        return record

    def _previous_do(self, record, *, timed):
        key = record["prescription_id"]
        values = {"patient_id": self.pid, "issued_on": "2026-12-31", "institution": record["institution"],
                  "copied_from": key, "lines": record["lines"], "prep_groups": [], "mixes": []}
        if timed:
            values["copy_row_ids"] = [1]
        source_key = sources.group_key(record["source_id"], record["institution"], record["department"])
        checks = {"expected_source_version": record["version"], "expected_previous_key": source_key}
        shown = prescriptions.draft(self.db, values, **checks)
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=shown["digest"], **checks)
        actual = prescriptions.prescription(self.db, saved["prescription_id"])
        self.assertEqual(actual["lines"], shown["lines"])
        self.assertNotIn("paper_origin", actual)
        return actual["lines"][0]

    def test_renumbered_course_uses_its_own_codes_in_history_copy_comparison_and_do(self):
        record = self._history(_origin())
        key = record["prescription_id"]
        original = prescriptions.prescription(self.db, key)
        copied = self._previous_do(record, timed=True)
        self.assertEqual(copied["portion_codes"], ["C2", "C1"])
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual((registered["origin_position"], registered["portion_codes"]), (2, ["C2", "C1"]))
        self.assertEqual(comparison.comparison_lines(record, [1], [])[0][0]["portion_codes"], ["C2", "C1"])
        for fmt in ("line", "full"):
            review = copying.review(self.db, key, fmt)
            text = copying.copy_text(self.db, key, fmt, actor=self.actor, expected_digest=review["digest"])["text"]
            self.assertIn("14日分", text)
            self.assertIn("1.5錠（時点コード C2）・0.5錠（時点コード C1）", text)
            self.assertNotIn("1.5錠（時点コード C1）", text)
        self.assertEqual(prescriptions.prescription(self.db, key), original)

    def test_reused_rp_number_cannot_resolve_identical_courses(self):
        record = self._history(_origin(first_days=14))
        registered, = record["three_layer"]["layers"]["registered"]["lines"]
        self.assertEqual(registered["portion_codes"], [])
        self.assertNotIn(registered["origin_key"], {row["origin_key"] for row in record["paper_origin"]["lines"]})
        self.assertNotIn("時点コード", copying.line_text(record, 1))
        self.assertNotIn("portion_codes", self._previous_do(record, timed=False))


class TestPortionTargets(TestCase):
    def test_only_a_unique_match_in_both_directions_can_supply_codes(self):
        origin = _origin()
        record = {"paper_origin": origin, "lines": [_row(14), _row(7, 2)]}
        untouched = deepcopy(record)
        self.assertEqual(paper.registered_codes(record), [["C2", "C1"], ["C1", "C2"]])
        self.assertEqual(record, untouched)
        for rows in ([_row(10)], [_row(14), _row(14, 2)]):
            self.assertEqual(paper.registered_codes({**record, "lines": rows}), [[] for _ in rows])
        # 時点の空欄も候補に残す。コードのある行だけを照合すると、除外した行を選んでしまう。
        origin["lines"][0]["days"] = 14
        origin["lines"][1]["portion_codes"] = ["", ""]
        self.assertEqual(paper.registered_codes({"paper_origin": origin, "lines": [_row(14)]}), [[]])

    def test_matching_checks_the_dose_and_direction_before_selecting_a_paper_row(self):
        for change in ({"portions": ["0.5", "1.5"]}, {"unit": "g"}, {"potency": "2"},
                       {"usage": "別の合成用法"}, {"usage_code": "1012040400000000"}):
            with self.subTest(change=change):
                origin = _origin(first_days=14)
                origin["lines"][0].update(change)
                self.assertEqual(paper.registered_codes({"paper_origin": origin, "lines": [_row(14)]}), [["C2", "C1"]])

    def test_trace_still_identifies_an_otherwise_indistinguishable_row(self):
        origin = {**_origin(first_days=14), "trace": {"row_ids": [2], "excluded": [1]}}
        rows = [_row(14)]
        paper.bind_paper_lines(origin, rows)
        self.assertEqual(paper.registered_codes({"paper_origin": origin, "lines": rows}), [["C2", "C1"]])
