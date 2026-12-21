"""介護保険の確認待ちで請求と集金を保留している患者の一覧を、完全合成の一時台帳で検査する。"""
from unittest.mock import patch

import homecare_api as api
import homecare_records as records
import homecare_visits as visits
import pharmacy_care_reviews as reviews
import pharmacy_coverages as periods
from test_homecare_visit_map import DAY, VisitMapCase


class CareHoldsTest(VisitMapCase):
    def setUp(self):
        super().setUp()
        clock = patch.object(visits, "site_today", return_value=DAY)
        clock.start()
        self.addCleanup(clock.stop)

    def holds(self, *, allowed=None, **params):
        return api.read(self.db, "pharmacy/care-holds", params, registry=self.registry, allowed=allowed)

    def patient(self, name):
        return records.create(self.db, "patient", {"name": name, "address": "合成住所1", "phone": "000"},
                              actor=self.actor, registry=self.registry)["patient_id"]

    def billing(self, pid):
        return api.read(self.db, "pharmacy/coverages", {"patient": pid}, registry=self.registry)["billing"]

    def review(self, pid, state, day=DAY, **values):
        return reviews.record(self.db, pid, {"state": state, "reviewed_on": day, **values},
                              expected_revision=self.billing(pid)["revision"], actor=self.clerk)

    def verified(self, pid, day=DAY, until="2027-07-31"):
        row = periods.create(self.db, {"patient_id": pid, "kind": "care", "started_on": "2026-01-01", "ended_on": "",
                                       "care_level": "要介護1", "confirmed_on": DAY, "cert_valid_until": until,
                                       "confirmed_method": "card"}, actor=self.actor)
        self.review(pid, "verified", day, coverage_id=row["coverage_id"], coverage_version=1, confirmed=True,
                    share_percent=20)
        return row

    def test_lists_the_same_holds_as_the_patient_page_oldest_application_first(self):
        clear, expired, changed = self.patient("合成 確認済み"), self.patient("合成 期限切れ"), self.patient("合成 訂正後")
        self.review(self.a, "applying", "2026-12-10")
        self.review(self.b, "changing", "2026-12-01")
        self.verified(clear)
        self.verified(expired, until="2026-12-20")
        row = self.verified(changed)
        periods.update(self.db, row["coverage_id"], {"care_level": "要介護3"}, expected_version=1, actor=self.clerk)
        data = self.holds()
        self.assertEqual(data["today"], DAY)
        self.assertEqual([(r["patient_id"], r["reason"], r["applied_on"]) for r in data["items"]],
                         [(self.b, "changing", "2026-12-01"), (self.a, "applying", "2026-12-10"),
                          (expired, "outside_period", None), (changed, "coverage_changed", None)])
        listed = {r["patient_id"]: r["reason"] for r in data["items"]}
        for pid in (self.a, self.b, clear, expired, changed, self.patient("合成 登録なし")):
            billing = self.billing(pid)
            self.assertEqual((billing["no_claim"], billing["reason"]), (pid in listed, listed.get(pid)))
        # The office list never carries certificate, share or level details.
        self.assertEqual({key for r in data["items"] for key in r},
                         {"patient_id", "name", "status", "reason", "applied_on"})

    def test_an_application_the_proof_does_not_settle_shows_its_own_date(self):
        self.review(self.a, "changing", "2026-12-15")
        self.review(self.a, "changing", "2026-12-01")
        self.verified(self.a, "2026-12-05")
        item, = self.holds()["items"]
        self.assertEqual((item["reason"], item["applied_on"]), ("changing", "2026-12-15"))

    def test_an_ended_patient_still_on_hold_stays_listed(self):
        self.review(self.a, "applying")
        records.update(self.db, "patient", self.a, {"status": "ended"}, expected_version=1, actor=self.actor,
                       registry=self.registry)
        self.assertEqual([(r["patient_id"], r["status"]) for r in self.holds()["items"]], [(self.a, "ended")])

    def test_launch_scope_and_chosen_patient_range_both_apply(self):
        for pid in (self.a, self.b, self.patient("合成 部屋なし")):
            self.review(pid, "applying")
        def shown(**params):
            return [r["patient_id"] for r in self.holds(**params)["items"]]
        self.assertEqual(len(shown()), 3)
        self.assertEqual(shown(allowed={11}), [self.a])
        self.assertEqual(shown(allowed=set()), [])
        self.assertEqual(shown(scope=f"person:{self.b}"), [self.b])
        self.assertEqual(shown(allowed={11}, scope=f"person:{self.b}"), [])
        self.assertEqual(shown(scope="mine", actor=self.clerk), [])
        with self.assertRaisesRegex(ValueError, "actor_required"):
            self.holds(scope="mine")
        with self.assertRaisesRegex(ValueError, "bad_scope"):
            self.holds(scope="unknown")

    def test_the_number_of_queries_does_not_grow_with_patients(self):
        def queries():
            seen = []
            self.db.set_trace_callback(seen.append)
            try:
                items = self.holds()["items"]
            finally:
                self.db.set_trace_callback(None)
            return len(items), len(seen)
        self.review(self.a, "applying")
        self.review(self.b, "applying")
        few = queries()
        for n in range(12):
            self.review(self.patient(f"合成 追加{n}"), "applying")
        many = queries()
        self.assertEqual((few[0], many[0]), (2, 14))
        self.assertEqual(few[1], many[1])
