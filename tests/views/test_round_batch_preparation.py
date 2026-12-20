"""Synthetic round previews and single-room evidence: one read, one reviewed list, one bounded command."""

from contextlib import closing, nullcontext
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import uuid

import ledger
import local_chat_rounds as rounds
import mcs_local_chat as server
import mcs_requests
from mcs_util import canonical, payload_hash
import mcs_view


class RoundBatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        path = root / "ledger.db"
        with closing(ledger.Ledger(str(path))) as source:
            with source.db as db:
                db.executemany("INSERT INTO patients(project_id,patient_name,project_type,karte_id) VALUES(?,?,?,?)",
                               [(11, "合成 あお", "medical", 71), (22, "合成 あお", "patient", 71),
                                (33, "合成 別人", "medical", 72)])
                db.executemany(
                    "INSERT INTO messages(message_id,project_id,body_state,body_text,content_hash,sender_name,posted_at_ts)"
                    " VALUES(?,?,?,?,?,'合成 職員',1700000000)",
                    [(mid, 11, "full", f"合成投稿 {mid}", f"{mid:064x}") for mid in range(10000000, 10000101)] +
                    [(1, 11, "full", "", "0" * 64), (2, 11, "deleted", "非表示", "1" * 64),
                     (3, 11, "missing", None, "2" * 64), (4, 22, "full", "別室", "3" * 64),
                     (5, 33, "full", "別人", "4" * 64)])
                db.executemany(
                    "INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,first_seen_at,"
                    "last_seen_at) VALUES(?,?,'mention',11,?,3,1700000000,1700000000)",
                    [(f"{mid:032x}", f"mention:{mid}", mid) for mid in range(10000000, 10000101)])
            cls.snapshot = ledger.publish_snapshot(str(path), str(root / "snapshots"))
        cls.view = cls.enterClassContext(closing(mcs_view.View(cls.snapshot)))

    def test_exact_order_and_same_text_as_individual_posts(self):
        ids = [10000004, 1, 10000001]
        query = "project=11&messages=" + ",".join(map(str, ids))
        result = server.response(self.snapshot, {11}, "evidence", query)
        self.assertEqual(server.read_subject("evidence", query, result), (11, [11], False))
        self.assertEqual(result["snapshot"], self.view.meta)
        self.assertEqual([row["message_id"] for row in result["items"]], ids)
        for mid, item in zip(ids, result["items"], strict=True):
            single = server.response(self.snapshot, {11}, "evidence", f"project=11&message={mid}")["message"]
            self.assertEqual(set(item), {"message_id", "project_id", "sender_name", "posted_at_ts",
                                         "body_text", "body_state", "body_complete", "source_hash"})
            self.assertEqual(item, {key: single[key] for key in item})

    def test_incomplete_hidden_duplicated_and_cross_room_posts_never_open_a_partial_review(self):
        for values in ("", "1,2", "1,3", "1,4", "1,5", "1,6", "1,1", "1,01", "1,０", "1,-3", "1,",
                       str(2**63)):
            with self.subTest(values=values), self.assertRaises(ValueError):
                server.response(self.snapshot, None, "evidence", "project=11&messages=" + values)
        # The 101st post exists in the fixture: one hundred read, and the next one is refused for the count alone.
        hundred = ",".join(map(str, range(10000000, 10000100)))
        result = server.response(self.snapshot, None, "evidence", "project=11&messages=" + hundred)
        self.assertEqual(len(result["items"]), 100)
        with self.assertRaisesRegex(ValueError, "bad_arguments"):
            server.response(self.snapshot, None, "evidence",
                            "project=11&messages=" + ",".join(map(str, range(10000000, 10000101))))
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            server.response(self.snapshot, {22}, "evidence", "project=11&messages=1")
        for route, query in (("timeline", "messages=1"), ("evidence", "message=1&messages=1"),
                             ("evidence", "messages=1&messages=1"), ("evidence", "messages=1&q=x")):
            with self.assertRaises(ValueError):
                server.response(self.snapshot, {11}, route, "project=11&" + query)

    def test_audit_failure_withholds_all_posts(self):
        events = []
        handler = SimpleNamespace(
            server=SimpleNamespace(snapshot=self.snapshot, allowed={11}, homecare=None, tailnet_host="synthetic"),
            _read_scope=lambda route, query, allowed: (allowed, None),
            _audit=lambda *_, **keys: events.append(keys), _error=lambda *args: events.append(args),
            _json=lambda *_: self.fail("a failed audit cannot return evidence"))
        handler._recorded = lambda *args, **kwargs: server.ChatHandler._recorded(handler, *args, **kwargs)
        server.ChatHandler._mcs(handler, "evidence", "project=11&messages=10000000,10000001")
        self.assertEqual(events[0], {"project_id": 11, "patients": [11], "outcome": "ok", "query": False})
        self.assertEqual(events[1], (503, "access_log_unavailable"))

    def test_batch_budget_matches_queue_encoding_and_preserves_every_preview_guard(self):
        handler = SimpleNamespace(user={"staff_id": 12}, server=SimpleNamespace(allowed={11}))
        limits = rounds.batch_limits(handler)
        request = {"project_id": 11, "item_ids": [f"{mid:032x}" for mid in range(10000000, 10000100)]}
        count = min(limits["max_items"], (limits["budget"] - len("11")) // (limits["entry_bytes"] + 8))
        self.assertEqual(count, 99)
        with self.assertRaisesRegex(ValueError, "command_too_large"):
            rounds._batch_payload(handler, self.view, request)
        payload = rounds._batch_payload(handler, self.view, dict(request, item_ids=request["item_ids"][:count]))
        self.assertEqual(len(canonical(payload)), mcs_requests.MAX_COMMAND_BYTES - limits["budget"] + 2
                         + count * (limits["entry_bytes"] + 8))
        self.assertIsNone(mcs_requests.validate(payload))
        self.assertIsNone(rounds._confirm_source_error(self.view, payload))
        self.assertEqual(len({entry["entry_command_id"] for entry in payload["entries"]}), count)
        extra = rounds._batch_entry(10000099, f"{10000099:064x}", str(uuid.uuid4()))
        payload["entries"].append(extra)
        self.assertEqual(rounds._confirmation_error(handler, {"payload": payload, "payload_hash": payload_hash(payload)}),
                         "command_too_large")
        payload["entries"].pop()
        payload["entries"][0]["source_hash"] = "f" * 64
        self.assertEqual(rounds._confirm_source_error(self.view, payload), "message_changed")
        self.assertEqual(rounds._batch_input_error(handler.server, {"project_id": 11, "item_ids": [[]]}), "bad_item_ids")

    def test_full_preview_and_confirmation_queue_only_the_reviewed_group(self):
        with tempfile.TemporaryDirectory() as root:
            inbox = Path(root, "inbox")
            inbox.mkdir()
            responses, audit = [], []
            handler = SimpleNamespace(
                user={"staff_id": 12}, server=SimpleNamespace(allowed={11}, tailnet_host="test", cmd_int=inbox),
                _csrf_ok=lambda: True, _view=lambda: nullcontext(self.view),
                _audit=lambda *args, **keys: audit.append((args, keys)) is None,
                _error=lambda *args: responses.append(args), _json=lambda *args: responses.append(args))
            ids = [f"{mid:032x}" for mid in range(10000000, 10000100)]
            rounds.preview(handler, {"project_id": 11, "item_ids": ids})
            self.assertEqual(responses.pop(), (400, "command_too_large"))
            self.assertEqual(list(inbox.iterdir()), [])
            rounds.preview(handler, {"project_id": 11, "item_ids": ids[:-1]})
            code, preview = responses.pop()
            self.assertEqual(code, 200)
            self.assertEqual(list(inbox.iterdir()), [])
            self.assertEqual(len(preview["payload"]["entries"]), 99)
            self.assertEqual(preview["payload"]["entries"][-1]["message_id"], 10000098)
            rounds.confirm(handler, {key: preview[key] for key in ("payload", "payload_hash")})
            code, result = responses.pop()
            self.assertEqual((code, result["receipt"]["outcome"]), (200, "queued"))
            self.assertEqual(result["receipt"]["payload_hash"], preview["payload_hash"])
            command, = inbox.iterdir()
            self.assertEqual(mcs_requests.read_command(command), preview["payload"])
            self.assertEqual([event[0][0] for event in audit], ["view", "command"])
