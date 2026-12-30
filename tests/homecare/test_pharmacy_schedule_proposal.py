"""#1782 既存の処方プレビューに試算を含め、対象の版、日程の差、権限、非保存を確かめる。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_testkit as kit
import pharmacy_inquiries as inquiries
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _drug, _item, _world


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

    def test_saved_stock_days_require_the_active_use_of_the_same_drug_and_edition(self):
        saved = self.w.create("2027-01-01", self.values["lines"])
        self.values.pop("patient_id")
        original = {"id": saved["prescription_id"], "expected_version": saved["version"]}
        request = _request(dict(position=1, on_hand_days=7, dispensing_plan_days=21), kind="line", mode="on_hand_days")
        absent = self.lookup(request, **original)
        self.assertEqual(absent["validation"]["unverified_supply_positions"], [1])
        self.assertFalse(absent["validation"]["applicable"])
        stock = dict(patient_id=self.w.pid, drug_name="合成薬A", quantity=14, unit="錠", reuse=True)
        item = self.w.write("residual.save", {"values": stock})["record"]
        key = dict(item_key=item["item_key"], prescription=original["id"])
        used = self.w.write("residual.use", dict(key, expected_version=item["version"], days=7,
                                                 prescription_version=saved["version"]))["record"]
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
        self.w.write("residual.cancel-use", dict(key, expected_version=used["version"], reason="合成訂正"))
        current = self.lookup(dict(request, expected_revision=shown["revision"]), **original)
        self.assertTrue(current["validation"]["stale"])
        self.assertEqual(current["validation"]["unverified_supply_positions"], [1])
        self.assertFalse(current["validation"]["applicable"])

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
