"""Synthetic Karte history is validated once per row without crossing scope or snapshots."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import karte_summary_queries as queries
from ledger import Ledger
from ledger_karte_summary import KARTE_SUMMARY_REFRESH_S
from mcs_contract import UnreadPatient
import mcs_queries
from mcs_values import text_sha256


class KarteReadCost(unittest.TestCase):
    def setUp(self):
        self.now = 1790000000.0
        self.enterContext(patch("time.time", lambda: self.now))
        path = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.ledger = self.enterContext(closing(Ledger(str(path))))
        self.db = self.ledger.db
        self.link(1)
        self.db.execute("BEGIN")

    def link(self, pid):
        self.ledger.upsert_patient_info(UnreadPatient(
            project_id=pid, project_type="patient", patient_name="合成患者",
            disease="", station_name="", url="", karte_id=pid * 10))

    def add(self, index, *, kid=10, pid=1, fetched=None):
        content = json.dumps({"comment": f"合成 {index}", "updated_at": "2026-09-19T10:00:00+09:00"})
        meta = {"karte_id": kid, "sha256": text_sha256(content),
                "fetched_at": self.now if fetched is None else fetched}
        return self.ledger.artifact_add_tx("karte_summary", content, project_id=pid, meta=meta)

    def sources(self, mid=0):
        return list(mcs_queries.patient_context_sources(self.db, 1, mid=mid, hydrate=False, cfg={}))

    def test_history_parses_each_original_and_its_metadata_once(self):
        for index in range(16):
            self.add(index)
        rows = list(self.db.execute(
            "SELECT artifact_id,content,meta FROM artifacts WHERE kind='karte_summary' ORDER BY artifact_id DESC"))
        expected = [{**queries.karte_source_record(row, 1, historical=index != 0), "items": []}
                    for index, row in enumerate(rows)]
        with patch.object(queries, "strict_json", wraps=queries.strict_json) as parse:
            self.assertEqual(self.sources(), expected)
        self.assertEqual(parse.call_count, 32)
        self.assertCountEqual([call.args[0] for call in parse.call_args_list],
                              [value for row in rows for value in (row["meta"], row["content"])])
        with patch.object(queries, "strict_json", wraps=queries.strict_json) as parse:
            self.assertEqual(self.sources(expected[-1]["source_key"]), [expected[-1]])
        self.assertEqual(parse.call_count, 17)

    def test_scope_history_and_integrity_are_checked_for_each_row(self):
        oldest = self.add(1)
        damaged = self.add(2)
        ambiguous = self.add(3)
        self.add(4)
        self.add(5, kid=20)
        self.db.execute("UPDATE artifacts SET content=(SELECT content FROM artifacts WHERE artifact_id=?) "
                        "WHERE artifact_id=?", (oldest, damaged))
        self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?",
                        ('{"karte_id":10,"karte_id":10}', ambiguous))
        broken, valid = self.sources()
        self.assertEqual((broken["source_artifact_id"], broken["body_state"], broken["body_text"]),
                         (damaged, "partial", ""))
        self.assertEqual((valid["source_artifact_id"], valid["body_state"]), (oldest, "full"))
        self.assertTrue(broken["historical"] and valid["historical"])
        self.assertEqual(self.sources(valid["source_key"]), [valid])
        self.assertEqual(self.sources(f"karte:{ambiguous}"), [])
        self.db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", ('{"karte_id":true}', oldest))
        self.assertEqual(self.sources(), [broken])

    def test_zero_capacity_avoids_queries_and_keeps_nonzero_limits(self):
        self.db.commit()
        self.link(2)
        self.link(3)
        self.db.execute("BEGIN")
        self.add(1, pid=2, kid=20, fetched=self.now - KARTE_SUMMARY_REFRESH_S)
        self.add(2, pid=3, kid=30, fetched=self.now - KARTE_SUMMARY_REFRESH_S - 1)
        self.assertEqual(self.ledger.karte_summary_refresh_targets(-1), ([1], [3, 2]))
        self.assertEqual(self.ledger.karte_summary_refresh_targets(1), ([1], [3]))
        for lookup in (self.ledger.karte_summary_missing, self.ledger.karte_summary_stale):
            with self.subTest(lookup=lookup.__name__):
                statements = []
                self.db.set_trace_callback(statements.append)
                try:
                    self.assertEqual(lookup(0), [])
                finally:
                    self.db.set_trace_callback(None)
                self.assertEqual(len(statements), 0)
