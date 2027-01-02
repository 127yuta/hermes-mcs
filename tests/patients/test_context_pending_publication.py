"""Synthetic overviews that wait for their Jev check while the cloud sender changes or stops."""
from contextlib import closing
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
from inference_version import LEGACY_VERSION
import patient_context_quota as quota
import patient_context_quality_receipts as receipts
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import semantic_jev
import semantic_runtime
import test_cloud_switch_settlement as settlement

SCAN = '{"new":[{"u":[0],"category":"living","subject":"unspecified","details":[]}]}'


class PendingPublication(unittest.TestCase):
    """One patient with a published overview and a newer private one, paid to ``original``, awaiting Jev."""

    def setUp(self, *, automatic_judge=False):
        self.fixture = fixture = settlement.CloudSwitchSettlement()
        self.enterContext(fixture.callers("patient_context"))
        fixture.seed_summary()
        fixture.on_post = lambda: None
        fixture.cfg["semantic"] = {"mode": "assist", "project_ids": [1], "daily_request_budget": 3000, "judge": "jev"}
        if automatic_judge:
            del fixture.cfg["semantic"]["mode"], fixture.cfg["semantic"]["judge"]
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
            if choice == "omission_ok" and getattr(self, "require_repair", False):
                choice = "important_missing"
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

    def remove_pass(self):
        key = state._shown(self.db, 1)[1]["quality_audit_key"]
        with self.db:
            removed = self.db.execute("DELETE FROM artifacts WHERE project_id=1 AND kind=? "
                                      "AND json_extract(meta,'$.audit_key')=?", (state.QUALITY_PASS, key))
            self.assertEqual(removed.rowcount, 1)
        self.assertEqual(self.coverage()["status"], "summary_pending")
        self.assertIsNone(readiness.context_view_input(self.db, 1, cfg=self.fixture.cfg))
        return key

    def accounting(self):
        return (len(self.fixture.posts), self.jev, [tuple(row) for row in self.db.execute(
            "SELECT * FROM artifacts WHERE kind IN (?,?,'cloud_usage_reserve','semantic_usage') ORDER BY artifact_id",
            (quota.KIND, state.QUALITY))])

    def test_missing_pass_reopens_only_overview_after_reconnect(self):
        self.assert_published_once()
        key = self.remove_pass()
        before = self.accounting()
        path = self.db.execute("PRAGMA database_list").fetchone()[2]
        self.ledger = self.enterContext(closing(settlement.Ledger(path)))
        self.db = self.ledger.db
        snapshot, _, pending = readiness._pending(self.db, 1, self.fixture.cfg, now=self.now)
        results = [self.step(), self.step()]
        self.assertEqual((snapshot["unfinished"], pending, [(r.get("lane"), r["done"]) for r in results]),
                         (True, {"A": True, "B": False, "C": False}, [("A", 1), (None, 0)]), results)
        self.assertEqual(self.accounting(), before)
        self.assertEqual(state._shown(self.db, 1)[1]["quality_audit_key"], key)
        self.assertTrue(self.coverage()["complete"])
        self.assertIsNotNone(readiness.context_view_input(self.db, 1, cfg=self.fixture.cfg))

    def test_restore_uses_published_route_when_sender_changes(self):
        self.assert_published_once()
        cfg = self.fixture.cfg
        settings = settlement.cloud_inference.resolve_cloud_settings(cfg)
        before = self.accounting()
        for mode in ("off", "shadow", "key_removed"):
            with self.subTest(mode=mode):
                key = self.remove_pass()
                if mode == "key_removed":
                    self.fixture.env.write_text("")
                live = "off" if mode == "key_removed" else mode
                with (patch.object(settlement.cloud_inference, "resolve_cloud_settings",
                                   return_value={**settings, "mode": live}),
                      patch.object(extract_llm, "cloud_route_mode", return_value=(live, None))):
                    self.assertIsNone(state._route(cfg, 1)["provider"])
                    result = self.step()
                    self.assertEqual((result.get("lane"), result["done"]), ("A", 1), result)
                    self.assertEqual(self.step()["done"], 0)
                    self.assertEqual(state._shown(self.db, 1)[1]["quality_audit_key"], key)
                    view, coverage = readiness.context_view_read(self.db, 1, cfg=cfg)
                    self.assertTrue(view and coverage["complete"])
                    self.assertEqual(self.accounting(), before)

    def missing_pass_with_refusal(self):
        self.assert_published_once()
        key = state._shown(self.db, 1)[1]["quality_audit_key"]
        meta = json.loads(self.db.execute("SELECT meta FROM artifacts WHERE project_id=1 AND kind=? "
            "AND json_extract(meta,'$.audit_key')=?", (state.QUALITY_PASS, key)).fetchone()[0])
        self.remove_pass()
        failure = self.ledger.artifact_add(state.QUALITY_FAIL, "{}", project_id=1,
                                           meta={**meta, "failure_key": "a" * 64})
        return key, failure

    def test_missing_pass_does_not_reverse_a_prior_refusal(self):
        key, failure = self.missing_pass_with_refusal()
        before = self.accounting()
        result = self.step()
        self.assertEqual(result.get("lane"), "A")
        self.assertFalse(receipts._quality_pass_present(self.db, 1, {"audit_key": key}))
        self.assertFalse(self.coverage()["complete"])
        self.assertEqual(self.accounting(), before)
        self.assertEqual([self.step().get("lane") for _ in range(4)], [None] * 4)
        self.assertEqual(self.coverage()["quality"]["summary"], "failed")
        with self.db:
            self.db.execute("DELETE FROM artifacts WHERE artifact_id=?", (failure,))
        self.assertEqual(self.step()["done"], 1)
        self.assertTrue(self.coverage()["complete"])
        self.assertEqual(self.accounting(), before)

    def test_repaired_pass_is_not_blocked_by_the_rejected_selection(self):
        self.require_repair = True

        def repair(sender, method, body, timeout, **kwargs):
            payload = json.loads(body["input"])
            self.assertTrue(payload["findings"])
            self.fixture.reply = json.dumps({"fact_ids": [row["id"] for row in payload["reports"]]})
            return settlement.CloudSwitchSettlement.post(self.fixture, sender, method, body, timeout, **kwargs)

        with patch.object(self.fixture, "post", repair):
            for _ in range(8):
                result = self.step()
                if self.coverage()["complete"]:
                    break
            self.assertTrue(self.coverage()["complete"], result)
        doc, meta = state._shown(self.db, 1)
        self.assertEqual(len(doc["summary"]), 2)
        self.assertIn("quality_repair_ref", meta)
        failures = self.ledger.artifacts(state.QUALITY_FAIL)
        self.assertEqual(len(failures), 1)
        self.remove_pass()
        before = self.accounting()
        with (patch.object(self.fixture, "post", side_effect=AssertionError("unexpected dispatch")),
              patch.object(self, "judge", side_effect=AssertionError("unexpected recheck"))):
            result = self.step()
            self.assertEqual((result.get("lane"), result["done"]), ("A", 1), result)
            self.assertEqual(self.step()["done"], 0)
        view, coverage = readiness.context_view_read(self.db, 1, cfg=self.fixture.cfg)
        self.assertTrue(coverage["complete"])
        self.assertEqual(view["summary"], doc["summary"])
        self.assertEqual(self.ledger.artifacts(state.QUALITY_FAIL), failures)
        self.assertEqual(self.accounting(), before)

    def test_stopped_sender_keeps_the_failed_candidate_on_hold(self):
        _, failure = self.missing_pass_with_refusal()
        before = self.accounting()
        settings = settlement.cloud_inference.resolve_cloud_settings(self.fixture.cfg)
        with (patch.object(settlement.cloud_inference, "resolve_cloud_settings", return_value={**settings, "mode": "off"}),
              patch.object(extract_llm, "cloud_route_mode", return_value=("off", None))):
            results = [self.step() for _ in range(3)]
            self.assertEqual([r.get("lane") for r in results], ["A", None, None], results)
            self.assertEqual(results[0]["reason"], "summary_quality_failed")
            self.assertFalse(self.coverage()["complete"])
            with self.db:
                self.db.execute("DELETE FROM artifacts WHERE artifact_id=?", (failure,))
            self.assertEqual(self.step()["done"], 1)
            self.assertTrue(self.coverage()["complete"])
        self.assertEqual(self.accounting(), before)

    def test_invalid_pass_is_held_without_appending_or_replacing_it(self):
        self.assert_published_once()
        key = state._shown(self.db, 1)[1]["quality_audit_key"]
        with self.db:
            row, = self.db.execute("UPDATE artifacts SET content='{}' WHERE project_id=1 AND kind=? "
                "AND json_extract(meta,'$.audit_key')=? RETURNING artifact_id", (state.QUALITY_PASS, key)).fetchone()
        before = self.accounting()
        self.assertFalse(self.coverage()["complete"])
        result = self.step()
        self.assertEqual((result.get("lane"), result.get("reason"), result.get("quality_detail")),
                         ("A", "summary_quality_held", "save_receipt_invalid"), result)
        self.assertEqual([tuple(r) for r in self.db.execute("SELECT artifact_id,content FROM artifacts "
            "WHERE project_id=1 AND kind=? AND json_extract(meta,'$.audit_key')=?", (state.QUALITY_PASS, key))],
            [(row, "{}")])
        self.assertFalse(self.coverage()["complete"])
        self.assertEqual([self.step().get("lane") for _ in range(2)], ["A", None])
        with self.db:
            self.db.execute("DELETE FROM artifacts WHERE artifact_id=?", (row,))
        self.assertEqual(self.step()["done"], 1)
        self.assertTrue(self.coverage()["complete"])
        self.assertEqual(self.accounting(), before)

    def add_extra_answer(self, key):
        content, raw = self.db.execute("SELECT content,meta FROM artifacts WHERE project_id=1 AND kind=? "
            "AND json_extract(meta,'$.audit_key')=? LIMIT 1", (state.QUALITY, key)).fetchone()
        extra = {**json.loads(raw), "fact_id": state._digest("extra synthetic fact")}
        return self.ledger.artifact_add(state.QUALITY, content, project_id=1, meta=extra)

    def test_extra_answer_holds_restoration_until_the_audit_matches(self):
        self.assert_published_once()
        key = self.remove_pass()
        row = self.add_extra_answer(key)
        before = self.accounting()
        results = [(self.step(), self.coverage()["complete"]) for _ in range(3)]
        self.assertEqual([(r.get("lane"), r["done"], complete) for r, complete in results],
                         [("A", 0, False), ("A", 0, False), (None, 0, False)])
        first, _ = results[0]
        self.assertEqual(first["reason"], "summary_quality_held")
        self.assertEqual(first["quality_detail"], "save_receipt_invalid")
        self.assertFalse(receipts._quality_pass_present(self.db, 1, {"audit_key": key}))
        self.assertIsNone(readiness.context_view_input(self.db, 1, cfg=self.fixture.cfg))
        self.assertEqual(self.accounting(), before)
        # Correct only the synthetic association. A different audit must not block this one.
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=json_set(meta,'$.audit_key',?) WHERE artifact_id=?",
                            (state._digest("other synthetic audit"), row))
        before = self.accounting()
        self.assertEqual(self.step()["done"], 1)
        self.assertTrue(self.coverage()["complete"])
        self.assertEqual(self.step()["done"], 0)
        self.assertEqual(self.accounting(), before)

    def test_extra_answer_does_not_overwrite_an_existing_pass(self):
        self.assert_published_once()
        key = state._shown(self.db, 1)[1]["quality_audit_key"]
        row = self.add_extra_answer(key)
        before = self.accounting()
        original = self.ledger.artifacts(state.QUALITY_PASS)
        overview = state._overview_rows(self.db, 1)
        self.assertIsNone(readiness.context_view_input(self.db, 1, cfg=self.fixture.cfg))
        result = self.step()
        self.assertEqual((result.get("reason"), result["done"]), ("summary_quality_held", 0))
        self.assertEqual(self.ledger.artifacts(state.QUALITY_PASS), original)
        self.assertEqual(state._overview_rows(self.db, 1), overview)
        self.assertEqual(self.accounting(), before)
        # The same audit key from a prior inference generation is out of scope.
        with self.db:
            self.db.execute("UPDATE artifacts SET meta=json_set(meta,?,?) WHERE artifact_id=?",
                            ("$." + state.VERSION_KEY, LEGACY_VERSION, row))
        self.assertTrue(self.coverage()["complete"])
        self.assertEqual(self.step()["done"], 0)
        self.assertEqual(self.ledger.artifacts(state.QUALITY_PASS), original)

    def test_missing_pass_never_reasks_or_overrides_lost_claim(self):
        self.assert_published_once()
        key = self.remove_pass()
        before = self.accounting()
        with patch.object(receipts, "_quality_owns", return_value=False):
            result = self.step()
        self.assertEqual(result.get("lane"), "A")
        self.assertTrue(result["reason"].startswith("summary_quality_unavailable"))
        self.assertFalse(self.coverage()["complete"])
        self.assertEqual(self.accounting(), before)
        original = semantic_runtime.patient_summary_request_problem

        def unresolved(db, pid, identity, *args, **kwargs):
            if identity["audit_key"] == key:
                return "patient_summary_quality_unresolved_request"
            return original(db, pid, identity, *args, **kwargs)

        self.now += 3600
        with patch.object(semantic_runtime, "patient_summary_request_problem", unresolved):
            result = self.step()
        self.assertEqual(result.get("lane"), "A")
        self.assertFalse(self.coverage()["complete"])
        self.assertEqual(self.accounting(), before)
        with self.db:
            answer, = self.db.execute("DELETE FROM artifacts WHERE artifact_id=(SELECT artifact_id FROM artifacts "
                "WHERE kind=? AND project_id=1 AND json_extract(meta,'$.audit_key')=? LIMIT 1) RETURNING content,meta",
                (state.QUALITY, key)).fetchall()
        before = self.accounting()
        self.now += 3600
        result = self.step()
        self.assertEqual(result.get("lane"), "A")
        self.assertTrue(result.get("reason", "").startswith("summary_quality_"), result)
        self.assertFalse(self.coverage()["complete"])
        self.assertFalse(receipts._quality_pass_present(self.db, 1, {"audit_key": key}))
        self.assertEqual(self.accounting(), before)
        self.assertEqual([self.step().get("lane") for _ in range(4)], ["A", None, "A", None])
        self.assertEqual(self.accounting(), before)
        self.ledger.artifact_add(state.QUALITY, answer[0], project_id=1, meta=json.loads(answer[1]))
        restored = self.accounting()
        self.assertEqual(self.step()["done"], 1)
        self.assertTrue(self.coverage()["complete"])
        self.assertEqual(self.accounting(), restored)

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


class AutomaticJudge(unittest.TestCase):
    def test_missing_pass_uses_the_published_judge_after_key_removal(self):
        case = PendingPublication()
        self.addCleanup(case.doCleanups)
        case.setUp(automatic_judge=True)
        case.assert_published_once()
        key = case.remove_pass()
        before = case.accounting()
        with patch.object(semantic_jev, "api_key", return_value=None):
            cfg = case.fixture.cfg
            changed = {**cfg, "semantic": {**cfg["semantic"], "judge": "local"}}
            mark = receipts._quality_mark_pass

            def change_before_write(*args, **kwargs):
                with patch.object(extract_llm, "load_config", return_value=changed):
                    return mark(*args, **kwargs)

            with patch.object(receipts, "_quality_mark_pass", side_effect=change_before_write) as attempted:
                self.assertEqual(case.step()["done"], 0)
                attempted.assert_called_once()
            self.assertFalse(receipts._quality_pass_present(case.db, 1, {"audit_key": key}))
            result = case.step()
            self.assertEqual((result.get("lane"), result["done"]), ("A", 1), result)
            self.assertTrue(case.coverage()["complete"])
            self.assertEqual(case.step()["done"], 0)
            self.assertEqual(state._shown(case.db, 1)[1]["quality_audit_key"], key)
            self.assertEqual(case.accounting(), before)
            self.assertIsNone(readiness.context_view_input(case.db, 1, cfg=changed))


if __name__ == "__main__":
    unittest.main()
