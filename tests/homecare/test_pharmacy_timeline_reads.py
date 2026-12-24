"""薬歴年表と調剤方法の変更が、同じ患者の処方を一度ずつ読み、各期間を守る。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import homecare_catalog
import homecare_records
import homecare_store
import pharmacy_copy
import pharmacy_drug_timeline as timeline
import pharmacy_prep as prep
import pharmacy_prescriptions as rx
from rx_testkit import line


class TimelineReads(unittest.TestCase):
    def setUp(self):
        registry = homecare_catalog.registry(["pharmacy"])
        root = Path(self.enterContext(TemporaryDirectory()))
        self.db = homecare_store.connect(root / "test.db", registry.modules)
        self.addCleanup(self.db.close)
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))
        self.actor = homecare_records.create(self.db, "staff", {"name": "合成担当"}, actor=None,
                                             registry=registry)["staff_id"]
        self.pid = homecare_records.create(self.db, "patient", {"name": "合成患者", "phone": "0"},
                                           actor=self.actor, registry=registry)["patient_id"]

    def issue(self, day, source, *, days=7, crush=False, temporary=False, start=None):
        groups = [{"group_no": 1, "kind": "crush", "positions": [1]}] if crush else []
        values = {"patient_id": self.pid, "issued_on": day, "institution": source,
                  "prescription_kind": "temporary" if temporary else "regular",
                  "lines": [line(days=days, started_on=start or day)], "prep_groups": groups, "mixes": []}
        return rx.create(self.db, values, actor=self.actor)["prescription_id"]

    def read(self):
        with (patch.object(rx, "history_headers", wraps=rx.history_headers) as headers,
              patch.object(rx, "comparison_partners", wraps=rx.comparison_partners) as partners,
              patch.object(rx, "courses_by_id", wraps=rx.courses_by_id) as details):
            result = timeline.timeline(self.db, self.pid, today="2026-12-24")
        headers.assert_called_once_with(self.db, self.pid)
        partners.assert_called_once()
        details.assert_called_once()
        self.assertEqual((result["from"], result["to"]), ("2026-07-01", "2026-12-31"))
        separate = prep.changes(self.db, self.pid, timeline.PREP_CHANGES, start=result["from"], end=result["to"])
        self.assertEqual(result["prep_changes"], separate["items"])
        self.assertEqual(result["prep_unreadable"], separate["unreadable"])
        return result

    def test_carried_course_and_two_sources_share_one_read_but_not_their_comparison_dates(self):
        older = self.issue("2026-05-03", "合成甲")
        prior = self.issue("2026-05-18", "合成乙")
        carried = self.issue("2026-06-16", "合成甲", days=30, crush=True)
        temporary = self.issue("2026-07-01", "合成乙", temporary=True)
        voided = self.issue("2026-07-02", "合成甲", crush=True)
        rx.void(self.db, voided, "entry_error", "", expected_version=1, actor=self.actor)
        current = self.issue("2026-07-03", "合成甲")
        last = self.issue("2026-12-31", "合成乙", crush=True, start="2027-01-05")
        self.issue("2027-01-01", "合成甲")
        result = self.read()
        self.assertEqual(result["earlier_on"], "2026-06-16")
        self.assertEqual(result["voided_count"], 1)
        self.assertEqual({i["prescription_id"]: i["compared_with"] for row in result["rows"] for i in row["items"]},
                         {carried: older, temporary: None, current: carried, last: prior})
        self.assertEqual([row["prescription_id"] for row in result["prep_changes"]], [last, current])
        # A new read must reflect a correction, including when it lies just before the window.
        self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?", (prior,))
        changed = self.read()
        self.assertEqual(changed["prep_unreadable"], 1)
        self.assertEqual([row["prescription_id"] for row in changed["prep_changes"]], [current])
        self.assertNotEqual(changed["history_revision"], result["history_revision"])

    def test_a_course_without_lines_counts_only_in_preparation_history(self):
        self.issue("2026-06-01", "合成甲")
        empty = self.issue("2026-07-01", "合成甲")
        self.db.execute("DELETE FROM pharmacy_prescription_lines WHERE prescription_id=?", (empty,))
        result = self.read()
        self.assertEqual(result["prescriptions"], [])
        self.assertEqual(result["prep_unreadable"], 1)
        self.assertEqual(result["prep_changes"], [])
