"""Ordinary local scan retries, through the real HTTP client and a fresh resident process."""
from contextlib import closing, nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import bounded_http
import extract_llm
import extract_llm_resident as resident
from ledger import Ledger
import local_llm
from mcs_contract import Message
import mcs_util
import patient_context_quality_controller as controller
import patient_context_refresh_readiness as readiness
import patient_context_refresh_save as save
import patient_context_refresh_state as state
import scan_wire_testkit as wire


START = 1791676800  # 2026-10-11 09:00 JST
TIMES = (0, 601, 1802, 4203, 9004)
INCOMPLETE = "patient_context_incomplete_response"


class LegacyWait(unittest.TestCase):
    def test_repeated_503_wait_caps_and_expires_on_clock_changes(self):
        key = "1" * 64
        progress, now = {}, START
        for delay in (60, 120, 240, 480, 960, 1920, 3840, 7680, 10800, 10800):
            reserved = save._legacy_scan_wait(progress, key, now, None)
            progress = save._legacy_scan_wait(reserved, key, now + 10, "patient_context_endpoint_unavailable")
            now += 10 + delay
            waits = progress["cloud_waits"]
            self.assertEqual(waits[key][1], now)
            self.assertTrue(state._cloud_waiting(waits, key, now - 1))
            self.assertFalse(state._cloud_waiting(waits, key, now))
        for changed in (now - 10801, now + 86401):
            self.assertFalse(state._cloud_waiting(waits, key, changed))
            reserved = save._legacy_scan_wait(progress, key, changed, None)
            reset = save._legacy_scan_wait(reserved, key, changed, "patient_context_endpoint_unavailable")
            self.assertEqual(reset["cloud_waits"][key], [1, changed + 60])


class _Reply(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = body["messages"][-1]["content"]
        fmt = body.get("response_format", {}).get("type", "plain")
        if text == 'Reply with {"ok": true}':
            self.server.calls.append("probe")
            answer = {"probe": "schema"}
        elif self.server.extracting:
            self.server.calls.append("extract")
            answer = {"symptoms": [], "summary": "合成の記録。"}
        else:
            payload = json.loads(text)
            if wire.is_scan(payload):
                self.server.calls.append(fmt)
                fault = self.server.fault
                if fault == "disconnect":
                    self.close_connection = True
                    return
                if fault == "protocol":
                    return self.reply(200, {"choices": []})
                if fault == "overflow":
                    return self.reply(400, {"error": {"code": "context_length_exceeded"}})
                if fault == "length":
                    return self.reply(200, {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]})
                if fault == "downgrade":
                    return self.reply(400 if fmt == "json_schema" else 500, {})
                if fault:
                    return self.reply(fault, {})
                answer = wire.whole_chunk_answer(payload)
            else:
                self.server.calls.append("summary")
                answer = {"fact_ids": [item["id"] for item in payload["reports"]]}
        self.reply(200, {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]})

    def reply(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _resident_step(port, now, seed, project, before_send):
    endpoint = f"http://127.0.0.1:{port}/v1/chat/completions"
    cfg = {"local_llm": {"url": endpoint, "model": "synthetic"}, "cloud_llm": {"mode": "off"},
           "semantic": {"mode": "off", "judge": "local"},
           "extract": {"patient_context": {"enabled": True, "publication": True}}}
    request = bounded_http.bounded_http_request

    def local_only(url, method, *args, **kwargs):
        if method == "GET" and url == local_llm.probe_urls(endpoint)[1] and not kwargs.get("api_key"):
            return 200, {}, json.dumps([{"id": i, "is_processing": False} for i in range(3)]).encode()
        if url != endpoint or method != "POST" or kwargs.get("api_key") is not None:
            raise SystemExit("unexpected destination")
        if before_send == "unsent":
            raise bounded_http.NotSentTimeout()
        if before_send == "refused":
            raise ConnectionRefusedError()
        return request(url, method, *args, **kwargs)

    # For pre-send faults use an already verified format, so only the body is due.
    if before_send:
        controller._FORMAT_MODES[(endpoint, "synthetic")] = ("schema", time.monotonic())
    busy = patch.object(local_llm, "_request_turn", return_value=nullcontext(None))
    with (busy if before_send == "busy" else nullcontext(),
          patch("socket.socket.connect", side_effect=SystemExit("direct network forbidden")),
          patch.object(bounded_http, "bounded_http_request", local_only),
          patch.object(mcs_util, "load_config_marked", return_value=cfg),
          patch.object(time, "time", return_value=now),
          patch.object(resident.extract_llm_call_context, "_SLOT_OVERRIDE", local_llm.LANES[3]),
          patch.object(resident, "_context_memory_available", return_value=True),
          patch.object(resident, "disk_free_mb", return_value=100000),
          patch.object(state, "acquire_run_lock", lambda: os.open(os.devnull, os.O_RDONLY)),
          closing(Ledger("synthetic.db")) as led):
        if seed:
            led.ensure_patient(project)
            led.save_messages([Message(seed, project, None, 1, "合成", "user", "", "",
                "2026-10-10T00:00:00+09:00", "合成の生活環境を記録しました。", "full", False, 0)])
            with led.db:
                led.db.execute("UPDATE patients SET fetch_state='complete',history_floor=-1 WHERE project_id=?", (project,))
            result = extract_llm.run_pending(led, allow_cloud=False)
        else:
            result = resident._background_context_refresh(led, resident.writer_lock.updater_state(),
                                                          record_status_enabled=False)
        view = readiness.context_view_read(led.db, 1, cfg=cfg)[0]
        return [result.get(k) for k in ("status", "lane", "reason", "done", "error")] + [bool(view)]


class LocalFailureRecovery(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.server = self.enterContext(HTTPServer(("127.0.0.1", 0), _Reply))
        thread = Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.step(0, seed=1)

    def step(self, offset, fault=None, *, seed=0, project=1, before_send=""):
        self.server.calls = []
        self.server.fault = fault
        self.server.extracting = bool(seed)
        env = dict(HOME=str(self.folder), TMPDIR=str(self.folder), MCS_TEST_SANDBOX="1", PATH=os.environ["PATH"],
                   PYTHONPYCACHEPREFIX=str(self.folder / "cache"))
        process = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--resident",
                                  str(self.server.server_port), str(START + offset), str(seed), str(project), before_send],
                                 cwd=self.folder, env=env, capture_output=True, timeout=45)
        self.assertEqual(process.returncode, 0)
        result = json.loads(process.stdout)
        if seed:
            self.assertIn("extract", self.server.calls)
            self.assertEqual(result[3], 1, (result, self.server.calls))
        return result

    def scan(self, mid=1):
        with closing(sqlite3.connect(self.folder / "synthetic.db")) as db:
            row = db.execute("SELECT content FROM artifacts WHERE kind=? AND message_id=?", (state.SCAN, mid)).fetchone()
            return json.loads(row[0]) if row else {}

    def failures(self, failures):
        rows = []
        for index, (offset, fault) in enumerate(zip(TIMES, failures, strict=True), 1):
            result = self.step(offset, fault)
            self.assertEqual(result[:3], ["failed", "B", INCOMPLETE], result)
            extra = {400: ["json_object", "plain"], "downgrade": ["json_object"]}
            self.assertEqual(self.server.calls, ["probe", "json_schema"] + extra.get(fault, []))
            scan = self.scan()
            self.assertEqual((scan["attempts"], scan["failure"]), (index, INCOMPLETE))
            self.assertEqual(scan["next_try"], START + offset + (86400 if index == 5 else 300 * 2**index))
            rows.append((scan["same_reason"], scan["same_reason_streak"], scan["held"]))
        return rows

    def test_local_mixed_failures_keep_daily_retry_after_restart(self):
        rows = self.failures(["disconnect", 500, "protocol", 400, 429])
        self.assertEqual([(streak, held) for _, streak, held in rows], [(1, False)] * 5)
        self.assertEqual([reason for reason, _, _ in rows], [
            "local_transport", "local_server", "local_protocol", "local_rejected", "local_rate_limit"])
        due = self.scan()["next_try"] - START
        self.assertFalse(self.step(due - 1)[-1])
        self.assertEqual(self.server.calls, [])
        for index, lane in enumerate("BCA"):
            result = self.step(due + index)
            self.assertEqual(result[:2], ["progressed", lane], result)
            self.assertEqual(result[-1], lane == "A")
            self.assertEqual(self.server.calls, {
                "B": ["probe", "json_schema"], "C": [], "A": ["probe", "summary"]}[lane])
        self.assertTrue(self.step(due + 3)[-1])
        self.assertEqual(self.server.calls, [])

    def test_legacy_hold_retries_once_after_its_deadline(self):
        self.step(0, 500)
        with closing(sqlite3.connect(self.folder / "synthetic.db")) as db, db:
            db.execute("UPDATE artifacts SET content=json_set(content,'$.attempts',5,'$.same_reason',?,"
                       "'$.same_reason_streak',5,'$.held',json('true'),'$.next_try',?) WHERE kind=?",
                       (INCOMPLETE, START + 86400, state.SCAN))
            meta = json.loads(db.execute("SELECT meta FROM artifacts WHERE kind=?", (state.SCAN,)).fetchone()[0])
        old = dict(self.scan(), _source_meta=meta)
        cfg = {"local_llm": {"url": f"http://127.0.0.1:{self.server.server_port}/v1/chat/completions",
                             "model": "synthetic"}, "cloud_llm": {"mode": "off"}}
        due = START + 86400
        self.assertTrue(readiness._ready(old, due, cfg))
        self.assertIs(readiness._reopened(old, cfg), old)
        key = readiness._legacy_scan_wait_key(old)
        for change in (dict(retry_model="different"), dict(retry_generation=0),
                       dict(_source_meta=dict(meta, source_sig="0" * 64)),
                       dict(_source_meta=dict(meta, contract=dict(meta["contract"], scan_code="different")))):
            self.assertNotEqual(readiness._legacy_scan_wait_key({**old, **change}), key)
        for projects, expected in (([1], False), ([2], True), (None, False)):
            scoped = dict(cfg, cloud_llm={"mode": "on", "project_ids": projects})
            self.assertIs(readiness._ready(old, due, scoped), expected)
        for pid in (None, True, 0, "1"):
            occurrence = dict(old["source_occurrence"], scope={"project_id": pid})
            unknown = dict(old, source_occurrence=occurrence, _source_meta=dict(meta, source_occurrence=occurrence))
            self.assertFalse(readiness._ready(unknown, due, cfg))
        for name, change in {
                "missing metadata": dict(_source_meta={}),
                "ambiguous fallback": dict(_source_meta=dict(meta, route_provider={}, local_fallback=True)),
                "unverified source": dict(_source_meta=dict(meta, source_binding=None)),
                "audit": dict(complete=True), "quality": dict(quality_state="held"),
                "source quality": dict(source_quality_state="held"),
                "unknown response": dict(quality_state="unknown"),
                "refused": dict(quality_refused_sig="0" * 64),
                "quality gate": dict(_quality_held=True), "hidden": dict(rescan_state="held"),
                "early hold": dict(same_reason_streak=4), "unknown": dict(same_reason=None),
                "classified hold": dict(same_reason="local_server"),
                "missing timestamp": dict(failure_at=None),
                "later deadline": dict(next_try=due + 1),
                "unverified unit": dict(failure="patient_context_original_unit_unverified"),
        }.items():
            with self.subTest(case=name):
                self.assertFalse(readiness._ready({**old, **change}, due, cfg))
        self.step(86399)
        self.assertEqual(self.server.calls, [])
        with closing(sqlite3.connect(self.folder / "synthetic.db")) as db:
            for control in ("paused", "running"):
                with db:
                    db.execute("INSERT INTO artifacts(kind,project_id,content) VALUES('semantic_control',1,?)", (control,))
                if control == "paused":
                    self.step(86400)
                    self.assertEqual(self.server.calls, [])
                    self.assertEqual(self.scan()["next_try"], due)
        self.assertEqual(self.step(86400, 503)[:3], ["deferred", "B", "patient_context_endpoint_unavailable"])
        self.assertEqual(self.scan()["next_try"], due)
        self.step(86459)
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.step(86460, 500)[:3], ["failed", "B", INCOMPLETE])
        scan = self.scan()
        self.assertEqual((scan["attempts"], scan["same_reason_streak"], scan["held"]), (6, 1, False))
        self.assertEqual(scan["next_try"], due + 60 + 86400)
        self.step(86461)
        self.assertEqual(self.server.calls, [])

    def test_local_same_failure_stays_held_after_restart(self):
        rows = self.failures([500, "downgrade", 502, 500, 500])
        self.assertEqual([streak for _, streak, _ in rows], [1, 2, 3, 4, 5])
        self.assertTrue(rows[-1][2])
        for days in (1, 7):
            self.assertFalse(self.step(TIMES[-1] + days * 86400)[-1])
            self.assertEqual(self.server.calls, [])

        # Holding the first source must not hold a new source or a different patient.
        offset = TIMES[-1] + 7 * 86400
        for mid, project in ((2, 2), (3, 1)):
            self.step(offset, seed=mid, project=project)
            for _ in range(5):
                self.step(offset)
                if self.scan(mid).get("complete"):
                    break
            self.assertTrue(self.scan(mid).get("complete"))
            self.assertTrue(self.scan()["held"])

    def test_deferrals_do_not_extend_the_streak_and_limits_keep_their_own_paths(self):
        self.step(0, 500)
        for fault, before_send, reason in (
                (503, "", "patient_context_endpoint_unavailable"),
                (None, "unsent", "patient_context_endpoint_unsent"),
                (None, "refused", "patient_context_endpoint_unsent"),
                (None, "busy", "patient_context_turn_busy")):
            result = self.step(601, fault, before_send=before_send)
            self.assertEqual(result[:3], ["deferred", "B", reason])
            self.assertEqual(self.server.calls, [] if before_send else ["probe", "json_schema"])
            scan = self.scan()
            self.assertEqual((scan["attempts"], scan["same_reason_streak"], scan["next_try"]), (1, 1, START + 600))
        self.assertEqual(self.step(601, "overflow")[2], "patient_context_prompt_capacity")
        self.assertEqual(self.step(1802, "length")[:2], ["progressed", "B"])
        scan = self.scan()
        self.assertEqual((scan["attempts"], scan["dropped"]["truncated"]), (0, 1))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--resident"]:
        print(json.dumps(_resident_step(*map(int, sys.argv[2:6]), sys.argv[6])))
    else:
        unittest.main()
