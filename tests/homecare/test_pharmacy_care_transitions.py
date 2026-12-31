"""入退院・外泊・施設移動と旧包の照合。時系列 F01〜F06 と訂正例はすべて合成。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import uuid

import homecare_absences as absences
import homecare_meetings as meetings
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import mcs_util
import pharmacy_api as api
import pharmacy_copy
import pharmacy_home_observations as home
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products
from rx_testkit import historical, line
from rx_timeline_cases import replay


def _drug(n=1, *, start="2027-01-01", end="2027-01-14", **values):
    fields = {"drug_code": f"6900000{n:02}", "days": 14, "started_on": start, "ended_on": end,
              "timings": ["morning"]}
    return line(f"合成薬{n}", n, **(fields | values))


def _with(result, reason):
    return [item for item in result["items"] if reason in item["reasons"]]


def _started_positions(result):
    return sorted(r["reference"]["position"] for r in _with(result, "discharged")
                  if "current_starts" in r["reference"])


def _schedule(start, end, dates=None, *, timing="morning", position=1):
    rule = {"kind": "schedule", "status": "unknown", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": position}]}
    if timing:
        rule["timings"] = [timing]
    if start:
        rule["starts_on"] = f"2027-01-{start:02}"
    if end:
        rule["ends_on"] = f"2027-01-{end:02}"
    if dates:
        rule.update(status="confirmed", value={"pattern": "specific_dates", "dates": [f"2027-01-{d:02}" for d in dates]})
        if start:
            rule["value"]["start_basis"] = "specified_date"
    return rule


def _daily(start, end, **fields):
    return _schedule(start, end, **fields) | {"status": "confirmed", "value": {"pattern": "daily"}}


def _quantity(rule, amount, *, unit="錠", basis="product", meaning="single"):
    dose = {"amount": amount, "unit": unit, "basis": basis, "meaning": meaning}
    return {**rule, "value": {**rule["value"], "quantity": dose}}


class CareTransitions(TestCase):
    def setUp(self):
        self.enterContext(patch.object(mcs_util, "load_config", return_value={}))
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)

    def issue(self, *drugs, **fields):
        values = {"patient_id": self.patient, "institution": "合成診療所", "department": "合成内科",
                  "issued_on": "2027-01-01", "prescription_kind": "regular", "lines": list(drugs), **fields}
        preview = prescriptions.draft(self.db, values)
        rx = prescriptions.create(self.db, values, actor=self.actor, expected_digest=preview["digest"])
        return prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                              registry=kit.REGISTRY, actor=self.actor)

    def scenario(self, ident, **fields):
        case = replay(ident)
        previous = case["previous"]
        present = [row for key, row in case["lines"].items() if key not in previous.get("absent", ())]
        drugs = [line(row["name"], n, drug_code=f"6900000{n:02}", amount=row["daily"], days=row["days"],
                      timings=row["timings"], started_on=previous["started_on"], ended_on=previous["ended_on"])
                 for n, row in enumerate(present, 1)]
        rx = self.issue(*drugs, issued_on=previous["issued_on"], institution=previous["institution"],
                        department=previous["department"], **fields)
        return case, rx

    def read(self, rx, *, allowed=None, care_events=None, **fields):
        params = {"part": "care-transitions", "patient": self.patient, "prescription": rx["prescription_id"],
                  "version": rx["version"], "through": "2027-01-28", **fields}
        before = self.db.total_changes
        try:
            return kit.homecare_api.read(self.db, "pharmacy/discharge", params, registry=kit.REGISTRY,
                                         allowed=allowed, care_events=care_events)
        finally:
            self.assertEqual(self.db.total_changes, before)

    def save(self, previous=None, *, care_events=None, **values):
        body = {"values": {"patient_id": self.patient, **values}, "root": previous and previous["root_id"],
                "expected_version": previous["version"] if previous else 0}
        return api.write(self.db, "discharge.save", body, actor=self.actor, registry=kit.REGISTRY,
                         care_events=care_events)["record"]

    def header(self, previous=None, **values):
        return self.save(previous, hospital="合成病院（照合結果には出さない）", **values)

    def medicine(self, header, rx=None, position=1, previous=None, state="unchecked", **values):
        links = {} if rx is None else {"prescription_id": rx["prescription_id"], "prescription_version": rx["version"],
                                       "position": position}
        return self.save(previous, transition_id=header["root_id"], transition_version=header["version"],
                         drug="合成薬（原記録のみ）", state=state, **links, **values)

    def confirmed(self, header, rx, position=1, *, seen=None, previous=None):
        observed = ({"observation_id": seen["observation_id"], "observation_version": seen["version"]}
                    if seen else {"observed": "合成現物", "observed_source": "職員"})
        return self.medicine(header, rx, position, previous, state="confirmed", instruction="合成指示",
                             used="未使用", use_source="本人", evidence="合成資料", **observed)

    def absence(self, start, end=None, kind="hospital"):
        return absences.create(self.db, {"patient_id": self.patient, "kind": kind, "started_on": start,
                                        "ended_on": end, "note": "合成非公開メモ"}, actor=self.actor)

    def observe(self, rx, *, positions=(1,), previous=None, **fields):
        if previous:
            visit = previous["visit"]
        else:
            visit = kit.visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "staff_id": self.actor,
                                     "kind": "pharmacy.home_visit", "visit_date": "2027-01-04"}, actor=self.actor)
        catalog = api.read(self.db, "home-observations", {"patient": self.patient}, registry=kit.REGISTRY)["targets"]
        targets = [{k: t[k] for k in (*home._IDS, "digest")} for t in catalog
                   if t["prescription_id"] == rx["prescription_id"] and t["position"] in positions]
        self.assertEqual(len(targets), len(positions))
        values = {"patient_id": self.patient, "visit_id": visit["visit_id"], "visit_version": visit["version"]}
        body = {"values": values, "actor": self.actor, "expected_version": 0,
                "request_key": f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"}
        if previous:
            body.update(expected_version=previous["version"], supersedes=previous["observation_id"], reason="合成訂正")
        if fields.pop("cancelled", False):
            body.update(cancelled=True)
        else:
            values.update({"source": "direct", "place": "合成施設の旧包", "place_kind": "bag", "result": "set",
                           "timing": "morning", "precision": "day", "observed_at": "2027-01-04",
                           "starts_on": "2027-01-04", "ends_on": "2027-01-04", "targets": targets, **fields})
        saved = api.write(self.db, "home-observation.save", body, actor=self.actor, staff_id=self.actor,
                          registry=kit.REGISTRY)["record"]
        return dict(saved, visit=visit)

    def test_f01_open_admission_does_not_consume_brought_medicine(self):
        case, rx = self.scenario("F01")
        event, = case["events"]
        affected, = (list(case["lines"]).index(key) + 1 for key in event["lines"])
        untouched, = (list(case["lines"]).index(key) + 1 for key in case["expected"]["untouched"])
        header = self.header()
        brought = f"持参{event['detail']['brought']}錠"
        saved = self.medicine(header, rx, affected, before=brought)
        known, = self.read(rx)["items"]
        self.assertIn("use_unknown", known["reasons"])
        self.assertEqual((known["positions"], known["hold"]), ([affected], True))
        self.assertFalse(self.read(rx, position=untouched)["items"])

        # An open absence has no prescription or transition key of its own.
        stay = self.absence(event["effective"][:10])
        result = self.read(rx, position="1")
        self.assertEqual(result, self.read(rx, position=1, revision=result["revision"]))
        hospital, = _with(result, "open_end")
        self.assertEqual((hospital["ends_on"], hospital["reference"]["absence_id"]), (None, stay["absence_id"]))
        self.assertEqual(_with(result, "use_unknown")[0]["positions"], [1])
        self.assertTrue(all(item["hold"] and item["positions"] == [1] for item in result["items"]))
        uncertain, = self.read(rx, position=untouched)["items"]
        self.assertIn("hospital", uncertain["reasons"])
        self.assertEqual((uncertain["scope"], uncertain["hold"]), ("unknown", True))

        day = "2027-01-05"
        absences.end(self.db, stay["absence_id"], day, actor=self.actor, expected_version=stay["version"])
        actual = self.header(header, discharged_on=day)
        self.medicine(actual, rx, affected, previous=saved, before=brought)
        scoped = self.read(rx)
        self.assertEqual(_with(scoped, "hospital")[0]["positions"], [affected])
        self.assertTrue(_with(scoped, "use_unknown"))
        self.assertFalse(self.read(rx, position=untouched)["items"])
        self.assertFalse(self.db.execute("SELECT 1 FROM pharmacy_residual_uses").fetchone())
        self.assertEqual(prescriptions.prescription(self.db, rx["prescription_id"])["lines"], rx["lines"])

    def test_f02_cancel_revise_then_receive_actual(self):
        case, rx = self.scenario("F02")
        day = case["events"][0]["detail"]["planned"]
        header = self.header(planned_on=day)
        self.medicine(header, rx)
        plan = self.read(rx)
        pending, = _with(plan, "planned_only")
        self.assertEqual((pending["hold"], pending["positions"]), (True, [1]))
        self.assertFalse(_with(plan, "discharged"))
        moved = self.header(header, planned_on="2027-01-07")
        changed = self.read(rx)
        self.assertEqual(_with(changed, "plan_replaced")[0]["starts_on"], day)
        self.assertEqual(_with(changed, "evidence_changed")[0]["positions"], [1])
        self.header(moved, planned_on="2027-01-07", cancelled_on="2027-01-05")
        cancelled = self.read(rx)
        self.assertTrue(_with(cancelled, "plan_cancelled"))
        self.assertFalse(any(item["hold"] for item in cancelled["items"]))
        actual = self.header(discharged_on="2027-01-09")
        self.medicine(actual, rx)
        late = self.read(rx)
        self.assertEqual(_with(late, "discharged")[0]["starts_on"], "2027-01-09")
        self.assertFalse(_with(late, "planned_only"))
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=cancelled["revision"])

    def test_f03_changed_instruction_and_facility_pack_are_separate(self):
        case, rx = self.scenario("F03")
        event, = case["events"]
        lot, = case["stock"]
        header = self.header(discharged_on=event["effective"][:10])
        observed = self.observe(rx, source="facility")
        saved = self.medicine(header, rx, state="different", difference="合成用量変更",
                              before=str(event["detail"]["old_dose"]), instruction=str(event["detail"]["dose"]),
                              remaining=str(lot["amount"]), unit=lot["unit"], observation_id=observed["observation_id"],
                              observation_version=observed["version"])
        result = self.read(rx)
        changed, = _with(result, "instruction_difference")
        pack, = _with(result, "pack_set")
        self.assertEqual((changed["reference"]["root_id"], changed["destination"]), (saved["root_id"], "discharge"))
        self.assertIn("check_remaining", changed["reasons"])
        self.assertEqual((pack["destination"], pack["timing"]), ("home-observations", "morning"))
        self.assertIn("not_witnessed", pack["reasons"])
        self.assertTrue(all(i["hold"] and i["positions"] == [1] for i in result["items"]))
        self.assertNotIn("合成", json.dumps(result, ensure_ascii=False))
        self.observe(rx, previous=observed, cancelled=True)
        revised = self.read(rx)
        self.assertFalse(_with(revised, "pack_set"))
        self.assertTrue(_with(revised, "evidence_changed"))
        self.assertNotEqual(revised["revision"], result["revision"])

    def test_f04_uncertain_preoperative_schedule_never_implies_restart(self):
        day = replay("F04")["events"][0]["effective"][:10]
        instruction = {"kind": "schedule", "status": "unknown", "origin": {"kind": "manual"},
                       "targets": [{"scope": "line", "number": 1}], "starts_on": day, "timings": ["morning"]}
        _, rx = self.scenario("F04", instructions=[instruction])
        check, = self.read(rx)["items"]
        self.assertEqual((check["positions"], check["hold"], check["destination"]), ([1], True, "prescriptions"))
        self.assertEqual((check["starts_on"], check["ends_on"], check["timing"]), (day, None, "morning"))
        self.assertEqual(check["reasons"], ["schedule_unconfirmed"])
        self.assertFalse(self.read(rx, through="2026-12-31")["items"])
        self.assertNotIn("restart_on", check)
        self.assertFalse(self.read(rx, position=2)["items"])

    def test_f05_leave_transfer_and_no_visits_cannot_prove_an_interruption(self):
        case, rx = self.scenario("F05")
        transfer, leave = case["events"]
        self.assertEqual(self.read(rx)["items"], [])
        facility = kit.facilities.create_facility(self.db, {"name": transfer["detail"]["destination"]}, actor=self.actor)
        kit.facilities.start_residency(self.db, {"patient_id": self.patient, "facility_id": facility["facility_id"],
                                               "started_on": transfer["effective"][:10]}, actor=self.actor)
        self.absence(leave["effective"][:10], "2027-01-05", "overnight")
        self.observe(rx, source="self", starts_on=leave["effective"][:10], ends_on=leave["effective"][:10],
                     place="合成の持参分")
        self.absence("2027-01-06", "2027-01-06", "short_stay")
        self.absence("2027-01-08", kind="pause")
        result = self.read(rx)
        for reason in ("residency_start", "overnight", "short_stay", "visit_pause"):
            self.assertTrue(_with(result, reason))
        self.assertFalse(any(item["hold"] for item in result["items"]))
        self.assertFalse(_with(result, "check_inpatient_use"))
        self.assertEqual(_with(result, "pack_set")[0]["positions"], [1])
        self.assertFalse(self.db.execute("SELECT 1 FROM pharmacy_residual_uses").fetchone())

    def test_f06_same_day_same_code_different_sources_do_not_merge(self):
        case, old = self.scenario("F06")
        event = case["events"][0]
        day = event["effective"][:10]
        first = self.issue(_drug(), issued_on=day)
        other = self.issue(_drug(), issued_on=day, department="合成外科")
        header = self.header(discharged_on=day)
        self.medicine(header, other)
        self.assertFalse(self.read(first)["items"])
        result = self.read(first, current=other["prescription_id"], current_version=other["version"])
        self.assertTrue(_with(result, "other_source")[0]["hold"])
        self.assertEqual(result["current"]["prescription_id"], other["prescription_id"])
        self.assertTrue(_with(self.read(other), "discharged"))
        self.assertFalse(self.read(old, current=first["prescription_id"], current_version=first["version"])["items"])

    def test_three_affected_drugs_do_not_restart_or_hold_the_fourth(self):
        rx = self.issue(*(_drug(n) for n in range(1, 5)))
        self.absence("2027-01-08", "2027-01-15")
        header = self.header(planned_on="2027-01-12", discharged_on="2027-01-15")
        for n, instruction in enumerate(("変更", "中止", "変更なし"), 1):
            self.medicine(header, rx, n, state="confirmed", instruction=instruction, observed="合成現物",
                          observed_source="合成確認者", used="未使用", use_source="本人", evidence="合成の退院指示")
        result = self.read(rx)
        self.assertEqual(sorted(item["positions"] for item in _with(result, "check_restart")), [[1], [2], [3]])
        self.assertTrue(all(item["hold"] for item in _with(result, "discharged")))
        self.assertEqual(_with(result, "hospital")[0]["positions"], [1, 2, 3])
        self.assertFalse(self.read(rx, position=4)["items"])
        # Without a proposed end every course is held, but one row still names only itself.
        one = self.read(rx, position=2, through="")
        self.assertEqual({tuple(item["positions"]) for item in one["items"]}, {(2,)})
        self.assertEqual({item["destination"] for item in _with(one, "proposed_end_unknown")}, {"prescriptions"})
        self.assertEqual([r["ended_on"] for r in prescriptions.prescription(self.db, rx["prescription_id"])["lines"]],
                         ["2027-01-14"] * 4)

    def test_both_edges_same_day_and_readmission_are_inclusive(self):
        rx = self.issue(_drug(), _drug(2, start="2027-01-12", end="2027-01-25"))
        self.absence("2026-12-15", "2026-12-31")
        self.absence("2027-01-01", "2027-01-01")
        self.absence("2027-01-28", "2027-01-29")
        self.absence("2027-01-30")
        self.header(discharged_on="2026-12-20", readmitted_on="2027-01-20")
        result = self.read(rx)
        self.assertEqual([r["starts_on"] for r in _with(result, "hospital")], ["2027-01-28", "2027-01-01"])
        same, = _with(result, "same_day")
        self.assertEqual((same["scope"], same["positions"], same["timing"]), ("unknown", [1], None))
        self.assertIsNone(_with(result, "readmitted")[0]["ends_on"])
        self.assertFalse(_with(result, "discharged"))

    def test_readmission_does_not_inherit_the_previous_exclusion(self):
        rx = self.issue(_drug(), _drug(2))
        header = self.header(discharged_on="2027-01-01", readmitted_on="2027-01-08")
        self.medicine(header, rx, state="excluded", reason="合成対象外")
        stay, = self.read(rx)["items"]
        self.assertIn("readmitted", stay["reasons"])
        self.assertEqual((stay["scope"], stay["positions"], stay["hold"]), ("unknown", [1, 2], True))
        self.assertIsNone(stay["ends_on"])
        self.assertNotIn("root_id", stay["reference"])

    def test_readmission_ends_with_its_own_stay_and_uses_its_new_targets(self):
        rx = self.issue(_drug(), _drug(2))
        later = self.issue(_drug(start="2027-02-01", end="2027-02-14"), issued_on="2027-02-01")
        previous = self.header(discharged_on="2027-01-01", readmitted_on="2027-01-03")
        self.medicine(previous, rx, 2)
        self.absence("2027-01-03", "2027-01-05")
        actual = self.header(discharged_on="2027-01-05")
        self.medicine(actual, rx, 1)
        self.assertFalse(self.read(later, through="2027-02-28")["items"])
        stay, = _with(self.read(rx), "readmitted")
        self.assertEqual((stay["starts_on"], stay["ends_on"], stay["positions"], stay["hold"]),
                         ("2027-01-03", "2027-01-05", [1], True))
        self.assertFalse(_with(self.read(rx, position=2), "readmitted"))

    def test_same_day_readmission_cannot_use_the_previous_discharges_targets(self):
        rx = self.issue(_drug(), _drug(2))
        day = "2027-01-03"
        previous = self.header(discharged_on=day, readmitted_on=day)
        self.medicine(previous, rx, 1)
        self.absence(day, day)
        stay, = _with(self.read(rx, position=2), "readmitted")
        self.assertEqual((stay["scope"], stay["ends_on"], stay["hold"]), ("unknown", day, True))

    def test_readmission_bounds_an_unknown_discharge_without_supplying_its_date(self):
        day = "2027-01-03"
        rx = self.issue(_drug(start=day, end="2027-01-16"), _drug(2, start="2027-01-04", end="2027-01-17"))
        later = self.issue(_drug(start="2027-02-01", end="2027-02-14"), issued_on="2027-02-01")
        self.header(readmitted_on=day)
        self.absence(day, "2027-01-05")
        self.header(discharged_on="2027-01-05")
        result = self.read(rx)
        unknown, = _with(result, "discharge_date_unknown")
        self.assertEqual((unknown["positions"], unknown["starts_on"], unknown["ends_on"]), ([1], None, None))
        self.assertEqual(_with(result, "readmitted")[0]["positions"], [1, 2])
        self.assertFalse(self.read(later, through="2027-02-28")["items"])

    def test_plan_cannot_move_the_unknown_discharge_before_or_after_readmission(self):
        rx = self.issue(_drug(start="2027-01-03", end="2027-01-16"),
                        _drug(2, start="2027-01-07", end="2027-01-20"),
                        _drug(3, start="2027-01-09", end="2027-01-22"))
        other = self.issue(dict(_drug(4), rp_no=1), institution="合成転院先")
        self.absence("2027-01-07", "2027-01-08")
        self.medicine(self.header(discharged_on="2027-01-08"), other)
        for plan in ("2027-01-01", "2027-01-10"):
            header = self.header(planned_on=plan, readmitted_on="2027-01-07")
            for n in (1, 2, 3):
                self.medicine(header, rx, n)
            with self.subTest(plan=plan):
                checks = [r for r in self.read(rx)["items"]
                          if r["reference"].get("transition_id") == header["root_id"] and r["hold"]]
                self.assertEqual(sorted(r["positions"] for r in checks), [[1], [2]])
                for check in checks:
                    self.assertIn("discharge_date_unknown", check["reasons"])
                    self.assertEqual((check["starts_on"], check["ends_on"]), (None, None))
        self.assertFalse(any(r["hold"] for r in self.read(rx, position=3)["items"]))
        early = self.read(rx, through="2027-01-03")
        self.assertEqual([r["positions"] for r in _with(early, "discharge_date_unknown")], [[1], [1]])

    def test_cancelling_a_revised_plan_does_not_cancel_the_discharge_before_readmission(self):
        rx = self.issue(_drug(), _drug(2, start="2027-01-08", end="2027-01-21"))
        other = self.issue(_drug(), institution="合成転院先")
        self.absence("2027-01-07", "2027-01-09")
        self.medicine(self.header(discharged_on="2027-01-09"), other)
        plan = self.header(planned_on="2027-01-02")
        header = self.header(plan, planned_on="2027-01-04", cancelled_on="2027-01-03", readmitted_on="2027-01-07")
        self.medicine(header, rx)
        self.medicine(header, rx, 2)
        early = self.read(rx, through="2027-01-06")
        for reason, day in (("plan_replaced", "2027-01-02"), ("plan_cancelled", "2027-01-04")):
            history, = _with(early, reason)
            self.assertEqual((history["starts_on"], history["hold"]), (day, False))
        full = self.read(rx)
        for result in (early, full):
            check, = [item for item in result["items"] if item["hold"]]
            self.assertIn("discharge_date_unknown", check["reasons"])
            self.assertEqual((check["positions"], check["starts_on"], check["ends_on"]), ([1], None, None))
        self.header(header, discharged_on="2027-01-05", readmitted_on="2027-01-07")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, through="2027-01-06", revision=early["revision"])
        self.assertFalse(_with(self.read(rx), "discharge_date_unknown"))

    def test_nearby_discharge_and_unrelated_absence_cannot_close_readmission(self):
        later = self.issue(_drug(start="2027-02-01", end="2027-02-14"), issued_on="2027-02-01")
        self.header(discharged_on="2027-01-01", readmitted_on="2027-01-03")
        self.absence("2027-01-03", "2027-01-05", "overnight")
        self.absence("2027-01-06", "2027-01-07")
        self.header(discharged_on="2027-01-07")
        stay, = self.read(later, through="2027-02-28")["items"]
        self.assertIn("readmitted", stay["reasons"])
        self.assertEqual((stay["ends_on"], stay["hold"]), (None, True))

    def test_only_an_unambiguous_actual_boundary_can_limit_a_hospital_stay(self):
        rx = self.issue(_drug(), _drug(2))
        other = self.issue(_drug(), institution="合成転院先")
        self.absence("2027-01-04", "2027-01-06")
        header = self.header(planned_on="2027-01-06")
        self.medicine(header, other)
        self.assertEqual(_with(self.read(rx), "hospital")[0]["scope"], "unknown")
        self.header(header, discharged_on="2027-01-06")
        self.assertFalse(self.read(rx)["items"])
        another = self.header(discharged_on="2027-01-06")
        self.medicine(another, rx)
        stay, = _with(self.read(rx), "hospital")
        self.assertEqual((stay["scope"], stay["positions"]), ("unknown", [1, 2]))

    def test_explicit_next_morning_does_not_reuse_a_previous_edition(self):
        prior = self.issue(_drug())
        header = self.header(planned_on="2027-01-12", discharged_on="2027-01-15")
        self.medicine(header, prior)
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29"), issued_on="2027-01-15",
                         institution="合成転院先")
        saved = self.medicine(header, new, state="confirmed", instruction="翌朝", observed="合成現物",
                              observed_source="職員", used="未使用", use_source="本人", evidence="合成指示")
        self.assertFalse(self.read(new)["items"])
        self.assertTrue(_with(self.read(prior), "check_restart"))
        self.assertEqual((new["lines"][0]["started_on"], new["lines"][0]["timings"]), ("2027-01-16", ["morning"]))
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        result = self.read(prior, **params)
        current, = [row for row in _with(result, "discharged") if "current_starts" in row["reference"]]
        self.assertEqual(current["reference"]["current_starts"], [{"starts_on": "2027-01-16", "timings": ["morning"]}])
        self.assertTrue(current["hold"] and current["scope"] == "unknown")
        self.assertNotIn("current_starts", json.dumps(_with(result, "plan_replaced")))
        self.assertNotIn("current_starts", json.dumps(self.read(prior, through="2027-01-15", **params)))
        self.medicine(header, new, previous=saved, instruction="合成訂正")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=result["revision"], **params)
        self.assertNotIn("current_starts", json.dumps(self.read(prior, **params)))
        prescriptions.update(self.db, new["prescription_id"], {"note": "合成新処方の訂正"},
                             actor=self.actor, expected_version=new["version"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, **params)

    def test_current_start_requires_a_dosing_day_not_a_period_boundary(self):
        prior = self.issue(_drug())
        header = self.header(discharged_on="2027-01-15")
        start, end = "2027-01-16", "2027-01-29"
        values = [{"pattern": "specific_dates", "dates": ["2027-01-20", "2027-01-23"]},
                  {"pattern": "cycle", "on_days": 7, "off_days": 7, "phase": "off"},
                  {"pattern": "weekdays", "weekdays": ["wed"]}]
        schedules = [{"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                      "targets": [{"scope": "line", "number": n}], "starts_on": start, "ends_on": end,
                      "value": {"start_basis": "specified_date", **value}} for n, value in enumerate(values, 1)]
        new = self.issue(*(_drug(n, start=start, end=end) for n in (1, 2, 3)),
                         issued_on="2027-01-15", instructions=schedules)
        for n in (1, 2, 3):
            self.medicine(header, new, n, state="confirmed", observed="合成現物", observed_source="職員",
                          used="未使用", use_source="本人", evidence="合成指示")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        early = _with(self.read(prior, through="2027-01-18", **params), "discharged")
        self.assertEqual(len(early), 3)
        self.assertTrue(all(item["hold"] and "current_starts" not in item["reference"] for item in early))
        later = _with(self.read(prior, through="2027-01-20", **params), "discharged")
        first, = [item["reference"] for item in later if item["reference"]["position"] == 1]
        self.assertEqual(first["current_starts"], [{"starts_on": "2027-01-20", "timings": ["morning"]}])

    def test_continuation_needs_a_confirmed_schedule_for_each_slot(self):
        prior = self.issue(_drug())
        start, end = "2027-01-16", "2027-01-29"
        continuation = [{"kind": "5", "text": "月曜日のみ服用"}]
        new = self.issue(
            _drug(start=start, end=end, supplements=continuation),
            _drug(2, start=start, end=end, supplements=continuation, timings=["morning", "evening"],
                  per_day=2, amount="2"),
            _drug(3, start=start, end=end, supplements=[{"kind": "5", "text": "合成別紙を参照"}]),
            _drug(4, start=start, end=end, supplements=[{"kind": "2", "text": "一包化"}]),
            _drug(5, start=start, end=end, supplements=[{"kind": "1", "text": "合成漸減"}]),
            _drug(6, start=start, end=end, supplements=[{"kind": "3", "text": "合成隔日"}]),
            _drug(7, start=start, end=end, interval_days=2),
            issued_on="2027-01-15", instructions=[_schedule(16, 29, [18, 25], position=2),
                                                   _daily(16, 29, timing="evening", position=3)])
        header = self.header(discharged_on="2027-01-15")
        for position in range(1, 8):
            self.confirmed(header, new, position)
        seen = self.observe(new, starts_on=start, ends_on=start)
        self.confirmed(header, None, seen=seen)
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        result = self.read(prior, **params)
        rows = _with(result, "discharged")
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(r["hold"] for r in rows))
        self.assertEqual(_started_positions(result), [2, 4])
        starts = {r["reference"]["position"]: r["reference"].get("current_starts") for r in rows}
        self.assertEqual(starts[2], [{"starts_on": "2027-01-18", "timings": ["morning"]}])
        self.assertEqual(starts[4], [{"starts_on": start, "timings": ["morning"]}])
        self.assertEqual(_started_positions(self.read(prior, through="2027-01-17", **params)), [4])
        self.assertNotIn(continuation[0]["text"], json.dumps(result, ensure_ascii=False))

    def test_whole_line_count_is_checked_before_a_pack_narrows_the_slots(self):
        prior = self.issue(_drug())
        start, end = "2027-01-16", "2027-01-29"
        slots = ["morning", "evening"]
        once = _daily(16, 29, timing=None)
        once["value"]["per_day"] = 1
        twice = _daily(16, 29, timing=None, position=2)
        twice["value"]["per_day"] = 2
        dates = _schedule(16, 29, [16, 20], timing=None, position=3)
        dates["value"]["per_day"] = 1
        new = self.issue(*(_drug(n, start=start, end=end, timings=slots, per_day=2, amount="2") for n in (1, 2, 3)),
                         issued_on="2027-01-15", instructions=[once, twice, dates])
        header = self.header(discharged_on="2027-01-15")
        for n in (1, 2, 3):
            self.confirmed(header, new, n)
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        before = self.read(prior, **params)
        self.assertEqual(_started_positions(before), [2])
        for slot, direct in (("morning", new), ("evening", None)):
            for n in (1, 2):
                seen = self.observe(new, positions=(n,), timing=slot, starts_on=start, ends_on=start)
                self.confirmed(header, direct, n, seen=seen)
        result = self.read(prior, **params)
        rows = _with(result, "discharged")
        self.assertEqual(len(rows), 7)
        self.assertTrue(all(r["hold"] for r in rows))
        self.assertEqual(_started_positions(result), [2, 2, 2])
        self.assertCountEqual([r["reference"]["current_starts"] for r in rows if r["reference"]["position"] == 2],
                              [[{"starts_on": start, "timings": group}] for group in (sorted(slots), ["morning"], ["evening"])])

    def test_timing_specific_count_does_not_change_the_other_slot(self):
        prior = self.issue(_drug())
        start, end = "2027-01-16", "2027-01-29"
        slots = ["morning", "evening"]
        rules = [_daily(17, 29, position=n) for n in (1, 2, 3, 4)]
        for rule, count in zip(rules, (1, 2, 1, 2)):
            rule["value"]["per_day"] = count
        for rule in rules[2:]:
            rule["timings"] = slots
        new = self.issue(*(_drug(n, start=start, end=end, timings=slots, per_day=2, amount="2") for n in range(1, 5)),
                         issued_on="2027-01-15", instructions=rules)
        header = self.header(discharged_on="2027-01-15")
        for n in range(1, 5):
            self.confirmed(header, new, n)
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        refs = {r["reference"]["position"]: r["reference"] for r in _with(result, "discharged")}
        morning = {"starts_on": "2027-01-17", "timings": ["morning"]}
        evening = {"starts_on": start, "timings": ["evening"]}
        self.assertCountEqual(refs[1]["current_starts"], [morning, evening])
        self.assertEqual(refs[2]["current_starts"], [evening])
        self.assertNotIn("current_starts", refs[3])
        self.assertCountEqual(refs[4]["current_starts"], [morning, {**evening, "starts_on": "2027-01-17"}])

    def test_initial_dose_does_not_assign_a_shared_supplement_to_individual_drugs(self):
        prior = self.issue(_drug())
        period = {"start": "2027-01-16", "end": "2027-01-29"}
        shared = {**period, "supplements": [{"kind": "7", "text": "1錠"}]}
        new = self.issue(_drug(**shared), dict(_drug(2, **shared), rp_no=1), dict(_drug(3, **period), rp_no=2),
                         issued_on="2027-01-15")
        header = self.header(discharged_on="2027-01-15")
        for n in (1, 2, 3):
            self.confirmed(header, new, n)
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        self.assertEqual(_started_positions(result), [3])

    def test_initial_dose_cross_checks_supplements_even_with_a_daily_schedule(self):
        prior = self.issue(_drug())
        period = {"start": "2027-01-16", "end": "2027-01-29", "amount": "2"}
        twice = {**period, "timings": ["morning", "evening"]}
        single = [{"kind": "7", "text": "１錠"}]
        new = self.issue(
            _drug(**period, supplements=single),
            _drug(2, **twice, supplements=[{"kind": "5", "text": "1日1回"}]),
            _drug(3, **twice, supplements=single),
            _drug(4, **twice, supplements=[{"kind": "5", "text": "１日２回"}]),
            _drug(5, **period, supplements=[{"kind": "7", "text": "2錠"}]),
            issued_on="2027-01-15", instructions=[_daily(16, 29, timing=None, position=n) for n in (2, 4)])
        header = self.header(discharged_on="2027-01-15")
        for n in range(1, 6):
            self.confirmed(header, new, n)
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        result = self.read(prior, **params)
        self.assertEqual(len(_with(result, "discharged")), 5)
        self.assertEqual(_started_positions(result), [3, 4, 5])
        seen = self.observe(new, positions=(2,), timing="morning", starts_on=period["start"], ends_on=period["start"])
        self.confirmed(header, new, 2, seen=seen)
        self.assertEqual(_started_positions(self.read(prior, **params)), [3, 4, 5])

    def _first_doses(self, drugs, rules):
        prior = self.issue(_drug())
        new = self.issue(*drugs, issued_on="2027-01-15", instructions=rules)
        header = self.header(discharged_on="2027-01-15")
        for n in range(1, len(drugs) + 1):
            self.confirmed(header, new, n)
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        rows = _with(result, "discharged")
        self.assertEqual(len(rows), len(drugs))
        self.assertTrue(all(row["hold"] for row in rows))
        return {ref["position"]: ref["current_starts"] for row in rows
                if "current_starts" in (ref := row["reference"])}

    def test_daily_counts_must_cover_the_resolved_period(self):
        start, end = "2027-01-16", "2027-01-22"
        drugs = [_drug(n, start=start, end=end if n <= 4 else None, days=7) for n in range(1, 7)]
        rules = [_daily(16, 22), _daily(16, 22, position=2),
                 *(_daily(None, None, position=n) for n in range(3, 7))]
        rules[0]["value"].update(calendar_days=7, dose_days=1)
        rules[1]["value"].update(calendar_days=7, dose_days=7)
        rules[2]["value"].update(calendar_days=6, dose_days=6)
        rules[3]["value"].update(dose_days=1)
        rules[4]["value"].update(dose_days=1)
        rules[5]["value"].update(dose_days=7)
        morning = [{"starts_on": start, "timings": ["morning"]}]
        self.assertEqual(self._first_doses(drugs, rules), {2: morning, 6: morning})

    def test_daily_counts_belong_to_each_instruction_on_its_own_slot(self):
        start = "2027-01-16"
        drugs = [_drug(n, start=start, end="2027-01-22", days=7, timings=["morning", "evening"],
                       per_day=2, amount="2") for n in (1, 2)]
        rules = []
        for n, later_days in ((1, 4), (2, 3)):
            early, late = _daily(None, 18, position=n), _daily(19, None, position=n)
            early["value"].update(calendar_days=3, dose_days=3)
            late["value"].update(dose_days=later_days)
            rules.extend([late, early])
        starts = self._first_doses(drugs, rules)
        evening = {"starts_on": start, "timings": ["evening"]}
        self.assertCountEqual(starts[1], [evening, {"starts_on": start, "timings": ["morning"]}])
        self.assertEqual(starts[2], [evening])

    def test_daily_calendar_week_uses_its_own_limits_for_the_first_dose(self):
        drugs = [_drug(n, start="2027-01-19" if n == 4 else "2027-01-16",
                       end="2027-01-23" if n == 5 else "2027-01-29") for n in range(1, 7)]
        rules = [_daily(18, 24), _daily(18, None, position=2), _daily(None, 24, position=3),
                 _daily(None, 24, position=4), _daily(18, None, position=5), _daily(None, 24, position=6)]
        for rule in rules:
            rule["value"].update(calendar_days=7, dose_days=7)
        rules[-1]["value"]["start_basis"] = "unknown"
        morning = [{"starts_on": "2027-01-18", "timings": ["morning"]}]
        self.assertEqual(self._first_doses(drugs, rules), {1: morning, 2: morning, 3: morning})

    def test_all_specified_dates_must_fit_each_target_even_beyond_the_review(self):
        prior = self.issue(_drug())
        rule = dict(_schedule(16, None, [18, 25]), targets=[{"scope": "prescription"}])
        rule["value"]["dose_days"] = 2
        new = self.issue(_drug(start="2027-01-16", end="2027-01-22", days=7),
                         _drug(2, start="2027-01-16", end="2027-01-25", days=10),
                         issued_on="2027-01-15", instructions=[rule])
        header = self.header(discharged_on="2027-01-15")
        for n in (1, 2):
            self.confirmed(header, new, n)
        seen = self.observe(new, starts_on="2027-01-18", ends_on="2027-01-18")
        self.confirmed(header, None, seen=seen)
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        early = self.read(prior, through="2027-01-18", **params)
        rows = _with(early, "discharged")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["hold"] for row in rows))
        self.assertEqual(_started_positions(early), [2])
        self.assertFalse(_with(early, "schedule_mismatch"))
        self.observe(new, positions=(1, 2), starts_on="2027-01-25", ends_on="2027-01-25")
        result = self.read(prior, **params)
        conflict, = _with(result, "schedule_mismatch")
        self.assertEqual((conflict["hold"], conflict["reference"]["position"]), (True, 1))
        self.assertEqual(_started_positions(result), [2])

    def test_calendar_days_bound_specific_dates_without_equating_them_to_daily_doses(self):
        ends = [None, None, "2027-01-21", "2027-01-22"]
        drugs = [_drug(n, start="2027-01-16", end=end, days=2) for n, end in enumerate(ends, 1)]
        rules = [_schedule(16, None, [18, 25]), *(_schedule(16, None, [18, 21], position=n) for n in (2, 3, 4))]
        for rule in rules:
            rule["value"].update(calendar_days=7, dose_days=2)
        morning = [{"starts_on": "2027-01-18", "timings": ["morning"]}]
        self.assertEqual(self._first_doses(drugs, rules), {2: morning, 4: morning})

    def test_specific_week_inside_a_longer_course_keeps_the_first_dose_and_checks_both_limits(self):
        drugs = [_drug(n, start="2027-01-19" if n == 4 else "2027-01-16", end="2027-01-29") for n in range(1, 6)]
        rules = [_schedule(18, 24, [20, 22]), _schedule(18, None, [20, 22], position=2),
                 *(_schedule(None, 24, [20, 22], position=n) for n in (3, 4, 5))]
        for rule in rules[1:]:
            rule["value"]["calendar_days"] = 7
        rules[-1]["value"]["start_basis"] = "unknown"
        morning = [{"starts_on": "2027-01-20", "timings": ["morning"]}]
        self.assertEqual(self._first_doses(drugs, rules), {1: morning, 2: morning, 3: morning})

    def test_specific_week_does_not_validate_a_pack_beyond_an_entered_line_limit(self):
        prior = self.issue(_drug())
        rules = [_schedule(16, None, [18, 22]), _schedule(None, 22, [16, 20], position=2)]
        for rule in rules:
            rule["value"]["calendar_days"] = 7
        new = self.issue(_drug(start="2027-01-16", end="2027-01-21"), _drug(2, start="2027-01-17", end="2027-01-22"),
                         issued_on="2027-01-15", instructions=rules)
        header = self.header(discharged_on="2027-01-15")
        for n, day in ((1, "2027-01-22"), (2, "2027-01-16")):
            seen = self.observe(new, positions=(n,), starts_on=day, ends_on=day)
            self.confirmed(header, None, seen=seen)
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        for reason in ("discharged", "pack_set"):
            rows = _with(result, reason)
            self.assertCountEqual([r["reference"]["position"] for r in rows], [1, 2])
            self.assertTrue(all(r["hold"] and "schedule_mismatch" in r["reasons"] for r in rows))
        self.assertFalse(_started_positions(result))

    def test_schedule_and_continuation_must_match_the_confirmed_slots_and_days(self):
        period = {"start": "2027-01-16", "end": "2027-01-29", "amount": "1", "single": "1", "per_day": 1}
        notes = ["", "毎日1回", "月曜日のみ服用", "月曜日のみ服用", "毎日1回", "月曜日のみ服用", "退院後の指示を参照", ""]
        drugs = [_drug(n, **period, supplements=[{"kind": "5", "text": note}] if note else [])
                 for n, note in enumerate(notes, 1)]
        rules = [_daily(16, 29, position=n) for n in range(1, len(drugs) + 1)]
        rules[0]["timings"] = ["morning", "evening"]
        rules[1] = _schedule(16, 29, [20, 23], position=2)
        rules[3] = _schedule(16, 29, [18, 25], position=4)
        rules[5] = _schedule(16, 29, [18, 26], position=6)
        self.assertEqual(self._first_doses(drugs, rules), {
            4: [{"starts_on": "2027-01-18", "timings": ["morning"]}],
            5: [{"starts_on": "2027-01-16", "timings": ["morning"]}],
            8: [{"starts_on": "2027-01-16", "timings": ["morning"]}],
        })

    def test_legacy_free_dose_cannot_confirm_the_first_dose(self):
        prior = self.issue(_drug())
        rx = historical(self.db, {"patient_id": self.patient, "issued_on": "2027-01-15", "lines": [
            {"drug_name": "合成旧薬", "dose": "1回1錠", "line_kind": "regular", "days": 14,
             "usage": "朝", "usage_read": "manual", "timings": ["morning"], "per_day": 1,
             "daily_quantity": 2, "quantity_unit": "錠", "started_on": "2027-01-16", "ended_on": "2027-01-29"},
        ]}, actor=self.actor)
        new = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=rx["version"],
                                             registry=kit.REGISTRY, actor=self.actor)
        self.confirmed(self.header(discharged_on="2027-01-15"), new)
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        row, = _with(result, "discharged")
        self.assertTrue(row["hold"])
        self.assertNotIn("current_starts", row["reference"])

    def test_initial_dose_needs_a_positive_match_even_when_frequency_is_blank(self):
        period = {"start": "2027-01-16", "end": "2027-01-29", "amount": "2"}
        twice = {**period, "timings": ["morning", "evening"]}
        drugs = [
            _drug(**period),
            _drug(2, **period, supplements=[{"kind": "7", "text": "1回につき1錠"}]),
            _drug(3, **twice, supplements=[{"kind": "5", "text": "1日1回。"}]),
            _drug(4, **twice, supplements=[{"kind": "5", "text": "毎日1回"}]),
            _drug(5, **period, supplements=[{"kind": "7", "text": "１回につき２錠"}]),
            _drug(6, **twice, supplements=[{"kind": "5", "text": "毎日２回。"}]),
            _drug(7, **twice, supplements=[{"kind": "5", "text": "１日２回。"}]),
        ]
        rules = [_daily(16, 29, timing=None, position=n) for n in range(1, 8)]
        rules[0] = _quantity(rules[0], "1")
        morning = [{"starts_on": period["start"], "timings": ["morning"]}]
        both = [{"starts_on": period["start"], "timings": sorted(twice["timings"])}]
        self.assertEqual(self._first_doses(drugs, rules), {5: morning, 6: both, 7: both})

    def test_schedule_amount_checks_the_whole_line_before_selecting_a_slot_or_date(self):
        slots = ["morning", "evening"]
        period = {"start": "2027-01-16", "end": "2027-01-29", "amount": "2", "timings": slots}
        drugs = [_drug(n, **period) for n in range(1, 8)]
        drugs[5]["dosage"]["portions"] = ["0.5", "1.5"]
        drugs[6]["dosage"]["portions"] = ["1", "1"]
        rules = [
            _quantity(_daily(16, 29, timing=None), "1"),
            _quantity(_daily(16, 29, position=2, timing=None), "1", meaning="day"),
            _quantity(_schedule(16, 29, [20, 22], position=3, timing=None), "2", meaning="day"),
            _quantity(_schedule(16, 29, [20, 22], position=4, timing=None), "2"),
            _quantity(_daily(16, 29, position=5, timing=None), "28", meaning="total"),
            _quantity(_daily(16, 29, position=6, timing=None), "1"),
            _quantity(_daily(16, 29, position=7, timing=None), "1"),
        ]
        both = [{"starts_on": period["start"], "timings": sorted(slots)}]
        self.assertEqual(self._first_doses(drugs, rules),
                         {1: both, 3: [{"starts_on": "2027-01-20", "timings": sorted(slots)}], 7: both})

    def test_a_partial_dose_needs_its_own_evidence_and_never_replaces_a_sibling(self):
        period = {"start": "2027-01-16", "end": "2027-01-29", "amount": "2", "timings": ["morning", "evening"]}
        drugs = [_drug(**period), _drug(2, **period, single="1"), _drug(3, **period, single="1"),
                 _drug(4, **period, portions=["0.5", "1.5"]), _drug(5, **period, single="1")]
        rules = [
            _quantity(_daily(17, 29), "1"),
            _quantity(_daily(17, 29, position=2), "1"),
            _quantity(_daily(17, 29, position=3), "2", meaning="day"),
            _quantity(_daily(17, 29, position=4), "0.5"),
            _quantity(_daily(17, 21, position=5), "1"),
            _quantity(_daily(22, 29, position=5), "2"),
        ]
        rules[1]["value"]["per_day"] = 1
        starts = self._first_doses(drugs, rules)
        evening = {"starts_on": period["start"], "timings": ["evening"]}
        self.assertEqual(set(starts), {1, 2, 3, 4, 5})
        for n in (1, 3, 4, 5):
            self.assertEqual(starts[n], [evening])
        self.assertCountEqual(starts[2], [evening, {"starts_on": "2027-01-17", "timings": ["morning"]}])

    def test_quantity_must_identify_one_drug_across_all_targets(self):
        period = {"start": "2027-01-16", "end": "2027-01-29"}
        drugs = [_drug(**period), dict(_drug(2, **period), rp_no=1),
                 *(dict(_drug(n, **period), rp_no=n - 1) for n in (3, 4, 5))]
        one = _quantity(_daily(16, 29, timing=None), "1")
        rules = [
            dict(one, targets=[{"scope": "rp", "number": 1}]),
            dict(one, targets=[{"scope": "line", "number": n} for n in (3, 4)]),
            dict(one, targets=[{"scope": "rp", "number": 4}]),
        ]
        self.assertEqual(self._first_doses(drugs, rules), {5: [{"starts_on": period["start"], "timings": ["morning"]}]})

    def test_a_pack_cannot_turn_a_prescription_quantity_into_a_single_drug_dose(self):
        prior = self.issue(_drug())
        period = {"start": "2027-01-16", "end": "2027-01-29"}
        rule = _quantity(_daily(16, 29), "1")
        rule["targets"] = [{"scope": "prescription"}]
        new = self.issue(_drug(**period), _drug(2, **period), issued_on="2027-01-15", instructions=[rule])
        header = self.header(discharged_on="2027-01-15")
        self.confirmed(header, new, 2)
        seen = self.observe(new, starts_on=period["start"], ends_on=period["start"])
        self.confirmed(header, None, seen=seen)
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        self.assertEqual(len(_with(result, "discharged")), 2)
        self.assertEqual(_started_positions(result), [])
        self.assertFalse(_with(result, "schedule_mismatch"))

    def test_quantity_uses_only_the_recorded_basis_and_exact_conversion(self):
        period = {"start": "2027-01-16", "end": "2027-01-29", "unit": "包"}
        drugs = [_drug(n, **period) for n in range(1, 9)]
        for n in (2, 3):
            drugs[n - 1]["dosage"]["potency"] = "2"
        for n in (5, 6, 7, 8):
            drugs[n - 1]["dosage"].update(standard_unit="mg", conversion="50")
        for n in (6, 7):
            drugs[n - 1].update(timings=["morning", "noon", "evening"])
            drugs[n - 1]["dosage"]["single"] = "1/3"
        rules = [
            _quantity(_daily(16, 29), "1", unit="mg"),
            _quantity(_daily(16, 29, position=2), "1", unit="包"),
            _quantity(_daily(16, 29, position=3), "1", unit="包", basis="potency"),
            _quantity(_daily(16, 29, position=4), "1", unit="包", basis="ingredient"),
            _quantity(_daily(16, 29, position=5), "50", unit="mg", meaning="day"),
            _quantity(_daily(16, 29, position=6, timing=None), "50/3", unit="mg"),
            _quantity(_daily(16, 29, position=7, timing=None), "16.66667", unit="mg"),
            _quantity(_daily(16, 29, position=8), "50", unit="mg", basis="ingredient"),
        ]
        self.assertEqual(set(self._first_doses(drugs, rules)), {3, 5, 6})

    def test_ambiguous_supplements_are_preserved_but_cannot_confirm_an_initial_dose(self):
        period = {"start": "2027-01-16", "end": "2027-01-29"}
        cases = [
            ("7", "1 0錠", "10"), ("7", "1⁰錠", "10"), ("7", "1日量1錠", "1"),
            ("7", "1回につき1包", "1"), ("7", "1/0錠ずつ", "1"), ("7", "朝は半錠", "1"),
            ("5", "１日１回、夕にも１回", "1"), ("5", "1日 1 0 回", "1"), ("5", "合成条件で二回服用", "1"),
            ("5", "1日量2錠", "1"), ("5", "１日量 １錠", "1"), ("7", "１回量：１／２錠。", "0.5"),
            ("7", "50mg", "1"), ("7", "1錠", "1"), ("7", "110mL", "1"), ("7", "1 10mL", "1"),
        ]
        drugs = [_drug(n, **period, amount=amount, supplements=[{"kind": kind, "text": text}])
                 for n, (kind, text, amount) in enumerate(cases, 1)]
        drugs[12]["dosage"].update(standard_unit="mg", conversion="50")
        drugs[13]["direction"]["supplements"].append({"kind": "7", "text": "別の合成指示を参照"})
        for drug in drugs[14:]:
            drug["dosage"]["unit"] = "10mL"
        rules = [_daily(16, 29, position=n) for n in range(1, len(drugs) + 1)]
        self.assertEqual(set(self._first_doses(drugs, rules)), {11, 12, 13, 16})

    def test_dose_breakdown_must_fit_the_recorded_slots_even_without_a_count(self):
        prior = self.issue(_drug())
        start, end = "2027-01-16", "2027-01-29"
        new = self.issue(_drug(start=start, end=end, amount="2", single="1"),
                         _drug(2, start=start, end=end, amount="3", portions=["1", "2"]),
                         _drug(3, start=start, end=end, amount="3", portions=["1", "2"], timings=["morning", "evening"]),
                         issued_on="2027-01-15")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        planned = self.header(planned_on="2027-01-14")
        self.confirmed(planned, new, 3)
        self.assertNotIn("current_starts", json.dumps(self.read(prior, **params)))
        actual = self.header(discharged_on="2027-01-15")
        for n in (1, 2, 3):
            self.confirmed(actual, new, n)
        self.assertEqual(_started_positions(self.read(prior, through=start, **params)), [3])

    def test_indirect_current_link_preserves_the_hold_and_expires_on_line_change(self):
        prior = self.issue(_drug(timings=["evening"]), _drug(2))
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29"), issued_on="2027-01-15")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        header = self.header(discharged_on="2027-01-15")
        seen = self.observe(new, starts_on="2027-01-16", ends_on="2027-01-16")
        values = {"observation_id": seen["observation_id"], "observation_version": seen["version"],
                  "state": "confirmed", "instruction": "合成指示", "used": "未使用", "use_source": "本人",
                  "evidence": "合成資料"}
        line = self.medicine(header, **values)
        self.assertFalse(self.read(prior)["items"])
        result = self.read(prior, **params)
        check, = _with(result, "discharged")
        self.assertEqual((check["scope"], check["positions"], check["timing"], check["hold"]),
                         ("unknown", [1, 2], None, True))
        self.assertIn("target_unknown", check["reasons"])
        self.assertNotIn("timing_mismatch", check["reasons"])
        self.assertEqual(check["reference"]["current_starts"], [{"starts_on": "2027-01-16", "timings": ["morning"]}])
        changed = self.medicine(header, previous=line, **(values | {"instruction": "合成訂正"}))
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=result["revision"], **params)
        self.absence("2027-01-08", "2027-01-15")
        indirect = self.read(prior, **params)
        stay, = _with(indirect, "hospital")
        self.assertEqual((stay["scope"], stay["positions"], stay["hold"]), ("unknown", [1, 2], True))
        self.medicine(header, new, previous=changed, **values)
        direct = self.read(prior, **params)
        self.assertEqual(_with(direct, "hospital"), [stay])
        direct_check, = _with(direct, "discharged")
        self.assertEqual(direct_check["reasons"], check["reasons"])
        self.assertEqual(direct_check["reference"]["current_starts"], check["reference"]["current_starts"])

    def test_conflicting_current_pack_cannot_confirm_a_first_dose_by_either_link(self):
        prior = self.issue(_drug(timings=["evening"]))
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29"), issued_on="2027-01-15")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        before = self.read(prior, **params)
        seen = self.observe(new, timing="evening", starts_on="2027-01-16", ends_on="2027-01-16")
        pack, = self.read(prior, **params)["items"]
        self.assertIn("timing_mismatch", pack["reasons"])
        self.assertEqual((pack["hold"], pack["reference"]["prescription_id"]), (True, new["prescription_id"]))
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=before["revision"], **params)
        header = self.header(discharged_on="2027-01-15")
        saved = None
        for direct in (new, None):
            saved = self.medicine(header, direct, previous=saved, state="confirmed", instruction="合成指示",
                                  used="未使用", use_source="本人", evidence="合成資料",
                                  observation_id=seen["observation_id"], observation_version=seen["version"])
            result = self.read(prior, **params)
            check, = _with(result, "discharged")
            self.assertIn("timing_mismatch", check["reasons"])
            self.assertEqual((check["scope"], check["timing"], check["hold"]), ("unknown", None, True))
            self.assertNotIn("current_starts", check["reference"])
        self.observe(new, previous=seen, starts_on="2027-01-16", ends_on="2027-01-16")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=result["revision"], **params)
        stale, = _with(self.read(prior, **params), "discharged")
        self.assertIn("evidence_changed", stale["reasons"])
        self.assertNotIn("current_starts", stale["reference"])

    def test_current_slot_does_not_select_a_slot_or_position_on_the_previous_prescription(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29"),
                         _drug(2, start="2027-01-16", end="2027-01-29", per_day=2, amount="2",
                               timings=["morning", "evening"]), issued_on="2027-01-15")
        header = self.header(discharged_on="2027-01-15")
        seen = self.observe(new, positions=(2,), timing="evening", starts_on="2027-01-16", ends_on="2027-01-16")
        self.medicine(header, state="confirmed", instruction="合成指示", used="未使用", use_source="本人",
                      evidence="合成資料", observation_id=seen["observation_id"], observation_version=seen["version"])
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        check, = result["items"]
        self.assertEqual((check["positions"], check["scope"], check["timing"], check["hold"]), ([1], "unknown", None, True))
        self.assertNotIn("timing_mismatch", check["reasons"])
        self.assertEqual(check["reference"]["position"], 2)
        self.assertEqual(check["reference"]["current_starts"], [{"starts_on": "2027-01-16", "timings": ["evening"]}])

    def test_current_start_checks_all_in_scope_packs_and_lines_for_the_same_target(self):
        prior = self.issue(_drug())
        day = "2027-01-16"
        new = self.issue(*(_drug(n, start=day, end="2027-01-29") for n in (1, 2)), issued_on="2027-01-15")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        header = self.header(discharged_on="2027-01-15")
        confirmed = {"state": "confirmed", "instruction": "合成指示", "used": "未使用",
                     "use_source": "本人", "evidence": "合成資料"}
        morning = self.observe(new, starts_on=day, ends_on=day)
        self.medicine(header, new, observation_id=morning["observation_id"], observation_version=morning["version"],
                      **confirmed)
        self.medicine(header, new, 2, observed="合成現物", observed_source="職員", **confirmed)
        self.observe(new, timing="evening", starts_on="2027-01-29", ends_on="2027-01-29")

        before = self.read(prior, **params)
        self.assertEqual(_started_positions(before), [1, 2])
        evening = self.observe(new, timing="evening", starts_on=day, ends_on=day)
        for linked in (False, True):
            if linked:
                self.medicine(header, observation_id=evening["observation_id"],
                              observation_version=evening["version"], **confirmed)
            with self.subTest(linked=linked):
                result = self.read(prior, **params)
                conflicts = _with(result, "timing_mismatch")
                self.assertEqual(len(conflicts), 2 if linked else 1)
                self.assertTrue(all(r["hold"] and r["reference"]["position"] == 1 for r in conflicts))
                self.assertEqual(_started_positions(result), [2])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=before["revision"], **params)
        self.observe(new, previous=evening, cancelled=True)
        self.assertEqual(_started_positions(self.read(prior, **params)), [1, 2])

    def test_current_pack_must_fit_the_confirmed_period_for_its_own_slot(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29", timings=["morning", "evening"],
                               per_day=2, amount="2"), _drug(2, start="2027-01-16", end="2027-01-29"),
                         issued_on="2027-01-15", instructions=[_daily(16, 22)])
        header = self.header(discharged_on="2027-01-15")
        line = self.confirmed(header, new)
        self.confirmed(header, new, 2)
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        self.observe(new, starts_on="2027-01-16", ends_on="2027-01-22")
        self.observe(new, timing="evening", starts_on="2027-01-25", ends_on="2027-01-25")
        self.observe(new, starts_on="2027-01-29", ends_on="2027-01-29")
        before = self.read(prior, **params)
        self.assertFalse(_with(before, "pack_set"))
        self.assertEqual(_started_positions(before), [1, 2])
        seen = None
        for first, last in ((25, 25), (22, 23), (15, 16)):
            seen = self.observe(new, previous=seen, starts_on=f"2027-01-{first}", ends_on=f"2027-01-{last}")
            with self.subTest(first=first, last=last):
                result = self.read(prior, **params)
                conflict, = _with(result, "schedule_mismatch")
                self.assertEqual((conflict["hold"], conflict["reference"]["position"]), (True, 1))
                self.assertEqual(_started_positions(result), [2])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=before["revision"], **params)
        self.confirmed(header, new, seen=seen, previous=line)
        linked = _with(self.read(prior, **params), "schedule_mismatch")
        self.assertEqual({r["destination"] for r in linked}, {"discharge", "home-observations"})
        self.assertTrue(all("current_starts" not in r["reference"] for r in linked))

    def test_unknown_prescription_slot_cannot_be_inferred_from_confirmed_packs(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29", per_day=1, timings=[]),
                         _drug(2, start="2027-01-16", end="2027-01-29"), issued_on="2027-01-15")
        header = self.header(discharged_on="2027-01-15")
        self.confirmed(header, new, 2)
        self.confirmed(header, new)
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        before = self.read(prior, **params)
        self.assertEqual(_started_positions(before), [2])
        for slot, direct in (("morning", new), ("evening", None)):
            seen = self.observe(new, timing=slot, starts_on="2027-01-16", ends_on="2027-01-16")
            self.confirmed(header, direct, seen=seen)
        result = self.read(prior, **params)
        rows = _with(result, "discharged")
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["hold"] for r in rows))
        self.assertEqual(_started_positions(result), [2])
        self.assertFalse(_with(result, "timing_mismatch"))
        self.assertEqual(len(_with(self.read(new), "pack_set")), 2)

    def test_current_start_waits_for_every_day_of_a_pack_on_a_specific_dates_schedule(self):
        prior = self.issue(_drug())
        first, last = "2027-01-16", "2027-01-21"
        schedule = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                    "targets": [{"scope": "line", "number": 1}], "starts_on": first, "ends_on": "2027-01-29",
                    "value": {"pattern": "specific_dates", "start_basis": "specified_date", "dates": [first, last]}}
        new = self.issue(_drug(start=first, end="2027-01-29"), issued_on="2027-01-15", instructions=[schedule])
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        seen = self.observe(new, starts_on=first, ends_on=first)
        self.medicine(self.header(discharged_on="2027-01-15"), new, state="confirmed", use_source="本人",
                      used="未使用", evidence="合成資料", observation_id=seen["observation_id"],
                      observation_version=seen["version"])
        before, = self.read(prior, **params)["items"]
        self.assertEqual(before["reference"]["current_starts"], [{"starts_on": first, "timings": ["morning"]}])
        self.observe(new, starts_on=first, ends_on=last)
        result = self.read(prior, **params)
        conflict, = _with(result, "schedule_mismatch")
        self.assertTrue(conflict["hold"])
        self.assertEqual(conflict["reference"]["position"], 1)
        self.assertNotIn("current_starts", _with(result, "discharged")[0]["reference"])

    def test_losing_a_current_pack_after_a_header_correction_expires_an_unchanged_hold(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29"), issued_on="2027-01-15")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        seen = self.observe(new, starts_on="2027-01-16", ends_on="2027-01-16")
        header = self.header(discharged_on="2027-01-15")
        self.medicine(header, new, observation_id=seen["observation_id"], observation_version=seen["version"])
        self.header(header, discharged_on="2027-01-15", support="合成訂正")
        before = self.read(prior, **params)
        self.assertTrue(_with(before, "evidence_changed")[0]["hold"])
        self.observe(new, previous=seen, cancelled=True)
        self.assertEqual(self.read(prior, **params)["items"], before["items"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=before["revision"], **params)

    def test_unknown_pack_slot_cannot_hide_a_conflicting_day_or_confirm_the_new_start(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29"), issued_on="2027-01-15",
                         instructions=[_schedule(16, 29, [16, 21])])
        self.medicine(self.header(discharged_on="2027-01-15"), new, state="confirmed", observed="合成現物",
                      observed_source="職員", used="未使用", use_source="本人", evidence="合成資料")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        before = self.read(prior, **params)
        self.assertEqual(_with(before, "discharged")[0]["reference"]["current_starts"],
                         [{"starts_on": "2027-01-16", "timings": ["morning"]}])
        seen = self.observe(new, timing="unknown", starts_on="2027-01-17", ends_on="2027-01-17")
        result = self.read(prior, **params)
        conflict, = _with(result, "schedule_mismatch")
        self.assertTrue(conflict["hold"])
        self.assertIn("pack_time_unknown", conflict["reasons"])
        self.assertIsNone(conflict["timing"])
        self.assertNotIn("current_starts", json.dumps(result))
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=before["revision"], **params)
        corrected = self.observe(new, previous=seen, starts_on="2027-01-17", ends_on="2027-01-17")
        self.assertTrue(_with(self.read(prior, **params), "schedule_mismatch"))
        self.observe(new, previous=corrected, starts_on="2027-01-21", ends_on="2027-01-21")
        valid = self.read(prior, **params)
        self.assertEqual(valid["items"], before["items"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(prior, revision=before["revision"], **params)

    def test_unknown_slot_considers_all_possible_schedules_without_selecting_one(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29", timings=["morning", "evening"],
                               per_day=2, amount="2"), _drug(2, start="2027-01-16", end="2027-01-29"),
                         issued_on="2027-01-15", instructions=[_schedule(16, 29, [16, 21]),
                                                              _schedule(16, 29, [17, 22], timing="evening")])
        header = self.header(discharged_on="2027-01-15")
        for n in (1, 2):
            self.medicine(header, new, n, state="confirmed", observed="合成現物", observed_source="職員",
                          used="未使用", use_source="本人", evidence="合成資料")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        seen = None
        for day, mismatch in ((16, False), (17, False), (18, True)):
            date = f"2027-01-{day}"
            seen = self.observe(new, previous=seen, timing="unknown", starts_on=date, ends_on=date)
            result = self.read(prior, **params)
            pack, = _with(result, "pack_time_unknown")
            self.assertEqual((pack["hold"], pack["timing"], "schedule_mismatch" in pack["reasons"]),
                             (True, None, mismatch))
            starts = [r["reference"]["position"] for r in _with(result, "discharged")
                      if "current_starts" in r["reference"]]
            self.assertEqual(starts, [2])
        self.observe(new, previous=seen, timing="evening", starts_on="2027-01-17", ends_on="2027-01-17")
        result = self.read(prior, **params)
        self.assertFalse(_with(result, "pack_set"))
        self.assertEqual(len([r for r in _with(result, "discharged") if "current_starts" in r["reference"]]), 2)

    def test_time_and_target_unknown_do_not_borrow_a_visit_day_or_sibling(self):
        rx = self.issue(_drug(timings=["morning", "evening"], per_day=2, amount="2"), _drug(2))
        self.observe(rx, timing="evening")
        self.observe(rx, positions=(2,), starts_on="", ends_on="", timing="unknown", precision="unknown", observed_at="")
        self.observe(rx, positions=(), result="unclear")
        self.observe(rx, positions=(2,), timing="evening")
        self.observe(rx, starts_on="2027-01-29", ends_on="2027-01-30")
        result = self.read(rx)
        evening, = [row for row in result["items"] if row["timing"] == "evening"]
        self.assertEqual(evening["positions"], [1])
        unknown, = _with(result, "pack_time_unknown")
        self.assertEqual((unknown["positions"], unknown["timing"], unknown["starts_on"]), ([2], None, None))
        unlinked, = _with(result, "target_unknown")
        self.assertEqual((unlinked["scope"], unlinked["positions"]), ("unknown", [1, 2]))
        conflict, = _with(result, "timing_mismatch")
        self.assertEqual((conflict["positions"], conflict["timing"], conflict["hold"]), ([2], None, True))
        self.assertEqual(len(result["items"]), 4)

    def test_observation_scopes_a_reconciliation_by_slot_and_corrections_invalidate_it(self):
        rx = self.issue(_drug(timings=["morning", "evening"], per_day=2, amount="2"), _drug(2))
        seen = self.observe(rx, timing="evening", result="empty")
        header = self.header(discharged_on="2027-01-04")
        self.medicine(header, observation_id=seen["observation_id"], observation_version=seen["version"])
        self.absence("2027-01-02", "2027-01-04")
        result = self.read(rx)
        self.assertEqual([(item["positions"], item["timing"]) for item in result["items"] if item["hold"]],
                         [([1], "evening"), ([1], "evening")])
        self.assertTrue(_with(result, "use_unknown"))
        self.assertFalse(_with(result, "pack_empty")[0]["hold"])
        self.observe(rx, previous=seen, timing="morning")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=result["revision"])
        self.assertEqual(_with(self.read(rx), "evidence_changed")[0]["scope"], "unknown")

    def test_shared_pack_is_only_beyond_the_earlier_course_and_a_different_rx_is_not_a_match(self):
        rx = self.issue(_drug(end="2027-01-03", days=3), _drug(2))
        other = self.issue(_drug(), institution="合成転院先")
        self.observe(rx, positions=(1, 2))
        packed = _with(self.read(rx), "pack_set")
        self.assertEqual([(item["positions"], item["hold"]) for item in packed], [([1], True), ([2], False)])
        self.assertFalse(self.read(other)["items"])

    def test_a_pack_crossing_either_confirmed_boundary_is_checked_per_previous_drug(self):
        rx = self.issue(_drug(start="2027-01-02", end="2027-01-15"), _drug(2, end="2027-01-16", days=16))
        self.observe(rx, positions=(1, 2), starts_on="2027-01-01", ends_on="2027-01-02")
        self.observe(rx, positions=(1, 2), starts_on="2027-01-15", ends_on="2027-01-16")
        self.observe(rx, result="empty", starts_on="2027-01-16", ends_on="2027-01-16")
        result = self.read(rx)
        conflicts = _with(result, "schedule_mismatch")
        self.assertEqual(sorted(r["starts_on"] for r in conflicts), ["2027-01-01", "2027-01-15"])
        self.assertTrue(all(r["positions"] == [1] and r["hold"] for r in conflicts))
        self.assertEqual(len([r for r in _with(result, "pack_set") if r["positions"] == [2] and not r["hold"]]), 2)
        self.assertFalse(_with(result, "pack_empty")[0]["hold"])

    def test_set_pack_must_match_the_specified_dates_of_its_own_timing(self):
        schedule = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                    "targets": [{"scope": "line", "number": 1}], "timings": ["morning"],
                    "starts_on": "2027-01-01", "ends_on": "2027-01-14",
                    "value": {"pattern": "specific_dates", "start_basis": "specified_date",
                              "dates": ["2027-01-02", "2027-01-05"]}}
        rx = self.issue(_drug(timings=["morning", "evening"], per_day=2, amount="2"), _drug(2),
                        instructions=[schedule])
        self.observe(rx, positions=(1, 2))
        self.observe(rx, timing="evening")
        self.observe(rx, starts_on="2027-01-05", ends_on="2027-01-05")
        result = self.read(rx)
        self.assertEqual(sum(len(r["positions"]) for r in _with(result, "pack_set")), 4)
        held, = [r for r in result["items"] if r["hold"]]
        self.assertEqual((held["positions"], held["starts_on"], held["timing"]), ([1], "2027-01-04", "morning"))
        self.assertIn("schedule_mismatch", held["reasons"])
        self.assertFalse(self.read(rx, through="2027-01-03")["items"])

    def test_pending_interval_does_not_erase_the_confirmed_dose_days(self):
        rx = self.issue(_drug(), instructions=[_schedule(1, 7, [2, 5]), _schedule(8, 14)])
        self.observe(rx)
        self.observe(rx, starts_on="2027-01-05", ends_on="2027-01-05")
        early = self.read(rx, through="2027-01-07")
        self.assertFalse(_with(early, "schedule_unconfirmed"))
        conflict, = _with(early, "schedule_mismatch")
        self.assertEqual((conflict["starts_on"], conflict["hold"]), ("2027-01-04", True))
        self.assertEqual([i["starts_on"] for i in early["items"] if not i["hold"]], ["2027-01-05"])
        later = self.read(rx)
        self.assertEqual(_with(later, "schedule_mismatch"), [conflict])
        self.assertEqual(_with(later, "schedule_unconfirmed")[0]["starts_on"], "2027-01-08")

    def test_overlapping_pending_instruction_blocks_a_start_but_preserves_pack_checks(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29"), issued_on="2027-01-15",
                         instructions=[_schedule(16, 29, [16, 21]), _schedule(17, 19)])
        self.medicine(self.header(discharged_on="2027-01-15"), new, state="confirmed", observed="合成現物",
                      observed_source="職員", used="未使用", use_source="本人", evidence="合成資料")
        params = {"current": new["prescription_id"], "current_version": new["version"]}
        self.assertNotIn("current_starts", json.dumps(self.read(prior, **params)))
        self.observe(new, starts_on="2027-01-17", ends_on="2027-01-17")
        conflict, = _with(self.read(prior, **params), "schedule_mismatch")
        self.assertTrue(conflict["hold"])

    def test_a_later_confirmation_cannot_hide_the_earlier_pending_interval(self):
        rx = self.issue(_drug(), instructions=[_schedule(8, 14, [9, 12]), _schedule(1, 7)])
        early, = self.read(rx, through="2027-01-07")["items"]
        self.assertEqual((early["reasons"], early["hold"]), (["schedule_unconfirmed"], True))
        self.observe(rx, starts_on="2027-01-10", ends_on="2027-01-10")
        later = self.read(rx)
        self.assertEqual(_with(later, "schedule_unconfirmed"), [early])
        self.assertTrue(_with(later, "schedule_mismatch")[0]["hold"])

    def test_pending_without_a_start_keeps_earlier_evidence_and_its_revision_in_scope(self):
        rx = self.issue(_drug(timings=["morning", "evening"], per_day=2, amount="2"), _drug(2),
                        instructions=[_schedule(None, 7), _schedule(8, 14, [9, 12]),
                                      _schedule(8, 14, [8, 10], timing="evening")])
        reader, linked, calls = self.post_reader()
        header = linked("2027-01-04", 41)
        line = self.medicine(header, rx)
        other = self.observe(rx, timing="evening")
        self.medicine(linked("2027-01-04", 42), observation_id=other["observation_id"],
                      observation_version=other["version"])
        calls.clear()
        params = {"care_events": reader, "through": "2027-01-06"}
        early = self.read(rx, **params)
        self.assertEqual(calls, [[(23, 41)]])
        pending, = _with(early, "schedule_unconfirmed")
        self.assertEqual((pending["starts_on"], pending["ends_on"]), (None, "2027-01-07"))
        discharge, = _with(early, "discharged")
        for row in (discharge, pending):
            self.assertEqual((row["positions"], row["timing"], row["hold"]), ([1], "morning", True))
        self.assertEqual(self.read(rx, position=1, **params)["items"], early["items"])
        self.assertEqual(self.read(rx, care_events=reader)["items"], early["items"])
        self.medicine(header, rx, previous=line, instruction="合成訂正")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=early["revision"], **params)

    def test_open_pending_end_does_not_extend_a_confirmed_instruction_or_block_another_slot(self):
        prior = self.issue(_drug())
        new = self.issue(_drug(start="2027-01-16", end="2027-01-29", timings=["morning", "evening"],
                               per_day=2, amount="2"), issued_on="2027-01-15",
                         instructions=[_daily(16, 22), _schedule(23, None)])
        header = self.header(discharged_on="2027-01-15")
        self.confirmed(header, new)
        morning = self.observe(new, starts_on="2027-01-25", ends_on="2027-01-25")
        self.confirmed(header, new, seen=morning)
        result = self.read(prior, current=new["prescription_id"], current_version=new["version"])
        self.assertFalse(_with(result, "schedule_mismatch"))
        starts = [r["reference"]["current_starts"] for r in _with(result, "discharged")
                  if "current_starts" in r["reference"]]
        self.assertEqual(starts, [[{"starts_on": "2027-01-16", "timings": ["evening"]}]])
        pending, = _with(self.read(new), "schedule_unconfirmed")
        self.assertEqual((pending["timing"], pending["starts_on"], pending["ends_on"]), ("morning", "2027-01-23", None))

    def test_each_confirmed_interval_checks_only_its_own_days_and_slot(self):
        rx = self.issue(_drug(timings=["morning", "evening"], per_day=2, amount="2"), _drug(2),
                        instructions=[_schedule(8, 14, [8, 11]), _schedule(1, 7, [2, 7])])
        self.observe(rx, positions=(1, 2))
        self.observe(rx, timing="evening")
        self.observe(rx, starts_on="2027-01-07", ends_on="2027-01-08")
        self.observe(rx, starts_on="2027-01-07", ends_on="2027-01-09")
        self.observe(rx, starts_on="2027-01-11", ends_on="2027-01-11")
        result = self.read(rx)
        self.assertEqual(sorted((r["starts_on"], r["ends_on"]) for r in _with(result, "schedule_mismatch")),
                         [("2027-01-04", "2027-01-04"), ("2027-01-07", "2027-01-09")])
        self.assertEqual(len([r for r in result["items"] if not r["hold"]]), 4)
        self.assertTrue(all(r["positions"] == [1] and r["timing"] == "morning"
                            for r in result["items"] if r["hold"]))

    def test_a_gap_in_specified_days_is_not_a_confirmed_daily_interval(self):
        rx = self.issue(_drug(), _drug(2), instructions=[_schedule(1, 7, [2, 7]), _schedule(9, 14, [9, 11]),
                                                         _schedule(1, 7, [2, 7], position=2), _daily(8, 14, position=2)])
        self.observe(rx, positions=(1, 2), starts_on="2027-01-07", ends_on="2027-01-09")
        conflict, = _with(self.read(rx, position=1), "pack_set")
        self.assertTrue(conflict["hold"])
        self.assertIn("schedule_mismatch", conflict["reasons"])
        valid, = self.read(rx, position=2)["items"]
        self.assertEqual((valid["reasons"], valid["hold"]), (["pack_set"], False))

    def test_conflicting_pack_time_does_not_drop_the_linked_discharge_instruction(self):
        rx = self.issue(_drug(), _drug(2))
        seen = self.observe(rx, timing="evening")
        header = self.header(discharged_on="2027-01-04")
        self.medicine(header, rx, observation_id=seen["observation_id"], observation_version=seen["version"])
        check, pack = self.read(rx)["items"]
        self.assertIn("timing_mismatch", check["reasons"])
        self.assertEqual((check["destination"], check["positions"], check["timing"], check["hold"]),
                         ("discharge", [1], None, True))
        self.assertIn("timing_mismatch", pack["reasons"])
        self.assertEqual((pack["destination"], pack["positions"], pack["timing"], pack["hold"]),
                         ("home-observations", [1], None, True))

    def test_observation_only_timing_conflict_keeps_both_discharge_and_hospital_checks(self):
        rx = self.issue(_drug(), _drug(2))
        self.absence("2027-01-02", "2027-01-04")
        seen = self.observe(rx, timing="evening")
        header = self.header(discharged_on="2027-01-04")
        self.medicine(header, observation_id=seen["observation_id"], observation_version=seen["version"])
        result = self.read(rx)
        check, = _with(result, "discharged")
        stay, = _with(result, "hospital")
        self.assertIn("timing_mismatch", check["reasons"])
        for item in (check, stay):
            self.assertEqual((item["positions"], item["timing"], item["hold"]), ([1], None, True))
        self.assertFalse(self.read(rx, position=2)["items"])

    def test_shared_pack_keeps_matching_slots_separate_from_conflicts(self):
        rx = self.issue(_drug(), _drug(2, timings=["morning", "evening"], per_day=2, amount="2"))
        self.absence("2027-01-02", "2027-01-04")
        seen = self.observe(rx, positions=(1, 2), timing="evening")
        header = self.header(discharged_on="2027-01-04")
        self.medicine(header, observation_id=seen["observation_id"], observation_version=seen["version"])
        result = self.read(rx)
        self.assertEqual(_with(result, "timing_mismatch")[0]["positions"], [1])
        for reason in ("discharged", "hospital"):
            self.assertEqual([(r["positions"], r["timing"]) for r in _with(result, reason)],
                             [([1], None), ([2], "evening")])

    def test_old_pack_still_requires_review_after_the_prescription_time_is_corrected(self):
        rx = self.issue(_drug())
        self.observe(rx, starts_on="2027-01-16", ends_on="2027-01-16")
        self.assertTrue(_with(self.read(rx), "pack_set")[0]["hold"])
        key = rx["prescription_id"]
        changes = {"lines": [_drug(timings=["evening"])], "prep_groups": [], "mixes": []}
        edited = prescriptions.update(self.db, key, changes, expected_version=rx["version"], actor=self.actor)
        confirmed = prescriptions.confirm_periods(self.db, key, expected_version=edited["version"],
                                                  actor=self.actor, registry=kit.REGISTRY)
        pack, = self.read(confirmed)["items"]
        self.assertIn("pack_set", pack["reasons"])
        self.assertIn("evidence_changed", pack["reasons"])
        self.assertEqual((pack["scope"], pack["hold"], pack["timing"]), ("unknown", True, None))

    def test_standalone_pack_conflict_is_held_only_for_its_linked_drug_and_dates(self):
        rx = self.issue(_drug(), _drug(2, timings=["evening"]), _drug(3))
        before = self.read(rx, position=1)
        seen = self.observe(rx, positions=(1, 2), timing="evening", starts_on="2027-01-16", ends_on="2027-01-16")
        result = self.read(rx)
        conflict, = _with(result, "timing_mismatch")
        self.assertEqual((conflict["scope"], conflict["positions"], conflict["timing"], conflict["hold"]),
                         ("linked", [1], None, True))
        self.assertIn("pack_set", conflict["reasons"])
        matching, = self.read(rx, position=2)["items"]
        self.assertEqual((matching["positions"], matching["timing"], matching["hold"]), ([2], "evening", True))
        self.assertNotIn("timing_mismatch", matching["reasons"])
        self.assertFalse(self.read(rx, through="2027-01-15")["items"])
        self.assertFalse(self.read(rx, position=3)["items"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, position=1, revision=before["revision"])
        self.observe(rx, previous=seen, starts_on="2027-01-16", ends_on="2027-01-16")
        corrected, = self.read(rx)["items"]
        self.assertTrue(corrected["hold"])
        self.assertNotIn("timing_mismatch", corrected["reasons"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=result["revision"])

    def test_unrelated_timing_and_later_start_are_outside_the_review(self):
        schedule = {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
                    "targets": [{"scope": "line", "number": 1}], "starts_on": "2027-01-06",
                    "ends_on": "2027-01-15", "timings": ["morning"],
                    "value": {"pattern": "daily", "start_basis": "specified_date"}}
        rx = self.issue(_drug(timings=["morning", "evening"], per_day=2, amount="2"), instructions=[schedule])
        self.absence("2027-01-04", "2027-01-04")
        seen = self.observe(rx, timing="morning")
        reader, linked, calls = self.post_reader()
        self.medicine(linked("2027-01-03", 7), observation_id=seen["observation_id"],
                      observation_version=seen["version"])
        calls.clear()
        row, = self.read(rx, care_events=reader)["items"]
        self.assertEqual((row["timing"], row["positions"]), ("evening", [1]))
        self.assertEqual(calls, [])

    def test_new_instruction_new_target_and_moved_absence_expire_the_old_review(self):
        rx = self.issue(_drug(), _drug(2))
        stay = self.absence("2027-01-03")
        header = self.header(discharged_on="2027-01-12")
        first = self.medicine(header, rx, instruction="合成初版")
        a = self.read(rx)
        second = self.medicine(header, rx, previous=first, instruction="合成訂正")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=a["revision"])
        b = self.read(rx)
        self.assertEqual(_with(b, "discharged")[0]["reference"]["version"], 2)
        self.medicine(header, rx, 2, previous=second)
        c = self.read(rx)
        self.assertNotEqual(c["revision"], b["revision"])
        self.assertEqual(_with(c, "discharged")[0]["positions"], [2])
        absences.update(self.db, stay["absence_id"], {"started_on": "2027-01-02"},
                        expected_version=stay["version"], actor=self.actor)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=c["revision"])
        key = rx["prescription_id"]
        updated = prescriptions.update(self.db, key, {"note": "合成訂正"}, actor=self.actor, expected_version=rx["version"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx)
        stale, = _with(self.read(updated), "evidence_changed")
        self.assertEqual(stale["scope"], "unknown")
        prescriptions.void(self.db, key, "entry_error", "", expected_version=updated["version"], actor=self.actor)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(updated)

    def test_later_boundary_editions_expire_an_unchanged_hospital_projection(self):
        rx = self.issue(_drug(), _drug(2))
        self.absence("2027-01-08", "2027-01-25")
        header = self.header(discharged_on="2027-01-25")
        first = self.medicine(header, rx, instruction="合成初版")
        params = {"through": "2027-01-16"}
        before = self.read(rx, **params)
        stay, = before["items"]
        self.assertEqual(stay["positions"], [1])
        self.assertIn("hospital", stay["reasons"])
        self.medicine(header, rx, previous=first, instruction="合成訂正")
        self.assertEqual(self.read(rx, **params)["items"], before["items"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=before["revision"], **params)
        after = self.read(rx, **params)
        self.header(header, discharged_on="2027-01-25", support="合成訂正")
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=after["revision"], **params)

    def test_legacy_unconfirmed_or_unlinked_never_infers_dates(self):
        rx = historical(self.db, {"patient_id": self.patient, "issued_on": "2027-01-01",
                                 "lines": [{"drug_name": "合成旧薬", "days": 5}]}, actor=self.actor)
        self.header(received_on="2027-01-04", document="合成資料", document_version=1)
        result = self.read(rx, through="")
        self.assertTrue(_with(result, "previous_period_unknown"))
        self.assertTrue(_with(result, "previous_start_unknown"))
        self.assertTrue(_with(result, "previous_end_unknown"))
        self.assertTrue(_with(result, "proposed_end_unknown"))
        missing, = _with(result, "discharge_date_unknown")
        self.assertEqual((missing["starts_on"], missing["ends_on"], missing["scope"]), (None, None, "unknown"))
        self.assertNotIn(rx["issued_on"], json.dumps(result))

    def test_legacy_known_boundary_is_kept_when_only_one_end_is_missing(self):
        rx = historical(self.db, {"patient_id": self.patient, "issued_on": "2027-01-01", "lines": [
            {"drug_name": "合成開始のみ", "started_on": "2027-01-08"},
            {"drug_name": "合成終了のみ", "ended_on": "2027-01-11"},
        ]}, actor=self.actor)
        self.absence("2027-01-07", "2027-01-07")
        result = self.read(rx)
        self.assertEqual(_with(result, "previous_end_unknown")[0]["positions"], [1])
        self.assertEqual(_with(result, "previous_start_unknown")[0]["positions"], [2])
        self.assertEqual(_with(result, "hospital")[0]["positions"], [2])

    def test_saved_position_with_a_gap_is_not_a_display_number(self):
        rx = self.issue(_drug(), _drug(2))
        self.db.execute("UPDATE pharmacy_prescription_lines SET position=7 WHERE prescription_id=? AND position=2",
                        (rx["prescription_id"],))
        header = self.header(discharged_on="2027-01-10")
        self.medicine(header, rx, position=7)
        item, = self.read(rx, position="7")["items"]
        self.assertEqual(item["positions"], [7])
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(rx, position=2)

    def test_http_query_with_both_editions_and_a_revision_and_existing_reads(self):
        from local_chat_homecare import _read_params

        route = "pharmacy/discharge"
        rx = self.issue(_drug())
        other = self.issue(_drug(), institution="合成転院先")
        query = (f"patient={self.patient}&prescription={rx['prescription_id']}&version={rx['version']}"
                 f"&part=care-transitions&position=1&current={other['prescription_id']}&current_version={other['version']}")
        result = kit.homecare_api.read(self.db, route, _read_params(route, query), registry=kit.REGISTRY)
        self.assertTrue(_with(result, "proposed_end_unknown"))
        params = _read_params(route, query + "&revision=" + result["revision"])
        self.assertEqual(kit.homecare_api.read(self.db, route, params, registry=kit.REGISTRY), result)
        for fields in ("sources=1", "observations=1&version=1", "history=1", "post=1&version=1"):
            self.assertIn("patient", _read_params(route, "patient=1&" + fields))
        with self.assertRaisesRegex(ValueError, "bad_arguments"):
            _read_params(route, query + "&version=8")

    def test_only_a_selected_stored_position_names_its_drug(self):
        rx = self.issue(_drug(), _drug(2), _drug(3))
        self.assertNotIn("drug_name", self.read(rx))
        second = self.read(rx, position=2)
        self.assertEqual(second["drug_name"], "合成薬2")
        self.assertNotIn("合成薬1", json.dumps(second, ensure_ascii=False))
        self.assertNotIn("合成薬3", json.dumps(second, ensure_ascii=False))
        self.assertEqual(self.read(rx, position=2, revision=second["revision"]), second)
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, position=1, revision=second["revision"])
        with self.assertRaisesRegex(ValueError, "not_found"):
            self.read(rx, position=4)

    def test_patient_and_indirect_references_are_checked_before_disclosure(self):
        rx = self.issue(_drug())
        other = kit.patient(self.db, self.actor)["patient_id"]
        foreign = self.issue(_drug(), patient_id=other)
        kit.links.link(self.db, self.patient, 91, actor=self.actor)
        kit.links.link(self.db, other, 92, actor=self.actor)
        before = self.read(rx, allowed={91})
        self.save(patient_id=other, hospital="別患者の合成資料", discharged_on="2027-01-07")
        self.assertFalse(before["items"])
        self.assertEqual(self.read(rx, allowed={91}, revision=before["revision"]), before)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(rx, allowed={92})
        for fields in ({"prescription": foreign["prescription_id"]},
                       {"current": foreign["prescription_id"], "current_version": foreign["version"]}):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                self.read(rx, allowed={91}, **fields)
            with self.assertRaisesRegex(ValueError, "not_found"):
                self.read(rx, **fields)
        for fields in ({"version": True}, {"through": "2027-02-29"}, {"through": "2026-12-31"},
                       {"current": 1}, {"position": "0"}, {"history": "1"}, {"part": "unknown"}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.read(rx, **fields)

    def test_lost_post_invalidates_without_exposing_a_quote_or_an_invisible_room(self):
        rx = self.issue(_drug())
        calls = []

        def posts(patient, pairs):
            self.assertEqual((patient, pairs), (self.patient, [(23, 42)]))
            calls.append(patient)
            return {"state": "ok", "posts": [{"project_id": 23, "message_id": 42, "binding": "synthetic",
                                               "content_hash": "hash", "posted_at_ts": 1798359000, "text": "合成抜粋"}]}

        reader = SimpleNamespace(patient_posts=posts)
        self.header(discharged_on="2027-01-04", care_events=reader,
                    post={"kind": "post", "row_key": 23, "source_id": 42, "source_version": "synthetic:hash"})
        result = self.read(rx, care_events=reader)
        self.assertFalse(_with(result, "evidence_changed"))
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(rx, allowed=set(), care_events=reader)
        self.assertEqual(calls, [self.patient, self.patient])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=result["revision"])
        self.assertTrue(_with(self.read(rx), "evidence_changed"))
        for text in ("synthetic", "合成", "project_id", "row_key", "source_id"):
            self.assertNotIn(text, json.dumps(result, ensure_ascii=False))

    def post_reader(self):
        calls = []

        def posts(patient, pairs):
            self.assertEqual(patient, self.patient)
            calls.append(pairs)
            return {"state": "ok", "posts": [{"project_id": room, "message_id": ident, "binding": "synthetic",
                                               "content_hash": "hash", "posted_at_ts": 1798359000, "text": "合成"}
                                              for room, ident in pairs]}

        reader = SimpleNamespace(patient_posts=posts)

        def linked(day, ident):
            return self.header(discharged_on=day, care_events=reader,
                               post={"kind": "post", "row_key": 23, "source_id": ident,
                                     "source_version": "synthetic:hash"})

        return reader, linked, calls

    def test_posts_are_verified_only_for_relevant_dates_and_hospital_boundaries(self):
        rx = self.issue(_drug(), _drug(2))
        reader, linked, calls = self.post_reader()
        for day in range(1, 27):
            linked(f"2026-12-{day:02}", day)
        calls.clear()
        self.assertFalse(self.read(rx, care_events=reader)["items"])
        self.assertEqual(calls, [])
        on_other_line = linked("2027-01-10", 29)
        self.medicine(on_other_line, rx, 2)
        linked("2027-01-27", 27)
        self.absence("2027-01-08", "2027-01-25")
        boundary = linked("2027-01-25", 28)
        self.medicine(boundary, rx)
        calls.clear()
        params = {"through": "2027-01-16", "position": 1}
        result = self.read(rx, care_events=reader, **params)
        self.assertEqual(calls, [[(23, 28)]])
        self.assertEqual(_with(result, "hospital")[0]["positions"], [1])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=result["revision"], **params)

    def test_lost_post_expires_a_stale_line_even_without_a_hospital_boundary(self):
        rx = self.issue(_drug())
        reader, linked, calls = self.post_reader()
        header = linked("2027-01-04", 42)
        self.medicine(header, rx)
        self.header(header, discharged_on="2027-01-04", support="合成訂正", care_events=reader,
                    post={"kind": "post", "row_key": 23, "source_id": 42, "source_version": "synthetic:hash"})
        calls.clear()
        before = self.read(rx, care_events=reader)
        self.assertEqual(calls, [[(23, 42)]])
        self.assertTrue(_with(before, "evidence_changed"))
        self.assertEqual(before["items"], self.read(rx)["items"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=before["revision"])

    def test_an_inquiry_reply_expires_an_already_stale_line_independently(self):
        def inquiry(op, **fields):
            return api.write(self.db, "inquiry." + op, fields, actor=self.actor, staff_id=self.actor,
                             registry=kit.REGISTRY)["record"]

        rx = self.issue(_drug(), _drug(2))
        header = self.header(discharged_on="2027-01-04")
        draft = inquiry("save", values=dict(patient_id=self.patient, kind="inquiry", category="other",
                        target_drug="合成薬", content="合成の照会", rationale="合成根拠", channel="phone", to_whom="合成病棟"))
        ident = draft["inquiry_id"]
        asked = inquiry("send", id=ident, expected_version=1, sent_at="2026-12-20T10:00")
        self.medicine(header, rx, 1)
        self.medicine(header, rx, 2, state="inquiring", difference="合成の違い",
                      inquiry_id=ident, inquiry_version=asked["version"])
        self.header(header, discharged_on="2027-01-04", support="合成訂正")
        unrelated = self.read(rx, position=1)
        before = self.read(rx)
        self.assertEqual(len(_with(before, "evidence_changed")), 2)
        for version in (2, 3):
            inquiry("answer", id=ident, expected_version=version, answered_at="2026-12-21T10:00",
                    answer=f"合成回答{version}", answer_source="合成病棟", **({"reason": "合成訂正"} if version > 2 else {}))
            after = self.read(rx)
            self.assertEqual(after["items"], before["items"])
            with self.assertRaisesRegex(Conflict, "version_conflict"):
                self.read(rx, revision=before["revision"])
            self.assertEqual(self.read(rx, position=1, revision=unrelated["revision"]), unrelated)
            before = after
        self.assertNotIn("合成", json.dumps(after, ensure_ascii=False))

    def test_exclusion_and_its_target_are_evidence_without_an_admission_boundary(self):
        rx = self.issue(_drug(), _drug(2), _drug(3))
        header = self.header(discharged_on="2027-01-04")
        excluded = self.medicine(header, rx, state="excluded", reason="合成除外")
        before = self.read(rx)
        first = self.read(rx, position=1)
        other = self.read(rx, position=3)
        self.assertFalse(before["items"])
        self.medicine(header, rx, 2, previous=excluded, state="excluded", reason="合成訂正")
        self.assertEqual(self.read(rx)["items"], before["items"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=before["revision"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, position=1, revision=first["revision"])
        self.assertEqual(self.read(rx, position=3, revision=other["revision"]), other)

    def test_new_meeting_editions_are_not_masked_by_a_missing_post(self):
        rx = self.issue(_drug())
        with transaction(self.db):
            meeting = meetings.create_tx(self.db, kit.REGISTRY, self.patient,
                                         {"kind": "core.discharge_conference", "meeting_date": "2027-01-03"},
                                         actor=self.actor)
        reader, _, _ = self.post_reader()
        header = self.header(discharged_on="2027-01-04", care_events=reader,
                             meeting_id=meeting["meeting_id"], meeting_version=meeting["version"],
                             post={"kind": "post", "row_key": 23, "source_id": 42, "source_version": "synthetic:hash"})
        self.medicine(header, rx)
        before = self.read(rx)
        self.assertTrue(_with(before, "evidence_changed"))
        for version in (1, 2):
            with transaction(self.db):
                meetings.update_tx(self.db, kit.REGISTRY, meeting["meeting_id"], {"place": f"合成会場{version}"},
                                   expected_version=version, actor=self.actor)
            after = self.read(rx)
            self.assertEqual(after["items"], before["items"])
            with self.assertRaisesRegex(Conflict, "version_conflict"):
                self.read(rx, revision=before["revision"])
            before = after
        ordinary = api.read(self.db, "discharge", {"patient": self.patient}, registry=kit.REGISTRY)
        self.assertNotIn("current_meeting_version", json.dumps(ordinary))
        self.assertTrue(all(r["meeting_date"] is None for r in ordinary["items"]))

    def test_repeated_correction_to_a_retired_indirect_pack_expires_the_same_hold(self):
        rx = self.issue(_drug())
        fields = {"starts_on": "2027-01-29", "ends_on": "2027-01-29"}
        seen = self.observe(rx, **fields)
        self.medicine(self.header(discharged_on="2027-01-04"), observation_id=seen["observation_id"],
                      observation_version=seen["version"])
        corrected = self.observe(rx, previous=seen, **fields)
        before = self.read(rx)
        self.assertTrue(_with(before, "evidence_changed"))
        self.assertFalse(_with(before, "pack_set"))
        self.observe(rx, previous=corrected, cancelled=True)
        self.assertEqual(self.read(rx)["items"], before["items"])
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, revision=before["revision"])

    def test_excluded_indirect_links_are_scoped_before_batch_verification(self):
        rx = self.issue(_drug(), _drug(2))
        reader, linked, calls = self.post_reader()
        header = linked("2027-01-04", 42)
        seen = self.observe(rx, starts_on="2027-01-29", ends_on="2027-01-29")
        fields = {"state": "excluded", "reason": "合成除外", "care_events": reader,
                  "observation_id": seen["observation_id"], "observation_version": seen["version"]}
        row = self.medicine(header, **fields)

        def read_count():
            calls.clear()
            queries = []
            self.db.set_trace_callback(lambda sql: queries.append(sql.split()[0]))
            try:
                result = self.read(rx, position=1, care_events=reader)
            finally:
                self.db.set_trace_callback(None)
            self.assertEqual(calls, [[(23, 42)]])
            self.assertFalse(result["items"])
            return result, len(queries)

        before, count = read_count()
        self.medicine(header, previous=row, **(fields | {"reason": "合成訂正"}))
        with self.assertRaisesRegex(Conflict, "version_conflict"):
            self.read(rx, position=1, revision=before["revision"], care_events=reader)
        for _ in range(10):
            self.medicine(header, **fields)
        self.assertEqual(read_count()[1], count)
        calls.clear()
        self.assertFalse(self.read(rx, position=2, care_events=reader)["items"])
        self.assertEqual(calls, [])

    def test_stale_indirect_link_to_another_prescription_never_requests_its_post(self):
        rx = self.issue(_drug())
        other = self.issue(dict(_drug(2), rp_no=1), institution="合成転院先")
        reader, linked, calls = self.post_reader()
        seen = self.observe(other)
        self.medicine(linked("2027-01-04", 42), observation_id=seen["observation_id"],
                      observation_version=seen["version"])
        calls.clear()
        before = self.read(rx, care_events=reader)
        self.assertFalse(before["items"])
        edited = prescriptions.update(self.db, other["prescription_id"], {"note": "合成訂正"},
                                      expected_version=other["version"], actor=self.actor)
        after = self.read(rx, care_events=reader)
        self.assertEqual(calls, [])
        self.assertEqual(after, before)
        self.assertTrue(_with(self.read(edited, care_events=reader), "evidence_changed"))
        self.assertEqual(calls, [[(23, 42)]])
        calls.clear()
        self.observe(edited, previous=seen, cancelled=True)
        self.assertEqual(self.read(rx, care_events=reader), before)
        self.assertEqual(calls, [])

    def test_posts_require_a_target_in_its_own_window_even_when_all_lines_are_selected(self):
        rx = self.issue(_drug(), _drug(2, start="2027-02-01", end="2027-02-14"))
        reader, linked, calls = self.post_reader()
        for day in range(1, 27):
            self.medicine(linked(f"2027-01-{day:02}", day), rx, 2)
        calls.clear()
        self.assertFalse(self.read(rx, care_events=reader)["items"])
        self.assertFalse(self.read(rx, position=1, care_events=reader)["items"])
        self.assertEqual(calls, [])
        seen = self.observe(rx, positions=(2,), starts_on="2027-02-01", ends_on="2027-02-01")
        self.medicine(linked("2027-01-27", 27), observation_id=seen["observation_id"],
                      observation_version=seen["version"])
        self.medicine(linked("2027-02-01", 28), rx, 2)
        calls.clear()
        result = self.read(rx, through="2027-02-01", care_events=reader)
        self.assertEqual(calls, [[(23, 28)]])
        self.assertEqual(_with(result, "discharged")[0]["positions"], [2])

    def test_ordinary_discharge_still_reads_history_and_counts(self):
        rx = self.issue(_drug())
        header = self.header(discharged_on="2027-01-04")
        first = self.medicine(header, rx)
        self.medicine(header, rx, previous=first, state="excluded", reason="対象外")
        params = {"patient": self.patient}
        regular = api.read(self.db, "discharge", params, registry=kit.REGISTRY)
        self.assertEqual(regular["counts"], {"pending": 0, "unassigned": 0})
        self.assertEqual(len(regular["handoff_counts"]), 1)
        history = api.read(self.db, "discharge", dict(params, history=first["root_id"]), registry=kit.REGISTRY)
        self.assertEqual([item["version"] for item in history["history"]], [2, 1])
        self.assertEqual(self.read(rx)["items"], [])
