"""Synthetic corrections through the cloud resident, real reservations and stubbed HTTP."""
from contextlib import nullcontext
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import anthropic_client
import bounded_http
import cloud_backlog
import cloud_inference
import cloud_policy
import cloud_usage_tally
import external_transfer
import extract_llm
import extract_llm_provider
import mcs_util
import openai_client
import patient_context_plan as plan
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import scan_wire_testkit as wire
import semantic_jev
import test_context_ready_edit as support


EDITS = [f"合成の訂正第{i}版。" for i in range(1, 11)]
PEER = "合成の別患者の投稿。"


class CloudChurn(unittest.TestCase):
    def setUp(self):
        day = datetime.fromisoformat(anthropic_client.PRICE_CHECKED_ON)
        self.midnight = day.replace(tzinfo=support.JST).timestamp()
        self.enterContext(patch.object(support, "MIDNIGHT", self.midnight))
        self.f = f = support.ReadyEdit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(time, "monotonic", lambda: f.now - self.midnight))
        root = str(Path(f.path).parent)
        for module in (extract_llm, extract_llm_provider, cloud_inference, mcs_util):
            self.enterContext(patch.object(module, "HOME", root))
        for module in (cloud_inference, extract_llm):
            self.enterContext(patch.object(module, "load_config", lambda: f.cfg))
        self.env = Path(root) / ".env"
        self.env.touch(mode=0o600)
        self.switch("on")
        self.block = f.cfg["cloud_llm"]
        self.block.update(mode="on", provider="auto", provider_order=["openai", "anthropic"],
                          project_ids=[1, 2], routes=["patient_context"], daily_request_budget=100)
        self.enterContext(patch.object(cloud_backlog, "request_slot", lambda *_: nullcontext(True)))
        self.enterContext(patch.object(external_transfer, "status",
                                      return_value={"state": "not_required", "auto_enable": True}))
        self.enterContext(patch.object(openai_client.OpenAIClient, "request",
                                      side_effect=AssertionError("no explicit grant")))
        self.enterContext(patch.object(anthropic_client.AnthropicClient, "request", self.post))
        self.posts = []

    def switch(self, enabled):
        self.env.write_text("MCS_OPENAI_API_KEY=synthetic-openai\nMCS_ANTHROPIC_API_KEY=synthetic-anthropic\n"
                            f"MCS_ANTHROPIC_ENABLED={enabled}\n")

    def post(self, method, body, timeout, **kwargs):
        self.assertEqual(method, "POST")
        self.assertFalse(self.f.db.in_transaction)
        rows = self.f.ledger.artifacts("cloud_usage_reserve")
        self.assertEqual(len(rows), len(self.posts) + 1)
        reservation = json.loads(rows[-1]["meta"])
        self.assertEqual((reservation["route"], reservation["model"]), ("patient_context", body["model"]))
        payload = json.loads(body["messages"][0]["content"])
        self.posts.append((reservation["project_id"], reservation["reservation_id"], payload))
        if wire.is_scan(payload):
            answer = wire.whole_chunk_answer(payload)
        else:
            answer = {"fact_ids": [item["id"] for item in payload["reports"]]}
        return 200, {}, json.dumps({"model": body["model"], "stop_reason": "end_turn",
            "content": [{"type": "text", "text": json.dumps(answer)}],
            "usage": {"input_tokens": 10, "output_tokens": 2}}).encode()

    def assert_settled(self, *, historical=()):
        results = [json.loads(row["meta"]) for row in self.f.ledger.artifacts("cloud_usage_result")]
        ids = [rid for _, rid, _ in self.posts]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual([r["reservation_id"] for r in results], ids)
        self.assertTrue(all(r["http_class"] == "http_200" for r in results))
        tally = cloud_usage_tally.usage_report(self.f.ledger)
        self.assertEqual((tally["daily_requests"], tally["unresolved_requests"]), (len(ids), 0))
        cost = sum(Decimal(r["cost_usd"]) for r in results)
        self.assertGreater(cost, 0)
        self.assertEqual(cost, Decimal(tally["settled_cost_usd"]))
        self.assertEqual(cost, Decimal(tally["providers"]["anthropic"]["cost_usd"]))
        # Local traffic is allowed only for the named displaced originals. Their
        # results must never be used for a paid response or for the new summary.
        self.assertEqual(self.f.calls, [("B", False)] * len(historical))
        self.assertEqual(self.f.scanned, list(historical))
        self.assertEqual(len(self.f.ledger.artifacts("chat_revision_review_v1", 1)), len(historical))

    def medical_room(self):
        self.f.ledger.ensure_patient(1)
        with self.f.db:
            self.f.db.execute("UPDATE patients SET project_type='medical' WHERE project_id=1")

    def step(self):
        f = self.f
        result = support.resident._background_context_refresh(f.ledger, f.initial, cloud_worker=True,
                                                              record_status_enabled=False)
        f.now += 1
        self.assertNotIn(result["status"], ("error", "failed"), result)
        return result

    def history(self, slots):
        self.block["mode"] = "off"
        self.f.history(slots)
        self.block["mode"] = "on"

    def coverage(self, pid=1):
        return readiness.inference_coverage(self.f.db, pid, self.f.cfg)

    def test_ten_corrections_share_the_last_overview_and_leave_the_peer_its_own_slot(self):
        f = self.f
        self.medical_room()
        self.history(3)
        for i, text in enumerate(EDITS):
            f.post(1, 32700 + i, text)
            if i == 1:
                f.post(20, 32701, PEER, pid=2)
            self.step()
        for _ in range(16):
            if self.coverage()["complete"] and self.coverage(2)["complete"]:
                break
            self.step()
        self.assertEqual(f.published(1, pid=2)["facts"][0]["evidence"], PEER)
        self.assertEqual(len(f.ledger.artifacts(quota.KIND, 2)), 1)
        self.assertEqual([len(p["reports"]) for pid, _, p in self.posts if pid == 1 and "reports" in p], [3])
        self.assertEqual(f.slots(), 4)
        view = f.published(3)
        self.assertEqual([x["evidence"] for x in view["facts"] if x["source_key"] == 1], EDITS[-1:])
        sent = [wire.scan_text(p) for pid, _, p in self.posts if pid == 1 and wire.is_scan(p)]
        self.assertEqual(sent, [EDITS[i] for i in (0, 2, 4, 9)])
        self.assert_settled(historical=sent[:-1])

    def test_overwritten_originals_are_only_reviewed_locally_despite_cloud_grant(self):
        self.medical_room()
        f = self.f
        self.history(3)
        for i, text in enumerate(EDITS):
            f.now = self.midnight + 32700 + i
            f.ledger.save_messages([support.Message(1, 1, None, 1, "合成", "user", "", "",
                "2026-10-17T22:00:00+09:00", text, "full", False, 0)])
        self.assertEqual(extract_llm.run_pending(f.ledger, allow_cloud=False)["done"], 1)
        self.assertEqual(self.coverage()["dependencies"]["coverage"]["repairable"], 9)
        for remaining in reversed(range(9)):
            self.assertEqual(self.step().get("revision_checked"), 1)
            self.assertEqual(self.coverage()["dependencies"]["gaps"], remaining)
            self.assertEqual(f.slots(), 3)
            self.assertFalse(self.posts)
        for _ in range(10):
            if self.coverage()["complete"]:
                break
            self.step()
        self.assertEqual([wire.scan_text(p) for _, _, p in self.posts if wire.is_scan(p)], EDITS[-1:])
        self.assertEqual([len(p["reports"]) for _, _, p in self.posts if "reports" in p], [3])
        self.assertEqual([r["evidence"] for r in f.published(3)["facts"] if r["source_key"] == 1], EDITS[-1:])
        self.assertEqual(f.slots(), 4)
        self.assertEqual(self.step()["done"], 0)
        self.assert_settled(historical=EDITS[:-1])

    def test_split_correction_recovers_paid_answer_then_stops_at_budget_and_switch(self):
        f = self.f
        self.enterContext(patch.object(plan, "SCAN_CHUNK", 80))
        self.block["daily_request_budget"] = 1
        f.post(1, 32690, EDITS[0])
        text = "".join(f"合成の第{i}項の居住記録です。" for i in range(11))
        f.post(1, 32700, text)
        # Stop after settlement, before any cursor write. Restart with no in-memory answer.
        with patch.object(refresh, "_read_save_proofs", return_value={"status": "deferred", "done": 0}):
            self.assertEqual(self.step()["done"], 0)
        self.assertFalse(f.ledger.artifacts(state.SCAN))
        self.assertEqual(len(self.posts), 1)
        self.assert_settled()
        f.open_ledger()
        self.assertEqual(self.step()["done"], 1)
        scan, = f.ledger.artifacts(state.SCAN)
        self.assertEqual(json.loads(scan["content"])["cursor"], 1)
        self.assertEqual(self.step()["reason"], "patient_context_cloud_budget")
        self.block["daily_request_budget"] = 100
        self.switch("off")
        f.now += 70
        self.assertEqual(self.step()["done"], 0)
        self.assertEqual(len(self.posts), 1)
        self.assert_settled()
        self.assertFalse(f.ledger.artifacts("cloud_usage_disposition"))
        self.switch("on")
        f.now += 70
        for _ in range(8):
            if self.step()["status"] == "complete":
                break
        chunks = [wire.scan_text(p) for _, _, p in self.posts if wire.is_scan(p)]
        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(chunks), text)
        self.assertEqual(len(self.posts), len(chunks) + 1)
        f.published(len(chunks))
        self.assert_settled()

    def test_permission_revoked_after_reservation_prevents_dispatch(self):
        def revoke():
            with self.f.db:
                self.f.db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=1")

        self.check_revocation(revoke)

    def test_sender_key_changed_after_reservation_prevents_dispatch(self):
        def replace_key():
            self.env.write_text(self.env.read_text().replace("synthetic-anthropic", "synthetic-replacement"))

        self.check_revocation(replace_key)

    def check_revocation(self, change):
        f = self.f
        f.post(1, 32700, EDITS[0])
        f.post(1, 32701, EDITS[1])
        factory = cloud_policy.usage_reserver

        def revoking(*args, **kwargs):
            reserve = factory(*args, **kwargs)

            def revoke(body, timeout):
                row = reserve(body, timeout)
                change()
                return row

            return revoke

        with patch.object(cloud_policy, "usage_reserver", revoking):
            self.assertEqual(self.step()["done"], 0)
        self.assertFalse(self.posts or f.calls or f.slots())
        reserve, = f.ledger.artifacts("cloud_usage_reserve")
        result, = f.ledger.artifacts("cloud_usage_result")
        self.assertEqual(json.loads(result["meta"])["reservation_id"], json.loads(reserve["meta"])["reservation_id"])
        self.assertEqual(json.loads(result["meta"])["http_class"], "not_sent")
        self.assertEqual(Decimal(cloud_usage_tally.usage_report(f.ledger)["monthly_cost_usd"]), 0)
        self.assertFalse(f.ledger.artifacts(state.SCAN))

    def judge(self, url, method, body, timeout, **kwargs):
        self.assertEqual((url, method), (semantic_jev.JEV_ENDPOINT, "POST"))
        answers = {}
        for name, question in body["questions"].items():
            options = question["criteria"]
            choice = next(o for o in ("supports", "omission_ok", "complete", "routine") if o in options)
            answers[name] = dict(type="choice", choice=choice, confidence=1.0,
                                 probabilities={o: float(o == choice) for o in options})
        return 200, {}, json.dumps(dict(model=body["model"], answers=answers,
                                        usage=dict(input_tokens=1, output_tokens=1))).encode()

    def test_tenth_edit_after_paid_overview_before_save_keeps_charge_and_requires_new_input(self):
        f = self.f
        self.history(1)
        f.cfg["semantic"] = {"mode": "assist", "judge": "jev", "project_ids": [1, 2],
                             "daily_request_budget": 3000}
        self.env.write_text(self.env.read_text() + "TYPESAFE_API_KEY=synthetic\nMCS_JEV_ENABLED=on\n")
        self.enterContext(patch.object(bounded_http, "bounded_http_request", self.judge))
        for i, text in enumerate(EDITS[:-1]):
            f.post(1, 10600 + i, text)
        # Finish source QA while A is still interval-limited.
        for _ in range(6):
            self.step()
            if self.coverage()["sources"]["audited"] == 1:
                break
        self.assertEqual(self.coverage()["sources"]["audited"], 1)
        self.assertEqual(wire.scan_text(self.posts[0][2]), EDITS[-2])
        before = state._shown_row(f.db, 1)[0]
        read = refresh._read_save_proofs

        def edit_before_save(unit):
            self.assertEqual(unit.lane, "A")
            self.assertEqual(len(self.posts), 2)
            self.assert_settled()
            f.post(1, 10802, EDITS[-1])
            return read(unit)

        f.now = self.midnight + 10802
        with patch.object(refresh, "_read_save_proofs", edit_before_save):
            self.assertEqual(self.step()["done"], 0)
        self.assertEqual(state._shown_row(f.db, 1)[0], before)
        self.assertEqual(f.slots(), 2)
        f.open_ledger()
        f.post(20, 10803, PEER, pid=2)
        for _ in range(18):
            self.step()
            if self.coverage(2)["complete"] and self.coverage()["sources"]["audited"] == 1:
                break
        self.assertEqual(f.published(1, pid=2)["facts"][0]["evidence"], PEER)
        self.assertEqual(self.coverage()["sources"]["audited"], 1)
        self.assertFalse(self.coverage()["complete"])
        self.assertEqual(f.slots(), 2)
        f.now = self.midnight + 10802 + quota.INTERVAL
        for _ in range(6):
            self.step()
            if self.coverage()["complete"]:
                break
        self.assertEqual(f.published(1)["facts"][0]["evidence"], EDITS[-1])
        generations = [json.loads(r["content"]) for r in f.ledger.artifacts(quota.KIND, 1)]
        self.assertEqual(len(generations), 3)
        self.assertEqual(len({g["input_key"] for g in generations}), 3)
        self.assertNotEqual(generations[1]["state"], "released")
        self.assertEqual(generations[2]["reserved_at"] - generations[1]["reserved_at"], quota.INTERVAL)
        self.assertEqual([pid for pid, _, p in self.posts if "reports" in p], [1, 2, 1])
        self.assert_settled()


if __name__ == "__main__":
    unittest.main()
