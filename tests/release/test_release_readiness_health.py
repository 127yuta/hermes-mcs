"""合成した集計値だけで、公開前後の比較と復旧判定を確認する。"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "development"))
try:
    from release_readiness_health import check_health, check_recovery
finally:
    sys.path.pop(0)


def _window(end):
    areas = {
        "mcs_collection": dict(samples=8, last_success_at=end - 2, delay_seconds=3, failures=0),
        "ai_analysis": dict(samples=10, pending=3, oldest_wait_seconds=8, failures=0),
        "patient_context": dict(samples=10, pending=1, oldest_wait_seconds=2, stalled=0, updated=10),
        "notifications": dict(samples=2, delivered=2, unknown=0, failed=0, duplicates=0),
        "local_llm": dict(samples=6, duration_ms=5, memory_bytes=2048, failures=0),
        "database": dict(samples=3, locks=0, integrity_errors=0, foreign_key_errors=0, write_failures=0),
        "scheduled_jobs": dict(samples=4, last_success_at=end - 3, missed=0, failures=0),
        "machisoi": dict(samples=2, startup_failures=0, operation_errors=0, duration_ms=20),
        "backup": dict(samples=1, last_success_at=end - 40, failures=0, verification_failures=0),
        "disk": dict(samples=1, free_bytes=5000, growth_bytes=-1),
    }
    return {"end_at": end, "window_seconds": 100, "areas": areas}


def _health():
    return dict(phase="after_update", same_conditions=True, before=_window(1000), after=_window(1200),
                cycle_seconds=60, decisions={})


class HealthTest(unittest.TestCase):
    def test_neither_permanent_failure_nor_subcycle_is_acceptable(self):
        for area in ("ai_analysis", "local_llm", "notifications", "patient_context"):
            facts = _health()
            for side in ("before", "after"):
                row = facts[side]["areas"][area]
                if area == "notifications":
                    row.update(failed=row["samples"], delivered=0)
                elif area == "patient_context":
                    row.update(updated=0)
                else:
                    row.update(failures=row["samples"])
            facts["decisions"][area] = "accept"
            self.assertIn(f"health_{area}_all_failed", check_health(facts)["blockers"])
        facts = _health()
        for side in ("before", "after"):
            facts[side]["areas"]["ai_analysis"]["failures"] = 1
            facts[side]["areas"]["patient_context"]["updated"] = 9
        self.assertIn("health_ai_analysis_decision_required", check_health(facts)["blockers"])
        self.assertIn("health_patient_context_decision_required", check_health(facts)["blockers"])
        for side in ("before", "after"):
            facts[side]["window_seconds"] = 1
        self.assertIn("health_incomplete_cycle", check_health(facts)["blockers"])

    def test_rates_and_relative_last_success_use_each_window(self):
        facts = _health()
        facts["phase"] = "after_publish"
        facts["before"]["areas"]["ai_analysis"]["failures"] = 1
        facts["after"]["areas"]["ai_analysis"].update(samples=40, failures=2)
        facts["decisions"]["ai_analysis"] = "accept"
        report = check_health(facts)
        self.assertTrue(report["ok"], report["blockers"])
        self.assertEqual(len(report["areas"]), 10)
        self.assertEqual(report["areas"]["ai_analysis"]["after"]["failure_rate"], 0.05)
        facts["after"]["areas"]["mcs_collection"]["last_success_at"] = 1190
        report = check_health(facts)
        self.assertEqual(report["areas"]["mcs_collection"]["regressions"], ["last_success_age_seconds"])
        self.assertFalse(report["ok"])

    def test_zero_deliveries_are_neither_missing_nor_successful(self):
        facts = _health()
        areas = facts["after"]["areas"]
        areas["notifications"] = {"samples": 0}
        report = check_health(facts)
        self.assertTrue(report["ok"], report["blockers"])
        self.assertEqual(report["areas"]["notifications"]["after"],
                         {"status": "no_observations", "samples": 0})
        del areas["notifications"]
        report = check_health(facts)
        self.assertEqual(report["areas"]["notifications"]["status"], "unmeasured")
        self.assertFalse(report["ok"])

    def test_zero_before_does_not_mask_new_delivery_failures(self):
        facts = _health()
        facts["before"]["areas"]["notifications"] = {"samples": 0}
        facts["after"]["areas"]["notifications"].update(delivered=1, failed=1)
        report = check_health(facts)
        self.assertEqual(report["areas"]["notifications"]["status"], "no_baseline")
        self.assertIn("health_notifications_decision_required", report["blockers"])

    def test_disabled_function_requires_both_sides(self):
        facts = _health()
        facts["before"]["areas"]["local_llm"] = {"applicable": False}
        self.assertIn("health_local_llm_scope_changed", check_health(facts)["blockers"])
        facts["after"]["areas"]["local_llm"] = {"applicable": False}
        report = check_health(facts)
        self.assertTrue(report["ok"])
        self.assertEqual(report["areas"]["local_llm"]["status"], "not_applicable")

    def test_empty_events_cannot_hide_missing_checks_or_queue_stalls(self):
        for area in ("database", "machisoi", "backup", "disk", "mcs_collection", "scheduled_jobs",
                     "ai_analysis", "patient_context"):
            with self.subTest(area=area):
                facts = _health()
                facts["after"]["areas"][area] = {"samples": 0}
                self.assertIn(f"health_{area}_unmeasured", check_health(facts)["blockers"])
        facts = _health()
        facts["after"]["areas"]["patient_context"] = dict(samples=0, pending=4, oldest_wait_seconds=3, stalled=2)
        report = check_health(facts)
        self.assertEqual(report["areas"]["patient_context"]["regressions"],
                         ["pending", "oldest_wait_seconds", "stalled"])
        self.assertFalse(report["ok"])

    def test_degradation_stays_visible_after_a_decision(self):
        facts = _health()
        after = facts["after"]["areas"]
        after["patient_context"].update(updated=8)
        after["notifications"].update(delivered=1, failed=1)
        after["disk"].update(free_bytes=4999, growth_bytes=1)
        report = check_health(facts)
        self.assertEqual(report["areas"]["patient_context"]["regressions"], ["update_success_rate"])
        self.assertEqual(report["areas"]["notifications"]["regressions"], ["delivery_success_rate", "failure_rate"])
        self.assertEqual(report["areas"]["disk"]["regressions"], ["free_bytes", "growth_bytes"])
        self.assertIn("health_disk_decision_required", report["blockers"])
        facts["decisions"].update(patient_context="accept", disk="accept", notifications="investigate")
        self.assertIn("health_notifications_investigate", check_health(facts)["blockers"])
        facts["decisions"]["notifications"] = "accept"
        report = check_health(facts)
        self.assertTrue(report["ok"])
        self.assertEqual(report["areas"]["disk"]["status"], "degraded")

    def test_unresolved_safety_checks_cannot_be_accepted(self):
        for area, metric in (("notifications", "duplicates"), ("notifications", "unknown"),
                             ("database", "integrity_errors"), ("database", "foreign_key_errors"),
                             ("database", "write_failures"), ("machisoi", "startup_failures"),
                             ("backup", "verification_failures")):
            with self.subTest(area=area, metric=metric):
                facts = _health()
                facts["decisions"] = {area: "accept"}
                for window in ("before", "after"):
                    row = facts[window]["areas"][area]
                    row[metric] = 1
                    if metric == "unknown":
                        row["delivered"] = 1
                self.assertIn(f"health_{area}_unsafe", check_health(facts)["blockers"])

    def test_rejects_incomparable_and_malformed_windows_without_echoing_text(self):
        for updates in ({"window_seconds": 50}, {"end_at": 1099}, {"end_at": 900}, {"end_at": True}):
            facts = _health()
            facts["after"].update(updates)
            self.assertFalse(check_health(facts)["ok"])
        facts = _health()
        facts["same_conditions"] = 1
        facts["after"]["areas"]["disk"]["free_bytes"] = 1
        report = check_health(facts)
        self.assertFalse(report["ok"])
        self.assertEqual(report["areas"]["disk"]["status"], "incomparable")
        self.assertEqual(report["areas"]["disk"]["regressions"], [])
        for updates in ({"samples": True}, {"delivered": 1}, {"duplicates": -1},
                        {"samples": 0}, {"failed": "SYNTHETIC"}, {"SYNTHETIC": 1}):
            facts = _health()
            facts["after"]["areas"]["notifications"].update(updates)
            report = check_health(facts)
            self.assertIn("health_notifications_invalid", report["blockers"])
            self.assertNotIn("SYNTHETIC", json.dumps(report))


def _recovery(**changes):
    return dict(method="C", backup_at=800, restorable=True, foreign_keys_ok=True, loss_scope="none",
                production_before_sha="1"*40, target_sha="2"*40, update_started_at=790, max_rpo_seconds=600,
                post_update_inputs=0, external_sends=0, approved=False) | changes


class RecoveryTest(unittest.TestCase):
    def test_backup_is_bound_to_the_upgrade_window_policy_and_both_commits(self):
        self.assertTrue(check_recovery(_recovery(), before="1"*40, target="2"*40, as_of=900)["ok"])
        for update in (dict(backup_at=789), dict(backup_at=901), dict(production_before_sha="2"*40),
                       dict(target_sha="3"*40), dict(update_started_at=None), dict(max_rpo_seconds=99)):
            self.assertFalse(check_recovery(_recovery(**update), before="1"*40, target="2"*40, as_of=900)["ok"])
        self.assertFalse(check_recovery(_recovery(), as_of=800 + 300 * 86400)["ok"])

    def test_preflight_does_not_assume_future_counts_or_require_restore_approval(self):
        facts = _recovery(phase="before_update")
        del facts["post_update_inputs"], facts["external_sends"]
        report = check_recovery(facts)
        self.assertTrue(report["ok"], report["blockers"])
        self.assertIsNone(report["post_update_inputs"])
        self.assertIn("restore_inputs_unknown", report["restore_blockers"])
        self.assertIn("restore_approval_missing", report["restore_blockers"])
        self.assertFalse(report["automatic_restore"])

    def test_code_settings_and_unestablished_methods(self):
        facts = _recovery(method="A", post_update_inputs=1)
        self.assertFalse(check_recovery(facts)["ok"])
        facts["code_rollback_verified"] = True
        self.assertTrue(check_recovery(facts)["ok"])
        facts["method"] = "B"
        self.assertIn("recovery_settings_rollback_verified_unconfirmed", check_recovery(facts)["blockers"])
        facts["settings_rollback_verified"] = True
        self.assertTrue(check_recovery(facts)["ok"])
        facts["method"] = "E"
        self.assertIn("recovery_method_unestablished", check_recovery(facts)["blockers"])

    def test_restore_is_never_automatic_and_new_inputs_require_reintegration(self):
        report = check_recovery(_recovery())
        self.assertTrue(report["ok"])
        self.assertIn("restore_approval_missing", report["restore_blockers"])
        facts = _recovery(post_update_inputs=2, approved=True)
        self.assertIn("recovery_reintegration_required", check_recovery(facts)["blockers"])
        facts.update(method="D", inputs_preserved=True)
        self.assertFalse(check_recovery(facts)["ok"])
        facts["reintegration_verified"] = True
        report = check_recovery(facts)
        self.assertTrue(report["ok"])
        self.assertIn("restore_inputs_present", report["restore_blockers"])
        self.assertFalse(report["automatic_restore"])
        self.assertFalse(check_recovery(_recovery(approved=True))["automatic_restore"])

    def test_missing_evidence_and_duplicate_sends_hold_even_with_approval(self):
        for updates in ({"post_update_inputs": None}, {"post_update_inputs": False}, {"external_sends": None},
                        {"external_sends": 2}, {"backup_at": 0}, {"restorable": 1},
                        {"foreign_keys_ok": False}, {"loss_scope": "unknown"}, {"method": "SYNTHETIC"},
                        {"loss_scope": "SYNTHETIC"}, {"SYNTHETIC": "SYNTHETIC"}):
            with self.subTest(updates=updates):
                report = check_recovery(_recovery(approved=True, **updates))
                self.assertFalse(report["ok"])
                self.assertFalse(report["automatic_restore"])
                self.assertNotIn("SYNTHETIC", json.dumps(report))
        self.assertTrue(check_recovery(_recovery(external_sends=2, duplicate_prevention=True))["ok"])
