"""紙の原行との対応を保存していなかった処方を合成台帳で再現する。"""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY, connect, staff, staff_and_patient
import pharmacy_api
import pharmacy_copy as copying
import pharmacy_dispensing_comparison as comparison
import pharmacy_drug_timeline as timeline
import pharmacy_paper_lifecycle as paper
import pharmacy_prep as prep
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

    def _history(self, origin, *, stored=False, confirmed=False):
        # 旧版では原本の両行が残るが、登録明細には繰り上げたRP2の量だけが残る。
        values = {"patient_id": self.pid, "issued_on": "2026-12-17", "institution": "合成診療所",
                  "lines": [_row(14)]}
        if confirmed:
            proof = {"status": "confirmed", "confirmed_by": self.actor,
                     "evidence_date": values["issued_on"], "evidence_version": "合成原本1"}
            values["instructions"] = [{"kind": "processing", "status": "confirmed", "origin": {"kind": "manual"},
                                       "targets": [{"scope": "line", "number": 1}],
                                       "value": {"method": "crush", "confirmation": proof}}]
        digest = prescriptions.draft(self.db, values)["digest"]
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)
        key = saved["prescription_id"]
        with transaction(self.db):
            paper.save_paper_origin_tx(self.db, key, 1, self.pid, self.actor, origin)
            if stored:
                # 対応表がなく、振り直したRP番号で取得した時点が明細に保存済みの旧版。
                dosage = {**saved["lines"][0]["dosage"], "portion_codes": ["C1", "C2"]}
                self.db.execute("UPDATE pharmacy_prescription_lines SET dosage=? WHERE prescription_id=?",
                                (json.dumps(dosage), key))
        record, = pharmacy_api.read(self.db, "prescriptions", {"patient": str(self.pid), "id": str(key)},
                                     registry=REGISTRY)["items"]
        if stored:
            self.assertEqual(record["lines"][0]["portion_codes"], ["C1", "C2"])
        else:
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

    def _clerk_memo(self, origin, *, confirmed=False):
        before = self._history(origin, stored=True, confirmed=confirmed)
        clerk = staff(self.db, self.actor)["staff_id"]
        key = before["prescription_id"]
        body = {"id": key, "expected_version": 1, "values": {"note": "合成メモ"}}
        shown = pharmacy_api.write(self.db, "prescription.preview", body, actor=clerk, registry=REGISTRY)
        self.assertEqual(shown["lines"], before["lines"])
        self.assertEqual(shown["three_layer"]["layers"]["registered"]["lines"][0]["portion_codes"], ["C1", "C2"])
        # メモだけなら確認用の値を送らなくても保存でき、用量の保存形式も変わらない。
        sql = "SELECT dosage FROM pharmacy_prescription_lines WHERE prescription_id=?"
        raw = self.db.execute(sql, (key,)).fetchone()[0]
        saved = pharmacy_api.write(self.db, "prescription.update", body, actor=clerk, registry=REGISTRY)["record"]
        self.assertEqual(self.db.execute(sql, (key,)).fetchone()[0], raw)
        self.assertEqual((saved["note"], saved["version"]), ("合成メモ", 2))
        for field in ("lines", "paper_origin", "instructions"):
            self.assertEqual(saved.get(field), before.get(field))
        with self.assertRaises(Conflict):
            pharmacy_api.write(self.db, "prescription.update", body, actor=clerk, registry=REGISTRY)
        event, = self.db.execute("SELECT actor_staff_id,before_json,after_json FROM audit_events "
                                 "WHERE kind='pharmacy.prescription.update' AND entity_id=?", (key,))
        self.assertEqual(event["actor_staff_id"], clerk)
        for field in ("before_json", "after_json"):
            self.assertEqual(json.loads(event[field])["lines"], before["lines"])
        return saved

    def test_note_keeps_stored_codes_even_when_another_paper_row_now_matches(self):
        saved = self._clerk_memo(_origin())
        self.assertEqual(self._previous_do(saved, timed=True)["portion_codes"], ["C1", "C2"])

    def test_note_keeps_stored_codes_even_when_the_paper_row_is_ambiguous(self):
        self._clerk_memo(_origin(first_days=14))

    def _gaps(self):
        values = {"patient_id": self.pid, "issued_on": "2026-12-01", "institution": "合成診療所",
                  "prescription_kind": "regular",
                  "lines": [line("合成薬A", days=14), line("合成薬B", drug_code="690000002", days=14)]}
        prescriptions.create(self.db, values, actor=self.actor)
        values.update(issued_on="2026-12-17", prep_groups=[
            {"group_no": 1, "kind": "crush", "positions": [1]},
            {"group_no": 2, "kind": "one_pack", "positions": [2]}])
        saved = prescriptions.create(self.db, values, actor=self.actor)
        key = saved["prescription_id"]
        with transaction(self.db):
            for table in ("pharmacy_prescription_lines", "pharmacy_prescription_prep_members"):
                self.db.execute(f"UPDATE {table} SET position=3 WHERE prescription_id=? AND position=2", (key,))
                self.db.execute(f"UPDATE {table} SET position=2 WHERE prescription_id=? AND position=1", (key,))
        return saved

    def _group_drugs(self, key):
        return [tuple(row) for row in self.db.execute(
            "SELECT group_no, position, drug_name FROM pharmacy_prescription_prep_members "
            "JOIN pharmacy_prescription_lines USING (prescription_id, position) "
            "WHERE prescription_id=? ORDER BY group_no", (key,))]

    def _check_timeline(self, key, first):
        report = timeline.timeline(self.db, self.pid, start="2026-12-01", end="2026-12-31", today="2026-12-24")
        changes = {item["position"]: " ".join(item["changes"] or [])
                   for row in report["rows"] for item in row["items"] if item["prescription_id"] == key}
        self.assertIn("粉砕", changes[first])
        self.assertNotIn("粉砕", changes[first + 1])
        self.assertIn("一包化", changes[first + 1])
        self.assertNotIn("一包化", changes[first])
        self.assertEqual(report["prep_changes"], prep.changes(
            self.db, self.pid, start="2026-12-01", end="2026-12-31")["items"])

    def test_note_cannot_move_a_crush_mark_to_the_next_drug(self):
        key = self._gaps()["prescription_id"]
        with transaction(self.db):
            for table in ("pharmacy_prescription_prep_members", "pharmacy_prescription_prep_groups"):
                self.db.execute(f"DELETE FROM {table} WHERE prescription_id=? AND group_no=2", (key,))
        self.assertEqual(self._group_drugs(key), [(1, 2, "合成薬A")])
        prescriptions.update(self.db, key, {"note": "合成メモ"}, expected_version=1, actor=self.actor)
        self.assertEqual(self._group_drugs(key), [(1, 1, "合成薬A")])

    def test_gaps_follow_the_same_drugs_through_preview_and_save(self):
        saved = self._gaps()
        key = saved["prescription_id"]
        values = {"note": "合成メモ"}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["prep_groups"], saved["prep_groups"])
        self.assertEqual(self._group_drugs(key), [(1, 2, "合成薬A"), (2, 3, "合成薬B")])
        result = prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor,
                                      expected_digest=shown["digest"])
        self.assertEqual(self._group_drugs(key), [(1, 1, "合成薬A"), (2, 2, "合成薬B")])
        self.assertEqual(result["lines"], saved["lines"])
        self._check_timeline(key, 1)

    def test_gapped_history_and_editor_agree_with_the_original_timeline(self):
        saved = self._gaps()
        key = saved["prescription_id"]
        self._check_timeline(key, 2)
        current = prescriptions.prescription(self.db, key)
        self.assertEqual(current["prep_groups"], saved["prep_groups"])
        self.assertTrue(all("position" not in row for row in current["lines"]))
        echoed = {k: current[k] for k in ("lines", "prep_groups", "mixes")}
        draft = prescriptions.draft(self.db, echoed, prescription_id=key)
        self.assertEqual(draft["prep_groups"], saved["prep_groups"])
        prescriptions.update(self.db, key, echoed, expected_version=1, actor=self.actor,
                             expected_digest=draft["digest"])
        self.assertEqual(self._group_drugs(key), [(1, 1, "合成薬A"), (2, 2, "合成薬B")])

    def test_missing_group_member_is_not_reassigned_to_a_different_drug(self):
        key = self._gaps()["prescription_id"]
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_prep_members SET position=1 "
                            "WHERE prescription_id=? AND group_no=1", (key,))
        with self.assertRaises(InvalidFields) as missing:
            prescriptions.update(self.db, key, {"note": "合成メモ"}, expected_version=1, actor=self.actor)
        self.assertIn("prep_groups.1.positions", missing.exception.fields)
        self.assertEqual(self._group_drugs(key), [(2, 3, "合成薬B")])

    def test_replacing_noncontiguous_positions_keeps_the_stored_times(self):
        before = self._history(_origin(first_days=14), stored=True)
        key = before["prescription_id"]
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_lines SET position=6 WHERE prescription_id=?", (key,))
        saved = prescriptions.update(self.db, key, {"note": "合成メモ"}, expected_version=1, actor=self.actor)
        self.assertEqual(saved["lines"], before["lines"])
        self.assertNotIn("position", saved["lines"][0])
        line, = prescriptions.prescription(self.db, key, positions=True)["lines"]
        self.assertEqual((line["position"], line["portion_codes"]), (1, ["C1", "C2"]))

    def test_note_keeps_processing_confirmation_but_correcting_the_times_requires_review(self):
        saved = self._clerk_memo(_origin(), confirmed=True)
        key = saved["prescription_id"]
        edited = deepcopy(saved["paper_origin"])
        edited["lines"][1]["portion_codes"] = ["C3", "C4"]
        with self.assertRaises(InvalidFields) as error:
            prescriptions.draft(self.db, {"paper_origin": edited}, prescription_id=key)
        self.assertEqual(error.exception.fields, ["instructions.1.reconfirm"])
        self.assertEqual(prescriptions.prescription(self.db, key)["version"], 2)

    def test_unchanged_editor_rows_keep_saved_codes_and_reject_forged_codes(self):
        before = self._history(_origin(), stored=True)
        key = before["prescription_id"]
        values = {"note": "合成メモ", "paper_origin": before["paper_origin"], "prep_groups": [], "mixes": [],
                  "lines": deepcopy(before["lines"])}
        echoed = prescriptions.draft(self.db, values, prescription_id=key)
        values["lines"][0].pop("portion_codes")
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["lines"], before["lines"])
        self.assertEqual(echoed["digest"], shown["digest"])
        with self.assertRaises(InvalidFields) as missing:
            prescriptions.update(self.db, key, values, actor=self.actor, expected_version=1)
        self.assertEqual(missing.exception.fields, ["expected_digest"])
        checked = {"actor": self.actor, "expected_version": 1, "expected_digest": shown["digest"]}
        forged = {**values, "lines": [{**values["lines"][0], "portion_codes": ["C2", "C1"]}]}
        with self.assertRaises(InvalidFields) as error:
            prescriptions.update(self.db, key, forged, **checked)
        self.assertEqual(error.exception.fields, ["lines.1.portion_codes"])
        saved = prescriptions.update(self.db, key, values, **checked)
        self.assertEqual(saved["lines"], before["lines"])

    def test_reordered_portions_still_require_the_original_and_matching_doses(self):
        before = self._history(_origin(), stored=True)
        key = before["prescription_id"]
        rows = deepcopy(before["lines"])
        rows[0].pop("portion_codes")
        rows[0]["dosage"]["portions"].reverse()
        values = {"lines": rows, "prep_groups": [], "mixes": []}
        with self.assertRaisesRegex(ValueError, "^stale_client$"):
            prescriptions.draft(self.db, values, prescription_id=key)
        with self.assertRaises(InvalidFields) as error:
            prescriptions.draft(self.db, {**values, "paper_origin": before["paper_origin"]}, prescription_id=key)
        self.assertEqual(error.exception.fields, ["paper_origin"])

    def test_only_a_reviewed_correction_can_replace_the_stored_times(self):
        before = self._history(_origin(), stored=True)
        key = before["prescription_id"]
        old = prescriptions.draft(self.db, {"note": "合成メモ"}, prescription_id=key)
        edited = deepcopy(before["paper_origin"])
        edited["lines"][1]["portion_codes"] = ["C3", "C4"]
        values = {"paper_origin": edited}
        shown = prescriptions.draft(self.db, values, prescription_id=key)
        self.assertEqual(shown["lines"][0]["portion_codes"], ["C3", "C4"])
        for check in ({}, {"expected_digest": old["digest"]}):
            with self.assertRaises(InvalidFields) as error:
                prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor, **check)
            self.assertEqual(error.exception.fields, ["expected_digest"])
        saved = prescriptions.update(self.db, key, values, expected_version=1, actor=self.actor,
                                     expected_digest=shown["digest"])
        self.assertEqual(saved["lines"], shown["lines"])
        self.assertEqual(saved["paper_origin"]["version"], 2)
        self.assertEqual(paper.original_paper_origin(self.db, key), before["paper_origin"])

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
