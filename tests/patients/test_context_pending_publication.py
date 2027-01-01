"""Synthetic overviews that wait for their Jev check while the cloud sender changes or stops."""
from datetime import datetime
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
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "mcs"), str(root / "tests/llm")]
    import _mcs_path  # noqa: F401

import extract_llm
import inference_dependency_loss
import patient_context_quota as quota
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import semantic_jev
import test_cloud_switch_settlement as settlement

SCAN = '{"new":[{"u":[0],"category":"living","subject":"unspecified","details":[]}]}'


class PendingPublication(unittest.TestCase):
    """One patient with a published overview and a newer private one, paid to ``original``, awaiting Jev."""

    def setUp(self):
        self.fixture = fixture = settlement.CloudSwitchSettlement()
        self.enterContext(fixture.callers("patient_context"))
        fixture.seed_summary()
        fixture.on_post = lambda: None
        fixture.cfg["semantic"] = {"mode": "assist", "project_ids": [1], "daily_request_budget": 3000, "judge": "jev"}
        self.ledger, self.db, self.now = fixture.ledger, fixture.ledger.db, time.time()
        self.jev, self.refuse_next = 0, False
        client, post = semantic_jev.JevClient, fixture.post

        def answer(sender, method, body, timeout, **kwargs):
            fixture.reply = '{"fact_ids":["1"]}' if "fact_ids" in json.dumps(body) else SCAN
            return post(sender, method, body, timeout, **kwargs)

        fixture.post = answer
        for target, name, value in (
                (time, "time", lambda: self.now), (semantic_jev, "api_key", lambda *_: "synthetic-jev"),
                (semantic_jev, "JevClient", lambda **kw: client(post_fn=self.judge, **kw)),
                (state, "acquire_run_lock", lambda *_, **__: os.open(os.devnull, os.O_RDONLY)),
                (readiness, "_extraction_qc_ready", lambda *_, **__: True)):
            self.enterContext(patch.object(target, name, value))
        for _ in range(6):
            self.step()
        self.assertTrue(self.coverage()["complete"])
        self.now += 4 * 3600   # past the generation interval
        self.save_message("合成の追記")
        for _ in range(4):
            self.step()
            if len(state._overview_rows(self.db, 1)) == 2:
                break
        (self.private, _, waiting), (self.shown, _, shown) = state._overview_rows(self.db, 1)
        self.assertEqual((waiting["published"], shown["published"]), (False, True))
        self.assertEqual(waiting["provider"]["backend"], fixture.original)
        self.posts, self.judged = len(fixture.posts), self.jev

    def judge(self, body, timeout):
        self.jev += 1
        if self.refuse_next:
            self.refuse_next = False
            return 402, {}, b""
        answers = {}
        for name, question in body["questions"].items():
            options = question["criteria"]
            choice = next(option for option in ("supports", "omission_ok", "complete") if option in options)
            answers[name] = dict(type="choice", choice=choice, confidence=1.0,
                                 probabilities={option: float(option == choice) for option in options})
        return 200, {}, json.dumps(dict(model=body["model"], answers=answers,
                                        usage=dict(input_tokens=1, output_tokens=1))).encode()

    def save_message(self, text):
        stamp = datetime.fromtimestamp(self.now, settlement.cloud_policy.JST).isoformat()
        self.ledger.save_messages([settlement.Message(
            2, 1, None, 1, "synthetic", "user", "", "", stamp, f"<p>{text}</p>", "full", False, 0)])
        row = dict(self.db.execute("SELECT * FROM messages WHERE message_id=2").fetchone())
        row.update(_source_binding=inference_dependency_loss.source_binding(self.db, 1, 2), _target=("", "synthetic"))
        integrity = {"completeness_chunks": 1, "completeness": {
            "0": {"state": "hint_gaps_resolved", "remaining_hint_candidates": 0}}}
        with self.db:
            self.assertEqual(extract_llm._replace_current_tx(
                self.ledger, row, '{"summary":"synthetic"}', integrity=integrity,
                extra_meta={"thin_retried": True}), "written")

    def step(self, role="any"):
        result = refresh.run_due(self.ledger, self.fixture.cfg, deadline=time.monotonic() + 600, admit=lambda: True,
                                 local_admit=lambda: False, role=role, record_status_enabled=False)
        self.now += 61
        return result

    def coverage(self):
        return readiness.inference_coverage(self.db, 1, self.fixture.cfg)

    def assert_published_once(self, role="any"):
        slots = len(self.ledger.artifacts(quota.KIND))
        for _ in range(8):
            result = self.step(role)
            self.assertNotEqual(result["status"], "source_changed", result)
            rows = state._overview_rows(self.db, 1)
            if len(rows) == 2:
                # Neither rewritten nor shown while it waits; the published one stays beside it.
                self.assertEqual([row[0] for row in rows], [self.private, self.shown])
            if result.get("reason") == refresh.NOTHING_DUE_REASON:
                break
        else:
            self.fail("the overview never settled")
        (_, _, meta), = rows
        self.assertTrue(meta["published"] and meta["quality_audit_key"])
        self.assertNotIn("quality_audit_status", meta)
        self.assertEqual(meta["provider"]["backend"], self.fixture.original)
        self.assertFalse(state._latest(self.db, state.PROGRESS, 1)[0]["summary_pending"])
        self.assertEqual(len(self.fixture.posts), self.posts)   # the paid overview was never asked again
        self.assertEqual(self.jev, self.judged + 2)   # this overview once, and the added post's last page
        self.assertEqual(len(self.ledger.artifacts(quota.KIND)), slots)
        coverage = self.coverage()
        self.assertTrue(coverage["complete"] and coverage["publication_eligible"], coverage)
        self.assertIsNotNone(readiness.context_view_input(self.db, 1, cfg=self.fixture.cfg))

    def test_every_sender_change_publishes_the_waiting_overview_once(self):
        for case in ("priority", "stopped", "takeover"):
            with self.subTest(case=case):
                if case != "priority":
                    self.doCleanups()
                    self.setUp()
                # The live route names the other provider, which never received this overview.
                self.fixture.switch(other="off" if case == "stopped" else "on",
                                    original="off" if case == "stopped" else "on")
                route = state._route(self.fixture.cfg, 1)["provider"]
                self.assertEqual(route["backend"], self.fixture.other)
                self.assert_published_once("local_takeover" if case == "takeover" else "any")

    def test_an_edit_while_the_sender_is_stopped_never_publishes_the_old_candidate(self):
        self.fixture.switch(other="off", original="off")
        self.save_message("訂正後の合成記録")
        for _ in range(4):
            self.step()
            self.assertEqual(state._shown_row(self.db, 1)[0], self.shown)
        self.assertEqual(len(self.fixture.posts), self.posts)

    def test_an_unanswered_check_waits_as_long_after_a_priority_change(self):
        self.refuse_next = True   # the overview's check, which is due first
        self.fixture.switch()
        began, attempts = self.now, []
        while self.now < began + 1000:
            at = self.now - began
            result = self.step()
            if result.get("lane") == "A":
                self.assertEqual(result["reason"], "summary_quality_unknown")
                attempts.append(at)
        # 60 s doubled each time: the checks at 61 s steps are 1, 2, 4 and 8 steps apart.
        self.assertEqual(attempts, [0, 61, 183, 427, 915])
        self.assertEqual(self.coverage()["quality"]["summary"], "held")
        self.assertEqual([row[0] for row in state._overview_rows(self.db, 1)], [self.private, self.shown])


if __name__ == "__main__":
    unittest.main()
