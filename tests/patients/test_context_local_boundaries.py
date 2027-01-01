"""Crash only the synthetic resident, then reopen the same ledger in fresh interpreters."""
from contextlib import closing, contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

from context_local_recovery_support import BASE, run_step, stop_child
import inference_dependency_loss as dependency
import patient_context_quota as quota
import patient_context_refresh_state as state

LONG = "".join(f"合成の生活記録{i:03d}。" for i in range(400))
FIRST = "本人は合成の自宅で生活しています。"
EDIT = "本人は合成の施設で生活しています。"
OTHER = "本人は合成の通所施設を利用しています。"
HOOK = "test_context_local_boundaries."


def _stop_after_save(lane):
    import patient_context_refresh as refresh
    save = refresh._save_unit

    def committed(u, fd):
        result = save(u, fd)
        if result is None and u.lane == lane and (lane == "A" or u.result["complete"]):
            assert not u.ledger.db.in_transaction
            stop_child()
        return result

    refresh._save_unit = committed


def after_scan(ledger, cfg):
    _stop_after_save("B")


def during_audit(ledger, cfg):
    import patient_context_refresh_work as work
    read = work._audit_read

    @contextmanager
    def auditing(u):
        with read(u):
            yield  # Validate the stored quotations, but do not save the audit.
            assert u.lane == "C" and u.result["audited"]
            stop_child()

    work._audit_read = auditing


def before_reservation(ledger, cfg):
    def reserve(db, *args, **kwargs):
        assert db.in_transaction
        stop_child()

    quota.reserve_tx = reserve


def after_reservation(ledger, cfg):
    import patient_context_refresh_unit as unit
    begin = unit._Unit.begin_generation

    def reserved(u, **kwargs):
        begin(u, **kwargs)
        assert not ledger.db.in_transaction and u.generation_claim and u.generation_admit()
        stop_child()

    unit._Unit.begin_generation = reserved


def before_commit(ledger, cfg):
    import patient_context_refresh_save as save
    account = save._save_accounting

    def written(u):
        result = account(u)
        if result is None and u.lane == "A":
            assert ledger.db.in_transaction
            assert state._shown(ledger.db, u.pid)[1]["published"]
            assert _rows(ledger.db, quota.KIND)[0][1]["state"] == "complete"
            stop_child()
        return result

    save._save_accounting = written


def after_commit(ledger, cfg):
    _stop_after_save("A")


def _rows(db, kind, pid=1):
    return [(key, json.loads(doc), json.loads(meta)) for key, doc, meta in db.execute(
        "SELECT artifact_id,content,meta FROM artifacts WHERE kind=? AND project_id=? ORDER BY artifact_id",
        (kind, pid))]


def _open(root):
    return closing(sqlite3.connect((root / "ledger.db").as_uri() + "?mode=ro", uri=True))


def _receipt(root):
    # Compare all durable work, including the old raw rows, without logging quotes or claim tokens.
    with _open(root) as db:
        return state._digest(list(db.execute(
            "SELECT artifact_id,kind,content,meta FROM artifacts WHERE project_id>0 ORDER BY artifact_id")))


def _calls(result):
    return [call for call in result["calls"] if call not in ("slots", "probe")]


class LocalBoundaries(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def assert_steps(self, result, lanes, wait=None, *, interleaved=False):
        steps = list(result["outcomes"])
        if not result["stopped"]:
            last = steps.pop()
            status, reason = (("deferred", "patient_context_waiting") if wait else
                              ("complete", "patient_context_nothing_due"))
            self.assertEqual((last["status"], last["done"], last["reason"], last.get("generation_reason")),
                             (status, 0, reason, wait))
        for step in steps:
            self.assertEqual((step["status"], step["done"], step.get("reason")), ("progressed", 1, None))
        observed = "".join(step["lane"] for step in steps)
        if interleaved:  # Different patients may take different turns.
            self.assertCountEqual(observed, lanes)
        else:
            self.assertEqual(observed, lanes)

    def assert_hidden(self, result, *, audit=False):
        p = result["patients"]["1"]
        self.assertEqual(p["pending"], {"A": True, "B": False, "C": audit})
        self.assertEqual(p["coverage"]["status"], "audit_pending" if audit else "summary_pending")
        self.assertFalse(p["coverage"]["publication_eligible"])
        self.assertFalse(p["coverage"]["complete"])
        self.assertIsNone(p["view"])
        self.assertTrue(p["progress"]["summary_pending"])

    def published(self, root, result, body, pid=1):
        p = result["patients"][str(pid)]
        self.assertEqual(p["pending"], dict.fromkeys("ABC", False))
        self.assertFalse(p["progress"]["summary_pending"])
        coverage, view = p["coverage"], p["view"]
        self.assertTrue(coverage["complete"] and coverage["publication_eligible"])
        self.assertEqual(coverage["status"], "complete" if body else "excluded")
        self.assertEqual(view["coverage"]["unreflected"], 0)
        self.assertFalse(view["coverage"]["partial"])
        facts = {f["id"]: f for f in view["facts"]}
        self.assertEqual(len(facts), len(view["facts"]))
        self.assertEqual(bool(facts), bool(body))
        self.assertCountEqual([item["fact_ids"][0] for item in view["summary"]], list(facts))
        for item in view["summary"]:
            fid, = item["fact_ids"]
            fact = facts[fid]
            self.assertTrue(fact["project_id"] == pid and fact["source_key"] == pid)
            self.assertTrue(fact["evidence"] and fact["evidence"] in body)
            self.assertTrue(item["text"] == (fact["quote"] or fact["text"]) and item["text"] in body)
        with _open(root) as db:
            (_, doc, meta), = _rows(db, state.KIND, pid)
            self.assertTrue(meta["published"] and meta["summary_checked"])
            self.assertTrue(doc["summary"] == view["summary"])
            if body:
                self.assertEqual(meta["generation_input_key"], _rows(db, quota.KIND, pid)[-1][1]["input_key"])
        return state._digest([view["summary"], view["facts_sig"], view["source_sig"]])

    def assert_idle(self, root, t, body, proof, *, other=False):
        before = _receipt(root)
        idle = run_step(root, t, pids=(1, 2) if other else (1,))
        self.assert_steps(idle, "")
        self.assertEqual(idle["calls"], [])
        self.assertEqual(idle["done"], 0)
        self.assertEqual(self.published(root, idle, body), proof)
        if other:
            self.published(root, idle, OTHER, 2)
        self.assertEqual(_receipt(root), before)

    def assert_unlocked(self, root):
        for lock in (".patient_context_patient_01.lock", ".patient_context_selection.lock", "data/run.lock"):
            with (root / lock).open("rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(root / "ledger.db", timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()

    def scan_proof(self, root, body, *, audited):
        with _open(root) as db:
            binding = dependency.source_binding(db, 1, 1)
            (_, scan, meta), = [row for row in _rows(db, state.SCAN) if not row[2].get("invalidated")]
            chunks = [row for row in _rows(db, state.CHUNK) if not row[2].get("invalidated")]
            (extract_id, _, _), = _rows(db, "extract_llm")
        occurrence = scan["source_occurrence"]
        self.assertTrue(binding and occurrence["source_binding"] == binding)
        self.assertTrue(meta["source_occurrence"] == occurrence)
        self.assertTrue(scan["complete"])
        self.assertEqual(bool(scan.get("audited")), audited)
        self.assertEqual(scan["cursor"], scan["chunks"])
        self.assertEqual(len(chunks), 2 if body == LONG else 1)
        self.assertEqual(scan["chunks"], len(chunks))
        offset = 0
        for _, part, info in chunks:
            self.assertTrue(info["source_occurrence"] == occurrence)
            start, end = part["chunk_span"]
            self.assertEqual(start, offset)
            self.assertGreater(end, start)
            offset = end
        self.assertEqual(offset, len(body))
        return state._digest([extract_id, occurrence, chunks])

    def assert_claim(self, root, row, t, owned):
        key, slot, _ = row
        claim = dict(artifact_id=key, token=slot["token"], input_key=slot["input_key"])
        with _open(root) as db:
            self.assertEqual(quota.owns(db, 1, claim, now=BASE + t), owned)

    def check_lease(self, root, row, original, resumed, expected):
        slot = row[1]
        self.assertEqual(slot["state"], "started" if resumed else "complete")
        self.assertEqual(slot["resumes"], 0)
        self.assertEqual(slot["input_key"], original["input_key"])
        expiry = math.ceil(slot["lease_until"] - BASE)
        self.assert_claim(root, row, expiry - 1, bool(resumed))
        self.assert_claim(root, row, expiry + 1, False)
        before = _receipt(root)
        early = run_step(root, expiry - 1)
        self.assert_steps(early, "", "patient_context_generation_active" if resumed else None)
        self.assertEqual(early["calls"], [])
        self.assertEqual(_receipt(root), before)
        if resumed:
            self.assert_hidden(early)
        else:
            self.assertEqual(self.published(root, early, LONG), expected)
        return expiry + 1

    def test_resume_each_boundary(self):
        posts = ((1, 1, LONG),)
        control = self.root / "control"
        normal = run_step(control, 0, posts=posts)
        self.assert_steps(normal, "BBCA")
        self.assertEqual(_calls(normal), ["extract", "extract", "B", "B", "A"])
        expected = self.published(control, normal, LONG)
        self.assert_idle(control, 1, LONG, expected)
        with _open(control) as db:
            (_, original, _), = _rows(db, quota.KIND)
        self.assertEqual((original["state"], original["resumes"]), ("complete", 0))
        # The interrupted unit never returned a run_due result, even if it committed.
        for hook, returned, resumed in (
                ("after_scan", "B", "CA"), ("during_audit", "BB", "AC"),
                ("before_reservation", "BBC", "A"), ("after_reservation", "BBC", "A"),
                ("before_commit", "BBC", "A"), ("after_commit", "BBC", "")):
            with self.subTest(hook=hook):
                root = self.root / hook
                stopped = run_step(root, 0, posts=posts, hook=HOOK + hook)
                self.assertTrue(stopped["stopped"])
                self.assert_steps(stopped, returned)
                self.assertEqual(stopped["scans"], normal["scans"])
                sent = hook in ("before_commit", "after_commit")
                self.assertEqual(_calls(stopped), _calls(normal) if sent else _calls(normal)[:-1])
                self.assert_unlocked(root)
                audit = hook in ("after_scan", "during_audit")
                saved = self.scan_proof(root, LONG, audited=not audit)
                with _open(root) as db:
                    slots = _rows(db, quota.KIND)
                    (_, progress, _), = _rows(db, state.PROGRESS)
                    self.assertEqual(len(_rows(db, state.KIND)), int(not resumed))
                self.assertEqual(progress["last_attempt_unit"], len(returned) + 1)
                self.assertEqual(progress["summary_pending"], bool(resumed))
                reserved = sent or hook == "after_reservation"
                self.assertEqual(len(slots), int(reserved))
                if reserved:
                    t = self.check_lease(root, slots[0], original, resumed, expected)
                else:
                    # No A claim to expire. Inspect the interrupted state before the next pass.
                    snapshot = run_step(root, 1, passes=0)
                    self.assertEqual(snapshot["calls"], [])
                    self.assert_hidden(snapshot, audit=audit)
                    t = 2
                recovered = run_step(root, t)
                self.assert_steps(recovered, resumed)
                self.assertEqual(recovered["done"], 0)
                if resumed:
                    self.assertEqual(_calls(recovered), ["A"])
                else:
                    self.assertEqual(recovered["calls"], [])
                self.assertEqual(self.scan_proof(root, LONG, audited=True), saved)
                self.assertEqual(self.published(root, recovered, LONG), expected)
                with _open(root) as db:
                    (key, final, _), = _rows(db, quota.KIND)
                self.assertEqual(final["state"], "complete")
                self.assertEqual(final["input_key"], original["input_key"])
                self.assertEqual(final["resumes"], int(reserved and bool(resumed)))
                if reserved:
                    self.assertEqual(key, slots[0][0])
                    self.assert_claim(root, slots[0], t, False)
                    self.assertEqual(final["token"] != slots[0][1]["token"], bool(resumed))
                self.assertEqual(recovered["patients"]["1"]["progress"]["last_attempt_unit"],
                                 progress["last_attempt_unit"] + len(resumed))
                self.assert_idle(root, t + 1, LONG, expected)

    def test_change_while_stopped_before_commit(self):
        start = 16 * 3600 - 120  # 23:58 JST. The lease and interval both cross midnight.
        for action, body in (("edit", EDIT), ("delete", "")):
            with self.subTest(action=action):
                interrupted = self.root / action
                normal = self.root / (action + "-control")
                posts = ((1, 1, FIRST),)
                stopped = run_step(interrupted, start, posts=posts, hook=HOOK + "before_commit")
                self.assertTrue(stopped["stopped"])
                self.assert_steps(stopped, "BC")
                self.assert_unlocked(interrupted)
                baseline = run_step(normal, start, posts=posts)
                self.assert_steps(baseline, "BCA")
                self.published(normal, baseline, FIRST)
                self.assertEqual(_calls(stopped), _calls(baseline))
                with _open(interrupted) as db:
                    old, = _rows(db, quota.KIND)
                    old_binding = dependency.source_binding(db, 1, 1)
                    self.assertFalse(_rows(db, state.KIND))
                slot = old[1]
                self.assertEqual(slot["state"], "started")
                expiry = math.ceil(slot["lease_until"] - BASE)
                self.assertGreater(expiry - 1, 16 * 3600)
                due = int(slot["reserved_at"] - BASE) + quota.INTERVAL
                self.assert_claim(interrupted, old, expiry - 1, True)
                self.assert_claim(interrupted, old, expiry + 1, False)
                proofs = []
                for root in (interrupted, normal):
                    changed = ((1, 1, body, "full" if body else "deleted"), (2, 2, OTHER))
                    visit = run_step(root, expiry - 1, posts=changed, pids=(1, 2))
                    self.published(root, visit, OTHER, 2)
                    self.assertEqual(visit["done"], 2 if body else 1)
                    with _open(root) as db:
                        self.assertTrue(dependency.source_binding(db, 1, 1) != old_binding)
                        initial, = _rows(db, quota.KIND)
                        self.assertEqual(initial[1]["input_key"], slot["input_key"])
                        self.assertEqual(initial[1]["resumes"], 0)
                        if root == interrupted:
                            self.assertTrue(initial == old)
                    if not body:
                        # No evidence remains. A stores an excluded view without invoking a model.
                        self.assertCountEqual(_calls(visit), ["extract", "B", "A"])
                        self.assert_steps(visit, "ABCA", interleaved=True)
                        proof = self.published(root, visit, body)
                        self.assert_idle(root, expiry + 1, body, proof, other=True)
                    else:
                        proof = self.resume_edit(root, visit, initial, expiry, due)
                    proofs.append(proof)
                self.assertEqual(proofs[0], proofs[1])

    def resume_edit(self, root, visit, initial, expiry, due):
        active = initial[1]["state"] == "started"
        interval = "patient_context_generation_interval"
        self.assertCountEqual(_calls(visit), ["extract", "extract", "B", "B", "A"])
        self.assert_steps(visit, "BCBCA", "patient_context_generation_active" if active else interval,
                          interleaved=True)
        self.assert_hidden(visit)
        saved = self.scan_proof(root, EDIT, audited=True)
        before = _receipt(root)
        for t in (expiry + 1, due - 1):
            waiting = run_step(root, t)
            self.assert_steps(waiting, "", interval)
            self.assert_hidden(waiting)
            self.assertEqual(waiting["calls"], [])
            self.assertEqual(_receipt(root), before)
        updated = run_step(root, due)
        self.assert_steps(updated, "A")
        self.assertEqual(_calls(updated), ["A"])
        self.assertEqual(self.scan_proof(root, EDIT, audited=True), saved)
        proof = self.published(root, updated, EDIT)
        with _open(root) as db:
            old, new = _rows(db, quota.KIND)
        self.assertEqual(old[0], initial[0])
        self.assertEqual(old[1]["state"], "unknown" if active else "complete")
        self.assertEqual(old[1]["input_key"], initial[1]["input_key"])
        self.assertNotEqual(old[1]["input_key"], new[1]["input_key"])
        self.assertEqual(new[1]["state"], "complete")
        self.assertEqual([old[1]["resumes"], new[1]["resumes"]], [0, 0])
        self.assert_idle(root, due + 1, EDIT, proof, other=True)
        return proof


if __name__ == "__main__":
    unittest.main()
