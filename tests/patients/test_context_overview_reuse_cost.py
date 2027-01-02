"""A generation plan can share identical QA evidence only within its own read."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

from inference_version import LEGACY_VERSION
import patient_context_quota as quota
import patient_context_refresh_readiness as readiness
import patient_context_refresh_selection as selection
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_refresh_work as work
import test_context_publication_migration as migration


class OverviewReuse(unittest.TestCase):
    def setUp(self):
        self.case = migration.PublicationMigration()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.f = f = self.case.f
        f.history(1)
        self.db = f.db
        self.row, _, meta = state._shown_row(f.db, 1)
        self.snap = sources._snapshot(f.db, 1, f.cfg, source_keys=meta["source_scope"])
        self.db.execute("BEGIN")
        facts, _, _, keys = sources._summary_quality_input_keys(f.db, 1, f.cfg, self.snap, meta["workday_id"])
        self.db.rollback()
        self.assertTrue(keys[0])
        self.failure = {state.VERSION_KEY: state.CURRENT_VERSION, "input_key": keys[0], "candidate_key": "a" * 64}
        self.key = state._digest(["patient_context_generation_v1", self.snap["source_sig"],
                                  state._facts_sig(facts), self.snap["contract"],
                                  {"local_model": self.snap["route"]["local_model"]}])
        self.assertEqual(self.key, meta["generation_input_key"])

    def plan(self, snapshot):
        return selection._generation_plan(self.db, 1, self.f.cfg, snapshot, self.f.now)

    def test_quality_decisions_and_publication(self):
        # (failure metadata, later pass, broken overview, QA required, generation needed, visible)
        prior = self.failure
        for name, failure, passed, broken, qa, needed, visible in (
            ("clean", None, None, False, False, False, True),
            ("other input", {**prior, "input_key": "b" * 64}, None, False, False, False, True),
            ("rejected", prior, None, False, True, True, False),
            ("unverifiable", {**prior, "candidate_key": None}, None, False, True, True, False),
            ("resolved", prior, prior, False, False, False, True),
            ("legacy", {**prior, state.VERSION_KEY: LEGACY_VERSION}, None, False, False, False, True),
            ("other selection", prior, {**prior, "candidate_key": "c" * 64}, False, True, True, False),
            ("broken", None, None, True, False, True, False),
        ):
            with self.subTest(case=name):
                self.db.execute("BEGIN")
                try:
                    for kind, meta in ((state.QUALITY_FAIL, failure), (state.QUALITY_PASS, passed)):
                        if meta:
                            self.f.ledger.artifact_add_tx(kind, "{}", project_id=1, meta=meta)
                    if broken:
                        self.db.execute("UPDATE artifacts SET content=json_set(content,'$.summary',NULL) "
                                        "WHERE artifact_id=?", (self.row,))
                    plan = self.plan(self.snap)
                    self.assertTrue(self.db.in_transaction)
                    self.assertEqual(plan["input_key"], self.key)
                    self.assertEqual((plan["quality_required"], plan["needed"]), (qa, needed))
                    view, status = readiness.context_view_read(self.db, 1, cfg=self.f.cfg)
                    self.assertEqual((view is not None, status["publication_eligible"]), (visible, visible))
                finally:
                    self.db.rollback()

    def test_same_scope_shares_one_quality_read_but_another_scope_or_transaction_does_not(self):
        self.f.ledger.artifact_add(state.QUALITY_FAIL, "{}", project_id=1, meta=self.failure)
        whole = sources._snapshot(self.db, 1, self.f.cfg)
        for snapshot, borrowed, expected in ((self.snap, True, 1), (whole, True, 2), (self.snap, False, 2)):
            with self.subTest(scoped="source_scope" in snapshot, borrowed=borrowed):
                if borrowed:
                    self.db.execute("BEGIN")
                try:
                    with patch.object(sources, "_summary_quality_input_keys",
                                      wraps=sources._summary_quality_input_keys) as reads:
                        plan = self.plan(snapshot)
                    self.assertTrue(plan["quality_required"])
                    self.assertIn(self.failure["input_key"], plan["quality_input_key"])
                    self.assertEqual(self.db.in_transaction, borrowed)
                    self.assertEqual(reads.call_count, expected)
                finally:
                    self.db.rollback()

    def test_written_failure_invalidates_an_earlier_read_in_the_same_transaction(self):
        pin = readiness._overview_quality_snapshot

        def record_and_pin(*args):
            self.f.ledger.artifact_add_tx(state.QUALITY_FAIL, "{}", project_id=1, meta=self.failure)
            return pin(*args)

        self.db.execute("BEGIN")
        try:
            with patch.object(readiness, "_overview_quality_snapshot", record_and_pin):
                plan = self.plan(self.snap)
            self.assertIn(self.failure["input_key"], plan["quality_input_key"])
            self.assertTrue(plan["quality_required"] and plan["needed"])
        finally:
            self.db.rollback()

    def request_recheck(self):
        progress, meta = state._latest(self.db, state.PROGRESS, 1)
        with self.db:
            state._replace(self.f.ledger, state.PROGRESS, 1, {**progress, "summary_pending": True}, meta)

    def test_claim_rechecks_citations_and_signs_its_own_facts_once(self):
        self.request_recheck()
        original = work._work_overview
        observed = []

        def measure(unit):
            with patch.object(state, "_facts_sig", wraps=state._facts_sig) as sign, \
                    patch.object(sources, "_summary_valid", wraps=sources._summary_valid) as verify:
                original(unit)
            observed.append((unit.generation_plan["input_key"], verify.call_count,
                             sum(call.args[0] is unit.facts for call in sign.call_args_list)))

        with patch.object(work, "_work_overview", measure):
            result = self.f.step()
        self.assertEqual((result.get("lane"), result["done"]), ("A", 1), result)
        self.assertEqual(observed, [(self.key, 1, 1)])
        self.assertEqual((self.f.calls, self.f.slots()), ([], 1))
        self.f.published(1)

    def test_facts_changed_after_selection_cannot_borrow_the_planned_key(self):
        self.request_recheck()
        original = work._work_overview
        before = state._shown_row(self.db, 1)

        def changed(unit):
            with patch.object(sources, "_all_facts", return_value=([], 0, {})):
                original(unit)

        with patch.object(work, "_work_overview", changed):
            result = self.f.step()
        self.assertEqual((result["done"], result.get("reason")), (0, "patient_context_source_changed"), result)
        self.assertEqual(state._shown_row(self.db, 1), before)
        self.assertEqual((self.f.calls, self.f.slots()), ([], 1))

    def test_regeneration_bypasses_reuse_but_checks_the_publication(self):
        previous, _, _ = self.case.legacy(1)
        self.f.now += quota.INTERVAL
        with patch.object(sources, "_reusable_summary", wraps=sources._reusable_summary) as reuse, \
                patch.object(readiness, "_migration_visible", wraps=readiness._migration_visible) as checks:
            result = self.f.step()
        self.assertEqual((result.get("migration"), result["done"]), ("regenerate", 1), result)
        reuse.assert_not_called()
        self.assertGreaterEqual(checks.call_count, 3)
        self.assertEqual(state._shown(self.db, 1)[1]["publication_binding"]["previous_id"], previous)
        self.f.published(1)
        self.assertEqual(self.f.calls, [("A", 1)])


if __name__ == "__main__":
    unittest.main()
