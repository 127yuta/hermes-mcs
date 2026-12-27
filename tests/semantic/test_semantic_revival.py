"""Bound automatic retries while allowing healthy siblings past unreadable or held failures."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
import semantic_drain as drain
import semantic_intake_hold as intake
import semantic_intake_unstored as unstored
import semantic_runtime as runtime


class SemanticRevival(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.ledger = Ledger(str(Path(home.name) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.now = drain.REVIVE_COOLDOWN_S + 100
        self.version = {VERSION_KEY: CURRENT_VERSION}
        self.raw = json.dumps(self.version)
        drain._sched_write(self.ledger, {"inference_reprocess": {**self.version, "phase": "waiting"}})

    def fail_job(self, mid, raw=None, attempts=6):
        self.db.execute(
            "INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state,attempts,updated_at,reason_code) "
            "VALUES('semantic',1,?,?,'failed',?,100,'fact_extract_model')",
            (mid, self.raw if raw is None else raw, attempts))

    def rows(self):
        return {row["message_id"]: dict(row) for row in self.db.execute(
            "SELECT * FROM fetch_jobs WHERE kind='semantic'")}

    def test_unreadable_prefix_at_one_timestamp_never_starves_later_failures(self):
        unreadable = self.raw[:-1] + ',"unused":' + '9' * 5000 + '}'
        with self.db:
            for mid in range(1, 9):
                self.fail_job(mid, unreadable)
            for mid in (9, 10, 11):
                self.fail_job(mid)
        before = self.rows()
        with patch.object(drain, "REVIVE_MAX", 2):
            self.assertEqual(drain.revive_failed(self.ledger, self.now), {"revived": 2, "skipped_cap": 0})
            after = self.rows()
            for mid in (*range(1, 9), 11):
                self.assertEqual(after[mid], before[mid])
            for mid in (9, 10):
                self.assertEqual(after[mid]["state"], "pending")
                self.assertEqual(json.loads(after[mid]["payload"])["manual_attempt_limit"], 7)
            self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
            self.assertEqual(drain._sched_state(self.ledger)["job_state_epoch"], 3)

    def test_unknown_input_and_damaged_counters_keep_their_reason_and_bytes(self):
        with self.db:
            self.fail_job(1, self.raw[:-1] + r',"unused":"\ud800"}')
            self.fail_job(2, self.raw[:-1] + ',"auto_retry":0,"auto_retry":1}')
            self.fail_job(3, json.dumps({**self.version, "targets": []}))
            self.fail_job(4, json.dumps({**self.version, "execution_contract": 1}))
            self.fail_job(5, json.dumps({**self.version, "auto_retry": False}))
            self.fail_job(6, attempts="unknown")
            self.fail_job(7, attempts=runtime.MAX_SQL_INTEGER)
            # Readable, but adding the retry identity would push it beyond the drain's limit.
            empty = json.dumps({**self.version, "extra": ""}, separators=(",", ":"))
            self.fail_job(8, empty[:-2] + "x" * (drain._REPROCESS_JOB_MAX_BYTES - len(empty)) + '"}')
            self.fail_job(9)
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        after = self.rows()
        self.assertEqual(after.pop(9)["state"], "pending")
        before.pop(9)
        self.assertEqual(after, before)

    def test_holds_and_a_concurrent_retirement_do_not_consume_revival_slots(self):
        with self.db:
            for mid in range(1, 5):
                self.fail_job(mid)
        self.ledger.artifact_add(intake.HOLD_KIND, "{}", project_id=1, model="1", meta={})
        self.ledger.job_add(unstored.UNSTORED_ROOT_KIND, 1, 2)
        before = self.rows()
        write = runtime.revive_failed_tx

        def retire_first(ledger, row, payload, now):
            if row["message_id"] == 3:
                ledger.db.execute("UPDATE fetch_jobs SET reason_code='semantic_retired' WHERE job_id=?",
                                  (row["job_id"],))
            return write(ledger, row, payload, now)

        with patch.object(runtime, "revive_failed_tx", side_effect=retire_first), patch.object(drain, "REVIVE_MAX", 1):
            self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        after = self.rows()
        self.assertEqual(after[1], before[1])
        self.assertEqual(after[2], before[2])
        self.assertEqual(after[3], {**before[3], "reason_code": "semantic_retired"})
        self.assertEqual(after[4]["state"], "pending")
        self.assertEqual(drain._sched_state(self.ledger)["job_state_epoch"], 1)

    def test_qc_revival_keeps_age_and_attempt_limits_with_unreadable_siblings(self):
        with self.db:
            for mid, extra in enumerate(({}, {"auto_retry": drain.REVIVE_PER_INPUT}, {"auto_retry": True}, {}), 1):
                posted = self.now - drain.semantic_qc.QC_REALTIME_MAX_AGE_S - 1 if mid == 1 else self.now
                self.db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts) VALUES(?,1,?)",
                                (mid, posted))
                self.fail_job(mid, json.dumps({**self.version, **extra}))
            self.db.execute("UPDATE fetch_jobs SET kind='extract_qc' WHERE kind='semantic'")
        out = {"revived": 0, "skipped_cap": 0}
        with patch.object(drain, "REVIVE_MAX", 1):
            drain._revive_kind(self.ledger, drain.QC_JOB_KIND, self.now, None, out)
        self.assertEqual(out, {"revived": 1, "skipped_cap": 1})
        self.assertEqual(dict(self.db.execute("SELECT message_id,state FROM fetch_jobs WHERE kind='extract_qc'")),
                         {1: "failed", 2: "failed", 3: "failed", 4: "pending"})

    def test_only_verifiable_execution_changes_can_renew_an_exhausted_budget(self):
        with self.db:
            for mid, extra in enumerate(({"auto_retry_execution": False}, {"auto_retry_execution": "current"},
                                         {"auto_retry_execution": "old"}, {}), 1):
                self.fail_job(mid, json.dumps({**self.version, "auto_retry": drain.REVIVE_PER_INPUT, **extra}))
        out = {"revived": 0, "skipped_cap": 0}
        drain._revive_kind(self.ledger, drain.JOB_KIND, self.now, "current", out)
        self.assertEqual(out, {"revived": 2, "skipped_cap": 1})
        self.assertEqual({mid: row["state"] for mid, row in self.rows().items()},
                         {1: "failed", 2: "failed", 3: "pending", 4: "pending"})

    def test_progress_and_revival_roll_back_together(self):
        with self.db:
            self.fail_job(1)
        before = self.rows()
        with patch("ledger.bump_semantic_job_state_epoch_tx", side_effect=RuntimeError("synthetic")):
            with self.assertRaisesRegex(RuntimeError, "synthetic"):
                drain.revive_failed(self.ledger, self.now)
        self.assertEqual(self.rows(), before)
        self.assertNotIn("job_state_epoch", drain._sched_state(self.ledger))
