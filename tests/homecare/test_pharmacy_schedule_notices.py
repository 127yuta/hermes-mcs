"""追加指示の期間と服用時点を、薬局のお知らせ・生活と服薬・訪問の申し送りで確認する。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import homecare_api
import homecare_notices
from homecare_store import transaction
import homecare_testkit as kit
import homecare_visits
import pharmacy_copy
import pharmacy_notices as notices
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products
from rx_testkit import line

FIRST, LAST, LATER = "2028-03-01", "2028-03-02", "2028-03-05"


def _schedule(*, target=None, **fields):
    return {"kind": "schedule", "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [target or {"scope": "prescription"}], "value": {"pattern": "daily"}, **fields}


def _line(**fields):
    return line(**{"days": 7, "started_on": FIRST, "timings": ["morning"], **fields})


class ScheduleNotices(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(folder) / "synthetic.db")))
        self.actor, self.pid = kit.staff_and_patient(self.db)
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        self.enterContext(patch.object(homecare_visits, "site_today", return_value=LATER))

    def save(self, instructions, *lines, institution="合成医院"):
        values = {"patient_id": self.pid, "issued_on": FIRST, "institution": institution,
                  "lines": list(lines) or [_line()], "instructions": instructions}
        digest = prescriptions.draft(self.db, values)["digest"]
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)

    def visit(self, day):
        return homecare_visits.create(self.db, kit.REGISTRY, dict(patient_id=self.pid, staff_id=self.actor,
                                      visit_date=day, kind="pharmacy.home_visit", start_time="10:00",
                                      planned_minutes=15), actor=self.actor)

    def orders(self, day):
        return homecare_api.read(self.db, "pharmacy/life-timeline", dict(patient=self.pid, day=day),
                                 registry=kit.REGISTRY, allowed=None)["items"]

    def handoff(self, day):
        visit = self.visit(day)
        params = dict(patient=self.pid, visit=visit["visit_id"], actor=self.actor, version=visit["version"],
                      scope="all", handoff="1")
        ctx = dict(staff_id=self.actor, auth_method="session", resident=True)
        read = homecare_api.read(self.db, "pharmacy/onsite-checks", params, registry=kit.REGISTRY,
                                 allowed=None, actor_context=ctx)
        return read["handoff"]["support"]["items"]

    def assert_daily_orders(self, day, expected):
        self.assertEqual([(r["timing"], r["start"], r["end"]) for r in self.orders(day)], expected)
        self.assertEqual([r["timing"] for r in self.handoff(day)], [timing for timing, _, _ in expected])

    def test_both_notices_explain_every_schedule_derivation_for_the_whole_office(self):
        with transaction(self.db):
            self.db.executemany("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                                "VALUES(?,'pharmacy','true',NULL,1,1)",
                                [(notices.SWITCHES[rule],) for rule in (notices.OVERDUE, notices.RUNOUT)])
        steps = [{"starts_on": day, "ends_on": day,
                  "quantity": {"amount": amount, "unit": "錠", "basis": "product", "meaning": "single"}}
                 for day, amount in ((FIRST, "2"), (LAST, "1"))]
        cases = [
            (_schedule(ends_on=LAST), "服用スケジュールの終了日"),
            (_schedule(value={"pattern": "specific_dates", "dates": [FIRST, LAST]}), "最後の指定日"),
            (_schedule(value={"pattern": "titration", "steps": steps}), "漸増・漸減の最終段階の終了日"),
            (_schedule(value={"pattern": "daily", "calendar_days": 2}), "服用開始日と暦日数"),
        ]
        origins = {}
        for instruction, origin in cases:
            self.pid = kit.patient(self.db, self.actor)["patient_id"]
            self.save([instruction])
            self.visit("2028-03-07")
            origins[self.pid] = origin
        for rule, read in ((notices.RUNOUT, lambda: notices.runout_rows(self.db, LATER, origins)),
                           (notices.OVERDUE, lambda: notices.rows(self.db, LATER))):
            with self.subTest(rule=rule):
                rows = [row for row in read() if row["rule"] == rule]
                self.assertCountEqual([row["patient_id"] for row in rows], origins)
                for row in rows:
                    self.assertEqual(row["due"], "2028-03-03")
                    self.assertIn(origins[row["patient_id"]] + "から計算", row["detail"])
        listed = homecare_notices.listing(self.db, kit.REGISTRY, LATER)
        self.assertNotIn("unavailable", listed)
        self.assertCountEqual([(row["patient_id"], row["rule"]) for row in listed["items"]
                               if row["rule"] in (notices.OVERDUE, notices.RUNOUT)],
                              [(pid, rule) for pid in origins for rule in (notices.OVERDUE, notices.RUNOUT)])

    def test_end_is_inclusive_and_an_expired_order_is_absent_from_both_reads(self):
        self.save([_schedule(ends_on=LAST)])
        with self.subTest(day=LAST):
            item, = self.orders(LAST)
            self.assertEqual((item["timing"], item["start"], item["end"]), ("morning", FIRST, LAST))
        with self.subTest(day=LATER):
            self.assertEqual([row["timing"] for row in self.orders(LATER)], [])
        with self.subTest(read="handoff"):
            self.assertEqual([row["timing"] for row in self.handoff(LATER)], [])

    def test_prn_is_shown_only_during_its_inclusive_schedule_in_both_reads(self):
        end = "2028-03-03"
        self.save([_schedule(starts_on=LAST, ends_on=end,
                             value={"pattern": "prn_conditional", "condition": "合成条件時"})],
                  line(form="2", times=4))
        for day in (FIRST, LAST, end, LATER):
            with self.subTest(day=day):
                self.assert_daily_orders(day, [("prn", LAST, end)] if day in (LAST, end) else [])

    def test_prn_uses_calendar_days_only_with_a_known_start_and_never_uses_the_issue_date(self):
        value = {"pattern": "prn_conditional", "condition": "合成条件時", "calendar_days": 2}
        self.save([_schedule(starts_on=LAST, value=value)], line(form="2", times=4))
        self.save([_schedule(value=dict(value, start_basis="unknown"), ends_on=LATER)],
                  line(form="2", times=4, started_on=FIRST), institution="合成医院B")
        self.save([], line(form="2", times=4), institution="合成医院C")
        self.assert_daily_orders(LAST, [("prn", LAST, "2028-03-03"), ("prn", None, LATER), ("prn", None, None)])
        self.assert_daily_orders(LATER, [("prn", None, LATER), ("prn", None, None)])

    def test_a_morning_course_cannot_expire_an_unrelated_prn_on_the_prescription(self):
        self.save([_schedule(timings=["morning"], ends_on=LAST)],
                  _line(), line(form="2", times=4, rp_no=2, drug_name="合成薬B"))
        self.assert_daily_orders(LATER, [("prn", None, None)])

    def test_two_morning_courses_leave_a_gap_without_removing_the_evening(self):
        gap, restart, end = "2028-03-03", "2028-03-04", "2028-03-07"
        self.save([_schedule(timings=["morning"], starts_on=restart, ends_on=end),
                   _schedule(timings=["morning"], starts_on=FIRST, ends_on=LAST)],
                  _line(timings=["morning", "evening"], per_day=2, amount="2"))
        first, second = [("morning", FIRST, LAST)], [("morning", restart, end)]
        for day, morning in ((FIRST, first), (LAST, first), (gap, []), (restart, second), (LATER, second)):
            with self.subTest(day=day):
                self.assert_daily_orders(day, [("evening", FIRST, end)] + morning)

    def test_a_whole_line_gap_is_empty_and_a_pending_instruction_is_never_a_daily_order(self):
        pending = _schedule(status="unknown", starts_on="2028-03-04", ends_on=LATER)
        del pending["value"]
        self.save([_schedule(ends_on=LAST), pending])
        self.assert_daily_orders(FIRST, [("morning", FIRST, LAST)])
        self.assert_daily_orders("2028-03-03", [])
        self.assert_daily_orders(LATER, [("unknown", None, None)])

    def test_morning_end_keeps_the_evening_course_and_respects_line_and_rp_targets(self):
        twice = dict(timings=["morning", "evening"], per_day=2, amount="2")
        self.save([
            _schedule(target={"scope": "rp", "number": 1}, timings=["morning"], ends_on=LAST),
            _schedule(target={"scope": "line", "number": 2}, timings=["evening"], starts_on="2028-03-04",
                      ends_on="2028-03-06"),
            _schedule(target={"scope": "line", "number": 2}, timings=["morning"], ends_on=LAST),
        ], _line(**twice, ended_on="2028-03-07"), _line(**twice, rp_no=2, drug_name="合成薬B"),
            _line(rp_no=3, drug_name="合成薬C"))
        self.assertCountEqual([(r["position"], r["timing"]) for r in self.orders(LAST)],
                              [(1, "morning"), (1, "evening"), (2, "morning"), (3, "morning")])
        items = self.orders(LATER)
        self.assertEqual([(r["position"], r["timing"], r["start"], r["end"]) for r in items], [
            (1, "evening", FIRST, "2028-03-07"), (2, "evening", "2028-03-04", "2028-03-06"),
            (3, "morning", FIRST, "2028-03-07")])
        self.assertEqual([(r["position"], r["timing"]) for r in self.handoff(LATER)],
                         [(1, "evening"), (2, "evening"), (3, "morning")])
        self.assertFalse(any("schedule_instructions" in r for r in items))

    def test_an_end_without_a_start_bounds_only_the_unconfirmed_row(self):
        self.save([_schedule(value={"pattern": "daily", "start_basis": "unknown"}, ends_on=LAST,
                             timings=["morning"])],
                  _line(timings=["morning", "evening"], per_day=2, amount="2"))
        items = {r["timing"]: r for r in self.orders(LAST)}
        self.assertEqual(set(items), {"unknown", "evening"})
        row = items["unknown"]
        self.assertEqual((row["start"], row["end"], row["reason"]), (None, LAST, "開始日不明"))
        self.assertEqual([r["timing"] for r in self.orders("2028-03-03")], ["evening"])

    def test_only_an_actual_start_can_put_a_course_on_the_daily_schedule(self):
        self.save([_schedule(starts_on=LAST, value={"pattern": "daily", "calendar_days": 2})],
                  _line(started_on=None))
        self.save([_schedule(value={"pattern": "daily", "start_basis": "after_current_finish"})],
                  _line(started_on=None), institution="合成医院B")
        self.save([], _line(started_on=None), institution="合成医院C")
        self.assertEqual([r["timing"] for r in self.orders(FIRST)], ["unknown", "unknown"])
        known, relative, ordinary = self.orders(LAST)
        self.assertEqual((known["timing"], known["start"], known["end"]), ("morning", LAST, "2028-03-03"))
        for item in (relative, ordinary):
            self.assertEqual((item["timing"], item["start"], item["end"]), ("unknown", None, None))
        self.assertEqual([r["timing"] for r in self.orders(LATER)], ["unknown", "unknown"])

    def test_unconfirmed_and_non_daily_instructions_do_not_produce_daily_timings(self):
        pending = _schedule(timings=["morning"], status="unknown")
        del pending["value"]
        self.save([pending, _schedule(value={"pattern": "every_other_day"}, timings=["evening"], ends_on=LATER)],
                  _line(timings=["morning", "evening"], per_day=2, amount="2"))
        item, = self.orders(LAST)
        self.assertEqual((item["timing"], item["needs_check"], item["events"]), ("unknown", True, []))
        self.assertEqual([r["timing"] for r in self.handoff(LAST)], ["unknown"])

    def test_read_count_does_not_grow_with_prescriptions_or_timings(self):
        def read_count():
            statements = []
            self.db.set_trace_callback(statements.append)
            try:
                rows = self.orders(LATER)
            finally:
                self.db.set_trace_callback(None)
            return len(rows), sum(sql.lstrip().upper().startswith(("SELECT", "WITH")) for sql in statements)

        self.save([_schedule(ends_on=LATER)])
        count, queries = read_count()
        self.assertEqual(count, 1)
        self.assertGreater(queries, 0)
        for i in range(3):
            self.save([_schedule(ends_on=LAST, timings=["morning"])],
                      _line(timings=["morning", "evening"], per_day=2, amount="2"), institution=f"合成医院{i}")
        self.assertEqual(read_count(), (4, queries))
