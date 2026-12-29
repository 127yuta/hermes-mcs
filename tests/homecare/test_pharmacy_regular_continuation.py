"""定期内服の前回確定終了日の翌日と剤単位集約の純粋計算（#1806）— 完全合成データ。"""
from __future__ import annotations

import copy
import os
import time

import pytest

import pharmacy_regular_continuation as cont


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
