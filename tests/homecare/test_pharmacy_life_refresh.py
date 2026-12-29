"""曜日別の分担を開き直すときの照会範囲と、他の職員による変更の反映（合成）。"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
import uuid

import homecare_api
import homecare_external_visits as external
import homecare_links
import homecare_memos
from homecare_store import Conflict, transaction
import homecare_testkit as kit
import homecare_visits
import pharmacy_hearings
import pharmacy_life

DAY = "2026-12-21"


class LifeRefresh(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.db = self.enterContext(closing(kit.connect(Path(folder) / "care.db")))
        self.actor, self.pid = kit.staff_and_patient(self.db)
        self.other = kit.staff(self.db, self.actor, "合成の別職員", ("pharmacy.pharmacist",))["staff_id"]
        self.rule = dict(starts_on=DAY, ends_on="", weekdays=[0, 1], scene="breakfast", time_band="morning",
                         role="prepare", place="合成居間", source="合成の申告", **self.read(full=True)["supporters"][0])

    def read(self, day=DAY, *, full=False, allowed=None):
        params = dict(patient=self.pid, day=day)
        if not full:
            params["view"] = "day"
        return homecare_api.read(self.db, "pharmacy/life-support", params, registry=kit.REGISTRY, allowed=allowed)

    def save(self, values, old=None, *, actor=None, revision=None):
        actor = actor or self.actor
        kind = "exception" if "rule_id" in values else "rule"
        body = dict(actor=actor, request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
                    values=dict(values, patient_id=self.pid), supersedes=old and old[kind + "_id"],
                    expected_version=old["version"] if old else 0,
                    revision=self.read()["revision"] if revision is None else revision)
        return homecare_api.write(self.db, "pharmacy/life-" + kind + ".save", body, registry=kit.REGISTRY, allowed=None,
                                  actor_context=dict(staff_id=actor, resident=True, auth_method="session"))["record"]

    def compare(self, day=DAY):
        daily, history = self.read(day), self.read(day, full=True)
        self.assertTrue(daily["day_only"])
        for key in ("day", "patient_id", "items", "exceptions", "revision", "facts"):
            self.assertEqual(daily[key], history[key], key)
        used = {r["rule_id"] for r in daily["items"] + daily["exceptions"]}
        self.assertEqual(daily["rules"], [r for r in history["rules"] if r["rule_id"] in used])
        return daily

    def test_each_reopen_uses_only_the_day_but_checks_access_and_the_whole_revision(self):
        homecare_links.link(self.db, self.pid, 10, actor=self.actor)
        first = self.save(self.rule)
        initial = self.read(allowed={10})
        for day in ("2026-11-02", "2026-12-14", "2026-12-28"):
            record = self.save(dict(self.rule, starts_on=day, ends_on=day, weekdays=[]), actor=self.other)
            self.save(dict(rule_id=record["rule_id"], rule_version=1, day=day, kind="away",
                           status="confirmed", reason="合成の外泊"), actor=self.other)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            self.read(allowed={12})
        with self.assertRaises(Conflict):
            self.save(dict(ends_on=DAY), first, revision=initial["revision"])
        total = self.db.total_changes
        with patch.object(pharmacy_life, "_apply", wraps=pharmacy_life._apply) as apply:
            daily = self.read(allowed={10})
            self.assertEqual(daily, self.read(allowed={10}))
            timeline = homecare_api.read(self.db, "pharmacy/life-timeline", dict(patient=self.pid, day=DAY),
                                         registry=kit.REGISTRY, allowed={10})
        self.assertEqual(apply.call_count, 3)
        for call in apply.call_args_list:
            self.assertEqual((len(call.args[3]), len(call.args[1])), (1, 0))
        self.assertEqual(self.db.total_changes, total)
        self.assertEqual(timeline["rules"], daily["items"])
        self.assertNotEqual(initial["revision"], daily["revision"])
        self.assertEqual(self.compare(), daily)
        self.assertNotIn("changes", daily)
        self.assertEqual(len(self.read(full=True)["changes"]), 3)

    def test_original_versions_overnight_and_cancellation(self):
        rule = self.save(self.rule)
        change = dict(rule_id=rule["rule_id"], rule_version=1, day=DAY, starts_at=DAY + "T23:00",
                      ends_at="2026-12-22T00:00", kind="away", status="confirmed", reason="合成の外泊")
        saved = self.save(change)
        self.assertFalse(self.compare("2026-12-22")["exceptions"])
        saved = self.save(dict(change, ends_at="2026-12-22T01:00"), saved, actor=self.other)
        tomorrow = self.compare("2026-12-22")
        self.assertEqual(tomorrow["exceptions"][0]["exception_id"], saved["exception_id"])
        self.assertFalse(tomorrow["items"][0]["changed"])
        for end in ("2026-12-30", DAY):
            rule = self.save(dict(ends_on=end), rule)
            self.assertTrue(self.compare()["items"][0]["changed"])
        self.assertFalse(self.compare("2026-12-22")["items"])
        self.save(dict(self.rule, role="check"), rule, actor=self.other)
        self.assertFalse(self.compare()["items"][0]["changed"])
        self.save(dict(change, status="cancelled"), saved, actor=self.other)
        self.assertFalse(self.compare()["exceptions"])
        self.assertFalse(self.compare("2026-12-22")["exceptions"])

    def test_source_edit_is_visible_without_a_rule_revision(self):
        with transaction(self.db):
            plan = external.create_tx(self.db, kit.REGISTRY, dict(patient_id=self.pid, kind="daycare",
                                      rule="weekly", weekday=0, start_date=DAY, start_time="09:00", end_time="16:00"),
                                      actor=self.actor)
        self.save(dict(self.rule, weekdays=[], external_id=plan["external_id"], external_version=1))
        initial = self.compare()
        with transaction(self.db):
            external.update_tx(self.db, kit.REGISTRY, plan["external_id"], {"weekday": 1},
                               expected_version=1, actor=self.other)
        daily = self.compare()
        self.assertEqual(initial["revision"], daily["revision"])
        self.assertFalse(initial["items"][0]["stale"])
        self.assertTrue(daily["items"][0]["stale"])
        self.assertFalse(daily["items"][0]["supporter"])
        self.assertFalse(self.compare("2026-12-22")["items"])

    def test_withdrawal_removes_the_quote_from_both_daily_views(self):
        visit = homecare_visits.create(self.db, kit.REGISTRY, dict(patient_id=self.pid, staff_id=self.actor,
                                       kind="pharmacy.home_visit", visit_date=DAY), actor=self.actor)
        homecare_memos.add(self.db, visit["visit_id"], "合成の朝の準備と昼の支援", actor=self.actor)
        request = dict(actor=self.actor, patient=self.pid, visit=visit["visit_id"])
        source, = homecare_api.read(self.db, "pharmacy/hearings", dict(request, sources="1"),
                                    registry=kit.REGISTRY, allowed=None)["sources"]
        fact = {k: source[k] for k in pharmacy_hearings.ORIGIN}
        fact.update(speaker="patient", subject="patient", kind="statement", certainty="direct",
                    observed_on=DAY, purposes=["profile"])

        def post(op, **values):
            return homecare_api.write(self.db, "pharmacy/hearing." + op, dict(request, expected_visit_version=1, **values),
                                      registry=kit.REGISTRY, allowed=None, actor_context=dict(
                                          staff_id=self.actor, resident=True, auth_method="session"))["record"]["fact_ids"]

        first, other = post("save", facts=[dict(fact, start=0, end=7), dict(fact, start=8, end=12)])
        self.save(dict(self.rule, fact_id=first, fact_version=1, source=""))
        before = self.compare()
        self.assertEqual({r["fact_id"] for r in before["facts"]}, {first, other})
        with patch.object(pharmacy_hearings, "available", wraps=pharmacy_hearings.available) as available:
            item, = pharmacy_life.schedule(self.db, self.pid, DAY)["items"]
            self.assertEqual(available.call_args.kwargs["ids"], {first})
            self.assertEqual(item["fact"]["quote"], source["body"][:7])
        post("withdraw", id=first, expected_version=1, reason="合成の撤回")
        after = self.compare()
        self.assertEqual(before["revision"], after["revision"])
        self.assertEqual([r["fact_id"] for r in after["facts"]], [other])
        for view in (after, pharmacy_life.schedule(self.db, self.pid, DAY)):
            self.assertTrue(view["items"][0]["stale"])
            self.assertIsNone(view["items"][0]["fact"])
