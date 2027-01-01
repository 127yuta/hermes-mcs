"""#1782 既存の処方プレビューに試算を含め、対象の版、日程の差、権限、非保存を確かめる。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_absences
import homecare_testkit as kit
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
import pharmacy_residual_reconciliation as reconciliation
from test_pharmacy_medication_changes import _copy, _drug, _item, _ref, _world


def _bid(key="A", rp=1, days=28, start="2027-01-01", **extra):
    return _drug(key, rp, amount="2", slots=("morning", "evening"), days=days, started_on=start,
                 code="1012040400000000", usage="１日２回朝夕食後　服用", **extra)


def _request(*changes, kind="days", mode="prescription_days"):
    return {"operation": {"kind": kind, "days_input": mode,
                          "targets": {"positions": [item["position"] for item in changes]}},
            "changes": list(changes)}


class ScheduleProposal(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "schedule.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.values = self.w.values("2027-01-01", [_bid()])
        self.changes = _request(dict(position=1, days=14))

    def lookup(self, changes, *, allowed=None, actor=None, **params):
        body = dict(values=self.values, schedule_preview=changes, **params)
        original, total = deepcopy(body), self.db.total_changes
        try:
            return self.w.write("prescription.preview", body, allowed=allowed, actor=actor)["schedule_preview"]
        finally:
            self.assertEqual((body, self.db.total_changes), (original, total))

    def test_same_preview_opt_in_and_recheck_never_change_the_draft(self):
        old = self.w.write("prescription.preview", {"values": self.values})
        self.assertNotIn("schedule_preview", old)
        with_plan = self.w.write("prescription.preview", {"values": self.values, "schedule_preview": self.changes})
        result = with_plan.pop("schedule_preview")
        self.assertEqual(with_plan, old)
        self.assertNotIn("snapshot", result)
        line, = result["lines"]
        self.assertEqual((line["before"]["planned_doses"], line["after"]["planned_doses"]), (56, 28))
        self.assertEqual(len(line["diff"]["removed_doses"]), 28)
        self.assertEqual(line["decision"], "eligible")
        recheck = dict(self.changes, expected_revision=result["revision"])
        same = self.lookup(recheck)
        self.assertEqual(same["revision"], result["revision"])
        self.assertTrue(same["validation"]["applicable"])
        self.values["lines"] = [_bid("B")]
        changed = self.lookup(recheck)
        self.assertTrue(changed["validation"]["stale"])
        self.assertFalse(changed["validation"]["applicable"])
        self.assertFalse(changed["validation"]["partial_allowed"])

    def test_registered_changes_limit_first_and_last_doses_only_on_the_matching_row(self):
        first = _item(role="new", start="2027-01-10", first_timing="evening")
        other = _bid("B", 2, start="2027-01-10")
        for event, count in ((first, 55), (dict(first, ends_on="2027-02-06", last_timing="morning"), 54)):
            with self.subTest(count=count):
                self.values = self.w.values("2027-01-09", [_bid(start="2027-01-10"), other], changes=[event])
                result = self.lookup(_request(dict(position=2, days=14)))
                a, b = result["lines"]
                self.assertEqual((a["before"]["planned_doses"], a["after"]["planned_doses"]), (count, count))
                self.assertEqual(a["before"]["first_dose"], {"date": "2027-01-10", "timing": "evening"})
                self.assertEqual((b["before"]["planned_doses"], b["after"]["planned_doses"]), (56, 28))

    def test_daily_usage_does_not_override_a_stop_in_the_registered_comment(self):
        self.values["lines"] = [_bid(comment="1/20で中止"), _bid("B", 2, comment="粉砕して一包化")]
        a, b = self.lookup(self.changes)["lines"]
        self.assertIsNone(a["before"]["planned_doses"])
        self.assertIsNone(a["after"]["planned_doses"])
        self.assertEqual(a["diff"]["comparison_status"], "unresolved")
        self.assertEqual(b["after"]["planned_doses"], 56)

    def test_changes_in_a_dosing_comment_make_a_previous_preview_stale(self):
        checked = self.lookup(self.changes)
        self.values["lines"][0]["comment"] = "月水金"
        result = self.lookup(dict(self.changes, expected_revision=checked["revision"], expected_recheck=checked["recheck"]))
        self.assertTrue(result["validation"]["stale"])
        self.assertIn("usage_mismatch", result["validation"]["stale_reasons"])
        self.assertFalse(result["validation"]["applicable"])
        self.assertIsNone(result["lines"][0]["after"]["planned_doses"])

    def test_pending_boundary_and_ambiguous_changes_do_not_truncate_a_course(self):
        confirmed = _item(role="new", start="2027-01-01", first_timing="evening")
        for events in ([dict(confirmed, confirmation="pending", pending_reason="timing")],
                       [dict(confirmed, timings=["evening"])],
                       [confirmed, _item(start="2027-01-03", role="temporary")]):
            with self.subTest(events=events):
                self.values["medication_changes"] = events
                result = self.lookup(self.changes)
                self.assertFalse(result["validation"]["applicable"])
                self.assertIsNone(result["lines"][0]["before"]["planned_doses"])

    def test_within_prescription_previous_positions_only_block_the_original_drug(self):
        for kind in ("stop", "hold", "switch"):
            with self.subTest(kind=kind):
                details = {"ends_on": "2027-01-08"} if kind == "hold" else {}
                if kind == "switch":
                    details.update(role="new", position=2, first_timing="evening")
                change = _item(kind, previous={"position": 1}, start="2027-01-01", **details)
                self.values = self.w.values("2027-01-01", [_bid(), _bid("B", 2)], changes=[change])
                result = self.lookup(_request(dict(position=2, days=14)))
                a, b = result["lines"]
                self.assertIsNone(a["before"]["planned_doses"])
                self.assertIsNone(a["after"]["planned_doses"])
                self.assertEqual(b["before"]["planned_doses"], 55 if kind == "switch" else 56)
                self.assertEqual(b["after"]["planned_doses"], 27 if kind == "switch" else 28)
                self.assertTrue(result["validation"]["applicable"])

    def test_unmatched_or_pending_periods_are_not_full_days_without_timing_fields(self):
        for change in (_item(start="2027-01-01", confirmation="pending", pending_reason="timing"),
                       _item(start="2027-01-05"), _item(start="2027-01-01", ends_on="2027-01-14")):
            with self.subTest(change=change):
                self.values["medication_changes"] = [change]
                row, = self.lookup(self.changes)["lines"]
                self.assertIsNone(row["before"]["planned_doses"])
                self.assertEqual(row["decision"], "hold")

    def test_within_prescription_stop_outside_the_period_keeps_the_schedule(self):
        self.values["medication_changes"] = [_item("stop", previous={"position": 1}, start="2027-01-29")]
        row, = self.lookup(self.changes)["lines"]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (56, 28))

    def test_saved_first_evening_counts_only_actual_doses_in_an_edit(self):
        event = _item(role="new", start="2027-01-01", first_timing="evening")
        saved = self.w.create("2027-01-01", self.values["lines"], changes=[event])
        self.values.pop("patient_id")
        self.values["medication_changes"] = [event]
        result = self.lookup(self.changes, id=saved["prescription_id"], expected_version=saved["version"])
        row, = result["lines"]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (55, 27))
        self.assertTrue(result["validation"]["applicable"])

    def test_header_only_edit_keeps_the_first_evening_until_explicitly_withdrawn(self):
        event = _item(role="new", start="2027-01-01", first_timing="evening")
        saved = self.w.create("2027-01-01", self.values["lines"], changes=[event])
        self.values = {}
        result = self.lookup(self.changes, id=saved["prescription_id"], expected_version=saved["version"])
        row, = result["lines"]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (55, 27))
        self.assertTrue(result["validation"]["applicable"])

    def test_header_only_edit_does_not_ignore_an_explicit_last_day(self):
        event = _item(role="new", start="2027-01-01", ends_on="2027-01-28")
        saved = self.w.create("2027-01-01", self.values["lines"], changes=[event])
        self.values = {}
        result = self.lookup(self.changes, id=saved["prescription_id"], expected_version=saved["version"])
        row, = result["lines"]
        self.assertEqual(row["before"]["planned_doses"], 56)
        self.assertIsNone(row["after"]["planned_doses"])
        self.assertFalse(result["validation"]["applicable"])

    def test_next_course_after_a_switch_does_not_inherit_the_destination_end(self):
        prior = [_bid(key, i, days=14, start="2026-12-20", ended_on="2027-01-02")
                 for i, key in enumerate("BA", 1)]
        self.w.create("2026-12-20", prior,
                      changes=[_item("switch", role="new", position=2, previous={"position": 1}, start="2026-12-20")])
        self.values["lines"] = [_bid(start="2027-01-03")]
        result = self.lookup(self.changes)
        row, = result["lines"]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (56, 28))
        self.assertTrue(result["validation"]["applicable"])

    def test_pending_stop_after_an_ended_switch_is_not_just_the_end_of_the_course(self):
        prior = [_bid(key, i, days=14, start="2026-12-20", ended_on="2027-01-02")
                 for i, key in enumerate("BA", 1)]
        saved = self.w.create("2026-12-20", prior,
                              changes=[_item("switch", role="new", position=2, previous={"position": 1}, start="2026-12-20")])
        ref = dict(prescription_id=saved["prescription_id"], version=saved["version"], position=2)
        self.values["lines"] = [_bid(start="2027-01-03")]
        for status in ("confirmed", "pending"):
            with self.subTest(status=status):
                extra = {"pending_reason": "timing"} if status == "pending" else {}
                stop = self.w.create("2027-01-02", [_drug("C", days=1)], kind="temporary",
                                     changes=[_item("stop", previous=ref, start="2027-01-04",
                                                    confirmation=status, timings=["evening"], **extra)])
                for issued in ("2027-01-01", "2027-01-02", "2027-01-03"):
                    with self.subTest(issued=issued):
                        self.values["issued_on"] = issued
                        result = self.lookup(self.changes)
                        row, = result["lines"]
                        self.assertIsNone(row["before"]["planned_doses"])
                        self.assertIsNone(row["after"]["planned_doses"])
                        self.assertFalse(result["validation"]["applicable"])
                self.w.write("prescription.void", dict(id=stop["prescription_id"], kind="wrong_patient",
                                                       expected_version=stop["version"]))

    def test_holding_the_copy_does_not_hide_a_stop_or_extend_it_to_another_drug(self):
        for reason in ("same_day", "multiple_papers", "fill_review"):
            with self.subTest(reason=reason):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old = self.w.create("2026-12-18", [
                    _bid(k, n, days=14, start="2026-12-18", ended_on="2026-12-31")
                    for n, k in enumerate("AB", 1)])
                if reason == "multiple_papers":
                    self.w.create("2026-12-18", [_drug("D", days=3)])
                self.values = self.w.values("2027-01-01", [_bid(), _bid("B", 2)])
                if reason == "fill_review":
                    self.values["paper_origin"] = {"refill_count": 2}
                issued = "2027-01-01" if reason == "same_day" else "2026-12-30"
                note = self.w.create(issued, [_drug("C", days=1)], kind="temporary")
                initial = self.lookup(self.changes)
                self.assertTrue(initial["validation"]["applicable"])
                self.w.update(note, medication_changes=[_item("stop", previous=_ref(old), start="2027-01-01")])
                refs = self.w.write("prescription.preview", {"values": self.values, "regular_references": {}})
                for match in refs["regular_references"]["matches"]:
                    self.assertIsNone(match["source"])
                    self.assertIn(reason, match["reasons"])
                result = self.lookup(dict(self.changes, expected_revision=initial["revision"]))
                self.assertTrue(result["validation"]["stale"])
                self.assertFalse(result["validation"]["applicable"])
                a, b = self.lookup(self.changes)["lines"]
                self.assertEqual((a["before"]["planned_doses"], a["after"]["planned_doses"]), (None, None))
                self.assertEqual((b["before"]["planned_doses"], b["after"]["planned_doses"]), (56, 56))

    def test_corrected_issue_date_checks_stops_on_withheld_papers_before_and_after_saving(self):
        for sibling in (False, True):
            with self.subTest(sibling=sibling):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old = self.w.create("2026-12-18", [
                    _bid(k, n, days=14, start="2026-12-18", ended_on="2026-12-31")
                    for n, k in enumerate("AB", 1)])
                wrong = self.w.create("2026-12-18", [_bid(), _bid("B", 2)])
                if sibling:
                    self.w.create("2026-12-18", [_drug("D", days=3)])
                self.values = {"issued_on": "2027-01-01"}
                edit = dict(id=wrong["prescription_id"], expected_version=wrong["version"])
                initial = self.lookup(self.changes, **edit)
                self.assertTrue(initial["validation"]["applicable"])
                self.w.create("2026-12-30", [_drug("C", days=1)], kind="temporary",
                              changes=[_item("stop", previous=_ref(old), start="2027-01-01")])
                recheck = self.lookup(dict(self.changes, expected_revision=initial["revision"]), **edit)
                self.assertTrue(recheck["validation"]["stale"])
                for saved in (False, True):
                    if saved:
                        updated = self.w.update(wrong, **self.values)
                        edit["expected_version"] = updated["version"]
                        self.values = {}
                    preview = self.w.write("prescription.preview", dict(edit, values=self.values, regular_references={}))
                    for match in preview["regular_references"]["matches"]:
                        self.assertIsNone(match["source"])
                        self.assertIn("multiple_papers", match["reasons"])
                    result = self.lookup(self.changes, **edit)
                    self.assertFalse(result["validation"]["applicable"])
                    a, b = result["lines"]
                    self.assertEqual((a["before"]["planned_doses"], a["after"]["planned_doses"]), (None, None))
                    self.assertEqual((b["before"]["planned_doses"], b["after"]["planned_doses"]), (56, 56))

    def test_reentering_an_omitted_drug_checks_the_previous_stop_without_authorizing_a_copy(self):
        for relation in ("hold", "stop"):
            with self.subTest(relation=relation):
                self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
                old = self.w.create("2026-12-18", [
                    _bid(key, i, days=14, start="2026-12-18", ended_on="2026-12-31")
                    for i, key in enumerate("AB", 1)])
                self.w.create("2026-12-30", [_drug("C", days=1)], kind="temporary",
                              changes=[_item(relation, previous=_ref(old), start="2026-12-30")])
                source, = self.w.read(part="previous-regular", issued_on="2027-01-01")["items"]
                self.assertEqual(source["positions"], [2])
                body = _copy(self.w, source, "2027-01-01", [_bid("B"), _bid("A", 2)], positions=[2, None])
                self.values = body.pop("values")
                self.values["regular_copy"]["issued_on"] = "2027-01-01"
                preview = self.w.write("prescription.preview", dict(body, values=self.values, regular_references={}))
                self.assertEqual(preview["regular_references"]["matches"][1],
                                 dict(position=2, source=None, reasons=["unlinked_copy_row"]))
                result = self.lookup(_request(dict(position=2, days=14)), **body)
                other, omitted = result["lines"]
                self.assertEqual(other["after"]["planned_doses"], 56)
                for side in ("before", "after"):
                    self.assertIsNone(omitted[side]["planned_doses"])
                self.assertFalse(result["validation"]["applicable"])

                saved = self.w.write("prescription.create", self.w.request(self.values, **body))["record"]
                self.w.update(old, note="合成追記")
                self.values = {"note": "合成確認"}
                correction = dict(id=saved["prescription_id"], expected_version=saved["version"])
                checked = self.lookup(_request(dict(position=2, days=14)), **correction)
                self.assertEqual([r["after"]["planned_doses"] for r in checked["lines"]], [56, None])
                self.assertFalse(checked["validation"]["applicable"])

    def test_alternate_day_comment_needs_consistent_rules_for_the_full_course(self):
        self.values["lines"] = [_bid(comment="隔日")]
        rule = dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                    targets=[dict(scope="line", number=1)], starts_on="2027-01-01",
                    ends_on="2027-01-28", value=dict(pattern="every_other_day"))
        short = dict(rule, ends_on="2027-01-07")
        cases = (([short], None), ([rule], 28),
                 ([dict(rule, timings=["morning"]), dict(short, timings=["evening"])], None),
                 ([short, dict(rule, starts_on="2027-01-08")], None),
                 ([dict(rule, ends_on="2027-01-08"), dict(rule, starts_on="2027-01-09")], 28))
        for rules, count in cases:
            with self.subTest(rules=rules):
                self.values["instructions"] = rules
                result = self.lookup(self.changes)
                row, = result["lines"]
                self.assertEqual(row["before"]["planned_doses"], count)
                if count is None:
                    self.assertFalse(result["validation"]["applicable"])

    def test_later_stop_uses_the_last_dose_of_an_alternate_day_course(self):
        self.values["lines"] = [_bid(days=14)]
        rule = dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                    targets=[dict(scope="line", number=1)], ends_on="2027-01-28", value=dict(pattern="every_other_day"))
        self.values["instructions"] = [rule]
        saved = self.w.create("2027-01-01", self.values["lines"], instructions=[rule])
        self.values.pop("patient_id")
        edit = dict(id=saved["prescription_id"], expected_version=saved["version"])
        previous = dict(prescription_id=edit["id"], version=edit["expected_version"], position=1)
        for day, count in (("2027-01-28", 28), ("2027-01-20", None)):
            with self.subTest(day=day):
                stop = self.w.create("2027-01-03", [_drug("C", days=1)], kind="temporary",
                                     changes=[_item("stop", previous=previous, start=day)])
                result = self.lookup(self.changes, **edit)
                row, = result["lines"]
                self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (count, count))
                self.assertEqual(result["validation"]["applicable"], count is not None)
                self.w.write("prescription.void", dict(id=stop["prescription_id"], kind="wrong_patient",
                                                       expected_version=stop["version"]))

    def test_a_successor_of_the_previous_line_holds_only_the_overlapping_plan(self):
        prior = self.previous()
        for relation in ("none", "total", "resume"):
            with self.subTest(relation=relation):
                other = self.w.create("2027-01-08", [_bid(start="2027-01-10")], kind="temporary",
                                      changes=[_item(relation, previous=prior, role="continue", start="2027-01-10")])
                row, = self.lookup(_request(dict(position=1, days=9)))["lines"]
                self.assertIsNone(row["before"]["planned_doses"])
                self.assertEqual(row["after"]["planned_doses"], 18)
                self.w.write("prescription.void", dict(id=other["prescription_id"], kind="wrong_patient",
                                                       expected_version=other["version"]))

    def test_prior_total_still_applies_but_a_total_on_this_draft_counts_its_own_line(self):
        prior = self.previous()
        self.values["medication_changes"] = [_item("total", previous=prior, role="continue", start="2027-01-01")]
        self.assertEqual(self.lookup(self.changes)["lines"][0]["before"]["planned_doses"], 56)
        del self.values["medication_changes"]
        self.w.create("2026-12-26", [_bid(start="2026-12-28")], kind="temporary",
                      changes=[_item("total", previous=prior, start="2026-12-28")])
        result = self.lookup(self.changes)
        self.assertIsNone(result["lines"][0]["before"]["planned_doses"])
        self.assertFalse(result["validation"]["applicable"])

    def test_this_prescriptions_replacement_counts_the_new_line_and_not_the_old_one(self):
        prior = self.previous()
        for relation in ("switch", "replace"):
            with self.subTest(relation=relation):
                bounds = {"ends_on": "2027-01-28"} if relation == "replace" else {}
                self.values["medication_changes"] = [
                    _item(relation, role="continue", previous=prior, start="2027-01-01", **bounds)]
                row, = self.lookup(self.changes)["lines"]
                self.assertEqual(row["before"]["planned_doses"], 56)

    def test_previous_adjusted_total_with_an_explicit_end_has_no_effect_on_the_next_course(self):
        prior = self.previous()
        self.w.create("2026-12-30", [_bid(start="2027-01-01", days=14, ended_on="2027-01-14")],
                      changes=[_item("total", previous=prior, role="continue", start="2027-01-01")])
        for issued in ("2027-01-14", "2027-01-15"):
            with self.subTest(issued=issued):
                self.values = self.w.values(issued, [_bid(start="2027-01-15")])
                result = self.lookup(self.changes)
                row, = result["lines"]
                self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (56, 28))
                self.assertTrue(result["validation"]["applicable"])

    def test_ended_temporary_total_without_explicit_continuation_cannot_be_counted(self):
        prior = self.previous()
        self.w.create("2026-12-26", [_bid(start="2026-12-28", days=4, ended_on="2026-12-31")], kind="temporary",
                      changes=[_item("total", previous=prior, start="2026-12-28", ends_on="2026-12-31")])
        self.values["lines"].append(_bid("B", 2))
        result = self.lookup(_request(dict(position=2, days=14)))
        a, b = result["lines"]
        self.assertIsNone(a["before"]["planned_doses"])
        self.assertIsNone(a["after"]["planned_doses"])
        self.assertEqual((b["before"]["planned_doses"], b["after"]["planned_doses"]), (56, 28))
        self.assertTrue(result["validation"]["applicable"])

    def test_another_total_for_the_previous_line_invalidates_its_schedule(self):
        prior = self.previous()
        before = self.lookup(self.changes)
        self.assertEqual(before["lines"][0]["before"]["planned_doses"], 56)
        self.w.create("2027-01-08", [_bid(start="2027-01-10")], kind="temporary",
                      changes=[_item("total", previous=prior, start="2027-01-10")])
        result = self.lookup(dict(self.changes, expected_revision=before["revision"], expected_recheck=before["recheck"]))
        self.assertIsNone(result["lines"][0]["before"]["planned_doses"])
        self.assertIsNone(result["lines"][0]["after"]["planned_doses"])
        self.assertFalse(result["validation"]["applicable"])
        self.assertTrue(result["validation"]["stale"])

    def test_previous_stop_reaches_the_last_week_of_an_alternate_day_course(self):
        prior = self.previous()
        self.values["lines"] = [_bid(days=14)]
        self.values["instructions"] = [dict(kind="schedule", origin=dict(kind="manual"), status="confirmed",
                                            targets=[dict(scope="line", number=1)], ends_on="2027-01-28",
                                            value=dict(pattern="every_other_day"))]
        before = self.lookup(self.changes)
        self.assertEqual(before["lines"][0]["before"]["planned_doses"], 28)
        self.w.create("2027-01-16", [_drug("C", days=1)], kind="temporary",
                      changes=[_item("stop", previous=prior, start="2027-01-20")])
        changed = self.lookup(dict(self.changes, expected_revision=before["revision"], expected_recheck=before["recheck"]))
        self.assertIsNone(changed["lines"][0]["after"]["planned_doses"])
        self.assertTrue(changed["validation"]["stale"])

    def test_edited_last_morning_skips_evening_even_if_a_stop_starts_then(self):
        event = _item(role="new", start="2027-01-01", ends_on="2027-01-28", last_timing="morning")
        saved = self.w.create("2027-01-01", self.values["lines"], changes=[event])
        self.values.pop("patient_id")
        self.values["medication_changes"] = [event]
        previous = dict(prescription_id=saved["prescription_id"], version=saved["version"], position=1)
        self.w.create("2027-01-03", [_drug("C", days=1)], kind="temporary",
                      changes=[_item("stop", previous=previous, start="2027-01-28", first_timing="evening")])
        result = self.lookup(_request(dict(position=1, days=28)), id=saved["prescription_id"], expected_version=saved["version"])
        self.assertEqual(result["lines"][0]["after"]["planned_doses"], 55)
        self.assertTrue(result["validation"]["applicable"])

    def test_resumed_course_does_not_inherit_the_resolved_hold(self):
        prior = self.previous()
        self.w.create("2026-12-29", [_drug("C", days=1)], kind="temporary",
                      changes=[_item("hold", previous=prior, start="2026-12-30")])
        self.values["medication_changes"] = [_item("resume", role="continue", previous=prior, start="2027-01-01")]
        result = self.lookup(self.changes)
        row, = result["lines"]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (56, 28))
        self.assertTrue(result["validation"]["applicable"])

    def test_continuation_of_the_switch_destination_is_not_the_stopped_drug(self):
        self.w.create("2026-12-18", [_bid("B", days=14, start="2026-12-18"), _bid("A", 2, days=14, start="2026-12-18")],
                      changes=[_item("switch", role="new", position=2, previous={"position": 1}, start="2026-12-18")])
        result = self.lookup(self.changes)
        row, = result["lines"]
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (56, 28))
        self.assertTrue(result["validation"]["applicable"])

    def test_later_stop_targeting_the_edited_prescription_invalidates_the_preview(self):
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        edit = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        previous = dict(prescription_id=edit["id"], version=edit["expected_version"], position=1)
        shown = self.lookup(self.changes, **edit)
        self.assertTrue(shown["validation"]["applicable"])
        self.w.create("2027-01-03", [_drug("C", days=1)], kind="temporary",
                      changes=[_item("stop", previous=previous, start="2027-01-15")])
        result = self.lookup(dict(self.changes, expected_revision=shown["revision"],
                                  expected_recheck=shown["recheck"]), **edit)
        row, = result["lines"]
        self.assertTrue(result["validation"]["stale"])
        self.assertFalse(result["validation"]["applicable"])
        self.assertIsNone(row["before"]["planned_doses"])
        self.assertEqual(row["after"]["planned_doses"], 28)
        self.assertEqual((row["diff"]["added_doses"], row["diff"]["removed_doses"]), ([], []))
        self.assertEqual(row["diff"]["comparison_status"], "unresolved")

    def test_later_stop_follows_the_target_after_reordering_and_is_removed_on_void(self):
        self.values["lines"] = [_bid(), _bid("B", 2)]
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        edit = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        previous = dict(prescription_id=edit["id"], version=edit["expected_version"], position=1)
        stop = self.w.create("2027-01-03", [_drug("C", days=1)], kind="temporary",
                             changes=[_item("stop", previous=previous, start="2027-01-04")])
        self.values["lines"] = [_bid("B"), _bid("A", 2)]
        result = self.lookup(self.changes, **edit)
        b, a = result["lines"]
        self.assertEqual((b["before"]["planned_doses"], b["after"]["planned_doses"]), (56, 28))
        self.assertTrue(result["validation"]["applicable"])
        self.assertIsNone(a["before"]["planned_doses"])
        self.w.write("prescription.void", {"id": stop["prescription_id"], "kind": "wrong_patient",
                                           "expected_version": stop["version"]})
        resumed = self.lookup(_request(dict(position=2, days=14)), **edit)
        self.assertTrue(resumed["validation"]["applicable"])
        self.assertEqual(resumed["lines"][1]["after"]["planned_doses"], 28)

    def test_overlap_with_a_previous_hold_is_not_proof_of_a_daily_course(self):
        prior = self.previous()
        self.w.create("2026-12-31", [_drug("C", days=1)], kind="temporary",
                      changes=[_item("hold", previous=prior, start="2027-01-04", ends_on="2027-01-08")])
        result = self.lookup(self.changes)
        row, = result["lines"]
        self.assertIsNone(row["before"]["planned_doses"])
        self.assertIsNone(row["after"]["planned_doses"])
        self.assertFalse(result["validation"]["applicable"])

    def test_changed_date_cannot_relocate_confirmed_first_or_last_timing(self):
        event = _item(role="new", start="2027-01-01", first_timing="evening",
                      ends_on="2027-01-28", last_timing="morning")
        self.values["medication_changes"] = [event]
        for edit in (dict(days=14), dict(started_on="2027-01-02")):
            with self.subTest(edit=edit):
                result = self.lookup(_request(dict(position=1, **edit), kind="line"))
                self.assertFalse(result["validation"]["applicable"])
                line, = result["lines"]
                self.assertEqual(line["before"]["planned_doses"], 54)
                self.assertIsNone(line["after"]["planned_doses"])

    def test_select_fourteen_day_rp_only_and_do_not_fill_empty_starts(self):
        self.values["lines"] = [_bid("A", 1, 7), _bid("B", 2, 14), _bid("C", 3, 28)]
        request = _request(dict(position=2, days=21))
        result = self.lookup(request)
        self.assertEqual([r["decision"] for r in result["lines"]], ["outside_scope", "eligible", "outside_scope"])
        self.assertEqual([r["after"]["planned_doses"] for r in result["lines"]], [14, 42, 56])
        self.values["lines"][1].pop("started_on")
        held = self.lookup(request)
        row = held["lines"][1]
        self.assertEqual(row["diff"]["comparison_status"], "unresolved")
        self.assertIsNone(row["after"]["starts_on"])
        self.assertFalse(held["validation"]["applicable"])

    def test_supply_is_not_a_shorter_schedule(self):
        line, = self.lookup(_request(dict(position=1, on_hand_days=7, dispensing_plan_days=21),
                                     mode="on_hand_days"))["lines"]
        self.assertEqual((line["before"]["planned_doses"], line["after"]["planned_doses"]), (56, 56))
        self.assertEqual(line["diff"]["comparison_status"], "same")
        request = _request(dict(position=1, effective_days=21), mode="effective_days")
        result = self.lookup(request)
        self.assertFalse(result["validation"]["applicable"])
        self.assertEqual(result["lines"][0]["after"]["planned_doses"], 56)
        self.assertEqual(result["lines"][0]["decision"], "hold")

    def test_unresolved_reduction_holds_even_an_exact_use_in_the_shortened_edition(self):
        saved = self.w.create("2027-01-01", self.values["lines"])
        pid = saved["prescription_id"]
        inquiry = self.inquiry("save", values={"patient_id": self.w.pid, "prescription_id": pid, "category": "residual",
                               "target_drug": "合成薬A", "kind": "inquiry", "content": "合成の照会", "rationale": "合成の理由",
                               "to_whom": "合成医", "channel": "phone"})
        sent = self.inquiry("send", inquiry, sent_at="2027-01-01T08:00")
        self.inquiry("answer", sent, answered_at="2027-01-01T09:00", answer="合成回答", answer_source="合成医")
        self.values = {"lines": [_bid(days=7)], "prep_groups": [], "mixes": []}
        after = self.w.update(saved, **self.values)
        medicine = self.values["lines"][0]
        stock = dict(patient_id=self.w.pid, drug_name=medicine["drug_name"], quantity=42, unit="錠", reuse=True,
                     code_system=medicine["code_system"], drug_code=medicine["drug_code"])
        item = self.w.write("residual.save", {"values": stock})["record"]
        use = dict(item_key=item["item_key"], prescription=pid, expected_version=1, prescription_version=after["version"])
        # 短くした期間の必要量を超える使用は記録できない。ちょうど7日分でも、未解決の減数は保留する。
        with self.assertRaises(InvalidFields):
            self.w.write("residual.use", dict(use, days=21))
        used = self.w.write("residual.use", dict(use, days=7))["record"]
        request = _request(dict(position=1, on_hand_days=7, dispensing_plan_days=7, use_id=used["uses"][0]["use_id"],
                                current_item_version=used["version"]), kind="line", mode="on_hand_days")
        result = self.lookup(request, id=pid, expected_version=after["version"])
        self.assertEqual(result["validation"]["unverified_supply_positions"], [1])
        self.assertFalse(result["validation"]["applicable"])
        self.assertIn("unverified_supply", result["lines"][0]["reasons"])

    def test_shortening_at_the_same_ordinal_does_not_reactivate_an_old_use(self):
        saved = self.w.create("2027-01-01", self.values["lines"])
        pid, medicine = saved["prescription_id"], self.values["lines"][0]
        item = self.w.write("residual.save", {"values": dict(patient_id=self.w.pid, drug_name=medicine["drug_name"],
                            quantity=14, unit="錠", reuse=True, code_system=medicine["code_system"],
                            drug_code=medicine["drug_code"])})["record"]
        used = self.w.write("residual.use", dict(item_key=item["item_key"], prescription=pid, expected_version=1,
                                                 days=7, prescription_version=saved["version"]))["record"]
        self.values = {"lines": [_bid(days=21)], "prep_groups": [], "mixes": []}
        after = self.w.update(saved, **self.values)
        request = _request(dict(position=1, on_hand_days=7, dispensing_plan_days=14, use_id=used["uses"][0]["use_id"],
                                current_item_version=used["version"]), kind="line", mode="on_hand_days")
        result = self.lookup(request, id=pid, expected_version=after["version"])
        self.assertEqual(result["validation"]["unverified_supply_positions"], [1])
        self.assertFalse(result["validation"]["applicable"])

    def test_saved_stock_days_require_the_active_use_of_the_same_drug_and_edition(self):
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        original = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        request = _request(dict(position=1, on_hand_days=7, dispensing_plan_days=21), kind="line", mode="on_hand_days")
        absent = self.lookup(request, **original)
        self.assertEqual(absent["validation"]["unverified_supply_positions"], [1])
        self.assertFalse(absent["validation"]["applicable"])
        medicine = self.values["lines"][0]
        stock = dict(patient_id=self.w.pid, drug_name=medicine["drug_name"], quantity=14, unit="錠", reuse=True,
                     code_system=medicine["code_system"], drug_code=medicine["drug_code"])
        item = self.w.write("residual.save", {"values": stock})["record"]
        key = dict(item_key=item["item_key"], prescription=original["id"])
        used = self.w.write("residual.use", dict(key, expected_version=item["version"], days=7,
                                                 prescription_version=saved["version"]))["record"]
        missing = self.lookup(request, **original)
        self.assertEqual(missing["validation"]["unverified_supply_positions"], [1])
        self.assertEqual((missing["status"], missing["continued_targets"]), ("hold", []))
        self.assertTrue(missing["requires_review"])
        self.assertEqual(missing["summary"]["held_line_count"], 1)
        self.assertIn("unverified_supply", missing["lines"][0]["reasons"])
        change = request["changes"][0]
        change.update(use_id=used["uses"][0]["use_id"], current_item_version=used["version"])
        for field in ("use_id", "current_item_version"):
            partial = deepcopy(request)
            partial["changes"][0].pop(field)
            self.assertEqual(self.lookup(partial, **original)["validation"]["unverified_supply_positions"], [1])
            for invalid in (0, True, "1"):
                partial["changes"][0][field] = invalid
                with self.assertRaises(InvalidFields):
                    self.lookup(partial, **original)
        shown = self.lookup(request, **original)
        self.assertEqual(shown["validation"]["unverified_supply_positions"], [])
        self.assertEqual(shown["lines"][0]["after"]["planned_doses"], 56)
        self.assertTrue(shown["validation"]["applicable"])
        clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        with self.assertRaises(ValueError):
            self.lookup(request, actor=clerk, **original)
        self.values["lines"] = [_bid("B")]
        self.assertFalse(self.lookup(request, **original)["validation"]["applicable"])
        self.values["lines"] = [_bid()]
        cancelled = self.w.write("residual.cancel-use", dict(key, expected_version=used["version"], reason="合成訂正"))["record"]
        current = self.lookup(dict(request, expected_revision=shown["revision"]), **original)
        self.assertTrue(current["validation"]["stale"])
        self.assertEqual(current["validation"]["unverified_supply_positions"], [1])
        self.assertFalse(current["validation"]["applicable"])

        reused = self.w.write("residual.use", dict(key, expected_version=cancelled["version"], days=7,
                                                   prescription_version=saved["version"]))["record"]
        active, = [u for u in reused["uses"] if not u["cancelled_at"]]
        self.assertNotEqual(active["use_id"], change["use_id"])
        self.assertEqual((used["version"], reused["version"]), (2, 4))
        for ids in ({}, {"use_id": active["use_id"]}, {"current_item_version": reused["version"]}):
            wrong = _request(dict(change, **ids), kind="line", mode="on_hand_days")
            held = self.lookup(wrong, **original)
            self.assertEqual(held["validation"]["unverified_supply_positions"], [1])
            self.assertFalse(held["validation"]["applicable"])
        change.update(use_id=active["use_id"], current_item_version=reused["version"])
        self.assertTrue(self.lookup(request, **original)["validation"]["applicable"])

    def test_use_identity_is_unique_and_bound_to_the_selected_line(self):
        self.values["lines"] = [_bid(), _bid("B", 2)]
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        pid = saved["prescription_id"]
        original = dict(id=pid, expected_version=saved["version"])
        result = reconciliation.read(self.db, self.w.pid, pid, actor=self.w.actor, allowed=None,
                                     expected_version=saved["version"])
        first, other = result["lines"]
        first.update(active_days=7, use_id=31)
        use = dict(use_id=31, current_item_version=2, suggested_days=7, line_key=first["line_key"], line_no=1,
                   state="active", current_version=saved["version"], prescription_id=pid)
        change = dict(position=1, on_hand_days=7, dispensing_plan_days=21, use_id=31, current_item_version=2)
        request = _request(change, mode="on_hand_days")
        with patch.object(reconciliation, "read", return_value=result):
            result["uses"] = [use]
            self.assertTrue(self.lookup(request, **original)["validation"]["applicable"])
            for uses in ([use, use], [dict(use, line_key=other["line_key"], line_no=2)],
                         [dict(use, current_version=saved["version"] + 1)], [dict(use, suggested_days=6)],
                         [dict(use, prescription_id=pid + 1)], [dict(use, state="recheck")]):
                result["uses"] = uses
                self.assertEqual(self.lookup(request, **original)["validation"]["unverified_supply_positions"], [1])
            result["uses"] = [use]
            with patch.dict(result["basis"], patient_id=self.w.pid + 1):
                self.assertEqual(self.lookup(request, **original)["validation"]["unverified_supply_positions"], [1])
            first.update(use_id=32)
            result["uses"] = [dict(use, state="cancelled"), dict(use, use_id=32, current_item_version=4)]
            held = self.lookup(request, **original)
            self.assertEqual(held["validation"]["unverified_supply_positions"], [1])
            self.assertEqual([row["decision"] for row in held["lines"]], ["hold", "outside_scope"])
            self.assertFalse(held["validation"]["applicable"])
            change.update(use_id=32, current_item_version=4)
            self.assertTrue(self.lookup(request, **original)["validation"]["applicable"])

    def test_protected_edits_and_incomplete_rp_are_not_applied(self):
        self.values["lines"] = [_bid("A"), _bid("B")]
        partial = self.lookup(self.changes)
        self.assertFalse(partial["validation"]["applicable"])
        self.assertEqual(partial["lines"][0]["decision"], "hold")
        both = _request(dict(position=1, days=14), dict(position=2, days=14))
        self.assertTrue(self.lookup(both)["validation"]["applicable"])
        protected = self.lookup(dict(both, protected_positions=[2]))
        self.assertFalse(protected["validation"]["applicable"])
        self.assertIn("manual_input_conflict", protected["lines"][1]["reasons"])
        manual = _request(dict(position=1, days=14), dict(position=2, days=14), kind="line")
        self.assertTrue(self.lookup(dict(manual, protected_positions=[2]))["validation"]["applicable"])
        mixed = _request(dict(position=1, days=14), dict(position=2, days=21))
        self.assertFalse(self.lookup(mixed)["validation"]["applicable"])

    def test_explicit_end_kept_and_manual_first_day_cannot_add_doses_by_default(self):
        self.values["lines"] = [_bid(ended_on="2027-01-28")]
        result = self.lookup(_request(dict(position=1, started_on="2026-12-31"), kind="started_on"))
        row = result["lines"][0]
        self.assertEqual(row["after"]["ends_on"], "2027-01-28")
        self.assertIn("earlier_start_adds_dose", row["reasons"])
        self.assertFalse(result["validation"]["applicable"])
        self.assertFalse(self.lookup(_request(dict(position=1, days=30)))["validation"]["applicable"])

    def test_previous_end_must_be_confirmed_and_new_stop_is_not_missed(self):
        prev = self.w.create("2026-12-18", [_bid(days=14, start="2026-12-18")])
        self.values["lines"] = [_bid(days=7)]
        initial = self.lookup(self.changes)
        self.assertIsNone(initial["lines"][0]["diff"]["previous_end_diff_days"])
        prior = prescriptions.confirm_periods(self.db, prev["prescription_id"], expected_version=prev["version"],
                                               registry=kit.REGISTRY, actor=self.w.actor)
        result = self.lookup(self.changes)
        self.assertEqual(result["lines"][0]["diff"]["previous_end_diff_days"], 1)
        self.assertTrue(result["validation"]["applicable"])
        previous = dict(prescription_id=prior["prescription_id"], version=prior["version"], position=1)
        self.w.create("2026-12-31", [_drug("C", 1, days=1)], kind="temporary",
                      changes=[_item("stop", previous=previous, start="2027-01-10")])
        held = self.lookup(dict(self.changes, expected_revision=result["revision"]))
        self.assertIn("schedule_intersection_new", held["lines"][0]["reasons"])
        self.assertTrue(held["validation"]["stale"])
        self.assertFalse(held["validation"]["applicable"])

    def test_sixty_lines_keep_the_unselected_and_report_same_count_changes(self):
        self.values["lines"] = [
            dict(_bid(rp=n, days=2), drug_name=f"合成薬{n}", drug_code=f"69000{n:04d}") for n in range(1, 61)]
        request = _request(dict(position=60, timings=["morning", "noon"]), kind="line")
        # 朝夕の正式用法を残したまま時点だけ変えると、回数は同じでも比較を確定できない。
        conflict = self.lookup(request)
        self.assertEqual(conflict["lines"][-1]["diff"]["comparison_status"], "unresolved")
        self.assertFalse(conflict["validation"]["applicable"])
        self.values["lines"][-1] = _drug("A", 60, amount="2", slots=("morning", "evening"), days=2,
                                         usage="1日2回", started_on="2027-01-01")
        result = self.lookup(request)
        self.assertEqual(len(result["lines"]), 60)
        self.assertEqual(result["summary"]["target_line_count"], 1)
        self.assertTrue(all(row["decision"] == "outside_scope" for row in result["lines"][:-1]))
        row = result["lines"][-1]
        self.assertEqual(row["diff"]["comparison_status"], "changed")
        self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (4, 4))
        self.assertEqual(row["diff"]["removed_doses"][0], {"date": "2027-01-01", "timing": "evening"})
        self.assertEqual(row["diff"]["added_doses"][0], {"date": "2027-01-01", "timing": "noon"})

    def test_scope_and_writes(self):
        with self.assertRaises(ValueError):
            self.lookup(self.changes, allowed=set())
        for op in ("prescription.create", "prescription.update"):
            with self.assertRaises(InvalidFields) as error:
                self.w.write(op, dict(values=self.values, schedule_preview=self.changes))
            self.assertEqual(error.exception.fields, ["schedule_preview"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0], 0)

    def test_bad_scope_and_claimed_confirmation_are_refused(self):
        for change in (dict(position=True, days=15), dict(position=2, days=15), dict(position=1, days=False),
                       dict(position=1, days=0), dict(position=1, days=1000), dict(position=1, patient_id=1),
                       dict(position=1, started_on="2027-02-29"), dict(position=1, timings=["morning", "morning"]),
                       dict(position=1, effective_days=21, effective_days_confirmed=True)):
            with self.subTest(change=change), self.assertRaises(InvalidFields):
                self.lookup(_request(change, kind="line"))
        for invalid in (None, {}, dict(self.changes, expected_revision=True),
                        dict(self.changes, protected_positions=[0]), dict(self.changes, protected_positions=["1"]),
                        dict(self.changes, protected_positions=[1, 1]),
                        dict(self.changes, changes=[dict(position=1, days=12)] * 2),
                        dict(self.changes, operation=dict(self.changes["operation"], value=15))):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidFields):
                self.lookup(invalid)

    def inquiry(self, step, record=None, **values):
        if record is not None:
            values.update(id=record["inquiry_id"], expected_version=record["version"])
        with transaction(self.db):
            return inquiries.write_tx(self.db, "inquiry." + step, values, actor=self.w.actor, registry=kit.REGISTRY)

    def previous(self):
        rx = self.w.create("2026-12-18", [_bid(days=14, start="2026-12-18")])
        prior = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                              registry=kit.REGISTRY, actor=self.w.actor)
        return dict(prescription_id=prior["prescription_id"], version=prior["version"], position=1)

    def reflect_line(self, saved, other, line):
        draft = self.inquiry("save", values={"patient_id": self.w.pid, "prescription_id": saved["prescription_id"],
                             "category": "residual", "target_drug": line["drug_name"], "kind": "inquiry",
                             "content": "合成の照会", "rationale": "合成の理由", "to_whom": "合成医", "channel": "phone"})
        sent = self.inquiry("send", draft, sent_at="2027-01-01T08:00")
        answered = self.inquiry("answer", sent, answered_at="2027-01-01T09:00", answer="合成回答", answer_source="合成医")
        self.inquiry("resolve", answered, status="reflected", reflected_prescription_id=other["prescription_id"])

    def reflected(self, lines):
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        other = self.w.create("2027-01-01", lines, institution="合成医療機関")
        for line in lines:
            self.reflect_line(saved, other, line)
        return {"id": saved["prescription_id"], "expected_version": saved["version"]}

    def check_inquiry_change(self, *, cancel):
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        original = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        line = _bid(days=21)
        other = self.w.create("2027-01-01", [line], institution="合成医療機関")
        self.reflect_line(saved, other, line)
        request = _request(dict(position=1, effective_days=21), mode="effective_days")
        shown = self.lookup(request, **original)
        self.assertTrue(shown["validation"]["applicable"])
        if cancel:
            prescriptions.void(self.db, other["prescription_id"], "entry_error", "合成取消",
                               expected_version=other["version"], actor=self.w.actor)
        else:
            self.reflect_line(saved, other, line)
        result = self.lookup(dict(request, expected_revision=shown["revision"], expected_recheck=shown["recheck"]),
                             **original)
        self.assertTrue(result["validation"]["stale"])
        self.assertFalse(result["validation"]["applicable"])
        self.assertFalse(self.lookup(request, **original)["validation"]["applicable"])

    def test_recheck_voided_reflection(self):
        self.check_inquiry_change(cancel=True)

    def test_recheck_conflicting_responses(self):
        self.check_inquiry_change(cancel=False)

    def extension(self, event):
        prior = self.previous()
        original = self.reflected([_bid(days=35)])
        request = _request(dict(position=1, effective_days=35), mode="effective_days")
        self.assertTrue(self.lookup(request, **original)["validation"]["applicable"])
        if event == "hospital":
            homecare_absences.create(self.db, dict(patient_id=self.w.pid, kind=event, started_on="2027-02-01"),
                                     actor=self.w.actor)
        else:
            extra = {"ends_on": "2027-02-02"} if event == "hold" else {}
            self.w.create("2026-12-31", [_drug("C", 1, days=1)], kind="temporary",
                          changes=[_item(event, previous=prior, start="2027-02-01", **extra)])
        result = self.lookup(request, **original)
        row, = result["lines"]
        self.assertEqual(row["after"]["ends_on"], "2027-02-04")
        self.assertEqual(row["input"]["after"]["days_inputs"]["prescription_days"], 28)
        self.assertIn("schedule_intersection_new", row["reasons"])
        self.assertFalse(result["validation"]["applicable"])

    def test_extended_into_stop(self):
        self.extension("stop")

    def test_extended_into_hold(self):
        self.extension("hold")

    def test_extended_into_hospital(self):
        self.extension("hospital")

    def test_history_failure_holds_even_when_both_reads_fail(self):
        self.previous()
        self.values["lines"] = [_bid(days=14)]
        for source in ("pharmacy_care_transitions.read", "pharmacy_carryover._bindings"):
            with self.subTest(source=source), patch(source, side_effect=RuntimeError):
                result = self.lookup(_request(dict(position=1, days=28)))
                self.assertIn("history_unchecked", result["lines"][0]["reasons"])
                self.assertFalse(result["validation"]["applicable"])

    def test_failed_history_does_not_prevent_manual_registration(self):
        with patch("pharmacy_carryover._bindings", side_effect=RuntimeError):
            result = self.lookup(self.changes)
            self.assertFalse(result["validation"]["applicable"])
            saved = self.w.create("2027-01-01", [_bid(days=14)])
        self.assertEqual(saved["lines"][0]["days"], 14)

    def test_line_shortening_conflicts_with_fixed_end(self):
        self.values["lines"] = [_bid(ended_on="2027-01-28")]
        original = self.reflected([_bid(days=21)])
        for field, mode in (("days", "prescription_days"), ("effective_days", "effective_days")):
            with self.subTest(field=field):
                result = self.lookup(_request({"position": 1, field: 21}, kind="line", mode=mode), **original)
                row, = result["lines"]
                self.assertEqual(row["input"]["after"]["schedule_days"], 21)
                self.assertEqual(row["after"]["ends_on"], "2027-01-28")
                self.assertIn("manual_input_conflict", row["reasons"])
                self.assertFalse(result["validation"]["applicable"])

    def test_shared_rp_with_different_reflected_days(self):
        self.values["lines"] = [_bid(), _bid("B")]
        original = self.reflected([_bid(days=21), _bid("B", 2, 14)])
        request = _request(dict(position=1, effective_days=21), dict(position=2, effective_days=14), mode="effective_days")
        result = self.lookup(request, **original)
        self.assertEqual([r["input"]["after"]["schedule_days"] for r in result["lines"]], [21, 14])
        self.assertEqual([r["decision"] for r in result["lines"]], ["hold", "hold"])
        self.assertIn("shared_scope_changed", result["target_groups"][0]["reasons"])
        self.assertFalse(result["validation"]["applicable"])

    def test_only_reflected_same_line_can_change_effective_days(self):
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        original = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        request = _request(dict(position=1, effective_days=21), mode="effective_days")
        draft = self.inquiry("save", values={"patient_id": self.w.pid, "prescription_id": original["id"],
                             "category": "residual", "target_drug": "合成薬A", "kind": "inquiry",
                             "content": "合成の照会", "rationale": "合成の理由", "to_whom": "合成医", "channel": "phone"})
        sent = self.inquiry("send", draft, sent_at="2027-01-01T08:00")
        first = self.lookup(self.changes, **original)
        answered = self.inquiry("answer", sent, answered_at="2027-01-01T09:00", answer="21日", answer_source="合成医")
        updated = self.lookup(dict(self.changes, expected_revision=first["revision"]), **original)
        self.assertTrue(updated["validation"]["stale"])
        self.assertFalse(updated["validation"]["applicable"])
        clerk = kit.staff(self.db, self.w.actor)["staff_id"]
        with self.assertRaises(ValueError):
            self.lookup(request, actor=clerk, **original)
        shown = self.lookup(request, **original)
        self.assertFalse(shown["validation"]["applicable"])
        reflected = self.w.create("2027-01-01", [_bid(days=21)], institution="合成医療機関")
        self.inquiry("resolve", answered, status="reflected", reflected_prescription_id=reflected["prescription_id"])
        result = self.lookup(request, **original)
        self.assertNotEqual(result["revision"], shown["revision"])
        self.assertEqual(result["lines"][0]["after"]["planned_doses"], 42)
        self.assertTrue(result["validation"]["applicable"])
        self.values["lines"] = [_bid("B")]
        self.assertFalse(self.lookup(request, **original)["validation"]["applicable"])
