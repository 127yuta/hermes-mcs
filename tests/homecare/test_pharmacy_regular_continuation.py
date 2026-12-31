"""定期内服の前回確定終了日の翌日と剤単位集約（#1806）と実DB照合（#1807）— 完全合成データ。"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_api as api
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_continuation as cont
import pharmacy_supply as supply
import test_pharmacy_care_transitions as care
from test_pharmacy_carryover import _ResidualBook
from test_pharmacy_medication_changes import _drug, _item, _world


def _entry(pos=1, rp_no=1, *, prev_start="2026-12-18", prev_end="2026-12-31", prev_days=14,
           cur_days=14, prev_rx_extra=None, prev_extra=None, cur_extra=None, **extra):
    prev_rx = {"prescription_id": 101, "version": 2, "prescription_kind": "regular",
               "period_confirmed_by": 10, "period_confirmed_at": 1735600000.0, **(prev_rx_extra or {})}
    prev_line = {"position": pos, "stored_position": pos, "line_kind": "regular",
                 "direction": {"form": "1", "supplements": []},
                 "started_on": prev_start, "ended_on": prev_end, "days": prev_days, **(prev_extra or {})}
    cur_line = {"position": pos, "rp_no": rp_no, "line_kind": "regular",
                "direction": {"form": "1", "supplements": []}, "days": cur_days, **(cur_extra or {})}
    return {"current_line": cur_line, "previous_prescription": prev_rx, "previous_line": prev_line, **extra}


def test_per_rp_next_day_gap_and_days_change_keep_start():
    cur_h = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
    entries = [_entry(1, 1), _entry(2, 2, prev_start="2026-12-25", prev_end="2027-01-07")]
    res = cont.plan_continuation(cur_h, entries)
    assert [(r["auto_started_on"], r["auto_ended_on"]) for r in res["lines"]] == [
        ("2027-01-01", "2027-01-14"), ("2027-01-08", "2027-01-21")]
    assert [g["aggregated"] for g in res["rp_groups"]] == [True, True]
    a, b = cont.plan_continuation({"issued_on": "2027-01-03", "prescription_kind": "regular"}, entries)["lines"]
    assert a["decision"] == cont.REFERENCE_ONLY and a["auto_started_on"] is None and a["reference_started_on"] == "2027-01-01"
    assert a["issued_gap"] == {"direction": "gap", "days": 2, "label": "2日空く"}
    assert b["decision"] == cont.AUTO_INITIAL and (b["auto_started_on"], b["auto_ended_on"]) == ("2027-01-08", "2027-01-21")
    res_28 = cont.plan_continuation(cur_h, [_entry(1, 1, cur_days=28), _entry(2, 2, prev_start="2026-12-25", prev_end="2027-01-07", cur_days=28)])
    assert [(r["auto_started_on"], r["auto_ended_on"]) for r in res_28["lines"]] == [("2027-01-01", "2027-01-28"), ("2027-01-08", "2027-02-04")]
    prov = cont.plan_continuation({"issued_on": "", "prescription_kind": "regular"}, [entries[0]])
    assert prov["provisional"] is True and prov["lines"][0]["auto_started_on"] is None and prov["lines"][0]["reference_started_on"] == "2027-01-01"
    for entered, exp in (("2026-12-30", {"direction": "overlap", "days": 2, "label": "2日重なる"}),
                         ("2027-01-01", {"direction": "match", "days": 0, "label": "一致"}),
                         ("2027-01-04", {"direction": "gap", "days": 3, "label": "3日空く"})):
        row = cont.evaluate_line(cur_h, _entry(1, 1, cur_extra={"started_on": entered}))
        assert row["decision"] == cont.REFERENCE_ONLY and row["auto_started_on"] is None and row["existing_diff"] == exp
    for prev_role in ("new", "added"):
        assert cont.evaluate_line(cur_h, _entry(prev_extra={"role": prev_role}))["auto_started_on"] == "2027-01-01"
    for extra, reason in (({"ended_on": "2027-01-10"}, "existing_end_preserved"), ({"manual_override": True}, "individual_edit_preserved"), ({"individually_edited": True}, "individual_edit_preserved")):
        row = cont.evaluate_line(cur_h, _entry(1, 1, cur_extra=extra))
        assert row["decision"] == cont.REFERENCE_ONLY and row["auto_started_on"] is None and reason in row["reasons"]


def test_calendar_boundaries_and_zero_auto_dates_from_reference_info():
    for p_s, p_e, issued, c_d, exp_s, exp_e in (
        ("2028-02-15", "2028-02-28", "2028-02-25", 1, "2028-02-29", "2028-02-29"),
        ("2027-02-15", "2027-02-28", "2027-02-25", 1, "2027-03-01", "2027-03-01"),
        ("2026-12-18", "2026-12-31", "2026-12-28", 999, "2027-01-01", "2029-09-25"),
    ):
        row = cont.evaluate_line({"issued_on": issued, "prescription_kind": "regular"},
                                 _entry(1, 1, prev_start=p_s, prev_end=p_e, cur_days=c_d))
        assert row["decision"] == cont.AUTO_INITIAL and (row["auto_started_on"], row["auto_ended_on"]) == (exp_s, exp_e)
    mismatch_item, subst_item = _entry(prev_end="2027-01-02"), _entry(prev_extra={"date_source": "supply_next"})
    bad = [
        (_entry(cur_days=0), "invalid_current_days"), (_entry(cur_days=1000), "invalid_current_days"),
        (_entry(cur_days=True), "invalid_current_days"), (_entry(prev_start=None), "previous_period_missing"),
        (_entry(prev_start="2026-12-31", prev_end="2026-12-20"), "previous_period_reversed"),
        (_entry(prev_start="9999-12-18", prev_end="9999-12-31"), "date_out_of_range"),
        (mismatch_item, "explicit_end_mismatch"), (subst_item, "substituted_date_forbidden"),
        (_entry(prev_start=None, prev_end=None, prev_extra={"dispensed_on": "2026-12-20", "expected_ended_on": "2026-12-31"}), "substituted_date_forbidden"),
        (_entry(prev_extra={"date_source": "supply_runout"}), "substituted_date_forbidden"),
        (_entry(cur_extra={"role": "unknown"}), "role_unconfirmed"), (_entry(cur_extra={"role": ["new"]}), "role_unconfirmed"),
        (_entry(prev_extra={"role": "unknown"}), "role_unconfirmed"), (_entry(prev_extra={"role": ["continue"]}), "role_unconfirmed"),
        (_entry(assessment="hold"), "mid_course_change"), (_entry(assessment={"reasons": 123}), "mid_course_change"),
        (_entry(assessment={"hold": True, "reasons": " "}), "mid_course_change"), (_entry(assessment={"reasons": "discharge_old_packet"}), "discharge_old_packet"),
        (_entry(match_status="ambiguous"), "match_ambiguous"), (_entry(match_status="duplicate"), "match_duplicate"),
        (_entry(match_status="interrupted"), "match_interrupted"), (_entry(match_status="resumed"), "match_resumed"),
        (_entry(match_status="unresolved_change"), "match_unresolved_change"), (_entry(match_status="conflict"), "match_conflict"),
        (_entry(match_status=["ambiguous"]), "match_unconfirmed"),
    ] + [(_entry(prev_rx_extra=rx), r) for rx, r in (
        ({"period_confirmed_by": "   "}, "period_unconfirmed"), ({"period_confirmed_by": -1}, "period_unconfirmed"),
        ({"period_confirmed": 0}, "period_unconfirmed"), ({"voided_at": 1735600001.0}, "previous_voided"), ({"voided_at": 0.0}, "previous_voided"),
        ({"version": None}, "previous_version_mismatch"), ({"version": 1, "current_version": True}, "previous_version_mismatch"),
        ({"version": 1, "period_confirmed_version": True}, "period_version_mismatch"),
        ({"period_consistent": 0}, "period_version_mismatch"), ({"fill_review": True}, "split_refill_unknown"),
    )] + [(_entry(**{k: {"split_refill_unknown": True}}), "split_refill_unknown") for k in ("prev_extra", "cur_extra")
    ] + [(_entry(cur_extra={"direction": d, "form": "1"}), "unreadable_direction")
         for d in (None, "corrupted", {"form": "1", "supplements": 123}, {"form": "1", "supplements": [{"kind": "bogus"}]},
                   {"form": "1", "supplements": [{"kind": ["1"]}]}, {"form": "1", "supplements": [{"kind": "2"}]})] + [
        (_entry(**{k: x}), "unreadable_direction") for k in ("cur_extra", "prev_extra")
        for x in ({"direction": None, "unreadable_direction": True}, {"direction": None, "form": "1"})]
    cur_h = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
    for item, reason in bad:
        row = cont.evaluate_line(cur_h, item)
        assert row["decision"] == cont.REFERENCE_ONLY and row["auto_started_on"] is None and row["auto_ended_on"] is None
        assert reason in row["reasons"]
    mismatch = cont.evaluate_line(cur_h, mismatch_item)
    assert mismatch["reference_started_on"] == "2027-01-03" and mismatch["basis"]["previous_ended_on"] == "2027-01-02"
    assert cont.evaluate_line(cur_h, subst_item)["reference_started_on"] is None
    assert cont.evaluate_line(cur_h, _entry(prev_extra={"direction": None, "unreadable_direction": True}))["reference_started_on"] == "2027-01-01"
    pack = cont.evaluate_line(cur_h, _entry(cur_extra={"direction": {"form": "1", "supplements": [{"kind": "2", "text": "一包化"}]}}))
    assert pack["decision"] == cont.AUTO_INITIAL and pack["auto_started_on"] == "2027-01-01"
    for blank in ("", " "):
        assert cont.evaluate_line(cur_h, _entry(assessment={"hold": False, "reasons": blank}))["auto_started_on"] == "2027-01-01"


def test_dispense_breakdown_vs_post_inquiry_effective_days_without_double_count():
    c28 = cont.evaluate_line({"issued_on": "2026-01-25", "prescription_kind": "regular"},
                             _entry(prev_start="2026-01-01", prev_end="2026-01-28", prev_days=28, cur_days=28,
                                    prev_extra={"dispensed_days": 21, "on_hand_days": 7, "coverage_confirmed": True}))
    assert c28["decision"] == cont.AUTO_INITIAL and (c28["auto_started_on"], c28["auto_ended_on"]) == ("2026-01-29", "2026-02-25")
    c21 = cont.evaluate_line({"issued_on": "2026-01-20", "prescription_kind": "regular"},
                             _entry(prev_start="2026-01-01", prev_end="2026-01-21", prev_days=21, cur_days=21,
                                    prev_extra={"original_days": 28}))
    assert c21["decision"] == cont.AUTO_INITIAL and (c21["auto_started_on"], c21["auto_ended_on"]) == ("2026-01-22", "2026-02-11")
    for extra in ({"dispensed_days": 21, "on_hand_days": 7}, {"dispensed_days": 21, "on_hand_days": 7, "coverage_confirmed": 0},
                  {"dispensed_days": 21, "on_hand_days": None, "coverage_confirmed": True}, {"dispensed_days": 21, "on_hand_days": 5, "coverage_confirmed": True},
                  {"dispensed_days": 21, "on_hand_days": 7, "breakdown_ambiguous": True, "coverage_confirmed": True}):
        row = cont.evaluate_line({"issued_on": "2026-01-25", "prescription_kind": "regular"},
                                 _entry(prev_start="2026-01-01", prev_end="2026-01-28", prev_days=28, cur_days=28, prev_extra=extra))
        assert row["decision"] == cont.REFERENCE_ONLY and row["auto_started_on"] is None and "ambiguous_dispense_breakdown" in row["reasons"]


def test_exclusions_mixed_rp_isolation_order_timezone_and_immutability():
    import pytest

    cur_h = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
    for kind in ("temporary", "", None):
        assert cont.evaluate_line({"issued_on": "2026-12-28", "prescription_kind": kind}, _entry())["decision"] == cont.EXCLUDED
    for item in (
        _entry(cur_extra={"deleted": True}), _entry(cur_extra={"role": "bridge"}),
        _entry(prev_extra={"deleted": True}), _entry(prev_extra={"role": "temporary"}), _entry(prev_extra={"role": "bridge"}),
        _entry(cur_extra={"line_kind": "prn", "direction": None, "unreadable_direction": True}),
        _entry(cur_extra={"line_kind": ["regular"]}), _entry(cur_extra={"form": ["1"]}),
        _entry(cur_extra={"schedule_instructions": [{"kind": "schedule"}]}),
        _entry(prev_rx_extra={"prescription_kind": "temporary"}), _entry(prev_extra={"interval_days": 2}),
        *(_entry(**{k: {"direction": {"form": "1", "supplements": [{"kind": "5", "text": "月曜日のみ服用"}]}}}) for k in ("cur_extra", "prev_extra")),
    ):
        assert cont.evaluate_line(cur_h, item)["decision"] == cont.EXCLUDED
    entries = [
        _entry(1, 1, cur_extra={"role": "new"}), _entry(2, 2, cur_extra={"line_kind": "prn", "direction": {"form": "2", "supplements": []}}),
        _entry(3, 3, cur_extra={"line_kind": "topical", "direction": {"form": "3", "supplements": []}}), _entry(4, 4, cur_extra={"line_kind": "injection", "direction": {"form": "5", "supplements": []}}),
        _entry(5, 5, cur_extra={"special_schedule": "weekly"}), _entry(6, 6, cur_extra={"interval_days": 2}), _entry(7, 7, cur_extra={"special_schedule": "rest_cycle"}),
        _entry(8, 8, cur_extra={"direction": {"form": "1", "supplements": [{"kind": "1", "text": "漸減"}]}}), _entry(9, 9, cur_extra={"partial_start_uncertain": True}),
        _entry(10, 10), _entry(11, 10, cur_extra={"role": "added"}), _entry(12, 11), _entry(13, 11, prev_start="2026-12-25", prev_end="2027-01-07"),
        _entry(14, 12, assessment={"hold": True, "reasons": ["discharge_old_packet"]}), _entry(15, 13), _entry(16, 13), _entry(17, None),
    ]
    before_cur, before_entries = copy.deepcopy(cur_h), copy.deepcopy(entries)
    res = cont.plan_continuation(cur_h, entries)
    assert cur_h == before_cur and entries == before_entries
    by_rp, by_pos = {g["rp_no"]: g for g in res["rp_groups"]}, {r["position"]: r for r in res["lines"]}
    assert all(by_rp[i]["auto_started_on"] is None for i in range(1, 13))
    assert by_pos[9]["decision"] == cont.REFERENCE_ONLY and "partial_start_uncertain" in by_pos[9]["reasons"]
    assert by_pos[10]["auto_started_on"] is None and "rp_mixed_eligibility" in by_rp[10]["reasons"]
    assert by_pos[12]["auto_started_on"] is None and by_pos[13]["auto_started_on"] is None and "rp_start_split" in by_rp[11]["reasons"]
    assert by_rp[12]["decision"] == cont.REFERENCE_ONLY and "discharge_old_packet" in by_rp[12]["reasons"]
    assert by_rp[13]["decision"] == cont.AUTO_INITIAL and by_rp[13]["aggregated"] is True and by_rp[None]["aggregated"] is False
    assert by_rp[None]["decision"] == cont.AUTO_INITIAL and cont.plan_continuation(cur_h, list(reversed(entries))) == res
    old_tz = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "America/Los_Angeles"
        if hasattr(time, "tzset"):
            time.tzset()
        assert cont.plan_continuation(cur_h, entries) == res
    finally:
        os.environ.pop("TZ", None) if old_tz is None else os.environ.__setitem__("TZ", old_tz)
        if hasattr(time, "tzset"):
            time.tzset()
    for fn, args in ((cont.evaluate_line, ("bad", _entry())), (cont.evaluate_line, (cur_h, _entry(pos=0))),
                     (cont.plan_continuation, (cur_h, "bad")), (cont.plan_continuation, (cur_h, [_entry(1, 1), _entry(1, 1)]))):
        with pytest.raises(cont.InvalidFields):
            fn(*args)


class TestContinuationFromLedger(TestCase):
    """一時DBの処方・引継ぎ判定・補正を通した継続案。どの照合もDBと入力を変えない。"""

    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.ctx = SimpleNamespace(allowed=None, care_events=None)

    def confirmed(self, drugs=None, issued="2026-12-18", **fields):
        drugs = drugs or [_drug("A", 1, days=14, started_on="2026-12-18"),
                          _drug("B", 2, days=14, started_on="2026-12-25")]
        rx = self.w.create(issued, drugs, **fields)
        return prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                             registry=kit.REGISTRY, actor=self.w.actor)

    def draft(self, drugs=None, day="2026-12-28", **fields):
        drugs = drugs or [_drug("A", 1, days=14), _drug("B", 2, days=14)]
        return prescriptions.draft(self.db, self.w.values(day, drugs, **fields))

    def read(self, current, **kwargs):
        before, changes = copy.deepcopy(current), self.db.total_changes
        try:
            return cont.read(self.db, current, self.ctx, **kwargs)
        finally:
            self.assertEqual((changes, before), (self.db.total_changes, current))

    def starts(self, result):
        return [line["auto_started_on"] for line in result["lines"]]

    def correct(self, old, kind, on):
        return supply.adjust(self.db, {"patient_id": self.w.pid, "kind": kind, "adjusted_on": on, "reason": "合成の確認",
                                       "basis_prescription_id": old["prescription_id"]},
                             actor=self.w.actor, registry=kit.REGISTRY, expected_basis_version=old["version"])

    def test_draft_and_saved_prescription_use_the_confirmed_course_of_each_line(self):
        self.confirmed()

        def saved():
            return self.w.saved_course(self.w.create("2026-12-28", [_drug("A", 1, days=14), _drug("B", 2, days=14)]))

        for make in (self.draft, saved):
            result = self.read(make())
            self.assertEqual([(line["auto_started_on"], line["auto_ended_on"]) for line in result["lines"]],
                             [("2027-01-01", "2027-01-14"), ("2027-01-08", "2027-01-21")])
            self.assertEqual([group["aggregated"] for group in result["rp_groups"]], [True, True])
            self.assertEqual((result["approval"], result["actual"], result["disabled"]), (False, False, False))

    def test_entered_date_is_kept_with_the_gap_and_an_independent_rp_still_continues(self):
        self.confirmed()
        current = self.w.create("2026-12-28", [_drug("A", days=14, started_on="2027-01-03"), _drug("B", 2, days=14)])
        a, b = self.read(self.w.saved_course(current))["lines"]
        self.assertEqual((a["decision"], a["auto_started_on"], a["existing_started_on"], a["reference_started_on"]),
                         (cont.REFERENCE_ONLY, None, "2027-01-03", "2027-01-01"))
        self.assertEqual((a["existing_diff"]["direction"], a["existing_diff"]["days"]), ("gap", 2))
        self.assertEqual(b["auto_started_on"], "2027-01-08")

    def test_different_prior_end_dates_hold_only_the_regrouped_rp(self):
        self.confirmed([_drug("A", days=14, started_on="2026-12-18"), _drug("B", 2, days=14, started_on="2026-12-25"),
                        _drug("C", 3, days=14, started_on="2026-12-18")])
        draft = self.draft([_drug("A"), _drug("B"), _drug("C", 2)])
        result = self.read(draft)
        self.assertEqual(self.starts(result), [None, None, "2027-01-01"])
        self.assertEqual([r["reference_started_on"] for r in result["lines"][:2]], ["2027-01-01", "2027-01-08"])
        self.assertIn("rp_start_split", result["rp_groups"][0]["reasons"])
        self.assertTrue(result["rp_groups"][1]["aggregated"])

    def test_late_issue_dose_change_and_new_drug_hold_only_their_own_lines(self):
        self.confirmed()
        late = self.read(self.draft(day="2027-01-03"))
        self.assertEqual(self.starts(late), [None, "2027-01-08"])
        self.assertIn("issued_on_after_next_day", late["lines"][0]["reasons"])
        changed = self.read(self.draft([_drug("A", 1, amount="2"), _drug("B", 2), _drug("C", 3)]))
        self.assertEqual(self.starts(changed), [None, "2027-01-08", None])
        self.assertEqual([line["decision"] for line in changed["lines"]],
                         [cont.REFERENCE_ONLY, cont.AUTO_INITIAL, cont.EXCLUDED])
        self.assertIn("match_unresolved_change", changed["lines"][0]["reasons"])

    def test_only_a_live_runout_correction_of_the_same_source_holds_the_related_line(self):
        old = self.confirmed()
        for kind, on, expected_a in (("next", "2027-01-20", "2027-01-01"), ("runout", "2027-01-03", None)):
            adjustment = self.correct(old, kind, on)
            result = self.read(self.draft())
            self.assertEqual(self.starts(result), [expected_a, "2027-01-08"])
            supply.clear(self.db, adjustment["adjustment_id"], expected_version=adjustment["version"],
                         actor=self.w.actor, registry=kit.REGISTRY)
            self.assertEqual(self.starts(self.read(self.draft())), ["2027-01-01", "2027-01-08"])
        other = self.confirmed([_drug("D", 1, days=7, started_on="2026-12-18")], department="合成別科")
        self.correct(other, "runout", "2027-01-03")
        self.assertEqual(self.starts(self.read(self.draft())), ["2027-01-01", "2027-01-08"])

    def test_a_temporary_stop_of_the_same_drug_is_rechecked_when_the_range_is_extended(self):
        old = self.confirmed()
        short, long = self.draft([_drug("A", 1, days=7), _drug("B", 2, days=14)]), self.draft()
        previous = {"prescription_id": old["prescription_id"], "version": old["version"], "position": 1}
        before = self.read(long)
        self.w.create("2026-12-27", [_drug("C", 1, days=1)], kind="temporary",
                      changes=[_item("stop", previous=previous, start="2027-01-10")])
        stopped = {days: self.read(current) for days, current in ((7, short), (14, long))}
        for days, result in stopped.items():
            line = result["lines"][0]
            reasons = {reason for finding in line["extension"]["findings"] for reason in finding["reasons"]}
            self.assertEqual("stop" in reasons, days == 14)
            self.assertEqual(result["lines"][1]["auto_started_on"], "2027-01-08")
        self.assertIsNone(stopped[14]["lines"][0]["auto_started_on"])
        self.assertEqual(stopped[14]["lines"][0]["extension"]["ends_on"], "2027-01-14")
        with self.assertRaises(Conflict):
            self.read(long, revision=before["revision"])
        self.assertEqual(self.read(long, revision=stopped[14]["revision"]), stopped[14])

    def test_entered_dates_set_the_range_that_is_rechecked_for_a_stop(self):
        old = self.confirmed()
        previous = {"prescription_id": old["prescription_id"], "version": old["version"], "position": 1}
        self.w.create("2026-12-27", [_drug("C", 1, days=1)], kind="temporary",
                      changes=[_item("stop", previous=previous, start="2027-01-16")])
        for entered, expected_range, stopped in (
                ({}, ("2027-01-01", "2027-01-14"), False),
                ({"ended_on": "2027-01-20"}, ("2027-01-01", "2027-01-20"), True),
                ({"started_on": "2027-01-05"}, ("2027-01-05", "2027-01-18"), True),
                ({"ended_on": "2027-01-07"}, ("2027-01-01", "2027-01-07"), False)):
            with self.subTest(entered=entered):
                line = self.read(self.draft([_drug("A", 1, days=14, **entered), _drug("B", 2, days=14)]))["lines"][0]
                extension = line["extension"]
                self.assertEqual((extension["starts_on"], extension["ends_on"]), expected_range)
                self.assertEqual(extension["fixed_end"], entered.get("ended_on"))
                self.assertEqual([finding["starts_on"] for finding in extension["findings"]
                                  if "stop" in finding["reasons"]], ["2027-01-16"] if stopped else [])

    def twice_daily(self):
        slots = {"slots": ("morning", "evening"), "amount": "2", "days": 14}
        old = self.confirmed([_drug("A", 1, started_on="2026-12-18", **slots),
                              _drug("B", 2, started_on="2026-12-25", **slots)])
        previous = {"prescription_id": old["prescription_id"], "version": old["version"], "position": 1}
        return previous, lambda: self.draft([_drug("A", 1, **slots), _drug("B", 2, **slots)])

    def test_temporary_bridge_of_the_same_drug_holds_only_it(self):
        previous, draft = self.twice_daily()
        self.w.create("2026-12-27", [_drug("A", 1, days=3, slots=("morning", "evening"), amount="2")],
                      kind="temporary", changes=[_item("add", role="bridge", previous=previous,
                                                       start="2027-01-03", ends_on="2027-01-05")])
        result = self.read(draft())
        self.assertEqual(self.starts(result), [None, "2027-01-08"])
        self.assertIn("bridge_overlap", result["lines"][0]["reasons"])
        self.assertEqual({(f["starts_on"], f["ends_on"]) for f in result["lines"][0]["extension"]["findings"]},
                         {("2027-01-03", "2027-01-05")})

    def test_a_switch_during_the_day_holds_only_that_line_from_its_slot(self):
        previous, draft = self.twice_daily()
        self.w.create("2026-12-27", [_drug("C", 1, days=3, slots=("morning", "evening"), amount="2")],
                      kind="temporary", changes=[_item("switch", previous=previous, start="2027-01-05",
                                                       first_timing="evening")])
        result = self.read(draft())
        self.assertEqual(self.starts(result), [None, "2027-01-08"])
        self.assertIn("switch", result["lines"][0]["reasons"])
        self.assertEqual({f["timing"]: f["starts_on"] for f in result["lines"][0]["extension"]["findings"]},
                         {"morning": "2027-01-06", "evening": "2027-01-05"})

    def test_a_partial_day_stop_stays_at_its_slot_inside_the_entered_range(self):
        previous, _ = self.twice_daily()
        self.w.create("2026-12-27", [_drug("C", 1, days=1)], kind="temporary",
                      changes=[_item("stop", previous=previous, start="2027-01-16", timings=["evening"])])
        for entered, timings in (({}, set()), ({"ended_on": "2027-01-20"}, {"evening"}),
                                 ({"started_on": "2027-01-05"}, {"evening"}), ({"ended_on": "2027-01-07"}, set())):
            with self.subTest(entered=entered):
                slots = {"slots": ("morning", "evening"), "amount": "2", "days": 14}
                result = self.read(self.draft([_drug("A", 1, **slots, **entered), _drug("B", 2, **slots)]))
                findings = result["lines"][0]["extension"]["findings"]
                self.assertEqual({finding["timing"] for finding in findings}, timings)
                self.assertEqual(self.starts(result)[1], "2027-01-08")

    def test_a_drug_from_another_department_is_not_a_previous_match(self):
        self.confirmed()
        self.confirmed([_drug("D", 1, days=14, started_on="2026-12-18")], department="合成別科")
        result = self.read(self.draft([_drug("A", 1, days=14), _drug("B", 2, days=14), _drug("D", 3, days=14)]))
        self.assertEqual(self.starts(result), ["2027-01-01", "2027-01-08", None])
        self.assertEqual((result["lines"][2]["decision"], result["lines"][2]["reasons"]),
                         (cont.EXCLUDED, ["no_previous_match"]))

    def test_a_packet_left_from_before_discharge_holds_only_its_drug(self):
        old = self.confirmed()
        self.patient, self.actor = self.w.pid, self.w.actor
        packet = care.CareTransitions.observe(self, old)
        result = self.read(self.draft())
        self.assertEqual(self.starts(result), [None, "2027-01-08"])
        self.assertEqual([f["kind"] for f in result["lines"][0]["extension"]["findings"]], ["home-observations"])
        care.CareTransitions.observe(self, old, previous=packet, cancelled=True)
        self.assertEqual(self.starts(self.read(self.draft())), ["2027-01-01", "2027-01-08"])

    def test_residual_stock_and_its_use_hold_only_the_related_line(self):
        book = _ResidualBook(self, self.ctx)

        def drugs(**extra):
            return book.drugs("AB", **extra)

        def use(op, item, **fields):
            return api.write(self.db, "residual." + op, {"item_key": item["item_key"], "expected_version": item["version"],
                             "prescription": old["prescription_id"], **fields},
                             actor=self.w.actor, registry=kit.REGISTRY)["record"]

        def count(rx):
            values = {key: rx["lines"][0][key] for key in ("drug_name", "code_system", "drug_code")}
            values.update(patient_id=self.w.pid, quantity=7, unit="錠", reuse=True)
            return api.write(self.db, "residual.save", {"values": values}, actor=self.w.actor)["record"]

        def read():
            return self.read(self.draft(drugs(), day="2027-01-01"))

        old = self.confirmed(drugs(started_on="2026-12-04"), issued="2026-12-04")
        count(self.confirmed([_drug("D", 1, days=7, started_on="2026-12-04")], issued="2026-12-04",
                             department="合成別科"))
        both = ["2027-01-01", "2027-01-01"]
        self.assertEqual(self.starts(read()), both)
        item = count(old)
        unused = read()
        self.assertEqual(self.starts(unused), [None, "2027-01-01"])
        self.assertIn("residual_review", unused["lines"][0]["reasons"])
        item = use("use", item, prescription_version=old["version"], days=7)
        unreconciled = read()
        self.assertEqual(self.starts(unreconciled), [None, "2027-01-01"])
        self.assertIn("allocation_review", unreconciled["lines"][0]["reasons"])
        # 同じ薬で日数と1日量を照合した場合だけ、28日から使用分を引き直さずに続ける。
        for options in ({"days": 20}, {"amount": "2"}, {"swapped": True}):
            with self.subTest(options=options):
                key = book.link(old, **options)
                self.assertEqual(self.starts(read()), [None, "2027-01-01"])
                book.unlink(key)
        book.link(old)
        line = read()["lines"][0]
        self.assertEqual((line["auto_started_on"], line["auto_ended_on"]), ("2027-01-01", "2027-01-28"))
        use("cancel-use", item, reason="合成の取消")
        cancelled = read()
        self.assertEqual(self.starts(cancelled), [None, "2027-01-01"])
        self.assertIn("residual_review", cancelled["lines"][0]["reasons"])

    def test_weekday_instruction_excludes_only_its_target(self):
        self.confirmed()
        rule = care._daily(1, 14)
        rule["value"] = {"pattern": "weekdays", "weekdays": ["mon"], "start_basis": "specified_date"}
        result = self.read(self.draft(instructions=[rule]))
        self.assertEqual(self.starts(result), [None, "2027-01-08"])
        self.assertIn("special_schedule", result["lines"][0]["reasons"])

    def test_a_date_hold_keeps_the_previous_packing(self):
        group = {"kind": "one_pack", "group_no": 1, "positions": [1, 2], "timings": []}
        drugs = [_drug("A", 1, days=14, started_on="2026-12-18"), _drug("B", 2, days=14, started_on="2026-12-18")]
        self.confirmed(drugs, prep_groups=[group])
        result = self.read(self.draft(day="2027-01-03"))
        self.assertEqual(self.starts(result), [None, None])
        for line in result["lines"]:
            self.assertEqual([(part["previous"], part["eligible"]) for part in line["packing"]], [(["one_pack"], True)])

    def test_pending_inquiry_holds_only_the_named_drug(self):
        old = self.confirmed()
        self.w.write("inquiry.save", {"values": {
            "patient_id": self.w.pid, "prescription_id": old["prescription_id"], "kind": "inquiry",
            "category": "residual", "target_drug": "合成薬A", "content": "合成の未回答"}})
        result = self.read(self.draft())
        self.assertEqual(self.starts(result), [None, "2027-01-08"])
        self.assertIn("inquiry_pending", result["lines"][0]["reasons"])

    def test_shortened_course_confirmed_then_reflected(self):
        self._shortened_course(confirm_first=True)

    def test_shortened_course_reflected_then_confirmed(self):
        self._shortened_course(confirm_first=False)

    def _shortened_course(self, *, confirm_first):
        day = "2027-01-01"
        old = self.confirmed([_drug("A", 1, started_on=day), _drug("B", 2, started_on=day)], issued=day)
        key = old["prescription_id"]
        current = self.draft([_drug("A", 1), _drug("B", 2)], day="2027-01-20")

        def confirm(rx):
            return prescriptions.confirm_periods(self.db, key, expected_version=rx["version"],
                                                 registry=kit.REGISTRY, actor=self.w.actor)

        def inquiry(op, row=None, **body):
            if row:
                body.update(id=row["inquiry_id"], expected_version=row["version"])
            return self.w.write("inquiry." + op, body)["record"]

        draft = inquiry("save", values=dict(patient_id=self.w.pid, prescription_id=key, kind="inquiry",
                                            category="residual", target_drug="合成薬A", content="合成の照会",
                                            rationale="合成の理由", to_whom="合成医", channel="phone"))
        sent = inquiry("send", draft, sent_at=day + "T09:00")
        answer = inquiry("answer", sent, answered_at=day + "T10:00", answer="合成薬Aを21日", answer_source="合成医")
        changed = self.w.values(day, [_drug("A", 1, days=21, started_on=day), _drug("B", 2, started_on=day)])
        changed.pop("patient_id")
        edited = self.w.update(old, **changed)
        if confirm_first:
            edited = confirm(edited)
            self.assertEqual(self.starts(self.read(current)), [None, "2027-01-29"])
        inquiry("resolve", answer, status="reflected", reflected_prescription_id=key, reflected_scope="合成薬A")
        if not confirm_first:
            edited = confirm(edited)

        def assert_undecided():
            # 短い処方の反映と期間の確定だけでは、手持ちを先に使うか期間を短縮するかは決まらない。
            result = self.read(current)
            self.assertEqual(self.starts(result), [None, "2027-01-29"])
            self.assertIn("residual_review", result["lines"][0]["reasons"])

        assert_undecided()
        confirmed = confirm(edited)
        assert_undecided()
        self.w.update(confirmed, **changed, note="合成の追記")
        result = self.read(current)
        self.assertEqual(self.starts(result), [None, "2027-01-29"])
        self.assertIn("inquiry_pending", result["lines"][0]["reasons"])

    def test_a_schedule_that_disappears_holds_only_its_previous_target(self):
        rule = care._daily(1, 14)
        rule.pop("starts_on"), rule.pop("ends_on")
        rule["value"] = {"pattern": "weekdays", "weekdays": ["mon"]}
        self.confirmed(instructions=[rule])
        result = self.read(self.draft())
        self.assertEqual(self.starts(result), [None, "2027-01-08"])
        self.assertIn("previous_special_schedule", result["lines"][0]["reasons"])

    def test_disabled_reads_nothing_and_scope_is_checked(self):
        self.confirmed()
        current = self.draft()
        statements = []
        self.db.set_trace_callback(statements.append)
        self.assertEqual(cont.read(self.db, current, self.ctx, disabled=True)["lines"], [])
        self.db.set_trace_callback(None)
        self.assertEqual(statements, [])
        with self.assertRaises((ValueError, InvalidFields)):
            cont.read(self.db, current, SimpleNamespace(allowed=frozenset(), care_events=None))
