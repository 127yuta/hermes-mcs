"""#1874 読取り・手入力の前回調剤案採用を登録取引で再照合する合成試験。実行は親の統合検証に委ねる。"""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import pharmacy_read_carryover_registration as registration


def _line(pos, code, *, rp_no=1, timings=("morning",), usage="1日1回朝食後", days=28):
    return {"position": pos, "rp_no": rp_no, "line_kind": "regular", "code_system": "mhlw_medicine", "drug_code": code,
            "drug_name": f"合成薬{code}錠5mg", "usage": usage, "timings": list(timings), "days": days, "pack_exclusion": "",
            "direction": {"form": "1", "code": "U1", "supplements": []}, "dosage": {"amount": "1", "unit": "錠", "potency": "1"}}


def _draft(lines, **extra):
    return {"patient_id": 10, "source_id": 20, "institution": "合成医療機関", "department": "内科", "prescriber": "合成医",
            "issued_on": "2026-12-29", "prescription_kind": "regular", "lines": [{k: v for k, v in line.items() if k != "position"} for line in lines],
            "prep_groups": [], "mixes": [], **extra}


def _previous(lines, groups=(), **extra):
    return {"patient_id": 10, "prescription_id": 100, "version": 2, "voided_at": None, "source_id": 20,
            "institution": "合成医療機関", "department": "内科", "prescriber": "合成医", "issued_on": "2026-12-01",
            "prescription_kind": "regular", "lines": deepcopy(lines), "prep_groups": list(groups), "mixes": [], "instructions": [], **extra}


class ReadCarryoverRegistration(TestCase):
    def setUp(self):
        self.lines = [_line(1, "111111111"), _line(2, "222222222")]
        self.previous = _previous(self.lines, [{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"]}])
        self.group = {"kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "previous_group_no": 1,
                      "origin": "previous_carryover_proposal"}
        self.req = {"entry_route": "manual", "previous": {"prescription_id": 100, "version": 2},
                    "adopted": {"prep_groups": [deepcopy(self.group)], "pack_exclusions": [], "processing_candidates": []}}
        self.ctx = SimpleNamespace(allowed=None)

    def review(self, body, draft):
        with patch.object(registration.prescriptions, "prescription", return_value=deepcopy(self.previous)), \
             patch.object(registration.sources, "key_of", return_value=20), \
             patch.object(registration.homecare_links, "require_patient_scope"):
            return registration.review(None, body, draft, None, self.ctx, base="base")

    def test_adopted_group_is_matched_to_fresh_candidate_and_draft(self):
        draft = _draft(self.lines, prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "label": "", "note": ""}])
        digest, evidence, shown = self.review({"read_carryover": self.req, "request_key": "合成"}, draft)
        self.assertTrue(digest and evidence["prescription_id"] == 100 and evidence["adopted"]["prep_groups"] == [self.group])
        self.assertEqual(shown["read_carryover"]["proposals"]["prep_groups"], [self.group])

    def test_preview_has_candidate_digest_and_actual_adoption_must_echo_it(self):
        draft = _draft(self.lines)
        preview_req = {"entry_route": "manual", "previous": {"prescription_id": 100, "version": 2}, "preview": True}
        _, evidence, shown = self.review({"read_carryover": preview_req}, draft)
        self.assertIsNone(evidence)
        signature = shown["read_carryover"]["candidate_digest"]
        bad = deepcopy(self.req)
        bad["candidate_digest"] = "0" * 64
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": bad, "request_key": "合成"}, draft)
        good = deepcopy(self.req)
        good["candidate_digest"] = signature
        draft = _draft(self.lines, prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "label": "", "note": ""}])
        self.review({"read_carryover": good, "request_key": "合成"}, draft)

    def test_unoffered_or_unwritten_adoption_copy_conversion_and_non_regular_are_refused(self):
        written = _draft(self.lines, prep_groups=[{"group_no": 1, "kind": "one_pack", "positions": [1, 2], "timings": ["morning"], "label": "", "note": ""}])
        for mutate in (
                lambda req: req["adopted"]["prep_groups"][0].update(positions=[1]),
                lambda req: req.update(entry_route="paper_qr"),
                lambda req: req["previous"].update(version=3)):
            req = deepcopy(self.req)
            mutate(req)
            with self.assertRaises(InvalidFields):
                self.review({"read_carryover": req, "request_key": "合成"}, written)
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": deepcopy(self.req), "request_key": "合成"}, _draft(self.lines))
        copied = _draft(self.lines, copied_from=100, prep_groups=written["prep_groups"])
        with self.assertRaises(InvalidFields):
            self.review({"read_carryover": deepcopy(self.req), "request_key": "合成"}, copied)
