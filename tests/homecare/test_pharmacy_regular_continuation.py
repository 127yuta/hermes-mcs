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
    # 前回 A 2026/12/31・B 2027/1/7、今回処方日 12/28・各14日 -> A 1/1〜1/14、B 1/8〜1/21
    entries = [
        _entry(1, 1, prev_start="2026-12-18", prev_end="2026-12-31", prev_days=14, cur_days=14),
        _entry(2, 2, prev_start="2026-12-25", prev_end="2027-01-07", prev_days=14, cur_days=14),
    ]
    res = cont.plan_continuation({"issued_on": "2026-12-28", "prescription_kind": "regular"}, entries)
    assert [(r["auto_started_on"], r["auto_ended_on"]) for r in res["lines"]] == [
        ("2027-01-01", "2027-01-14"), ("2027-01-08", "2027-01-21")]
    assert [g["aggregated"] for g in res["rp_groups"]] == [True, True]

    # 今回処方日 1/3 -> Aのみ2日空く旨（自動遡及なし）、Bは1/8維持
    res_late = cont.plan_continuation({"issued_on": "2027-01-03", "prescription_kind": "regular"}, entries)
    a, b = res_late["lines"]
    assert a["decision"] == cont.REFERENCE_ONLY and a["auto_started_on"] is None
    assert a["reference_started_on"] == "2027-01-01" and a["issued_gap"] == {"direction": "gap", "days": 2, "label": "2日空く"}
    assert b["decision"] == cont.AUTO_INITIAL and (b["auto_started_on"], b["auto_ended_on"]) == ("2027-01-08", "2027-01-21")

    # 日数を14->28へ変更しても開始候補は不変
    entries_28 = [
        _entry(1, 1, prev_start="2026-12-18", prev_end="2026-12-31", prev_days=14, cur_days=28),
        _entry(2, 2, prev_start="2026-12-25", prev_end="2027-01-07", prev_days=14, cur_days=28),
    ]
    res_28 = cont.plan_continuation({"issued_on": "2026-12-28", "prescription_kind": "regular"}, entries_28)
    assert [(r["auto_started_on"], r["auto_ended_on"]) for r in res_28["lines"]] == [
        ("2027-01-01", "2027-01-28"), ("2027-01-08", "2027-02-04")]

    # 処方日未入力は仮表示、既入力開始日は保持し「○日重なる／○日空く」を返す
    prov = cont.plan_continuation({"issued_on": "", "prescription_kind": "regular"}, [entries[0]])
    assert prov["provisional"] is True and prov["lines"][0]["auto_started_on"] is None
    assert prov["lines"][0]["reference_started_on"] == "2027-01-01"
    overlap = cont.evaluate_line({"issued_on": "2026-12-28", "prescription_kind": "regular"},
                                 _entry(1, 1, cur_extra={"started_on": "2026-12-30"}))
    gap_in = cont.evaluate_line({"issued_on": "2026-12-28", "prescription_kind": "regular"},
                                _entry(1, 1, cur_extra={"started_on": "2027-01-04"}))
    assert overlap["decision"] == cont.REFERENCE_ONLY and overlap["auto_started_on"] is None
    assert overlap["existing_diff"] == {"direction": "overlap", "days": 2, "label": "2日重なる"}
    assert gap_in["existing_diff"] == {"direction": "gap", "days": 3, "label": "3日空く"}


def test_calendar_boundaries_and_zero_auto_dates_from_reference_info():
    # 閏年 2/28->2/29、非閏年 2/28->3/1、年越し、1日・999日
    for p_start, p_end, p_days, issued, c_days, exp_s, exp_e in (
        ("2028-02-15", "2028-02-28", 14, "2028-02-25", 1, "2028-02-29", "2028-02-29"),
        ("2027-02-15", "2027-02-28", 14, "2027-02-25", 1, "2027-03-01", "2027-03-01"),
        ("2026-12-18", "2026-12-31", 14, "2026-12-28", 999, "2027-01-01", "2029-09-25"),
    ):
        row = cont.evaluate_line({"issued_on": issued, "prescription_kind": "regular"},
                                 _entry(1, 1, prev_start=p_start, prev_end=p_end, prev_days=p_days, cur_days=c_days))
        assert row["decision"] == cont.AUTO_INITIAL and (row["auto_started_on"], row["auto_ended_on"]) == (exp_s, exp_e)

    # 範囲外・欠損・逆転・未確定・版不一致・明示終了相違・代用禁止はいずれも自動日付 0
    bad_entries = [
        (_entry(1, 1, cur_days=0), "invalid_current_days"),
        (_entry(1, 1, cur_days=1000), "invalid_current_days"),
        (_entry(1, 1, cur_days=True), "invalid_current_days"),
        (_entry(1, 1, prev_start=None, prev_end="2026-12-31"), "previous_period_missing"),
        (_entry(1, 1, prev_start="2026-12-31", prev_end="2026-12-20"), "previous_period_reversed"),
        (_entry(1, 1, prev_rx_extra={"period_confirmed_by": None, "period_confirmed_at": None}), "period_unconfirmed"),
        (_entry(1, 1, prev_rx_extra={"current_version": 3}), "previous_version_mismatch"),
        (_entry(1, 1, prev_start="2026-12-18", prev_end="2027-01-02", prev_days=14), "explicit_end_mismatch"),
        (_entry(1, 1, prev_start=None, prev_end=None,
                prev_extra={"dispensed_on": "2026-12-20", "expected_ended_on": "2026-12-31"}),
         "substituted_date_forbidden"),
        (_entry(1, 1, prev_extra={"date_source": "supply_next"}), "substituted_date_forbidden"),
        (_entry(1, 1, prev_extra={"date_source": "supply_runout"}), "substituted_date_forbidden"),
    ]
    for item, reason in bad_entries:
        row = cont.evaluate_line({"issued_on": "2026-12-28", "prescription_kind": "regular"}, item)
        assert row["decision"] == cont.REFERENCE_ONLY and row["auto_started_on"] is None and row["auto_ended_on"] is None
        assert reason in row["reasons"]
    mismatch = cont.evaluate_line({"issued_on": "2026-12-28", "prescription_kind": "regular"}, bad_entries[7][0])
    assert mismatch["reference_started_on"] == "2027-01-03" and mismatch["basis"]["previous_ended_on"] == "2027-01-02"
    assert cont.evaluate_line({"issued_on": "2026-12-28", "prescription_kind": "regular"},
                              bad_entries[9][0])["reference_started_on"] is None


def test_dispense_breakdown_vs_post_inquiry_effective_days_without_double_count():
    # 原処方28日（交付21日＋手元7日・適用期間 1/1〜1/28 確認済み）-> 1/29（二重加減算 0）
    c28 = cont.evaluate_line(
        {"issued_on": "2026-01-25", "prescription_kind": "regular"},
        _entry(1, 1, prev_start="2026-01-01", prev_end="2026-01-28", prev_days=28, cur_days=28,
               prev_extra={"dispensed_days": 21, "on_hand_days": 7, "coverage_confirmed": True}),
    )
    assert c28["decision"] == cont.AUTO_INITIAL and (c28["auto_started_on"], c28["auto_ended_on"]) == ("2026-01-29", "2026-02-25")

    # 照会後の有効処方が21日（確定期間 1/1〜1/21）-> 1/22
    c21 = cont.evaluate_line(
        {"issued_on": "2026-01-20", "prescription_kind": "regular"},
        _entry(1, 1, prev_start="2026-01-01", prev_end="2026-01-21", prev_days=21, cur_days=21,
               prev_extra={"original_days": 28}),
    )
    assert c21["decision"] == cont.AUTO_INITIAL and (c21["auto_started_on"], c21["auto_ended_on"]) == ("2026-01-22", "2026-02-11")

    # 内訳・適用期間が曖昧なら参考のみ（自動日付なし）
    for extra in (
        {"dispensed_days": 21, "on_hand_days": None}, {"dispensed_days": 21, "on_hand_days": 5},
        {"dispensed_days": 21, "on_hand_days": 7, "breakdown_ambiguous": True},
        {"dispensed_days": 21, "on_hand_days": 7, "coverage_confirmed": False},
    ):
        row = cont.evaluate_line(
            {"issued_on": "2026-01-25", "prescription_kind": "regular"},
            _entry(1, 1, prev_start="2026-01-01", prev_end="2026-01-28", prev_days=28, cur_days=28, prev_extra=extra),
        )
        assert row["decision"] == cont.REFERENCE_ONLY and row["auto_started_on"] is None
        assert "ambiguous_dispense_breakdown" in row["reasons"]


def test_exclusions_mixed_rp_isolation_order_timezone_and_immutability():
    for kind in ("temporary", "", None):
        r = cont.evaluate_line({"issued_on": "2026-12-28", "prescription_kind": kind}, _entry(1, 1))
        assert r["decision"] == cont.EXCLUDED and r["auto_started_on"] is None

    entries = [
        _entry(1, 1, cur_extra={"role": "new"}),
        _entry(2, 2, cur_extra={"line_kind": "prn", "direction": {"form": "2", "supplements": []}}),
        _entry(3, 3, cur_extra={"line_kind": "topical", "direction": {"form": "3", "supplements": []}}),
        _entry(4, 4, cur_extra={"line_kind": "injection", "direction": {"form": "5", "supplements": []}}),
        _entry(5, 5, cur_extra={"special_schedule": "weekly"}),
        _entry(6, 6, cur_extra={"interval_days": 2}),
        _entry(7, 7, cur_extra={"special_schedule": "rest_cycle"}),
        _entry(8, 8, cur_extra={"direction": {"form": "1", "supplements": [{"kind": "1", "text": "漸減"}]}}),
        _entry(9, 9, cur_extra={"partial_start_uncertain": True}),
        _entry(10, 10, prev_start="2026-12-18", prev_end="2026-12-31"),
        _entry(11, 10, cur_extra={"role": "added"}),
        _entry(12, 11, prev_start="2026-12-18", prev_end="2026-12-31"),
        _entry(13, 11, prev_start="2026-12-25", prev_end="2027-01-07"),
        _entry(14, 12, assessment={"hold": True, "reasons": ["discharge_old_packet"]}),
        _entry(15, 13, prev_start="2026-12-18", prev_end="2026-12-31"),
        _entry(16, 13, prev_start="2026-12-18", prev_end="2026-12-31"),
    ]
    current = {"issued_on": "2026-12-28", "prescription_kind": "regular"}
    before_cur, before_entries = copy.deepcopy(current), copy.deepcopy(entries)
    res = cont.plan_continuation(current, entries)
    assert current == before_cur and entries == before_entries

    by_rp, by_pos = {g["rp_no"]: g for g in res["rp_groups"]}, {r["position"]: r for r in res["lines"]}
    assert all(by_rp[i]["auto_started_on"] is None for i in range(1, 13))
    assert by_pos[9]["decision"] == cont.REFERENCE_ONLY and "partial_start_uncertain" in by_pos[9]["reasons"]
    assert by_pos[10]["decision"] == cont.REFERENCE_ONLY and by_pos[10]["auto_started_on"] is None
    assert "rp_mixed_eligibility" in by_rp[10]["reasons"] and "rp_start_split" in by_rp[11]["reasons"]
    assert by_pos[12]["auto_started_on"] is None and by_pos[13]["auto_started_on"] is None
    assert by_rp[12]["decision"] == cont.REFERENCE_ONLY and "discharge_old_packet" in by_rp[12]["reasons"]
    assert by_rp[13]["decision"] == cont.AUTO_INITIAL and by_rp[13]["aggregated"] is True
    assert (by_rp[13]["auto_started_on"], by_rp[13]["auto_ended_on"]) == ("2027-01-01", "2027-01-14")

    assert cont.plan_continuation(current, list(reversed(entries))) == res
    old_tz = os.environ.get("TZ")
    try:
        os.environ["TZ"] = "America/Los_Angeles"
        if hasattr(time, "tzset"):
            time.tzset()
        assert cont.plan_continuation(current, entries) == res
    finally:
        os.environ.pop("TZ", None) if old_tz is None else os.environ.__setitem__("TZ", old_tz)
        if hasattr(time, "tzset"):
            time.tzset()
    with pytest.raises(ValueError):
        cont.plan_continuation(current, [_entry(1, 1), _entry(1, 1)])
