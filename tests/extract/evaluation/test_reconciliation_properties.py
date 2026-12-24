"""Paired synthetic controls for replay order, qualifier loss and false acceptance."""
from collections import Counter
from itertools import permutations
import unittest

from clinical_reconciliation import compare


_BODY = "本人は合成薬Aを1回5mg、1日2回内服しています。"
_DRUG = dict(name="合成薬A", subject="patient", status="current", action="none",
             negated=False, evidence=_BODY)


class ReconciliationProperties(unittest.TestCase):
    def test_condition_keeps_the_recipient_of_a_call(self):
        for trigger, expected in (("電話があったら", "hold"), ("発熱があれば", "supported")):
            body = f"本人に{trigger}、医師に連絡してください。"
            for condition, decision in ((trigger, expected), ("本人に" + trigger, "supported")):
                with self.subTest(condition=condition):
                    item = dict(kind="request", action="医師に連絡", evidence=body, condition=condition)
                    result, = compare(body, {"requests": [item]}).assertions
                    self.assertEqual(result.decision, decision)
                    if decision == "hold":
                        self.assertIn("condition", result.reasons)

    def test_condition_requires_the_entire_numeric_boundary_at_either_width(self):
        for threshold in ("38.5℃", "３８．５℃"):
            condition = threshold + "以上なら"
            body = f"体温が{condition}、看護師に連絡してください。"
            request = dict(kind="request", action="連絡", to="看護師", condition=condition, evidence=body)
            prior = {"requests": [request]}
            with self.subTest(threshold=threshold, control=True):
                result, = compare(body, prior).assertions
                self.assertEqual(result.decision, "supported")
            # Drop the tens digit, the integer part, the whole number, or the unit too.
            for start in (1, 3, 4, 5):
                with self.subTest(threshold=threshold, start=start):
                    changed = {"requests": [dict(request, condition=condition[start:])]}
                    report = compare(body, changed, prior=prior)
                    finding, = report.assertions
                    self.assertEqual(finding.decision, "hold")
                    self.assertIn("condition", finding.reasons)
                    difference, = report.differences
                    self.assertEqual(difference.reasons, ("condition",))

    def test_current_reading_depends_on_owner_and_time_before_multiplicity(self):
        for context in ("家族の体温は36.5℃。", "昨日の体温は36.5℃。"):
            for current, expected in (("36.5", "supported"), ("37.5", "hold")):
                for pair in permutations((context, f"本人の体温は{current}℃。")):
                    with self.subTest(pair=pair):
                        result, = compare("".join(pair), {"vitals": {"bt": 36.5}}).vitals
                        self.assertEqual(result.decision, expected)
                        if expected == "hold":
                            self.assertIsNone(result.candidate)

    def test_lossless_pairing_is_invariant_under_both_list_orders(self):
        dose = dict(_DRUG, dose="5mg")
        frequency = dict(_DRUG, freq="1日2回")
        # Only one new record carries frequency. Assigning it to the old
        # dose-only record first would falsely report lost information.
        for old in permutations((dose, frequency)):
            for new in permutations((dose | frequency, dict(dose, route="oral"))):
                with self.subTest(first_old_has_dose="dose" in old[0], first_new_has_freq="freq" in new[0]):
                    report = compare(_BODY, {"meds": list(new)}, prior={"meds": list(old)})
                    self.assertEqual(report.differences, ())

    def test_confirmed_changes_do_not_depend_on_either_list_order(self):
        dose = dict(_DRUG, dose="5mg")
        frequency = dict(_DRUG, freq="1日2回")
        route = dict(_DRUG, route="oral")
        both = dose | frequency
        wrong = dict(_DRUG, dose="10mg")
        unverified = dict(dose, unverified=True)
        for name, old, new, expected in (
                ("two old items could be the one new item", (dose, frequency), (_DRUG,), {("unretained", ()): 2}),
                ("either old item could be the one still held", (dose, frequency), (both, route),
                 {("ambiguous", ()): 1}),
                ("one old item could be either new item", (_DRUG, frequency), (dose, dose | {"route": "oral"}),
                 {("unretained", ()): 1}),
                ("a sound item is held only by a wrong one", (_DRUG, wrong), (wrong, wrong),
                 {("weakened", ("dose",)): 1}),
                ("a sound candidate is preferred to a wrong one", (_DRUG, _DRUG), (_DRUG, route, wrong), {}),
                ("the verified copy is gone", (dose, unverified), (unverified,), {("missing", ()): 1}),
                ("an unchanged item leaves one pair", (dose, frequency), (dose, dose | {"route": "oral"}),
                 {("changed", ("freq",)): 1}),
                ("only one pair is left", (dose, frequency), (frequency, _DRUG), {("changed", ("dose",)): 1}),
                ("one distinct item is gone", (dose, frequency), (dose,), {("missing", ()): 1})):
            for prior in permutations(old):
                for current in permutations(new):
                    with self.subTest(name, prior=prior, current=current):
                        found = compare(_BODY, {"meds": list(current)}, prior={"meds": list(prior)}).differences
                        self.assertEqual(Counter((x.decision, x.reasons) for x in found), expected)

    def test_a_repeated_item_is_lost_only_with_its_last_copy(self):
        dose = dict(_DRUG, dose="5mg")
        frequency = dict(_DRUG, freq="1日2回")
        requoted = dict(dose, evidence="合成薬Aを1回5mg")
        for name, old, new, expected in (
                ("merged", (dose, dose), (dose,), {("duplicate", ()): 1}),
                ("merged under another quote", (dose, requoted), (dose,), {("duplicate", ()): 1}),
                ("both kept", (dose, dose), (dose, dose), {}),
                ("both gone", (dose, dose), (), {("missing", ()): 1, ("duplicate", ()): 1}),
                ("dose lost while merging", (dose, dose), (_DRUG,), {("changed", ("dose",)): 1, ("duplicate", ()): 1}),
                ("another item gone", (dose, dose, frequency), (dose,), {("missing", ()): 1, ("duplicate", ()): 1})):
            for prior in permutations(old):
                with self.subTest(name, prior=prior):
                    found = compare(_BODY, {"meds": list(new)}, prior={"meds": list(prior)}).differences
                    self.assertEqual(Counter((x.decision, x.reasons) for x in found), expected)

    def test_single_attribute_removal_reports_exactly_the_removed_qualifier(self):
        full = dict(_DRUG, dose="5mg", freq="1日2回", route="oral")
        prior = {"meds": [full]}
        control, = compare(_BODY, prior).assertions
        self.assertEqual(control.decision, "supported")
        for key in ("subject", "status", "negated", "action", "dose", "freq", "route"):
            with self.subTest(key=key):
                partial = full.copy()
                del partial[key]
                report = compare(_BODY, {"meds": [partial]}, prior=prior)
                change, = report.differences
                self.assertEqual((change.decision, change.reasons), ("changed", (key,)))
                self.assertEqual((change.index, change.prior_index), (0, 0))

    def test_medication_schedule_and_form_loss_and_replacement_are_visible(self):
        body = "本人は合成薬Aの錠剤を朝食後に内服しています。7日分、12月1日から12月7日までです。"
        full = dict(_DRUG, evidence=body, form="錠剤", timing="朝食後", days="7日分",
                    period="12月1日から12月7日まで")
        prior = {"meds": [full]}
        same = compare(body, prior, prior=prior)
        self.assertEqual(same.assertions[0].decision, "supported")
        self.assertEqual(same.differences, ())
        for key, wrong in (("form", "散剤"), ("timing", "就寝前"), ("days", "14日分"), ("period", "2週間")):
            for value in (None, wrong):
                with self.subTest(key=key, value=value):
                    new = full.copy()
                    if value is None:
                        del new[key]
                    else:
                        new[key] = value
                    report = compare(body, {"meds": [new]}, prior=prior)
                    change, = report.differences
                    self.assertEqual((change.decision, change.reasons), ("changed", (key,)))
                    if value is not None:
                        self.assertIn(key, report.assertions[0].reasons)
