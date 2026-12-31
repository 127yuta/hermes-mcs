"""#1803 旧包の予定上の同包薬を、その薬の服用日だけに載せることを公開の読取り入口で確かめる合成試験。

毎日の薬Aを中止し、同じ一包の薬Bは週1回や休薬周期とする。Bの服用日だけ予定上の同包薬に残し、
日程を確かめられないときは黙って外さず未確認にする。Aの確定した対象と時点は消さず、
観察で明示した現物の同包とは区別する。
"""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode
import uuid

import homecare_api
import homecare_links
import homecare_testkit as kit
import homecare_visits
import local_chat_homecare
import pharmacy_api
import pharmacy_home_observations as home
import pharmacy_prescriptions
from rx_testkit import line

DAYS = [(date(2026, 1, 10) + timedelta(n)).isoformat() for n in range(14)]  # 2026-01-10は土曜
AM, PM = "morning", "evening"
WEEKLY_DAYS = {DAYS[0], DAYS[7]}
_WEEKLY = dict(pattern="weekdays", weekdays=["sat"], dose_days=2, calendar_days=14)
_CYCLE = dict(pattern="cycle", on_days=1, off_days=1, phase="on", calendar_days=14, dose_days=7)


def _key():
    return f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"


def _schedule(value, *numbers):
    return dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                targets=[{"scope": "line", "number": n} for n in numbers], timings=[PM],
                starts_on=DAYS[0], ends_on=DAYS[-1], value=value)


class CompanionDoseDaysTest(TestCase):
    def course(self, *instructions, a_timings=(PM,), b_days=2, b_prn=False, b_prn_end=DAYS[3], b_timings=(PM,),
               b_end=None, a_fields=None, b_fields=None):
        """A・Bを一包化して調剤した旧処方と、Aを初日の初回から中止する変更処方。"""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = self.db = kit.connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(db.close)
        self.actor, self.patient = kit.staff_and_patient(db)
        homecare_links.link(db, self.patient, 11, actor=self.actor)
        self.options = dict(registry=kit.REGISTRY, allowed={11},
                            actor_context=dict(resident=True, auth_method="session", staff_id=self.actor))
        self.visit = homecare_visits.create(db, kit.REGISTRY, dict(
            patient_id=self.patient, staff_id=self.actor, kind="pharmacy.home_visit", visit_date=DAYS[0]),
            actor=self.actor)
        lines = [line("合成薬A", 1, days=14, per_day=len(a_timings), timings=list(a_timings), started_on=DAYS[0],
                      drug_code="690000001"),
                 line("合成薬B", 2, days=b_days, per_day=1, timings=list(b_timings), started_on=DAYS[0],
                      ended_on=b_end, drug_code="690000002")]
        if b_prn:
            lines[1] = line("合成薬B", 2, form="2", usage="発熱時", days=None, times=3, per_day=None, timings=[PM],
                            started_on=DAYS[1], ended_on=b_prn_end, drug_code="690000002")
        lines[0].update(a_fields or {})
        lines[1].update(b_fields or {})
        old = self.create(dict(patient_id=self.patient, issued_on=DAYS[0], institution="合成医院", lines=lines,
                               prep_groups=[dict(kind="one_pack", group_no=1, positions=[1, 2], timings=[])],
                               **(dict(instructions=list(instructions)) if instructions else {})))
        key = old["prescription_id"]
        order = self.write("dispensing.create", prescription=key, expected_version=1)
        self.write("dispensing.step", id=order["order_id"], step="input", action="done",
                   expected_version=order["version"])
        targets = pharmacy_api.read(db, "home-observations", {"patient": str(self.patient)},
                                    registry=kit.REGISTRY)["targets"]
        self.targets = sorted(targets, key=lambda t: t["position"])
        self.a, self.b = [{k: t.get(k) for k in ("prescription_id", "prescription_version", "position",
                                                 "instruction_version")} for t in self.targets]
        stop = dict(previous=dict(prescription_id=key, version=1, position=1), relation="stop", starts_on=DAYS[0],
                    first_timing=a_timings[0], timings=[], evidence="prescription", confirmation="confirmed")
        self.change = self.create(dict(patient_id=self.patient, issued_on=DAYS[0], institution="合成変更医院",
                                       medication_changes=[stop],
                                       lines=[line("合成薬C", days=7, started_on=DAYS[0], drug_code="690000003")]))

    def create(self, values):
        digest = pharmacy_prescriptions.draft(self.db, values)["digest"]
        return pharmacy_prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)["record"]

    def observe(self, timing, place, *, members=None, count=1, supersedes=None, **values):
        place_kind = "box" if place == "施設" else "calendar"
        values = dict(patient_id=self.patient, visit_id=self.visit["visit_id"], visit_version=self.visit["version"],
                      place_kind=place_kind, place=place, timing=timing, starts_on=DAYS[0], ends_on=DAYS[-1],
                      result="set", source="direct", precision="minute", observed_at=DAYS[0] + "T10:00",
                      targets=[{k: t[k] for k in (*home._IDS, "digest")} for t in self.targets], **values)
        if members is not None:
            values["packet"] = dict(members=list(members), packets_per_dose=count, starts_on=DAYS[0], ends_on=DAYS[-1])
        request = dict(actor=self.actor, request_key=_key(), expected_version=0, values=values)
        if supersedes:
            request.update(supersedes=supersedes["observation_id"], expected_version=supersedes["version"],
                           reason="合成の訂正")
        return pharmacy_api.write(self.db, "home-observation.save", request, actor=self.actor, staff_id=self.actor,
                                  registry=kit.REGISTRY)["record"]

    def packets(self):
        """画面と同じGETの引数で読み、観察は1回でまとめて取得し、台帳へ書かないことも確かめる。"""
        route = "pharmacy/change-impact"
        query = urlencode(dict(patient=self.patient, prescription=self.change["prescription_id"], version=1,
                               part="packets"))
        params = local_chat_homecare._read_params(route, query)
        before = self.db.total_changes
        with patch.object(home, "_rows", wraps=home._rows) as rows:
            result = homecare_api.read(self.db, route, params, **self.options)
        self.assertEqual(rows.call_count, 1)
        self.assertEqual(self.db.total_changes, before)
        return result

    def companions(self, result):
        """時点ごとの予定上の同包薬。変更の対象は常にA。"""
        found = {}
        for slot in result["slots"]:
            change, = slot["changes"]
            self.assertEqual(change["target"], self.a)
            self.assertEqual(slot["target_lines"], [self.a])
            found[slot["day"], slot["timing"]] = change["planned_companions"]
        return found

    def expected(self, dose_days, timings=(PM,)):
        return {(day, t): [self.b] if t == PM and day in dose_days else [] for day in DAYS for t in timings}

    def test_weekly_and_cycle_companion_is_planned_only_on_its_dose_days(self):
        for value, b_days, dose_days in ((_WEEKLY, 2, WEEKLY_DAYS), (_CYCLE, 7, set(DAYS[::2]))):
            with self.subTest(pattern=value["pattern"]):
                self.course(_schedule(value, 2), b_days=b_days)
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(dose_days))
                self.assertEqual(result["pending"], [])
                self.assertEqual(result["scheduled_dose_count"], 14)

    def test_specific_dates_keep_only_the_listed_companion_days(self):
        selected = [DAYS[2], DAYS[8], DAYS[-1]]
        self.course(_schedule(dict(pattern="specific_dates", dates=selected, dose_days=3, calendar_days=14), 2), b_days=3)
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected(selected))
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["scheduled_dose_count"], 14)

    def test_morning_and_evening_stop_keeps_every_slot_of_the_daily_drug(self):
        self.course(_schedule(_WEEKLY, 2), a_timings=(AM, PM))
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected(WEEKLY_DAYS, (AM, PM)))
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["scheduled_dose_count"], 28)

    def test_a_shared_weekly_instruction_limits_both_drugs_to_the_same_days(self):
        self.course(_schedule(_WEEKLY, 1, 2))
        result = self.packets()
        self.assertEqual(self.companions(result), {(day, PM): [self.b] for day in sorted(WEEKLY_DAYS)})
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["scheduled_dose_count"], 2)

    def test_unverified_companion_days_are_reported_without_dropping_the_daily_drug(self):
        # 開始相が不明な周期は、Bがどの日に同じ包へ入るかを決められない。
        self.course(_schedule(dict(_CYCLE, phase="unknown"), 2), a_timings=(AM, PM), b_days=7)
        self.observe(AM, "施設", members=[self.a])
        self.observe(PM, "自宅", members=[self.a])
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected(set(), (AM, PM)))
        self.assertEqual(result["candidate_packet_count"], 28)
        self.assertEqual(result["confirmed_slot_count"], 28)
        self.assertEqual({item["reason"] for item in result["pending"]}, {"schedule_unknown"})
        self.assertEqual([(item["day"], item["timing"]) for item in result["pending"]], [(day, PM) for day in DAYS])
        self.assertTrue(all(item["target"] == self.a and len(item["observations"]) == 1
                            for item in result["pending"]))
        self.assertIsNone(result["scheduled_dose_count"])
        self.assertFalse(result["complete"])

    def test_notes_are_checked_against_the_old_drug_without_erasing_physical_evidence(self):
        for note, known in (("毎日朝食後に1錠服用", False), ("毎日夕食後に1錠服用", True),
                            ("1/15まで服用", False), ("1/23まで服用", True),
                            ("1/10から7日間", False), ("7日間は服用", False), ("薬局は7日間休み", True),
                            ("7日間のみ服用", False), ("7日間だけ服用", False),
                            ("毎朝食後", False), ("毎夕食後", True), ("毎朝食後に血圧測定", True),
                            ("朝食前・朝食後に血圧測定", True), ("夕食前か夕食後", False)):
            with self.subTest(note=note):
                self.course(b_days=14, b_fields={"comment": note})
                self.observe(PM, "自宅", members=[self.a, self.b])
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(DAYS if known else ()))
                self.assertEqual(result["candidate_packet_count"], 14)
                self.assertEqual(result["confirmed_copacked_lines"], [self.b])
                self.assertEqual(result["scheduled_dose_count"], 14 if known else None)
                self.assertEqual([(p["day"], p["timing"], p["target"], p["reason"]) for p in result["pending"]],
                                 [] if known else [(day, PM, self.a, "schedule_unknown") for day in DAYS])

    def test_changed_drug_with_a_timing_conflict_keeps_the_observation_as_unconfirmed(self):
        self.course(a_fields={"comment": "毎日朝食後に1錠服用"}, b_days=14)
        observed = self.observe(PM, "施設", members=[self.a, self.b])
        result = self.packets()
        self.assertEqual(result["slots"], [])
        self.assertIsNone(result["scheduled_dose_count"])
        self.assertIsNone(result["candidate_packet_count"])
        pending, = result["pending"]
        self.assertEqual((pending["reason"], pending["target"], pending["timing"]),
                         ("schedule_unknown", self.a, PM))
        saved, = pending["observations"]
        self.assertEqual(saved["observation_id"], observed["observation_id"])

    def test_daily_companion_must_agree_on_frequency_and_dose_days(self):
        for details, confirmed in (({"per_day": 2}, False), ({"dose_days": 2}, False),
                                   ({"per_day": 1, "dose_days": 14}, True)):
            with self.subTest(details=details):
                self.course(_schedule(dict(pattern="daily", **details), 2), a_timings=(AM, PM), b_days=14)
                self.observe(AM, "施設", members=[self.a])
                self.observe(PM, "自宅", members=[self.a])
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(DAYS if confirmed else (), (AM, PM)))
                self.assertEqual(result["candidate_packet_count"], 28)
                self.assertEqual(result["scheduled_dose_count"], 28 if confirmed else None)
                self.assertEqual([(p["day"], p["timing"], p["reason"]) for p in result["pending"]],
                                 [] if confirmed else [(day, PM, "schedule_unknown") for day in DAYS])

    def test_companion_starts_at_the_first_day_of_its_own_calendar_window(self):
        # 1/30から14日間を遡れば1/17から。1/10も土曜だが、Bの指示の開始前。
        rule = dict(_schedule(_WEEKLY, 2), ends_on="2026-01-30")
        del rule["starts_on"]
        self.course(rule)
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected({DAYS[7]}))
        self.assertEqual(result["scheduled_dose_count"], 14)
        self.assertEqual(result["pending"], [])

    def test_separate_companion_periods_do_not_lose_known_days_or_fill_gaps(self):
        daily = _schedule(dict(pattern="daily"), 2)
        for start in (7, 9):
            with self.subTest(start=start):
                self.course(dict(daily, ends_on=DAYS[6]), dict(daily, starts_on=DAYS[start]), b_days=14)
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(DAYS[:7] + DAYS[start:]))
                self.assertEqual(result["scheduled_dose_count"], 14)
                self.assertEqual(result["pending"], [])

    def test_conflicting_companion_instruction_only_holds_the_overlapping_evenings(self):
        daily = _schedule(dict(pattern="daily"), 2)
        uncertain = dict(daily, starts_on=DAYS[2], ends_on=DAYS[3], status="unknown")
        del uncertain["value"]
        for rules in ((daily, uncertain), (uncertain,)):
            with self.subTest(confirmed=len(rules) == 2):
                self.course(*rules, a_timings=(AM, PM), b_days=14)
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(DAYS[:2] + DAYS[4:], (AM, PM)))
                self.assertEqual([(row["day"], row["timing"], row["reason"]) for row in result["pending"]],
                                 [(day, PM, "schedule_unknown") for day in DAYS[2:4]])
                self.assertIsNone(result["scheduled_dose_count"])

    def test_unconfirmed_prn_companion_is_limited_to_the_recorded_period(self):
        self.course(a_timings=(AM, PM), b_prn=True)
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected((), (AM, PM)))
        self.assertEqual([(row["day"], row["timing"], row["reason"]) for row in result["pending"]],
                         [(day, PM, "schedule_unknown") for day in DAYS[1:4]])

    def test_prn_instruction_starts_on_its_own_date_not_the_issue_date(self):
        rule = _schedule(dict(pattern="prn_conditional", condition="発熱時"), 2)
        self.course(dict(rule, starts_on=DAYS[2], ends_on=DAYS[3]), b_prn=True)
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected(()))
        self.assertEqual([(row["day"], row["reason"]) for row in result["pending"]],
                         [(day, "schedule_unknown") for day in DAYS[2:4]])

    def test_prn_without_an_entered_end_observes_the_instruction_window(self):
        steps = [dict(starts_on=DAYS[i], ends_on=DAYS[i + 1], days=2,
                      quantity=dict(amount=amount, unit="錠", basis="product", meaning="single"))
                 for i, amount in ((2, "2"), (4, "1"))]
        for value, span in ((dict(pattern="prn_conditional", condition="発熱時", calendar_days=2), 2),
                            (dict(_CYCLE, calendar_days=2, dose_days=1), 2),
                            (dict(pattern="titration", direction="decrease", steps=steps), 4),
                            (dict(pattern="titration", direction="decrease", steps=steps, calendar_days=7), 7)):
            with self.subTest(pattern=value["pattern"], span=span):
                rule = dict(_schedule(value, 2), starts_on=DAYS[2])
                del rule["ends_on"]
                self.course(rule, b_prn=True, b_prn_end=None)
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(()))
                self.assertEqual([(row["day"], row["reason"]) for row in result["pending"]],
                                 [(day, "schedule_unknown") for day in DAYS[2:2 + span]])

    def test_titration_without_instruction_dates_covers_the_remaining_calendar_days(self):
        steps = [dict(starts_on=DAYS[i], ends_on=DAYS[i + 1], days=2,
                      quantity=dict(amount=amount, unit="錠", basis="product", meaning="single"))
                 for i, amount in ((1, "2"), (3, "1"))]
        rule = _schedule(dict(pattern="titration", direction="decrease", steps=steps, calendar_days=7), 2)
        del rule["starts_on"], rule["ends_on"]
        self.course(rule, b_prn=True, b_prn_end=None)
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected(()))
        self.assertEqual([(row["day"], row["reason"]) for row in result["pending"]],
                         [(day, "schedule_unknown") for day in DAYS[1:8]])

    def test_an_unconfirmed_exception_uses_the_line_only_for_its_missing_dates(self):
        for interval, held in (({}, DAYS[1:4]), ({"starts_on": DAYS[1]}, DAYS[1:4]),
                               ({"ends_on": DAYS[3]}, DAYS[1:4]), ({"starts_on": DAYS[0]}, DAYS[:4]),
                               ({"ends_on": DAYS[6]}, DAYS[1:7])):
            with self.subTest(interval=interval):
                rule = dict(kind="schedule", status="unknown", origin={"kind": "manual"}, timings=[PM],
                            targets=[{"scope": "line", "number": 2}], **interval)
                self.course(rule, b_prn=True)
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(()))
                self.assertEqual([(r["day"], r["timing"], r["reason"]) for r in result["pending"]],
                                 [(d, PM, "schedule_unknown") for d in held])
                self.assertIsNone(result["scheduled_dose_count"])

    def test_titration_end_uses_the_instruction_then_the_recorded_line(self):
        for first, last, days, expected_days in (
            (None, None, None, 7), (0, None, None, 7), (0, None, 4, 7),
            (None, 3, None, 4), (0, 3, None, 4),
        ):
            with self.subTest(first=first, last=last, calendar=days):
                steps = [dict(starts_on=DAYS[i], ends_on=DAYS[i + 1], days=2,
                              quantity=dict(amount=amount, unit="錠", basis="product", meaning="single"))
                         for i, amount in ((0, "2"), (2, "1"))]
                rule = _schedule(dict(pattern="titration", direction="decrease", steps=steps), 2)
                if first is None:
                    del rule["starts_on"]
                if last is None:
                    del rule["ends_on"]
                else:
                    rule["ends_on"] = DAYS[last]
                if days:
                    rule["value"]["calendar_days"] = days
                self.course(rule, b_days=7, b_end=DAYS[6])
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(()))
                self.assertEqual([(r["day"], r["timing"], r["reason"]) for r in result["pending"]],
                                 [(d, PM, "schedule_unknown") for d in DAYS[:expected_days]])
                self.assertIsNone(result["scheduled_dose_count"])

    def test_an_evening_instruction_cannot_end_morning_checks_on_an_untimed_line(self):
        rule = dict(_schedule(dict(pattern="daily"), 2), ends_on=DAYS[1])
        self.course(rule, b_days=14, a_timings=(AM, PM), b_timings=())
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected((), (AM, PM)))
        self.assertCountEqual([(row["day"], row["timing"], row["reason"]) for row in result["pending"]],
                              [(day, AM, "schedule_unknown") for day in DAYS]
                              + [(day, PM, "schedule_unknown") for day in DAYS[:2]])

    def test_impossible_weekday_count_cannot_rule_out_a_later_companion(self):
        # 土曜を2回指定しているが、先頭4日には土曜が1日しかない。
        rule = _schedule(dict(_WEEKLY, calendar_days=4), 2)
        del rule["ends_on"]
        self.course(rule, b_days=2)
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected(()))
        self.assertEqual([(row["day"], row["reason"]) for row in result["pending"]],
                         [(day, "schedule_unknown") for day in DAYS])

    def test_explicit_calendar_or_stages_limit_the_unknown_companion_days(self):
        steps = [dict(starts_on=DAYS[i], ends_on=DAYS[i + 1], days=2,
                      quantity=dict(amount=amount, unit="錠", basis="product", meaning="single"))
                 for i, amount in ((0, "2"), (2, "1"))]
        for value in (dict(pattern="every_other_day", calendar_days=4),
                      dict(pattern="cycle", on_days=1, off_days=1, phase="unknown", calendar_days=4),
                      dict(pattern="titration", direction="decrease", steps=steps)):
            with self.subTest(value=value):
                rule = _schedule(value, 2)
                del rule["ends_on"]
                self.course(rule, b_days=2)
                result = self.packets()
                self.assertEqual(self.companions(result), self.expected(()))
                self.assertEqual([(row["day"], row["timing"], row["reason"]) for row in result["pending"]],
                                 [(day, PM, "schedule_unknown") for day in DAYS[:4]])
                self.assertIsNone(result["scheduled_dose_count"])

    def test_unknown_phase_uses_a_calendar_window_without_assigning_the_first_dose(self):
        steps = [dict(quantity=dict(amount=a, unit="錠", basis="product", meaning="single")) for a in ("2", "1")]
        for details in (dict(pattern="cycle", on_days=1, off_days=1, phase="unknown"),
                        dict(pattern="cycle", on_days=1, off_days=1, phase="on"),
                        dict(pattern="alternating", steps=steps),
                        dict(pattern="titration", direction="decrease", steps=[dict(s, days=2) for s in steps]),
                        dict(pattern="prn_conditional", condition="発熱時")):
            for unanchored in (False, True):
                with self.subTest(details=details, unanchored=unanchored):
                    rule = _schedule(dict(details, calendar_days=4), 2)
                    del rule["starts_on"]
                    if unanchored:
                        rule["value"]["start_basis"] = "unknown"
                    prn = details["pattern"] == "prn_conditional"
                    self.course(rule, b_prn=prn, b_prn_end=None)
                    self.observe(PM, "自宅", members=[self.a])
                    result = self.packets()
                    held = DAYS[int(prn):] if unanchored else DAYS[-4:]
                    self.assertEqual(self.companions(result), self.expected(()))
                    self.assertEqual([(r["day"], r["timing"], r["reason"]) for r in result["pending"]],
                                     [(d, PM, "schedule_unknown") for d in held])
                    self.assertEqual(result["candidate_packet_count"], 14)
                    self.assertIsNone(result["scheduled_dose_count"])

    def test_titration_calendar_cannot_erase_earlier_recorded_steps(self):
        steps = [dict(starts_on=DAYS[i], ends_on=DAYS[i + 1], days=2,
                      quantity=dict(amount=amount, unit="錠", basis="product", meaning="single"))
                 for i, amount in ((0, "2"), (2, "1"))]
        for prn in (False, True):
            for days, unanchored in ((None, False), (4, False), (4, True)):
                with self.subTest(prn=prn, calendar=days, unanchored=unanchored):
                    rule = _schedule(dict(pattern="titration", direction="decrease", steps=steps), 2)
                    if days:
                        rule["value"]["calendar_days"] = days
                    del rule["starts_on"]
                    if unanchored:
                        rule["value"]["start_basis"] = "unknown"
                    # 頓服の行の開始日は1/11。指示に残る1/10の分も照合する。
                    self.course(rule, b_prn=prn, b_prn_end=None)
                    self.observe(PM, "自宅", members=[self.a])
                    result = self.packets()
                    self.assertEqual(self.companions(result), self.expected(()))
                    self.assertEqual([(r["day"], r["timing"], r["reason"]) for r in result["pending"]],
                                     [(d, PM, "schedule_unknown") for d in DAYS])
                    self.assertIsNone(result["scheduled_dose_count"])

    def test_ambiguous_duration_does_not_end_at_the_unverified_line_count(self):
        rule = _schedule(dict(pattern="daily", dose_days=14), 2)
        del rule["ends_on"]
        self.course(rule, b_days=2)
        result = self.packets()
        self.assertEqual(self.companions(result), self.expected(()))
        self.assertEqual([(row["day"], row["reason"]) for row in result["pending"]],
                         [(day, "schedule_unknown") for day in DAYS])
        self.assertIsNone(result["scheduled_dose_count"])

    def test_observed_members_stay_separate_from_the_planned_companion(self):
        self.course(_schedule(_WEEKLY, 2))
        planned = self.expected(WEEKLY_DAYS)
        seen = self.observe(PM, "自宅", members=[self.a, self.b])
        result = self.packets()
        self.assertEqual(self.companions(result), planned)  # 現物にBがあっても休薬日の予定へ足さない
        self.assertEqual(result["confirmed_copacked_lines"], [self.b])
        self.observe(PM, "自宅", members=[self.a], supersedes=seen)
        result = self.packets()
        self.assertEqual(self.companions(result), planned)  # 現物にBがなくても服用日の予定から外さない
        self.assertEqual(result["confirmed_copacked_lines"], [])
        self.assertEqual(result["candidate_packet_count"], 14)

    def test_correcting_one_place_and_timing_leaves_the_other_and_the_plan_unchanged(self):
        self.course(_schedule(_WEEKLY, 2), a_timings=(AM, PM))
        facility = self.observe(AM, "施設", members=[self.a])
        at_home = self.observe(PM, "自宅", members=[self.a, self.b])
        planned = self.expected(WEEKLY_DAYS, (AM, PM))

        def evidence(result):
            return {(place["place"], row["timing"], row["observation_id"], row["version"], row["day"])
                    for place in result["places"] for row in place["candidates"]}

        def rows(seen, place, timing):
            return {(place, timing, seen["observation_id"], seen["version"], day) for day in DAYS}

        first = self.packets()
        self.assertEqual(self.companions(first), planned)
        self.assertEqual(first["candidate_packet_count"], 28)
        self.assertEqual(evidence(first), rows(facility, "施設", AM) | rows(at_home, "自宅", PM))

        doubled = self.observe(PM, "自宅", members=[self.a, self.b], count=2, supersedes=at_home)
        second = self.packets()
        self.assertEqual(self.companions(second), planned)
        self.assertEqual(second["candidate_packet_count"], 42)
        self.assertEqual(evidence(second), rows(facility, "施設", AM) | rows(doubled, "自宅", PM))

        self.observe(PM, "自宅", supersedes=doubled, packet=None)
        third = self.packets()
        self.assertEqual(self.companions(third), planned)
        self.assertEqual(third["scheduled_dose_count"], 28)
        self.assertEqual(third["candidate_packet_count"], 14)
        self.assertEqual(evidence(third), rows(facility, "施設", AM))
        self.assertEqual(third["confirmed_copacked_lines"], [])
        self.assertEqual({row["timing"] for row in third["unconfirmed"]}, {PM})
