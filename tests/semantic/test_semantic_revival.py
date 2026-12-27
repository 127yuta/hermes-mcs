"""Bound automatic retries while allowing healthy siblings past unreadable or held failures."""
from contextlib import closing
from functools import partial
import json
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from mcs_util import payload_hash
import semantic_drain as drain
import semantic_intake_hold as intake
import semantic_intake_unstored as unstored
import semantic_notice
import semantic_runtime as runtime


class SemanticRevival(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.path = str(Path(home.name) / "synthetic.db")
        self.ledger = Ledger(self.path)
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
        attempted = []

        def retire_first(ledger, row, payload, now):
            attempted.append(row["message_id"])
            if row["message_id"] == 3:
                ledger.db.execute("UPDATE fetch_jobs SET reason_code='semantic_retired' WHERE job_id=?",
                                  (row["job_id"],))
            return write(ledger, row, payload, now)

        with patch.object(runtime, "revive_failed_tx", side_effect=retire_first), patch.object(drain, "REVIVE_MAX", 1):
            self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        after = self.rows()
        self.assertEqual(attempted, [3, 4])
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

    def test_qc_rechecks_message_age_at_the_write_boundary(self):
        cutoff = self.now - drain.semantic_qc.QC_REALTIME_MAX_AGE_S
        times = {1: cutoff - 1, 2: None, 3: cutoff}
        with self.db:
            for mid in times:
                self.db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts) VALUES(?,1,?)",
                                (mid, self.now))
                self.fail_job(mid)
            self.db.execute("UPDATE fetch_jobs SET kind='extract_qc' WHERE kind='semantic'")
        query = "SELECT * FROM fetch_jobs WHERE kind='extract_qc' ORDER BY message_id"
        before = [dict(row) for row in self.db.execute(query)]
        write = runtime.revive_failed_tx
        with closing(sqlite3.connect(self.path)) as other:
            def change_date(ledger, row, payload, now):
                mid = row["message_id"]
                with other:
                    other.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=?", (times[mid], mid))
                return write(ledger, row, payload, now)

            out = {"revived": 0, "skipped_cap": 0}
            with patch.object(runtime, "revive_failed_tx", side_effect=change_date):
                drain._revive_kind(self.ledger, drain.QC_JOB_KIND, self.now, None, out)
        self.assertEqual(out, {"revived": 1, "skipped_cap": 0})
        after = [dict(row) for row in self.db.execute(query)]
        self.assertEqual(after[:2], before[:2])
        self.assertEqual(after[2]["state"], "pending")
        self.assertEqual(drain._sched_state(self.ledger)["job_state_epoch"], 1)

    def test_only_verifiable_execution_changes_can_renew_an_exhausted_budget(self):
        with self.db:
            markers = (False, "a" * 64, "b" * 64, None, "broken", "", "X" * 64)
            for mid, marker in enumerate(markers, 1):
                self.fail_job(mid, json.dumps({**self.version, "auto_retry": drain.REVIVE_PER_INPUT,
                                               "auto_retry_execution": marker}))
            self.fail_job(8, json.dumps({**self.version, "auto_retry": drain.REVIVE_PER_INPUT}))
        out = {"revived": 0, "skipped_cap": 0}
        drain._revive_kind(self.ledger, drain.JOB_KIND, self.now, "a" * 64, out)
        self.assertEqual(out, {"revived": 2, "skipped_cap": 6})
        self.assertEqual([mid for mid, row in self.rows().items() if row["state"] == "pending"], [3, 8])

    def test_counts_and_resume_are_bounded_across_reopen_and_a_new_failure(self):
        capped = json.dumps({**self.version, "auto_retry": drain.REVIVE_PER_INPUT})
        with self.db:
            for mid in range(1, 1025):
                self.fail_job(mid, capped)
            self.fail_job(1025)
        self.assertEqual(drain.revive_failed(self.ledger, self.now),
                         {"revived": 0, "skipped_cap": 1024, "scan_pending": True})
        before = drain._sched_state(self.ledger)
        self.assertNotIn("job_state_epoch", before)
        # An input becomes eligible behind the cursor and another failure becomes due
        # beyond this sweep's cutoff. Both belong to the next sweep.
        with self.db:
            self.db.execute("UPDATE fetch_jobs SET payload=? WHERE message_id=1", (self.raw,))
            self.fail_job(1026)
            self.db.execute("UPDATE fetch_jobs SET updated_at=101 WHERE message_id=1026")
        with closing(Ledger(self.path)) as reopened:
            self.assertEqual(drain.revive_failed(reopened, self.now + 1), {"revived": 1, "skipped_cap": 0})
            self.assertNotIn("revival_cursor_semantic", drain._sched_state(reopened))
        self.assertEqual([mid for mid, row in self.rows().items() if row["state"] == "pending"], [1025])
        self.assertEqual(drain.revive_failed(self.ledger, self.now + 1)["revived"], 1)
        self.assertEqual(drain.revive_failed(self.ledger, self.now + 1)["revived"], 1)
        self.assertEqual(drain._sched_state(self.ledger)["job_state_epoch"], 3)

    def test_float_job_id_is_replaced_even_when_numerically_equal(self):
        capped = json.dumps({**self.version, "auto_retry": drain.REVIVE_PER_INPUT})
        with self.db:
            for mid in range(1, 1025):
                self.fail_job(mid, capped)
            self.fail_job(1025)
        last = self.rows()[1024]["job_id"]
        key = "revival_cursor_semantic"
        drain._sched_write(self.ledger, {key: [100, float(last), 100]})
        self.assertEqual(drain.revive_failed(self.ledger, self.now),
                         {"revived": 0, "skipped_cap": 1024, "scan_pending": True})
        saved = drain._sched_state(self.ledger)[key]
        self.assertIs(type(saved[1]), int)
        self.assertEqual(saved[1], last)
        self.assertEqual(drain.revive_failed(self.ledger, self.now), {"revived": 1, "skipped_cap": 0})
        self.assertEqual(self.rows()[1025]["state"], "pending")

    def test_cursor_save_does_not_clobber_a_concurrent_type_change(self):
        key = "revival_cursor_semantic"
        for current in (1.0, True):
            with self.subTest(current=current):
                drain._sched_write(self.ledger, {key: [100, current, 100]})
                drain._save_revival_cursor(self.ledger, key, [100, 1, 100], [100, 2, 100])
                self.assertIs(type(drain._sched_state(self.ledger)[key][1]), type(current))

    def test_byte_limit_resumes_after_large_unreadable_rows(self):
        empty = json.dumps({**self.version, "auto_retry": False, "extra": ""})
        full = empty[:-2] + "x" * (1024 - len(empty)) + '"}'
        with self.db:
            for mid in range(1, 9):
                self.fail_job(mid, full)
            self.fail_job(9)
        with patch.object(drain, "_REPROCESS_JOB_MAX_BYTES", 1024):
            self.assertEqual(drain.revive_failed(self.ledger, self.now),
                             {"revived": 0, "skipped_cap": 0, "scan_pending": True})
            self.assertEqual(drain.revive_failed(self.ledger, self.now), {"revived": 1, "skipped_cap": 0})
        self.assertEqual(self.rows()[9]["state"], "pending")

    def test_validation_releases_reader_before_concurrent_writer_and_checkpoint(self):
        with self.db:
            self.fail_job(1)
        prepare = drain._revival_payload

        def concurrent(*args):
            with closing(sqlite3.connect(self.path, timeout=0.1)) as other:
                with other:
                    other.execute("UPDATE fetch_jobs SET reason_code='semantic_retired' WHERE kind='semantic'")
                self.assertEqual(other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
            return prepare(*args)

        with patch.object(drain, "_revival_payload", side_effect=concurrent):
            self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 0)
        self.assertEqual(self.rows()[1]["reason_code"], "semantic_retired")

    def test_tied_failure_keys_do_not_resort_or_rescan_the_prefix(self):
        with self.db:
            for mid in range(1, 10001):
                self.fail_job(mid)

        def measure(cursor):
            steps = []
            self.db.set_progress_handler(lambda: steps.append(True) or 0, 100)
            try:
                keys, _, _ = drain._revival_keys(self.db, drain.JOB_KIND, 100, cursor, 20)
            finally:
                self.db.set_progress_handler(None, 0)
            self.assertEqual(len(keys), 20)
            return keys[0][1], len(steps)

        first, initial = measure(None)
        later, continued = measure([100, first + 9900, 100])
        self.assertEqual(later, first + 9901)
        # A full traversal of the 10,000 tied keys takes far more than 10,000 VM steps.
        self.assertLess(max(initial, continued), 100)

    def test_negative_timestamps_do_not_poison_resumption_or_exclude_zero(self):
        drain._sched_write(self.ledger, {"revival_cursor_semantic": [-0.5, 1024, 100]})
        with self.db:
            for mid in range(1, 1025):
                self.fail_job(mid)
            self.db.execute("UPDATE fetch_jobs SET updated_at=-0.5 WHERE kind='semantic'")
            self.fail_job(1025)
            self.db.execute("UPDATE fetch_jobs SET updated_at=0 WHERE message_id=1025")
            self.fail_job(1026)
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 2)
        after = self.rows()
        for mid in range(1, 1025):
            self.assertEqual(after[mid], before[mid])
        self.assertEqual([after[mid]["state"] for mid in (1025, 1026)], ["pending", "pending"])
        self.assertNotIn("revival_cursor_semantic", drain._sched_state(self.ledger))

    def test_other_kinds_advance_a_bounded_window_and_do_not_consume_target_ties(self):
        with self.db:
            self.db.executemany(
                "INSERT INTO fetch_jobs(kind,project_id,message_id,state,updated_at) "
                "VALUES('attachment',1,?,'failed',?)", ((mid, mid) for mid in range(1, 11)))
            for mid in (11, 12):
                self.fail_job(mid)
            self.db.execute("UPDATE fetch_jobs SET updated_at=9 WHERE kind='semantic'")
            self.fail_job(13)
        with patch.object(drain, "_revival_keys", partial(drain._revival_keys, index_window=4)):
            self.assertEqual(drain.revive_failed(self.ledger, self.now),
                             {"revived": 0, "skipped_cap": 0, "scan_pending": True})
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(drain._sched_state(self.ledger)["revival_cursor_semantic"],
                             [5, runtime.MAX_SQL_INTEGER, 100])
            with closing(Ledger(self.path)) as reopened:
                self.assertEqual(drain.revive_failed(reopened, self.now),
                                 {"revived": 2, "skipped_cap": 0, "scan_pending": True})
            self.assertEqual(self.rows()[13]["state"], "failed")
            self.assertEqual(drain.revive_failed(self.ledger, self.now), {"revived": 1, "skipped_cap": 0})
            self.assertNotIn("revival_cursor_semantic", drain._sched_state(self.ledger))
        self.assertEqual(self.db.execute(
            "SELECT COUNT(*) FROM fetch_jobs WHERE kind='attachment' AND state='failed'").fetchone()[0], 10)

    def test_index_comparisons_do_not_grow_with_an_unrelated_tail(self):
        with self.db:
            self.db.executemany(
                "INSERT INTO fetch_jobs(kind,project_id,message_id,state,updated_at) "
                "VALUES('attachment',1,?,'failed',?)", ((mid, mid) for mid in range(1, 10001)))
        steps = []
        self.db.set_progress_handler(lambda: steps.append(True) or 0, 100)
        try:
            keys, _, position = drain._revival_keys(self.db, drain.JOB_KIND, 10000, None, 1025, index_window=128)
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertFalse(keys)
        self.assertEqual(position[0], 129)
        self.assertLess(len(steps), 100)

    def test_bad_scheduler_never_consumes_an_attempt_or_overwrites_state(self):
        with self.db:
            self.fail_job(1)
        before = self.rows()
        for raw in (bytes([255]), b'{', b'{"input_holds":false}'):
            with self.subTest(raw=raw):
                with self.db:
                    self.db.execute("UPDATE fetch_jobs SET payload=CAST(? AS TEXT) WHERE kind='semantic_sched'", (raw,))
                self.assertEqual(drain.revive_failed(self.ledger, self.now),
                                 {"revived": 0, "skipped_cap": 0, "skipped_scheduler_invalid": True})
                self.assertEqual(self.rows(), before)
                self.assertEqual(self.db.execute(
                    "SELECT CAST(payload AS BLOB) FROM fetch_jobs WHERE kind='semantic_sched'").fetchone()[0], raw)

    def test_huge_hold_timestamp_is_scheduler_damage(self):
        hold = {"p": "a" * 64, "d": "b" * 64, "t": 10**400, "n": 0}
        state = {"input_holds": {"1": hold}}
        drain._sched_write(self.ledger, state)
        with self.db:
            self.fail_job(1)
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now),
                         {"revived": 0, "skipped_cap": 0, "skipped_scheduler_invalid": True})
        self.assertEqual(self.rows(), before)
        self.assertEqual(drain._sched_state(self.ledger), state)

    def test_nul_epoch_alias_cannot_receive_a_revival_bookmark(self):
        with self.db:
            self.fail_job(1)
        before = self.rows()
        for suffix, epoch in (("", 8), ("another", 8), ("another", None)):
            with self.subTest(suffix=suffix, epoch=epoch):
                state = {"inference_reprocess": {**self.version, "phase": "waiting"},
                         "job_state_epoch\0" + suffix: 77}
                if epoch is not None:
                    state["job_state_epoch"] = epoch
                raw = json.dumps(state)  # Put the alias before the canonical key.
                with self.db:
                    self.db.execute("UPDATE fetch_jobs SET payload=? WHERE kind='semantic_sched'", (raw,))
                self.assertEqual(drain.revive_failed(self.ledger, self.now),
                                 {"revived": 0, "skipped_cap": 0, "skipped_scheduler_invalid": True})
                self.assertEqual(self.rows(), before)
                self.assertEqual(self.db.execute(
                    "SELECT payload FROM fetch_jobs WHERE kind='semantic_sched'").fetchone()[0], raw)

    def test_missing_epoch_update_rolls_back_the_revival(self):
        with self.db:
            self.fail_job(1)
        before = self.rows()
        with patch("ledger.bump_semantic_job_state_epoch_tx", return_value=None):
            self.assertEqual(drain.revive_failed(self.ledger, self.now),
                             {"revived": 0, "skipped_cap": 0, "skipped_scheduler_invalid": True})
        self.assertEqual(self.rows(), before)
        self.assertNotIn("job_state_epoch", drain._sched_state(self.ledger))

    def test_new_epoch_cannot_commit_an_unreadable_scheduler(self):
        self.check_epoch_growth(None, accepted=0)

    def test_epoch_increment_commits_only_while_scheduler_still_fits(self):
        # 8 -> 9 fits exactly. Growing 9 -> 10 does not.
        self.check_epoch_growth(8, accepted=1)

    def check_epoch_growth(self, epoch, accepted):
        state = {"inference_reprocess": {**self.version, "phase": "waiting"}, "pad": ""}
        if epoch is not None:
            state["job_state_epoch"] = epoch
        state["pad"] = "x" * (drain._REPROCESS_JOB_MAX_BYTES - len(json.dumps(state, separators=(",", ":"))))
        with self.db:
            self.fail_job(1)
            self.fail_job(2)
            self.db.execute("UPDATE fetch_jobs SET payload=? WHERE kind='semantic_sched'",
                            (json.dumps(state, separators=(",", ":")),))
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now),
                         {"revived": accepted, "skipped_cap": 0, "skipped_scheduler_invalid": True})
        after = self.rows()
        self.assertEqual(after[2], before[2])
        if accepted:
            self.assertEqual(after[1]["state"], "pending")
            state["job_state_epoch"] = 9
        else:
            self.assertEqual(after, before)
        self.assertEqual(self.db.execute(
            "SELECT payload FROM fetch_jobs WHERE kind='semantic_sched'").fetchone()[0],
            json.dumps(state, separators=(",", ":")))
        self.assertEqual(drain._sched_state(self.ledger), state)

    def test_changed_scheduler_rolls_back_only_the_uncommitted_revival(self):
        with self.db:
            self.fail_job(1)
            self.fail_job(2)
        before = self.rows()
        prepare = drain._revival_payload

        def concurrent(db, row, *args):
            if row["message_id"] == 2:
                with closing(sqlite3.connect(self.path, timeout=0.1)) as other, other:
                    other.execute("UPDATE fetch_jobs SET payload=CAST(x'ff' AS TEXT) WHERE kind='semantic_sched'")
            return prepare(db, row, *args)

        with patch.object(drain, "_revival_payload", side_effect=concurrent):
            self.assertEqual(drain.revive_failed(self.ledger, self.now),
                             {"revived": 1, "skipped_cap": 0, "skipped_scheduler_invalid": True})
        self.assertEqual(self.rows()[1]["state"], "pending")
        self.assertEqual(self.rows()[2], before[2])
        self.assertEqual(self.db.execute(
            "SELECT hex(payload) FROM fetch_jobs WHERE kind='semantic_sched'").fetchone()[0], "FF")

    def test_bad_scheduler_at_cursor_save_is_reported_without_false_resumption(self):
        with self.db:
            self.db.executemany(
                "INSERT INTO fetch_jobs(kind,project_id,message_id,state,updated_at) "
                "VALUES('attachment',1,?,'failed',?)", ((mid, mid) for mid in range(1, 6)))
        save = drain._save_revival_cursor

        def concurrent(*args):
            with self.db:
                self.db.execute("UPDATE fetch_jobs SET payload=CAST(x'ff' AS TEXT) WHERE kind='semantic_sched'")
            return save(*args)

        with patch.object(drain, "_revival_keys", partial(drain._revival_keys, index_window=2)), patch.object(
                drain, "_save_revival_cursor", side_effect=concurrent):
            self.assertEqual(drain.revive_failed(self.ledger, self.now),
                             {"revived": 0, "skipped_cap": 0, "skipped_scheduler_invalid": True})
        self.assertEqual(self.db.execute(
            "SELECT hex(payload) FROM fetch_jobs WHERE kind='semantic_sched'").fetchone()[0], "FF")

    def test_only_scheduler_damage_is_skipped(self):
        with self.db:
            self.fail_job(1)
        before = self.rows()
        for error in (sqlite3.OperationalError("synthetic_io"), ValueError("synthetic_other")):
            with patch("ledger.bump_semantic_job_state_epoch_tx", side_effect=error):
                with self.assertRaisesRegex(type(error), str(error)):
                    drain.revive_failed(self.ledger, self.now)
            self.assertEqual(self.rows(), before)

    def test_progress_and_revival_roll_back_together(self):
        with self.db:
            self.fail_job(1)
        before = self.rows()
        with patch("ledger.bump_semantic_job_state_epoch_tx", side_effect=RuntimeError("synthetic")):
            with self.assertRaisesRegex(RuntimeError, "synthetic"):
                drain.revive_failed(self.ledger, self.now)
        self.assertEqual(self.rows(), before)
        self.assertNotIn("job_state_epoch", drain._sched_state(self.ledger))

    def test_revival_rechecks_thread_membership_on_write_but_allows_an_edit(self):
        from mcs_contract import Message

        def message(mid, parent=None, body="synthetic"):
            return Message(mid, 1, parent, 1, "s", "user", "", "", "2026-10-10T00:00:00+09:00",
                           body, "full", False, 0)

        self.ledger.save_messages([message(1), message(2, 1), message(3), message(4, 3)], project_id=1)
        with self.db:
            for root in (1, 3, 5):
                self.fail_job(root, json.dumps({**self.version, "targets": [root + 1]}))
        before = self.rows()
        write = runtime.revive_failed_tx
        with closing(Ledger(self.path)) as other:
            def change_reply(ledger, row, prepared, now):
                if row["message_id"] == 1:
                    other.save_messages([message(2, 3), message(4, 3, "edited")], project_id=1)
                return write(ledger, row, prepared, now)

            with patch.object(runtime, "revive_failed_tx", side_effect=change_reply):
                self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 2)
        after = self.rows()
        self.assertEqual(after[1], before[1])
        self.assertEqual(after[3]["state"], "pending")
        self.assertEqual(after[5]["state"], "pending")  # Missing targets are valid legacy input.

    def test_invalid_epoch_marker_preserves_the_failure_and_the_bookmark(self):
        with self.db:
            self.fail_job(1)
        before = self.rows()
        state = drain._sched_state(self.ledger)
        for marker in (True, 1, "invalid"):
            state.update(job_state_epoch=8, job_state_epoch_invalid=marker)
            drain._sched_write(self.ledger, state)
            self.assertEqual(drain.revive_failed(self.ledger, self.now),
                             {"revived": 0, "skipped_cap": 0, "skipped_scheduler_invalid": True})
            self.assertEqual(self.rows(), before)
            self.assertEqual(drain._sched_state(self.ledger), state)
        state["job_state_epoch_invalid"] = False
        drain._sched_write(self.ledger, state)
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        self.assertEqual(drain._sched_state(self.ledger)["job_state_epoch"], 9)

    def legacy(self, root, **overrides):
        return {"eligible": True, "source_generation": self.ledger._semantic_source_generation(1, root),
                **overrides}

    def test_only_genuine_legacy_arrivals_pass_the_version_gate(self):
        alias = {VERSION_KEY + "\0suffix": CURRENT_VERSION}
        legacy = {VERSION_KEY: drain.LEGACY_VERSION}
        blocked = [alias, {**alias, **legacy}, {**alias, **legacy, "eligible": 2},
                   {**alias, **legacy, "eligible": True, "notification_free": True},
                   {"eligible\0suffix": True},
                   {"eligible": True, "notification_free\0suffix": False, "notification_free": True}]
        allowed = [{"eligible": True}, {**legacy, "eligible": True}, {**self.version, "note\0suffix": True}]
        ids = list(range(1, len(blocked) + len(allowed) + 1))
        self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": ids})
        with self.db:
            for mid, data in enumerate(blocked + allowed, start=1):
                self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(?,1)", (mid,))
                data["source_generation"] = self.ledger._semantic_source_generation(1, mid)
                self.fail_job(mid, json.dumps(data))
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], len(allowed))
        for mid, row in self.rows().items():
            if mid <= len(blocked):
                self.assertEqual(row, before[mid])
            else:
                self.assertEqual(row["state"], "pending")

    def test_qc_requires_current_input_and_finite_post_time(self):
        cutoff = self.now - drain.semantic_qc.QC_REALTIME_MAX_AGE_S
        times = [self.now, self.now, float("inf"), float("-inf"), "bad", b"bad", None, cutoff - 1,
                 cutoff, self.now + 1, sys.float_info.max]
        with self.db:
            for mid, posted in enumerate(times, 1):
                self.db.execute("INSERT INTO messages(message_id,project_id,posted_at_ts) VALUES(?,1,?)",
                                (mid, posted))
                payload = {1: {}, 2: {VERSION_KEY: drain.LEGACY_VERSION}}.get(mid, self.version)
                self.fail_job(mid, json.dumps({**payload, "eligible": True}))
            self.db.execute("UPDATE fetch_jobs SET kind='extract_qc' WHERE kind='semantic'")
        query = "SELECT * FROM fetch_jobs WHERE kind='extract_qc' ORDER BY message_id"
        before = [dict(row) for row in self.db.execute(query)]
        counts = {"revived": 0, "skipped_cap": 0}
        drain._revive_kind(self.ledger, drain.QC_JOB_KIND, self.now, None, counts)
        after = [dict(row) for row in self.db.execute(query)]
        self.assertEqual(counts["revived"], 3)
        self.assertEqual(before[:-3], after[:-3])
        self.assertEqual([row["state"] for row in after[-3:]], ["pending"] * 3)

    def test_legacy_revival_requires_real_members_and_an_unconsumed_arrival(self):
        def arrival(*ids):
            return self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": ids})

        suppressed = arrival(2)
        event = arrival(3, 4)
        sent = [self.ledger.outbox_add("semantic_notice", 1, {"src_event_id": event, "target_message_id": mid})
                for mid in (3, 4)]
        correction = arrival(4)
        arrival(5, 6, 17, 18, 19, 20, 21)
        with self.db:
            self.db.execute("UPDATE notify_outbox SET state='suppressed' WHERE event_id=?", (suppressed,))
            self.db.executemany("UPDATE notify_outbox SET attempts=1 WHERE event_id=?", [(i,) for i in sent])
            for mid in (1, 2, 3, 4, 6, 7, 8, 9, 10, 17, 18, 20, 21):
                parent = {6: 10, 17: 7, 18: 8, 20: 10, 21: 11}.get(mid)
                self.db.execute("INSERT INTO messages(message_id,project_id,parent_id) VALUES(?,1,?)", (mid, parent))
            for root in range(1, 12):
                targets = {7: [17], 8: [18, 28], 9: [9, 19], 10: [10, 20], 11: [21]}.get(root, [root])
                self.fail_job(root, json.dumps(self.legacy(root, targets=targets)))
        before = self.rows()
        outbox = list(self.db.execute("SELECT * FROM notify_outbox ORDER BY event_id"))
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 3)
        after = self.rows()
        for mid in (1, 2, 3, 5, 6, 8, 9, 11):
            self.assertEqual(after[mid], before[mid])
        for mid in (4, 7, 10):
            self.assertEqual(after[mid]["state"], "pending")
            self.assertEqual(after[mid]["attempts"], 6)
            payload = json.loads(after[mid]["payload"])
            self.assertEqual(payload["targets"], json.loads(before[mid]["payload"])["targets"])
            self.assertEqual((payload["auto_retry"], runtime.attempt_limit(payload)), (1, 7))
            self.assertEqual(drain._adopt_pending_arrival(self.ledger, after[mid]), after[mid])
            self.assertEqual(payload[VERSION_KEY], CURRENT_VERSION)
            if mid == 4:
                self.assertEqual(payload["origin"]["event_id"], correction)
        self.assertEqual(list(self.db.execute("SELECT * FROM notify_outbox ORDER BY event_id")), outbox)

    def test_legacy_revival_uses_the_recorded_arrival_and_all_capture_sources(self):
        sources = ("unread", "history", "discovery", "reply_job", "self", "probe")
        origins = {}
        for root, source in enumerate(sources, 1):
            event = self.ledger.outbox_add("new_messages", 1, {"message_ids": [root], "source": source})
            origins[root] = {"source": source, "event_id": event}
        reply = self.ledger.outbox_add("new_messages", 1, {"message_ids": [11], "source": "reply_job"})
        self.ledger.outbox_add("new_messages", 1, {"message_ids": [88], "source": "probe"})
        with self.db:
            for root in origins:
                self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(?,1)", (root,))
            self.db.execute("INSERT INTO messages(message_id,project_id,parent_id) VALUES(11,1,1)")
            for root, origin in origins.items():
                data = self.legacy(root, targets=[1, 11] if root == 1 else [root])
                if root != 6:  # An older job lacks the source label. Recover it from the live event.
                    data["origin"] = origin
                self.fail_job(root, json.dumps(data))
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], len(origins))
        for root, row in self.rows().items():
            self.assertEqual(json.loads(row["payload"])["origin"], origins[root])
        self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [11]), reply)
        self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1]), origins[1]["event_id"])

    def test_history_stays_in_analysis_but_only_a_live_target_can_prove_an_arrival(self):
        reply = self.ledger.outbox_add("new_messages", 1, {"message_ids": [2], "source": "unread"})
        history = self.ledger.outbox_add("new_messages", 1, {"message_ids": [3], "source": "unread"})
        with self.db:
            self.db.executemany("INSERT INTO messages(message_id,project_id,parent_id) VALUES(?,1,?)",
                                [(1, None), (2, 1), (3, None)])
            self.db.executemany("INSERT INTO message_metadata(message_id,source,content,checked_at) "
                                "VALUES(?,'capture',?,0)",
                                [(mid, json.dumps({"_initial_import": {"role": "history"}})) for mid in (1, 3)])
            for root, targets, event in [(1, [1, 2], reply), (3, [3], history)]:
                origin = {"source": "unread", "event_id": event}
                self.fail_job(root, json.dumps(self.legacy(root, targets=targets, origin=origin,
                                                         intake_notification_targets={})))
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        after = self.rows()
        self.assertEqual(after[3], before[3])
        payload = json.loads(after[1]["payload"])
        self.assertEqual(payload["targets"], [1, 2])
        self.assertEqual(payload["origin"]["event_id"], reply)
        self.assertFalse(intake.notification_allowed(self.ledger, payload, 1, 2))

    def test_unreadable_origin_after_suppression_cannot_authorize_a_notice(self):
        older = self.ledger.outbox_add("new_messages", 1, {"message_ids": [1], "source": "unread"})
        bad = self.ledger.outbox_add("new_messages", 1, {"message_ids": [8], "source": "unread"})
        active = self.ledger.outbox_add("new_messages", 1, {"message_ids": [1], "source": "reply_job"})
        with self.db:
            self.db.execute("UPDATE notify_outbox SET payload=CAST(x'ff' AS TEXT) WHERE event_id=?", (bad,))
            self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(1,1)")
            self.fail_job(1, json.dumps(self.legacy(1, origin={"source": "reply_job", "event_id": active})))
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1]), active)
        with self.db:
            self.db.execute("UPDATE notify_outbox SET state='suppressed' WHERE event_id=?", (active,))
        self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))
        with self.db:
            self.db.execute("DELETE FROM notify_outbox WHERE event_id=?", (bad,))
        self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1]), older)
        notice = self.ledger.outbox_add("semantic_notice", 1, {"src_event_id": older, "target_message_id": 1})
        with self.db:
            self.db.execute("UPDATE notify_outbox SET attempts='bad' WHERE event_id=?", (notice,))
        self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))
        for error in (sqlite3.OperationalError("synthetic"), sqlite3.OperationalError(
                "Could not decode to UTF-8 column synthetic")):
            if "decode" in str(error):
                error.sqlite_errorcode = sqlite3.SQLITE_IOERR
            with patch.object(semantic_notice, "_unconsumed_arrival", side_effect=error):
                with self.assertRaises(sqlite3.OperationalError) as raised:
                    semantic_notice.origin_event_id(self.db, 1, [1])
            self.assertIs(raised.exception, error)

    def test_ignore_damaged_delivery_fields_only_for_provably_unrelated_targets(self):
        origin = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        faults = [("attempts", "'bad'"), ("attempts", "CAST(x'ff' AS TEXT)"), ("state", "NULL"),
                  ("state", "CAST(x'ff' AS TEXT)"), ("progress", "CAST(x'ff' AS TEXT)"),
                  ("progress", "CAST(x'fffe7b007d00' AS TEXT)")]
        for target in (1, 2):
            records = [
                ("new_messages", {"source": "reply_job", "message_ids": [target]}),
                ("semantic_notice", {"src_event_id": origin, "target_message_id": target}),
                ("semantic_notice", {"src_event_id": origin, "degraded": True, "target_message_ids": [target]}),
            ]
            for kind, payload in records:
                event = self.ledger.outbox_add(kind, 1, payload)
                for column, value in faults:
                    with self.subTest(kind=kind, target=target, column=column, value=value):
                        with self.db:
                            self.db.execute("UPDATE notify_outbox SET attempts=0,progress=NULL,state='pending' "
                                            "WHERE event_id=?", (event,))
                            self.db.execute(f"UPDATE notify_outbox SET {column}={value} WHERE event_id=?", (event,))
                        for strict in (False, True):
                            self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict),
                                             origin if target == 2 else None)
                with self.db:
                    self.db.execute("DELETE FROM notify_outbox WHERE event_id=?", (event,))

    def test_ambiguous_delivery_identity_cannot_expose_an_older_arrival(self):
        self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        records = [
            ("new_messages", '{"message_ids":[1],"message_ids":[2]}'),
            ("new_messages", '{"message_ids":[2,false]}'),
            ("new_messages", '{"message_ids":[2,2]}'),
            ("semantic_notice", '{"target_message_id":1,"target_message_id":2}'),
            ("semantic_notice", '{"target_message_id":2,"target_message_ids":[1]}'),
            ("semantic_notice", '{"degraded":true,"target_message_ids":[2,0]}'),
        ]
        for kind, raw in records:
            event = self.ledger.outbox_add(kind, 1, {})
            with self.db:
                self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?", (raw, event))
            for strict in (False, True):
                self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict))
            with self.db:
                self.db.execute("DELETE FROM notify_outbox WHERE event_id=?", (event,))

    def add_bound_notice(self, event, degraded=False):
        receipt = {"root_id": 1, "src_event_id": event, "fingerprint": "a" * 64,
                   "policy_fingerprint": "b" * 64, "notice_text_hash": payload_hash("test")}
        key = {"kind": "semantic_notice", "root": 1, "fp": receipt["fingerprint"]}
        if degraded:
            receipt.update(target_message_ids=[1, 2], policy_version="synthetic")
            key.update(degraded=1)
            kind, field = "semantic_degraded_notice_receipt", "degraded_receipt_id"
        else:
            receipt.update(target_message_id=1, summary_artifact_id=1, summary_hash="c" * 64)
            key.update(mid=1, policy=receipt["policy_fingerprint"])
            kind, field = "semantic_notice_receipt", "notice_receipt_id"
        receipt["delivery_key"] = payload_hash(key)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO messages(message_id,project_id) VALUES(1,1)")
            receipt_id = self.ledger.artifact_add_tx(
                kind, json.dumps(receipt), project_id=1, message_id=1,
                meta={**self.version, "fingerprint": receipt["fingerprint"],
                      "policy_fingerprint": receipt["policy_fingerprint"]})
            return self.ledger.outbox_add_tx("semantic_notice", 1, {
                **receipt, field: receipt_id, "text": "test", "degraded": degraded})

    def test_held_source_cannot_switch_to_another_arrival_with_the_same_message(self):
        for degraded in (False, True):
            with self.subTest(degraded=degraded), self.db:
                earlier, actual = [self.ledger.outbox_add(
                    "new_messages", 1, {"source": "unread", "message_ids": [1, 2]}) for _ in range(2)]
                notice = self.add_bound_notice(actual, degraded)
                self.ledger.outbox_hold(notice, "policy_changed")
                row = self.db.execute("SELECT payload FROM notify_outbox WHERE event_id=?", (notice,)).fetchone()
                original = json.loads(row["payload"])
                field = "degraded_receipt_id" if degraded else "notice_receipt_id"
                for edit in ({"src_event_id": earlier}, {field: None}, {field: 99999}, {"text": "changed"}):
                    if "src_event_id" not in edit:
                        self.ledger.outbox_add_tx("new_messages", 1, {"source": "unread", "message_ids": [1]})
                    self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?",
                                    (json.dumps({**original, **edit}), notice))
                    for strict in (False, True):
                        self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict))
                self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?", (row["payload"], notice))

    def test_held_targets_must_match_the_receipt_before_excluding_a_notice(self):
        event = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2, 3]})
        for degraded in (False, True):
            with self.subTest(degraded=degraded), self.db:
                notice = self.add_bound_notice(event, degraded)
                self.ledger.outbox_hold(notice, "policy_changed")
                query = "SELECT payload FROM notify_outbox WHERE event_id=?"
                original = self.db.execute(query, (notice,)).fetchone()["payload"]
                changed = json.loads(original)
                if degraded:
                    changed["target_message_ids"] = [2]
                else:
                    changed["target_message_id"] = 2
                self.db.execute("UPDATE notify_outbox SET attempts='bad' WHERE event_id=?", (notice,))
                for strict in (False, True):
                    self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [3], for_revival=strict), event)
                self.db.execute("UPDATE notify_outbox SET attempts=0 WHERE event_id=?", (notice,))
                for field in (None, "degraded_receipt_id" if degraded else "notice_receipt_id"):
                    if field:
                        del changed[field]
                    self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?",
                                    (json.dumps(changed), notice))
                    for strict in (False, True):
                        self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict))
                self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?", (original, notice))

    def test_held_state_survives_missing_reason_and_zero_attempts(self):
        for degraded in (False, True):
            with self.subTest(degraded=degraded), self.db:
                event = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2, 3]})
                notice = self.add_bound_notice(event, degraded)
                self.ledger.outbox_hold(notice, "send_outcome_unknown")
                for progress in (None, "", "{}", '{"next":0,"sent":[]}', '{"hold_reason":""}', "bad"):
                    self.db.execute("UPDATE notify_outbox SET progress=?,attempts=0 WHERE event_id=?",
                                    (progress, notice))
                    for strict in (False, True):
                        origin = partial(semantic_notice.origin_event_id, self.db, 1, for_revival=strict)
                        self.assertIsNone(origin([1]))
                        self.assertEqual(origin([2]), None if degraded else event)
                        self.assertEqual(origin([3]), event)
                self.db.execute("UPDATE notify_outbox SET progress=NULL WHERE event_id=?", (notice,))
                later = self.ledger.outbox_add_tx("new_messages", 1, {"source": "unread", "message_ids": [1]})
                for strict in (False, True):
                    self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict), later)

    def test_notice_batch_checks_every_target_and_allows_released_holds(self):
        first, other = [self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2, 3]})
                        for _ in range(2)]
        clear = partial(semantic_notice.delivery_hold_clear, self.db, 1)
        for degraded in (False, True):
            with self.subTest(degraded=degraded), self.db:
                notice = self.add_bound_notice(first, degraded)
                self.ledger.outbox_hold(notice, "send_outcome_unknown")
                self.db.execute("UPDATE notify_outbox SET progress=NULL WHERE event_id=?", (notice,))
                self.assertFalse(clear(first, [3, 1]))
                self.assertEqual(clear(first, [2]), not degraded)
                self.assertTrue(clear(first, [3]))
                self.assertTrue(clear(other, [1, 2]))
                self.db.execute("UPDATE notify_outbox SET state='pending',next_try=1 WHERE event_id=?", (notice,))
                self.assertTrue(clear(first, [3, 1]))

    def test_legacy_hold_requires_independent_arrival_and_thread_before_exclusion(self):
        def arrival(*ids):
            return self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": list(ids)})

        with self.db:
            self.db.executemany("INSERT INTO messages(message_id,project_id,parent_id) VALUES(?,1,?)",
                                [(1, None), (2, 1), (3, None), (4, 1)])
        old, mixed, sibling, other = arrival(1, 2), arrival(1, 2, 3), arrival(4), arrival(3)
        for degraded in (False, True):
            with self.subTest(degraded=degraded), self.db:
                notice = self.add_bound_notice(old, degraded)
                self.ledger.outbox_hold(notice, "policy_changed")
                raw = self.db.execute("SELECT payload FROM notify_outbox WHERE event_id=?", (notice,)).fetchone()[0]
                legacy = json.loads(raw)
                del legacy["notice_text_hash"]
                if degraded:
                    del legacy["degraded_receipt_id"]
                else:
                    for key in ("notice_receipt_id", "summary_artifact_id", "summary_hash", "degraded"):
                        del legacy[key]
                    legacy.update(target_revision="c" * 64, policy_version="synthetic")

                def check(edit, target, expected):
                    self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?",
                                    (json.dumps({**legacy, **edit}), notice))
                    for strict in (False, True):
                        self.assertEqual(semantic_notice.origin_event_id(
                            self.db, 1, [target], for_revival=strict), expected)
                    self.assertEqual(semantic_notice.delivery_hold_clear(
                        self.db, 1, {1: old, 3: other, 4: sibling}[target], [target]), expected is not None)

                for edit in ({"delivery_key": "0" * 64}, {"notice_text_hash": "e" * 64},
                             {"src_event_id": mixed}, {"src_event_id": other}, {"src_event_id": notice}):
                    check(edit, 3, None)
                check({}, 1, None)
                check({}, 4, None)
                check({}, 3, other)
                self.db.execute("UPDATE messages SET parent_id=3 WHERE message_id=1")
                check({}, 3, None)
                self.db.execute("UPDATE messages SET parent_id=NULL WHERE message_id=1")
                check({}, 3, other)

    def rescue_arrival(self):
        import notify_flush
        first = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2]})
        row = self.db.execute("SELECT * FROM notify_outbox WHERE event_id=?", (first,)).fetchone()
        notify_flush.hold_event(self.ledger, row, {}, reason="pre_send_failure")
        rescue = self.db.execute("SELECT max(event_id) FROM notify_outbox WHERE kind='new_messages'").fetchone()[0]
        self.assertGreater(rescue, first)
        return first, rescue

    def test_rescue_inherits_the_hold_but_preserves_other_targets_and_real_arrivals(self):
        first, rescue = self.rescue_arrival()
        origin = partial(semantic_notice.origin_event_id, self.db, 1)
        clear = partial(semantic_notice.delivery_hold_clear, self.db, 1)
        self.assertEqual(origin([1]), rescue)
        self.assertTrue(clear(rescue, [1, 2]))
        self.ledger.outbox_hold(self.add_bound_notice(first), "send_outcome_unknown")
        for strict in (False, True):
            self.assertIsNone(origin([1], for_revival=strict))
            self.assertEqual(origin([2], for_revival=strict), rescue)
        self.assertFalse(clear(rescue, [1, 2]))
        self.assertTrue(clear(rescue, [2]))
        other = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        self.assertEqual(origin([1]), other)
        self.assertTrue(clear(other, [1]))

    def test_a_hold_on_the_rescue_blocks_the_original_when_its_transport_reopens(self):
        first, rescue = self.rescue_arrival()
        self.ledger.outbox_hold(self.add_bound_notice(rescue, degraded=True), "send_outcome_unknown")
        with self.db:
            self.db.execute("UPDATE notify_outbox SET state='pending',progress=NULL,next_try=0 WHERE event_id=?",
                            (first,))
        self.assertFalse(semantic_notice.delivery_hold_clear(self.db, 1, first, [2]))
        self.assertIsNone(semantic_notice.unconsumed_arrival(
            self.db, 1, [1], for_revival=True, recorded_origin={"event_id": first, "source": "unread"}))

    def test_changed_rescue_reference_cannot_become_an_independent_arrival(self):
        earlier = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2]})
        first, rescue = self.rescue_arrival()
        query = "SELECT payload FROM notify_outbox WHERE event_id=?"
        payload = json.loads(self.db.execute(query, (rescue,)).fetchone()[0])
        original = json.loads(self.db.execute(query, (first,)).fetchone()[0])

        def blocked():
            self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))
            self.assertFalse(semantic_notice.delivery_hold_clear(self.db, 1, rescue, [1]))

        with self.db:
            for altered in (original, {**payload, "rescue_of": earlier}, {**payload, "rescue_of": False},
                            {**payload, "rescue_of": rescue}, {**payload, "source": "probe"},
                            {**payload, "message_ids": [1]}, {**payload, "notification_free": True}):
                self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?", (json.dumps(altered), rescue))
                blocked()
            self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?", (json.dumps(payload), rescue))
            for edit in ({"rescue_of": earlier}, {"source": "probe"}, {"message_ids": [2]}, {"notification_free": True}):
                self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?",
                                (json.dumps({**original, **edit}), first))
                blocked()
            self.db.execute("UPDATE notify_outbox SET payload=? WHERE event_id=?", (json.dumps(original), first))
            self.db.execute("DELETE FROM notification_outbox_idempotency WHERE event_id=?", (rescue,))
            blocked()

    def test_pending_summary_can_continue_only_through_its_verified_rescue(self):
        first, rescue = self.rescue_arrival()
        clear = partial(semantic_notice.delivery_hold_clear, self.db, 1, first, [1])
        self.assertTrue(clear())
        self.assertTrue(clear(degraded=True))
        self.assertFalse(clear(registering=True))
        self.assertTrue(semantic_notice.delivery_hold_clear(self.db, 1, rescue, [1], registering=True))
        with self.db:
            for state in ("accepted", "in_flight"):
                self.db.execute("UPDATE notify_outbox SET state=? WHERE event_id=?", (state, rescue))
                self.assertTrue(clear())
                self.assertFalse(clear(degraded=True))
            self.db.execute("UPDATE notify_outbox SET state='suppressed' WHERE event_id=?", (rescue,))
            self.assertFalse(clear())
            self.db.execute("UPDATE notify_outbox SET state='pending' WHERE event_id=?", (rescue,))
            self.db.execute("DELETE FROM notification_outbox_idempotency WHERE event_id=?", (rescue,))
            self.assertFalse(clear())

    def test_degraded_uses_the_rescue_card_progress_for_existing_and_new_notices(self):
        first, event = self.rescue_arrival()
        with self.db:
            self.db.execute("INSERT INTO notification_cards(card_key,kind,project_id,anchor_key,created_at,updated_at) "
                            "VALUES('key','thread',1,'anchor',0,0)")
            self.db.execute("INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,"
                            "payload_hash,correlation,state,created_at,updated_at) "
                            "VALUES('d',1,'create',1,1,'hash','correlation','queued',0,0)")
            self.db.execute("INSERT INTO notification_intent_cards(event_id,card_id,coverage,delivery_id) "
                            "VALUES(?,1,'[1]','d')", (event,))
            self.db.execute("INSERT INTO notification_delivery_attempts(attempt_id,delivery_id,begin_command_id,"
                            "state,created_at) VALUES('a','d','start','granted',0)")
            self.db.execute("INSERT INTO notification_cards(card_key,kind,project_id,anchor_key,created_at,updated_at) "
                            "VALUES('other','thread',1,'other',0,0)")
            self.db.execute("INSERT INTO notification_intent_cards(event_id,card_id,coverage) VALUES(?,2,'[2]')",
                            (event,))
        clear = partial(semantic_notice.delivery_hold_clear, self.db, 1)
        for state in ("granted", "unknown", "delivered", "not_sent"):
            with self.db:
                self.db.execute("UPDATE notification_delivery_attempts SET state=?", (state,))
                self.db.execute("UPDATE notification_intent_cards SET state=? WHERE card_id=1",
                                ("delivered" if state == "delivered" else "pending",))
            for src in (first, event):
                self.assertEqual(clear(src, [1], degraded=True), state == "not_sent")
                self.assertTrue(clear(src, [2], degraded=True))
                self.assertTrue(clear(src, [1]))
            self.assertEqual(clear(event, [1], degraded=True, registering=True), state == "not_sent")

    def check_swapped_batch_receipt(self, group, *, release_all=False, future=False):
        import notify_batch
        settings = {"window_s": 120, "night_start_hour": 22, "night_end_hour": 7}
        cfg = {"notify": {"batch": {"enabled": True}}}
        if future:
            earlier = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
            notice = self.add_bound_notice(earlier)
            self.ledger.outbox_mark(notice, "accepted", accepted_ref="synthetic")
        with patch.object(notify_batch, "residency_group", return_value=group):
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                batch = notify_batch.merge_messages(self.ledger, self.db, 1, [1, 2], 1800000000, settings, cfg)
            self.ledger.outbox_mark(self.add_bound_notice(batch), "accepted", accepted_ref="synthetic")
            split = ([1, 2], []) if release_all else ([1], [2])
            with patch.object(notify_batch, "split_immediate", return_value=split):
                self.assertEqual(notify_batch.release_immediate(self.ledger, cfg, 1800000001), len(split[0]))
            immediate = semantic_notice.origin_event_id(self.db, 1, [1])
            self.assertGreater(immediate, batch)
            self.assertFalse(semantic_notice.delivery_hold_clear(self.db, 1, batch, [1]))
            self.assertTrue(semantic_notice.delivery_hold_clear(self.db, 1, immediate, [1]))
            import semantic_send_gate as gate
            previous = {"src_event_id": batch, "target_message_id": 1}
            for started, error in ((False, gate.StaleSend), (True, gate.FreezeSend)):
                with self.assertRaises(error):
                    gate.marker_source_gate(self.db, 1, previous, in_progress=started)
            if not future:
                notice = self.add_bound_notice(immediate)
                self.ledger.outbox_mark(notice, "accepted", accepted_ref="synthetic")
            with self.db:
                self.db.execute("UPDATE notify_outbox SET payload=json_set(payload,'$.src_event_id',?) "
                                "WHERE event_id=?", (batch, notice))
            self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))
            with self.db:
                self.db.execute("UPDATE notify_outbox SET payload=json_remove(payload,'$.notice_receipt_id') "
                                "WHERE event_id=?", (notice,))
            self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))

    def test_accepted_summary_cannot_switch_to_a_patient_batch(self):
        self.check_swapped_batch_receipt(None)

    def test_accepted_summary_cannot_switch_to_a_facility_batch(self):
        self.check_swapped_batch_receipt(("facility", 11))

    def test_accepted_summary_cannot_switch_to_a_fully_released_patient_batch(self):
        self.check_swapped_batch_receipt(None, release_all=True)

    def test_accepted_summary_cannot_switch_to_a_fully_released_facility_batch(self):
        self.check_swapped_batch_receipt(("facility", 11), release_all=True)

    def test_accepted_summary_cannot_switch_to_a_later_patient_batch(self):
        self.check_swapped_batch_receipt(None, release_all=True, future=True)

    def test_accepted_summary_cannot_switch_to_a_later_facility_batch(self):
        self.check_swapped_batch_receipt(("facility", 11), release_all=True, future=True)

    def test_accepted_summary_does_not_block_immediate_release_from_an_open_batch(self):
        import notify_batch
        settings = {"window_s": 120, "night_start_hour": 22, "night_end_hour": 7}
        cfg = {"notify": {"batch": {"enabled": True}}}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            batch = notify_batch.merge_messages(self.ledger, self.db, 1, [1, 2], 1800000000, settings)
        notice = self.add_bound_notice(batch)
        self.ledger.outbox_mark(notice, "accepted", accepted_ref="synthetic")
        pending = self.add_bound_notice(batch)
        with patch.object(notify_batch, "split_immediate", return_value=([1], [2])):
            self.assertEqual(notify_batch.release_immediate(self.ledger, cfg, 1800000001), 1)
        immediate = self.db.execute("SELECT max(event_id) FROM notify_outbox WHERE kind='new_messages'").fetchone()[0]
        self.assertGreater(immediate, batch)
        lookup = partial(semantic_notice.origin_event_id, self.db, 1)
        clear = partial(semantic_notice.delivery_hold_clear, self.db, 1)
        self.assertEqual(lookup([1]), immediate)
        self.assertEqual(lookup([2]), batch)
        self.assertFalse(clear(batch, [1]))
        self.assertTrue(clear(immediate, [1]))
        self.ledger.outbox_hold(pending, "send_outcome_unknown")
        self.assertIsNone(lookup([1]))
        self.assertFalse(clear(immediate, [1]))

    def test_preparation_attempt_needs_receipt_and_unsent_progress_after_batch_release(self):
        import notify_batch
        import notify_flush
        import semantic_send_gate as gate
        settings = {"window_s": 120, "night_start_hour": 22, "night_end_hour": 7}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            batch = notify_batch.merge_messages(self.ledger, self.db, 1, [1, 2], 1800000000, settings)
        notice = self.add_bound_notice(batch)

        def current():
            return self.db.execute("SELECT * FROM notify_outbox WHERE event_id=?", (notice,)).fetchone()

        notify_flush._fail_event(self.ledger, current(), {}, {"failed": 0}, OSError("synthetic"))
        self.assertEqual(current()["attempts"], 1)
        self.assertEqual(notify_batch.release_immediate(self.ledger, {}, 1800000001), 2)
        lookup = partial(semantic_notice.origin_event_id, self.db, 1, [1])
        self.assertEqual(current()["state"], "failed")
        self.assertIsNotNone(current()["next_try"])
        immediate = lookup()
        self.assertGreater(immediate, notice)
        scheduled = current()["next_try"]
        with self.db:
            for invalid in (None, -1, float("inf"), "unknown"):
                self.db.execute("UPDATE notify_outbox SET next_try=? WHERE event_id=?", (invalid, notice))
                self.assertIsNone(lookup())
            self.db.execute("UPDATE notify_outbox SET next_try=? WHERE event_id=?", (scheduled, notice))
        for state in ("failed", "suppressed"):
            if state == "suppressed":
                notify_flush._fail_event(self.ledger, current(), {}, {"suppressed": 0},
                                         gate.StaleSend("src_event_ineligible"))
            self.assertEqual(current()["state"], state)
            self.assertEqual(lookup(), immediate)
            with self.db:
                original = current()
                for progress in ({"next": 1, "sent": ["42"]}, {"sending": 1}, {"invalid_progress": True}):
                    self.db.execute("UPDATE notify_outbox SET progress=? WHERE event_id=?", (json.dumps(progress), notice))
                    self.assertIsNone(lookup())
                self.db.execute("UPDATE notify_outbox SET progress=NULL,payload=json_remove(payload,'$.notice_receipt_id') "
                                "WHERE event_id=?", (notice,))
                self.assertIsNone(lookup())
                self.db.execute("UPDATE notify_outbox SET payload=?,progress=? WHERE event_id=?",
                                (original["payload"], original["progress"], notice))

    def test_shared_batch_can_release_every_post_of_its_first_patient(self):
        import notify_batch
        settings = {"window_s": 120, "night_start_hour": 22, "night_end_hour": 7}
        cfg = {"notify": {"batch": {"enabled": True}}}
        with self.db, patch.object(notify_batch, "residency_group", return_value=("facility", 11)):
            self.db.execute("BEGIN IMMEDIATE")
            first, second = [notify_batch.merge_messages(self.ledger, self.db, pid, [pid], 1800000000, settings, cfg)
                             for pid in (1, 2)]
            self.assertEqual(first, second)
        self.ledger.outbox_mark(self.add_bound_notice(first), "accepted", accepted_ref="synthetic")
        with closing(Ledger(self.path)) as other:
            with patch.object(notify_batch, "split_immediate", side_effect=[([1], []), ([], [2])]):
                self.assertEqual(notify_batch.release_immediate(other, cfg, 1800000001), 1)
            immediate = semantic_notice.origin_event_id(other.db, 1, [1])
            self.assertIsNotNone(immediate)
            self.assertGreater(immediate, first)
            self.assertFalse(semantic_notice.delivery_hold_clear(other.db, 1, first, [1]))

    def test_batch_coverage_can_grow_after_restart(self):
        import notify_batch
        import notify_cards
        settings = {"window_s": 120, "night_start_hour": 22, "night_end_hour": 7}

        def append(ledger, mid):
            with ledger.db:
                ledger.db.execute("BEGIN IMMEDIATE")
                return notify_batch.merge_messages(ledger, ledger.db, 1, [mid], 1800000000, settings)

        first = append(self.ledger, 2)
        with closing(Ledger(self.path)) as reopened:
            self.assertIsNotNone(reopened.db.execute(
                "SELECT 1 FROM notification_outbox_idempotency WHERE event_id=?", (first,)).fetchone())
            self.assertEqual(append(reopened, 1), first)
            for mid in (1, 2):
                self.assertEqual(semantic_notice.origin_event_id(reopened.db, 1, [mid]), first)
                self.assertTrue(semantic_notice.delivery_hold_clear(reopened.db, 1, first, [mid]))
            self.assertTrue(notify_cards.revert_to_text(reopened, first))
            self.assertEqual(semantic_notice.origin_event_id(reopened.db, 1, [1]), first)
            self.assertTrue(semantic_notice.delivery_hold_clear(reopened.db, 1, first, [2]))
            with reopened.db:
                reopened.db.execute("UPDATE notify_outbox SET payload=json_remove(payload,'$.groups') WHERE event_id=?",
                                    (first,))
            self.assertFalse(semantic_notice.delivery_hold_clear(reopened.db, 1, first, [1]))

    def test_card_attempt_outcomes_override_preparation_failure(self):
        import notify_flush
        event = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        with self.db:
            self.db.execute("UPDATE notify_outbox SET attempts=? WHERE event_id=?",
                            (notify_flush.PRE_SEND_MAX_ATTEMPTS, event))
            self.db.execute("INSERT INTO notification_cards(card_key,kind,project_id,anchor_key,created_at,updated_at) "
                            "VALUES('key','thread',1,'anchor',0,0)")
            self.db.execute("INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,"
                            "payload_hash,correlation,state,created_at,updated_at) "
                            "VALUES('d',1,'create',1,1,'hash','correlation','queued',0,0)")
            self.db.execute("INSERT INTO notification_intent_cards(event_id,card_id,coverage,delivery_id) "
                            "VALUES(?,1,'[1]','d')", (event,))
            self.db.execute("INSERT INTO notification_delivery_attempts(attempt_id,delivery_id,begin_command_id,"
                            "state,created_at) VALUES('a','d','start','granted',0)")
        row = self.db.execute("SELECT * FROM notify_outbox WHERE event_id=?", (event,)).fetchone()
        notify_flush._record_dispatch_failure(self.ledger, row, {"failed": 0}, raised=False, sealed=None)
        for state in ("granted", "unknown", "delivered", "not_sent"):
            with self.db:
                self.db.execute("UPDATE notification_delivery_attempts SET state=?", (state,))
            self.assertEqual(semantic_notice.delivery_hold_clear(self.db, 1, event, [1]), state == "not_sent")
            for strict in (False, True):
                self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict),
                                 event if state == "not_sent" else None)
        with self.db:
            self.db.execute("UPDATE notification_delivery_attempts SET state='granted'")
            self.db.execute("UPDATE notification_intent_cards SET delivery_id=NULL")
            self.assertFalse(semantic_notice.delivery_hold_clear(self.db, 1, event, [1]))
            self.db.execute("UPDATE notification_intent_cards SET delivery_id='d'")
            self.db.execute("UPDATE notification_delivery_attempts SET state='not_sent'")
            self.db.execute("UPDATE notification_renders SET state='sending'")
        self.assertFalse(semantic_notice.delivery_hold_clear(self.db, 1, event, [1]))

    def test_unsent_card_dispatch_failure_preserves_the_summary_origin(self):
        import notify_flush
        for raised in (False, True):
            with self.subTest(raised=raised):
                event = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
                with self.db:
                    self.db.execute("UPDATE notify_outbox SET attempts=? WHERE event_id=?",
                                    (notify_flush.PRE_SEND_MAX_ATTEMPTS, event))
                query = "SELECT * FROM notify_outbox WHERE event_id=?"
                row = self.db.execute(query, (event,)).fetchone()
                notify_flush._record_dispatch_failure(self.ledger, row, {"failed": 0}, raised=raised, sealed=None)
                for strict in (False, True):
                    self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict), event)
                self.assertTrue(semantic_notice.delivery_hold_clear(self.db, 1, event, [1]))
                held = json.loads(self.db.execute(query, (event,)).fetchone()["progress"])
                for damage in ({"sent": ["42"], "next": 1}, {"sending": 1}, {"invalid_progress": "bad"},
                               {"hold_reason": "send_outcome_unknown"}):
                    with self.db:
                        self.db.execute("UPDATE notify_outbox SET progress=? WHERE event_id=?",
                                        (json.dumps({**held, **damage}), event))
                    self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))
                    self.assertFalse(semantic_notice.delivery_hold_clear(self.db, 1, event, [1]))

    def test_held_receipt_database_errors_propagate(self):
        event = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2]})
        notice = self.add_bound_notice(event)
        self.ledger.outbox_hold(notice, "policy_changed")
        self.db.set_authorizer(lambda action, table, *_: sqlite3.SQLITE_DENY
                               if action == sqlite3.SQLITE_READ and table == "artifacts" else sqlite3.SQLITE_OK)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                semantic_notice.origin_event_id(self.db, 1, [1])
        finally:
            self.db.set_authorizer(None)

    def test_delivery_hold_blocks_only_verified_source_and_target_pairs(self):
        first = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2]})
        notice = self.add_bound_notice(first)
        with self.db:
            self.db.execute("UPDATE notify_outbox SET progress=? WHERE event_id=?",
                            (json.dumps({"next": 1, "sent": ["12"]}), notice))
        self.ledger.outbox_hold(notice, "policy_changed")
        query = "SELECT * FROM notify_outbox WHERE event_id=?"
        held = self.db.execute(query, (notice,)).fetchone()
        for strict in (False, True):
            self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict))
            self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [2], for_revival=strict), first)
        second = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        for strict in (False, True):
            self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict), second)
        with self.db:
            self.fail_job(1, json.dumps(self.legacy(1, origin={"source": "unread", "event_id": second})))
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        self.assertEqual(self.db.execute(query, (notice,)).fetchone(), held)
        self.ledger.outbox_hold(second, "send_outcome_unknown")
        self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))

    def test_delivery_hold_requires_a_proven_reference_and_propagates_io_errors(self):
        foreign = self.ledger.outbox_add("new_messages", 2, {"source": "unread", "message_ids": [1]})
        unrelated = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [2]})
        damaged = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        with self.db:
            self.db.execute("UPDATE notify_outbox SET payload=CAST(x'ff' AS TEXT) WHERE event_id=?", (damaged,))
        valid = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        for event in (False, "1", 99999, foreign, unrelated, damaged):
            with self.subTest(event=event), self.db:
                notice = self.add_bound_notice(event)
                self.ledger.outbox_hold(notice, "send_outcome_unknown")
                for strict in (False, True):
                    self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1], for_revival=strict))
                self.db.execute("DELETE FROM notify_outbox WHERE event_id=?", (notice,))
        self.ledger.outbox_hold(self.add_bound_notice(valid), "send_outcome_unknown")
        error = sqlite3.OperationalError("synthetic I/O")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        with patch.object(intake, "_arrival_targets", side_effect=error):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                semantic_notice.origin_event_id(self.db, 1, [1])
        self.assertIs(raised.exception, error)

    def test_held_degraded_notice_must_cover_all_declared_targets(self):
        first = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2]})
        notice = self.add_bound_notice(first, degraded=True)
        self.ledger.outbox_hold(notice, "policy_changed")
        self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [1]))
        second = self.ledger.outbox_add("new_messages", 1, {"source": "reply_job", "message_ids": [2]})
        self.assertEqual(semantic_notice.origin_event_id(self.db, 1, [2]), second)
        with self.db:
            self.db.execute("UPDATE notify_outbox SET payload=json_set(payload,'$.target_message_ids',"
                            "json_array(2,3)) WHERE event_id=?", (notice,))
        self.assertIsNone(semantic_notice.origin_event_id(self.db, 1, [2]))

    def test_legacy_revival_keeps_unverifiable_origins_and_history_failed(self):
        blocked = [{"source_generation": "b" * 64}, {"source_generation": None},
                   {"execution_contract": 1, "execution_generation": "a" * 64},
                   {"summary_redo_targets": [4]}, {"reprocess_only": True}, {"reprocess_reasons": []},
                   {"origin": {"source": "history_import"}}, {"origin": {"source": "initial_history"}},
                   {"origin": {"source": "inference_reprocess"}}, {"origin": {"source": "unknown"}},
                   {"origin": {"source": "unread", "event_id": 999}}, {"targets": [12, 12]}]
        ids = list(range(1, len(blocked) + 3))
        self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": ids})
        with self.db:
            for mid in ids:
                self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(?,1)", (mid,))
            for mid, extra in enumerate(blocked, 1):
                self.fail_job(mid, json.dumps(self.legacy(mid, **extra)))
            self.fail_job(ids[-2], json.dumps({"eligible": True}))
            self.fail_job(ids[-1])
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        after = self.rows()
        self.assertEqual(after[ids[-1]]["state"], "pending")
        for mid in ids[:-1]:
            self.assertEqual(after[mid], before[mid])

    def test_legacy_migration_preserves_projections_and_restricted_rights_after_suppression(self):
        event = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        with self.db:
            self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(1,1)")
            old = self.legacy(1, generation="old", auto_retry=1, intake_notification_targets={})
            self.fail_job(1, json.dumps(old))
        self.ledger.artifact_add("canonical_projection", "{}", project_id=1, message_id=1, meta=self.version)
        self.ledger.artifact_add("patient_rollup", "{}", project_id=1, meta=self.version)
        query = "SELECT * FROM artifacts ORDER BY artifact_id"
        artifacts = list(self.db.execute(query))
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        with self.db:
            self.db.execute("UPDATE notify_outbox SET state='suppressed' WHERE event_id=?", (event,))
        job = self.rows()[1]
        self.assertEqual(drain._adopt_pending_arrival(self.ledger, job), job)
        payload = json.loads(job["payload"])
        self.assertEqual(payload[VERSION_KEY], CURRENT_VERSION)
        self.assertNotEqual(payload["generation"], old["generation"])
        self.assertEqual(payload["source_generation"], old["source_generation"])
        self.assertEqual((job["attempts"], payload["auto_retry"], runtime.attempt_limit(payload)), (6, 2, 7))
        self.assertFalse(intake.notification_allowed(self.ledger, payload, 1, 1))
        self.assertEqual(list(self.db.execute(query)), artifacts)
        self.assertEqual(drain._sched_state(self.ledger)["job_state_epoch"], 1)

    def test_unreadable_delivery_history_only_blocks_the_legacy_job(self):
        with self.db:
            self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(1,1)")
            self.fail_job(1, json.dumps(self.legacy(1)))
        before = self.rows()[1]
        self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        mid = 1
        for kind in ("new_messages", "semantic_notice"):
            for column, value in (("payload", "CAST(x'ff' AS TEXT)"), ("progress", "CAST(x'ff' AS TEXT)"),
                                  ("state", "CAST(x'ff' AS TEXT)"), ("attempts", "'bad'"),
                                  ("attempts", "x'01'"), ("attempts", "-1"), ("payload", "'{'"),
                                  ("progress", """'{"sending":1}'"""), ("progress", "zeroblob(65537)"),
                                  ("payload", "zeroblob(1048577)")):
                with self.subTest(kind=kind, column=column, value=value):
                    mid += 1
                    event = self.ledger.outbox_add(kind, 1, {"source": "unread", "message_ids": [1]})
                    with self.db:
                        self.fail_job(mid)
                        self.db.execute(f"UPDATE notify_outbox SET {column}={value} WHERE event_id=?", (event,))
                    self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
                    self.assertEqual(self.rows()[mid]["state"], "pending")
                    self.assertEqual(self.rows()[1], before)
                    with self.db:
                        self.db.execute("DELETE FROM notify_outbox WHERE event_id=?", (event,))
        error = sqlite3.OperationalError("Could not decode to UTF-8 column synthetic")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        with patch.object(semantic_notice, "unconsumed_arrival", side_effect=error):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                drain.revive_failed(self.ledger, self.now)
        self.assertIs(raised.exception, error)
        self.assertEqual(self.rows()[1], before)

    def test_legacy_source_with_unreadable_text_does_not_stop_the_scan(self):
        self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1, 2, 3]})
        with self.db:
            for mid in range(1, 4):
                self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(?,1)", (mid,))
                self.fail_job(mid, json.dumps(self.legacy(mid)))
            self.db.execute("UPDATE messages SET body_text=CAST(x'ff' AS TEXT) WHERE message_id=1")
            self.db.execute("UPDATE messages SET body_text=x'01' WHERE message_id=2")
            self.db.execute("UPDATE messages SET sender_name=x'02' WHERE message_id=3")
            self.fail_job(4)
        before = self.rows()
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        after = self.rows()
        self.assertEqual(after.pop(4)["state"], "pending")
        before.pop(4)
        self.assertEqual(after, before)

    def test_consumption_after_origin_check_keeps_the_failed_row(self):
        event = self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [1]})
        with self.db:
            self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(1,1)")
            self.fail_job(1, json.dumps(self.legacy(1)))
        before = self.rows()
        resolve = semantic_notice.unconsumed_arrival
        with closing(sqlite3.connect(self.path, timeout=0.1)) as other:
            for connection in (other, self.db):
                with connection:
                    connection.execute("UPDATE notify_outbox SET state='pending' WHERE event_id=?", (event,))

                def suppress(*args, **kwargs):
                    self.assertFalse(self.db.in_transaction)
                    result = resolve(*args, **kwargs)
                    self.assertEqual(result["event_id"], event)
                    with connection:
                        connection.execute("UPDATE notify_outbox SET state='suppressed' WHERE event_id=?", (event,))
                    return result

                with patch.object(semantic_notice, "unconsumed_arrival", side_effect=suppress) as lookup:
                    self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 0)
                    lookup.assert_called_once()
                self.assertEqual(self.rows(), before)

    def test_legacy_origin_budget_resumes_after_unusable_prefix(self):
        with self.db:
            for mid in range(1, 6):
                self.db.execute("INSERT INTO messages(message_id,project_id) VALUES(?,1)", (mid,))
                payload = self.legacy(mid)
                if mid == 1:
                    payload["auto_retry"] = drain.REVIVE_PER_INPUT
                self.fail_job(mid, json.dumps(payload))
            self.fail_job(6)
        self.ledger.outbox_add("new_messages", 1, {"source": "unread", "message_ids": [5]})
        with patch.object(drain, "REVIVE_MAX", 2), patch.object(
                semantic_notice, "unconsumed_arrival", wraps=semantic_notice.unconsumed_arrival) as lookup:
            self.assertEqual(drain.revive_failed(self.ledger, self.now),
                             {"revived": 0, "skipped_cap": 1, "scan_pending": True})
            self.assertEqual(lookup.call_count, 2)
            lookup.reset_mock()
            self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 2)
            self.assertEqual(lookup.call_count, 2)
        self.assertEqual({mid for mid, row in self.rows().items() if row["state"] == "pending"}, {5, 6})

    def test_six_hours_restart_from_the_latest_failure_on_the_same_input(self):
        with self.db:
            self.fail_job(1)
        self.assertEqual(drain.revive_failed(self.ledger, self.now)["revived"], 1)
        token = runtime.JobToken.from_row(self.rows()[1])
        failed_at = self.now + 61
        with patch.object(runtime.time, "time", return_value=failed_at):
            self.assertTrue(runtime.transition(self.ledger, token, "retry", max_attempts=7,
                                               reason_code="fact_extract_model"))
        failed = self.rows()[1]
        self.assertEqual((failed["state"], failed["attempts"], failed["updated_at"]), ("failed", 7, failed_at))
        due = failed_at + 6 * 3600
        self.assertEqual(drain.revive_failed(self.ledger, due - 1)["revived"], 0)
        self.assertEqual(self.rows()[1], failed)
        self.assertEqual(drain.revive_failed(self.ledger, due)["revived"], 1)
        after = self.rows()[1]
        self.assertEqual(after["attempts"], 7)
        payload = json.loads(after["payload"])
        self.assertEqual((payload["auto_retry"], payload["manual_attempt_limit"]), (2, 8))
