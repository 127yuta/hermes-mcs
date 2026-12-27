"""Visit-date criteria across policy revisions, coverage switches and exception periods."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_checks
import pharmacy_count_exceptions as exceptions
import pharmacy_coverages
import pharmacy_requirements
import pharmacy_visit_limits as limits


class VisitLimits(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "care.db"
        self.db = self.enterContext(closing(kit.connect(path)))
        self.actor, self.pid = kit.staff_and_patient(self.db)

    def coverage(self, kind, start, end=""):
        pharmacy_coverages.create(self.db, {
            "patient_id": self.pid, "kind": kind, "started_on": start, "ended_on": end,
            "care_level": "要介護3" if kind == "care" else "", "confirmed_on": start,
            "confirmed_method": "card", "cert_valid_until": "", "note": "",
        }, actor=self.actor)

    def visits(self, *days):
        for day in days:
            row = homecare_visits.create(self.db, kit.REGISTRY, {
                "patient_id": self.pid, "staff_id": self.actor, "kind": "pharmacy.home_visit",
                "visit_date": f"2026-01-{day:02d}", "start_time": "10:00",
            }, actor=self.actor)
            homecare_visits.update(self.db, kit.REGISTRY, row["visit_id"], {"status": "done"},
                                   expected_version=row["version"], actor=self.actor)

    def check(self):
        return pharmacy_checks.run(self.db, kit.REGISTRY, "2026-01-01", "2026-01-31")

    def test_coverage_changes_on_visit_day(self):
        self.coverage("care", "2026-01-02", "2026-01-10")
        self.coverage("medical", "2026-01-11")
        self.visits(2, 4, 11, 12)
        result = self.check()
        self.assertEqual([(r["rule"], len(r["visits"])) for r in result],
                         [("pharmacy_spacing_care_six_days", 2), ("pharmacy_spacing_medical_weekly", 2)])

    def test_dated_revision(self):
        self.coverage("care", "2026-01-01")
        self.visits(2, 4, 10, 11, 12)
        future = limits.Rule("care_six_days", "week", 1, "care", since="2026-01-11", source="合成")
        with patch.object(limits, "RULES", (*limits.RULES, future)):
            result = self.check()
        self.assertEqual([r["detail"]["criterion"]["unit"] for r in result], ["gap", "week"])
        self.assertEqual(result[1]["detail"]["criterion"], future.evidence())
        self.assertNotEqual(result[0]["target_key"], result[1]["target_key"])

    def test_missing_coverage_shows_both_options_across_revisions(self):
        self.coverage("medical", "2026-01-01", "2026-01-02")
        self.visits(2, 4, 8, 11, 12)
        with homecare_store.transaction(self.db):
            exceptions.create_tx(self.db, self.pid, {"started_on": "2026-01-12"}, actor=self.actor)
        future = limits.Rule("care_six_days", "week", 1, "care", since="2026-01-11", source="合成")
        with patch.object(limits, "RULES", (*limits.RULES, future)):
            result = self.check()
            with patch("homecare_settings.value", return_value=True):
                office = self.check()
        item, = [r for r in result if r["rule"] == "pharmacy_no_coverage"]
        self.assertEqual(len(item["visits"]), 3)
        options = item["detail"]["coverage_options"]
        self.assertEqual([(o["first"], o["last"]) for o in options],
                         [("2026-01-04", "2026-01-08"), ("2026-01-11", "2026-01-11")])
        self.assertEqual([o["medical"]["unit"] for o in options], ["week", "week"])
        self.assertEqual(options[0]["care"]["unit"], "gap")
        self.assertEqual(options[1]["care"], future.evidence())
        self.assertNotIn("pharmacy_no_coverage", [r["rule"] for r in office])
        self.assertIn("pharmacy_spacing_six_days", [r["rule"] for r in office])

    def test_midmonth_exception(self):
        self.visits(1, 5, 10, 15, 20)
        with homecare_store.transaction(self.db):
            exceptions.create_tx(self.db, self.pid, {"started_on": "2026-01-20"}, actor=self.actor)
        result = pharmacy_requirements.check(self.db, kit.REGISTRY, self.pid, "2026-01")
        self.assertFalse(result["has_count_exception"])  # The first of the month, as labelled in the UI.
        self.assertNotIn("monthly_over", [item["code"] for item in result["items"]])
        self.assertEqual(result["monthly_criterion"]["value"], 8)
