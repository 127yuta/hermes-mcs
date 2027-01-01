"""一包化後の変更と現物確認。処方と観察はすべて合成。"""
from copy import deepcopy
from unittest import TestCase

from pharmacy_dispensing import content_digest
from pharmacy_pack_review_scope import Reference, review_scope
from pharmacy_usage_master import EDITION

AM, PM = "morning", "evening"
DAYS = [f"2027-01-{n}" for n in range(10, 15)]
START, END = DAYS[0], DAYS[-1]
EVENING = dict(kind="schedule", targets=[{"scope": "line", "number": 1}], timings=[PM])
DAILY = dict(EVENING, status="confirmed", value={"pattern": "daily"})


def _old(*instructions):
    lines = [dict(position=n * 2, drug_name=name, line_kind="regular", timings=slots, per_day=len(slots), rp_no=n, started_on="2027-01-01", ended_on=END, days=14, one_pack=True)
             for n, (name, slots) in enumerate(zip("ABCDE", [[AM, PM], [AM, PM], [PM], [AM], [PM]]), 1)]
    groups = [dict(group_no=1, kind="one_pack", positions=[1, 2, 3, 4], timings=[]), dict(group_no=2, kind="separate", positions=[3], timings=[PM]), dict(group_no=3, kind="one_pack", positions=[5], timings=[PM])]
    return dict(patient_id=7, prescription_id=11, version=3, instruction_version=2, issued_on="2027-01-01", prescription_kind="regular", institution="合成", department="", prescriber="", lines=lines, prep_groups=groups, mixes=[], instructions=list(instructions))


def _stop(number=1, **fields):
    return dict(previous=dict(prescription_id=11, version=3, position=number), relation="stop", starts_on=START, first_timing=PM, timings=[PM], evidence="prescription", confirmation="confirmed") | fields


def _change(*items, key=11, version=4):
    return dict(patient_id=7, prescription_id=key, version=version, medication_changes=list(items))


def _seen(key=1, timing=PM, **fields):
    targets = [dict(prescription_id=11, prescription_version=3, position=n, stale=False) for n in (2, 4, 6, 8, 10)]
    return dict(dict(patient_id=7, observation_id=key, version=1, place="自宅", place_kind="calendar", source="direct", result="set", witnessed=True, current=True, stale=False, timing=timing, starts_on="2027-01-01", ends_on=END, targets=targets), **fields)


def _target(position):
    return dict(prescription_id=11, prescription_version=3, position=position, stale=False)


def _names(row):
    return {key: [drug["drug_name"] for drug in row[key]] for key in ("changed", "pending", "planned_companions")}


class PackReviewScope(TestCase):
    def test_evening_and_all_timings_are_doses_only(self):
        old, rows, before = _old(), [_seen(2, AM), _seen()], content_digest(_old())
        coded = deepcopy(old)
        coded["lines"][0].update(timings=[], usage="１日２回朝夕食後　服用", direction=dict(form="1", edition=EDITION, code="1012040400000000"))
        evenings, mornings = [(d, PM) for d in DAYS], [(d, AM) for d in DAYS[1:]]
        for slots, expected in (([PM], evenings), ([], evenings + mornings)):
            changes = [_change(_stop(timings=slots))]
            result = review_scope(old, changes, rows)
            self.assertEqual(review_scope(coded, changes, rows), result)
            self.assertCountEqual([r["reference"].moment for r in result], expected)
            for r in result:
                self.assertEqual((_names(r), r["observed_set"], r["handling"]),
                                 (dict(changed=["A"], pending=[], planned_companions=["B"] if r["reference"].moment[1] == PM else ["B", "D"]), True, {}))
                self.assertFalse({"packets", "packet_count", "packets_per_dose", "received", "taken"} & r.keys())
        self.assertEqual(content_digest(old), before)

    def test_last_timing_group_scope_and_separate_instruction(self):
        old = _old(dict(kind="packing", status="confirmed", value={"method": "separate"}, targets=[{"scope": "line", "number": 2}], starts_on="2027-01-11"))
        old["prep_groups"][0]["timings"] = [PM]
        result = review_scope(old, [_change(_stop(relation="hold", timings=[], ends_on="2027-01-12", last_timing=AM))], [_seen(), _seen(2, AM)])
        self.assertEqual({r["reference"].moment: _names(r)["planned_companions"] for r in result if r["changed"]},
                         {(START, PM): ["B"], ("2027-01-11", PM): [], ("2027-01-11", AM): [], ("2027-01-12", AM): []})
        after = [r for r in result if not r["changed"]]
        self.assertEqual([r["reference"].moment for r in after], [("2027-01-12", PM), ("2027-01-13", AM), ("2027-01-13", PM), ("2027-01-14", AM), ("2027-01-14", PM)])
        self.assertTrue(all("change_unknown" in r["reasons"] and _names(r)["pending"] == ["A"] for r in after))
        resumed = review_scope(old, [_change(_stop(), _stop(relation="resume", starts_on=DAYS[3], first_timing=PM))], [_seen()])
        self.assertTrue([bool(r["changed"]) for r in resumed] == [True, True, True, False, False] and all("change_unknown" in r["reasons"] for r in resumed[3:]))
        chain = review_scope(old, [_change(_stop(relation="hold", ends_on=DAYS[1]), _stop(starts_on=DAYS[2]))], [_seen()])
        self.assertTrue(len(chain) == 5 and all(_names(r) == dict(changed=["A"], pending=[], planned_companions=["B"] if i == 0 else []) for i, r in enumerate(chain)))

    def test_old_schedule_gaps_and_stale_bounds(self):
        old = _old(dict(DAILY, starts_on="2027-01-11", ends_on="2027-01-12"))
        old["lines"][1]["ended_on"] = "2027-01-11"
        rows = review_scope(old, [_change(_stop())], [_seen(stale=True, witnessed=False)])
        self.assertEqual([(r["reference"].moment[0], _names(r)["planned_companions"]) for r in rows], [("2027-01-11", ["B"]), ("2027-01-12", [])])
        self.assertTrue(all(not r["observed_set"] and "basis" in r["reasons"] for r in rows))
        old["lines"][0]["interval_days"] = 2
        row, = review_scope(old, [_change(_stop())], [_seen()])
        self.assertTrue("schedule_unknown" in row["reasons"] and not row["changed"] and not review_scope(old, [_change(_stop(timings=[]))], [_seen(timing=AM, ends_on=START)]))
        old = _old(dict(DAILY, starts_on="2027-01-01", ends_on="2027-01-09"), dict(DAILY, starts_on="2027-01-12", ends_on=END))
        changes, tenth = [_change(_stop())], _seen(2, starts_on=START, ends_on=START)
        self.assertEqual([(r["reference"].moment, _names(r)["changed"]) for r in review_scope(old, changes, [_seen(), tenth])], [((d, PM), ["A"]) for d in DAYS[2:]])
        old["instructions"] = [dict(DAILY, timings=[AM], ends_on="2027-01-09")]
        row, = review_scope(old, changes, [dict(tenth, timing="unknown", witnessed=False)])
        self.assertEqual((row["reference"].moment, _names(row)["pending"]), ((START, "unknown"), ["A"]))
        old["lines"][0].update(interval_days=2, started_on="2027-01-12", ended_on=None)
        for status in ("none", "not_applicable"):
            old["instructions"] = [dict(EVENING, status=status)]
            self.assertFalse(review_scope(old, changes, [tenth]))

    def _check_days(self, old, change):
        facts = {r["reference"]: {"collection": "collected"} for r in review_scope(_old(), [_change(_stop())], [_seen()])}
        rows = review_scope(old, [change], [_seen()], handling=facts)
        self.assertEqual([r["group"] for r in rows], ["review", "review", "unknown", "unknown", "review"])
        old["instructions"].reverse()
        change["medication_changes"].reverse()
        for day, row in zip(DAYS, rows, strict=True):
            self.assertEqual(review_scope(old, [change], [_seen(starts_on=day, ends_on=day)], handling=facts), [dict(row, starts_on=day, ends_on=day)])
        return rows

    def test_overlapping_schedule_and_uncertain_bounds(self):
        target = [{"scope": "line", "number": 5}]
        for status in ("unknown", "conflict", "omitted"):
            pending = dict(EVENING, status=status, starts_on=DAYS[2], ends_on=DAYS[3])
            other = _old(dict(DAILY, targets=target, ends_on=DAYS[1]), dict(pending, targets=target))
            for old, change, drug in ((_old(DAILY, pending), _change(_stop()), "A"), (other, _change(_stop(), _stop(5)), "E")):
                self.assertEqual([_names(r)["pending"] for r in self._check_days(old, change)], [[], [], [drug], [drug], []])
        for fields in (dict(interval_days=2), dict(started_on=None)):
            old = _old()
            old["lines"][0].update(ended_on="2027-01-09", **fields)
            self.assertFalse(review_scope(old, [_change(_stop())], [_seen(starts_on=END)]))
            old["lines"][0]["ended_on"] = START
            self.assertEqual(((r := review_scope(old, [_change(_stop())], [_seen()])[0])["reference"].moment, _names(r)["pending"]), ((START, PM), ["A"]))

    def test_handling_undated_and_observation_boundaries(self):
        changes, rows = [_change(_stop())], [_seen(2, place="施設", ends_on="2027-01-12"), _seen()]
        refs = [r["reference"] for r in review_scope(_old(), changes, rows)]
        self.assertEqual([r.place[1] for r in refs], ["施設"] * 3 + ["自宅"] * 5)
        facts = {**{r: {"collection": "collected"} for r in refs[:3]}, refs[4]: {"collection": "partial"}, refs[5]: {"collection": "uncollected"},
                 refs[6]: {"collection": "collected", "repacked": True}, refs[7]: {"taken": False, "removed": True}}
        result = review_scope(_old(), changes, rows, handling=facts)
        self.assertEqual(([r["group"] for r in result], [r["reasons"] for r in result[3:6]]), (["review"] * 3 + ["unknown"] * 5, [["collection_unknown"], ["partial"], ["uncollected"]]))
        self.assertTrue("reset_unknown" in result[6]["reasons"] and [r["handling"] for r in result] == [facts.get(ref, {}) for ref in refs])
        for fields, reason in ((dict(starts_on="", ends_on="", witnessed=False), "date_unknown"), (dict(timing="unknown", witnessed=False), "timing_unknown"), (dict(targets=[], witnessed=False), "target_unknown")):
            res = review_scope(_old(), changes, [_seen(**fields)])
            self.assertEqual([r["reference"].moment[0] for r in res], DAYS if reason == "target_unknown" else [None])
            self.assertTrue(all(reason in r["reasons"] and not r["changed"] and not r["observed_set"] for r in res))
        for fields in (dict(place="未確認"), dict(place="場所不明"), dict(result="empty"), dict(result="unclear", witnessed=False), dict(source="family", witnessed=False), dict(stale=True, witnessed=False), dict(current=False, witnessed=False)):
            row = _seen(starts_on=END, **fields)
            r, = review_scope(_old(), changes, [row])
            self.assertEqual((r["group"], r["observed_set"], r["handling"], r["result"]), ("unknown" if row["current"] else "history", False, {}, row["result"]))

    def test_corrected_line_and_explicit_old_edition(self):
        old, seen = _old(), [_seen()]
        change = dict(_change(_stop(previous={"position": 2})), lines=old["lines"][:2][::-1])
        evenings = review_scope(old, [_change(_stop())], seen)
        self.assertEqual(review_scope(old, [change], seen), evenings)
        change["lines"].append(dict(old["lines"][0], rp_no=3))
        row, = review_scope(old, [change], seen)
        self.assertTrue("target_unknown" in row["reasons"] and not row["changed"])
        hold = _stop(previous={"position": 2}, relation="hold", starts_on=DAYS[2], ends_on=DAYS[3])
        change["medication_changes"] = [_stop(previous={"position": 1}), hold]
        rows = review_scope(old, [change], seen, handling={r["reference"]: {"collection": "collected"} for r in evenings})
        self.assertEqual(([r["group"] for r in rows], [_names(r)["planned_companions"] for r in rows]),
                         (["review", "review", "unknown", "unknown", "unknown"], [["A"], ["A"], [], [], []]))
        self.assertEqual([r["reasons"] for r in rows], [[], [], ["target_unknown"], ["target_unknown"], ["change_unknown", "target_unknown"]])
        change["lines"] = [old["lines"][0], dict(old["lines"][3], dosage="2錠"), old["lines"][1]]
        hold.update(timings=[], first_timing=AM)
        self.assertEqual(review_scope(old, [change], seen), evenings)
        morning, = review_scope(old, [change], [_seen(timing=AM, starts_on=DAYS[2], ends_on=DAYS[2])])
        self.assertTrue("target_unknown" in morning["reasons"] and not morning["changed"])
        edited = dict(_change(_stop(previous={"position": 1}, timings=[], starts_on=DAYS[2])), lines=[dict(old["lines"][0], timings=[AM], per_day=1), *old["lines"][1:]])
        ed_pm, = review_scope(old, [edited], [_seen(starts_on=DAYS[2], ends_on=DAYS[2], stale=True, witnessed=False)])
        self.assertTrue({"target_unknown", "basis"} <= set(ed_pm["reasons"]) and not ed_pm["changed"])
        unk, = review_scope(old, [_change(_stop(previous={}, relation="unknown", starts_on=END))], [_seen(starts_on=END)])
        self.assertTrue({"target_unknown", "change_unknown"} <= set(unk["reasons"]))
        seen1 = _seen(starts_on=END)
        for prior in (None, {"position": 1}, dict(prescription_id=11, position=1)):
            self.assertFalse(review_scope(old, [_change(_stop(previous=prior), key=20)], [seen1]))
        for ver in (2, 4):
            r, = review_scope(old, [_change(_stop(previous=dict(prescription_id=11, version=ver, position=1)), key=20)], [seen1])
            self.assertTrue("target_unknown" in r["reasons"] and not r["changed"])
        self.assertFalse(review_scope(old, [_change(_stop(previous=dict(prescription_id=11, version=1, position=1)), version=2)], [seen1]))
        mixed, = review_scope(old, [_change(_stop(1), _stop(previous=dict(prescription_id=11, version=4, position=2)), key=20)], [seen1],
                              handling={Reference((20, 4), (11, 3), (1, 1), (END, PM), ("calendar", "自宅")): {"collection": "collected"}})
        self.assertTrue(mixed["group"] == "unknown" and "target_unknown" in mixed["reasons"] and not mixed["planned_companions"])
        change = _change(_stop(2), key=20)
        old["prep_groups"][0]["positions"], old["prep_groups"][2]["positions"] = [1, 3, 4], [2, 5]
        self.assertTrue(_names(review_scope(old, [change], [seen1])[0]) == dict(changed=["B"], pending=[], planned_companions=["E"]) and not review_scope(old, [change], [dict(seen1, targets=seen1["targets"][:1])]))
        res_mix, = review_scope(old, [_change(_stop(1), key=20)], [dict(seen1, targets=[seen1["targets"][1], {"item_key": "r1"}])])
        prn_reg, = review_scope(old, [_change(_stop(1))], [_seen(timing="prn", starts_on=END, targets=seen1["targets"][:1])])
        self.assertTrue("target_unknown" in res_mix["reasons"] and not res_mix["changed"] and prn_reg["group"] == "unknown" and "timing_unknown" in prn_reg["reasons"] and _names(prn_reg)["pending"] == ["A"])
        prn_old = _old()
        prn_old["lines"][0].update(line_kind="prn", timings=[], per_day=None, ended_on="2027-01-05")
        self.assertFalse(review_scope(prn_old, [_change(_stop(1, timings=[]))], [_seen(timing="prn", starts_on=END)]))
        for bad_c, bad_s in ((dict(change, patient_id=8), seen1), (change, dict(seen1, patient_id=8)), (dict(change, void_kind="wrong_patient"), seen1)):
            self.assertFalse(review_scope(old, [bad_c], [bad_s]))
        for fields in (dict(prescription_version=4), dict(instruction_version=1), dict(position=99)):
            r, = review_scope(old, [change], [dict(seen1, targets=[dict(position=4, prescription_id=11, prescription_version=3) | fields])])
            self.assertTrue("target_unknown" in r["reasons"] and not r["changed"])

    def test_archived_position_map_pending_and_replacement(self):
        old, seen = _old(), _seen(starts_on=END, ready=True)
        old["instruction_positions"] = [line.pop("position") for line in old["lines"]]
        for n, line in enumerate(old["lines"], 1):
            line.update(position=n, rp_no=1 if n <= 2 else n)
        seen["targets"] = seen["targets"][:2]
        row, = review_scope(old, [_change(_stop(2), key=20)], [seen])
        self.assertTrue((_names(row), row["handling"]) == (dict(changed=["B"], pending=[], planned_companions=["A"]), {}) and not ({"packet", "received", "ready", "taken", "packets_per_dose"} & row.keys()))
        old["instruction_positions"] = [2, 2, 6, 8, 10]
        self.assertIn("target_unknown", review_scope(old, [_change(_stop(2), key=20)], [seen])[0]["reasons"])
        for number, drug, relation in ((2, "B", "stop"), (1, "A", "hold")):
            for status in ("pending", "conflict"):
                item = _stop(number, relation=relation, confirmation=status, pending_reason="relation")
                changes = [_change(_stop(), item)]
                r, = review_scope(_old(), changes, [_seen(starts_on=END)])
                self.assertEqual((_names(r), r["group"]), (dict(changed=["A"] if number == 2 else [], pending=[drug], planned_companions=[]), "unknown"))
                del item["starts_on"], item["first_timing"]
                unknown, dated = review_scope(_old(), changes, [_seen(starts_on=END)], handling={r["reference"]: {"collection": "collected"}})
                self.assertEqual((unknown["reference"].moment, _names(unknown)["pending"], _names(dated)), ((None, PM), [drug], dict(changed=["A"], pending=[], planned_companions=["B"] if number == 1 else [])))
                self.assertTrue(dated["group"] == "unknown" and "change_unknown" in dated["reasons"])
        old, member = _old(), dict(prescription_id=11, prescription_version=3, position=2, instruction_version=2)
        seen = _seen(starts_on=END, packet=dict(members=[member], starts_on=END, ends_on=END, packets_per_dose=2, packet_id="a" * 32), targets=[dict(member, stale=False)])
        item = _stop(relation="replace", position=2, role="temporary", ends_on=END, last_timing=PM)
        r, = review_scope(old, [_change(item, key=22)], [seen])
        self.assertTrue((_names(r), r["handling"]) == (dict(changed=["A"], pending=[], planned_companions=["B"]), {}) and not ({"packet", "packets_per_dose"} & r.keys() or review_scope(old, [_change(dict(item, relation="add"), key=22)], [seen])))

    def test_partial_observation_keeps_same_pack_changes_unconfirmed(self):
        old = _old()
        row_b = _seen(targets=[_target(4)])
        result = review_scope(old, [_change(_stop())], [row_b])
        self.assertEqual([r["reference"].moment for r in result], [(d, PM) for d in DAYS])
        for row in result:
            self.assertEqual(_names(row), dict(changed=[], pending=["A"], planned_companions=[]))
            self.assertEqual((row["group"], row["observed_set"]), ("unknown", False))
            self.assertIn("target_unknown", row["reasons"])
        row_a = _seen(targets=[_target(2)])
        both = review_scope(old, [_change(_stop(), _stop(2))], [row_a])
        self.assertEqual([_names(r) for r in both], [dict(changed=["A"], pending=["B"], planned_companions=[])] * len(DAYS))
        numbered = review_scope(old, [_change(_stop())], [row_b], with_change_numbers=True)
        self.assertEqual(numbered, [dict(r, change_numbers=[]) for r in result])
        virtual = dict(row_b, observation_id=0, version=0, result="unclear", witnessed=False)
        self.assertFalse(review_scope(old, [_change(_stop())], [virtual], with_change_numbers=True))

    def test_partial_observation_respects_packet_boundaries_and_unknown_dates(self):
        old = _old()
        for position in (6, 8, 10):
            row = _seen(targets=[_target(position)])
            self.assertFalse(review_scope(old, [_change(_stop())], [row]))
            self.assertFalse(review_scope(old, [_change(_stop())], [dict(row, starts_on="", ends_on="")]))
        undated, = review_scope(old, [_change(_stop())], [_seen(starts_on="", ends_on="", targets=[_target(4)])])
        self.assertEqual((undated["reference"].moment, _names(undated)["pending"]), ((None, PM), ["A"]))
        self.assertTrue({"date_unknown", "target_unknown"} <= set(undated["reasons"]))
        unknown_time, = review_scope(old, [_change(_stop())], [_seen(timing="unknown", starts_on=START, ends_on=START, targets=[_target(4)])])
        self.assertEqual((unknown_time["reference"].moment, _names(unknown_time)["pending"]), ((START, "unknown"), ["A"]))
        self.assertIn("timing_unknown", unknown_time["reasons"])
        continuing = _old()
        continuing["lines"][0]["ended_on"] = None
        undated_continuing, = review_scope(continuing, [_change(_stop())], [_seen(starts_on="", ends_on="", targets=[_target(4)])])
        self.assertEqual(_names(undated_continuing)["pending"], ["A"])
        packed = _seen(targets=[_target(4)], packet=dict(members=[_target(4)], starts_on=START, ends_on=END, packets_per_dose=1))
        self.assertFalse(review_scope(old, [_change(_stop())], [packed]))
        outside = _seen(targets=[_target(6), _target(10)], packet=dict(members=[_target(10)], starts_on=START, ends_on=END, packets_per_dose=1))
        self.assertFalse(review_scope(old, [_change(_stop())], [outside]))
        morning_only = _old()
        morning_only["prep_groups"][0]["timings"] = [AM]
        self.assertFalse(review_scope(morning_only, [_change(_stop())], [_seen(targets=[_target(4)])]))

    def test_packet_confirms_only_its_members_among_observed_targets(self):
        old = _old()
        for timing, member in ((PM, 10), (AM, 8)):
            with self.subTest(timing=timing):
                change = _change(_stop(timings=[timing], first_timing=timing))
                packet = dict(members=[_target(member)], starts_on=START, ends_on=END, packets_per_dose=1)
                row = _seen(timing=timing, targets=[_target(4), _target(member)], packet=packet)
                reviewed = review_scope(old, [change], [row])
                self.assertEqual([r["reference"].moment for r in reviewed], [(d, timing) for d in DAYS])
                for review in reviewed:
                    self.assertEqual(_names(review)["pending"], ["A"])
                    self.assertIn("target_unknown", review["reasons"])
                packet["members"] = row["targets"]
                self.assertFalse(review_scope(old, [change], [row]))

    def test_unrelated_stop_does_not_trigger_undated_resumption(self):
        observed = _seen(targets=[_target(4)])
        resume = _stop(1, relation="resume", starts_on=None)
        self.assertFalse(review_scope(_old(), [_change(_stop(5), resume)], [observed]))
        packet = dict(members=[_target(4)], starts_on=START, ends_on=DAYS[1], packets_per_dose=1)
        changes = [_change(_stop(1, ends_on=DAYS[1]), resume)]
        self.assertFalse(review_scope(_old(), changes, [dict(observed, packet=packet)]))
        self.assertTrue(review_scope(_old(), changes, [observed]))
        self.assertFalse(review_scope(_old(), [_change(_stop(starts_on="bad"))], [observed]))

    def test_unconfirmed_peer_uses_only_possible_dates_and_slots(self):
        observed = _seen(targets=[_target(4)])
        def moments(old, row=observed, change=None):
            results = review_scope(old, [_change(change or _stop())], [row])
            for result in results:
                self.assertEqual(_names(result), dict(changed=[], pending=["A"], planned_companions=[]))
                self.assertFalse(result["observed_set"])
            return [r["reference"].moment for r in results]

        rule = dict(kind="packing", status="confirmed", value={"method": "separate"},
                    targets=[dict(scope="line", number=2)])
        for old in (_old(dict(rule, starts_on=DAYS[2])), _old()):
            old["lines"][1]["ended_on"] = DAYS[1] if not old["instructions"] else END
            self.assertEqual(moments(old), [(day, PM) for day in DAYS[:2]])
        for number in (1, 2):
            unknown = dict(rule, status="pending", targets=[dict(scope="line", number=number)])
            self.assertEqual(moments(_old(unknown)), [(day, PM) for day in DAYS])
            self.assertFalse(moments(_old(dict(unknown, status="confirmed"))))
        for result in ("empty", "unclear"):
            self.assertFalse(moments(_old(), dict(observed, result=result)))
        packet = dict(members=[_target(4)], starts_on=DAYS[1], ends_on=DAYS[3])
        self.assertEqual(moments(_old(), dict(observed, packet=packet)), [(START, PM), (END, PM)])
        at_start = _seen(timing="unknown", starts_on=START, ends_on=START, targets=[_target(8)])
        self.assertFalse(moments(_old(), at_start, _stop(timings=[])))
        self.assertEqual(moments(_old(), dict(at_start, starts_on=END, ends_on=END), _stop(timings=[])),
                         [(END, "unknown")])
        unknown = dict(observed, starts_on="", ends_on="")
        morning = _old()
        morning["prep_groups"][0]["timings"] = [AM]
        for timing in (PM, "prn"):
            self.assertFalse(moments(morning, dict(unknown, timing=timing), _stop(timings=[])))
        for old in (_old(rule), _old()):
            old["lines"][0]["ended_on"] = None
            targets = [_target(4 if old["instructions"] else 8)]
            self.assertFalse(moments(old, dict(unknown, targets=targets)))
        disjoint = _old()
        disjoint["lines"][1]["ended_on"] = "2027-01-09"
        self.assertFalse(moments(disjoint, unknown))

    def test_replay_restoration_withdrawal_and_late_observation_keep_the_original(self):
        old, seen, change = _old(), _seen(starts_on=END), _change(_stop(), _stop(2))
        inputs = old, [change, _change(_stop(relation="resume", position=1, role="continue"), version=5), dict(_change(version=6), medication_withdrawals=[dict(number=1, reason="withdrawn")]), change], [seen, _seen(9, starts_on=END), seen]
        before, (original,), result = deepcopy(inputs), review_scope(old, [change], [seen]), review_scope(*inputs)
        self.assertEqual((result, result, inputs, len(result)), (review_scope(*inputs), review_scope(old, reversed(inputs[1]), reversed(inputs[2])), before, 2))
        self.assertEqual((result[0], original["reference"], _names(original), result[1]["reference"].observation), (dict(original, group="history", observed_set=False), Reference((11, 4), (11, 3), (1, 1), (END, PM), ("calendar", "自宅")), dict(changed=["A", "B"], pending=[], planned_companions=[]), (9, 1)))
