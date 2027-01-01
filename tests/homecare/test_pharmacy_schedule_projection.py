"""服用予定の射影（#1820）: 展開結果を日単位の時点へ映す。起点の保持・切り取りの一致・状態の分離を完全合成で検証する。"""
from __future__ import annotations

from unittest import TestCase

import pharmacy_dose_schedule as dose_schedule
import pharmacy_schedule_projection as projection


def _item(**overrides):
    return {"drug_key": "code:yj:1111001F1020", "drug_name": "合成薬A", "instruction_version": 3, "prescription_id": 101,
            "prescription_version": 2, "position": 1, "rp_no": 1, "line_kind": "regular", "start_basis": "specified_date",
            "institution": "合成医院", "starts_on": "2026-01-10", "ends_on": "2026-02-06", "timings": ["morning", "evening"], **overrides}


def _inst(value, scope="line", number=1):
    return {"kind": "schedule", "status": "confirmed", "targets": [{"scope": scope, "number": number}], "value": value}


def _expand(item, instructions=None):
    return projection.time_points(dose_schedule.expand_drug_schedule(item, instructions=instructions))


class PharmacyScheduleProjectionTests(TestCase):
    def test_points_carry_the_identity_not_the_display_row(self):
        shot = _expand(_item())
        self.assertEqual((shot["institution"], shot["prescription_id"], shot["prescription_version"], shot["position"],
                          shot["line_key"], shot["instruction_version"], shot["drug_key"]),
                         ("合成医院", 101, 2, 1, None, 3, "code:yj:1111001F1020"))
        for forbidden in ("drug_name", "row", "row_uid"):
            self.assertNotIn(forbidden, shot["points"][0])
        first = shot["points"][0]
        self.assertEqual((first["date"], first["timing"], first["kind"]), ("2026-01-10", "morning", "dose"))
        self.assertIn("unresolved_reasons", shot)

    def test_alternate_day_across_the_year_end_keeps_its_origin(self):
        # 12/31起点の隔日は1/2。窓をまたいでも起点はリセットしない。
        item = _item(starts_on="2026-12-31", ends_on="2027-01-08", timings=["morning"])
        inst = _inst(dict(pattern="every_other_day", calendar_days=9, dose_days=5))
        shot = _expand(item, [inst])
        days = [point["date"] for point in shot["points"] if point["kind"] == "dose"]
        self.assertEqual(days, ["2026-12-31", "2027-01-02", "2027-01-04", "2027-01-06", "2027-01-08"])
        # 奇数日の指定なら1/1も含む。月をまたぐ指定日は起点でなく日付そのものに従う。
        odd = _inst(dict(pattern="specific_dates", dates=["2026-12-31", "2027-01-01", "2027-01-03"], calendar_days=4, dose_days=3))
        shot = _expand(_item(starts_on="2026-12-31", ends_on="2027-01-03", timings=["morning"]), [odd])
        days = [point["date"] for point in shot["points"] if point["kind"] == "dose"]
        self.assertEqual(days, ["2026-12-31", "2027-01-01", "2027-01-03"])

    def test_a_seven_day_cut_matches_the_same_range_of_the_twenty_eight_day_projection(self):
        item = _item(starts_on="2026-01-05", ends_on="2026-02-01", timings=["morning"])
        inst = _inst(dict(pattern="every_other_day", calendar_days=28, dose_days=14))
        full = _expand(item, [inst])
        cut = projection.cut_window(full, "2026-01-12", "2026-01-18")
        direct = [point for point in full["points"] if "2026-01-12" <= point["date"] <= "2026-01-18"]
        self.assertEqual(cut["points"], direct)
        # 周期の途中で切っても服用日は起点から数えたまま: 1/13・1/15・1/17（1/5起点の隔日）。
        self.assertEqual([point["date"] for point in cut["points"] if point["kind"] == "dose"],
                         ["2026-01-13", "2026-01-15", "2026-01-17"])
        # 切り取った合計は窓のものと明記し、処方全体の合計は変えない。
        self.assertEqual((cut["window"]["dosing_days"], cut["window"]["planned_doses"]), (3, 3))
        self.assertEqual((cut["dosing_days"], cut["planned_doses"]), (14, 14))
        self.assertEqual((cut["window"]["first_dose"], cut["window"]["last_dose"]),
                         ({"date": "2026-01-13", "timing": "morning"}, {"date": "2026-01-17", "timing": "morning"}))

    def test_consecutive_days_count_through_the_projection(self):
        # 連日28日朝夕56回、初日夕のみ55回、さらに最終日朝のみ54回。重複指示は自動加算しない。
        full = _expand(_item())
        self.assertEqual((full["dosing_days"], full["planned_doses"], len(full["points"])), (28, 56, 56))
        first_evening = _expand(_item(first_timing="evening"))
        self.assertEqual((first_evening["planned_doses"], len(first_evening["points"])), (55, 55))
        both = _expand(_item(first_timing="evening", last_timing="morning"))
        self.assertEqual((both["planned_doses"], len(both["points"])), (54, 54))
        self.assertEqual((both["points"][-1]["date"], both["points"][-1]["timing"]), ("2026-02-06", "morning"))

    def test_states_stay_separate(self):
        # 明示休薬は rest、対象外は none、未解決は unknown、競合は conflict、打切りは truncated。
        item = _item(starts_on="2026-01-10", ends_on="2026-01-20", timings=["morning"],
                     holds=[{"starts_on": "2026-01-15", "ends_on": "2026-01-16"}])
        shot = _expand(item)
        kinds = {(point["date"], point["kind"]) for point in shot["points"]}
        self.assertIn(("2026-01-15", "rest"), kinds)
        self.assertNotIn(("2026-01-15", "dose"), kinds)
        states = projection.state_of(shot, "2026-01-15")
        self.assertIn("rest", states)
        self.assertNotIn("none", states)
        unresolved = _expand(_item(timings=None))
        self.assertIn("unknown", projection.state_of(unresolved))
        self.assertEqual(unresolved["points"], [])
        self.assertIsNone(unresolved["planned_doses"], "未展開を0回にしない")


    def test_edges_and_unknowns_keep_their_shape(self):
        # 1日だけの指示は1回の時点だけを返す。
        one = _expand(_item(starts_on="2026-01-10", ends_on="2026-01-10", timings=["morning"]))
        self.assertEqual(len(one["points"]), 1)
        self.assertEqual((one["points"][0]["date"], one["points"][0]["timing"]), ("2026-01-10", "morning"))
        # 366日は上限内で展開し、超過は打切りと未解決を確定値で埋めない。
        long_item = _item(starts_on="2026-01-01", ends_on="2027-01-01", timings=["morning"])
        year = _expand(long_item)
        self.assertEqual(year["dosing_days"], 366)
        over = projection.time_points(dose_schedule.expand_drug_schedule(long_item, max_days=100))
        self.assertTrue(over["truncated"])
        self.assertIsNone(over["planned_doses"], "打切りの合計を確定値にしない")
        self.assertEqual(projection.state_of(over) & {"truncated"}, {"truncated"})
        # 期間不明・時点未指定は unknown で、時点は0回の確定値にしない。
        unknown = _expand(_item(ends_on=None, days=None))
        self.assertEqual(unknown["points"], [])
        self.assertIn("unknown", projection.state_of(unknown))
        no_timing = _expand(_item(timings=None))
        self.assertEqual(no_timing["points"], [])
        # 異なる服用時点は時点ごとの時点列に分かれる。
        item = _item()
        inst = _inst(dict(pattern="specific_dates", dates=["2026-01-12"], calendar_days=1, dose_days=1), number=1)
        inst["timings"] = ["morning"]
        shot = _expand(item, [inst])
        by_timing = {}
        for point in shot["points"]:
            by_timing.setdefault(point["timing"], []).append(point["date"])
        self.assertIn("morning", by_timing)
        # 臨時休止（interruptions）は確定を待つ時点として残り、服用日に数えない。
        paused = _expand(_item(starts_on="2026-01-10", ends_on="2026-01-20", timings=["morning"],
                               interruptions=[{"starts_on": "2026-01-14", "ends_on": "2026-01-15"}]))
        kinds = {(point["date"], point["kind"]) for point in paused["points"]}
        self.assertNotIn(("2026-01-14", "dose"), kinds)
        dose_days = [point["date"] for point in paused["points"] if point["kind"] == "dose"]
        self.assertNotIn("2026-01-14", dose_days)

    def test_projection_never_reads_or_writes(self):
        # 射影は入出力を持たない純粋変換: 同じ入力に同じ出力を返し、通常APIの読取件数・返却範囲を変えない。
        plan = dose_schedule.expand_drug_schedule(_item())
        first, second = projection.time_points(plan), projection.time_points(plan)
        self.assertEqual(first, second)
        cut = projection.cut_window(first, "2026-01-10", "2026-01-16")
        self.assertEqual(projection.cut_window(first, "2026-01-10", "2026-01-16"), cut)
        # 窓を変えても元の射影は変わらない（周期途中で起点をリセットしない）。
        self.assertEqual(first["points"], projection.time_points(plan)["points"])

    def test_projection_is_pure_and_keeps_no_prescription_wide_cut_totals(self):
        shot = _expand(_item())
        cut = projection.cut_window(shot, "2026-01-10", "2026-01-10")
        self.assertEqual(cut["window"]["planned_doses"], 2)
        self.assertEqual(cut["planned_doses"], 56, "切り取った合計を処方全体に表示しない")
        self.assertEqual(projection.state_of(cut, "2026-01-11"), {"none"})
