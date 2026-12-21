"""担当・服薬期間・希望・時間指定を守る訪問提案。一時台帳と完全合成の道路・処方を使う。"""
from datetime import datetime
from unittest.mock import patch

import homecare_absences as absences
import homecare_preferences as preferences
import homecare_store as store
import homecare_team as team
import homecare_visits as visits
import pharmacy_prescriptions as prescriptions
import pharmacy_supply as supply
from rx_testkit import line
from test_homecare_visit_map import DAY, VisitMapCase


class SuggestionTest(VisitMapCase):
    def setUp(self):
        super().setUp()
        self.now = datetime.fromisoformat(DAY + "T07:30:00+09:00")
        clock = patch.object(visits, "site_now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def assign(self, pid):
        return team.assign(self.db, self.registry, pid, self.actor, "pharmacy.primary_pharmacist",
                           expected_assignments=[], actor=self.actor)

    def rx(self, pid, days=4, **extra):
        return prescriptions.create(self.db, {"patient_id": pid, "issued_on": DAY,
                                              "lines": [line(days=days, started_on=DAY)], **extra}, actor=self.actor)

    def prefer(self, pid, start="", end="", days="", version=0):
        with store.transaction(self.db):
            preferences.set_tx(self.db, pid, {"preferred_start": start, "preferred_end": end,
                                              "preferred_weekdays": days}, expected_version=version, actor=self.actor)

    def request(self, op="route.candidates", **params):
        return self.call(op, **{"staff": self.actor, "module": "pharmacy", **params})

    def test_primary_assignment_first_supply_gap_and_correction_without_private_detail(self):
        self.assign(self.a)
        self.assign(self.b)
        rx = self.rx(self.a, lines=[line("合成長期", days=14, started_on=DAY),
                                    line("合成短期", rp_no=2, days=4, started_on=DAY)])
        self.rx(self.b)
        result = self.request(allowed={11})
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual((item["day"], item["runout"]), ("2026-12-23", "2026-12-25"))
        self.assertNotIn("合成短期", str(result))
        self.assertNotIn("合成 <患者> 2", str(result))
        supply.adjust(self.db, {"patient_id": self.a, "kind": "runout", "adjusted_on": "2026-12-24",
                                "reason": "合成補正", "basis_prescription_id": rx["prescription_id"]},
                      actor=self.actor, registry=self.registry)
        result = self.request(patient_scope=f"person:{self.a}")
        self.assertNotIn("合成補正", str(result))
        self.assertEqual(result["items"][0]["day"], "2026-12-22")
        self.assertEqual(result["items"][0]["source"], "adjusted")
        self.assertEqual(self.request(allowed=set())["items"], [])

    def test_preferred_window_absence_and_conflicting_reservation_do_not_double_book(self):
        for pid in (self.a, self.b):
            self.assign(pid)
            self.rx(pid)
            self.prefer(pid, "10:00", "11:00", "0,1,2")
        absences.create(self.db, {"kind": "hospital", "patient_id": self.a,
                                   "started_on": "2026-12-23", "ended_on": "2026-12-23"}, actor=self.actor)
        result = self.request()
        self.assertEqual([r["day"] for r in result["items"]], ["2026-12-22", "2026-12-23"])
        self.visit(self.b, staff=False)
        result = self.request()
        self.assertEqual(result["items"][1]["reason"], "scheduled")
        self.assertEqual([r["patient_id"] for r in result["unassigned"]], [self.b])

    def test_missing_temporary_cancelled_and_past_supply_never_create_any_visit(self):
        self.assertFalse(self.request()["items"])
        self.assign(self.a)
        self.assign(self.b)
        self.rx(self.a, prescription_kind="temporary")
        rx = self.rx(self.b)
        self.assertEqual(self.request()["unknown"], 1)
        self.assertEqual(self.request(date="2026-12-26")["items"][0]["reason"], "due")
        prescriptions.void(self.db, rx["prescription_id"], "entry_error", "", expected_version=rx["version"], actor=self.actor)
        self.assertEqual(self.request()["unknown"], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM visits").fetchone()[0], 0)
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.request(staff=self.clerk)
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.request(actor=self.clerk)
        for params in ({"minutes": False}, {"buffer": -1}, {"date": "2026-12-20"}, {"lead_days": 0}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.request(**params)
