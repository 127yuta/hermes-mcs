"""Exercise route-specific waits, pinned recovery and shared capacity without starting a worker."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cloud_backlog_pool as pool
import cloud_inference
import cloud_policy
import cloud_profile_contract


class CloudTurns(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cfg = {"semantic": {"judge": "jev"},
                    "cloud_llm": {"mode": "on", "project_ids": [1], "max_concurrency": 4,
                                  "window_start": "2026-11-01T00:00:00+09:00", "window_budget_usd": 60}}
        self.settings, errors = cloud_policy.cloud_config(self.cfg)
        self.assertEqual(errors, [])
        self.routes = ("reextract", "semantic_backlog")

    def test_parent_and_child_skip_only_the_blocked_route(self):
        for held in self.routes:
            other = next(route for route in self.routes if route != held)
            calls = []

            def resolve(cfg, *, route, **kwargs):
                calls.append(route)
                return (None, ["daily_cap"]) if route == held else ({"provider": "anthropic"}, [])

            with patch.object(cloud_profile_contract, "resolve_profile", resolve), \
                    patch.object(cloud_policy, "selected_key", return_value=True):
                self.assertTrue(pool.backlog_admits(self.root, self.cfg, self.settings, None))
                self.assertEqual(calls[-1], other)
                calls.clear()
                turn = pool.backlog_turn(self.root, self.cfg, self.settings, None, self.routes,
                                         semantic_first=held == "semantic_backlog")
                self.assertEqual(turn, (other, None, None))
                self.assertEqual(calls, [held, other])

    def test_closed_or_local_route_never_serves_as_an_alternative(self):
        with patch.dict(os.environ, {cloud_policy.BACKLOG_WORKER_ENV: "0"}):
            self.assertEqual(pool.backlog_routes(self.cfg, self.settings), self.routes)
            self.assertEqual(pool.backlog_routes(self.cfg, self.settings, worker=True), ())
            os.environ[cloud_policy.BACKLOG_WORKER_ENV] = "1"
            local = {**self.cfg, "semantic": {"judge": "local"}}
            self.assertEqual(pool.backlog_routes(local, self.settings, worker=True), ("reextract",))
            paused = {**self.settings, "reextract_backlog_until": None}
            self.assertEqual(pool.backlog_routes(local, paused, worker=True), ())
            self.assertEqual(pool.backlog_routes(self.cfg, paused, worker=True), ("semantic_backlog",))
            self.assertEqual(pool.backlog_routes(self.cfg, {**self.settings, "mode": "off"}), ())
        with patch.object(cloud_policy, "selected_key", return_value=False), \
                patch.object(pool, "_backlog_admission") as check:
            self.assertFalse(pool.backlog_admits(self.root, self.cfg, self.settings, None))
            check.assert_not_called()

    def test_pinned_qc_can_only_resume_the_checked_extraction(self):
        with patch.object(cloud_profile_contract, "resolve_profile",
                          return_value=({"provider": "anthropic"}, ["daily_cap"])), \
                patch.object(cloud_policy, "provider_key", return_value=True), \
                patch.object(pool, "_resumable_qc_ids", return_value={17}) as resume:
            args = (self.root, self.cfg, self.settings, object())
            self.assertEqual(pool.backlog_turn(*args, ("semantic_backlog",)), (None, None, "daily_cap"))
            resume.assert_not_called()
            self.assertEqual(pool.backlog_turn(*args, self.routes, semantic_first=True),
                             ("reextract", {17}, None))
            resume.assert_called_once_with(*args)

    def test_disabled_semantics_cannot_reopen_a_blocked_pool(self):
        off = {**self.cfg, "semantic": {"mode": "off"}}
        with patch.dict(os.environ, {cloud_policy.BACKLOG_WORKER_ENV: "1"}), \
                patch.object(cloud_policy, "selected_key", return_value=True), \
                patch.object(pool, "_backlog_admission", side_effect=lambda *args:
                             (None, "daily_cap") if args[-1] == "reextract" else (None, None)) as check:
            self.assertEqual(pool.backlog_routes(off, self.settings, worker=True), ("reextract",))
            self.assertFalse(pool.backlog_admits(self.root, off, self.settings, None))
            check.assert_called_once_with(self.root, off, self.settings, None, "reextract")
            self.assertTrue(pool.backlog_admits(self.root, self.cfg, self.settings, None))

    def test_both_held_return_the_preferred_refusal_and_no_work(self):
        with patch.object(pool, "_backlog_admission", side_effect=[(None, "paused"), (None, "daily_cap")]):
            self.assertEqual(pool.backlog_turn(self.root, self.cfg, self.settings, None, self.routes),
                             (None, None, "paused"))

    def test_context_reopening_waits_for_live_workers_then_fills_freed_places(self):
        owner = pool.CloudBacklogPool(self.root, context_only=True)
        owner.lock = object()
        owner.backlog.children = [Mock() for _ in range(4)]
        for child in owner.backlog.children:
            child.poll.return_value = None
        with patch.object(pool, "memory_workers", return_value=4), \
                patch.object(pool, "backlog_admits", return_value=True), \
                patch.object(cloud_inference, "resolve_cloud_settings", return_value=self.settings), \
                patch.object(pool, "current_helper", return_value="synthetic"), \
                patch.object(pool.subprocess, "Popen", side_effect=lambda *a, **kw: Mock()) as launch:
            for freed in range(3):
                if freed:
                    owner.backlog.children[freed - 1].poll.return_value = 0
                owner._decide(self.cfg, None, 100 + freed, None, 2)
                self.assertEqual(launch.call_count, freed)
                self.assertEqual(len(owner.children) + pool._live_children(owner.backlog), 4)
                for child in owner.children:
                    child.poll.return_value = None
        with patch.object(pool, "memory_workers", return_value=1):
            self.assertTrue(pool.capacity_reduced(0, 2, reserved=1))
            self.assertFalse(pool.capacity_reduced(0, 2))

    def test_memory_hysteresis_does_not_take_a_context_restart_slot(self):
        for limit, memory in ((2, 1), (4, 2), (4, 3), (8, 6)):
            with self.subTest(limit=limit, memory=memory), patch.object(pool, "memory_workers", return_value=memory):
                reserved = pool.context_workers(limit, True)
                retained = [i for i in range(limit) if not pool.capacity_reduced(i, limit, reserved)]
                self.assertEqual(retained, list(range(max(0, memory - reserved))))
                self.assertFalse(pool.capacity_reduced(memory, limit))
