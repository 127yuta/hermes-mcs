"""Resume a local overview upgrade without losing any prior published version."""
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from context_local_recovery_support import BASE, MODEL, run_step

FIRST = (1, 1, "本人は合成の自宅で生活しています。")
SECOND = (1, 2, "本人は合成の通所施設を利用しています。")
THIRD = (1, 3, "合成の居室は二階です。")
EDITS = [(1, 1, "本人は合成の集合住宅に転居しました。"), (1, 2, "本人は合成の訪問介護を利用しています。")]
OVERVIEW = "patient_context_v1"
BASELINE = "inference_baseline_overview_v1"
HISTORY = "inference_history_overview_v1"
GENERATION = "patient_context_generation_v1"
INTERVAL = 3 * 3600


def _rows(root, kind):
    with closing(sqlite3.connect((root / "ledger.db").as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT artifact_id,kind,project_id,message_id,created_at,content,model,meta "
            "FROM artifacts WHERE kind=? ORDER BY artifact_id", (kind,))]


def _slots(root):
    return [(row["artifact_id"], json.loads(row["content"])) for row in _rows(root, GENERATION)]


def _legacy_visit(root, t, post):
    """Run the real worker, then remove the three overview fields absent from 5ac24e5e.

    CI needs neither a second checkout nor access to Git. No scan, extraction, publication
    decision, generation time or claim is fabricated.
    """
    result = run_step(root, t, posts=[post])
    row, = _rows(root, OVERVIEW)
    doc, meta = json.loads(row["content"]), json.loads(row["meta"])
    for key in ("publication_binding", "all_scans_usable", "prior_full_publication"):
        meta.pop(key, None)
    value = [GENERATION, meta["source_sig"], doc["facts_sig"], meta["contract"], {"local_model": MODEL}]
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    legacy = hashlib.sha256(canonical.encode()).hexdigest()
    _, slot = _slots(root)[-1]
    assert slot["state"] == "complete" and slot["input_key"] == meta["generation_input_key"] == legacy
    with closing(sqlite3.connect(root / "ledger.db")) as db, db:
        db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta, ensure_ascii=False), row["artifact_id"]))
    return result


def _calls(step):
    return [stage for stage in step["calls"] if stage not in ("slots", "probe")]


class LocalContextUpgrade(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.versions = []

    def check_versions(self):
        # The first displaced overview has its own comparison slot. All subsequent
        # copies must retain the exact original bytes, metadata, identity and time.
        baseline = _rows(self.root, BASELINE)
        history = _rows(self.root, HISTORY)
        self.assertEqual(len(baseline), int(len(self.versions) > 1))
        self.assertEqual(len(history), max(0, len(self.versions) - 2))
        for copy, saved in zip(baseline + history, self.versions[:-1], strict=True):
            envelope = json.loads(copy["meta"])
            self.assertTrue(envelope["slot"] == ("" if copy["kind"] == BASELINE else str(saved["artifact_id"])))
            for key in ("artifact_id", "kind", "project_id", "created_at", "meta"):
                self.assertTrue(envelope[key] == saved[key], key)
            for key in ("project_id", "message_id", "content", "model"):
                self.assertTrue(copy[key] == saved[key], key)
        self.assertTrue(_rows(self.root, OVERVIEW) == self.versions[-1:])

    def visible(self, result, posts):
        patient = result["patients"]["1"]
        view = patient["view"]
        self.assertIsNotNone(view)
        saved = json.loads(self.versions[-1]["content"])
        self.assertTrue(view["summary"] == saved["summary"] and view["as_of"] == saved["as_of"])
        self.assertTrue(patient["coverage"]["publication_eligible"])
        self.assertEqual(view["coverage"]["unreflected"], 0)
        self.assertFalse(view["coverage"]["partial"])
        facts = {fact["id"]: fact for fact in view["facts"]}
        self.assertEqual(len(view["facts"]), len(posts))
        self.assertEqual(len(view["summary"]), len(posts))
        cited = set()
        for sentence in view["summary"]:
            fid, = sentence["fact_ids"]
            fact = facts[fid]
            self.assertTrue(sentence["text"] == fact["quote"])
            cited.add((fact["project_id"], fact["message_id"], fact["quote"]))
        self.assertTrue(cited == set(posts))

    def published(self, result, posts, *, legacy=False):
        row, = _rows(self.root, OVERVIEW)
        meta = json.loads(row["meta"])
        self.assertTrue(meta["published"])
        if legacy:
            self.assertNotIn("publication_binding", meta.keys())
        else:
            binding = meta["publication_binding"]
            self.assertEqual(binding["method"], "pc154.r1")
            self.assertTrue(binding["previous_id"] == self.versions[-1]["artifact_id"])
            self.assertEqual(result["patients"]["1"]["coverage"]["migration"]["state"], "current")
        self.assertTrue(all(old["artifact_id"] != row["artifact_id"] for old in self.versions))
        self.versions.append(row)
        self.check_versions()
        self.visible(result, posts)
        last = result["outcomes"][-1]
        self.assertEqual((last["status"], last.get("reason")), ("complete", "patient_context_nothing_due"))
        patient = result["patients"]["1"]
        self.assertEqual(patient["pending"], dict.fromkeys("ABC", False))
        coverage = patient["coverage"]
        self.assertTrue(coverage["complete"] and coverage["summary"]["published"])
        self.assertEqual(coverage["sources"]["audited"], len(posts))
        self.assertEqual(coverage["sources"]["eligible"], len(posts))

    def waiting(self, t, reason, *, migrating=False, **options):
        slots = _slots(self.root)
        result = run_step(self.root, t, **options)
        self.assertFalse(result["calls"])
        end = result["outcomes"][-1]
        self.assertEqual((end["status"], end["reason"], end.get("generation_reason")),
                         ("deferred", "patient_context_waiting", "patient_context_generation_" + reason))
        self.assertTrue(_slots(self.root) == slots)
        self.check_versions()
        # A method migration is idle work. Deleting an original instead makes ordinary A due.
        patient = result["patients"]["1"]
        self.assertEqual(patient["pending"], {"A": not migrating, "B": False, "C": False})
        if migrating:
            retry = patient["progress"]["publication_migration"]
            self.assertEqual(retry["reason"], "processing")
            self.assertTrue(retry["input_key"] == slots[-1][1]["input_key"])
            self.assertTrue(retry["previous_id"] == self.versions[-1]["artifact_id"])
        return result

    def interrupt_upgrade(self):
        for t, post, inputs in [(0, FIRST, [FIRST]), (10900, SECOND, [FIRST, SECOND])]:
            result = _legacy_visit(self.root, t, post)
            self.assertEqual(_calls(result), ["extract", "B", "A"])
            self.published(result, inputs, legacy=True)
        before = _slots(self.root)
        self.assertEqual(len(before), 2)
        due = before[-1][1]["reserved_at"] - BASE + INTERVAL
        stopped = run_step(self.root, due, crash=("A", 1))
        self.assertTrue(stopped["stopped"])
        self.assertEqual(stopped["done"], 0)
        self.assertEqual(_calls(stopped), ["A"])
        self.check_versions()
        slots = _slots(self.root)
        self.assertTrue(slots[:-1] == before)
        _, claim = slots[-1]
        self.assertEqual((claim["state"], claim["resumes"]), ("started", 0))
        self.assertTrue(all(claim["input_key"] != old["input_key"] for _, old in before))
        return due, math.ceil(claim["lease_until"] - BASE)

    def test_recover_upgrade_then_scan_interruption_and_two_edits(self):
        due, expiry = self.interrupt_upgrade()
        before = _slots(self.root)
        self.visible(self.waiting(expiry - 1, "active", migrating=True), [FIRST, SECOND])
        resumed = run_step(self.root, expiry + 1)
        self.assertEqual(_calls(resumed), ["A"])
        self.assertEqual(resumed["done"], 0)
        self.assertEqual(resumed["outcomes"][0].get("migration"), "regenerate")
        self.published(resumed, [FIRST, SECOND])
        after = _slots(self.root)
        self.assertTrue(after[:-1] == before[:-1])
        aid, slot = after[-1]
        self.assertTrue(aid == before[-1][0] and slot["input_key"] == before[-1][1]["input_key"])
        self.assertEqual((slot["state"], slot["resumes"]), ("complete", 1))
        self.assertTrue(slot["token"] != before[-1][1]["token"])

        added = due + INTERVAL + 10
        stopped = run_step(self.root, added, posts=[THIRD], crash=("B", 1))
        self.assertEqual(_calls(stopped), ["extract", "B"])
        self.assertEqual(stopped["scans"], [hashlib.sha256(THIRD[2].encode()).hexdigest()])
        self.assertTrue(_slots(self.root) == after)
        self.check_versions()
        recovered = run_step(self.root, added + 5)
        self.assertEqual(_calls(recovered), ["B", "A"])
        self.assertEqual(recovered["done"], 0)
        self.assertEqual(recovered["scans"], stopped["scans"])
        self.published(recovered, [FIRST, SECOND, THIRD])
        self.assertEqual(len(_slots(self.root)), 4)

        edited = run_step(self.root, 86400, posts=EDITS)
        self.assertEqual(edited["done"], 2)
        self.assertCountEqual(_calls(edited), ["extract", "extract", "B", "B", "A"])
        self.assertCountEqual(edited["scans"], [hashlib.sha256(post[2].encode()).hexdigest() for post in EDITS])
        self.published(edited, [*EDITS, THIRD])
        final = _slots(self.root)
        self.assertEqual(len(final), 5)
        self.assertTrue(final[:3] == after)
        self.assertTrue(all(slot["state"] == "complete" for _, slot in final))
        again = run_step(self.root, 86401)
        self.assertFalse(again["calls"])
        self.assertTrue(_slots(self.root) == final)
        self.check_versions()
        self.visible(again, [*EDITS, THIRD])

    def test_deleting_an_original_before_resume_withdraws_the_old_view(self):
        due, expiry = self.interrupt_upgrade()
        deleted = self.waiting(due + 1, "active", posts=[(1, 2, "", "deleted")])
        for result in (deleted, self.waiting(expiry + 1, "interval"), self.waiting(due + INTERVAL - 1, "interval")):
            self.assertTrue(result["patients"]["1"]["view"] is None)
            self.assertFalse(result["patients"]["1"]["coverage"]["summary"]["published"])
        replaced = run_step(self.root, due + INTERVAL)
        self.assertEqual(_calls(replaced), ["A"])
        self.published(replaced, [FIRST])
        slots = _slots(self.root)
        self.assertEqual(len(slots), 4)
        self.assertEqual((slots[-2][1]["state"], slots[-2][1]["resumes"]), ("unknown", 0))
        self.assertEqual((slots[-1][1]["state"], slots[-1][1]["resumes"]), ("complete", 0))


if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    unittest.main()
