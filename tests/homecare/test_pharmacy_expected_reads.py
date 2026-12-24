"""訪問前の見込み日は最終交付日の全処方を読み、処方元別の見通しと幅は履歴全体を使う。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from homecare_testkit import connect, first_staff, old_row, patient
import pharmacy_directions
import pharmacy_expected as expected
import pharmacy_prescriptions as prescriptions
import pharmacy_previsit
from rx_testkit import historical, line


class ExpectedReads(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = connect(Path(directory) / "homecare.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.pid = patient(self.db, self.actor)["patient_id"]

    def issue(self, day, days, *, hospital="合成医院", kind="regular", pid=None):
        return historical(self.db, {"patient_id": pid or self.pid, "institution": hospital, "issued_on": day,
                                    "prescription_kind": kind, "lines": [{"drug_name": "合成薬", "days": days}]},
                          actor=self.actor)["prescription_id"]

    def test_only_latest_effective_day_is_decoded_across_all_sources(self):
        self.issue("2026-01-01", 14, hospital="合成旧医院")
        self.issue("2026-01-15", 14)
        longer = self.issue("2026-01-29", 28, hospital="合成別医院", kind="")
        shorter = self.issue("2026-01-29", 7)
        self.issue("2026-01-29", 90, kind="temporary")
        self.issue("2026-02-01", 90, kind="temporary")
        voided = self.issue("2026-02-02", 60)
        prescriptions.void(self.db, voided, "duplicate", "", expected_version=1, actor=self.actor)
        self.issue("2026-02-03", 90, pid=patient(self.db, self.actor, name="合成別人")["patient_id"])

        with patch.object(pharmacy_directions, "read_line", wraps=pharmacy_directions.read_line) as decode:
            self.assertEqual(expected.expected_next(self.db, self.pid), "2026-02-26")
        self.assertCountEqual([call.args[0]["prescription_id"] for call in decode.call_args_list], [longer, shorter])
        width = expected.expected_with_width(self.db, self.pid)
        self.assertEqual((width["expected"], width["pairs"], width["median_gap"]), ("2026-02-26", 2, 0))
        self.assertEqual({row["institution"]: row["expected"] for row in width["by_source"]},
                         {"合成旧医院": "2026-01-15", "合成医院": "2026-02-05", "合成別医院": "2026-02-26"})
        prescriptions.restore(self.db, voided, "合成の取消訂正", expected_version=2, actor=self.actor)
        self.assertEqual(expected.expected_next(self.db, self.pid), "2026-04-03")

    def test_unreadable_line_blocks_the_whole_day_unless_an_end_is_entered(self):
        self.issue("2026-01-01", 14)
        self.issue("2026-01-15", 7)
        rx = prescriptions.create(self.db, {"patient_id": self.pid, "issued_on": "2026-01-15",
                                            "institution": "合成別医院", "lines": [line(days=28)]}, actor=self.actor)
        self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?",
                        (rx["prescription_id"],))
        self.assertIsNone(pharmacy_previsit.sheet(self.db, self.pid)["expected_next"])
        self.db.execute("UPDATE pharmacy_prescription_lines SET ended_on='2026-02-01' WHERE prescription_id=?",
                        (rx["prescription_id"],))
        self.assertEqual(expected.expected_next(self.db, self.pid), "2026-02-02")

    def test_empty_or_uncountable_last_day_does_not_reuse_older_supply(self):
        self.assertIsNone(expected.expected_next(self.db, self.pid))
        self.issue("2026-01-01", 28)
        old_row(self.db, "pharmacy_prescriptions", patient_id=self.pid, issued_on="2026-01-07")
        self.assertIsNone(expected.expected_next(self.db, self.pid))
        self.issue("9999-12-31", 2)
        self.assertIsNone(expected.expected_next(self.db, self.pid))
