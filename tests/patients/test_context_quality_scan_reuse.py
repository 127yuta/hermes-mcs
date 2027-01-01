"""Summary quality checks share scans only for matching inputs in one read."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cloud_inference
from inference_version import CURRENT_VERSION, VERSION_KEY
from ledger import Ledger
from mcs_contract import Message
import patient_context_plan as plan
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import patient_context_selection as selection


def _seed(led, count, route):
    led.ensure_patient(1)
    led.save_messages([Message(message_id=mid, project_id=1, parent_id=None, sender_id=1,
        sender_name="合成", sender_type="user", profession="", organization="",
        posted_at="2026-10-10T01:00:00+09:00", body_html=f"完全合成の記録{mid}。",
        body_state="full", is_unread=False, reply_count=0) for mid in range(1, count + 1)])
    for source in sources._snapshot(led.db, 1, {}, route=route)["sources"]:
        mid, body = source["message_id"], source["body_text"]
        item = dict(category="nutrition", text=body, evidence=body, subject="patient", details=[])
        facts = plan.source_facts(source, [item], workday_id="day", discovery="scan", found_at=1)
        occurrence = sources._source_occurrence(led.db, 1, source)
        marker = dict(source_occurrence_version=1, source_occurrence=occurrence)
        meta = {VERSION_KEY: CURRENT_VERSION, "source_sig": state._source_sig(source), "source_key": mid,
                "contract": route["contract"], "model": "synthetic",
                "provenance": {"backend": "local", "model": "synthetic", "profile": None}}
        led.artifact_add(state.CHUNK, json.dumps(dict(chunk_span=[0, len(body)], part=0, parts=1, facts=facts)),
            project_id=1, message_id=mid, model="synthetic", meta=dict(meta, **marker,
                source_binding=occurrence["source_binding"], chunk_key=state._digest(["chunk", mid]),
                unit_key=state._digest(["unit", mid])))
        led.artifact_add(state.SCAN, json.dumps(dict(complete=True, audited=False, cursor=1, **marker)),
            project_id=1, message_id=mid, model="synthetic", meta=meta)


class QualityScanReuse(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.led = Ledger(str(Path(folder) / "synthetic.db"))
        self.addCleanup(self.led.close)
        self.db = self.led.db
        self.route = dict(contract=state._contract(), local_model="synthetic", local_model_pinned=True, provider=None)
        _seed(self.led, 3, self.route)
        self.keys = [1, 2, 3]
        self.snap = sources._snapshot(self.db, 1, {}, route=self.route, source_keys=self.keys)
        self.assessment = state._quality_assessment(state._receipt_policies({})[0][0])

    def test_capture_shares_one_scan_and_next_capture_rechecks_rejection(self):
        facts, _, view = sources._all_facts(self.db, 1, self.snap, "day", projected=True, cfg={})
        summary = [dict(text=selection.summary_text(facts[0]), fact_ids=[facts[0]["id"]])]

        def capture(**kwargs):
            return sources._quality_capture(self.db, 1, {}, "day", summary, self.assessment, view,
                                            route=self.route, source_keys=self.keys, **kwargs)

        self.db.execute("BEGIN")
        with sources._scan_read_owner(self.db, 1) as proof_for:
            expected = capture(read_proof=proof_for(self.snap, {}))
        self.assertEqual(len(expected["facts"]), 3)
        with patch.object(sources, "_current_scans_snapshot", wraps=sources._current_scans_snapshot) as scans:
            self.assertEqual(capture(), expected)
            self.assertEqual(scans.call_count, 1)
        identity = sources._source_quality_capture(self.db, 1, {}, 2, self.assessment, route=self.route)["identity"]
        self.db.rollback()
        self.led.artifact_add(state._quality_kind(state.QUALITY_FAIL, identity), "{}", project_id=1,
            meta={VERSION_KEY: CURRENT_VERSION, "input_key": identity["input_key"], "candidate_key": identity["candidate_key"]})
        self.db.execute("BEGIN")
        with self.assertRaisesRegex(ValueError, "patient_summary_quality_source_incomplete"):
            capture()
        self.assertTrue(self.db.in_transaction)

    def test_scope_aliases_retain_all_keys_and_distinct_route_checks(self):
        provider = {"backend": "synthetic"}
        self.led.artifact_add(state.QUALITY_FAIL, "{}", project_id=1, meta={VERSION_KEY: CURRENT_VERSION})
        self.db.execute("BEGIN")
        expected = []
        for route in (self.route, dict(self.route, provider=provider)):
            for scope in (self.keys, None):
                snap = sources._snapshot(self.db, 1, {}, route=route, source_keys=scope)
                expected.append(sources._summary_quality_input_facts(self.db, 1, {}, snap, "day")[3])
        self.assertEqual(len(set(expected)), 4)
        self.assertNotIn(None, expected)
        with patch.object(cloud_inference, "cloud_provider_contract_keyless", return_value=provider), \
                patch.object(sources, "_current_scans_snapshot", wraps=sources._current_scans_snapshot) as scans:
            result = sources._summary_quality_input_keys(self.db, 1, {}, self.snap, "day")
            self.assertEqual(result[3], tuple(expected))
            self.assertEqual([call.args[3]["provider"] for call in scans.call_args_list], [None, provider])
        self.assertTrue(self.db.in_transaction)
