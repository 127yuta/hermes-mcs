"""Ordinary resident rotation after a correction, with real extraction and overview reservations."""
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import extract_llm
import extract_llm_engine
import extract_llm_resident as resident
from ledger import Ledger
from mcs_contract import Message
import patient_context_plan as plan
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import scan_wire_testkit as wire
from site_time import JST


MIDNIGHT = datetime(2026, 10, 18, tzinfo=JST).timestamp()
EDIT = "合成の住居を訂正しました。"


class ReadyEdit(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.cfg = {"extract": {"patient_context": {"enabled": True, "publication": True}},
                    "semantic": {"mode": "off", "judge": "local"}, "cloud_llm": {"mode": "off"}}
        self.now = MIDNIGHT
        self.calls = []
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("child process forbidden")))
        self.enterContext(patch.dict(os.environ, MCS_LLM_ADMISSION=str(folder / "admission.db")))
        self.enterContext(patch.object(time, "time", lambda: self.now))
        self.enterContext(patch.object(resident, "load_config", lambda: self.cfg))
        self.enterContext(patch.object(resident, "disk_free_mb", return_value=100000))
        self.enterContext(patch.object(resident, "_context_memory_available", return_value=True))
        self.enterContext(patch.object(resident.extract_llm_call_context, "_SLOT_OVERRIDE", state.local_llm.LANES[3]))
        self.enterContext(patch.object(state, "acquire_run_lock", lambda: os.open(os.devnull, os.O_RDONLY)))
        self.enterContext(patch.object(state.local_llm, "resolve", lambda cfg: ("http://127.0.0.1", "synthetic")))
        self.enterContext(patch.object(state.local_llm, "admission_enabled", return_value=True))
        self.enterContext(patch.object(state.local_llm, "admitted_probe_format", return_value="schema"))
        self.enterContext(patch.object(state.local_llm, "admitted_chat", self.answer))
        self.enterContext(patch.object(state.local_llm, "chat", side_effect=AssertionError("unstubbed model")))
        self.enterContext(patch.object(extract_llm_engine, "_llm_call",
                                      lambda *a, **kw: {"symptoms": [], "summary": "合成"}))
        self.path = str(folder / "synthetic.db")
        self.initial = resident.writer_lock.updater_state()
        self.open_ledger()

    def open_ledger(self):
        # A new worker reads the durable quota without the previous resident's idle pause.
        if hasattr(self, "ledger"):
            self.ledger.close()
        else:
            self.addCleanup(lambda: self.ledger.close())
        self.ledger = Ledger(self.path)
        self.db = self.ledger.db

    def answer(self, owner, text, **kwargs):
        payload = json.loads(text)
        if "reports" in payload:
            self.calls.append(("A", len(payload["reports"])))
            return wire.reply({"fact_ids": [item["id"] for item in payload["reports"]]})
        self.calls.append(("B", wire.scan_text(payload) == EDIT))
        return wire.reply(wire.whole_chunk_answer(payload))

    def post(self, mid, at, body=None, *, pid=1):
        self.now = MIDNIGHT + at
        self.ledger.ensure_patient(pid)
        self.ledger.save_messages([Message(mid, pid, None, 1, "合成", "user", "", "",
            "2026-10-17T22:00:00+09:00", body or f"合成の生活記録{mid}。", "full", False, 0)])
        with self.db:
            self.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=?", (pid,))
        result = extract_llm.run_pending(self.ledger, allow_cloud=False)
        self.assertEqual(result["done"], 1)

    def step(self):
        result = resident._background_context_refresh(self.ledger, self.initial, record_status_enabled=False)
        self.now += 1
        return result

    def slots(self):
        return self.db.execute("SELECT count(*) FROM artifacts WHERE kind=? AND project_id=1",
                               (quota.KIND,)).fetchone()[0]

    def published(self, count, pid=1):
        view, status = readiness.context_view_read(self.db, pid, cfg=self.cfg)
        self.assertTrue(status["complete"] and status["publication_eligible"])
        self.assertEqual(view["coverage"]["unreflected"], 0)
        self.assertEqual(len(view["facts"]), count)
        return view

    def partial(self, count):
        view, status = readiness.context_view_read(self.db, 1, cfg=self.cfg)
        self.assertTrue(status["publication_eligible"] and not status["complete"])
        self.assertEqual(view["coverage"]["unreflected"], 1)
        self.assertEqual(len(view["facts"]), count)
        self.assertFalse(any(f["source_key"] == 1 for f in view["facts"]))

    def history(self, count=3):
        for mid in range(1, count + 1):
            self.post(mid, (mid - 1) * 10900)
            for _ in range(3):
                result = self.step()
                self.assertEqual(result["status"], "progressed", result.get("reason"))
            self.published(mid)
            self.assertEqual(self.slots(), mid)
        self.calls.clear()

    def test_ready_edit_does_not_spend_last_slot_on_partial_summary(self):
        self.history()
        self.post(1, 32700, EDIT)
        self.assertTrue(readiness.context_view_input(self.db, 1, cfg=self.cfg) is None)
        lanes = []
        for _ in range(3):
            lanes.append(self.step().get("lane"))
            view = readiness.context_view_input(self.db, 1, cfg=self.cfg)
            if view:
                self.assertTrue(all(f["source_key"] != 1 or f["evidence"] == EDIT for f in view["facts"]))
        idle = self.step()
        self.assertEqual((lanes, idle["status"], idle.get("generation_reason")),
                         (["B", "C", "A"], "complete", None))
        self.assertEqual(self.calls, [("B", True), ("A", 3)])
        self.assertEqual(self.slots(), 4)
        view = self.published(3)
        self.assertTrue(any(f["source_key"] == 1 and f["evidence"] == EDIT for f in view["facts"]))

    def test_edit_with_two_slots_left_uses_only_one(self):
        self.history(2)
        self.post(1, 21800, EDIT)
        for _ in range(4):
            self.step()
        self.assertEqual(self.calls, [("B", True), ("A", 2)])
        self.assertEqual(self.slots(), 3)
        self.published(2)

    def test_edit_of_a_covered_post_without_an_earlier_fact(self):
        # Start together so there is no resumable reservation for the first post alone.
        self.post(1, 0)
        self.post(2, 0)
        with patch.object(state.local_llm, "admitted_chat", lambda *a, **kw: wire.reply({"new": []})):
            self.assertEqual(self.step().get("lane"), "B")
        for _ in range(4):
            self.step()
        self.published(1)
        self.assertEqual(len(state._latest(self.db, state.KIND, 1)[1]["source_scope"]), 2)
        self.calls.clear()
        self.post(2, 21800, EDIT)
        for _ in range(3):
            self.step()
        self.assertEqual(self.calls, [("B", True), ("A", 2)])
        self.published(2)

    def test_a_locked_patient_does_not_block_another_or_lose_its_turn(self):
        self.history(2)
        self.post(1, 21800, EDIT)
        lock = refresh._patient_lock(self.db, 1)
        self.assertIsNotNone(lock)
        try:
            self.assertEqual(self.step().get("wait_patient_busy"), 1)
            self.assertFalse(self.calls)
            self.post(10, 21801, pid=2)
            self.open_ledger()
            for _ in range(3):
                self.step()
            self.published(1, pid=2)
            self.assertEqual(self.slots(), 2)
        finally:
            os.close(lock)
        self.calls.clear()
        for _ in range(3):
            self.step()
        self.assertEqual(self.calls, [("B", True), ("A", 2)])
        self.published(2)

    def test_no_extra_turn_at_the_continuation_unit_limit(self):
        self.history(2)
        self.post(1, 21800, EDIT)
        self.ledger.__dict__[refresh._PREFER] = (1, refresh.CONTINUE_UNITS, time.monotonic())
        result = self.step()
        self.assertFalse(result.get("continued"))
        self.assertEqual(result.get("lane"), "A")
        self.partial(1)

    def test_first_overview_can_publish_while_another_scan_is_ready(self):
        for mid in range(1, 5):
            self.post(mid, 0)
        for _ in range(5):
            if self.step().get("lane") == "A":
                break
        self.partial(3)
        self.assertEqual(self.slots(), 1)

    def test_pending_attachment_does_not_defer_the_partial_overview(self):
        self.cfg["attachment_ocr"] = {"enabled": True, "executable": "/synthetic/ocr"}
        self.history(2)
        self.post(1, 21800, EDIT)
        with self.db:
            self.db.execute("INSERT INTO attachments(attachment_id,message_id,state) VALUES(1,1,'pending')")
        self.assertEqual(self.step().get("lane"), "A")
        self.partial(1)

    def test_scan_failure_during_interval_does_not_block_partial_publication(self):
        self.history(2)
        self.post(1, 21699, EDIT)
        with patch.object(state.local_llm, "admitted_chat", lambda *a, **kw: {"status": 500}):
            failed = self.step()
        self.assertEqual((failed.get("lane"), failed["status"]), ("B", "failed"))
        self.now = MIDNIGHT + 21800
        self.assertGreater(state._latest(self.db, state.SCAN, 1, 1)[0]["next_try"], self.now)
        self.assertEqual(self.step().get("lane"), "A")
        self.partial(1)

    def test_long_edit_cannot_keep_deferring_a_partial_overview(self):
        self.history(2)
        sentence = "合成の生活記録。"
        text = sentence * (plan.SCAN_CHUNK * (refresh.CONTINUE_UNITS + 1) // len(sentence))
        self.assertGreater(len(plan.scan_chunks(text)), refresh.CONTINUE_UNITS)
        self.post(1, 21800, text)
        for _ in range(refresh.CONTINUE_UNITS + 1):
            if self.step().get("lane") == "A":
                break
        self.partial(1)

    def test_expired_continuation_returns_to_ordinary_rotation(self):
        self.history(2)
        self.post(1, 21800, EDIT)
        self.ledger.__dict__[refresh._PREFER] = (1, 1, time.monotonic() - refresh.CONTINUE_S)
        result = self.step()
        self.assertFalse(result.get("continued"))
        self.assertEqual(result.get("lane"), "A")
        self.partial(1)

    def test_busy_scan_cannot_restart_the_deferral_after_reopening(self):
        self.history(2)
        self.post(1, 21800, EDIT)

        def busy(owner, text, **kwargs):
            if wire.is_scan(json.loads(text)):
                return {"admission": "busy"}
            return self.answer(owner, text, **kwargs)

        with patch.object(state.local_llm, "admitted_chat", busy):
            self.assertEqual(self.step().get("reason"), "patient_context_admission_deferred")
            # The remaining two ordinary B turns can run, then A must win
            # even if each worker opened the same database from scratch.
            lanes = []
            for _ in range(3):
                self.open_ledger()
                lanes.append(self.step().get("lane"))
            self.assertEqual(lanes, ["B", "B", "A"])
        self.partial(1)

    def test_active_reservation_still_allows_scans_and_another_patient(self):
        self.history(2)
        self.post(1, 21800, EDIT)
        expires = self.now + 300
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            claim = quota.reserve_tx(self.db, 1, "a" * 64, now=self.now, lease_until=expires)
        self.assertTrue(claim["allowed"])
        self.assertEqual([self.step().get("lane") for _ in range(2)], ["B", "C"])
        self.post(10, 21803, pid=2)
        for _ in range(3):
            self.step()
        self.published(1, pid=2)
        self.now = expires - 1
        self.assertEqual(self.step().get("generation_reason"), "patient_context_generation_active")
        self.assertTrue(readiness.context_view_input(self.db, 1, cfg=self.cfg) is None)
        self.open_ledger()
        self.assertEqual(self.step().get("lane"), "A")
        self.published(2)

    def check_day_boundary(self, fourth):
        self.history()
        self.post(4, fourth)
        for _ in range(3):
            self.step()
        self.published(4)
        self.assertEqual(self.slots(), 4)
        last = self.db.execute("SELECT MAX(created_at) FROM artifacts WHERE kind=?", (quota.KIND,)).fetchone()[0]
        self.calls.clear()
        self.post(1, fourth + 10, EDIT)
        self.assertEqual([self.step().get("lane") for _ in range(2)], ["B", "C"])
        self.now = MIDNIGHT + 86399
        self.assertEqual(self.step().get("generation_reason"), "patient_context_generation_daily_limit")
        self.open_ledger()
        if last + quota.INTERVAL > self.now:
            self.assertEqual(self.step().get("generation_reason"), "patient_context_generation_interval")
            self.now = last + quota.INTERVAL - 1
            self.open_ledger()
            self.assertEqual(self.step().get("generation_reason"), "patient_context_generation_interval")
            self.open_ledger()
        self.assertEqual(self.calls, [("B", True)])
        self.assertEqual(self.slots(), 4)
        self.assertTrue(readiness.context_view_input(self.db, 1, cfg=self.cfg) is None)
        self.assertEqual(self.step().get("lane"), "A")
        self.assertEqual(self.slots(), 5)
        self.published(4)

    def test_daily_limit_expires_at_midnight(self):
        self.check_day_boundary(32700)

    def test_late_overview_still_observes_the_interval_after_midnight(self):
        self.check_day_boundary(82000)


if __name__ == "__main__":
    unittest.main()
