"""The overview and QA may share work inside a read, never mutable results."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ledger import Ledger
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
from test_context_quality_scan_reuse import _seed


class FactProjectionReuse(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.ledger = self.enterContext(closing(Ledger(str(folder / "synthetic.db"))))
        self.db = self.ledger.db
        self.enterContext(patch.object(state.time, "time", return_value=1791676800))
        self.enterContext(patch.object(sources.patient_context_room_links, "revision", return_value=None))
        self.route = dict(contract=state._contract(), local_model="synthetic", local_model_pinned=True, provider=None)
        self.ledger.ensure_patient(1)
        with self.db:
            self.db.execute("UPDATE patients SET karte_id=10 WHERE project_id=1")

    def chart(self, index):
        self.ledger.artifact_add("karte_summary", json.dumps({"comment": f"生活環境: 合成の住居{index}。",
            "updated_at": f"2026-10-10T0{index}:00:00+09:00"}), project_id=1, meta={"karte_id": 10})

    def read(self, expected_calls):
        snapshot = sources._snapshot(self.db, 1, {}, route=self.route)
        with (patch.object(sources.context_state, "project", wraps=sources.context_state.project) as project,
              patch.object(sources.dependency_loss, "bind_facts", wraps=sources.dependency_loss.bind_facts) as bind):
            result = sources._all_facts(self.db, 1, snapshot, "day", include_all=True, cfg={})
        self.assertEqual((project.call_count, bind.call_count), (expected_calls, expected_calls))
        return result

    def test_same_snapshot_matches_two_projections_with_or_without_originals(self):
        for case in ("empty", "chat", "chat_and_chart"):
            with self.subTest(case=case):
                if case == "chat":
                    _seed(self.ledger, 3, self.route)
                elif case == "chat_and_chart":
                    self.chart(1)
                expected = self.read(2)
                self.db.execute("BEGIN")
                try:
                    actual = self.read(1)
                    self.assertEqual(actual, expected)
                    selected, total, projection, facts, quality = actual
                    self.assertEqual(total, {"empty": 0, "chat": 3, "chat_and_chart": 4}[case])
                    self.assertEqual(facts, sorted(selected, key=lambda fact: fact["id"]))
                    self.assertEqual(projection, quality)
                finally:
                    self.db.rollback()

    def test_nested_evidence_and_groups_are_independent_in_both_directions(self):
        _seed(self.ledger, 3, self.route)
        self.db.execute("BEGIN")
        selected, _, projection, facts, quality = self.read(1)
        original = deepcopy((facts, quality))
        selected[0]["evidence_span"].clear()
        selected[0]["reference_context"]["span"].clear()
        projection["groups"].clear()
        self.assertEqual((facts, quality), original)
        original = deepcopy((selected, projection))
        facts[0]["quote_span"].clear()
        facts[0]["temporal"].clear()
        quality["relations"].append({})
        self.assertEqual((selected, projection), original)

    def test_historical_originals_still_require_a_separate_quality_projection(self):
        self.chart(1)
        self.chart(2)
        expected = self.read(2)
        self.db.execute("BEGIN")
        actual = self.read(2)
        self.assertEqual(actual, expected)
        selected, total, _, facts, quality = actual
        self.assertEqual((len(selected), total, len(facts)), (1, 1, 2))
        historical, = [f for f in facts if f["historical"]]
        self.assertIn(historical["id"], quality["groups"]["history"])
        self.assertFalse(selected[0]["historical"])

    def test_next_transaction_reprojects_the_changed_original(self):
        self.chart(1)
        self.db.execute("BEGIN")
        first = self.read(1)
        self.db.rollback()
        with self.db:
            self.db.execute("UPDATE patients SET karte_id=11 WHERE project_id=1")
        self.db.execute("BEGIN")
        next_read = self.read(1)
        self.assertEqual((first[1], next_read[1]), (1, 0))
        self.assertEqual(next_read[3], [])
