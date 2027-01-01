"""Exercise work-count sharing through the resident role probe and run_due on a temporary ledger."""
from contextlib import closing, redirect_stderr
import io
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import cloud_backlog
import extract_llm
import extract_llm_resident as resident
import ledger
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import patient_context_status as status


def _unit(*args, role, **kwargs):
    yield from ()
    return role


class StatusWorkerSharingTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())) / "data"
        folder.mkdir()
        self.log = self.enterContext(closing(ledger.Ledger(str(folder / "ledger.db"))))
        self.db = self.log.db
        with self.db:
            self.db.executemany("INSERT INTO patients(project_id,patient_name,is_archived) VALUES (?,'synthetic',?)",
                                [(1, 0), (2, 1)])
        self.enterContext(patch.object(refresh, "_run_due", _unit))
        self.enterContext(patch.object(extract_llm, "_writer_current", return_value=True))
        self.read = self.enterContext(patch.object(readiness, "_status_increments", return_value={"complete": 1}))
        self.clock = self.enterContext(patch.object(state, "time"))
        self.clock.monotonic.return_value = 0
        self.now = time.time()
        self.clock.time.return_value = self.now
        self.step(True)
        self.read.assert_not_called()
        self.clock.monotonic.return_value = refresh.STATUS_RECORD_INTERVAL_S

    def seed(self, age=1800, *, stored_age=None):
        stored_at = self.now - (age if stored_age is None else stored_age)
        counts, archived = readiness.empty_status_counts()
        with self.db:
            state._replace(self.log, state.WORK_COUNTS, 0, {
                "computed_at": self.now - age, "counts": counts, "archived": archived, "patients": 0}, {})
            self.db.execute("UPDATE artifacts SET created_at=? WHERE kind=?", (stored_at, state.WORK_COUNTS))

    def step(self, alive, *, child=False, enabled=True):
        with patch.object(cloud_backlog, "role_alive", return_value=alive):
            role = resident._context_role(self.log, cloud_worker=child, cloud_on=True)
        self.assertEqual(role, "cloud" if child else "local")
        result = refresh.run_due(self.log, {}, deadline=self.clock.monotonic() + 600, admit=lambda: False,
                                 role=role, record_status_enabled=enabled)
        self.assertEqual(result, role)

    def check_saved(self):
        saved = status.recorded_work_counts(self.db, self.now)
        self.assertEqual((saved["computed_at"], saved["patients"], saved["archived"]["patients"]), (self.now, 1, 1))
        self.assertEqual((saved["counts"]["complete"], saved["archived"]["complete"]), (1, 1))
        self.assertEqual([call.args[1] for call in self.read.call_args_list], [1, 2])

    def test_only_the_designated_child_starts_a_routine_recount(self):
        self.seed()
        self.step(True)
        self.step(True, child=True, enabled=False)
        self.read.assert_not_called()
        self.step(True, child=True)
        self.check_saved()

    def test_a_long_count_also_gives_the_child_a_turn_after_storage(self):
        self.seed(40 * 60 + 1800, stored_age=1800)
        self.step(True)
        self.read.assert_not_called()
        self.step(True, child=True)
        self.check_saved()

    def test_local_rescue_one_hour_after_storage_even_if_another_child_still_holds_the_role(self):
        self.seed(55 * 60 + 3599, stored_age=3599)
        self.step(True)
        self.read.assert_not_called()
        self.now += 1
        self.clock.time.return_value = self.now
        self.step(True)
        self.check_saved()

    def test_absence_during_grace_does_not_defer_the_count(self):
        self.seed()
        self.step(True)
        self.read.assert_not_called()
        self.step(False)
        self.check_saved()

    def test_unavailable_probe_after_a_live_child_does_not_defer_or_repeat_the_warning(self):
        self.seed()
        with redirect_stderr(io.StringIO()) as errors:
            self.step(None)
            self.step(None)
        self.assertEqual(errors.getvalue().count("context_role_probe_unavailable"), 1)
        self.check_saved()

    def test_missing_count(self):
        self.step(True)
        self.check_saved()

    def test_stale_count(self):
        self.seed(status.WORK_COUNTS_STALE_S + 1, stored_age=1800)
        self.step(True)
        self.check_saved()

    def test_storage_before_start_does_not_extend_the_wait(self):
        self.seed(1800, stored_age=1900)
        self.step(True)
        self.check_saved()

    def test_future_storage_after_clock_rollback_does_not_block_resumption(self):
        self.seed(4200, stored_age=-3600)
        self.read.side_effect = self.slow_read
        self.step(True)
        self.assertEqual(self.read.call_count, 1)
        self.step(True)
        self.check_saved()

    def test_missing_storage_time_does_not_extend_the_wait(self):
        self.seed(4200, stored_age=self.now)
        self.step(True)
        self.check_saved()

    def test_invalid_count(self):
        self.seed()
        with self.db:
            self.db.execute("UPDATE artifacts SET content='{}' WHERE kind=?", (state.WORK_COUNTS,))
        self.step(True)
        self.check_saved()

    def slow_read(self, *args):
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_SLICE_S
        return {"complete": 1}

    def test_child_return_does_not_interrupt_a_slice_or_a_pending_write(self):
        self.seed()
        self.read.side_effect = self.slow_read
        self.step(False)
        self.assertEqual(self.read.call_count, 1)
        busy = sqlite3.OperationalError()
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch.object(state, "_replace", side_effect=busy):
            self.step(True)
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(status.recorded_work_counts(self.db, self.now)["patients"], 0)
        self.step(True)
        self.check_saved()
