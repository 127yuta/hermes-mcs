"""#1866 合成の処方3回分で、今回の指図と次回に戻せる包装を区別する。"""
from copy import deepcopy
import unittest
from unittest.mock import patch

import pharmacy_instructions as instructions
import pharmacy_onetime_packaging as pack
import pharmacy_prescriptions as prescriptions
from rx_testkit import line

def group(number, kind, timings, *positions):
    return dict(group_no=number, kind=kind, timings=timings, positions=list(positions), label="", note="")

def course(number, groups):
    day = f"2026-0{number}-01"
    lines = [line(f"合成薬{name}錠1mg", drug_code=f"99999999{pos}", usage="１日２回朝夕食後　服用", code="1012040400000000",
                  timings=["evening", "morning"], started_on=day, days=28, pack_exclusion="",
                  one_pack=any(g["kind"] == "one_pack" and pos in g["positions"] for g in groups))
             for pos, name in enumerate("AB", 1)]
    rx = dict(patient_id=4, source_key=7, prescription_id=number, version=1, issued_on=day, voided_at=None, lines=lines,
              content_changed=False, defaults_revision=2, period_applicable=False, original_specified=False, prep_groups=groups,
              pharmacist_confirmation=False, crush_restricted=False, stopped=False, instructions=[], mixes=[])
    if number > 1:
        rx.update(copied_from=number - 1, copy_origin={"kind": "previous_do", "source_version": 1}, copy_row_ids=[1, 2])
    return rx

class OnetimePackaging(unittest.TestCase):
    def setUp(self):
        self.first = course(1, [group(1, "one_pack", ["evening", "morning"], 1, 2)])
        self.second = course(2, [group(1, "one_pack", ["morning"], 1, 2),
                                 group(2, "separate", ["evening"], 1), group(3, "separate", ["evening"], 2)])
        self.third = course(3, [])
        before = deepcopy((self.first, self.second))
        self.mark = pack.mark(self.second, [2, 3], normal=self.first)
        self.assertEqual(before, (self.first, self.second))
        self.marked = {**self.second, "onetime": self.mark}

    def temporary(self, **changes):
        rx = self.second | changes
        return dict(rx, onetime=pack.mark(rx, [2, 3], normal=self.first))

    def plan(self, **changes):
        args = {"previous": self.marked, "current": self.third, "normal": self.first, "supported": True, **changes}
        before = deepcopy(args)
        result = pack.carry_over(**args)
        self.assertEqual(args, before)
        return result

    def unset(self, **changes):
        self.assertEqual(self.plan(**changes), {"action": "unset"})

    def reject(self, changes, numbers, reason="protected"):
        rx = {**self.second, **changes}
        before = deepcopy(rx)
        self.assertRaisesRegex(ValueError, reason, pack.mark, rx, numbers)
        self.assertEqual(before, rx)
        self.unset(current={**self.third, **changes})

    def test_only_evening_returns_to_normal(self):
        self.assertEqual(pack.classify(self.marked), "onetime")
        self.assertEqual((self.mark["normal"]["positions"], self.mark["normal"]["prescription_id"]), ([1, 2], 1))
        self.assertEqual(self.mark["targets"][0], dict(group_no=2, kind="separate", positions=[1], timings=["evening"]))
        plan, morning = self.plan(), self.second["prep_groups"][0]
        self.assertEqual(plan, {"action": "restore", "one_pack": [True, True],
                                "prep_groups": [morning, group(2, "one_pack", ["evening"], 1, 2)]})
        plan["prep_groups"][0]["positions"].clear()
        self.assertEqual(morning["positions"], [1, 2])
        self.assertEqual(self.marked["prep_groups"][1]["kind"], "separate")
        self.assertEqual(self.third["lines"][0]["started_on"], "2026-03-01")

    def test_only_the_marked_preference_follows_the_drug_when_reordered(self):
        second = course(2, [group(1, "one_pack", ["evening", "morning"], 2)])
        second["lines"][0]["pack_exclusion"] = "preference"
        for rx in (self.first, second, self.third):
            rx["lines"].append(dict(rx["lines"][0], drug_code="999999993", drug_name="合成薬C錠1mg",
                                    one_pack=None, pack_exclusion="light"))
        second["copy_row_ids"] = [1, 2, 3]
        second["onetime"] = pack.mark(second, exclusion_positions=[1], normal=self.first)
        self.assertEqual(pack.source_binding(second), second["onetime"]["binding"])
        a, b, c = self.third["lines"]
        current = dict(self.third, lines=[c, b, dict(a, pack_exclusion="preference")], copy_row_ids=[3, 2, 1])
        self.assertEqual(self.plan(previous=second, current=current), {
            "action": "restore", "clear_exclusion_positions": [3], "one_pack": [None, True, True],
            "prep_groups": [group(1, "one_pack", ["evening", "morning"], 2, 3)]})
        for edit in ({"pack_exclusion": "physician"}, {"drug_code": "999999994"}, {"days": 27}):
            self.unset(previous=second, current=dict(current, lines=[c, b, current["lines"][2] | edit]))
        second["onetime"]["exclusions"][0]["position"] = 2
        self.assertRaisesRegex(ValueError, "stale_client", pack.source_binding, second)
        self.unset(previous=second, current=current)

    def test_only_preference_and_unambiguous_positions_can_be_marked(self):
        rx = course(2, [group(1, "one_pack", ["evening", "morning"], 2)])
        for reason in ("", "moisture", "light", "size", "shape", "physician", "prn", "other"):
            rx["lines"][0]["pack_exclusion"] = reason
            self.assertRaises(ValueError, pack.mark, rx, exclusion_positions=[1])
        rx["lines"][0]["pack_exclusion"] = "preference"
        for positions in ([], [1, 1], [0], [True], [1.0], [3], [2], "1"):
            self.assertRaises(ValueError, pack.mark, rx, exclusion_positions=positions)
        for flag in ("original_specified", "pharmacist_confirmation", "period_applicable", "stopped"):
            self.assertRaises(ValueError, pack.mark, rx | {flag: True}, exclusion_positions=[1])
        for groups in ([], [group(1, "one_pack", ["morning"], 2)]):
            partial = course(2, groups)
            partial["lines"][0]["pack_exclusion"] = "preference"
            partial["onetime"] = pack.mark(partial, exclusion_positions=[1], normal=self.first)
            self.unset(previous=partial)

    def test_evening_preference_order_does_not_clear_a_current_instruction(self):
        second = course(2, [group(1, "one_pack", ["morning"], 1, 2), group(2, "one_pack", ["evening"], 2)])
        order = dict(kind="packing", status="confirmed", origin={"kind": "manual"}, timings=["evening"],
                     targets=[dict(scope="line", number=1)], value=dict(method="excluded", exclusion_reason="preference"))
        second["instructions"] = [order]
        marker = pack.mark(second, exclusion_positions=[1], normal=self.first)
        self.assertEqual(marker["exclusions"][0]["timings"], ["evening"])
        previous = dict(second, onetime=marker)
        self.assertEqual(self.plan(previous=previous), dict(action="restore", clear_exclusion_positions=[],
                         one_pack=[True, True], prep_groups=[second["prep_groups"][0], group(2, "one_pack", ["evening"], 1, 2)]))
        self.unset(previous=previous, current=dict(self.third, instructions=[order]))
        for change in ({"status": "pending"}, {"starts_on": "2026-02-02"}, {"value": {"method": "excluded"}},
                       {"origin": {"kind": "dispensing"}}, {"targets": [{"scope": "prescription"}]}):
            self.assertRaises(ValueError, pack.mark, dict(second, instructions=[order | change]), exclusion_positions=[1])

    def test_ordinary_change_and_explicit_clear_both_keep_separate(self):
        before = deepcopy(self.marked)
        self.assertIsNone(cleared := pack.correction(self.marked, supported=True, echoed=self.mark, clear=True))
        self.assertEqual(self.marked, before)
        for previous in (self.second, {**self.marked, "onetime": cleared}):
            self.assertEqual((pack.classify(previous), self.plan(previous=previous)), ("normal", {"action": "carry"}))
            self.assertEqual(previous["prep_groups"][1], group(2, "separate", ["evening"], 1))
        self.assertIsNone(pack.correction(self.second))

    def test_false_is_no_mark_and_not_a_separate_order(self):
        first = course(1, [group(1, "separate", ["evening"], 1, 2)])
        second = course(2, [group(1, "one_pack", ["evening"], 1, 2)])
        second["onetime"] = pack.mark(second, [1], normal=first)
        first["lines"][0]["one_pack"] = None
        plan = self.plan(previous=second, normal=first)
        self.assertEqual(plan, dict(action="restore", one_pack=[None, None], prep_groups=first["prep_groups"]))

    def test_protected_and_period_instructions(self):
        for key in ("original_specified", "pharmacist_confirmation", "crush_restricted", "stopped", "period_applicable"):
            with self.subTest(key=key):
                self.reject({key: True}, [2, 3], "use_period" if key == "period_applicable" else "protected")
        order = dict(kind="packing", status="confirmed", targets=[dict(scope="line", number=1)], timings=["evening"],
                     starts_on="2026-02-02", ends_on="2026-02-04", value=dict(method="separate", reason="physician"))
        for item in (order, {**order, "kind": "processing", "value": {"method": "crush"}}):
            self.reject({"instructions": [item]}, [2], "use_period")

    def test_original_and_pharmacist_decisions_are_not_temporary(self):
        for kind, value in (("packing", {"method": "separate", "reason": "physician"}),
                            ("processing", {"method": "crush", "confirmation": {"status": "contraindicated"}})):
            order = {"kind": kind, "value": value, "status": "confirmed", "targets": [{"scope": "rp", "number": 1}]}
            self.reject({"instructions": [order]}, [2])
        rx = course(2, [group(1, "separate", ["evening"], 1)])
        rx["lines"][0]["pack_exclusion"] = "light"
        self.assertRaises(ValueError, pack.mark, rx, [1])

    def test_other_group_instruction_cannot_move_when_evening_groups_merge(self):
        order = dict(kind="processing", targets=[dict(scope="group", number=4)], timings=["morning"], value=dict(method="crush"))
        groups = self.second["prep_groups"] + [group(4, "crush", ["morning"], 2)]
        self.unset(previous=self.temporary(prep_groups=groups, instructions=[order]))

    def test_morning_group_order_does_not_block_evening(self):
        order = dict(kind="packing", status="confirmed", targets=[dict(scope="group", number=1)], value=dict(method="one_pack"))
        self.assertEqual(self.plan(previous=self.temporary(instructions=[order]))["prep_groups"][0], self.second["prep_groups"][0])

    def test_mixing_instruction_protects_evening_without_mix_number(self):
        order = {"kind": "mixing", "status": "confirmed", "origin": {"kind": "manual"}, "timings": ["evening"],
                 "targets": [{"scope": "line", "number": n} for n in (1, 2)],
                 "value": {"method": "compound", "mix_scope": "explicit_split"}}
        orders = instructions.clean(None, [order], self.second["patient_id"], self.second["lines"], self.second["prep_groups"], [])
        self.reject({"instructions": orders}, [2, 3])
        pack.mark({**self.second, "instructions": orders}, [1])

    def test_retained_morning_order_must_match_the_plan(self):
        for scope in ("line", "rp"):
            order = {"kind": "packing", "status": "confirmed", "targets": [{"scope": scope, "number": 1}],
                     "timings": ["morning"], "value": {"method": "one_pack"}, "origin": {"kind": "manual"}}
            rx = self.temporary(instructions=[order])
            copied = {**order, "origin": {"kind": "prescription", "id": 2, "version": 1}}
            current = {**self.third, "instructions": [copied]}
            instructions.check_copied_instructions(rx, current["lines"], current)
            self.assertEqual(self.plan(previous=rx, current=current), self.plan())
            for conflict in ({"timings": ["evening", "morning"]}, {"value": {"method": "separate"}}):
                self.unset(previous=rx, current={**current, "instructions": [{**copied, **conflict}]})

    def test_no_ambiguous_or_partial_groups(self):
        for extra in (group(4, "one_pack", ["evening"], 1), group(4, "separate", [], 2),
                      group(4, "crush", ["evening", "evening"], 1)):
            self.assertRaises(ValueError, pack.mark, dict(self.second, prep_groups=self.second["prep_groups"] + [extra]), [2])
        for numbers in ([True], [0], [], [2, 2], [4]):
            self.assertRaises(ValueError, pack.mark, self.second, numbers)
        self.unset(previous=dict(self.second, onetime=pack.mark(self.second, [2], normal=self.first)))

    def test_content_expiry_never_becomes_an_ordinary_copy(self):
        for change in ({"version": 2}, {"voided_at": 1}, {"status": "cancelled"}, {"content_changed": True},
                       {"onetime": {}}, {"lines": self.second["lines"][::-1]}, {"prep_groups": []},
                       {"copy_row_ids": [2, 1]}, {"prep_groups": self.second["prep_groups"][::-1]}):
            previous = {**self.marked, **change}
            self.assertEqual(pack.classify(previous), "expired")
            self.unset(previous=previous)
        changed = {**self.second, "content_changed": True}
        self.unset(previous=changed)
        for supported in (False, True):
            self.assertIsNone(pack.correction(changed, supported=supported))
            for cancel in ({"voided_at": 1}, {"status": "cancelled"}):
                self.assertRaisesRegex(ValueError, "expired", pack.correction, changed | cancel, supported=supported)
        with self.assertRaisesRegex(ValueError, "expired"):
            pack.correction({**self.marked, "content_changed": True}, supported=True, echoed=self.mark)

    def test_no_restoration_across_revision_or_origin_changes(self):
        for change in ({"version": 2}, {"prescription_id": 8}, {"voided_at": 1}, {"content_changed": True},
                       {"patient_id": 9}, {"source_key": 9}, {"prep_groups": []}):
            self.unset(normal={**self.first, **change})
        for change in ({"patient_id": 8}, {"source_key": 9}, {"defaults_revision": 3}, {"copied_from": 1},
                       {"copy_row_ids": [2, 1]}, {"copy_row_ids": [1, 1]}, {"copy_row_ids": [True, 2]},
                       {"copy_origin": {"kind": "history", "source_version": 1}},
                       {"copy_origin": {"kind": "previous_do", "source_version": 2}}):
            self.unset(current={**self.third, **change})

    def test_changed_drugs_or_timings_do_not_restore(self):
        a, b = self.third["lines"]
        for lines in ([b], [b, a], [a, {**b, "drug_name": "合成薬B錠2mg"}], [a, b, {**b, "drug_code": "999999993"}],
                      [a, a], [{**a, "timings": ["morning"]}, b], [a, {**b, "timings": None}],
                      [{**a, "pack_exclusion": "moisture"}, b], [a, {**b, "one_pack": True}]):
            self.unset(current={**self.third, "lines": lines})
        self.assertEqual(self.plan(current=dict(self.third, lines=[b, a], copy_row_ids=[2, 1]))["action"], "restore")

    def test_meal_interval_and_schedule_must_match_on_both_copies(self):
        before = dict(self.third["lines"][1]["direction"], code="1012010100000000")
        alternate = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                     "targets": [{"scope": "line", "number": 2}], "value": {"pattern": "every_other_day"}}
        for fields, orders in (({"rp_no": 2, "usage": "１日２回朝夕食前　服用", "direction": before}, []),
                               ({"rp_no": 2, "interval_days": 2}, []), ({}, [alternate])):
            first, third = deepcopy((self.first, self.third))
            for rx in (first, third):
                rx["lines"][1].update(fields)
                rx["instructions"] = instructions.clean(None, orders, rx["patient_id"], rx["lines"], rx["prep_groups"], [])
            self.assertIsNone(pack.mark(self.second, [2, 3], normal=first)["normal"])
            self.unset(current=third)

    def test_free_directions_and_supplements_do_not_imply_daily_doses_even_with_an_end_date(self):
        for kind, a, b in (("3", "奇数日", "偶数日"), ("5", "月曜日のみ服用", "火曜日のみ服用"), ("1", "漸減", "漸減"),
                           (None, "奇数日のみ朝夕食後に服用", "偶数日のみ朝夕食後に服用")):
            for rx in (self.first, self.second, self.third):
                for i, (row, text) in enumerate(zip(rx["lines"], (a, b), strict=True), 1):
                    row.update(rp_no=i, days=7, ended_on=rx["issued_on"][:8] + "14")
                    row.update(dict(direction=dict(row["direction"], supplements=[dict(kind=kind, text=text)]))
                               if kind else dict(usage=text, direction=line()["direction"]))
            self.unset(previous=self.temporary())

    def test_same_alternate_schedule_requires_aligned_dosing_days_in_each_edition(self):
        for rx in (self.first, self.second, self.third):
            rx["instructions"] = [dict(kind="schedule", status="confirmed", origin=dict(kind="manual"),
                                       targets=[dict(scope="prescription")], value=dict(pattern="every_other_day", calendar_days=13, dose_days=7))]
            for i, row in enumerate(rx["lines"], 1):
                row.update(rp_no=i, days=7)
        previous = self.temporary()
        self.assertEqual(self.plan(previous=previous)["action"], "restore")
        a, b = self.third["lines"]
        for fields in (dict(started_on="2026-03-15"), dict(started_on="2026-03-02"), dict(started_on=None),
                       dict(ended_on="2026-03-12"), dict(days=6)):
            self.unset(previous=previous, current=dict(self.third, lines=[a, b | fields]))
        for index in (0, 1):
            pair = deepcopy((self.first, self.second))
            pair[index]["lines"][1]["started_on"] = f"2026-0{index + 1}-02"
            self.assertIsNone(pack.mark(pair[1], [2, 3], normal=pair[0])["normal"])

    def test_no_search_past_a_missing_or_second_temporary_change(self):
        self.unset(previous=dict(self.second, onetime=pack.mark(self.second, [2, 3])))
        history = dict(self.second, copy_origin=dict(kind="history", source_version=1))
        for rx, normal in ((history, self.first), (self.second, dict(self.first, prescription_id=9))):
            self.assertIsNone(pack.mark(rx, [2, 3], normal=normal)["normal"])
        for flag in ("temporary_drug_ended", "repacked", "collected", "period_ended"):
            self.unset(normal=None, current={**self.third, flag: True})
        third = course(3, deepcopy(self.second["prep_groups"]))
        third["onetime"] = pack.mark(third, [2, 3], normal=self.marked)
        self.assertIsNone(third["onetime"]["normal"])
        for source in (self.marked, self.first):
            self.unset(previous=third, current=course(4, []), normal=source)

    def test_read_state_contradictions_do_not_become_empty_or_normal(self):
        invalid = ({"instruction_state": state} for state in ("present", "unknown", "unreadable", "unavailable", None, ""))
        bad = (*invalid, {"unreadable_targets": ["instructions.1.targets"]},
               {"instruction_state": "cleared", "unreadable_targets": ["instructions.1.targets"]},
               {"instruction_state": "empty", "unreadable_targets": False})
        for change in bad:
            with self.subTest(change=change):
                normal, second, current, previous = (rx | change for rx in (self.first, self.second, self.third, self.marked))
                self.assertRaises(ValueError, pack.mark, second, [2, 3], normal=self.first)
                self.assertIsNone(pack.mark(self.second, [2, 3], normal=normal)["normal"])
                self.assertEqual(pack.classify(previous), "expired")
                self.assertEqual(pack.classify(second), "expired")
                self.unset(normal=normal)
                self.unset(previous=previous)
                self.unset(current=current)
                self.unset(previous=second)
                self.unset(previous=self.second, current=current)
        # 取得済みの空でない指示を、空・消去として扱わない。
        order = dict(kind="schedule", status="confirmed", targets=[dict(scope="prescription")], value=dict(pattern="daily"))
        for state in ("empty", "cleared"):
            with self.subTest(state=state):
                self.reject({"instruction_state": state, "instructions": [order]}, [2, 3], "invalid_packaging")

    def test_known_read_states_and_old_marker_remain_compatible(self):
        order = dict(kind="schedule", status="confirmed", targets=[dict(scope="prescription")],
                     value=dict(pattern="daily", calendar_days=28, dose_days=28))
        for state, orders in (("empty", []), ("cleared", []), ("present", [order])):
            with self.subTest(state=state):
                first, second, third = (dict(rx, instruction_state=state, instructions=orders, unreadable_targets=[])
                                       for rx in (self.first, self.second, self.third))
                before = deepcopy((first, second, third))
                marker = pack.mark(second, [2, 3], normal=first)
                previous = dict(second, onetime=marker)
                self.assertEqual(self.plan(previous=previous, current=third, normal=first), self.plan())
                self.assertEqual(pack.classify(second), "normal")
                self.assertEqual(self.plan(previous=second, current=third), {"action": "carry"})
                self.assertEqual(before, (first, second, third))
                if not orders:
                    self.assertEqual(marker, self.mark)
                    self.assertEqual(pack.correction(previous, supported=True, echoed=self.mark), self.mark)
        # 既知空の読取では旧providerが空リストを省くことがある。印なしの通常扱いは維持する。
        normal = dict(self.second, instruction_state="empty")
        del normal["instructions"]
        self.assertEqual(self.plan(previous=normal), {"action": "carry"})

    def test_reader_lost_targets_are_not_restored_by_empty_default(self):
        current = deepcopy(self.third)
        current["instructions"] = [dict(kind="packing", status="confirmed", targets=[dict(scope="line", number=99)],
                                        value=dict(method="separate"))]
        for pos, row in enumerate(current["lines"], 1):
            row["position"] = pos
        prescriptions.bind_course_members(current, current["lines"], current["prep_groups"], for_review=True)
        prescriptions._attach_instruction_state(current, "empty", include_empty=True)
        self.assertEqual(current["instruction_state"], "unreadable")
        self.assertEqual(current["unreadable_targets"], ["instructions.1.targets"])
        self.assertNotIn("instructions", current)
        self.unset(current=current)
        self.unset(current={"instructions": [], **current})

    def test_number_types_are_not_coerced_when_reusing_packaging(self):
        for field in ("days", "times", "per_day", "interval_days"):
            for value in (True, False, 1.0, 0, -1):
                with self.subTest(field=field, value=value):
                    first, second, third = deepcopy((self.first, self.second, self.third))
                    for rx in (first, second, third):
                        rx["lines"][0][field] = value
                    marker = pack.mark(second, [2, 3], normal=first)
                    self.assertIsNone(marker["normal"])
                    self.unset(previous=dict(second, onetime=marker), normal=first, current=third)
        # 正規の整数1と1日分。日付と前回の包装は書き換えない。
        first, second, third = deepcopy((self.first, self.second, self.third))
        for rx in (first, second, third):
            for row in rx["lines"]:
                row.update(days=1, interval_days=1)
            rx["instructions"] = [dict(kind="schedule", status="confirmed", targets=[dict(scope="prescription")],
                                       value=dict(pattern="daily", calendar_days=1, dose_days=1))]
            rx["instruction_state"] = "present"
        marker = pack.mark(second, [2, 3], normal=first)
        previous = dict(second, onetime=marker)
        self.assertEqual(self.plan(previous=previous, normal=first, current=third)["action"], "restore")
        for field in ("calendar_days", "dose_days", "per_day"):
            for value in (True, False, 1.0, 0, -1):
                cases = deepcopy((first, second, third))
                for rx in cases:
                    rx["instructions"][0]["value"][field] = value
                with self.subTest(field=field, value=value):
                    old, marked, current = cases
                    invalid = pack.mark(marked, [2, 3], normal=old)
                    self.assertIsNone(invalid["normal"])
                    self.unset(previous=dict(marked, onetime=invalid), normal=old, current=current)

    @patch.object(pack, "direction_masters", side_effect=OSError)
    def test_unreadable_master_keeps_previous_unset(self, _masters):
        self.assertIsNone(self.temporary()["onetime"]["normal"])
        self.unset()

    def test_legacy_and_recovery_keep_saved_meaning(self):
        for args in ({}, {"supported": True}, {"echoed": self.mark}, {"supported": True, "echoed": {}}):
            self.assertRaisesRegex(ValueError, "stale_client", pack.correction, self.marked, **args)
        self.assertRaisesRegex(ValueError, "disabled", pack.mark, self.second, [2], recovery=True)
        self.unset(supported=False)
        self.unset(recovery=True)
        self.assertEqual(pack.classify(self.marked), "onetime")
        self.assertEqual(pack.correction(self.marked, supported=True, echoed=self.mark), self.mark)
