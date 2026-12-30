"""#1782 反映直前の再試算で古い案を捨て、変更した薬だけを再検討できる。"""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_testkit as kit
from test_pharmacy_medication_changes import _drug, _item, _packing
import test_pharmacy_schedule_proposal as fixture
from test_pharmacy_schedule_proposal import _bid, _request


def _echo(request, result):
    return dict(request, expected_revision=result["revision"], expected_recheck=result["recheck"])


class ScheduleRecheck(TestCase):
    def setUp(self):
        self.case = fixture.ScheduleProposal()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.lookup = self.case.lookup
        self.values = self.case.values
        self.values["lines"] = [_bid(), _bid("B", 2)]
        self.plan = _request(dict(position=1, days=14), dict(position=2, days=14))

    def stale(self, shown, request=None, **params):
        result = self.lookup(_echo(request or self.plan, shown), **params)
        self.assertTrue(result["validation"]["stale"])
        self.assertEqual((result["auto_applicable"], result["validation"]["applicable"],
                          result["validation"]["partial_allowed"]), (False, False, False))
        self.assertEqual(result["status"], "hold")
        return result

    def test_replaced_drug_is_not_a_continued_target(self):
        shown = self.lookup(self.plan)
        self.assertTrue(self.lookup(_echo(self.plan, shown))["validation"]["applicable"])
        self.values["lines"][1] = _bid("C", 2)
        changed = self.stale(shown)
        self.assertEqual([g["positions"] for g in changed["continued_targets"]], [[1]])
        dropped, = changed["dropped_targets"]
        self.assertEqual(dropped["positions"], [2])
        self.assertIn("drug_changed", dropped["reasons"])
        self.assertIn("usage_mismatch", changed["validation"]["stale_reasons"])
        # 旧クライアントは一致しない版番号だけから行の同一性を推測しない。
        legacy = self.lookup(dict(self.plan, expected_revision=shown["revision"]))
        self.assertEqual(legacy["continued_targets"], [])
        self.assertFalse(legacy["auto_applicable"])

    def test_new_match_in_fourteen_day_group_stays_unselected(self):
        self.values["lines"] = [_bid(days=14), _bid("B", 2, days=7)]
        request = _request(dict(position=1, days=28))
        shown = self.lookup(request)
        self.values["lines"][1] = _bid("B", 2, days=14)
        current = self.stale(shown, request)
        self.assertEqual([r["position"] for r in current["newly_eligible_lines"]], [2])
        self.assertEqual(current["lines"][1]["decision"], "outside_scope")
        self.assertEqual(current["lines"][1]["after"]["planned_doses"], 28)
        self.assertEqual([g["positions"] for g in current["continued_targets"]], [[1]])

    def test_hand_edit_and_released_protection(self):
        self.values["lines"].append(_bid("C", 3))
        shown = self.lookup(dict(self.plan, protected_positions=[3]))
        changed = self.stale(shown, dict(self.plan, protected_positions=[1]))
        self.assertEqual([row["positions"] for row in changed["continued_targets"]], [[2]])
        self.assertIn("manual_input_conflict", changed["dropped_targets"][0]["reasons"])
        self.assertEqual([row["position"] for row in changed["newly_eligible_lines"]], [3])
        self.assertEqual(changed["lines"][2]["decision"], "outside_scope")
        self.assertEqual(changed["summary"]["newly_eligible_count"], 1)

    def test_removing_selection_cannot_silently_reduce_a_shared_rp(self):
        self.values["lines"][1] = _bid("B", 1)
        shown = self.lookup(self.plan)
        self.assertTrue(shown["validation"]["applicable"])
        self.values["lines"].pop()
        changed = self.stale(shown, self.case.changes)
        self.assertEqual(changed["removed_target_positions"], [2])
        self.assertEqual(changed["continued_targets"], [])
        self.assertIn("scope_mismatch", changed["validation"]["stale_reasons"])

    def test_changed_instruction_is_limited_to_its_target(self):
        shown = self.lookup(self.plan)
        self.values["instructions"] = [_packing(2)]
        changed = self.stale(shown)
        self.assertEqual([g["positions"] for g in changed["continued_targets"]], [[1]])
        self.assertEqual(changed["dropped_targets"][0]["positions"], [2])

    def test_patient_or_staff_change_forgets_targets(self):
        shown = self.lookup(self.plan)
        w = self.case.w
        second = kit.staff(w.db, w.actor, codes=("pharmacy.pharmacist",))["staff_id"]
        self.assertEqual(self.stale(shown, actor=second)["continued_targets"], [])
        self.values["patient_id"] = kit.patient(w.db, w.actor)["patient_id"]
        changed = self.stale(shown)
        self.assertIn("scope_mismatch", changed["validation"]["stale_reasons"])
        self.assertEqual(changed["continued_targets"], [])
        self.assertEqual(changed["newly_eligible_lines"], [])

    def test_daily_instruction_keeps_fixed_end_when_shortening_days(self):
        self.values["lines"] = [_bid(ended_on="2027-01-28")]
        self.values["instructions"] = [dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                                            targets=[dict(scope="line", number=1)], value=dict(pattern="daily"))]
        result = self.lookup(_request(dict(position=1, days=21), kind="line"))
        row, = result["lines"]
        self.assertEqual(row["after"]["ends_on"], "2027-01-28")
        self.assertIn("manual_input_conflict", row["reasons"])
        self.assertFalse(result["validation"]["applicable"])

    def test_instruction_alone_limits_shorter_and_longer_courses(self):
        self.values["lines"] = [_bid()]
        for bounds in ({"ends_on": "2027-01-28", "value": {"pattern": "daily"}},
                       {"value": {"pattern": "daily", "calendar_days": 28}},
                       {"value": {"pattern": "every_other_day", "calendar_days": 28}}):
            self.values["instructions"] = [dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                                                targets=[dict(scope="line", number=1)], **bounds)]
            for kind, days in (("days", 14), ("line", 35)):
                with self.subTest(bounds=bounds, kind=kind):
                    result = self.lookup(_request(dict(position=1, days=days), kind=kind))
                    row, = result["lines"]
                    self.assertEqual(row["after"]["ends_on"], "2027-01-28")
                    self.assertEqual(row["decision"], "hold")
                    self.assertTrue({"fixed_end_exceeded", "manual_input_conflict"}.intersection(row["reasons"]))
                    self.assertFalse(result["validation"]["applicable"])

    def test_later_start_cannot_hide_excess_days_behind_a_schedule_end(self):
        self.values["lines"] = [_bid(ended_on="2027-01-28")]
        self.values["instructions"] = [dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                                            targets=[dict(scope="line", number=1)], value=dict(pattern="daily"))]
        request = _request(dict(position=1, started_on="2027-01-05"), kind="started_on")
        result = self.lookup(request)
        self.assertIn("fixed_end_exceeded", result["lines"][0]["reasons"])
        self.assertFalse(result["validation"]["applicable"])

    def test_derived_calendar_end_tracks_a_new_start(self):
        self.values["lines"] = [_bid()]
        self.values["instructions"] = [dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                                            targets=[dict(scope="line", number=1)],
                                            value=dict(pattern="daily", calendar_days=28))]
        result = self.lookup(_request(dict(position=1, started_on="2027-01-05"), kind="started_on"))
        row, = result["lines"]
        self.assertEqual(row["after"]["ends_on"], "2027-02-01")
        self.assertTrue(result["validation"]["applicable"], row["reasons"])

    def test_only_one_eligible_rp_is_not_a_ready_plan(self):
        self.values["lines"][0]["ended_on"] = "2027-01-28"
        result = self.lookup(self.plan)
        self.assertEqual([row["decision"] for row in result["lines"]], ["hold", "eligible"])
        self.assertFalse(result["validation"]["applicable"])
        self.assertEqual(result["status"], "hold")

    def test_mix_notes_only_drop_the_mixed_rp(self):
        self.values["lines"] = [_bid(mix_no=1), _bid("B", mix_no=1), _bid("C", 2)]
        self.values["mixes"] = [dict(mix_no=1, rp_no=1, ratio_text="1:1", note="合成変更前")]
        request = _request(*(dict(position=n, days=14) for n in (1, 2, 3)))
        shown = self.lookup(request)
        self.assertTrue(shown["validation"]["applicable"])
        for key, value in (("note", "合成変更後"), ("ratio_text", "1:2")):
            with self.subTest(key=key), patch.dict(self.values["mixes"][0], {key: value}):
                changed = self.stale(shown, request)
                self.assertIn("shared_mismatch", changed["validation"]["stale_reasons"])
                self.assertEqual([g["positions"] for g in changed["dropped_targets"]], [[1, 2]])
                self.assertEqual([g["positions"] for g in changed["continued_targets"]], [[3]])

    def test_issue_date_changed_after_preview(self):
        shown = self.lookup(self.plan)
        self.values["issued_on"] = "2026-12-31"
        changed = self.stale(shown)
        self.assertEqual(changed["continued_targets"], [])
        self.assertIn("change_date_mismatch", changed["validation"]["stale_reasons"])

    def test_new_prescription_edition_does_not_inherit_old_selection(self):
        w = self.case.w
        saved = w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        key = saved["prescription_id"]
        shown = self.lookup(self.plan, id=key, expected_version=saved["version"])
        edited = w.update(saved, note="合成備考")
        self.values["note"] = edited["note"]
        changed = self.stale(shown, id=key, expected_version=edited["version"])
        self.assertIn("versions_mismatch", changed["validation"]["stale_reasons"])
        self.assertEqual(changed["continued_targets"], [])

    def test_future_stop_only_holds_the_affected_course(self):
        previous = self.case.previous()
        self.values["lines"] = [_bid(days=7), _bid("B", 2, days=7)]
        shown = self.lookup(self.plan)
        self.case.w.create("2026-12-31", [_drug("C", 1, days=1)], kind="temporary",
                           changes=[_item("stop", previous=previous, start="2027-01-10")])
        changed = self.stale(shown)
        self.assertEqual([g["positions"] for g in changed["continued_targets"]], [[2]])
        self.assertIn("schedule_intersection_new", changed["dropped_targets"][0]["reasons"])

    def answered(self, target):
        # 残薬の照会は同じ薬の回答でも「反映」とは限らない。
        w = self.case.w
        saved = w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        original = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        draft = self.case.inquiry("save", values={"patient_id": w.pid, "prescription_id": original["id"],
                                  "category": "residual", "target_drug": target, "kind": "inquiry",
                                  "content": "合成の照会", "rationale": "合成の理由", "to_whom": "合成医", "channel": "phone"})
        sent = self.case.inquiry("send", draft, sent_at="2027-01-01T08:00")
        shown = self.lookup(self.plan, **original)
        self.case.inquiry("answer", sent, answered_at="2027-01-01T09:00", answer="合成回答", answer_source="合成医")
        return self.stale(shown, **original)

    def test_inquiry_revision_only_drops_identified_drug(self):
        result = self.answered("合成薬A")
        self.assertIn("versions_mismatch", result["validation"]["stale_reasons"])
        self.assertEqual([g["positions"] for g in result["continued_targets"]], [[2]])
        self.assertEqual([g["positions"] for g in result["dropped_targets"]], [[1]])

    def test_unspecific_answer_does_not_name_a_drug(self):
        result = self.answered("前回分について確認")
        self.assertEqual(result["continued_targets"], [])
        self.assertEqual([g["positions"] for g in result["dropped_targets"]], [[1], [2]])

    def test_applied_schedule_matches_the_preview(self):
        result = self.lookup(self.plan)
        self.assertTrue(self.lookup(_echo(self.plan, result))["validation"]["applicable"])
        for line, change in zip(self.values["lines"], self.plan["changes"], strict=True):
            line["days"] = change["days"]
        saved = self.case.w.create("2027-01-01", self.values["lines"])
        from pharmacy_dose_schedule import expand_prescription_schedules
        plans = expand_prescription_schedules(saved["lines"])
        for row, plan in zip(result["lines"], plans, strict=True):
            actual = {(day["date"], t) for day in plan["schedule"] for t in day["timings"]}
            original = {(f"2027-01-{n:02d}", t) for n in range(1, 29) for t in ("morning", "evening")}
            removed = {(d["date"], d["timing"]) for d in row["diff"]["removed_doses"]}
            self.assertEqual(row["after"]["planned_doses"], 28)
            self.assertEqual(actual, original - removed)
            self.assertEqual(row["diff"]["added_doses"], [])

    def test_recheck_has_no_free_text_and_rejects_invalid_material(self):
        self.values["lines"] = [dict(_bid(rp=n, days=2), drug_name=f"合成薬{n}", drug_code=f"69000{n:04d}")
                                for n in range(1, 61)]
        shown = self.lookup(self.plan)
        token = shown["recheck"]
        self.assertNotIn("合成", json.dumps(token, ensure_ascii=False))
        self.assertEqual(len(token["rows"]), 60)
        self.assertTrue(self.lookup(_echo(self.plan, shown))["validation"]["applicable"])
        altered = deepcopy(token)
        altered["rows"][0][2] = False
        invalid = (None, {}, altered, dict(token, extra=[]), dict(token, rows=[[[], {}, True, False]]),
                   dict(token, rows=token["rows"] * 2))
        for bad in invalid:
            with self.assertRaises(InvalidFields):
                self.lookup(dict(self.plan, expected_revision=shown["revision"], expected_recheck=bad))
        with self.assertRaises(InvalidFields):
            self.lookup(dict(self.plan, expected_recheck=token))
