"""Exercise the comparison CLI on isolated, synthetic SQLite snapshots."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import clinical_comparison as cli
import cloud_inference
import extraction_provenance as proof
import inference_baseline
import inference_dependency_loss
import inference_version
from ledger import Ledger
from mcs_contract import Message


class OfflineComparison(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.live = root / "source.db"
        self.path = root / "synthetic-private.db"
        self.ledger = Ledger(str(self.live))
        self.addCleanup(self.ledger.close)
        self.db = self.ledger.db
        self.body = "本人の体温は38.5℃ではなく、36.5℃です。"
        for n in (1, 2, 3, 4):
            self.ledger.ensure_patient(n)
            self.ledger.save_messages([Message(message_id=n, project_id=n, parent_id=None, sender_id=1,
                sender_name="PRIVATE-SYNTHETIC", sender_type="user", profession="", organization="",
                posted_at="2026-01-01T00:00:00+09:00", body_html=self.body, body_state="full",
                is_unread=False, reply_count=0)], project_id=n)
        with self.db:
            self.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=3")
            self.db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=4")

    def extract(self, n, value, contract=None, *, doc=None):
        binding = inference_dependency_loss.source_binding(self.db, n, n)
        content = json.dumps(doc if doc is not None else {"vitals": {"bt": value}, "summary": "PRIVATE-DOC"})
        model = contract["model"] if contract else "PRIVATE-MODEL"
        backend = contract["backend"] if contract else "local"
        meta = {inference_version.VERSION_KEY: inference_version.CURRENT_VERSION, "source_binding": binding,
                "hash": self.db.execute("SELECT content_hash FROM messages WHERE message_id=?", (n,)).fetchone()[0],
                "actual_model": model, "extract_version": 12, **(contract or {}),
                "provider_provenance": {"version": 1, "stage": "extract", "complete": True, "providers": [backend],
                                        "source_binding": binding, "result_hash": proof.provider_result_hash(content)}}
        return self.ledger.artifact_add("extract_llm", content, model=model, project_id=n, message_id=n, meta=meta)

    def archive(self, *, doc=None):
        old = self.extract(1, 36.5, doc=doc)
        with self.db:
            row = self.db.execute("DELETE FROM artifacts WHERE artifact_id=? RETURNING *", (old,)).fetchone()
            return inference_baseline.retain_tx(self.db, inference_baseline.EXTRACTION, 1, row)["artifact_id"]

    def publish(self):
        with closing(sqlite3.connect(self.path)) as copy:
            self.db.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
            copy.execute("INSERT INTO snapshot_meta(singleton,generation_id,generated_at) "
                         "VALUES(1,'SYNTHETIC-GENERATION',1800000000)")
            copy.commit()

    def test_read_only_comparison_local_cloud_and_private_output(self):
        self.archive()
        contract = cloud_inference.supported_cloud_contracts()[0]
        self.extract(1, 38.5)
        self.extract(2, 36.5, contract)
        self.extract(3, 38.5)
        self.extract(4, 38.5)
        self.publish()
        before = self.path.read_bytes()
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            self.assertEqual(cli.main(["--snapshot", str(self.path)]), 0)
        self.assertEqual(error.getvalue(), "")
        result = json.loads(output.getvalue())
        self.assertEqual(result["coverage"], {"eligible": 2, "reviewed": 2, "paired": 1, "no_baseline": 1,
                         "messages_with_differences": 1, "no_assessable_claims": 0})
        self.assertEqual(result["routes"]["local"]["vitals.bt.correction"], 1)
        self.assertEqual(result["routes"][contract["backend"]]["vitals.bt.supported"], 1)
        self.assertEqual(result["changed_attributes"], {"vitals.bt": 1})
        for fragment in ("PRIVATE", "SYNTHETIC", "38.5", "36.5", "message_id", "project_id", "hash", "体温"):
            self.assertNotIn(fragment, json.dumps(result, ensure_ascii=False))
        self.assertEqual(cli.evaluate(self.path, since="2026-01-02")["coverage"]["eligible"], 0)
        self.assertEqual(self.path.read_bytes(), before)

    def test_late_retraction_excludes_only_that_vital_from_both_backends_supported_counts(self):
        body = "体温36.5℃。脈拍72回/分。先ほどの体温は誤りです。"
        with self.db:
            self.db.execute("UPDATE messages SET body_text=? WHERE message_id IN (1,2)", (body,))
        contract = cloud_inference.supported_cloud_contracts()[0]
        for n, route in ((1, None), (2, contract)):
            self.extract(n, None, route, doc={"vitals": {"bt": 36.5, "hr": 72}})
        self.publish()
        report = cli.evaluate(self.path)
        for route in ("local", contract["backend"]):
            self.assertEqual(report["routes"][route], {"messages": 1, "vitals.bt.hold": 1, "vitals.hr.supported": 1})
        self.assertEqual(report["reasons"]["vitals.possible_correction"], 2)

    def test_awaited_quote_cannot_support_a_stored_reading_or_hide_an_independent_one(self):
        quote = "「本人の体温36.5℃、記載は誤りです」との報告を待っています。"
        contract = cloud_inference.supported_cloud_contracts()[0]
        with self.db:
            self.db.executemany("UPDATE messages SET body_text=? WHERE message_id=?",
                                [(quote, 1), ("本人の体温36.5℃。" + quote, 2)])
        self.archive()
        self.extract(1, 36.5)
        self.extract(2, 36.5, contract)
        self.publish()
        before = self.path.read_bytes()
        report = cli.evaluate(self.path)
        self.assertEqual(report["coverage"]["paired"], 1)
        self.assertEqual(report["routes"]["local"], {"messages": 1, "vitals.bt.hold": 1})
        self.assertEqual(report["routes"][contract["backend"]], {"messages": 1, "vitals.bt.supported": 1})
        self.assertEqual(report["differences"], {})
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_stale_or_modified_results_are_never_successfully_paired(self):
        archived = self.archive()
        self.extract(1, 38.5)
        current = self.extract(2, 36.5)
        with self.db:
            self.db.execute("UPDATE artifacts SET content='{}' WHERE artifact_id IN (?,?)", (archived, current))
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["coverage"]["unverified_current"], 1)
        self.assertEqual(result["coverage"]["unverified_baseline"], 1)
        self.assertEqual(result["coverage"]["paired"], 0)
        self.assertEqual(result["differences"], {})

    def test_identical_unbound_claim_is_not_a_confirmed_difference(self):
        doc = {"symptoms": [{"text": "発熱", "status": "ongoing"}]}
        self.archive(doc=doc)
        self.extract(1, None, doc=doc)
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["coverage"]["paired"], 1)
        self.assertNotIn("messages_with_differences", result["coverage"])
        self.assertEqual(result["differences"], {"symptoms.unbound": 1})
        self.assertEqual(result["changed_attributes"], {})

    def test_ambiguous_pair_alone_does_not_count_as_a_changed_message(self):
        with self.db:
            self.db.execute("UPDATE messages SET body_text='本人に咳があります。' WHERE message_id=1")
        claim = {"text": "咳", "evidence": "本人に咳があります。"}
        # The combined new item may hold either old one, so which one is gone cannot be told.
        self.archive(doc={"symptoms": [dict(claim, status="ongoing"), dict(claim, severity="軽度")]})
        self.extract(1, None, doc={"symptoms": [dict(claim, status="ongoing", severity="軽度"),
                                                dict(claim, status="new")]})
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["coverage"]["paired"], 1)
        self.assertNotIn("messages_with_differences", result["coverage"])
        self.assertEqual(result["differences"], {"symptoms.ambiguous": 1})

    def test_item_that_no_candidate_retains_counts_as_a_changed_message(self):
        with self.db:
            self.db.execute("UPDATE messages SET body_text='本人に咳があります。' WHERE message_id=1")
        claim = {"text": "咳", "evidence": "本人に咳があります。"}
        self.archive(doc={"symptoms": [dict(claim, status="ongoing")]})
        self.extract(1, None, doc={"symptoms": [claim, dict(claim, status="new")]})
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["coverage"]["messages_with_differences"], 1)
        self.assertEqual(result["differences"], {"symptoms.unretained": 1})
        self.assertEqual(result["changed_attributes"], {})

    def test_merged_duplicate_is_not_a_changed_message_but_a_lost_item_is(self):
        body = "本人に咳があります。本人に発熱があります。"
        with self.db:
            self.db.execute("UPDATE messages SET body_text=? WHERE message_id=1", (body,))
        cough = {"text": "咳", "evidence": "本人に咳があります。", "status": "ongoing"}
        fever = {"text": "発熱", "evidence": "本人に発熱があります。", "status": "ongoing"}
        self.archive(doc={"symptoms": [cough, cough, fever]})
        for kept, changed, expected in (
                ([cough, fever], 0, {"symptoms.duplicate": 1}),
                ([cough], 1, {"symptoms.duplicate": 1, "symptoms.missing": 1})):
            with self.subTest(expected=expected):
                self.extract(1, None, doc={"symptoms": kept})
                self.path.unlink(missing_ok=True)
                self.publish()
                result = cli.evaluate(self.path)
                self.assertEqual(result["coverage"]["paired"], 1)
                self.assertEqual(result["coverage"].get("messages_with_differences", 0), changed)
                self.assertEqual(result["differences"], expected)

    def test_unbound_claim_and_several_confirmed_changes_count_one_message(self):
        doc = {"symptoms": [{"text": "発熱"}]}
        self.archive(doc={**doc, "vitals": {"bt": 38.5, "hr": 80}})
        self.extract(1, None, doc={**doc, "vitals": {"bt": 36.5}})
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["coverage"]["paired"], 1)
        self.assertEqual(result["coverage"]["messages_with_differences"], 1)
        self.assertEqual(result["differences"], {"symptoms.unbound": 1, "vitals.changed": 1, "vitals.missing": 1})
        self.assertEqual(result["changed_attributes"], {"vitals.bt": 1, "vitals.hr": 1})

    def test_unreadable_older_assertions_do_not_hide_current_review(self):
        self.archive(doc={"meds": "PRIVATE"})
        self.extract(1, 38.5)
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["coverage"]["unverified_baseline"], 1)
        self.assertEqual(result["coverage"]["paired"], 0)
        self.assertEqual(result["routes"]["local"]["vitals.bt.correction"], 1)

    def test_current_shape_failure_is_not_attributed_to_an_old_result(self):
        self.archive()
        self.extract(1, None, doc={"meds": "PRIVATE"})
        self.extract(2, None, doc={})
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["coverage"], {"eligible": 2, "unreadable": 1, "reviewed": 1, "paired": 0,
                         "no_baseline": 1, "no_assessable_claims": 1})
        self.assertEqual(result["routes"]["local"]["vitals.bt.missing"], 1)

    def test_omission_cue_is_visible_even_when_no_claim_was_extracted(self):
        with self.db:
            self.db.execute("UPDATE messages SET body_text='本人は合成薬Aを中止しました。合成薬Bも中止。' WHERE message_id=1")
        self.extract(1, None, doc={})
        self.publish()
        result = cli.evaluate(self.path)
        self.assertEqual(result["uncovered_cues"]["rx_change"], 1)
        self.assertEqual(result["coverage"]["no_assessable_claims"], 1)
        self.assertEqual(result["coverage"]["no_output"], 1)
        self.assertEqual(result["routes"]["local"], {"messages": 1})

    def test_cross_revision_duplicate_json_and_missing_outputs_are_not_matches(self):
        self.extract(1, 38.5)
        with self.db:
            self.db.execute("UPDATE messages SET sender_name='SYNTHETIC-CHANGED' WHERE message_id=1")
        self.publish()
        counts = cli.evaluate(self.path)["coverage"]
        self.assertEqual((counts["unverified_current"], counts["no_output"], counts["reviewed"]), (1, 1, 0))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""UPDATE artifacts SET content='{"vitals":{},"vitals":{}}' WHERE kind='extract_llm'""")
            db.execute("UPDATE messages SET sender_name='PRIVATE-SYNTHETIC' WHERE message_id=1")
            db.commit()
        self.assertEqual(cli.evaluate(self.path)["coverage"]["unverified_current"], 1)

    def test_cli_rejects_live_database_and_does_not_echo_invalid_arguments(self):
        for args in ([], ["--snapshot", str(self.live)], ["--snapshot", str(self.path)],
                     ["--snapshot", str(self.live), "--unknown", "SYNTHETIC"]):
            output, error = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                self.assertEqual(cli.main(args), 2)
            self.assertEqual((output.getvalue(), error.getvalue()), ("", "clinical_comparison_failed\n"))
        self.assertFalse(self.path.exists())
