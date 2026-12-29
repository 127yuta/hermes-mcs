"""元の指示と発効範囲が証明できる変更束ねと読取専用集計の検証（#1804）— 完全合成データ。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import random
import sys
import unittest

_MCS_DIR = str(Path(__file__).resolve().parents[2] / "mcs")
if _MCS_DIR not in sys.path:
    sys.path.insert(0, _MCS_DIR)
import _mcs_path  # noqa: E402, F401
from homecare_records import InvalidFields  # noqa: E402
import pharmacy_change_grouping as cg  # noqa: E402

_DEFAULT = object()


def _rec(idx=1, *, patient_id=10, source_key=1, department="内科", base=(100, 1), current=(101, 1),
         instruction_id="inst-eve-1", change_kind="timing", starts_on="2027-01-10", ends_on="2027-01-23",
         timings=("evening",), drug_code=None, drug_name=None, strength="5mg", rp_no=1,
         dose_diff=None, timing_diff=_DEFAULT, date_diff=None, input_required=None, **extra):
    code = drug_code if drug_code is not None else f"1111001F{idx:04d}"
    t_diff = {"before": ["morning"], "after": list(timings)} if timing_diff is _DEFAULT else timing_diff
    return {"patient_id": patient_id, "source_key": source_key, "department": department,
            "base_edition": {"prescription_id": base[0], "version": base[1]} if base else None,
            "current_edition": {"prescription_id": current[0], "version": current[1]} if current else None,
            "instruction_id": instruction_id, "origin_kind": "inquiry", "instruction_version": 1,
            "change_kind": change_kind,
            "timings": list(timings), "rp_no": rp_no, "effective_period": {"starts_on": starts_on, "ends_on": ends_on,
                "first_timing": None, "last_timing": None},
            "code_system": "yj", "drug_code": code, "drug_name": drug_name or f"合成薬{idx}", "strength": strength,
            "before_ref": {"prescription_id": base[0], "version": base[1], "position": idx, "origin_position": idx,
                           "line_id": f"B-{idx}", "rp_no": rp_no} if base else None,
            "after_ref": {"prescription_id": current[0], "version": current[1], "position": idx, "origin_position": idx,
                          "line_id": f"A-{idx}", "rp_no": rp_no} if current else None,
            "dose_diff": dose_diff, "timing_diff": t_diff, "date_diff": date_diff, "input_required": input_required,
            **extra}


def _req(patient_id=10, source_key=1, base=(100, 1), current=(101, 1), drug_key="code:yj:1111001F0001",
         authorized=True):
    return {"patient_id": patient_id, "source_key": source_key, "base_prescription_id": base[0],
            "base_version": base[1],
            "current_prescription_id": current[0], "current_version": current[1], "drug_key": drug_key,
            "authorized": authorized}


class TestPharmacyChangeGrouping(unittest.TestCase):
    def test_twelve_drugs_same_evening_instruction_vs_twelve_independent(self):
        same = [_rec(i, rp_no=(i - 1) // 4 + 1) for i in range(1, 13)]
        snapshot = deepcopy(same)
        res = cg.group_change_records(10, same)
        self.assertEqual((same, res["status"], res["no_change_confirmed"]), (snapshot, cg.STATUS_READY, False))
        self.assertEqual((res["summary"]["instruction_count"], res["summary"]["diff_count"],
                          res["summary"]["affected_drug_count"]), (1, 0, 12))
        grp = res["groups"][0]
        self.assertEqual((grp["unit_kind"], grp["drug_count"], grp["rp_numbers"]), (cg.UNIT_INSTRUCTION, 12, [1, 2, 3]))
        self.assertTrue(all(it["before_ref"]["version"] == 1 and it["stable_key"].startswith(it["drug_key"])
                            for it in grp["items"]))
        res_indep = cg.group_change_records(10, [_rec(i, instruction_id=f"inst-indep-{i}") for i in range(1, 13)])
        self.assertEqual((res_indep["summary"]["instruction_count"], res_indep["summary"]["affected_drug_count"]),
                         (12, 12))

    def test_distinctions_proof_demotion_and_drug_key_normalization(self):
        rows = [_rec(1, timings=("morning",), timing_diff={"before": ["noon"], "after": ["morning"]}),
                _rec(2, timings=("evening",)),
                _rec(3, starts_on="2027-01-01", ends_on="2027-01-07"), _rec(4, starts_on="2027-01-08",
                    ends_on="2027-01-14"),
                _rec(5, source_key=2), _rec(6, base=(100, 2)), _rec(7, current=(101, 2)),
                _rec(8, instruction_version=2),
                _rec(9, timings=("evening", "morning")), _rec(10, timings=("morning", "evening"))]
        res = cg.group_change_records(10, rows)
        self.assertEqual((res["summary"]["instruction_count"], res["summary"]["affected_drug_count"]), (9, 10))
        specs = [_rec(1, instruction_id=None, drug_code="2149019F1020", drug_name="合成降圧薬錠", strength="2.5mg",
                      packing="別包"),
                 _rec(2, instruction_id=None, drug_code="2149019F2026", drug_name="合成降圧薬錠", strength="5mg",
                      packing="別包"),
                 _rec(3, instruction_id=None, drug_code="", code_system="", drug_key="name:合成降圧薬錠", drug_name="合成降圧薬錠",
                      strength="2.5mg", packing="別包"),
                 _rec(4, instruction_id=None, drug_code="", code_system="", drug_key="name:合成降圧薬錠", drug_name="合成降圧薬錠",
                      strength="5mg", packing="別包")]
        res_spec = cg.group_change_records(10, specs)
        self.assertEqual((res_spec["summary"]["instruction_count"], res_spec["summary"]["diff_count"],
                          res_spec["summary"]["affected_drug_count"]), (0, 4, 4))
        self.assertTrue(all(g["unit_kind"] == cg.UNIT_DIFF and "missing_instruction_id" in g["unproved_reasons"]
                            for g in res_spec["groups"]))
        res_mk = cg.group_change_records(10, [
            _rec(1, instruction_id="inst-dose", change_kind="dose", dose_diff={"before": "1錠", "after": "2錠"},
                 drug_code="", code_system="", drug_key="code:yj:1111001F0001"),
            _rec(1, instruction_id="inst-timing", change_kind="timing", code_system="yj", drug_code="1111001F0001")])
        self.assertEqual((res_mk["summary"]["instruction_count"], res_mk["summary"]["affected_drug_count"],
                          res_mk["summary"]["affected_drug_keys"]), (2, 1, ["code:yj:1111001F0001"]))
        for reason, rec in (("missing_line_ref", _rec(1, before_ref=None, after_ref=None)), ("missing_instruction_kind",
            _rec(2, origin_kind=None)),
                            ("missing_instruction_version", _rec(3, instruction_version=None)),
                            ("unproved_continuity", _rec(4, change_kind="dose", dose_diff={"before": "5mg",
                                "after": "10mg"}, before_ref=None,
                                                         after_ref={"prescription_id": 101, "version": 1, "position": 4,
                                                             "origin_position": None, "line_id": "A-4-new",
                                                             "rp_no": 1})),
                            ("unproved_continuity", _rec(5, change_kind="dose", dose_diff={"before": "5mg",
                                "after": "10mg"},
                                                         after_ref={"prescription_id": 101, "version": 1, "position": 5,
                                                             "origin_position": None, "line_id": "A-5-new",
                                                             "rp_no": 1}))):
            r = cg.group_change_records(10, [rec])
            self.assertEqual((r["summary"]["instruction_count"], r["summary"]["diff_count"], r["groups"][0]["proved"]),
                             (0, 1, False))
            self.assertIn(reason, r["groups"][0]["unproved_reasons"])

    def test_count_separation_independent_axes_and_uncomparable_never_zero(self):
        r_dose = _rec(1, instruction_id="inst-dose", change_kind="dose", dose_diff={"before": "1錠", "after": "2錠"},
                      timing_diff={"before": ["morning"], "after": ["evening"]}, date_diff={"before": "2027-01-01",
                          "after": "2027-01-10"}, input_required=["starts_on"])
        res = cg.group_change_records(10, [r_dose, _rec(1, instruction_id="inst-timing", change_kind="timing",
                                                        dose_diff=None)])
        self.assertEqual((res["summary"]["instruction_count"], res["summary"]["affected_drug_count"]), (2, 1))
        dose_item = next(g["items"][0] for g in res["groups"] if g["change_kind"] == "dose")
        self.assertEqual((dose_item["diff_axes"], dose_item["differences"]["dose"],
                          dose_item["differences"]["input_required"]["fields"]),
                         (["date", "dose", "input_required", "timing"], {"before": "1錠", "after": "2錠"}, ["starts_on"]))
        partial = cg.group_change_records(10, [_rec(1, instruction_id="inst-known", change_kind="dose",
                                                    dose_diff={"before": "5mg", "after": "2.5mg"}, timing_diff=None),
                                               _rec(2, instruction_id="inst-bad", status="undecidable")])
        self.assertEqual((partial["status"], partial["no_change_confirmed"], partial["has_uncertainty"],
                          partial["summary"]["uncomparable_count"],
                          partial["groups"][0]["items"][0]["differences"]["dose"]), (cg.STATUS_PARTIAL, False, True, 1,
                              {"before": "5mg", "after": "2.5mg"}))
        for reason in cg.UNCOMPARABLE_REASONS:
            r, r_top = cg.group_change_records(10, [_rec(1, status=reason)]), cg.group_change_records(10, [],
                comparison_status=reason)
            self.assertEqual((r["status"], r["no_change_confirmed"], r["summary"]["uncomparable_reasons"],
                              r_top["status"], r_top["no_change_confirmed"]),
                             (cg.STATUS_UNCOMPARABLE, False, [reason], cg.STATUS_UNCOMPARABLE, False))
        clean, incomplete = cg.group_change_records(10,
                                                    [_rec(1, change_kind="none", timing_diff=None,
                                                          dose_diff=None)]), cg.group_change_records(10,
                                                              [{"patient_id": 10}])
        self.assertEqual((clean["status"], clean["no_change_confirmed"], clean["has_uncertainty"]),
                         (cg.STATUS_NO_CHANGE, True, False))
        self.assertEqual((incomplete["status"], incomplete["no_change_confirmed"],
                          incomplete["summary"]["uncomparable_reasons"]), (cg.STATUS_UNCOMPARABLE, False,
                              ["undecidable"]))

    def test_reorder_cancel_stale_zero_remapping_and_auth_isolation(self):
        rows = [_rec(1, instruction_id="inst-a", change_kind="dose", dose_diff={"before": "1錠", "after": "2錠"},
                     response_seq=2),
                _rec(2, instruction_id="inst-b", change_kind="timing", timings=("evening",), response_seq=2),
                _rec(3, instruction_id="inst-c", change_kind="dose", status="cancelled", response_seq=2),
                _rec(4, instruction_id="inst-d", change_kind="dose", response_seq=1)]
        expected, shuffled = cg.group_change_records(10, rows, expected_seq=2), list(rows)
        random.Random(42).shuffle(shuffled)
        self.assertEqual(expected, cg.group_change_records(10, shuffled, expected_seq=2))
        self.assertEqual((expected["summary"]["affected_drug_keys"], expected["summary"]["uncomparable_reasons"]),
                         (["code:yj:1111001F0001", "code:yj:1111001F0002"], ["cancelled", "delayed"]))
        self.assertEqual({g["items"][0]["drug_key"]: g["items"][0]["before_ref"]["line_id"]
                          for g in expected["groups"]},
                         {"code:yj:1111001F0001": "B-1", "code:yj:1111001F0002": "B-2"})
        mixed = [_rec(1, patient_id=10, authorized=True), _rec(2, patient_id=99, authorized=True),
                 _rec(3, patient_id=10, authorized=False),
                 _rec(4, patient_id=10, permitted=False, status="unavailable"),
                 _rec(5, patient_id=10, void_kind="wrong_patient", status="cancelled")]
        scoped = cg.group_change_records(10, mixed, allowed_patients={10})
        self.assertEqual((scoped["summary"]["instruction_count"], scoped["summary"]["affected_drug_keys"],
                          scoped["summary"]["uncomparable_count"]), (1, ["code:yj:1111001F0001"], 0))
        for denied in (cg.group_change_records(10, mixed, allowed_patients={99}), cg.group_change_records(10,
            [_rec(1, authorized=False), _rec(2, permitted=False)])):
            self.assertEqual((denied["status"], denied["no_change_confirmed"], denied["summary"]["instruction_count"],
                              denied["summary"]["affected_drug_count"],
                              denied["summary"]["uncomparable_count"], denied["summary"]["uncomparable_reasons"]),
                              (cg.STATUS_UNCOMPARABLE, False, 0, 0, 0, []))

    def test_fetch_validation_spec_matching_seq_and_invalid_args(self):
        requests = [_req(drug_key=f"code:yj:1111001F{i:04d}") for i in range(1, 61)] + [_req(99, 2, (200, 1), (201, 1)),
            _req(10, 3, (300, 1), (301, 1), authorized=False)]
        calls = []

        def fetch(spec):
            calls.append(spec)
            return {"status": "ready", "response_seq": 3, "records": [_rec(i) for i in range(1, 61)]}

        res = cg.collect_grouped_changes(10, requests, fetch, allowed_patients={10}, expected_seq=3)
        self.assertEqual((len(calls), res["summary"]["comparison_fetch_count"], res["summary"]["instruction_count"],
                          res["summary"]["affected_drug_count"]), (1, 1, 1, 60))
        for payload, exp_reasons in (({}, ["unavailable"]), ({"status": "ready"}, ["unavailable"]),
                                     ({"status": "ready", "records": None}, ["unavailable"]),
                                     ({"status": "changed"}, ["undecidable"]), ({"status": "changed", "records": []},
                                         ["undecidable"]),
                                     ({"status": "ready", "records": ["x", None]}, ["undecidable"]),
                                     ({"status": "ready", "records": [_rec(1, patient_id=99)]}, [])):
            r = cg.collect_grouped_changes(10, [_req()], lambda _s, p=payload: p)
            self.assertEqual((r["status"], r["no_change_confirmed"], r["summary"]["uncomparable_reasons"]),
                             (cg.STATUS_UNCOMPARABLE, False, exp_reasons))
        for ok_payload in ({"status": "unchanged", "response_seq": 3}, {"status": "no_change", "response_seq": 3},
                           {"status": "ready", "response_seq": 3, "records": []}):
            r_ok = cg.collect_grouped_changes(10, [_req()], lambda _s, p=ok_payload: p, expected_seq=3)
            self.assertEqual((r_ok["status"], r_ok["no_change_confirmed"]), (cg.STATUS_NO_CHANGE, True))
        for bad_rec in (_rec(1, source_key=2), _rec(1, base=(100, 2)), _rec(1, current=(101, 2)),
                        _rec(1, current=(999, 1))):
            r_bad = cg.collect_grouped_changes(10, [_req()], lambda _s, b=bad_rec: {"status": "ready",
                "response_seq": 3, "records": [b]}, expected_seq=3)
            self.assertEqual((r_bad["status"], r_bad["summary"]["instruction_count"],
                              r_bad["summary"]["uncomparable_reasons"]), (cg.STATUS_UNCOMPARABLE, 0,
                                  ["evidence_mismatch"]))
        cross = cg.collect_grouped_changes(10, [_req(source_key=1), _req(source_key=2, base=(200, 1),
            current=(201, 1))],
                                           lambda s: {"status": "ready", "response_seq": 3,
                                                      "records": [_rec(1, source_key=2, base=(200, 1),
                                                          current=(201, 1))]}, expected_seq=3)
        self.assertEqual((cross["status"], cross["summary"]["instruction_count"],
                          cross["summary"]["uncomparable_reasons"]), (cg.STATUS_PARTIAL, 1, ["evidence_mismatch"]))
        for seq_payload, exp_reason in (({"status": "ready", "response_seq": 1, "records": [_rec(1)]}, "delayed"),
                                        ({"status": "ready", "response_seq": 5, "records": [_rec(1)]},
                                         "evidence_mismatch"),
                                        ({"status": "ready", "records": [_rec(1)]}, "evidence_mismatch")):
            r_seq = cg.collect_grouped_changes(10, [_req()], lambda _s, p=seq_payload: p, expected_seq=3)
            self.assertEqual((r_seq["status"], r_seq["summary"]["uncomparable_reasons"],
                              r_seq["uncomparable"][0]["detail_reason"]), (cg.STATUS_UNCOMPARABLE, [exp_reason],
                                  "sequence_mismatch"))
        timeout_res = cg.collect_grouped_changes(10, requests[:10],
                                                 lambda _s: (_ for _ in ()).throw(TimeoutError("delayed")))
        self.assertEqual((timeout_res["summary"]["comparison_fetch_count"], timeout_res["status"],
                          timeout_res["no_change_confirmed"]), (1, cg.STATUS_UNCOMPARABLE, False))
        for bad_call in (lambda: cg.group_change_records(0, []), lambda: cg.collect_grouped_changes(10, "bad", fetch),
                         lambda: cg.group_change_records(10, [], expected_base_edition="bad"),
                         lambda: cg.group_change_records(10, [], expected_origin_edition=(100, 0)),
                         lambda: cg.group_change_records(10, [], expected_current_edition={"prescription_id": 101})):
            with self.assertRaises(InvalidFields):
                bad_call()

    def test_line_refs_of_another_edition_never_prove_an_instruction(self):
        stray = {"prescription_id": 999, "version": 9, "position": 1, "origin_position": 1, "line_id": "B-1",
                 "rp_no": 1}
        for side in ("before_ref", "after_ref"):
            rec = _rec(1, **{side: stray})
            for res in (cg.group_change_records(10, [rec]),
                        cg.collect_grouped_changes(10, [_req()], lambda _s, r=rec: {"status": "ready",
                            "records": [r]})):
                self.assertEqual((res["summary"]["instruction_count"], res["summary"]["affected_drug_count"],
                                  res["summary"]["uncomparable_reasons"], res["uncomparable"][0]["detail_reason"]),
                                 (0, 0, ["evidence_mismatch"], "ref_edition_mismatch"))

    def test_whole_response_of_another_patient_or_edition_never_confirms_no_change(self):
        unchanged = {"status": "unchanged", "response_seq": 3}
        hidden = [{**unchanged, "patient_id": 99}, {**unchanged, "authorized": False}]
        wrong = [{**unchanged, **extra} for extra in (
            {"base_version": 9}, {"current_version": 9}, {"previous_edition": (100, 9)}, {"stale": True},
            {"cancelled_at": "2027-01-01"},
            {"status": "ready", "records": [], "base_prescription_id": 999, "base_version": 1,
             "current_prescription_id": 888, "current_version": 1})]
        for payload in hidden + wrong:
            res = cg.collect_grouped_changes(10, [_req()], lambda _s, p=payload: p, expected_seq=3)
            self.assertEqual((res["status"], res["no_change_confirmed"], res["summary"]["uncomparable_count"]),
                             (cg.STATUS_UNCOMPARABLE, False, 0 if payload in hidden else 1), payload)

    def test_partial_exclusion_never_confirms_no_change(self):
        none = _rec(1, change_kind="none", timing_diff=None)
        denied = _rec(2, authorized=False)
        for res in (cg.group_change_records(10, [none, denied]),
                    cg.collect_grouped_changes(10, [_req()], lambda _s: {"status": "ready", "records": [none, denied]}),
                    cg.collect_grouped_changes(10, [_req()], lambda _s: [none, denied]),
                    cg.collect_grouped_changes(10, [_req(), _req(99)], lambda _s: {"status": "unchanged"})):
            self.assertEqual((res["status"], res["no_change_confirmed"], res["summary"]["uncomparable_count"]),
                             (cg.STATUS_UNCOMPARABLE, False, 0))

    def test_list_response_after_failure_keeps_known_changes(self):
        def fetch(spec):
            if spec["source_key"] == 1:
                raise TimeoutError("delayed")
            return [_rec(1, source_key=2, base=(200, 1), current=(201, 1))]

        res = cg.collect_grouped_changes(10, [_req(), _req(source_key=2, base=(200, 1), current=(201, 1))], fetch)
        self.assertEqual((res["status"], res["summary"]["instruction_count"], res["summary"]["uncomparable_reasons"]),
                         (cg.STATUS_PARTIAL, 1, ["delayed"]))

    def test_partial_response_keeps_known_changes_only_when_context_matches(self):
        for extra, count in (({}, 1), ({"stale": True}, 0)):
            payload = {"status": "partial", "response_seq": 3, "records": [_rec(1)], **extra}
            res = cg.collect_grouped_changes(10, [_req()], lambda _s, p=payload: p, expected_seq=3)
            self.assertEqual((res["summary"]["instruction_count"], res["summary"]["uncomparable_count"],
                              res["no_change_confirmed"]), (count, 1, False), extra)

    def test_uncoded_drugs_are_never_merged_by_name_alone(self):
        def uncoded(rp_no=1, **extra):
            return _rec(1, drug_code="", code_system="", drug_name="合成薬", rp_no=rp_no, **extra)

        def count(*rows):
            return cg.group_change_records(10, list(rows))["summary"]["affected_drug_count"]

        rp_only = {"prescription_id": 101, "version": 1, "rp_no": 1}
        for refs in ({"before_ref": None, "after_ref": None}, {"before_ref": None, "after_ref": rp_only}):
            self.assertEqual(count(uncoded(1, **refs),
                                   uncoded(2, **{**refs, "after_ref": refs["after_ref"] and {**rp_only, "rp_no": 2}})),
                                   2)
            self.assertEqual(count(uncoded(**refs), uncoded(**refs)), 2)
        for key in ("X", "code:X", "name:合成薬", "unkeyed:abc", "generic:合成薬", "合成薬:錠", "Name:合成薬", "hot:合成薬"):
            self.assertEqual(count(uncoded(drug_key=key), _rec(2, drug_code="", code_system="", drug_name="合成薬",
                drug_key=key)), 2, key)
        # 同じ行に理由が2つあっても1薬
        self.assertEqual(count(uncoded(), uncoded(instruction_id="inst-dose", change_kind="dose",
                                                  dose_diff={"before": "1錠", "after": "2錠"})), 1)

    def _not_confirmed(self, rec, **payload):
        """直接・一覧応答・辞書応答のどの経路でも「変更なし」を確定しない。"""
        for res in (cg.group_change_records(10, [rec]),
                    cg.collect_grouped_changes(10, [_req()], lambda _s: [rec]),
                    cg.collect_grouped_changes(10, [_req()], lambda _s: {"status": "ready", "records": [rec],
                        **payload})):
            self.assertEqual((res["status"], res["no_change_confirmed"], res["summary"]["uncomparable_reasons"]),
                             (cg.STATUS_UNCOMPARABLE, False, ["undecidable"]), rec)
            self.assertEqual(res["uncomparable"][0]["detail_reason"], "incomplete_record", rec)

    def _unchanged(self, **extra):
        return _rec(1, **{"change_kind": "none", "timing_diff": None, **extra})

    def test_unreadable_difference_shapes_never_confirm_no_change(self):
        change = {"axis": "dose", "before": "1錠", "after": "2錠"}
        for extra in ({"differences": [change]}, {"differences": "用量増"}, {"differences": True}, {"differences": []},
                      {"differences": {"days": {"before": 7, "after": 14}}}, {"input_required": [1]},
                      {"dose_change": "1錠→2錠"}, {"change_kind": ["stop"]}, {"change_kind": True},
                      {"relation": ["stop"]}, {"relation": "dose"}):
            self._not_confirmed(self._unchanged(status="unchanged", **extra))
            self._not_confirmed(self._unchanged(**extra))
        self._not_confirmed(self._unchanged(status=["cancelled"]))

    def test_no_change_needs_an_explicit_signal_and_both_line_refs(self):
        rec = self._unchanged(change_kind=None, relation="none", role="new", before_ref=None)
        rec["starts_on"] = rec.pop("effective_period")["starts_on"]
        self._not_confirmed(rec)
        for extra in ({"change_kind": None, "relation": "none"}, {"before_ref": None}, {"after_ref": None},
                      {"role": "new"}, {"role": "temporary"}, {"confirmation": "pending"},
                      {"continuity_proven": False}, {"period_proven": False}, {"timings_proven": False},
                      {"origin_proven": False}, {"recreated": True}):
            self._not_confirmed(self._unchanged(**extra))
        for side in ("before_ref", "after_ref"):
            self._not_confirmed(self._unchanged(status="unchanged", **{side: None}))
        bare = cg.group_change_records(10, [{"patient_id": 10, "status": "unchanged"}])
        self.assertEqual((bare["no_change_confirmed"], bare["uncomparable"][0]["detail_reason"]),
                         (False, "incomplete_record"))
        for extra in ({}, {"relation": "none", "role": "continue", "confirmation": "confirmed"},
                      {"change_kind": None, "status": "unchanged"}):
            res = cg.group_change_records(10, [self._unchanged(**extra)])
            self.assertEqual((res["status"], res["no_change_confirmed"]), (cg.STATUS_NO_CHANGE, True), extra)

    def test_response_with_unread_content_never_confirms_no_change(self):
        for payload in ({"status": "unchanged", "differences": {"dose": "増"}},
                        {"status": "ready", "records": [], "dose_diff": "増"},
                        {"status": "unchanged", "confirmation": "pending"},
                        {"status": "changed", "records": [self._unchanged()]}):
            res = cg.collect_grouped_changes(10, [_req()], lambda _s, p=payload: p)
            self.assertEqual((res["status"], res["no_change_confirmed"]), (cg.STATUS_UNCOMPARABLE, False), payload)
        res = cg.group_change_records(10, [self._unchanged()], comparison_status="changed")
        self.assertEqual((res["status"], res["no_change_confirmed"]), (cg.STATUS_UNCOMPARABLE, False))

    def test_relation_is_read_in_its_own_vocabulary(self):
        def run(**extra):
            return cg.group_change_records(10, [_rec(1, timing_diff=None, **extra)])

        for relation in ("stop", "hold"):
            res = run(change_kind=None, relation=relation, after_ref=None)
            self.assertEqual((res["summary"]["instruction_count"], res["groups"][0]["relation"],
                              res["groups"][0]["change_kind"]), (1, relation, None), relation)
        for extra, reason in (({"change_kind": None, "relation": "add", "before_ref": None}, "unproved_continuity"),
                              ({"change_kind": None, "relation": "unknown"}, "unknown_change_kind"),
                              ({"change_kind": None, "relation": "replace", "ends_on": None}, "unproved_period")):
            if "ends_on" in extra:
                extra = {**extra, "effective_period": {"starts_on": "2027-01-10"}}
            self.assertIn(reason, run(**extra)["groups"][0]["unproved_reasons"], extra)
        both = run(change_kind="dose", relation="total")
        self.assertEqual((both["summary"]["instruction_count"], both["groups"][0]["change_kind"],
                          both["groups"][0]["relation"]), (1, "dose", "total"))
        res = run(change_kind="none", relation="stop")
        self.assertEqual((res["summary"]["instruction_count"], res["uncomparable"][0]["detail_reason"]),
                         (0, "alias_mismatch"))

    def test_conflicting_aliases_and_unclear_flags_never_prove(self):
        for extra in ({"change_kind": "unchanged", "relation": "add"}, {"starts_on": "2027-02-01"}):
            res = cg.group_change_records(10, [{**_rec(1), **extra}])
            self.assertEqual((res["summary"]["instruction_count"], res["uncomparable"][0]["detail_reason"]),
                             (0, "alias_mismatch"), extra)
        for extra in ({"stale": 1}, {"withdrawn": 1}, {"delayed": "no"}, {"unreadable_direction": 1},
                      {"evidence_matched": 0}, {"comparable": 0}):
            self.assertEqual(cg.group_change_records(10, [_rec(1, **extra)])["status"], cg.STATUS_UNCOMPARABLE, extra)
        for extra in ({"recreated": 1}, {"continuity_proven": 0}, {"period_proven": 0}, {"timings_proven": 0},
                      {"origin_proven": 0},
                      {"before_ref": {"line_id": "B-1"}, "after_ref": {"line_id": "B-1"}}):
            res = cg.group_change_records(10, [_rec(1, **extra)])
            self.assertEqual((res["summary"]["instruction_count"], res["summary"]["diff_count"]), (0, 1), extra)
        for diffs, extra in (({"dose": None}, {"dose_diff": "増"}), ({"input_required": None},
            {"input_required": True})):
            res = cg.group_change_records(10, [_rec(1, status="unchanged", change_kind="none", timing_diff=None,
                                                    differences=diffs, **extra)])
            self.assertEqual((res["no_change_confirmed"], res["summary"]["total_change_units"]), (False, 1), diffs)


if __name__ == "__main__":
    unittest.main()
