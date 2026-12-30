"""合成台帳で回答の確認から処方訂正の監査までを通す。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import homecare_api
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
from rx_testkit import line
from test_pharmacy_medication_changes import _World
from test_pharmacy_onetime_store import EVENING_APART, _lines


class SplitReview(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = kit.connect(Path(folder.name) / "ledger.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        self.clerk = kit.staff(self.db, self.actor)["staff_id"]
        self.lines = [line("合成薬" + name, days=28, started_on="2026-12-01", ended_on="2026-12-28")
                      for name in "ABCD"]
        self.rx = self.create(self.patient)
        self.base = dict(id=self.rx["prescription_id"], expected_version=1)
        self.answer = self.inquiry(self.rx)
        self.spec = dict(inquiry_id=self.answer["inquiry_id"], expected_version=self.answer["version"],
                         days_by_line=[dict(position=2, days=21)])

    def create(self, patient, **extra):
        return prescriptions.create(self.db, dict(patient_id=patient, issued_on="2026-12-01",
                                                  lines=self.lines, **extra), actor=self.actor)

    def write(self, op, *, staff=None, session=True, allowed=None, **body):
        staff = staff or self.actor
        ctx = dict(staff_id=staff if session else None, auth_method="session" if session else "none", resident=session)
        if op != "prescription.preview":
            body.setdefault("actor", staff)
        return homecare_api.write(self.db, "pharmacy/" + op, body, registry=kit.REGISTRY,
                                  allowed=allowed, actor_context=ctx)

    def inquiry(self, rx, *, answer=True):
        values = dict(patient_id=rx["patient_id"], prescription_id=rx["prescription_id"], kind="proposal",
                      category="residual", target_drug="合成薬B", content="合成の照会", rationale="合成の理由",
                      to_whom="合成医", channel="phone")
        draft = self.write("inquiry.save", values=values)["record"]
        sent = self.write("inquiry.send", id=draft["inquiry_id"], expected_version=draft["version"],
                          sent_at="2026-12-01T08:00")["record"]
        return self.reply(sent) if answer else sent

    def reply(self, row, **fields):
        return self.write("inquiry.answer", staff=self.clerk, id=row["inquiry_id"], expected_version=row["version"],
                          answered_at="2026-12-01T09:00", answer="合成の回答。別の数字は14。", answer_source="合成医",
                          **fields)["record"]

    def preview(self, **spec):
        return self.write("prescription.preview", **self.base, rp_split_preview=self.spec | spec)["rp_split"]

    def select(self, **extra):
        values = dict(patient_id=self.patient, issued_on="2026-12-01", lines=self.lines, **extra)
        rx = prescriptions.create(self.db, values, actor=self.actor,
                                  expected_digest=prescriptions.draft(self.db, values)["digest"])
        self.base["id"] = rx["prescription_id"]
        self.spec["inquiry_id"] = self.inquiry(rx)["inquiry_id"]
        return rx

    def prepared(self, **extra):
        result = self.preview()
        self.assertIsNone(result["error"])
        values = {k: result["plan"][k] for k in ("lines", "prep_groups", "mixes")}
        body = dict(self.base, values=values | extra, rp_split=self.spec)
        return dict(body, expected_digest=self.write("prescription.preview", **body)["digest"])

    def test_only_selected_drug_moves_and_audit_maps_all_rows(self):
        before = self.db.total_changes
        body = self.prepared()
        self.assertEqual(self.db.total_changes, before)
        saved = self.write("prescription.update", **body)["record"]
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["lines"][:3], [self.rx["lines"][i] for i in (0, 2, 3)])
        self.assertEqual(saved["lines"][3], dict(self.rx["lines"][1], rp_no=2, days=21, ended_on=None))
        event, = self.db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.update'")
        proof = json.loads(event[0])["rp_split"]
        self.assertEqual(proof["expected_version"], self.answer["version"])
        self.assertEqual([(t["old_rp"], t["old_line"], t["rp_no"], t["line_no"]) for t in proof["trace"]],
                         [(1, 1, 1, 1), (1, 2, 2, 4), (1, 3, 1, 2), (1, 4, 1, 3)])
        self.assertEqual(tuple(self.db.execute("SELECT status,version FROM pharmacy_inquiries").fetchone()),
                         ("sent", self.answer["version"]))
        self.assertEqual(self.preview()["error"], "version_conflict")
        self.base["expected_version"] = 2
        self.assertEqual(self.preview()["error"], "version_conflict")

    def test_changed_answer_including_digest_replay_writes_nothing(self):
        body = self.prepared()
        newer = self.reply(self.answer, reason="合成の訂正")
        before = self.db.total_changes
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            self.write("prescription.update", **body)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.update", **dict(body, rp_split=dict(self.spec, expected_version=newer["version"])))
        self.assertEqual(self.db.total_changes, before)

    def test_only_session_pharmacist_and_exact_correction(self):
        body = self.prepared()
        before = self.db.total_changes
        for auth in [dict(staff=self.clerk), dict(session=False), dict(actor=self.clerk), dict(allowed=set())]:
            with self.assertRaises(ValueError):
                self.write("prescription.preview", **self.base, rp_split_preview=self.spec, **auth)
            with self.assertRaises(ValueError):
                self.write("prescription.update", **body, **auth)
        for change in ("drop", "swap", "days", "header", "digest", "omit"):
            altered = deepcopy(body)
            rows = altered["values"]["lines"]
            if change == "drop":
                rows.pop(1)
            elif change == "swap":
                rows[0], rows[1] = rows[1], rows[0]
            elif change == "days":
                rows[-1]["days"] = 20
            elif change == "header":
                altered["values"]["note"] = "合成の別編集"
            elif change == "digest":
                del altered["expected_digest"]
            else:
                del altered["rp_split"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.write("prescription.update", **altered)
        self.assertEqual(self.db.total_changes, before)

    def test_wrong_answer_and_invalid_targets(self):
        other = kit.patient(self.db, self.actor)["patient_id"]
        for row in [self.inquiry(self.create(other)), self.inquiry(self.create(self.patient)),
                    self.inquiry(self.rx, answer=False)]:
            self.assertEqual(self.preview(inquiry_id=row["inquiry_id"], expected_version=row["version"])["error"],
                             "version_conflict")
        for entries in [[], [(1, 21), (1, 20)], [(0, 1)], [(5, 1)], [(True, 1)], [(1, True)], [(1, 0)],
                        [(1, 28)], [(1, 29)], [(i, 21) for i in range(1, 5)]]:
            with self.subTest(entries=entries):
                self.assertIsNone(self.preview(days_by_line=[dict(position=p, days=d) for p, d in entries])["plan"])
        self.assertIsNone(self.preview(expected_version=True)["plan"])
        self.assertIsNone(self.preview(status="sent")["plan"])

    def test_mix_remains_intact(self):
        self.lines[0]["mix_no"] = self.lines[2]["mix_no"] = 1
        rx = self.create(self.patient, mixes=[dict(mix_no=1, rp_no=1, ratio_text="2:1")])
        self.base["id"] = rx["prescription_id"]
        self.spec["inquiry_id"] = self.inquiry(rx)["inquiry_id"]
        self.assertEqual(self.preview(days_by_line=[dict(position=1, days=21)])["error"], "mixes.1.rp_no")
        saved = self.write("prescription.update", **self.prepared())["record"]
        self.assertEqual(saved["mixes"], rx["mixes"])

    def test_existing_use_is_only_a_reference_even_after_reordering(self):
        body = self.prepared()
        drug = self.lines[1]
        values = {k: drug[k] for k in ("drug_name", "code_system", "drug_code")}
        item = self.write("residual.save", values=dict(values, patient_id=self.patient, quantity=14,
                                                       unit="錠", reuse=True))["record"]
        self.write("residual.use", item_key=item["item_key"], expected_version=item["version"],
                   prescription=self.base["id"], prescription_version=1, line_no=2, used_quantity=7)
        before = [tuple(row) for row in self.db.execute("SELECT * FROM pharmacy_residual_uses")]
        self.assertEqual(len(before), 1)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.update", **body)
        adjustment, = self.preview()["plan"]["adjustments"]
        self.assertEqual(adjustment["use_action"], "review_existing")
        self.assertEqual(adjustment["state"], "使用記録あり")
        self.assertEqual(adjustment["existing_uses"][0]["line_no"], 2)
        self.write("prescription.update", **self.prepared())
        self.assertEqual([tuple(row) for row in self.db.execute("SELECT * FROM pharmacy_residual_uses")], before)

    def test_void_withdrawal_and_create_cannot_apply_split(self):
        body = self.prepared()
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.create", values=dict(body["values"], patient_id=self.patient,
                                                           issued_on="2026-12-01"), rp_split=self.spec)
        self.write("inquiry.withdraw", id=self.answer["inquiry_id"], expected_version=self.answer["version"],
                   reason="合成の撤回")
        self.assertEqual(self.preview(expected_version=self.answer["version"] + 1)["error"], "version_conflict")
        self.spec["inquiry_id"] = self.inquiry(self.rx)["inquiry_id"]
        prescriptions.void(self.db, self.base["id"], "duplicate", "", expected_version=1, actor=self.actor)
        before = self.db.total_changes
        self.assertEqual(self.preview()["error"], "version_conflict")
        with self.assertRaisesRegex(ValueError, "prescription_voided"):
            self.write("prescription.update", **body)
        self.assertEqual(self.db.total_changes, before)

    def test_instruction_and_group_follow_the_moved_row(self):
        instruction = dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                           targets=[dict(scope="line", number=2)], value={"pattern": "daily"})
        group = dict(group_no=1, kind="separate", positions=[2], timings=[])
        self.select(prep_groups=[group], instructions=[instruction])
        plan = self.preview()["plan"]
        self.assertEqual(plan["prep_groups"][0]["positions"], [4])
        corrected = {k: plan[k] for k in ("lines", "prep_groups", "mixes")}
        corrected["instructions"] = [instruction]
        body = dict(self.base, values=corrected, rp_split=self.spec)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            self.write("prescription.preview", **body)
        instruction["targets"] = plan["review_instructions"][0]["targets"]
        self.assertEqual(instruction["targets"], [dict(scope="line", number=4)])
        digest = self.write("prescription.preview", **body)["digest"]
        saved = self.write("prescription.update", expected_digest=digest, **body)["record"]
        self.assertEqual(saved["instructions"], [instruction])

    def test_change_follows_both_local_rows_but_keeps_other_prescription_reference(self):
        change = dict(position=3, role="temporary", relation="switch", previous=dict(position=4),
                      confirmation="confirmed", starts_on="2026-12-01", evidence="prescription")
        external = dict(change, position=1, previous=dict(prescription_id=self.rx["prescription_id"],
                                                         version=1, position=2))
        rx = self.select(medication_changes=[change, external])
        original, prior = rx["medication_changes"]
        moved = dict(original, position=2, previous=dict(position=3))
        with self.assertRaises(ValueError):
            self.prepared(medication_changes=[original, prior])
        body = self.prepared(medication_changes=[moved, prior])
        saved = self.write("prescription.update", **body)["record"]
        self.assertEqual(saved["medication_changes"], [moved, prior])
        self.assertEqual(prior["previous"], external["previous"])

    def test_shortened_change_or_local_previous_requires_ordinary_correction(self):
        for current, previous in [(2, 3), (3, 2)]:
            change = dict(position=current, role="temporary", relation="switch", previous=dict(position=previous),
                          confirmation="confirmed", starts_on="2026-12-01", evidence="prescription")
            self.select(medication_changes=[change])
            before = self.db.total_changes
            self.assertEqual(self.preview(), dict(plan=None, error="rp_split.medication_changes"))
            self.assertEqual(self.db.total_changes, before)

    def test_schedule_cannot_override_shortened_days(self):
        quantity = dict(amount="1", unit="錠", basis="product", meaning="day")
        for target, value, period in [
            (dict(scope="line", number=2), dict(pattern="daily"), dict(ends_on="2026-12-28")),
            (dict(scope="rp", number=1), dict(pattern="daily", calendar_days=28), {}),
            (dict(scope="prescription"), dict(pattern="daily", dose_days=28), {}),
            (dict(scope="line", number=2), dict(pattern="specific_dates", dates=["2026-12-01", "2026-12-28"]), {}),
            (dict(scope="line", number=2), dict(pattern="titration", steps=[
                dict(quantity=quantity, days=14), dict(quantity=quantity, days=14)]), {}),
        ]:
            with self.subTest(value=value):
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[target], value=value, **period)])
                before = self.db.total_changes
                self.assertEqual(self.preview(), dict(plan=None, error="rp_split.instructions"))
                self.assertEqual(self.db.total_changes, before)

    def test_matching_schedule_and_other_drug_keep_their_own_periods(self):
        def daily(position, days):
            return dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                        targets=[dict(scope="line", number=position)], starts_on="2026-12-01",
                        ends_on=f"2026-12-{days}", value=dict(pattern="daily", calendar_days=days, dose_days=days))

        self.select(instructions=[daily(2, 21), daily(3, 28)])
        orders = [daily(4, 21), daily(2, 28)]
        saved = self.write("prescription.update", **self.prepared(instructions=orders))["record"]
        self.assertEqual(saved["instructions"], orders)

    def test_every_other_day_schedule_matches_calendar_and_dose_days(self):
        for period in ({}, dict(starts_on="2026-12-01"), dict(starts_on="2026-12-01", ends_on="2026-12-21")):
            with self.subTest(period=period):
                instruction = dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                   targets=[dict(scope="line", number=2)],
                                   value=dict(pattern="every_other_day", calendar_days=21, dose_days=11), **period)
                self.select(instructions=[instruction])
                self.assertIsNone(self.preview()["error"])

    def test_schedule_numbers_do_not_replace_date_alignment(self):
        cases = [
            (dict(starts_on="2026-12-05", ends_on="2026-12-25"), dict(pattern="every_other_day", calendar_days=21, dose_days=11)),
            ({}, dict(pattern="every_other_day", calendar_days=21, dose_days=10)),
        ]
        for period, value in cases:
            with self.subTest(period=period, value=value):
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)], value=value, **period)])
                self.assertEqual(self.preview(), dict(plan=None, error="rp_split.instructions"))

    def test_weekdays_and_cycle_use_their_own_dose_days(self):
        accepted = [
            dict(pattern="weekdays", weekdays=["mon", "wed", "fri"], calendar_days=21, dose_days=9),
            dict(pattern="cycle", on_days=5, off_days=2, cycles=3, phase="on", calendar_days=21, dose_days=15),
        ]
        for value in accepted:
            with self.subTest(value=value):
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)], value=value)])
                self.assertIsNone(self.preview()["error"])
        for value in [dict(accepted[0], dose_days=8), dict(accepted[1], phase="unknown")]:
            with self.subTest(value=value):
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)], value=value)])
                self.assertEqual(self.preview(), dict(plan=None, error="rp_split.instructions"))

    def test_specific_dates_and_titration_use_actual_periods(self):
        quantity = dict(amount="1", unit="錠", basis="product", meaning="single")
        steps = [dict(quantity=quantity, starts_on="2026-12-01", ends_on="2026-12-07"),
                 dict(quantity=quantity, starts_on="2026-12-08", ends_on="2026-12-21")]
        accepted = [
            dict(pattern="specific_dates", dates=["2026-12-01", "2026-12-10", "2026-12-21"], dose_days=3),
            dict(pattern="titration", dose_days=21, steps=steps),
        ]
        for value in accepted:
            with self.subTest(value=value):
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)], value=value)])
                self.assertIsNone(self.preview()["error"])
        for steps_with_unknown_period, dose_days in [
            ([steps[0], dict(steps[1], starts_on="2026-12-09")], 20),
            ([dict(quantity=quantity, days=7), dict(quantity=quantity, days=14)], 21),
        ]:
            with self.subTest(steps=steps_with_unknown_period):
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)],
                                               value=dict(pattern="titration", dose_days=dose_days,
                                                          steps=steps_with_unknown_period))])
                self.assertEqual(self.preview(), dict(plan=None, error="rp_split.instructions"))

    def test_period_confirmation_alone_does_not_expire_onetime_marker(self):
        world = _World(self.db, staff_and_patient=(self.actor, self.patient))
        day = "2026-12-01"
        values = world.values(day, _lines(day), prep_groups=EVENING_APART)
        body = world.request(values, onetime={"group_nos": [2, 3]})
        rx = world.write("prescription.create", body)["record"]
        current = prescriptions.confirm_periods(self.db, rx["prescription_id"], expected_version=1,
                                                actor=self.actor, registry=kit.REGISTRY)
        self.base = dict(id=rx["prescription_id"], expected_version=current["version"])
        self.spec["inquiry_id"] = self.inquiry(current)["inquiry_id"]
        self.assertGreater(current["version"], rx["onetime"]["version"])
        plan = self.preview()["plan"]
        self.assertEqual([row["once_only"] for row in plan["trace"]], [True, True])
        fields = {key: plan[key] for key in ("lines", "prep_groups", "mixes")}
        update = world.request(fields, editing=current, rp_split=self.spec, onetime={"echo": rx["onetime"]})
        changed = world.write("prescription.update", update)["record"]
        self.base["expected_version"] = changed["version"]
        self.spec["inquiry_id"] = self.inquiry(changed)["inquiry_id"]
        self.assertEqual(self.preview()["error"], "rp_split.onetime")

    def test_shortened_calendar_checks_spacing_steps_and_start_evidence(self):
        daily = dict(pattern="daily", calendar_days=21, dose_days=21)
        alternate = dict(pattern="every_other_day", calendar_days=21, dose_days=11)
        quantity = dict(amount="1", unit="錠", basis="product", meaning="single")
        step = dict(quantity=quantity, timings=["morning"])
        first = dict(step, starts_on="2026-12-01", ends_on="2026-12-07")
        next_step = dict(step, starts_on="2026-12-08", ends_on="2026-12-21")
        titration = dict(pattern="titration", dose_days=21, steps=[first, next_step])
        alternating = dict(pattern="alternating", calendar_days=21, dose_days=21,
                           steps=[step, dict(step, quantity=dict(quantity, amount="2"))])
        after = dict(daily, start_basis="after_current_finish")
        base = [dict(row, timings=["morning"], per_day=1) for row in self.lines]

        def spacing(text):
            return dict(direction=dict(base[0]["direction"], supplements=[dict(kind="3", text=text)]))

        def taper(end):
            return dict(pattern="titration", direction="custom",
                        steps=[dict(first, quantity=dict(quantity, amount="2")), dict(next_step, ends_on=end)])

        decreasing = dict(direction=dict(base[0]["direction"], supplements=[dict(kind="1", text="漸減")]))
        for fields, rule, period, fits in [
            (decreasing, taper("2026-12-21"), {}, True),
            (decreasing, taper("2026-12-20"), {}, False),
            (decreasing, taper("2026-12-22"), {}, False),
            (dict(interval_days=2), daily, {}, False),
            (dict(interval_days=2), alternate, {}, True),
            (spacing("隔日"), daily, {}, False),
            (spacing("隔日"), alternate, {}, True),
            (spacing("2日に1回"), alternate, {}, True),
            (spacing("1日おき"), alternate, {}, True),
            (spacing("隔日、休薬あり"), alternate, {}, False),
            ({}, titration, {}, True),
            ({}, dict(titration, steps=[dict(first, timings=["evening"]), next_step]), {}, False),
            ({}, dict(titration, steps=[dict(first, per_day=2), next_step]), {}, False),
            ({}, alternating, {}, True),
            (dict(usage="毎日朝食後"), alternating, {}, True),
            (dict(comment="毎日朝食後"), titration, {}, True),
            ({}, dict(alternating, steps=[step, dict(step, timings=["evening"])]), {}, False),
            ({}, dict(alternating, steps=[step, dict(step, per_day=2)]), {}, False),
            ({}, after, {}, False),
            ({}, after, dict(starts_on="2026-12-01"), True),
            ({}, dict(daily, start_basis="first_dose"), {}, False),
            ({}, dict(pattern="specific_dates", dates=["2026-12-01", "2026-12-21"], start_basis="unknown"), {}, False),
        ]:
            with self.subTest(fields=fields, rule=rule, period=period):
                self.lines = [dict(row, **fields) for row in base]
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)], value=rule, **period)])
                before = self.db.total_changes
                result = self.preview()
                self.assertEqual(self.db.total_changes, before)
                if fits:
                    self.assertIsNone(result["error"])
                    self.assertEqual(result["plan"]["lines"][-1]["days"], 21)
                else:
                    self.assertEqual(result, dict(plan=None, error="rp_split.instructions"))

    def test_shortening_honors_other_schedule_supplements_and_comments(self):
        base = [dict(row, timings=["morning"], per_day=1, usage="朝食後") for row in self.lines]
        daily = dict(pattern="daily", calendar_days=21, dose_days=21)
        for kind, text, fits in [
            ("1", "漸減", False), ("5", "隔日", False), ("5", "月曜日のみ服用", False),
            ("5", "朝食直後", False), ("5", "夕食後", False), ("5", "１日１回", True),
            ("5", "朝食後", True), ("2", "一包化", True), ("2", "一包化、隔日", False),
            (None, "隔日", False), (None, "月 食直後", False), (None, "一包化", True),
        ]:
            with self.subTest(kind=kind, text=text):
                self.lines = deepcopy(base)
                for row in self.lines:
                    if kind:
                        row["direction"]["supplements"] = [dict(kind=kind, text=text)]
                    else:
                        row["comment"] = text
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)], value=daily)])
                before = self.db.total_changes
                result = self.preview()
                self.assertEqual(self.db.total_changes, before)
                self.assertEqual(result["error"], None if fits else "rp_split.instructions")

    def test_text_conditions_cannot_be_lost_during_shortening(self):
        base = [dict(row, timings=["morning"], per_day=1, usage="朝食後") for row in self.lines]
        daily = dict(pattern="daily", calendar_days=21, dose_days=21)
        alternate = dict(pattern="every_other_day", calendar_days=21, dose_days=11)

        hourly = dict(usage="１日２回　１２時間毎　服用", timings=["morning", "evening"], per_day=2,
                      direction=dict(base[0]["direction"], code="1022000000000000"))

        def extra(text, kind="5", **fields):
            return dict(fields, direction=dict(base[0]["direction"], supplements=[dict(kind=kind, text=text)]))

        for fields, rule, fits in [
            (extra("2日に1回", "3", interval_days=1), alternate, False),
            (extra("2日に1回", "3", interval_days=2), alternate, True),
            *((dict(usage=note), daily, False) for note in
              ("毎月1回朝食後", "隔月", "月2回", "2026-12-28まで", "月 食直後", "初日は夕から")),
            (dict(usage="毎日朝食後"), alternate, False),
            (dict(comment="連日"), alternate, False),
            (dict(comment="毎日服用してください"), alternate, False),
            (dict(comment="毎日朝食後に1錠服用"), alternate, False),
            (dict(comment="毎日朝食後に1錠"), daily, True),
            (dict(comment="毎日朝8時"), daily, False),
            (dict(comment="毎日朝食後に1錠"), alternate, False),
            (dict(comment="毎日朝8時"), alternate, False),
            *((dict(comment=note), alternate, True) for note in
              ("毎日朝8時に体温測定", "服用中は毎日血圧を測定", "血圧測定は毎日朝8時のみ")),
            *((dict(comment=note), daily, False) for note in
              ("夕食後に1錠服用", "朝8時・夜8時に服用", "1日2回 1錠ずつ", "朝8時・夜8時",
               "夕食後に1錠飲む", "夕食後に1錠飲んで", "夕食後に1錠服薬", "夕食後に飲む", "朝8時・夜8時に飲む",
               "1日2回 朝8時・夜8時", "夕食後20時に服用", "朝・夜に服用", "食前に服用", "空腹時に服用",
               "夕食後に半錠服用", "夕食後に1回服用", "分2 1錠ずつ", "分2 1錠服用",
               "1回1錠 夕食後", "1錠 夕食後", "1回1錠 1日2回", "1錠ずつ 夕食後に服用",
               "1錠 1日2回 夕食後", "1回1錠 20時", "朝の残薬14錠、1回1錠 夕食後")),
            *((dict(comment=note, usage="朝夕食後", per_day=2, timings=["morning", "evening"]), daily, False)
              for note in ("朝1錠のみ", "朝1錠だけ", "朝1錠のみ服用", "朝1錠服用", "朝1錠を飲む")),
            (dict(comment="朝１錠、夕１錠、一包化", usage="朝夕食後", per_day=2, timings=["morning", "evening"]), daily, True),
            *((dict(comment=note), daily, True) for note in
              ("1回1錠", "1回1錠服用", "1回1錠ずつ", "1回1錠ずつ服用",
               "朝食後1錠服用", "1回1錠 朝食後", "1錠 1日1回", "1日1回 1錠ずつ",
               "朝の残薬14錠", "水分摂取 1日1500mL", "前回残薬14錠", "12/1現在残薬14錠", "牛乳と2時間あけて服用")),
            *((dict(comment=note, usage="朝夕食後", per_day=2, timings=["morning", "evening"]), daily, True)
              for note in ("朝1錠 夕1錠", "朝1錠・夕1錠", "朝食後1錠、夕食後1錠", "朝食後1錠 夕食後1錠",
               "朝夕1錠ずつ", "朝夕食後1錠", "朝1錠ずつ 夕1錠ずつ", "1日2回 1錠ずつ",
               "朝食後1錠、夕食後1錠服用", "1回1錠 朝夕食後", "1錠 1日2回")),
            *((dict(comment=note, usage="朝夕食後", per_day=2, timings=["morning", "evening"]), daily, False)
              for note in ("朝食前1錠、夕食後1錠", "朝1錠 昼1錠", "朝1錠、夕1錠のみ", "1回1錠、夜8時に服用")),
            (dict(comment="12/21まで"), daily, True),
            (dict(comment="12/21まで服用"), alternate, True),
            (dict(comment="12/28まで"), daily, False),
            (dict(comment="翌朝は休薬"), daily, False),
            (dict(comment="毎日朝8時のみ"), alternate, False),
            (dict(comment="毎日朝食後に1錠だけ"), alternate, False),
            *((dict(usage=note), daily, False) for note in
              ("朝8時・夜8時に服用", "1日2回 朝8時・夜8時に服用", "夕食後に1錠服用", "1日2回 1錠ずつ")),
            (dict(usage="毎日朝8時・夜8時に服用"), daily, False),
            (dict(usage="毎日朝食後に1錠服用"), alternate, False),
            (dict(usage="毎日朝8時に服用"), alternate, False),
            (dict(usage="分1 毎日朝食後"), alternate, False),
            (dict(usage="【分１ 朝食後服用】", timings=[], comment="夕食後"), daily, False),
            (dict(usage="分1 朝食後", timings=["evening"]), daily, False),
            (dict(usage="分1 朝食後"), daily, True),
            (dict(usage="【分３ 毎食後服用】", per_day=3, timings=["morning", "noon", "evening"]), daily, True),
            (dict(hourly, timings=[]), daily, True),
            (dict(hourly, timings=[]), alternate, False),
            (hourly, daily, True),
            (extra("毎日1回"), alternate, False),
            (extra("1日1回"), alternate, True),
            (dict(timings=[], comment="夕食後"), daily, False),
            (extra("朝夕食後", timings=[]), daily, False),
            (extra("夕食後", timings=[]), daily, False),
            (extra("朝食後", timings=[]), daily, True),
            (dict(timings=[], comment="1日1回"), daily, True),
        ]:
            with self.subTest(fields=fields, rule=rule):
                self.lines = [dict(row, **fields) for row in base]
                self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                               targets=[dict(scope="line", number=2)], value=rule)])
                before = self.db.total_changes
                self.assertEqual(self.preview()["error"], None if fits else "rp_split.instructions")
                self.assertEqual(self.db.total_changes, before)

    def test_other_timing_does_not_block_the_selected_drug(self):
        for row in self.lines:
            row.update(timings=["morning"], per_day=1)
        self.select(instructions=[dict(kind="schedule", status="confirmed", origin={"kind": "manual"},
                                       targets=[dict(scope="rp", number=1)], timings=["evening"],
                                       value=dict(pattern="daily", calendar_days=28))])
        self.assertIsNone(self.preview()["error"])

    def test_same_drug_is_shortened_only_at_the_selected_position(self):
        self.lines[0] = dict(self.lines[1], dosage=dict(self.lines[1]["dosage"], amount="2"))
        self.select()
        saved = self.write("prescription.update", **self.prepared())["record"]
        self.assertEqual([(row["days"], row["dosage"]["amount"]) for row in saved["lines"]
                          if row["drug_name"] == "合成薬B"], [(28, "2"), (21, "1")])
