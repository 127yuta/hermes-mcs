"""手帳との照合で、処方の保存行と対応する明細の追加指示を確認から履歴まで比べる。"""
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from homecare_records import InvalidFields
from homecare_store import Conflict, transaction
from homecare_testkit import REGISTRY
import pharmacy_api
import pharmacy_dispensing_sources as documents
import pharmacy_instructions as instructions
import pharmacy_read_session as session
from rx_testkit import line
from techo_testkit import encode, example, oral_rp
import test_pharmacy_paper_trace as trace
from test_pharmacy_prior_instructions import _instruction


def _packing(number, method="one_pack"):
    return {"kind": "packing", "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": [{"scope": "line", "number": number}], "value": {"method": method}}


def _pairs(*stored):
    return [{"source_position": n, "prescription_position": pos} for n, pos in enumerate(stored, 1)]


class TestDispensingOrderedPairs(TestCase):
    def setUp(self):
        self.case = trace.TestPaperTrace()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def _prescription(self, day, lines, target, *, gap=True):
        case = self.case
        values = {"patient_id": case.pid, "issued_on": day, "lines": lines, "instructions": [_packing(target)]}
        key = case.save({"values": values})["prescription_id"]
        if gap:
            # 旧処方を再現する。封印済みの指示は元の行番号を保持する。
            with transaction(case.db):
                case.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=? AND position=1", (key,))
        return key

    def _request(self, book_target, *, drugs="AB", gap=True):
        rows = example(date="R081218")[:7]
        lines = [line("合成先発錠５ｍｇ", drug_code="690000011", days=7)] if gap else []
        for rp, letter in enumerate(drugs, 1):
            name, code = f"合成薬{letter}錠５ｍｇ", {"A": "690000001", "B": "690000002"}[letter]
            lines.append(line(name, rp, drug_code=code, days=7))
            rows.extend(oral_rp(rp, name=name, code=code, amount="1", usage="合成用法", days=7))
        # 欠番のある処方では保存行3への指示が表示順の2番に対応する。
        key = self._prescription("2026-12-17", lines, len(lines), gap=gap)
        return self._link_request(key, rows, None if book_target is None else [_packing(book_target)])

    def _link_request(self, key, rows, book_instructions):
        case = self.case
        draft, = session.scan(case.db, REGISTRY, {"patient_id": case.pid, "scan_id": None,
                              "symbols": [(encode(rows), None)], "unreadable": 0},
                              actor=case.actor, staff_id=case.actor, allowed=None)["drafts"]
        with transaction(case.db):
            held = documents.create_tx(case.db, REGISTRY, case.pid, draft["read_id"], actor=case.actor, allowed=None,
                                       expected_patient_version=1, instructions=book_instructions)
        return {"patient_id": case.pid, "expected_patient_version": 1, "action": "link",
                "read_source_id": held["read_source_id"], "expected_version": 1,
                "prescription_id": key, "prescription_version": 1}

    def _save(self, request, digest):
        return self.case.write("reconcile", {**request, "expected_digest": digest,
                               "request_key": f"{int(time.time() * 1000)}-{uuid4()}"})["record"]

    def _check(self, book_target, expected):
        body = self._request(book_target)
        suggested = self.case.write("reconcile-preview", body)
        pairs = _pairs(2, 3)
        self.assertEqual(suggested["proposals"], [{**edge, "reason": "product"} for edge in pairs])
        self.assertIsNone(suggested["digest"])
        self.assertEqual([row["position"] for row in suggested["prescription"]["lines"]], [2, 3])
        request = {**body, "pairs": pairs}
        reviewed = self.case.write("reconcile-preview", request)
        self.assertEqual(reviewed["pairs"], pairs)
        self.assertEqual(self._save(request, reviewed["digest"])["state"], "linked")
        history, = self.case.history(body["prescription_id"])["three_layer"]["dispensing_sources"]
        self.assertEqual(history["pairs"], pairs)
        for stage, result in (("auto", suggested), ("manual", reviewed), ("history", history)):
            with self.subTest(stage=stage):
                instructions = result["instruction_comparison"]
                self.assertEqual(instructions["status"], expected)
                self.assertEqual(instructions["summary"]["same"], int(expected == "same"))
                self.assertEqual([(row["prescription_position"], row["source_position"])
                                  for row in result["comparisons"]], [(2, 1), (3, 2)])
                for side, number in (("prescribed", 2), ("dispensed", book_target)):
                    targets = [item[side]["targets"] for item in instructions["items"] if item[side]]
                    self.assertEqual(targets, [[{"scope": "line", "number": number}]])

    def test_packing_on_b_does_not_match_a(self):
        self._check(1, "uncomparable")

    def test_packing_on_b_matches_b(self):
        self._check(2, "same")

    def test_existing_prn_intervals_survive_proposal_review_and_link_with_minute_entry_off(self):
        case = self.case
        name = "合成薬A錠５ｍｇ"
        prn = {"pattern": "prn_conditional", "condition": "合成条件"}
        minute = _instruction("schedule", "line", 1, **prn, min_interval_minutes=30)
        hour = _instruction("schedule", "line", 1, **prn, min_interval_hours=1)
        with patch.object(instructions, "PRN_INTERVAL_MINUTES_ENABLED", True):
            rx = case.save({"values": {"patient_id": case.pid, "issued_on": "2026-12-17",
                                      "lines": [line(name, form="2", times=5, usage="合成頓用")],
                                      "instructions": [minute], "prn_interval_minutes": True}})
        self.assertIs(instructions.PRN_INTERVAL_MINUTES_ENABLED, False)
        drug, usage = oral_rp(1, name=name, form="3", days=5, usage="合成頓用", amount="1")
        rows = [*example(date="R081218")[:7], drug, "281,1,合成補足90分,1", usage.replace("日分", "回分")]
        body = self._link_request(rx["prescription_id"], rows, [hour])
        suggested = case.write("reconcile-preview", body)
        self.assertIsNone(suggested["digest"])
        request = {**body, "pairs": _pairs(1)}
        reviewed = case.write("reconcile-preview", request)
        with self.assertRaises(InvalidFields) as stale:
            self._save(request, "0" * 64)
        self.assertEqual(stale.exception.fields, ["expected_digest"])
        self.assertEqual(self._save(request, reviewed["digest"])["state"], "linked")
        history, = case.history(rx["prescription_id"])["three_layer"]["dispensing_sources"]
        for result in (suggested, reviewed, history):
            item, = result["instruction_comparison"]["items"]
            self.assertEqual(item["axes"]["prn"]["reason"], "different_time_unit")
            self.assertEqual(item["prn_intervals"], {"before": {"min_interval_minutes": 30},
                                                     "after": {"min_interval_hours": 1}})

    def test_repeated_drug_needs_a_unique_pair_for_the_selected_occurrence(self):
        body = self._request(1, drugs="AA")
        preview = self.case.write("reconcile-preview", body)
        self.assertFalse(preview["proposals"])
        self.assertEqual(preview["instruction_comparison"]["status"], "uncomparable")
        with self.assertRaises(InvalidFields):
            self.case.write("reconcile-preview", {**body, "pairs": _pairs(1, 2)})
        partial = [*_pairs(2), {"prescription_position": 3, "unmatched_reason": "missing"},
                   {"source_position": 2, "unmatched_reason": "added"}]
        split = [*_pairs(3, 2), {"prescription_position": 3, "source_position": 2}]
        for pairs in (_pairs(2, 3), partial, split):
            with self.subTest(pairs=pairs):
                shown = self.case.write("reconcile-preview", {**body, "pairs": pairs})
                self.assertEqual(shown["instruction_comparison"]["status"], "uncomparable")
        request = {**body, "pairs": _pairs(3, 2)}
        reviewed = self.case.write("reconcile-preview", request)
        self.assertEqual(reviewed["instruction_comparison"]["status"], "same")
        self._save(request, reviewed["digest"])
        history, = self.case.history(body["prescription_id"])["three_layer"]["dispensing_sources"]
        self.assertEqual(history["pairs"], request["pairs"])
        self.assertEqual(history["instruction_comparison"]["status"], "same")

    def test_changed_instruction_invalidates_review_even_when_positions_do_not_change(self):
        case = self.case
        request = {**self._request(2, gap=False), "pairs": _pairs(1, 2)}
        before = case.write("reconcile-preview", request)
        self.assertEqual(before["instruction_comparison"]["status"], "same")
        self._save(request, before["digest"])
        key = request["prescription_id"]
        case.save({"id": key, "expected_version": 1, "values": {"instructions": [_packing(2, "excluded")]}})
        self.assertFalse(case.history(key).get("has_linked_dispensing"))
        with self.assertRaises(Conflict):
            case.write("reconcile-preview", request)
        updated = {**request, "expected_version": 3, "prescription_version": 2}
        review = case.write("reconcile-preview", updated)
        self.assertEqual(review["source"]["state"], "stale")
        self.assertEqual(review["instruction_comparison"]["status"], "different")
        with self.assertRaises(InvalidFields) as stale:
            self._save(updated, before["digest"])
        self.assertEqual(stale.exception.fields, ["expected_digest"])

    def test_missing_target_blocks_comparison_without_hiding_other_prescriptions(self):
        case = self.case
        request = {**self._request(None), "pairs": _pairs(2, 3)}
        lines = [line("合成薬A錠５ｍｇ", days=7), line("合成薬B錠５ｍｇ", drug_code="690000002", days=7)]
        key = self._prescription("2026-12-16", lines, 1)
        # 対象の消えた処方を、指示のない手帳と「一致」にしない。
        broken = {**request, "prescription_id": key, "pairs": [
            {"source_position": 1, "unmatched_reason": "added"}, {"source_position": 2, "prescription_position": 2}]}
        with self.assertRaises(InvalidFields) as invalid:
            case.write("reconcile-preview", broken)
        self.assertEqual(invalid.exception.fields, ["instructions.1.targets"])
        digest = case.write("reconcile-preview", request)["digest"]
        with self.assertRaises(InvalidFields) as blocked:
            self._save(broken, digest)
        self.assertEqual(blocked.exception.fields, invalid.exception.fields)
        self._save(request, digest)
        with patch.object(documents, "linked_editions", wraps=documents.linked_editions) as links:
            missing = case.history(key)
            links.assert_not_called()
            page = pharmacy_api.read(case.db, "prescriptions", {"patient": str(case.pid), "actor": str(case.actor)},
                                     registry=REGISTRY)["items"]
            self.assertEqual(links.call_args.kwargs["prescription_ids"], (request["prescription_id"],))
        self.assertEqual(missing["unreadable_targets"], invalid.exception.fields)
        self.assertEqual({row["prescription_id"]: row.get("has_linked_dispensing", False) for row in page},
                         {key: False, request["prescription_id"]: True})
