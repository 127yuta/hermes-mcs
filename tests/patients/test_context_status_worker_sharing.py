"""Exercise work-count sharing through the resident role probe and run_due on a temporary ledger."""
from contextlib import closing, redirect_stderr
import io
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import cloud_backlog
import cloud_backlog_pool
import cloud_inference
import extract_llm
import extract_llm_resident as resident
import ledger
import mcs_util
import patient_context_refresh as refresh
import patient_context_refresh_readiness as readiness
import patient_context_refresh_state as state
import patient_context_status as status
import writer_lock


def _unit(*args, role, **kwargs):
    yield from ()
    return role


class StatusWorkerSharingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        folder = self.root / "data"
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
        self.enterContext(patch.object(mcs_util, "HOME", str(self.root)))
        self.enterContext(patch.object(resident, "HOME", str(self.root)))
        self.clock.monotonic.return_value = 0
        self.now = time.time()
        self.clock.time.return_value = self.now
        self.step()
        self.read.assert_not_called()
        self.clock.monotonic.return_value = refresh.STATUS_RECORD_INTERVAL_S

    def hold(self, name):
        fd = cloud_backlog.hold_role(self.root, name)
        self.assertIsNotNone(fd)
        self.addCleanup(os.close, fd)

    def seed(self, age=1800, *, stored_age=None):
        stored_at = self.now - (age if stored_age is None else stored_age)
        counts, archived = readiness.empty_status_counts()
        with self.db:
            state._replace(self.log, state.WORK_COUNTS, 0, {
                "computed_at": self.now - age, "counts": counts, "archived": archived, "patients": 0}, {})
            self.db.execute("UPDATE artifacts SET created_at=? WHERE kind=?", (stored_at, state.WORK_COUNTS))

    def step(self, *, role="local", enabled=True):
        result = refresh.run_due(self.log, {}, deadline=self.clock.monotonic() + 600, admit=lambda: False,
                                 role=role, record_status_enabled=enabled)
        self.assertEqual(result, role)

    def worker(self, index, on_pass, *, on_event=None):
        initial = (False, 123)
        passes = 0

        def background(log, stamp, *, cloud_worker, record_status_enabled):
            nonlocal passes
            passes += 1
            self.assertLessEqual(passes, 3)
            self.assertIs(log, self.log)
            self.assertEqual(stamp, initial)
            self.assertTrue(cloud_worker)
            self.assertEqual(record_status_enabled, index in (None, 0))
            more = on_pass()
            return {"status": "progressed", "done": 1, "run_lock_lost": None if more else "updated"}

        self.clock.sleep.side_effect = lambda delay: setattr(
            self.clock.monotonic, "return_value", self.clock.monotonic() + delay)
        with (patch.object(cloud_backlog, "time", self.clock),
              patch.object(cloud_backlog, "owner_alive", return_value=True),
              patch.object(cloud_backlog, "_event", side_effect=on_event),
              patch.object(cloud_backlog_pool, "capacity_reduced", return_value=False),
              patch.object(cloud_backlog_pool, "_backlog_open", return_value=False),
              patch.object(cloud_inference, "resolve_cloud_settings", return_value={"mode": "on", "max_concurrency": 2}),
              patch.object(mcs_util, "load_config", return_value={}),
              patch.object(writer_lock, "updater_state", return_value=initial),
              patch.object(resident, "_context_memory_available", return_value=True),
              patch.object(resident, "_background_context_refresh", background)):
            cloud_backlog._context_worker(self.log, initial, index)
        self.assertFalse(cloud_backlog.role_alive(self.root, cloud_backlog.status_worker_role()))

    def check_saved(self):
        saved = status.recorded_work_counts(self.db, self.now)
        self.assertEqual((saved["computed_at"], saved["patients"], saved["archived"]["patients"]), (self.now, 1, 1))
        self.assertEqual((saved["counts"]["complete"], saved["archived"]["complete"]), (1, 1))
        self.assertEqual([call.args[1] for call in self.read.call_args_list], [1, 2])

    def test_index_zero_and_single_child_only_announce_after_startup(self):
        def observe():
            seen.append(cloud_backlog.role_alive(self.root, cloud_backlog.status_worker_role()))
            self.clock.monotonic.return_value = refresh.STATUS_RECORD_INTERVAL_S
            return len(seen) < 2

        for index in (0, None, 1):
            seen = []
            self.clock.monotonic.return_value = 0
            self.worker(index, observe)
            self.assertEqual(seen, [False, index != 1])

    def test_active_count_advertises_between_slices_and_releases_on_storage(self):
        self.seed()
        self.read.side_effect = self.slow_read
        seen = []

        def count():
            self.step(role="cloud")
            return self.read.call_count < 2

        def observe(event, **kwargs):
            if event == "patient_context_pass":
                seen.append(cloud_backlog.role_alive(self.root, cloud_backlog.status_worker_role()))

        self.worker(0, count, on_event=observe)
        self.assertEqual(seen, [True, False])
        self.check_saved()

    def test_failed_slice_stops_advertising_before_the_child_retries(self):
        self.seed()
        self.read.side_effect = sqlite3.DatabaseError("synthetic")
        seen = []

        def count():
            seen.append(cloud_backlog.role_alive(self.root, cloud_backlog.status_worker_role()))
            self.step(role="cloud")
            return len(seen) < 2

        with redirect_stderr(io.StringIO()) as errors:
            self.worker(0, count)
        self.assertEqual(seen, [True, False])
        self.assertEqual(errors.getvalue().count("context_status_record_failed"), 1)

    def test_failed_hold_retries_and_child_exception_releases_the_role(self):
        hold = cloud_backlog.hold_role
        seen = []

        def fail_first(root, name):
            return None if name == cloud_backlog.status_worker_role() and not seen else hold(root, name)

        def observe():
            seen.append(cloud_backlog.role_alive(self.root, cloud_backlog.status_worker_role()))
            if len(seen) == 2:
                raise RuntimeError("synthetic")
            return True

        with patch.object(cloud_backlog, "hold_role", fail_first), self.assertRaises(RuntimeError):
            self.worker(0, observe)
        self.assertEqual(seen, [False, True])
        self.assertFalse(cloud_backlog.role_alive(self.root, cloud_backlog.status_worker_role()))
        self.assertFalse(cloud_backlog.role_alive(self.root, cloud_backlog.ROLE_CLOUD))

    def test_only_the_designated_child_starts_a_routine_recount(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed()
        self.step()
        self.step(role="cloud", enabled=False)
        self.read.assert_not_called()
        with patch.object(cloud_backlog, "role_alive") as probe:
            self.step(role="cloud")
            probe.assert_not_called()
        self.check_saved()

    def test_a_long_count_also_gives_the_child_a_turn_after_storage(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed(40 * 60 + 1800, stored_age=1800)
        self.step()
        self.read.assert_not_called()
        self.step(role="any")
        self.check_saved()

    def test_local_wait_uses_one_stored_row_for_its_age_and_storage_time(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed(55 * 60 + 1800, stored_age=1800)
        queries = []
        self.db.set_trace_callback(queries.append)
        try:
            self.step()
        finally:
            self.db.set_trace_callback(None)
        self.read.assert_not_called()
        self.assertEqual(sum(state.WORK_COUNTS in q and q.startswith("SELECT") for q in queries), 1)

    def test_local_rescue_one_hour_after_storage_even_if_index_zero_is_stalled(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed(55 * 60 + 3599, stored_age=3599)
        self.step()
        self.read.assert_not_called()
        self.now += 1
        self.clock.time.return_value = self.now
        self.step()
        self.check_saved()

    def test_local_rescue_bounds_extra_wait_across_a_wall_clock_rollback(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed()
        self.step()
        # After 29 minutes elapsed, the wall clock moved back by 28 minutes.
        self.clock.monotonic.return_value += 29 * 60
        self.now += 60
        self.clock.time.return_value = self.now
        self.step()
        self.read.assert_not_called()
        self.clock.monotonic.return_value += 60
        self.now += 60
        self.clock.time.return_value = self.now
        self.step()
        self.check_saved()

    def test_rollback_does_not_restart_freshness_mid_rescue(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed()
        self.step()
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_INTERVAL_S
        self.now -= 60
        self.clock.time.return_value = self.now
        self.read.side_effect = self.slow_read
        self.step()
        self.assertEqual(self.read.call_count, 1)
        self.step()
        self.check_saved()

    def test_expired_extra_wait_does_not_discard_another_workers_new_count(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed()
        self.step()
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_INTERVAL_S
        self.seed(120, stored_age=60)
        self.step()
        self.read.assert_not_called()

    def test_rollback_after_child_exit_preserves_a_rescue_already_underway(self):
        self.seed()
        with patch.object(cloud_backlog, "role_alive", return_value=True):
            self.step()
            self.read.assert_not_called()
        self.read.side_effect = self.slow_read
        self.clock.monotonic.return_value += 60
        self.now += 60
        self.clock.time.return_value = self.now
        self.step()
        started = self.now
        self.assertEqual(self.read.call_count, 1)
        self.clock.time.return_value -= 120
        self.step()
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(status.recorded_work_counts(self.db, self.clock.time())["computed_at"], started)

    def test_child_exit_can_rescue_when_previous_storage_looks_a_minute_ahead(self):
        self.seed(55 * 60 + 1800, stored_age=1800)
        with patch.object(cloud_backlog, "role_alive", return_value=True):
            self.step()
            self.read.assert_not_called()
        self.clock.monotonic.return_value += 60
        self.now -= 31 * 60
        self.clock.time.return_value = self.now
        self.read.side_effect = self.slow_read
        self.step()
        self.assertEqual(self.read.call_count, 1)
        self.step()
        self.check_saved()

    def test_a_replacement_at_the_same_wall_time_gets_its_own_wait(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed()
        self.step()
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_INTERVAL_S
        self.seed()
        self.step()
        self.read.assert_not_called()

    def test_restarting_a_clock_invalidated_count_does_not_renew_the_worker_wait(self):
        self.seed()
        self.hold(cloud_backlog.status_worker_role())
        self.step()
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_INTERVAL_S
        self.now += refresh.STATUS_RECORD_INTERVAL_S
        self.clock.time.return_value = self.now
        self.read.side_effect = self.slow_read
        self.step()
        self.assertEqual(self.read.call_count, 1)
        self.now -= 600
        self.clock.time.return_value = self.now
        self.step()
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(status.recorded_work_counts(self.db, self.now)["patients"], 0)
        self.read.reset_mock()
        self.step()
        self.step()
        self.check_saved()

    def test_read_failure_keeps_normal_cooldown_without_another_worker_wait(self):
        self.seed()
        self.hold(cloud_backlog.status_worker_role())
        self.step()
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_INTERVAL_S
        self.read.side_effect = sqlite3.DatabaseError("synthetic")
        with redirect_stderr(io.StringIO()):
            self.step()
        self.read.assert_called_once()
        self.read.reset_mock()
        self.read.side_effect = None
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_INTERVAL_S - 1
        self.step()
        self.read.assert_not_called()
        self.clock.monotonic.return_value += 1
        self.step()
        self.check_saved()

    def test_exit_while_another_child_remains_never_reuses_a_positive_probe(self):
        self.hold(cloud_backlog.ROLE_CLOUD)
        self.seed(55 * 60 + 1800, stored_age=1800)
        fd = cloud_backlog.hold_role(self.root, cloud_backlog.status_worker_role())
        try:
            self.step()
            self.read.assert_not_called()
        finally:
            os.close(fd)
        self.step()
        self.check_saved()

    def test_local_takeover_never_waits_for_the_child(self):
        self.seed()
        with patch.object(cloud_backlog, "role_alive") as probe:
            self.step(role="local_takeover")
            probe.assert_not_called()
        self.check_saved()

    def test_recent_storage_needs_no_probe_even_after_a_long_count(self):
        self.seed(55 * 60 + 1799, stored_age=1799)
        with patch.object(cloud_backlog, "role_alive") as probe:
            self.step()
            probe.assert_not_called()
        self.read.assert_not_called()

    def test_an_unavailable_status_probe_alone_does_not_defer(self):
        self.hold(cloud_backlog.ROLE_CLOUD)
        self.hold(cloud_backlog.status_worker_role())
        role = resident._context_role(self.log, cloud_worker=False, cloud_on=True)
        self.assertEqual(role, "local")
        self.seed()
        with patch.object(cloud_backlog, "_open_lock_file", side_effect=OSError):
            self.step(role=role)
        self.check_saved()

    def test_unavailable_probe_after_a_live_child_does_not_defer_or_repeat_the_warning(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed()
        with redirect_stderr(io.StringIO()) as errors, patch.object(cloud_backlog, "_open_lock_file", side_effect=OSError):
            for _ in range(2):
                self.step(role=resident._context_role(self.log, cloud_worker=False, cloud_on=True))
        self.assertEqual(errors.getvalue().count("context_role_probe_unavailable"), 1)
        self.check_saved()

    def test_missing_count(self):
        self.hold(cloud_backlog.status_worker_role())
        self.step()
        self.check_saved()

    def test_stale_count(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed(status.WORK_COUNTS_STALE_S + 1, stored_age=1800)
        self.step()
        self.check_saved()

    def test_storage_before_start_does_not_extend_the_wait(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed(1800, stored_age=1900)
        self.step()
        self.check_saved()

    def test_future_storage_after_clock_rollback_does_not_block_resumption(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed(4200, stored_age=-3600)
        self.read.side_effect = self.slow_read
        self.step()
        self.assertEqual(self.read.call_count, 1)
        self.step()
        self.check_saved()

    def test_missing_storage_time_does_not_extend_the_wait(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed(4200, stored_age=self.now)
        self.step()
        self.check_saved()

    def test_invalid_count(self):
        self.hold(cloud_backlog.status_worker_role())
        self.seed()
        with self.db:
            self.db.execute("UPDATE artifacts SET content='{}' WHERE kind=?", (state.WORK_COUNTS,))
        self.step()
        self.check_saved()

    def slow_read(self, *args):
        self.clock.monotonic.return_value += refresh.STATUS_RECORD_SLICE_S
        return {"complete": 1}

    def test_child_return_does_not_interrupt_a_slice_or_a_pending_write(self):
        self.seed()
        self.read.side_effect = self.slow_read
        self.step()
        self.hold(cloud_backlog.status_worker_role())
        self.assertEqual(self.read.call_count, 1)
        busy = sqlite3.OperationalError()
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch.object(state, "_replace", side_effect=busy):
            self.step()
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(status.recorded_work_counts(self.db, self.now)["patients"], 0)
        self.step()
        self.check_saved()
