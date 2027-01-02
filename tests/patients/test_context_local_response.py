"""Local scan, repair and overview answers must have one unambiguous interpretation."""
import gc
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
import weakref
from unittest.mock import patch

import extract_llm
import inference_dependency_loss
from ledger import Ledger
import local_llm
from mcs_contract import Message
import patient_context_plan as plan
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import patient_context_quality_controller as controller


SCAN = '{"new":[{"u":[0],"category":"living","subject":"unspecified","details":[]}]}'
SUMMARY = '{"fact_ids":["1"]}'


def _reply(text):
    return {"status": 200, "finish_reason": "stop", "text": text}


class LocalAnswers(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(local_llm, "resolve", return_value=("unused", "synthetic")))
        self.enterContext(patch.object(local_llm, "admission_enabled", return_value=False))
        self.enterContext(patch.object(controller, "_FORMAT_MODES", {}))
        self.chat = self.enterContext(patch.object(local_llm, "chat"))

    def ask(self, text, *, summary=False):
        self.chat.return_value = _reply(text)
        return controller._ask({}, {}, time.monotonic() + 600, lambda: True,
                               schema_name="patient_context_summary" if summary else "patient_context_scan")

    def test_local_scan_and_summary_reject_duplicate_inner_keys(self):
        for summary, good, empty, escaped in (
                (False, SCAN, '"new":[]', r'"ne\u0077":[]'),
                (True, SUMMARY, '"fact_ids":[]', r'"fact_\u0069ds":[]')):
            entry = good[1:-1]
            for index, pair in enumerate(((empty, entry), (entry, empty), (entry, entry), (escaped, entry))):
                with self.subTest(summary=summary, case=index), self.assertRaisesRegex(
                        ValueError, "^patient_context_invalid_response$"):
                    self.ask("{" + ",".join(pair) + "}", summary=summary)
            self.assertEqual(self.ask(good, summary=summary), json.loads(good))

    def test_bad_numbers_nested_duplicates_and_non_objects(self):
        for index, raw in enumerate((
                SCAN.replace('"u":', '"u":[1],"u":'), '[]', 'null', '0', '"string"',
                '{"n":NaN}', '{"n":Infinity}', '{"n":-Infinity}', '{"n":1e400}',
                '{"n":' + '[' * 10000 + '0' + ']' * 10000 + '}')):
            with self.subTest(case=index), self.assertRaisesRegex(ValueError, "^patient_context_invalid_response$"):
                self.ask(raw)
        self.assertEqual(self.ask('{"a":1,"b":{"a":2}}'), {"a": 1, "b": {"a": 2}})

    def test_probe_does_not_confirm_object_mode_with_duplicate_keys(self):
        self.chat.side_effect = [_reply('{}'), _reply('{"ok":false,"ok":true}'), _reply(SCAN)]
        with patch.object(local_llm, "slot_activity", return_value={}), \
                patch.object(local_llm, "scheduling_enabled", return_value=False):
            controller._ask({}, {}, time.monotonic() + 600, lambda: True, schema={})
        self.assertEqual(controller._FORMAT_MODES[("unused", "synthetic")][0], "plain")

    def test_source_repair_rejects_duplicate_keys(self):
        self.chat.return_value = _reply('{"new":[],' + SCAN[1:])
        source = {"body_text": "合成の生活記録。", "items": [], "source": "chat",
                  "project_id": 1, "message_id": 1, "content_hash": "a" * 64}
        with patch.object(local_llm, "probe_format_cached", return_value="schema"), \
                self.assertRaisesRegex(ValueError, "^patient_context_invalid_response$"):
            controller._scan({}, source, {}, "synthetic", time.monotonic() + 600, lambda: True,
                             source_repair={"protected": [], "codes": []})

    def test_deepest_scan_detail_and_brackets_in_strings_are_valid(self):
        value = '[[[[[{{{{{"}]]]]]'
        answer = json.loads(SCAN)
        detail = {"key": "body_site", "value": value}
        answer["new"][0]["details"].append(detail)
        self.assertEqual(self.ask(json.dumps(answer)), answer)
        detail["value"] = [value]
        with self.assertRaisesRegex(ValueError, "^patient_context_invalid_response$"):
            self.ask(json.dumps(answer))
        with self.assertRaisesRegex(ValueError, "^patient_context_invalid_response$"):
            self.ask('{"fact_ids":[["1"]]}', summary=True)


class LocalPublication(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.now = 1791676800.0
        self.cfg = {"semantic": {"mode": "off", "judge": "local"}, "cloud_llm": {"mode": "off"},
                    "extract": {"patient_context": {"enabled": True, "publication": True}}}
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        self.enterContext(patch.dict(os.environ, MCS_LLM_ADMISSION=str(folder / "admission.db")))
        self.enterContext(patch.object(local_llm, "resolve", return_value=("", "synthetic")))
        self.enterContext(patch.object(local_llm, "admission_enabled", return_value=True))
        self.enterContext(patch.object(local_llm, "admitted_probe_format", return_value="schema"))
        self.enterContext(patch.object(local_llm, "admitted_chat", self.answer))
        self.enterContext(patch.object(controller, "_FORMAT_MODES", {}))
        self.enterContext(patch.object(state, "acquire_run_lock", lambda: os.open(os.devnull, os.O_RDONLY)))
        self.enterContext(patch.object(time, "time", lambda: self.now))
        self.enterContext(patch.object(extract_llm, "load_config", return_value=self.cfg))
        self.ledger = Ledger(str(folder / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.ledger.ensure_patient(1)
        self.calls = []
        self.fault = None

    def seed(self, mid, text):
        self.ledger.save_messages([Message(mid, 1, None, 1, "synthetic", "user", "", "",
            "2026-10-10T00:00:00+09:00", text, "full", False, 0)])
        with self.db:
            self.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=1")
            row = dict(self.db.execute("SELECT * FROM messages WHERE message_id=?", (mid,)).fetchone())
            row.update(_source_binding=inference_dependency_loss.source_binding(self.db, 1, mid),
                       _target=("", "synthetic"))
            integrity = {"completeness_chunks": 1, "completeness": {
                "0": {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}}}
            self.assertEqual(extract_llm._replace_current_tx(
                self.ledger, row, '{"summary":"synthetic"}', integrity=integrity,
                extra_meta={"thin_retried": True}), "written")

    def answer(self, owner, text, **kwargs):
        payload = json.loads(text)
        lane = "A" if "reports" in payload else "B"
        self.calls.append(lane)
        answer = json.dumps({"fact_ids": [r["id"] for r in payload["reports"]]}) if lane == "A" else SCAN
        if lane == self.fault:
            answer = ('{"fact_ids":[],' if lane == "A" else '{"new":[],') + answer[1:]
        return _reply(answer)

    def step(self, lane, *, failed=False):
        result = refresh.run_due(self.ledger, self.cfg, deadline=time.monotonic() + 600,
                                 admit=lambda: True, record_status_enabled=False)
        self.now += 1
        self.assertEqual((result.get("lane"), result["status"], result.get("reason")),
                         (lane, "failed", "patient_context_invalid_response") if failed else (lane, "progressed", None))

    def chunk_ids(self):
        return [row[0] for row in self.db.execute("SELECT artifact_id FROM artifacts WHERE kind=? ORDER BY artifact_id",
                                                 (state.CHUNK,))]

    def view(self):
        return readiness.context_view_input(self.db, 1, cfg=self.cfg)

    def test_server_error_releases_failed_unit_before_cyclic_gc(self):
        self.seed(1, "合成の生活情報。")
        units = []
        work = refresh._work_unit

        def observe(unit):
            units.append(weakref.ref(unit))
            return work(unit)

        with (patch.object(refresh, "_work_unit", observe),
              patch.object(local_llm, "admitted_chat", lambda *args, **kwargs: {"status": 500})):
            enabled = gc.isenabled()
            gc.disable()
            try:
                outcome = refresh.run_due(self.ledger, self.cfg, deadline=time.monotonic() + 600,
                                          admit=lambda: True, record_status_enabled=False)
                self.assertEqual((outcome["status"], outcome["lane"], outcome["reason"]),
                                 ("failed", "B", "patient_context_incomplete_response"))
                self.assertEqual(len(units), 1)
                self.assertIsNone(units[0]())
            finally:
                if enabled:
                    gc.enable()
        scan, _ = state._latest(self.db, state.SCAN, 1, 1)
        self.assertEqual((scan["same_reason"], scan["attempts"], scan["next_try"]),
                         ("local_server", 1, self.now + 600))
        self.assertFalse(self.db.in_transaction)
        self.now = scan["next_try"]
        self.step("B")

    def test_failed_scan_and_summary_resume_without_accepting_or_rescanning(self):
        self.seed(1, "合成の生活情報。")
        self.fault = "B"
        self.step("B", failed=True)
        self.assertFalse(self.chunk_ids())
        scan, _ = state._latest(self.db, state.SCAN, 1, 1)
        self.assertFalse(scan.get("facts"))
        self.assertIsNone(self.view())
        self.now = scan["next_try"]
        self.fault = "A"
        self.step("B")
        self.step("C")
        saved = self.chunk_ids()
        self.assertEqual(len(saved), 1)
        self.step("A", failed=True)
        self.assertFalse(state._overview_rows(self.db, 1))
        self.assertIsNone(self.view())
        for purpose in ("source", "summary"):
            self.assertFalse(self.ledger.artifacts(state._quality_kind(state.QUALITY_PASS, {"purpose": purpose})))
        self.now = state._latest(self.db, state.PROGRESS, 1)[0]["next_try"]
        self.fault = None
        self.step("A")
        self.assertIsNotNone(self.view())
        self.assertEqual(self.chunk_ids(), saved)
        self.assertEqual(self.calls, ["B", "B", "A", "A"])

    def test_failed_update_preserves_prior_publication_and_first_scan_chunk(self):
        self.seed(1, "合成の生活情報。")
        for lane in "BCA":
            self.step(lane)
        shown = state._shown_row(self.db, 1)[0]
        self.assertIsNotNone(self.view())
        self.now += 4 * 3600
        text = "".join(f"合成の生活記録{i:03}。" for i in range(400))
        self.assertGreater(len(plan.scan_chunks(text)), 1)
        self.seed(2, text)
        self.step("B")
        saved = self.chunk_ids()
        self.fault = "B"
        self.step("B")  # Re-plan only the failed, multi-sentence chunk.
        self.assertEqual(self.chunk_ids(), saved)
        self.fault = "A"
        for _ in range(12):
            scan, _ = state._latest(self.db, state.SCAN, 1, 2)
            if scan.get("complete"):
                break
            self.step("B")
        self.step("C")
        self.step("A", failed=True)
        self.assertEqual(state._shown_row(self.db, 1)[0], shown)
        self.assertIsNotNone(self.view())
        self.now = state._latest(self.db, state.PROGRESS, 1)[0]["next_try"]
        self.fault = None
        self.step("A")
        self.assertNotEqual(state._shown_row(self.db, 1)[0], shown)
        self.assertIsNotNone(self.view())
        self.assertEqual(self.chunk_ids()[:len(saved)], saved)
