"""Check one-pass cohort selection and legacy generation holds on a synthetic queue."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cloud_policy
import inference_version as version
from ledger import Ledger
import semantic_due_selection as queue
import semantic_runtime as runtime


class SemanticQueueEfficiency(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ledger = Ledger(str(Path(temp.name) / "synthetic.db"))
        self.addCleanup(self.ledger.close)
        self.ledger.ensure_patient(1)
        self.payloads = {}
        for mid in range(1, 15):
            payload = {version.VERSION_KEY: version.CURRENT_VERSION, "eligible": mid >= 4, "targets": [mid]}
            if mid == 13:
                payload["generation"] = "explicit"
            job = self.ledger.job_add(queue.JOB_KIND, 1, mid, payload=payload)
            self.payloads[job] = payload
        self.qc = self.ledger.job_add(queue.QC_JOB_KIND, 1, 21, payload={version.VERSION_KEY: version.CURRENT_VERSION})
        with self.ledger.db:
            self.ledger.db.execute("UPDATE fetch_jobs SET updated_at=job_id")

    def select(self, lane, holds=None):
        with patch.object(runtime, "parse_payload", wraps=runtime.parse_payload) as parse, \
                patch.object(runtime, "payload_generation", wraps=runtime.payload_generation) as generation:
            if lane == "cloud":
                with patch.object(cloud_policy, "history_selection_check", return_value=nullcontext(lambda *_: 1)), \
                        patch.object(cloud_policy, "history_target_ready", return_value=True), \
                        patch.object(queue, "_cloud_selection_identity", return_value="synthetic"):
                    batch = queue._cloud_selection_page(self.ledger.db, (queue.JOB_KIND,), 1,
                        {"project_ids": None, "exclude_project_ids": [], "max_concurrency": 1}, None, (), None, None)
            else:
                batch = queue._select_due_class(self.ledger, lane, (queue.JOB_KIND, queue.QC_JOB_KIND),
                                                True, 1, holds or {}, False)
        seen = [call.args[0]["job_id"] for call in parse.call_args_list]
        self.assertEqual(len(set(seen)), len(seen))
        self.assertNotIn(self.qc, seen)
        return [[row["job_id"] for row in rows] for rows in batch[:4]], generation.call_count, seen

    def test_local_and_cloud_classify_once_without_disturbing_priority_or_qc_share(self):
        with patch.dict(queue._BACKLOG_TURN, since_qc=0):
            for lane in ("cloud", "backlog", "realtime"):
                with self.subTest(lane=lane):
                    groups, digests, seen = self.select(lane)
                    if lane == "realtime":
                        ids = list(range(14, 5, -1))
                        self.assertEqual(groups, [ids, [], ids, []])
                    else:
                        ids = list(range(1, 10))
                        qc = [self.qc] if lane == "backlog" else []
                        self.assertEqual(groups, [ids[:3] + qc + ids[3:], qc, ids[3:], ids[:3]])
                    self.assertEqual((digests, seen), (0, ids))

    def test_current_legacy_and_changed_holds_leave_a_full_realtime_window(self):
        holds = {"14": {"g": runtime.payload_generation(self.payloads[14])},
                 "13": {"g": "explicit"}, "12": {"g": "old-generation"}}
        groups, digests, seen = self.select("realtime", holds)
        ids = list(range(12, 3, -1))
        self.assertEqual(groups, [ids, [], ids, []])
        self.assertEqual((digests, seen), (2, [14, *ids]))
