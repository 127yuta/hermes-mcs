"""End-to-end local context recovery from newly captured, fully synthetic records."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from context_local_recovery_support import BASE, run_step


_FIRST = (1, 1, "本人は合成の自宅で生活しています。")
_NEXT = (1, 2, "本人は合成の集合住宅で暮らしています。")
_LONG = (1, 3, "".join(f"合成の生活記録{i:03}。" for i in range(400)))
_FAILURES = ("refused", "unsent", 503, "busy", "transport", "timeout", "json", 500, "protocol")


def _generated(step):
    return [stage for stage in step["calls"] if stage not in ("slots", "probe")]


def _lanes(step):
    return [row["lane"] for row in step["outcomes"] if row["status"] == "progressed"]


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _rows(root, kind):
    with closing(sqlite3.connect(root / "ledger.db")) as db:
        return db.execute("SELECT artifact_id, content FROM artifacts WHERE kind=? ORDER BY artifact_id",
                          (kind,)).fetchall()


def _generations(root):
    return [(aid, json.loads(doc)) for aid, doc in _rows(root, "patient_context_generation_v1")]


class LocalRecovery(unittest.TestCase):
    def published(self, root, result, posts):
        self.assertEqual(result["outcomes"][-1]["status"], "complete")
        self.assertEqual(result["outcomes"][-1]["reason"], "patient_context_nothing_due")
        patient = result["patients"]["1"]
        self.assertEqual(patient["pending"], dict.fromkeys("ABC", False))
        coverage = patient["coverage"]
        self.assertTrue(coverage["publication_eligible"] and coverage["complete"])
        self.assertTrue(coverage["summary"]["published"])
        for field in ("total", "eligible", "scanned", "audited"):
            self.assertEqual(coverage["sources"][field], len(posts))
        view = patient["view"]
        self.assertIsNotNone(view)
        self.assertEqual(view["coverage"]["unreflected"], 0)
        self.assertFalse(view["coverage"]["partial"])
        by_id = {fact["id"]: fact for fact in view["facts"]}
        citations = set()
        for sentence in view["summary"]:
            key, = sentence["fact_ids"]
            fact = by_id[key]
            self.assertTrue(sentence["text"] == fact["quote"])
            self.assertTrue(any(pid == fact["project_id"] and mid == fact["message_id"]
                                and fact["quote"] and fact["quote"] in body for pid, mid, body in posts))
            citations.add(key)
        self.assertEqual(len(citations), len(view["summary"]))
        self.assertEqual(len(citations), len(view["facts"]))
        self.assertTrue({fact["message_id"] for fact in by_id.values()} == {post[1] for post in posts})
        self.assertEqual(len(_rows(root, "extract_llm")), len(posts))
        self.assertEqual(len(_rows(root, "patient_context_v1")), 1)
        self.assertNotIn("QA", result["calls"])
        return view

    def failure_recovery(self, stage):
        for error in _FAILURES:
            with self.subTest(stage=stage, error=error), TemporaryDirectory() as folder:
                root = Path(folder)
                failed = run_step(root, 0, posts=[_FIRST], fault=(stage, error),
                                  passes=1 if stage == "B" else 3)
                self.assertEqual(failed["done"], 1)
                self.assertEqual(failed["outcomes"][-1]["lane"], stage)
                self.assertTrue(failed["patients"]["1"]["view"] is None)
                self.assertFalse(failed["patients"]["1"]["coverage"]["complete"])
                self.assertNotIn("QA", failed["calls"])
                # This is an observation time, not a required retry delay.
                recovered = run_step(root, 6 * 3600)
                self.assertEqual(recovered["done"], 0)
                self.assertEqual(_generated(recovered), ["B", "A"] if stage == "B" else ["A"])
                self.published(root, recovered, [_FIRST])
                self.assertEqual(sum(row["state"] == "complete" for _, row in _generations(root)), 1)

    def test_scan_recovers_after_one_local_failure(self):
        self.failure_recovery("B")

    def test_summary_recovers_after_one_local_failure(self):
        self.failure_recovery("A")

    def unchanged(self, root, t, posts, **options):
        before = _generations(root)
        again = run_step(root, t, **options)
        self.assertEqual(again["done"], 0)
        self.assertEqual(again["calls"], [])
        self.assertTrue(_generations(root) == before)
        return self.published(root, again, posts)

    def waiting(self, step, previous, reason):
        terminal = step["outcomes"][-1]
        self.assertEqual(terminal["status"], "deferred")
        self.assertEqual(terminal["reason"], "patient_context_waiting")
        self.assertEqual(terminal["generation_reason"], "patient_context_generation_" + reason)
        patient = step["patients"]["1"]
        self.assertEqual(patient["pending"], {"A": True, "B": False, "C": False})
        self.assertEqual(patient["coverage"]["status"], "summary_pending")
        self.assertEqual(patient["coverage"]["sources"]["audited"], 2)
        view = patient["view"]
        self.assertTrue(view["summary"] == previous["summary"])
        self.assertEqual(view["coverage"]["unreflected"], 1)
        self.assertTrue(view["coverage"]["partial"])

    def update(self, root, interrupt):
        first = run_step(root, 0, posts=[_FIRST])
        self.assertEqual(first["done"], 1)
        self.assertEqual(first["calls"].count("probe"), 2)
        self.assertEqual(_generated(first), ["extract", "B", "A"])
        self.assertEqual(_lanes(first), ["B", "C", "A"])
        self.assertEqual(first["scans"], [_digest(_FIRST[2])])
        previous = self.published(root, first, [_FIRST])
        self.assertEqual(len(previous["summary"]), 1)
        original, = _generations(root)
        self.unchanged(root, 5, [_FIRST])

        added = run_step(root, 300, posts=[_NEXT], crash=("B", 1) if interrupt else None)
        self.assertEqual(added["done"], 1)
        self.assertEqual(_generated(added), ["extract", "B"])
        self.assertEqual(added["scans"], [_digest(_NEXT[2])])
        if interrupt:
            self.assertTrue(added["stopped"])
            self.assertEqual(len(_rows(root, "patient_context_scan_chunk_v1")), 1)
            added = run_step(root, 305)
            self.assertEqual(added["done"], 0)
            self.assertEqual(_generated(added), ["B"])
            self.assertEqual(added["scans"], [_digest(_NEXT[2])])
        self.assertEqual(_lanes(added), ["B", "C"])
        self.waiting(added, previous, "interval")
        self.assertTrue(_generations(root) == [original])
        self.assertEqual(len(_rows(root, "patient_context_scan_chunk_v1")), 2)

        due = original[1]["started_at"] - BASE + 3 * 3600
        early = run_step(root, due - 1)
        self.assertEqual(early["calls"], [])
        self.waiting(early, previous, "interval")
        updated = run_step(root, due + 2, crash=("A", 1) if interrupt else None)
        self.assertEqual(_generated(updated), ["A"])
        if interrupt:
            self.assertTrue(updated["stopped"])
            started = _generations(root)
            self.assertEqual(len(started), 2)
            aid, claim = started[1]
            self.assertEqual(claim["state"], "started")
            self.assertEqual(claim["resumes"], 0)
            expiry = claim["lease_until"] - BASE
            for t in (due + 20, expiry - 1):
                blocked = run_step(root, t)
                self.assertEqual(blocked["calls"], [])
                self.waiting(blocked, previous, "active")
                self.assertTrue(_generations(root) == started)
            updated = run_step(root, expiry + 1)
            self.assertEqual(_generated(updated), ["A"])
            resumed_id, resumed = _generations(root)[1]
            self.assertEqual(aid, resumed_id)
            self.assertTrue(claim["input_key"] == resumed["input_key"])
            self.assertTrue(claim["token"] != resumed["token"])
        self.assertEqual(updated["done"], 0)
        self.assertEqual(_lanes(updated), ["A"])
        old, new = _generations(root)
        self.assertTrue(old == original)
        self.assertTrue(old[1]["input_key"] != new[1]["input_key"])
        self.assertEqual(new[1]["resumes"], int(interrupt))
        self.assertEqual(new[1]["state"], "complete")
        view = self.published(root, updated, [_FIRST, _NEXT])
        self.assertEqual(len(view["summary"]), 2)
        self.unchanged(root, new[1]["finished_at"] - BASE + 10, [_FIRST, _NEXT])
        return view["summary"]

    def test_new_input_with_and_without_scan_and_summary_interruptions(self):
        with TemporaryDirectory() as folder:
            normal = self.update(Path(folder) / "normal", False)
            resumed = self.update(Path(folder) / "resumed", True)
            self.assertTrue(normal == resumed)

    def test_second_scan_resumes_without_replacing_the_saved_chunk(self):
        with TemporaryDirectory() as folder:
            normal, resumed = (Path(folder) / name for name in ("normal", "resumed"))
            plain = run_step(normal, 0, posts=[_LONG], semantic="off")
            self.assertEqual(_lanes(plain), ["B", "B", "C", "A"])
            self.assertEqual(len(set(plain["scans"])), 2)
            expected = self.published(normal, plain, [_LONG])
            stopped = run_step(resumed, 0, posts=[_LONG], semantic="off", crash=("B", 2))
            self.assertEqual(stopped["done"], 1)
            self.assertEqual(stopped["scans"], plain["scans"])
            self.assertEqual(_lanes(stopped), ["B"])
            saved, = _rows(resumed, "patient_context_scan_chunk_v1")
            self.assertFalse(_generations(resumed))
            after = run_step(resumed, 5, semantic="off")
            self.assertEqual(after["done"], 0)
            self.assertEqual(after["scans"], plain["scans"][1:])
            self.assertEqual(_generated(after), ["B", "A"])
            self.assertEqual(_lanes(after), ["B", "C", "A"])
            first, second = _rows(resumed, "patient_context_scan_chunk_v1")
            self.assertTrue(saved == first)
            self.assertNotEqual(first[0], second[0])
            actual = self.published(resumed, after, [_LONG])
            self.assertTrue(expected["summary"] == actual["summary"])
            self.assertEqual(len(_generations(resumed)), 1)
            self.unchanged(resumed, 15, [_LONG], semantic="off")

    def test_local_admission_with_new_input(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            result = run_step(root, 0, posts=[_FIRST], admission=True)
            self.assertEqual(result["done"], 1)
            self.assertEqual(_generated(result), ["extract", "B", "A"])
            self.assertEqual(_lanes(result), ["B", "C", "A"])
            self.published(root, result, [_FIRST])
            self.unchanged(root, 5, [_FIRST], admission=True)
