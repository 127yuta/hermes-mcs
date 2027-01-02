"""Daily local scan retries across independent resident processes on a synthetic ledger."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest

from context_local_recovery_support import BASE, run_step, stop_child


_DUE = 95404
_SCAN = "patient_context_scan_v1"
_POST = (1, 1, "本人は合成の自宅で生活しています。")
_HOOK = "test_context_local_daily_retry."


def _wait(path):
    deadline = time.monotonic() + 20
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(path.name)
        time.sleep(0.02)


def overlap(ledger, cfg):
    """Keep the first real worker in its model call while another resident visits."""
    import local_llm
    chat = local_llm.chat

    def paused(*args, **kwargs):
        assert not ledger.db.in_transaction
        Path("claimed").touch()
        _wait(Path("release"))
        # Each synthetic resident listens on its own port. Restore this worker's
        # test endpoint after its peer exits so it can save the observed reply.
        Path("config.json").write_text(json.dumps(cfg))
        return chat(*args, **kwargs)

    local_llm.chat = paused


def abort_claim(ledger, cfg):
    ledger.db.execute("CREATE TEMP TRIGGER abort_claim BEFORE INSERT ON artifacts "
                      "WHEN NEW.kind='patient_context_progress_v1' AND NEW.project_id=1 "
                      "AND json_type(NEW.content,'$.cloud_waits')='object' "
                      "BEGIN SELECT RAISE(ABORT,'synthetic'); END")


def _delay_response(seconds):
    import patient_context_refresh as refresh
    work = refresh._work_unit

    def elapsed(u):
        result = work(u)
        assert u.deferred_reason == "patient_context_endpoint_unavailable"
        time.time = lambda: u.now + seconds
        return result

    refresh._work_unit = elapsed


def slow_reply(ledger, cfg):
    _delay_response(20)


def interrupt_slow_deferral(ledger, cfg):
    import patient_context_refresh_save as save
    _delay_response(61)

    def written(u):
        assert ledger.db.in_transaction and u.deferred_reason == "patient_context_endpoint_unavailable"
        stop_child()

    save._save_accounting = written


def replace_claim(ledger, cfg):
    import patient_context_refresh as refresh
    _delay_response(61)
    work = refresh._work_unit

    def moved(u):
        result = work(u)
        # The scan signature is unchanged, but the reservation is no longer ours.
        with closing(sqlite3.connect("ledger.db")) as db, db:
            db.execute("UPDATE artifacts SET artifact_id=(SELECT MAX(artifact_id)+1 FROM artifacts) "
                       "WHERE kind=?", (_SCAN,))
        return result

    refresh._work_unit = moved


def interrupt_save(ledger, cfg):
    import patient_context_refresh_save as save
    account = save._save_accounting

    def written(u):
        if u.lane == "B":
            assert ledger.db.in_transaction and u.result["complete"]
            stop_child()
        return account(u)

    save._save_accounting = written


class DailyRetry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(TemporaryDirectory()))
        for t, fault in ((0, "transport"), (601, 500), (1802, "protocol"), (4203, 500), (9004, "transport")):
            step = run_step(root, t, posts=[_POST] if not t else (), fault=("B", fault), passes=1)
            assert step["outcomes"][0]["status"] == "failed"
        cls.seed = cls.enterClassContext(closing(sqlite3.connect(root / "ledger.db")))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(closing(sqlite3.connect(self.root / "ledger.db")))
        self.seed.backup(self.db)
        scan = self.scan()
        self.assertEqual((scan["attempts"], scan["held"], scan["next_try"]), (5, False, BASE + _DUE))

    def scan(self):
        return json.loads(self.db.execute(
            "SELECT content FROM artifacts WHERE kind=? AND project_id=1 AND message_id=1", (_SCAN,)).fetchone()[0])

    def legacy(self):
        # Previous writers stored only the common public error, even for different causes.
        with self.db:
            self.db.execute("UPDATE artifacts SET content=json_set(content, '$.held', json('true'), "
                            "'$.same_reason', json_extract(content,'$.failure'), '$.same_reason_streak', 5) "
                            "WHERE kind=?", (_SCAN,))

    def header(self):
        return self.db.execute("SELECT * FROM artifacts WHERE kind=?", (_SCAN,)).fetchall()

    def waits(self):
        progress = self.db.execute("SELECT content FROM artifacts WHERE kind='patient_context_progress_v1' "
                                   "AND project_id=1").fetchone()
        return list(json.loads(progress[0]).get("cloud_waits", {}).values())

    def generations(self):
        return [json.loads(row[0])["state"] for row in self.db.execute(
            "SELECT content FROM artifacts WHERE kind='patient_context_generation_v1'")]

    def recovered(self, due, **options):
        result = run_step(self.root, due, **options)
        self.assertEqual([row["lane"] for row in result["outcomes"] if row["done"]], list("BCA"))
        self.assertEqual([c for c in result["calls"] if c not in ("slots", "probe")], ["B", "A"])
        self.assertEqual(result["patients"]["1"]["view"]["coverage"]["unreflected"], 0)
        self.assertEqual(self.scan()["attempts"], 0)
        self.assertEqual(run_step(self.root, due + 1, **options)["calls"], [])
        self.assertEqual(self.generations(), ["complete"])

    def test_local_patient_outside_cloud_scope(self):
        before = self.scan()
        failed = run_step(self.root, _DUE, fault=("B", 503), outside_scope=True)
        self.assertEqual(failed["calls"].count("B"), 1)
        self.assertEqual(self.scan(), dict(before, next_try=BASE + _DUE + 60))
        self.assertEqual(run_step(self.root, _DUE + 1, outside_scope=True)["calls"], [])
        self.legacy()
        self.assertEqual(run_step(self.root, _DUE + 59, outside_scope=True)["calls"], [])
        self.recovered(_DUE + 60, outside_scope=True)

    def test_legacy_hold(self):
        self.legacy()
        self.assertEqual(run_step(self.root, _DUE - 1)["calls"], [])
        header = self.header()
        for index, (fault, reason) in enumerate(((503, "endpoint_unavailable"), ("unsent", "endpoint_unsent"),
                                                  ("busy", "turn_busy"), ("refused", "endpoint_unsent"))):
            due = _DUE + index * 60
            failed = run_step(self.root, due, fault=("B", fault))
            self.assertEqual(failed["calls"].count("B"), int(fault == 503))
            self.assertEqual(failed["outcomes"][0]["reason"], "patient_context_" + reason)
            self.assertEqual(self.header(), header)
            self.assertEqual(self.waits(), [[1, BASE + due + 60]])
            self.assertEqual(self.generations(), [])
            for delta in ((1, 2, 59) if not index else (59,)):
                self.assertEqual(run_step(self.root, due + delta)["calls"], [])
        self.recovered(due + 60)

    def test_eight_visits_by_two_workers_send_twice_and_preserve_the_old_header(self):
        self.legacy()
        header = self.header()
        visits = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(run_step, self.root, _DUE, hook=_HOOK + "overlap", fault=("B", 503))
            try:
                _wait(self.root / "claimed")
                self.assertEqual(self.waits(), [[0, BASE + _DUE + 60]])
                peer = run_step(self.root, _DUE)
            finally:
                (self.root / "release").touch()
            visits.extend((worker.result(), peer))
        self.assertEqual(self.waits(), [[1, BASE + _DUE + 60]])
        for t in (1, 59, 60, 61, 120, 179):
            visits.append(run_step(self.root, _DUE + t, fault=("B", 503) if t == 60 else None))
        self.assertEqual([step["calls"].count("B") for step in visits], [1, 0, 0, 0, 1, 0, 0, 0])
        self.assertEqual(self.waits(), [[2, BASE + _DUE + 180]])
        self.assertEqual(self.header(), header)
        self.assertEqual(self.generations(), [])
        self.recovered(_DUE + 180)
        self.assertEqual(self.waits(), [])

    def test_two_workers_cannot_take_the_same_mixed_failure_retry(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(run_step, self.root, _DUE, hook=_HOOK + "overlap", fault=("B", 503))
            try:
                _wait(self.root / "claimed")
                self.assertEqual(self.scan()["next_try"], BASE + _DUE + 60)
                self.assertEqual(run_step(self.root, _DUE)["calls"], [])
            finally:
                (self.root / "release").touch()
            self.assertEqual(worker.result()["calls"].count("B"), 1)
        self.assertEqual(run_step(self.root, _DUE + 1)["calls"], [])
        run_step(self.root, _DUE + 60, fault=("B", 503))
        self.assertEqual(self.scan()["next_try"], BASE + _DUE + 120)
        self.assertEqual(self.waits(), [])
        self.recovered(_DUE + 120)

    def test_failed_claim_sends_nothing_and_lost_result_keeps_the_deadline(self):
        self.legacy()
        before = self.scan()
        refused = run_step(self.root, _DUE, hook=_HOOK + "abort_claim")
        self.assertEqual(refused["calls"], [])
        self.assertEqual(refused["outcomes"][0]["status"], "deferred")
        self.assertEqual(self.scan(), before)
        interrupted = run_step(self.root, _DUE, hook=_HOOK + "interrupt_save")
        self.assertTrue(interrupted["stopped"])
        self.assertEqual(interrupted["calls"].count("B"), 1)
        self.assertEqual(self.scan(), before)
        self.assertEqual(self.waits(), [[0, BASE + _DUE + 60]])
        self.assertEqual(run_step(self.root, _DUE + 59)["calls"], [])
        self.recovered(_DUE + 60)

    def test_edited_source_does_not_inherit_the_wait(self):
        self.legacy()
        run_step(self.root, _DUE, fault=("B", 503))
        edited = run_step(self.root, _DUE + 1, posts=[(1, 1, "本人は合成の施設で暮らしています。")])
        self.assertEqual(edited["calls"].count("B"), 1)
        self.assertEqual(edited["patients"]["1"]["view"]["coverage"]["unreflected"], 0)
        self.assertEqual(run_step(self.root, _DUE + 60)["calls"], [])

    def test_wait_starts_when_a_slow_request_is_deferred(self):
        before = self.scan()
        run_step(self.root, _DUE, fault=("B", 503), hook=_HOOK + "slow_reply")
        after = self.scan()
        self.assertEqual(after["next_try"], BASE + _DUE + 80)
        for key in ("attempts", "failure_at", "failure", "same_reason", "same_reason_streak", "held"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(self.generations(), [])
        self.assertEqual(run_step(self.root, _DUE + 79)["calls"], [])
        self.recovered(_DUE + 80)

    def test_slow_deferral_survives_interrupted_accounting(self):
        before = self.scan()
        stopped = run_step(self.root, _DUE, fault=("B", 503), hook=_HOOK + "interrupt_slow_deferral")
        self.assertTrue(stopped["stopped"])
        self.assertEqual(stopped["calls"].count("B"), 1)
        self.assertEqual(self.scan(), dict(before, next_try=BASE + _DUE + 121))
        self.assertEqual(self.generations(), [])
        for delta in (62, 120):
            self.assertEqual(run_step(self.root, _DUE + delta)["calls"], [])
        self.recovered(_DUE + 121)

    def test_second_legacy_503_waits_from_the_response_even_if_accounting_is_interrupted(self):
        self.legacy()
        header = self.header()
        run_step(self.root, _DUE, fault=("B", 503))
        stopped = run_step(self.root, _DUE + 60, fault=("B", 503), hook=_HOOK + "interrupt_slow_deferral")
        self.assertTrue(stopped["stopped"])
        self.assertEqual(self.header(), header)
        self.assertEqual(self.waits(), [[2, BASE + _DUE + 241]])
        self.assertEqual(run_step(self.root, _DUE + 240)["calls"], [])
        self.recovered(_DUE + 241)

    def test_slow_deferral_does_not_extend_a_replaced_claim(self):
        before = self.scan()
        moved = run_step(self.root, _DUE, fault=("B", 503), hook=_HOOK + "replace_claim")
        self.assertEqual(moved["outcomes"][0]["status"], "source_changed")
        self.assertEqual(self.scan(), dict(before, next_try=BASE + _DUE + 60))


if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    unittest.main()
