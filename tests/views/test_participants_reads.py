"""The participant list reads this room's posters without building patient evidence."""

from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import mcs_util
import mcs_view
from patient_context import extract_context
import patient_context_view as pcv
import snapshots


class ParticipantsReadsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        source, snapshot = root / "ledger.db", root / "snapshot.db"
        with closing(ledger.Ledger(str(source))) as store:
            store.ensure_patient(11)
            store.ensure_patient(22)
            with store.db as db:
                db.executemany(
                    "INSERT INTO messages(message_id,project_id,sender_name,profession,organization,posted_at,"
                    "body_state) VALUES(?,?,?,'看護師','合成事業所',?,?)",
                    [(1, 11, "合成甲", "2026-10-01", "full"), (2, 11, "合成甲", "2026-10-02", "full"),
                     (3, 11, "合成乙", "2026-10-03", "deleted"), (4, 22, "合成丙", "2026-10-04", "full")])
                body, digest = "事業者名：合成別事業所", "a" * 64
                db.execute("UPDATE messages SET body_text=?,content_hash=? WHERE message_id=1", (body, digest))
            store.artifact_add("extract_v1", json.dumps({"patient_context": extract_context(body)}),
                               project_id=11, message_id=1, meta={VERSION_KEY: CURRENT_VERSION, "hash": digest})
            snapshots._prepare_snapshot(str(source), str(snapshot), None)
        cls.view = cls.enterClassContext(closing(mcs_view.View(snapshot)))

    def test_participants_skip_evidence_but_discrepancies_require_it(self):
        with patch.object(mcs_util, "load_config", return_value={}) as config, \
                patch.object(pcv, "evidence", wraps=pcv.evidence) as evidence:
            page = self.view.read("patient_context", project=11, view="participants")
            config.assert_called_once_with()
            evidence.assert_not_called()
            self.assertEqual(page, {
                "snapshot": self.view.meta, "warnings": mcs_view.WARNINGS,
                "view": "participants", "project_id": 11, "roles": ["nurse"],
                "items": [{"name": "合成甲", "profession": "看護師", "organization": "合成事業所",
                           "sender_id": None, "messages": 2, "first_seen": "2026-10-01",
                           "last_seen": "2026-10-02", "last_message_id": 2}]})

            # The other view needs both the written provider and this room's posting organizations.
            diff = self.view.read("patient_context", project=11, view="discrepancies")
            evidence.assert_called_once_with(self.view.db, 11, cfg={})
            self.assertEqual([(item["kind"], item["records"][0]["message_id"]) for item in diff["items"]],
                             [("provider_not_posting", 1)])

    def test_scope_and_config_checked_before_listing_posters(self):
        with patch.object(mcs_util, "load_config", side_effect=ValueError("config_unavailable")) as config, \
                patch.object(pcv, "participants", wraps=pcv.participants) as participants:
            with self.assertRaisesRegex(ValueError, "project_required"):
                self.view.read("patient_context", project=True, view="participants")
            with self.assertRaisesRegex(ValueError, "bad_channel"):
                self.view.read("patient_context", project=11, view="participants", channel_projects=(11, 22))
            config.assert_not_called()
            with self.assertRaisesRegex(ValueError, "config_unavailable"):
                self.view.read("patient_context", project=11, view="participants")
            participants.assert_not_called()
