"""Synthetic signal transitions for the care board, notification cards and human confirmation."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import uuid

import followup_items
import ledger
import local_chat_notifications
import local_chat_requests
import mcs_requests
import mcs_signals
import notify_scope
import signal_store


class SignalHistoryTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.store = ledger.Ledger(str(Path(directory) / "ledger.db"))
        self.addCleanup(self.store.close)
        self.db = self.store.db
        self.view = SimpleNamespace(db=self.db)
        self.handler = SimpleNamespace(server=SimpleNamespace(allowed={1}))

    def transition(self, key, *, pid=1, subtype="request_overdue", state="open", meta=None, bad_content=False):
        signal = {"project_id": pid, "state": state, "type": subtype, "detected_at": 1000,
                  "evidence": {"message_ids": [111]}, "note": "合成シグナル"}
        with self.db:
            return self.db.execute(
                "INSERT INTO artifacts(kind,project_id,content,model,meta,created_at) VALUES('signal_v1',?,?,?,?,1001)",
                (pid, "{invalid" if bad_content else json.dumps(signal), "synthetic",
                 meta if meta is not None else json.dumps({"key": key}))).lastrowid

    def keysets(self, keys, pid=1):
        return [set(k for k, v in signal_store.latest_signal_states(self.db).items()
                    if v and v["state"] == "open" and v["project_id"] == pid),
                {item["key"] for item in mcs_signals.current_open(self.db, project_id=pid)["items"]},
                {k for k, v in signal_store.open_signal_rows(self.db, keys) if v["project_id"] == pid},
                {k for k, v in notify_scope.latest_signals(self.db, keys, pid).items() if v["content"]["state"] == "open"},
                set(local_chat_notifications._open_signals(self.db, pid, 111))]

    def test_unkeyed_transition_never_revives_an_older_open_or_hides_a_newer_one(self):
        keys = ["old", "fresh", "another-type", "elsewhere"]
        self.transition("old")
        self.transition("another-type", subtype="posting_silence")
        self.transition("elsewhere", pid=2)
        self.transition("old", meta="{broken", state="dismissed")
        self.transition("fresh")
        for visible in self.keysets(keys):
            self.assertEqual(visible, {"fresh", "another-type"})
        for visible in self.keysets(keys, 2):
            self.assertEqual(visible, {"elsewhere"})
        self.assertIsNone(signal_store.latest_signal_states(self.db)["old"])
        self.assertIn("signal_state_corrupt", mcs_signals.current_open(self.db)["errors"])
        self.transition("old")
        for visible in self.keysets(keys):
            self.assertEqual(visible, {"fresh", "another-type", "old"})
        self.assertFalse(mcs_signals.current_open(self.db)["errors"])

    def test_ambiguous_room_history_holds_earlier_states_only(self):
        for meta in ("null", "[]", "{}", '{"key":""}', '{"key":[]}', '{"key":2}', "[invalid"):
            with self.subTest(meta=meta):
                self.transition("known")
                self.transition("known", meta=meta, bad_content=True)
                self.assertIsNone(signal_store.latest_signal_states(self.db)["known"])
                self.assertFalse(signal_store.open_signal_rows(self.db, ["known"]))
                self.transition("known")
                self.assertEqual(len(signal_store.open_signal_rows(self.db, ["known"])), 1)
        self.assertEqual(signal_store.open_signal_rows(self.db, [None, {}, [], ""]), [])
        self.assertEqual(notify_scope.latest_signals(self.db, [None, {}, [], ""]), {})

    def test_identical_replay_does_not_hide_or_restore_a_different_transition(self):
        first = self.transition("known")
        for meta in ("{broken", '[]', '{"key":4}'):
            self.transition("known", meta=meta)
        for group in self.keysets(["known"]):
            self.assertEqual(group, {"known"})
        self.assertEqual(followup_items._latest_signal_artifacts(self.db, ["known"]), {"known": (1, first)})
        self.transition("known", state="resolved", meta="{bad")
        self.transition("known", meta="{broken")
        self.transition("known", meta="{}")
        for group in self.keysets(["known"]):
            self.assertFalse(group)
        self.assertFalse(followup_items._latest_signal_artifacts(self.db, ["known"]))

    def test_older_command_rows_require_the_same_pin_but_not_newer_fields(self):
        key = "synthetic-legacy"
        self.store.artifact_add("signal_v1", '{"state":"open"}', project_id=1, meta={"key": key})
        last = self.store.artifact_add("signal_v1", '{"state":"open"}', project_id=1, meta={"key": key})
        self.assertEqual(signal_store.pinned_signal(self.db, key, 1, None)[0], "signal_changed")
        self.assertEqual(signal_store.pinned_signal(self.db, key, 1, last)[2], {"state": "open"})
        self.assertEqual(signal_store.pinned_signal(self.db, key, 1, last - 1)[0], "signal_changed")
        self.transition(key, state="dismissed", meta="{unreadable")
        self.assertEqual(signal_store.pinned_signal(self.db, key, 1, last)[0], "signal_corrupt")

    def test_display_confirmation_and_commands_agree_on_an_unreadable_transition(self):
        key = "request_overdue:1:synthetic"
        first = self.transition(key)
        with self.db:
            self.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,signal_key,priority,"
                            "first_seen_at,last_seen_at) VALUES(?,?,'signal',1,?,3,1,1)", ("a" * 32, key, key))
        shared = {"signal_key": key, "expected_signal_artifact_id": first, "reason": "合成テスト"}
        external = {**shared, "target_kind": "signal", "channel": "phone"}
        command = {"version": 1, "cmd": "ops.signal_dismiss", "actor": "synthetic-reviewer",
                   "project_id": 1, "human_confirmed": True, "command_id": str(uuid.uuid4()), **shared}
        self.assertIsNone(local_chat_notifications.verify_feedback_state(command, self.view))
        self.assertIsNone(local_chat_requests.verify_external_state({**external, "project_id": 1}, self.view))
        self.transition(key, state="dismissed", meta="{broken")
        with self.assertRaisesRegex(ValueError, "signal_corrupt"):
            local_chat_requests._external_payload(self.handler, self.view, {**external, "item": "a" * 32})
        self.assertEqual(local_chat_notifications.verify_feedback_state(command, self.view), "signal_corrupt")
        self.assertEqual(local_chat_requests.verify_external_state({**external, "project_id": 1}, self.view),
                         "signal_corrupt")
        for request in (command, {**command, **external, "cmd": "ops.handled_outside", "command_id": str(uuid.uuid4())}):
            receipt = mcs_requests.apply_command(self.store, request)
            self.assertEqual((receipt["outcome"], receipt["error"]), ("rejected", "signal_corrupt"))
            self.assertEqual(mcs_requests.apply_command(self.store, request), receipt)
        self.assertEqual(len(self.store.artifacts("signal_v1")), 2)
        self.transition(key)
        self.assertEqual(local_chat_notifications.verify_feedback_state(command, self.view), "signal_changed")

    def test_read_many_preserves_request_order_and_checks_the_actual_latest_project(self):
        self.transition("left")
        self.transition("right")
        self.transition("gone", state="resolved")
        names = ["right", "gone", "left", "right", "missing"]
        self.assertEqual([k for k, _ in signal_store.open_signal_rows(self.db, names)], ["right", "left", "right"])
        other = self.transition("left", pid=2, bad_content=True)
        self.assertNotIn("left", notify_scope.latest_signals(self.db, ["left"], 1))
        self.assertEqual(signal_store.latest_signal_rows(self.db, ["left"])["left"]["artifact_id"], other)
        self.assertNotIn("left", local_chat_notifications._open_signals(self.db, 1, 111))
        self.assertEqual(signal_store.pinned_signal(self.db, "left", 1, 1), ("project_mismatch", None, None))
        self.assertFalse(signal_store.open_signal_rows(self.db, ["left"]))

    def test_scoped_read_resolves_the_last_project_before_filtering_and_checks_legacy_rows(self):
        self.transition("moved")
        self.transition("unchanged")
        self.transition("moved", pid=2)
        self.transition("outside", pid=2, meta="{invalid", state="dismissed")
        self.transition("outside", pid=2)
        for pid in (1, 2):
            aid = self.transition(f"legacy-{pid}", pid=pid)
            with self.db:
                self.db.execute("UPDATE artifacts SET project_id=NULL WHERE artifact_id=?", (aid,))
        visible = dict(signal_store.iter_latest_signal_states(self.db, project_ids={1}))
        self.assertEqual(list(visible), ["unchanged", "legacy-1"])
        self.assertTrue(all(row["project_id"] == 1 for row in visible.values()))
        self.transition("unchanged", state="dismissed", meta="{}")
        self.transition("fresh")
        visible = dict(signal_store.iter_latest_signal_states(self.db, project_ids={1}))
        self.assertEqual(list(visible), ["unchanged", "legacy-1", "fresh"])
        self.assertIsNone(visible["unchanged"])
        self.assertIsNone(visible["legacy-1"])
        self.assertEqual(visible["fresh"]["state"], "open")
        self.assertEqual(list(signal_store.iter_latest_signal_states(self.db, project_ids=set())), [])
