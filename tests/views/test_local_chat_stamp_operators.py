"""Synthetic checks for the administrator-only stamp operator API."""
from contextlib import closing
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

import homecare_catalog
import local_chat_stamp_operators as api


class StampOperators(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        home = patch.object(api.mcs_util, "HOME", root.name)
        home.start()
        self.addCleanup(home.stop)
        path = api.homecare_store.default_path(root.name)
        registry = homecare_catalog.registry(("pharmacy",))
        with closing(api.homecare_store.connect(path, registry.modules)) as db:
            db.executemany("INSERT INTO staff(staff_id,name,active,created_at,updated_at) VALUES(?,?,?,1,1)",
                           [(1, "Admin", 1), (2, "Active", 1), (3, "Former", 0), (4, "Hidden", 0)])
        self.cfg = {"mcs_account_user_id": 987654, "stamps": {
            "enabled": False, "operators": ["discord:private", "homecare:3"]}}
        self.user = {"staff_id": 1, "admin": True}
        self.h = Mock(server=SimpleNamespace(homecare=path, homecare_registry=registry,
                                        allowed=None, read_only=False, tailnet_host="test"),
                      user=self.user, verified_peer=None, login="test")
        self.h._cookie_header.return_value = f"{api.hc.SESSION_COOKIE}=synthetic"
        self.h._csrf_ok.return_value = self.h._audit.return_value = True
        self.stub(api.settings_ops, "read_current", ({}, self.cfg, None))
        self.stub(api.settings_ops, "approval_hash", "a" * 64)
        self.session = self.stub(api.homecare_sessions, "resolve", self.user)
        self.h.server.command_inbox = "inbox"
        self.enqueue = self.stub(api.mcs_requests, "enqueue",
                                 {"outcome": "queued", "command_id": "id", "payload_hash": "h"})
        api.read(self.h, "")
        self.view = self.h._json.call_args.args[1]
        self.h.reset_mock()
        self.body = dict(staff_id=2, allowed=True, version=self.view["version"], command_id=str(uuid.uuid4()),
                         reason="synthetic approval", confirm_human=True)

    def stub(self, module, name, value):
        p = patch.object(module, name, return_value=value)
        self.addCleanup(p.stop)
        return p.start()

    def test_projection_and_changes(self):
        self.assertEqual([r["staff_id"] for r in self.view["operators"]], [1, 2, 3])
        self.assertNotIn("private", str(self.view))
        self.assertNotIn("987654", str(self.view))
        self.assertFalse(self.view["enabled"])
        self.assertFalse(self.view["registration_full"])
        self.assertTrue(self.view["account_configured"])
        for sid, allow, actors in [(2, True, ["discord:private", "homecare:3", "homecare:2"]),
                                   (3, False, ["discord:private"])]:
            body = dict(self.body, staff_id=sid, allowed=allow, command_id=str(uuid.uuid4()))
            api.change(self.h, "", body)
            self.h._json.assert_called_with(200, {"outcome": "queued", "command_id": body["command_id"],
                                                  "payload_hash": "h"})
            req = self.enqueue.call_args.args[0]
            self.assertEqual(req["actor"], "homecare:1")
            self.assertEqual(req["changes"], {"stamps.operators": actors})
            self.assertEqual(req["expected_config_hash"], "a" * 64)
            self.assertTrue(req["human_confirmed"])

    def test_readback_only_confirms_an_omitted_inactive_operator_with_a_complete_list(self):
        self.assertTrue(self.view["all_local_operators_listed"])
        self.cfg["stamps"]["operators"] = ["discord:private"]
        api.read(self.h, "")
        view = self.h._json.call_args.args[1]
        self.assertTrue(view["all_local_operators_listed"])
        self.assertEqual([r["staff_id"] for r in view["operators"]], [1, 2])
        self.cfg["stamps"]["operators"].append("homecare:9999")
        api.read(self.h, "")
        incomplete = self.h._json.call_args.args[1]
        self.assertFalse(incomplete["all_local_operators_listed"])
        self.assertEqual(view["operators"], incomplete["operators"])
        self.assertNotIn("homecare:", str(incomplete))

    def test_full_roster_includes_external_operators_without_exposing_their_identities(self):
        limit = api.stamp_contract.OPERATORS_MAX
        self.cfg["stamps"]["operators"] = [f"discord:synthetic-{i}" for i in range(limit - 1)] + ["homecare:3"]
        api.read(self.h, "")
        view = self.h._json.call_args.args[1]
        self.assertTrue(view["registration_full"])
        self.assertNotIn("discord:", str(view))
        api.change(self.h, "", dict(self.body, version=view["version"]))
        self.h._error.assert_called_with(400, "stamp_operator_limit")
        self.enqueue.assert_not_called()
        api.change(self.h, "", dict(self.body, version=view["version"], staff_id=3, allowed=False))
        self.enqueue.assert_called_once()

    def test_scope_and_fields(self):
        for obj, field, value in [(self.h.server, "allowed", {1}), (self.h.server, "read_only", True),
                                  (self.h.server, "tailnet_host", None), (self.h, "user", None),
                                  (self.h, "user", {"admin": False})]:
            with patch.object(obj, field, value):
                api.read(self.h, "")
                api.change(self.h, "", self.body)
                self.h._error.assert_called_with(403, "forbidden")
        for extra in ({"actor": "homecare:2"}, {"changes": {}}, {"confirm_human": 1}, {"staff_id": True},
                      {"allowed": 1}, {"reason": ""}, {"command_id": "invalid"}):
            api.change(self.h, "", dict(self.body, **extra))
            self.h._error.assert_called_with(400, "bad_request")
        api.read(self.h, "actor=x")
        api.change(self.h, "actor=x", self.body)
        self.h._csrf_ok.return_value = False
        api.change(self.h, "", self.body)
        self.h._csrf_ok.return_value = True
        self.h._audit.return_value = False
        api.change(self.h, "", self.body)
        self.h._error.assert_called_with(503, "access_log_unavailable")
        self.enqueue.assert_not_called()
        self.h._json.assert_not_called()

    def test_recheck(self):
        for extra in ({"version": "b" * 64}, {"staff_id": 4}, {"staff_id": 3}, {"allowed": False}):
            api.change(self.h, "", dict(self.body, **extra))
            self.h._error.assert_called_with(409, "settings_changed")
        self.session.return_value = None
        api.change(self.h, "", self.body)
        self.h._error.assert_called_with(403, "forbidden")
        self.enqueue.assert_not_called()

    def test_enqueue_failure(self):
        self.enqueue.side_effect = OSError("disk")
        api.change(self.h, "", self.body)
        self.h._error.assert_called_with(503, "enqueue_failed")
        self.h._json.assert_not_called()
        self.h._audit.assert_any_call("stamp", "stamp_operators", outcome="enqueue_failed")

    def test_missing_inbox(self):
        self.h.server.command_inbox = None
        api.change(self.h, "", self.body)
        self.h._error.assert_called_with(503, "settings_unavailable")
        self.enqueue.assert_not_called()

    def test_foreign_staff_database(self):
        self.h.server.homecare = self.h.server.homecare.with_name("other.db")
        api.read(self.h, "")
        self.h._error.assert_called_once_with(403, "forbidden")
        api.change(self.h, "", self.body)
        self.h._error.assert_called_with(403, "forbidden")
        self.enqueue.assert_not_called()

    def test_staff_locked_from_session_refresh_through_validation(self):
        def refresh(db, *args, **kwargs):
            self.assertTrue(db.in_transaction)
            db.execute("UPDATE staff SET updated_at=2 WHERE staff_id=1")
            with closing(sqlite3.connect(self.h.server.homecare, timeout=0)) as other:
                for sql in ("UPDATE staff SET admin=0 WHERE staff_id=1", "UPDATE staff SET active=0 WHERE staff_id=2"):
                    with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                        other.execute(sql)
            return self.user

        self.session.side_effect = refresh
        api.change(self.h, "", self.body)
        self.h._json.assert_called_once()
