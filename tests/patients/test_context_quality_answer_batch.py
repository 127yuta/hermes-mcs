"""Keep an answer page bounded without changing the audit or the order of findings."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest

if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcs"))
    import _mcs_path  # noqa: F401

import patient_context_quality_receipts as receipts
import patient_context_refresh_state as state


class QualityAnswerBatch(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE artifacts (kind TEXT, project_id INTEGER, content TEXT, meta TEXT)")
        self.db.execute("BEGIN")
        self.ids = [state._digest(["synthetic", i]) for i in range(12)]
        self.audit = state._digest(self.ids)
        self.identity = {"audit_key": self.audit, "fact_ids": self.ids}

    def add(self, fid, choice="supports", *, purpose="summary", pid=1, confidence=1,
            version=state.CURRENT_VERSION, audit=None, copies=1):
        kind = state._quality_kind(state.QUALITY, {"purpose": purpose})
        meta = {state.VERSION_KEY: version, "audit_key": audit or self.audit, "fact_id": fid}
        row = (kind, pid, json.dumps(dict(choice=choice, confidence=confidence)), json.dumps(meta))
        self.db.executemany("INSERT INTO artifacts VALUES (?,?,?,?)", (row for _ in range(copies)))

    def read(self, ids, purpose="summary"):
        return receipts._stored_quality_answers(self.db, 1, self.audit, ids, purpose=purpose)

    def passed(self):
        return receipts._quality_answers_pass(self.db, 1, self.identity, set(self.ids))

    def test_one_select_matches_single_answer_reads_in_request_order(self):
        for index, fid in enumerate(reversed(self.ids)):
            self.add(fid, confidence=index / 12)
            self.add(fid, "complete", purpose="source", confidence=index / 12)
        self.assertTrue(self.passed())
        statements = []
        self.db.set_trace_callback(statements.append)
        for purpose in ("summary", "source"):
            with self.subTest(purpose=purpose):
                statements.clear()
                expected = [item for fid in self.ids for item in self.read([fid], purpose).items()]
                self.assertEqual(len(statements), 12)
                statements.clear()
                actual = self.read(self.ids, purpose)
                self.assertEqual(list(actual.items()), expected)
                self.assertEqual(len(actual), 12)
                self.assertEqual(len(statements), 1)
                self.assertTrue(statements[0].startswith("SELECT"))
                self.assertTrue(self.db.in_transaction)

    def test_missing_and_other_receipts_never_supply_a_pass(self):
        fid = self.ids[0]
        for other in self.ids[1:]:
            self.add(other)
        self.add(fid, pid=2)
        self.add(fid, version="0.1")
        self.add(fid, version=None)
        self.add(fid, audit="a" * 64)
        self.add(fid, "complete", purpose="source")
        self.assertEqual(list(self.read(self.ids)), self.ids[1:])
        self.assertEqual(self.read(self.ids, "source"), {fid: {"choice": "complete", "confidence": 1}})
        self.assertFalse(self.passed())
        self.add(fid)
        self.assertTrue(self.passed())
        self.add("outside", copies=2)
        self.assertEqual(list(self.read(self.ids)), self.ids)
        self.assertFalse(self.passed())

    def test_rejects_invalid_questions_and_wrong_answer_family(self):
        self.assertEqual(self.read([]), {})
        fid = self.ids[0]
        self.add(fid, "complete")
        self.add(fid, "omission_ok", purpose="source")
        self.add(self.ids[1], confidence=True)
        for ids, purpose in (([fid, fid], "summary"), (self.ids + ["extra"], "summary"),
                             ([fid], "summary"), ([fid], "source"), (self.ids[1:], "summary")):
            with self.subTest(size=len(ids), purpose=purpose):
                with self.assertRaisesRegex(ValueError, "^patient_summary_quality_answers_invalid$"):
                    self.read(ids, purpose)

    def test_large_invalid_and_duplicate_sets_do_not_materialize(self):
        self.db.executemany("INSERT INTO artifacts VALUES (?,1,'invalid','{')",
                            ((state.QUALITY,) for _ in range(2048)))
        self.add("unrequested", "invalid", copies=2048)
        for fid in self.ids:
            self.add(fid)
        fetched = 0

        def count_row(cursor, row):
            nonlocal fetched
            fetched += 1
            return row

        self.db.row_factory = count_row
        self.assertEqual(list(self.read(self.ids)), self.ids)
        self.assertEqual(fetched, 12)
        self.add(self.ids[-1], copies=2048)
        fetched = 0
        with self.assertRaisesRegex(ValueError, "^patient_summary_quality_answers_ambiguous$"):
            self.read(self.ids)
        self.assertLessEqual(fetched, 13)

    def test_first_invalid_question_wins_even_when_later_duplicates_fill_the_page(self):
        first, later = self.ids[:2]
        self.add(later, copies=40)
        self.add(first, confidence=False)
        with self.assertRaisesRegex(ValueError, "^patient_summary_quality_answers_invalid$"):
            self.read([first, later])
        with self.assertRaisesRegex(ValueError, "^patient_summary_quality_answers_ambiguous$"):
            self.read([later, first])


if __name__ == "__main__":
    unittest.main()
