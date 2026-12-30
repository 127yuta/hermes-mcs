"""同じ処方行の朝夕の服用期間を、見込み・年表・薬の照合・残薬で取り違えない。"""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import homecare_visits
import pharmacy_api
import pharmacy_copy
import pharmacy_drug_timeline as timeline
import pharmacy_expected as expected
import pharmacy_matching as matching
import pharmacy_notices as notices
import pharmacy_prescriptions as prescriptions
import pharmacy_rx_products
import pharmacy_supply_observations as observations
import pharmacy_visit_candidates as candidates
from rx_testkit import line
from test_pharmacy_medication_changes import _drug, _item, _ref, _World
from test_pharmacy_schedule_proposal import _bid, _request
from test_pharmacy_schedule_period import ISSUED, _course, _schedule

FIRST, EARLY, LAST, NEXT = "2028-03-01", "2028-03-02", "2028-03-07", "2028-03-08"
_SUPPER = {"code": "1011040000000000", "usage": "１日１回夕食後　服用"}


def _daily(timing, start, end):
    return _schedule("specified_date", starts_on=start, ends_on=end, timings=[timing])


class StoredScheduleSpans(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        self.enterContext(patch.object(matching.homecare_visits, "site_today", return_value="2028-03-02"))

    def test_ended_total_preserves_stops_and_unconfirmed_continuation_in_the_next_plan(self):
        for relation in ("hold", "awaiting_resume", "stop", "total"):
            with self.subTest(relation=relation):
                w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
                old = w.create("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2")])
                end = "2027-01-10" if relation == "total" else "2027-01-05"
                first = _item("total", previous=_ref(old), role="continue", start="2027-01-04", ends_on=end)
                rx = w.create("2027-01-04", [_bid(start="2027-01-04", ended_on=end)], changes=[first])
                if relation == "total":
                    second = _item("total", previous=_ref(rx), role="continue", start="2027-01-06", ends_on="2027-01-08")
                    w.create("2027-01-06", [_bid(start="2027-01-06", ended_on="2027-01-08")], changes=[second])
                    day = "2027-01-11"
                else:
                    change = _item(relation, previous=_ref(old), start="2027-01-06")
                    if relation == "awaiting_resume":
                        change = _item("hold", previous=_ref(old), start="2027-01-06", ends_on="2027-01-07")
                    w.create("2027-01-06", [_drug("B")], kind="temporary", changes=[change])
                    day = "2027-01-08"
                values = w.values(day, [_bid(start=day)])
                request = _request(dict(position=1, days=14))
                preview = w.write("prescription.preview", dict(values=values, schedule_preview=request))
                row, = preview["schedule_preview"]["lines"]
                self.assertEqual((row["before"]["planned_doses"], row["after"]["planned_doses"]), (None, None))
                source, = w.regular(day)
                check = source["rows"][0]["checks"][0]
                self.assertEqual(check["status"], "excluded" if relation == "stop" else "review")
                self.assertEqual(check["reasons"], ["stop" if relation == "stop" else "continuation_unknown"])

    def test_ended_total_next_plan_follows_later_decisions_on_the_source_of_its_destination(self):
        held = (("stop", "stop"), ("hold", "continuation_unknown"), ("pending", "pending"),
                ("conflict", "conflict"), ("switch", "switch"), ("replace", "replace"))
        cases = [(via, later, reason) for via in (None, "resume", "none", "chain") for later, reason in held]
        # 後の明示再開は中止と確認待ちを解く。何も指示がなければ試算を保留しない。
        cases += [(via, later, None) for via in (None, "resume", "none", "chain")
                  for later in (None, "restarted", "confirmed_after_pending")]
        for via, later, reason in cases:
            with self.subTest(via=via, later=later):
                w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
                old = w.create("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2",
                                                    started_on="2027-01-01", ended_on="2027-01-28")])

                def issue(day, *changes, prior_drug="B"):
                    return w.create(day, [_drug(prior_drug)], kind="temporary", changes=list(changes))

                def carry(prior, relation, day):
                    change = _item(relation, previous=_ref(prior), role="continue", start=day)
                    return w.create(day, [_bid(start=day, ended_on="2027-01-28")], changes=[change])

                prior = old
                if via == "resume":
                    issue("2027-01-02", _item("stop", previous=_ref(old), start="2027-01-02"))
                    prior = carry(old, "resume", "2027-01-03")
                elif via == "none":
                    prior = carry(old, "none", "2027-01-03")
                elif via == "chain":
                    prior = carry(carry(old, "none", "2027-01-02"), "none", "2027-01-03")
                total = _item("total", previous=_ref(prior), role="continue", start="2027-01-04",
                              ends_on="2027-01-05")
                w.create("2027-01-04", [_bid(start="2027-01-04", ended_on="2027-01-05")], changes=[total])
                stop = _item("stop", previous=_ref(old), start="2027-01-06")
                pending = dict(stop, confirmation="pending", pending_reason="relation")
                if later in ("stop", "restarted"):
                    issue("2027-01-06", stop)
                elif later == "hold":
                    issue("2027-01-06", _item("hold", previous=_ref(old), start="2027-01-06", ends_on="2027-01-07"))
                elif later in ("pending", "confirmed_after_pending"):
                    issue("2027-01-06", pending)
                elif later == "conflict":
                    issue("2027-01-06", stop, _item("hold", previous=_ref(old), start="2027-01-06"))
                elif later in ("switch", "replace"):
                    end = {"ends_on": "2027-01-10"} if later == "replace" else {}
                    issue("2027-01-06", _item(later, previous=_ref(old), role="continue", start="2027-01-06", **end))
                if later in ("restarted", "confirmed_after_pending"):
                    issue("2027-01-07", _item("resume", previous=_ref(old), role="continue", start="2027-01-07"),
                          prior_drug="A")
                preview = w.write("prescription.preview", dict(
                    values=w.values("2027-01-08", [_bid(start="2027-01-08")]),
                    schedule_preview=_request(dict(position=1, days=14))))
                row, = preview["schedule_preview"]["lines"]
                self.assertEqual(row["after"]["planned_doses"], None if reason else 28)
                source, = w.regular("2027-01-08")
                check = source["rows"][0]["checks"][0]
                self.assertEqual(source["positions"], [])
                self.assertEqual(check["reasons"], [reason or "ended"])

    def test_a_continued_row_follows_later_decisions_on_the_rows_it_came_from(self):
        held = (("stop", "stop"), ("hold", "awaiting_resume"), ("pending", "pending"),
                ("switch", "switch"), ("replace", "replace"))
        cases = [(chain, later, reason) for chain in (("resume",), ("none",), ("none", "none"))
                 for later, reason in held]
        # 別の時点・別の薬の中止、後の明示再開、次の継続指示より古い中止は引き継がない。
        cases += [(("none",), later, None) for later in (None, "evening", "other", "restarted", "pending_restarted")]
        cases += [(("none", "none"), "older", None)]
        for chain, later, reason in cases:
            with self.subTest(chain=chain, later=later):
                w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
                period = dict(started_on="2027-01-01", ended_on="2027-01-28")
                old = w.create("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2", **period),
                                              _drug("B", 2, **period)])

                def issue(day, *changes, drug="C"):
                    return w.create(day, [_drug(drug)], kind="temporary", changes=list(changes))

                prior, position = old, 1
                for number, relation in enumerate(chain):
                    day = ("2027-01-02", "2027-01-04")[number]
                    if relation == "resume":
                        issue("2027-01-02", _item("stop", previous=_ref(old), start="2027-01-02"))
                        day = "2027-01-03"
                    if later == "older" and number:
                        issue("2027-01-03", _item("stop", previous=_ref(old), start="2027-01-03"))
                    change = _item(relation, previous=_ref(prior, position), role="continue", start=day)
                    prior = w.create(day, [_bid(start=day, ended_on="2027-01-28")], changes=[change])
                stop = _item("stop", previous=_ref(old, 2 if later == "other" else 1), start="2027-01-06")
                if later == "evening":
                    stop["timings"] = ["evening"]
                if later in ("stop", "other", "evening", "restarted"):
                    issue("2027-01-06", stop)
                elif later == "hold":
                    issue("2027-01-06", _item("hold", previous=_ref(old), start="2027-01-06", ends_on="2027-01-07"))
                elif later in ("pending", "pending_restarted"):
                    issue("2027-01-06", dict(stop, confirmation="pending", pending_reason="relation"))
                elif later in ("switch", "replace"):
                    end = {"ends_on": "2027-01-10"} if later == "replace" else {}
                    issue("2027-01-06", _item(later, previous=_ref(old), role="continue", start="2027-01-06", **end))
                if later and later.endswith("restarted"):
                    issue("2027-01-07", _item("resume", previous=_ref(old), role="continue", start="2027-01-07"),
                          drug="A")
                preview = w.write("prescription.preview", dict(
                    values=w.values("2027-01-08", [_bid(start="2027-01-08")]),
                    schedule_preview=_request(dict(position=1, days=14))))
                row, = preview["schedule_preview"]["lines"]
                source = next(item for item in w.regular("2027-01-08")
                              if item["prescription_id"] == prior["prescription_id"])
                check = source["rows"][0]["checks"][0]
                if later == "evening":
                    # 夕だけの中止は朝に及ばない。朝夕をまとめた試算は夕の中止で保留する。
                    self.assertEqual({part["timing"]: part["reasons"] for part in source["rows"][0]["checks"]},
                                     {"morning": [], "evening": ["stop", "superseded"]})
                    self.assertIsNone(row["after"]["planned_doses"])
                elif later and later.endswith("restarted"):
                    # 明示再開が置き換えた行は従来どおり除外し、中止や確認待ちの理由は持ち込まない。
                    self.assertEqual(check["reasons"], ["superseded"])
                    self.assertEqual(row["after"]["planned_doses"], 28)
                elif reason:
                    self.assertIsNone(row["after"]["planned_doses"])
                    self.assertIn(reason, check["reasons"])
                    self.assertEqual(source["positions"], [])
                else:
                    self.assertEqual(row["after"]["planned_doses"], 28)
                    self.assertEqual((source["positions"], check["reasons"]), ([1], []))

    def test_inherited_stops_ignore_record_order_and_yield_to_a_later_restart_of_that_row(self):
        for shape in ("chain", "total"):
            for later in ("stop", "hold"):
                # 継続と同時点の中止は記録順で選ばない。継続後の行への明示再開は、それより前の中止を解く。
                cases = [("same_time", order, "conflict") for order in ("decision_first", "link_first")
                         if shape == "chain"]
                cases += [("restarted", "link_first", None)]
                cases += [("restarted_same_time", order, "conflict") for order in ("decision_first", "link_first")
                          if shape == "total"]
                for timing, order, reason in cases:
                    with self.subTest(shape=shape, later=later, timing=timing, order=order):
                        self._check_restart_order(shape, later, timing, order, reason)

    def _check_restart_order(self, shape, later, timing, order, reason):
        w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
        period = dict(started_on="2027-01-01", ended_on="2027-01-28")
        old = w.create("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2", **period)])

        def carry(prior, day, **fields):
            change = _item(previous=_ref(prior), role="continue", start=day, **fields)
            return w.create(day, [_bid(start=day, ended_on=fields.get("ends_on", "2027-01-28"))], changes=[change])

        def issue(day, relation, prior):
            end = {"ends_on": day} if relation == "hold" else {}
            role = {"role": "continue"} if relation == "resume" else {}
            change = _item(relation, previous=_ref(prior), start=day, **role, **end)
            return w.create(day, [_drug("A" if relation == "resume" else "C")], kind="temporary", changes=[change])

        first = carry(old, "2027-01-03")
        day = "2027-01-04" if timing == "same_time" else "2027-01-06"
        if timing == "same_time" and order == "decision_first":
            issue(day, later, old)
        if shape == "chain":
            target = carry(first, "2027-01-04")
        else:
            target = carry(first, "2027-01-04", relation="total", ends_on="2027-01-05")
        if timing == "restarted_same_time" and order == "link_first":
            issue(day, "resume", first)
        if not (timing == "same_time" and order == "decision_first"):
            issue(day, later, old)
        if timing == "restarted":
            issue("2027-01-08", "resume", first)
        elif timing == "restarted_same_time" and order == "decision_first":
            issue(day, "resume", first)
        preview = w.write("prescription.preview", dict(
            values=w.values("2027-01-10", [_bid(start="2027-01-10")]),
            schedule_preview=_request(dict(position=1, days=14))))
        row, = preview["schedule_preview"]["lines"]
        source = next(item for item in w.regular("2027-01-10")
                      if item["prescription_id"] == target["prescription_id"])
        reasons = source["rows"][0]["checks"][0]["reasons"]
        if reason:
            self.assertIsNone(row["after"]["planned_doses"])
            self.assertIn(reason, reasons)
            self.assertNotIn("stop", reasons)
        else:
            self.assertEqual(row["after"]["planned_doses"], 28)
            self.assertEqual(reasons, ["ended" if shape == "total" else "superseded"])

    def test_an_undated_pending_stop_is_not_treated_as_older_than_a_continuation_or_restart(self):
        for shape in ("chain", "total", "restarted", "other_slot", "other_drug"):
            with self.subTest(shape=shape):
                w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
                period = dict(started_on="2027-01-01", ended_on="2027-01-28")
                morning = shape == "other_slot"
                old = w.create("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2", **period),
                                              _drug("B", 2, **period)])
                stop = _item("stop", previous=_ref(old, 2 if shape == "other_drug" else 1),
                             confirmation="pending", pending_reason="period")
                del stop["starts_on"]
                if morning:
                    stop["timings"] = ["evening"]
                w.create("2027-01-02", [_drug("C")], kind="temporary", changes=[stop])

                def carry(prior, day, relation="none", **fields):
                    change = _item(relation, previous=_ref(prior), role="continue", start=day, **fields)
                    end = fields.get("ends_on", "2027-01-28")
                    return w.create(day, [_bid(start=day, ended_on=end)], changes=[change])

                if shape == "restarted":
                    resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-05")
                    w.create("2027-01-05", [_drug("A")], kind="temporary", changes=[resume])
                target = carry(old, "2027-01-06" if shape == "restarted" else "2027-01-03")
                if shape == "total":
                    target = carry(target, "2027-01-04", "total", ends_on="2027-01-05")
                preview = w.write("prescription.preview", dict(
                    values=w.values("2027-01-10", [_bid(start="2027-01-10")]),
                    schedule_preview=_request(dict(position=1, days=14))))
                row, = preview["schedule_preview"]["lines"]
                source = next(item for item in w.regular("2027-01-10")
                              if item["prescription_id"] == target["prescription_id"])
                reasons = {check["timing"]: check["reasons"] for check in source["rows"][0]["checks"]}
                if shape == "other_drug":
                    self.assertEqual((row["after"]["planned_doses"], reasons), (28, {"morning": [], "evening": []}))
                else:
                    self.assertIsNone(row["after"]["planned_doses"])
                    self.assertIn("pending", reasons["evening"])
                    self.assertEqual("pending" in reasons["morning"], not morning)

    def test_inherited_stops_reach_every_continued_row_whatever_order_the_links_are_recorded(self):
        # 継続元の指示を夕から始めると、朝から始まる次の継続が適用時刻の順で先に並ぶ。
        recorded = {}
        for first in ("morning", "evening"):
            for order in ("parent_first", "child_first"):
                for stopped in (False, True):
                    with self.subTest(first=first, order=order, stopped=stopped):
                        rows = self._linked_rows(first, order, stopped)
                        if stopped:
                            self.assertIn("stop", rows[1])
                        else:
                            self.assertNotIn("stop", rows[1])
                        # 記録順だけが違う入力は同じ結果になる。
                        self.assertEqual(rows, recorded.setdefault((first, stopped), rows))

    def _linked_rows(self, first, order, stopped):
        w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
        period = dict(started_on="2027-01-01", ended_on="2027-01-28")
        old = w.create("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2", **period)])
        links = [_item(previous=_ref(old), role="continue", start="2027-01-03", first_timing=first),
                 _item(previous={"position": 1}, role="continue", start="2027-01-03", position=2)]
        if order == "child_first":
            links.reverse()
        lines = [_bid(rp=rp, start="2027-01-03", ended_on="2027-01-28") for rp in (1, 2)]
        w.create("2027-01-03", lines, changes=links)
        if stopped:
            stop = _item("stop", previous=_ref(old))
            w.create("2027-01-06", [_drug("C")], kind="temporary", changes=[stop])
        source, = w.regular("2027-01-10")
        return [row["checks"][0]["reasons"] for row in source["rows"]]

    def test_cyclic_references_end_and_keep_a_later_stop_on_every_row_in_the_cycle(self):
        w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
        links = [_item(previous={"position": 1}, role="continue", start="2027-01-03", position=2),
                 _item(previous={"position": 2}, role="continue", start="2027-01-04", position=1),
                 _item("total", previous={"position": 1}, role="continue", start="2027-01-05", position=3,
                       ends_on="2027-01-05")]
        lines = [_bid(rp=rp, start="2027-01-01", ended_on="2027-01-28") for rp in (1, 2, 3)]
        rx = w.create("2027-01-03", lines, changes=links)
        stop = _item("stop", previous=_ref(rx))
        w.create("2027-01-06", [_drug("C")], kind="temporary", changes=[stop])
        source, = w.regular("2027-01-10")
        self.assertEqual(source["positions"], [])
        for row in source["rows"]:
            self.assertIn("stop", row["checks"][0]["reasons"])

    def _new_patient_with_morning_evening_course(self):
        w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
        old = w.create("2027-01-01", [_drug("A", slots=("morning", "evening"), amount="2",
                                            started_on="2027-01-01", ended_on="2027-01-28")])
        return w, old

    def _planned_and_reasons(self, w, target, trial=None):
        preview = w.write("prescription.preview", dict(
            values=w.values("2027-01-10", [trial or _bid(start="2027-01-10")]),
            schedule_preview=_request(dict(position=1, days=14))))
        row, = preview["schedule_preview"]["lines"]
        source = next(item for item in w.regular("2027-01-10")
                      if item["prescription_id"] == target["prescription_id"])
        return row["after"]["planned_doses"], source["rows"][0]["checks"][0]["reasons"]

    def test_a_total_change_returns_to_the_last_continued_row_even_when_it_starts_earlier(self):
        # 親を前日から始める通常の順と、同じ日の夕からにして子が先に並ぶ順。
        for start, first in (("2027-01-02", "morning"), ("2027-01-03", "evening")):
            for later, reason in (("stop", "stop"), ("open_end", "continuation_unknown"), (None, None)):
                with self.subTest(first=first, later=later):
                    w, old = self._new_patient_with_morning_evening_course()
                    links = [_item(previous=_ref(old), role="continue", start=start, first_timing=first),
                             _item(previous={"position": 1}, role="continue", start="2027-01-03", position=2)]
                    end = {} if later == "open_end" else {"ended_on": "2027-01-28"}
                    last = _bid(rp=2, start="2027-01-03", **end)
                    chain = w.create("2027-01-03", [_bid(start="2027-01-03", ended_on="2027-01-28"), last],
                                     changes=links)
                    total = _item("total", previous=_ref(old), role="continue", start="2027-01-04",
                                  ends_on="2027-01-05")
                    target = w.create("2027-01-04", [_bid(start="2027-01-04", ended_on="2027-01-05")],
                                      changes=[total])
                    if later == "stop":
                        w.create("2027-01-06", [_drug("C")], kind="temporary",
                                 changes=[_item("stop", previous=_ref(chain, 2))])
                    planned, reasons = self._planned_and_reasons(w, target)
                    self.assertEqual(planned, None if reason else 28)
                    self.assertEqual(reasons, [reason or "ended"])

    def test_consecutive_total_changes_pass_a_stop_on_whatever_their_start_order(self):
        for first in ("morning", "evening"):
            for stopped in (False, True):
                with self.subTest(first=first, stopped=stopped):
                    w, old = self._new_patient_with_morning_evening_course()

                    def change(prior, issued, **fields):
                        total = _item("total", previous=_ref(prior), role="continue", start="2027-01-04",
                                      ends_on="2027-01-05", **fields)
                        return w.create(issued, [_bid(start="2027-01-04", ended_on="2027-01-05")], changes=[total])

                    target = change(change(old, "2027-01-04", first_timing=first), "2027-01-05")
                    if stopped:
                        w.create("2027-01-06", [_drug("C")], kind="temporary",
                                 changes=[_item("stop", previous=_ref(old))])
                    planned, reasons = self._planned_and_reasons(w, target)
                    self.assertEqual((planned, reasons), (None, ["stop"]) if stopped else (28, ["ended"]))

    def test_a_restart_or_total_change_retires_every_row_continued_from_that_course(self):
        for depth in (1, 2):
            for later in (None, "resume", "total", "expired_total"):
                with self.subTest(depth=depth, later=later):
                    w, old = self._new_patient_with_morning_evening_course()
                    prior = old
                    for day in ("2027-01-03", "2027-01-04")[:depth]:
                        link = _item(previous=_ref(prior), role="continue", start=day)
                        prior = w.create(day, [_bid(start=day, ended_on="2027-01-28")], changes=[link])
                    if later == "resume":
                        w.create("2027-01-06", [_drug("C")], kind="temporary",
                                 changes=[_item("stop", previous=_ref(old))])
                        change = _item("resume", previous=_ref(old), role="continue", start="2027-01-08")
                    elif later:
                        end = "2027-01-09" if later == "expired_total" else "2027-01-20"
                        change = _item("total", previous=_ref(old), role="continue", start="2027-01-08",
                                       ends_on=end)
                    if later:
                        w.create("2027-01-08", [_drug("A", amount="3", slots=("morning", "evening"))],
                                 kind="temporary", changes=[change])
                    source = next(item for item in w.regular("2027-01-10")
                                  if item["prescription_id"] == prior["prescription_id"])
                    retired = later in ("resume", "total")
                    self.assertEqual(source["positions"], [] if retired else [1])
                    self.assertEqual(source["rows"][0]["checks"][0]["reasons"],
                                     ["superseded"] if retired else [])

    def test_an_independent_new_instruction_does_not_inherit_through_an_expired_restart(self):
        for recreated in (True, False):
            with self.subTest(recreated=recreated):
                w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
                old = w.create("2027-01-01", [_drug("A")])
                items = [_item("resume", previous=_ref(old), role="continue", start="2027-01-01",
                               ends_on="2027-01-02")]
                if recreated:
                    items.append(_item("none", role="new", start="2027-01-03"))
                w.create("2027-01-02", [_drug("A", amount="2")], changes=items)
                w.create("2027-01-06", [_drug("C")], kind="temporary",
                         changes=[_item("stop", previous=_ref(old))])
                source, = w.regular("2027-01-07")
                self.assertEqual(source["positions"], [1] if recreated else [])
                self.assertEqual("stop" in source["rows"][0]["checks"][0]["reasons"], not recreated)

    def test_a_row_continued_from_an_ended_total_change_receives_later_decisions_on_its_source(self):
        cases = ((None, None, []), ("2027-01-08", "stop", ["stop"]), ("2027-01-04", "stop", []),
                 ("2027-01-08", "resume", ["superseded"]))
        for day, relation, reasons in cases:
            for again in (False, True):
                with self.subTest(day=day, relation=relation, again=again):
                    w, old = self._new_patient_with_morning_evening_course()

                    def change(prior, start, kind, end):
                        item = _item(kind, previous=_ref(prior), role="continue", start=start,
                                     **({"ends_on": end} if kind == "total" else {}))
                        return w.create(start, [_bid(start=start, ended_on=end)], changes=[item])

                    total = change(old, "2027-01-04", "total", "2027-01-05")
                    target = change(total, "2027-01-05", "none", "2027-01-28")
                    if again:
                        target = change(total, "2027-01-06", "total", "2027-01-07")
                    if relation:
                        item = _item(relation, previous=_ref(old), start=day,
                                     **({"role": "continue"} if relation == "resume" else {}))
                        w.create(day, [_drug("A" if relation == "resume" else "C")], kind="temporary",
                                 changes=[item])
                    planned, found = self._planned_and_reasons(w, target)
                    if again:
                        # 続く総量変更は戻り先の行に同じ判断を受ける。置き換え自体は期間終了の理由を変えない。
                        stopped = relation == "stop" and day == "2027-01-08"
                        # 別の版の期限切れの行を経て戻るため、中止がなくても継続は未確認。
                        self.assertEqual((planned, found), (None, ["stop" if stopped else "continuation_unknown"]))
                    else:
                        self.assertEqual(found, reasons)
                        self.assertEqual(planned, None if "stop" in reasons else 28)

    def test_every_ended_total_change_on_one_row_is_checked_after_the_rows_it_returns_to(self):
        for first, stopped in (("morning", False), ("morning", True), ("evening", False), ("evening", True)):
            with self.subTest(first=first, stopped=stopped):
                w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
                period = dict(started_on="2027-01-01", ended_on="2027-01-28")
                old = w.create("2027-01-01", [_drug("A", rp, slots=("morning", "evening"), amount="2", **period)
                                              for rp in (1, 2)])

                def total(prior, start, end, position=1, **fields):
                    return _item("total", previous=_ref(prior, position), role="continue", start=start,
                                 ends_on=end, **fields)

                middle = w.create("2027-01-04", [_bid(start="2027-01-04", ended_on="2027-01-05")],
                                  changes=[total(old, "2027-01-04", "2027-01-05", 2, first_timing=first)])
                target = w.create("2027-01-05", [_bid(start="2027-01-04", ended_on="2027-01-07")], changes=[
                    total(middle, "2027-01-04", "2027-01-05"), total(old, "2027-01-06", "2027-01-07")])
                if stopped:
                    w.create("2027-01-08", [_drug("C")], kind="temporary",
                             changes=[_item("stop", previous=_ref(old, 2), start="2027-01-08")])
                planned, reasons = self._planned_and_reasons(w, target)
                self.assertEqual(planned, None if stopped else 28)
                self.assertEqual("stop" in reasons, stopped)

    def test_an_independent_instruction_keeps_the_source_of_a_continuation_still_in_effect(self):
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                w, old = self._new_patient_with_morning_evening_course()
                items = [_item(previous=_ref(old), role="continue", start="2027-01-03"),
                         _item(role="new", start="2027-01-04")]
                target = w.create("2027-01-03", [_bid(start="2027-01-03", ended_on="2027-01-28")], changes=items)
                if stopped:
                    w.create("2027-01-06", [_drug("C")], kind="temporary",
                             changes=[_item("stop", previous=_ref(old))])
                _, reasons = self._planned_and_reasons(w, target)
                self.assertEqual("stop" in reasons, stopped)

    def test_a_cycle_through_a_total_change_and_a_continuation_ends_with_the_stop_on_both_rows(self):
        w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
        links = [_item("total", previous={"position": 2}, role="continue", start="2027-01-03", position=1,
                       ends_on="2027-01-04"),
                 _item(previous={"position": 1}, role="continue", start="2027-01-05", position=2)]
        rx = w.create("2027-01-03", [_bid(rp=rp, start="2027-01-01", ended_on="2027-01-28") for rp in (1, 2)],
                      changes=links)
        w.create("2027-01-08", [_drug("C")], kind="temporary",
                 changes=[_item("stop", previous=_ref(rx, 2), start="2027-01-08")])
        source, = w.regular("2027-01-10")
        self.assertEqual(source["positions"], [])
        for row in source["rows"]:
            self.assertIn("stop", row["checks"][0]["reasons"])

    def test_a_restart_of_an_ended_total_change_row_applies_to_what_returns_through_it(self):
        for decision, day, continued, again in (
                ("confirmed", "2027-01-08", False, False), ("confirmed", "2027-01-08", True, False),
                ("pending", "2027-01-08", False, False), ("pending", "2027-01-08", True, False),
                ("confirmed", "2027-01-08", False, True), ("confirmed", "2027-01-06", False, False),
                ("confirmed", "2027-01-06", True, False)):
            with self.subTest(decision=decision, day=day, continued=continued, again=again):
                w, old = self._new_patient_with_morning_evening_course()
                total = w.create("2027-01-04", [_bid(start="2027-01-04", ended_on="2027-01-05")], changes=[
                    _item("total", previous=_ref(old), role="continue", start="2027-01-04", ends_on="2027-01-05")])
                target = total
                if continued:
                    target = w.create("2027-01-05", [_bid(start="2027-01-05", ended_on="2027-01-28")], changes=[
                        _item(previous=_ref(total), role="continue", start="2027-01-05")])
                stop = _item("stop", previous=_ref(old), start="2027-01-06", confirmation=decision,
                             **({"pending_reason": "evidence"} if decision == "pending" else {}))
                w.create("2027-01-06", [_drug("C")], kind="temporary", changes=[stop])
                w.create(day, [_drug("A", amount="3", slots=("morning", "evening"))], kind="temporary",
                         changes=[_item("resume", previous=_ref(total), role="continue", start=day)])
                if again:
                    w.create("2027-01-09", [_drug("A", amount="3", slots=("morning", "evening"))], kind="temporary",
                             changes=[_item(previous=_ref(total), role="continue", start="2027-01-09")])
                planned, reasons = self._planned_and_reasons(w, target)
                if continued and day == "2027-01-08":
                    # 再開が指すのは総量変更の行で、置き換えられた継続行の試算は保留しない。
                    self.assertEqual(planned, 28)
                held = sorted({"stop", "pending", "conflict"} & set(reasons))
                self.assertEqual(held, ["conflict"] if day == "2027-01-06" else [], reasons)

    def test_an_unconfirmed_continuation_does_not_drop_the_confirmed_source_of_a_row(self):
        for confirmation, stopped, held in (("pending", 0, "stop"), ("pending", 1, "pending"), ("pending", None, None),
                                            ("confirmed", 0, None), ("confirmed", 1, "stop")):
            with self.subTest(confirmation=confirmation, stopped=stopped):
                w, first = self._new_patient_with_morning_evening_course()
                second = w.create("2027-01-02", [_bid(start="2027-01-02", ended_on="2027-01-28")])
                extra = {"pending_reason": "evidence"} if confirmation == "pending" else {}
                links = [_item(previous=_ref(first), role="continue", start="2027-01-03"),
                         _item(previous=_ref(second), role="continue", start="2027-01-05",
                               confirmation=confirmation, **extra)]
                target = w.create("2027-01-03", [_bid(start="2027-01-03", ended_on="2027-01-28")], changes=links)
                if stopped is not None:
                    w.create("2027-01-06", [_drug("C")], kind="temporary",
                             changes=[_item("stop", previous=_ref((first, second)[stopped]))])
                planned, reasons = self._planned_and_reasons(w, target)
                self.assertEqual("stop" in reasons, held == "stop", reasons)
                if stopped is not None and held:
                    self.assertIsNone(planned)

    def test_an_unconfirmed_instruction_does_not_cut_the_return_of_a_total_change(self):
        for other, start, held in ((None, None, "stop"), ("pending", "2027-01-03", "stop"),
                                   ("pending", "2027-01-04", "stop"), ("total", None, "pending")):
            for stopped in (False, True):
                with self.subTest(other=other, start=start, stopped=stopped):
                    w, old = self._new_patient_with_morning_evening_course()
                    second = w.create("2027-01-02", [_bid(start="2027-01-02", ended_on="2027-01-28")])
                    unsure = {"confirmation": "pending", "pending_reason": "evidence"}
                    items = [_item("total", previous=_ref(old), role="continue", start="2027-01-04",
                                   ends_on="2027-01-05", **(unsure if other == "total" else {}))]
                    if other == "pending":
                        items.append(_item(previous=_ref(second), role="continue", start=start, **unsure))
                    total = w.create("2027-01-04", [_bid(start="2027-01-04", ended_on="2027-01-05")], changes=items)
                    target = w.create("2027-01-06", [_bid(start="2027-01-06", ended_on="2027-01-28")], changes=[
                        _item(previous=_ref(total), role="continue", start="2027-01-06")])
                    if stopped:
                        w.create("2027-01-08", [_drug("C")], kind="temporary",
                                 changes=[_item("stop", previous=_ref(old), start="2027-01-08")])
                    planned, reasons = self._planned_and_reasons(w, target)
                    self.assertEqual({"stop", "pending"} & set(reasons), {held} if stopped else set(), reasons)
                    self.assertEqual(planned, None if stopped else 28)

    def test_an_instruction_that_defines_a_row_does_not_retire_that_row(self):
        for stopped in (False, True):
            with self.subTest(shape="continuation_then_total", stopped=stopped):
                w, old = self._new_patient_with_morning_evening_course()
                items = [_item(previous=_ref(old), role="continue", start="2027-01-03"),
                         _item("total", previous=_ref(old), role="continue", start="2027-01-06",
                               ends_on="2027-01-20")]
                target = w.create("2027-01-03", [_bid(start="2027-01-03", ended_on="2027-01-28")], changes=items)
                if stopped:
                    w.create("2027-01-08", [_drug("C")], kind="temporary",
                             changes=[_item("stop", previous=_ref(old), start="2027-01-08")])
                _, reasons = self._planned_and_reasons(w, target)
                self.assertNotIn("superseded", reasons)
            with self.subTest(shape="total_only", stopped=stopped):
                w, old = self._new_patient_with_morning_evening_course()
                # 総量変更が試算の期間を覆う間は、元の行に戻らない。
                target = w.create("2027-01-03", [_bid(start="2027-01-03", ended_on="2027-02-28")], changes=[
                    _item("total", previous=_ref(old), role="continue", start="2027-01-06", ends_on="2027-02-28")])
                if stopped:
                    w.create("2027-01-08", [_drug("C")], kind="temporary",
                             changes=[_item("stop", previous=_ref(old), start="2027-01-08")])
                planned, reasons = self._planned_and_reasons(w, target)
                self.assertEqual((planned, reasons), (28, []))
            with self.subTest(shape="expired_restart_then_total", stopped=stopped):
                w, old = self._new_patient_with_morning_evening_course()
                second = w.create("2027-01-01", [_bid(start="2027-01-01", ended_on="2027-01-28")])
                items = [_item("resume", previous=_ref(old), role="continue", start="2027-01-01",
                               ends_on="2027-01-02"),
                         _item("total", previous=_ref(second), role="continue", start="2027-01-03",
                               ends_on="2027-01-20")]
                target = w.create("2027-01-02", [_bid(start="2027-01-01", ended_on="2027-01-28")], changes=items)
                if stopped:
                    w.create("2027-01-06", [_drug("C")], kind="temporary",
                             changes=[_item("stop", previous=_ref(old), start="2027-01-06")])
                _, reasons = self._planned_and_reasons(w, target)
                self.assertNotIn("stop", reasons)

    def _evening_trial(self):
        # 移した先と用法まで同じ夕だけの行。用法が違うと前回の行に対応づかず、中止を照合できない。
        return _drug("A", slots=("evening",), started_on="2027-01-10", **_SUPPER)

    def _moved_to_evening(self, shape):
        """朝だけの旧行 old から、夕の行へ移して続けた処方を作る。other は無関係な旧行。"""
        w = _World(self.db, staff_and_patient=(self.actor, patient(self.db, self.actor)["patient_id"]))
        period = dict(started_on="2027-01-01", ended_on="2027-01-28")
        old = w.create("2027-01-01", [_drug("A", **period)])
        other = w.create("2027-01-01", [_drug("D", **period)], kind="temporary")

        def evening(day, *changes):
            return w.create(day, [_drug("A", slots=("evening",), started_on=day, ended_on="2027-01-28", **_SUPPER)],
                            changes=list(changes))

        if shape == "continuation":
            moved = evening("2027-01-02", _item("stop", previous=_ref(old), start="2027-01-02"),
                            _item("resume", previous=_ref(old), role="continue", start="2027-01-03"))
            target = evening("2027-01-04", _item(previous=_ref(moved), role="continue", start="2027-01-04"))
        else:
            target = evening("2027-01-04", _item("total", previous=_ref(old), role="continue", start="2027-01-04",
                                                 ends_on="2027-01-05"))
            if shape == "total_continued":
                target = evening("2027-01-05", _item(previous=_ref(target), role="continue", start="2027-01-05"))
        return w, old, other, target

    def test_a_later_instruction_on_the_old_row_reaches_rows_moved_to_another_slot(self):
        for shape in ("continuation", "total", "total_continued"):
            for relation in ("switch", "replace", "resume"):
                for where in ("evening", "morning", "other"):
                    if relation == "resume" and shape != "continuation":
                        continue
                    with self.subTest(shape=shape, relation=relation, where=where):
                        w, old, other, target = self._moved_to_evening(shape)
                        prior = other if where == "other" else old
                        drug = "A" if relation == "resume" else "B"
                        if where == "other" and relation == "resume":
                            drug = "D"
                        item = _item(relation, previous=_ref(prior), role="continue", start="2027-01-06",
                                     **({} if relation == "switch" else {"ends_on": "2027-01-07"}))
                        slot = "morning" if where == "morning" else "evening"
                        w.create("2027-01-06", [_drug(drug, slots=(slot,))], kind="temporary", changes=[item])
                        planned, reasons = self._planned_and_reasons(w, target, self._evening_trial())
                        source = next(found for found in w.regular("2027-01-10")
                                      if found["prescription_id"] == target["prescription_id"])
                        hit = where == "evening"
                        # 期間が終わった総量変更の行は、判断がなくても定期候補にしない。
                        self.assertEqual(source["positions"], [] if hit or shape == "total" else [1], reasons)
                        if not hit:
                            self.assertEqual(planned, 14)
                        else:
                            # 再開で置き換えられた継続行は候補から外すが、試算は保留しない。
                            self.assertEqual(planned, 14 if relation == "resume" else None)

    def test_a_restart_moved_to_another_slot_releases_an_earlier_pending_decision(self):
        for restarted in (False, True):
            with self.subTest(restarted=restarted):
                w, old, _, target = self._moved_to_evening("total")
                pending = _item("switch", previous=_ref(old), role="continue", start="2027-01-06",
                                confirmation="pending", pending_reason="evidence")
                w.create("2027-01-06", [_drug("B", slots=("evening",))], kind="temporary", changes=[pending])
                if restarted:
                    resume = _item("resume", previous=_ref(old), role="continue", start="2027-01-08")
                    w.create("2027-01-08", [_drug("A", slots=("evening",))], kind="temporary", changes=[resume])
                planned, reasons = self._planned_and_reasons(w, target, self._evening_trial())
                self.assertEqual("pending" in reasons, not restarted, reasons)
                self.assertEqual(planned, 14 if restarted else None)

    def save(self, instructions, *lines, issued=FIRST):
        self.pid = patient(self.db, self.actor)["patient_id"]
        values = {"patient_id": self.pid, "issued_on": issued, "institution": "合成医院",
                  "lines": list(lines), "instructions": instructions}
        shown = pharmacy_api.write(self.db, "prescription.preview", {"values": values},
                                   actor=self.actor, registry=REGISTRY)
        saved = prescriptions.create(self.db, values, actor=self.actor, expected_digest=shown["digest"])
        self.assertEqual(expected.expected_next(self.db, self.pid), shown["expected_next"])
        return saved, shown["expected_next"]

    def visit(self, day, status="planned"):
        return homecare_visits.create(self.db, REGISTRY, {"patient_id": self.pid, "staff_id": self.actor,
                                      "kind": "pharmacy.home_visit", "visit_date": day, "status": status}, actor=self.actor)

    def save_without_countable_supply(self, instructions, **fields):
        _, preview = self.save(instructions, line(days=7, **fields), issued=ISSUED)
        visit = self.visit(EARLY)
        source, = observations.of_visit(self.db, self.pid, visit["visit_id"])
        self.assertEqual((source["countable"], source["longest_days"], source["skipped"]),
                         (False, None, {"schedule_uncertain": 1}))
        return preview

    def test_morning_end_keeps_the_ordinary_evening_in_the_course_forecasts_and_notices(self):
        with transaction(self.db):
            self.db.executemany("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                                "VALUES(?,'pharmacy','true',NULL,1,1)",
                                [(notices.SWITCHES[rule],) for rule in (notices.OVERDUE, notices.RUNOUT)])
        twice = {"timings": ["morning", "evening"]}
        cases = [({**twice, "ended_on": LAST}, "entered_end", "入力された服用終了日"),
                 (twice, "started_days", "服用開始日と日数"),
                 ({"code": "1012040400000000", "usage": "１日２回朝夕食後　服用"}, "started_days", "服用開始日と日数")]
        day = "2028-03-05"
        for fields, derivation, origin in cases:
            with self.subTest(fields=fields):
                instruction = _schedule(None, target={"scope": "rp", "number": 1}, timings=["morning"], ends_on=EARLY)
                rx, preview = self.save([instruction], line(days=7, started_on=FIRST, amount="2", per_day=2, **fields))
                self.assertEqual(preview, NEXT)
                self.assertEqual(candidates.route_needs(self.db, [self.pid])[self.pid],
                                 {"runout": NEXT, "source": derivation, "basis": rx["prescription_id"], "partial": False})
                visit = self.visit(day)
                source, = observations.of_visit(self.db, self.pid, visit["visit_id"])
                self.assertEqual((source["countable"], source["longest_days"], source["skipped"]),
                                 (False, None, {"schedule_uncertain": 1}))
                items = homecare_api.read(self.db, "pharmacy/life-timeline", {"patient": self.pid, "day": day},
                                          registry=REGISTRY, allowed=None)["items"]
                params = dict(patient=self.pid, visit=visit["visit_id"], actor=self.actor, version=visit["version"],
                              scope="all", handoff="1")
                ctx = dict(staff_id=self.actor, auth_method="session", resident=True)
                handoff = homecare_api.read(self.db, "pharmacy/onsite-checks", params, registry=REGISTRY,
                                            allowed=None, actor_context=ctx)["handoff"]["support"]["items"]
                for rows in (items, handoff):
                    self.assertEqual([row["timing"] for row in rows], ["evening"])
                view = timeline.timeline(self.db, self.pid, start=day, end=day, today=day)
                item, = view["rows"][0]["items"]
                _, (match,) = matching._course(self.db, self.pid)
                for entry in (item, match):
                    self.assertEqual((entry["mark"], entry["start"], entry["end"]), ("period", FIRST, LAST))
                self.assertFalse({"timings", "usage", "usage_read", "per_day", "schedule_instructions"} & match.keys())
                self.assertEqual([s["timings"] for s in item["schedules"]], [["morning"]])
                self.visit("2028-03-12")
                rows = [r for r in notices.rows(self.db, "2028-03-10") if r["patient_id"] == self.pid]
                self.assertCountEqual([(r["rule"], r["due"]) for r in rows],
                                      [(notices.OVERDUE, NEXT), (notices.RUNOUT, NEXT)])
                for row in rows:
                    self.assertIn(origin + "から計算", row["detail"])

    def test_unknown_morning_start_preserves_the_earlier_end_and_refuses_a_late_observed_runout(self):
        target = {"scope": "line", "number": 1}
        evening = _schedule(None, target=target, timings=["evening"], ends_on=LAST)
        for basis, later in ((None, [evening]), ("unknown", [evening]), ("unknown", [])):
            with self.subTest(basis=basis, evening=bool(later)):
                morning = _schedule(basis, target=target, timings=["morning"], ends_on=EARLY)
                self.assert_short_limit([*later, morning], NEXT, "schedule_uncertain")

    def test_unconfirmed_evening_cannot_erase_a_known_earlier_morning_end(self):
        target = {"scope": "line", "number": 1}
        morning = _schedule(None, target=target, timings=["morning"], ends_on=EARLY)
        evening = _schedule(None, target=target, timings=["evening"], status="unknown")
        del evening["value"]
        for order in ([morning, evening], [evening, morning]):
            with self.subTest(first=order[0]["status"]):
                self.assert_short_limit(order, "2028-03-06", "schedule_unconfirmed")
                needs = candidates.route_needs(self.db, [self.pid])[self.pid]
                self.assertTrue(needs["partial"])
                self.assertEqual(needs["runout"], "2028-03-06")

    def assert_short_limit(self, instructions, forecast, reason):
        rx, preview = self.save(instructions,
                                line(days=7, started_on=FIRST, timings=["morning", "evening"], per_day=2, amount="2"),
                                line("合成薬B", 2, drug_code="690000002", days=5, started_on=FIRST, timings=["morning"]))
        self.assertEqual(preview, forecast)
        visit = self.visit(FIRST, "done")
        source, = observations.of_visit(self.db, self.pid, visit["visit_id"])
        self.assertEqual((source["longest_days"], source["skipped"]), (5, {reason: 1}))
        saved = pharmacy_api.write(self.db, "supply-observation.save", {
            "expected_version": 0, "expected_basis_version": rx["version"], "confirm": True,
            "values": {"patient_id": self.pid, "visit_id": visit["visit_id"],
                       "basis_prescription_id": rx["prescription_id"], "remaining_days": 1,
                       "includes_visit_day": True, "covers": "previous"}},
            actor=self.actor, registry=REGISTRY)["record"]
        reading, = expected.correctable(self.db, self.pid)
        self.assertEqual(reading["observed"]["dates"], {"next": LAST, "runout": None})
        with self.assertRaises(InvalidFields) as refused:
            pharmacy_api.write(self.db, "supply.adjust", {
                "patient": self.pid, "kind": "runout", "date": LAST, "reason": "合成の残薬",
                "basis_prescription": rx["prescription_id"], "expected_basis_version": rx["version"],
                "observation": saved["observation_id"], "expected_observation_version": saved["version"]},
                actor=self.actor, registry=REGISTRY)
        self.assertEqual(refused.exception.fields, ["observation_id"])
        self.assertIsNone(self.db.execute("SELECT 1 FROM pharmacy_supply_adjustments").fetchone())

    def test_earlier_days_stay_visible_but_neither_span_is_a_single_daily_supply(self):
        morning = _daily("morning", "2028-03-01", "2028-03-07")
        evening = _daily("evening", "2028-03-04", "2028-03-07")
        for order in ([morning, evening], [evening, morning]):
            with self.subTest(first=order[0]["timings"]):
                self.assertEqual(self.save_without_countable_supply(order), "2028-03-08")
                # Only the morning instruction overlaps this window. Even the issue day is outside it.
                view = timeline.timeline(self.db, self.pid, start="2028-03-01", end="2028-03-03", today="2028-03-02")
                item = view["rows"][0]["items"][0]
                _, (match,) = matching._course(self.db, self.pid)
                for entry in (item, match):
                    self.assertEqual((entry["mark"], entry["start"], entry["end"]),
                                     ("period", "2028-03-01", "2028-03-07"))

    def test_calendar_days_never_turn_an_explicitly_unknown_start_into_the_line_start(self):
        morning = _schedule("specified_date", starts_on="2028-02-29", timings=["morning"])
        for duration in ({}, {"calendar_days": 7}):
            evening = _schedule("unknown", timings=["evening"])
            evening["value"].update(duration)
            for order in ([morning, evening], [evening, morning]):
                with self.subTest(duration=duration, first=order[0]["timings"]):
                    self.assertIsNone(self.save_without_countable_supply(order, started_on="2028-02-29"))
                    _, (match,) = matching._course(self.db, self.pid)
                    self.assertEqual((match["mark"], match["start"], match["end"]), ("unknown", None, None))


class ScheduleSpans(TestCase):
    def test_only_a_declared_and_uncovered_timing_contributes_the_line_period(self):
        morning = _daily("morning", FIRST, EARLY)
        noon = _daily("noon", FIRST, "2028-03-15")
        pending = {"status": "unknown", "timings": ["noon"]}
        for timings, instructions, end, reason in (
                (["morning"], [morning, noon, pending], EARLY, "schedule_end"),
                (["evening"], [morning, noon, pending], LAST, "started_days"),
                (["morning", "evening"], [dict(morning, timings=["morning", "evening"])], EARLY, "schedule_end"),
                (["morning", "evening"], [_schedule(None, ends_on=EARLY)], EARLY, "schedule_end"),
                ([], [morning], EARLY, "schedule_end")):
            with self.subTest(timings=timings, instructions=instructions):
                course = _course(*instructions, timings=timings, started_on=FIRST)
                found = expected.line_period(course, ISSUED)
                self.assertEqual((found["end"].isoformat(), found["derivation"]), (end, reason))
                self.assertEqual(observations._countable([course], ISSUED),
                                 ([(date.fromisoformat(FIRST), date.fromisoformat(end))], {}, []))

    def test_uncovered_evening_requires_its_own_dates_and_never_fills_a_morning_gap(self):
        first = _daily("morning", FIRST, EARLY)
        second = _daily("morning", "2028-03-04", LAST)
        for fields in ({}, {"started_on": FIRST, "interval_days": 2}):
            with self.subTest(fields=fields):
                course = _course(first, timings=["morning", "evening"], **fields)
                self.assertEqual(expected.line_period(course, ISSUED), {"mark": "unknown", "reason": "schedule_uncertain"})
                self.assertIsNone(expected.expected_after([course], ISSUED))
        for slots, mark in ((["morning"], "unknown"), (["morning", "evening"], "period")):
            with self.subTest(slots=slots):
                course = _course(second, first, timings=slots, started_on=FIRST, ended_on=LAST)
                found = expected.line_period(course, ISSUED)
                self.assertEqual((found["mark"], found.get("start")), (mark, FIRST if mark == "period" else None))
                self.assertEqual(expected.expected_after([course], ISSUED), NEXT)
                self.assertEqual(observations._countable([course], ISSUED),
                                 ([], {"schedule_uncertain": 1}, [(date(2028, 3, 2), date(2028, 3, 2))]))

    def test_identical_ordinary_and_scheduled_spans_count_once_and_do_not_hide_an_earlier_drug(self):
        course = _course(_daily("morning", FIRST, LAST), timings=["morning", "evening"], started_on=FIRST)
        other = _course(started_on=FIRST, days=5)
        observation = {"visit_date": FIRST, "remaining_days": 1, "includes_visit_day": True, "covers": "previous"}
        counted, skipped, uncertain = observations._countable([course, other], FIRST)
        self.assertEqual((len(counted), skipped, uncertain), (2, {}, []))
        self.assertEqual(observations._dates(observation, counted, uncertain), {"next": "2028-03-09", "runout": LAST})

    def test_an_undated_evening_cannot_discard_the_known_morning_limit_or_invent_a_forecast(self):
        morning = _daily("morning", FIRST, EARLY)
        evening = _schedule("unknown", timings=["evening"])
        other = _course(started_on=FIRST, days=5)
        observation = {"visit_date": FIRST, "remaining_days": 1, "includes_visit_day": True, "covers": "previous"}
        for instructions, start in (([morning], None), ([morning, evening], FIRST), ([evening, morning], FIRST)):
            with self.subTest(instructions=instructions):
                course = _course(*instructions, timings=["morning", "evening"], started_on=start)
                self.assertIsNone(expected.expected_after([course], ISSUED))
                self.assertEqual(expected.line_period(course, ISSUED), {"mark": "unknown", "reason": "schedule_uncertain"})
                counted, skipped, bounds = observations._countable([course, other], FIRST)
                self.assertEqual((len(counted), skipped, bounds),
                                 (1, {"schedule_uncertain": 1}, [(date(2028, 3, 2), date(2028, 3, 2))]))
                self.assertEqual(observations._dates(observation, counted, bounds), {"next": LAST, "runout": None})

    def test_only_exact_master_timings_and_manual_legacy_times_can_supply_the_missing_evening(self):
        official = line(usage="１日２回朝夕食後　服用", code="1012040400000000", per_day=2)
        legacy = {"timings": ["morning", "evening"], "usage_read": "manual"}
        for fields in (official, legacy):
            self.assertCountEqual(expected.line_timings(fields), ["morning", "evening"])
        for fields in (dict(official, usage="合成用法"), dict(official, per_day=1), dict(legacy, usage_read="rule"),
                       dict(official, direction=dict(official["direction"], edition="20200101"))):
            self.assertEqual(expected.line_timings(fields), [])

    def test_the_recorded_end_wins_without_moving_the_start_or_counting_identical_spans_twice(self):
        morning = _schedule("specified_date", starts_on="2028-03-01", timings=["morning"])
        morning["value"]["calendar_days"] = 7
        for start in ("2028-03-01", "2028-03-04"):
            evening = _daily("evening", start, "2028-03-07")
            for order in ((morning, evening), (evening, morning)):
                with self.subTest(start=start, first=order[0]["timings"]):
                    course = _course(*order)
                    found = expected.line_period(course, ISSUED)
                    self.assertEqual((found["start"], found["end"], found["derivation"]),
                                     ("2028-03-01", date(2028, 3, 7), "schedule_end"))
                    counted, _, _ = observations._countable([course], ISSUED)
                    self.assertEqual(counted, [(date(2028, 3, 1), date(2028, 3, 7))] if start == "2028-03-01" else [])

    def test_an_adjacent_span_follows_the_full_coverage_even_with_a_nested_shorter_course(self):
        morning = _daily("morning", "2028-03-01", "2028-03-05")
        noon = _daily("noon", "2028-03-02", "2028-03-03")
        evening = _daily("evening", "2028-03-06", "2028-03-07")
        course = _course(evening, noon, morning)
        found = expected.line_period(course, ISSUED)
        self.assertEqual((found["mark"], found["start"], found["end"]), ("period", "2028-03-01", date(2028, 3, 7)))
        self.assertEqual(observations._countable([course], ISSUED),
                         ([], {"schedule_uncertain": 1}, [(date(2028, 3, 3), date(2028, 3, 3))]))

    def test_disjoint_spans_keep_the_last_recorded_end_and_guard_the_first_possible_runout(self):
        morning = _daily("morning", "2028-03-01", "2028-03-02")
        evening = _daily("evening", "2028-03-04", "2028-03-07")
        other = _course(started_on="2028-03-01", days=5)
        for order in ((morning, evening), (evening, morning)):
            course = _course(*order)
            found = expected.line_period(course, ISSUED)
            self.assertEqual((found["mark"], found["reason"], found["recorded_end"]),
                             ("unknown", "schedule_uncertain", date(2028, 3, 7)))
            self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-08")
            counted, skipped, uncertain = observations._countable([course, other], ISSUED)
            self.assertEqual((len(counted), skipped), (1, {"schedule_uncertain": 1}))
            observation = {"visit_date": ISSUED, "remaining_days": 1, "includes_visit_day": True, "covers": "previous"}
            self.assertEqual(observations._dates(observation, counted, uncertain),
                             {"next": "2028-03-06", "runout": None})

    def test_a_calculated_end_beyond_a_gap_is_not_a_recorded_date(self):
        morning = _daily("morning", "2028-03-01", "2028-03-02")
        evening = _schedule("specified_date", starts_on="2028-03-04", timings=["evening"])
        evening["value"]["calendar_days"] = 4
        course = _course(morning, evening)
        found = expected.line_period(course, ISSUED)
        self.assertEqual(found["mark"], "unknown")
        self.assertNotIn("recorded_end", found)
        self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-08")

    def test_a_known_end_does_not_reinstate_the_line_start(self):
        for instruction, line_end in ((_schedule("unknown", ends_on="2028-03-07"), None),
                                      (_schedule("unknown"), "2028-03-07")):
            instruction["value"]["calendar_days"] = 7
            course = _course(instruction, started_on="2028-02-29", ended_on=line_end)
            self.assertEqual(expected.line_period(course, ISSUED),
                             {"mark": "unknown", "reason": "schedule_uncertain", "recorded_end": date(2028, 3, 7)})
            self.assertEqual(expected.expected_after([course], ISSUED), "2028-03-08")
            self.assertEqual(observations._countable([course], ISSUED)[0], [])
