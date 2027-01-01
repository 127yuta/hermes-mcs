"""Follow original posts and attachment arrivals across local resident restarts."""
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import context_local_recovery_support as support

ORIGINAL = "合成甲薬の服用は朝です。"
ADDED = "合成乙薬の服用は昼です。"
EDITED = "合成甲薬の服用は夜です。"
OTHER = "合成丙薬の服用は夕方です。"
OLD = "合成の旧居は平屋です。"
NEW = "合成の現居は集合住宅です。"
PAGE = "合成の添付では居室は二階です。"
NOTICE = "合成の事務連絡です。"
BOTH = (1, 2)
MEDICATIONS = {ORIGINAL: "合成甲薬", EDITED: "合成甲薬", ADDED: "合成乙薬", OTHER: "合成丙薬"}
IDLE = {"A": False, "B": False, "C": False}


def _chart(ledger, karte, body):
    from mcs_contract import UnreadPatient
    ledger.save_patient(UnreadPatient(1, "patient", "synthetic", "", "", "", fetch_state="complete", karte_id=karte))
    ledger.karte_summary_store(1, karte, {"comment": body, "updated_at": "2026-10-16T09:00:00+09:00"})


def medicines(ledger, cfg):
    """Specialize only the disposable HTTP server's synthetic scan answers."""
    import scan_wire_testkit as wire
    answer = wire.whole_chunk_answer

    def scan(payload):
        text = wire.scan_text(payload)
        if text in MEDICATIONS:
            return wire.scan_answer(payload, [{"category": "medication_management", "subject": "patient",
                "text": text, "details": [{"key": "drug_name", "value": MEDICATIONS[text]}]}])
        return answer(payload)

    wire.whole_chunk_answer = scan


def initial_chart(ledger, cfg):
    medicines(ledger, cfg)
    _chart(ledger, 10, OLD)


def changed(ledger, cfg):
    import patient_context_view
    medicines(ledger, cfg)
    # The reader must withdraw the previous summary even before the worker runs.
    evidence = patient_context_view.evidence(ledger.db, 1, cfg=cfg)
    assert not evidence["summary"] and not evidence["context_facts"]


def switch_chart(ledger, cfg):
    _chart(ledger, 20, NEW)
    changed(ledger, cfg)


def no_facts(ledger, cfg):
    import scan_wire_testkit
    scan_wire_testkit.whole_chunk_answer = lambda payload: {"new": []}


def incomplete(ledger, cfg):
    with ledger.db:
        ledger.db.execute("UPDATE patients SET fetch_state='incomplete', history_floor=NULL WHERE project_id=1")


def _counts(root, pid):
    with closing(sqlite3.connect(root / "ledger.db")) as db:
        return tuple(db.execute("SELECT count(*) FROM artifacts WHERE project_id=? AND kind=?",
                                (pid, kind)).fetchone()[0] for kind in ("patient_context_v1", "patient_context_generation_v1"))


def enable_ocr(ledger, cfg):
    cfg["attachment_ocr"] = {"enabled": True, "executable": "/synthetic/ocr"}
    Path("config.json").write_text(json.dumps(cfg))


def missing_file(ledger, cfg):
    from mcs_contract import Attachment, Message
    enable_ocr(ledger, cfg)
    ledger.save_messages([Message(11, 1, None, 1, "synthetic", "user", "", "",
        "2026-10-17T08:00:00+09:00", "", "full", False, 0,
        attachments=[Attachment("synthetic", "page.pdf", "")], files_present=True)])


def receive_file(ledger, cfg):
    import attachment_ocr as ocr
    import attachment_inference
    import cloud_backlog_pool
    import extract_llm
    import writer_lock
    from unittest.mock import patch

    enable_ocr(ledger, cfg)
    aid, = ledger.db.execute("SELECT attachment_id FROM attachments WHERE message_id=11").fetchone()
    root = Path.cwd()
    path = root / "page.pdf"
    blob = b"%PDF-synthetic"
    path.write_bytes(blob)
    digest = hashlib.sha256(blob).hexdigest()
    ledger.attachment_saved(aid, str(path), len(blob), digest)
    source = ocr._source(ledger.db, aid)
    pages = [{"page": 1, "engine": "pdf_text", "text": PAGE, "text_hash": ocr._hash(PAGE)}]
    doc = dict(schema=ocr.SCHEMA, runtime_contract=ocr.RUNTIME_CONTRACT,
               engine="yomitoku", engine_version=ocr.ENGINE_VERSION, state="complete",
               attachment_id=aid, input_sha256=digest, input_bytes=len(blob),
               input_occurrence=ocr.OcrScan().binding(ledger.db, source), pages=pages,
               text_hash=ocr._hash(json.dumps(pages, ensure_ascii=False, sort_keys=True)))
    # The OCR page is a synthetic original. Its extraction and the summary use the HTTP worker.
    saved = ocr._settle(ledger, source, doc, root, writer_lock.updater_state(), cfg["attachment_ocr"])
    assert saved
    with patch.object(cloud_backlog_pool, "memory_headroom", return_value=1 << 30), patch.object(
            extract_llm, "disk_free_mb", return_value=100_000):
        result = attachment_inference.run_pending(ledger, cfg, stage="local")
        assert result["done"] == 1


class LocalContextDay(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def visit(self, t, *, hook=None, scans=(), summaries=0, extracted=0, attachment=False,
              waiting=False, **options):
        result = support.run_step(self.root, t, hook=f"test_context_local_day.{hook.__name__}" if hook else None,
                                  passes=12, **options)
        outcomes = result["outcomes"]
        self.assertTrue(outcomes)
        for outcome in outcomes:
            self.assertIsNone(outcome.get("generation_reason"))
        calls = Counter(result["calls"])
        self.assertEqual(result["done"], extracted)
        self.assertEqual(calls["extract"], extracted + int(attachment))
        self.assertEqual(calls["B"], len(scans))
        self.assertCountEqual(result["scans"], [hashlib.sha256(text.encode()).hexdigest() for text in scans])
        self.assertEqual(calls["A"], summaries)
        self.assertEqual(calls["QA"], 0)
        if extracted or scans or summaries:
            self.assertGreater(calls["probe"], 0)
            self.assertEqual(bool(calls["slots"]), not options.get("admission"))
        else:
            self.assertFalse(calls)
        for outcome in outcomes[:-1]:
            self.assertEqual((outcome["status"], outcome.get("reason")), ("progressed", None))
        if options.get("fault"):
            final = ("failed", "patient_context_incomplete_response")
            self.assertEqual(outcomes[-1]["lane"], "B")
        else:
            final = (("deferred", "patient_context_waiting") if waiting else
                     ("complete", "patient_context_nothing_due"))
            self.assertEqual(sum(o.get("lane") == "C" for o in outcomes), len(scans))
        self.assertEqual((outcomes[-1]["status"], outcomes[-1].get("reason")), final)
        return result["patients"]

    def published(self, patients, pid, slots, expected, *, empty=0, excluded=0, no_facts=False):
        patient = patients[str(pid)]
        coverage, view = patient["coverage"], patient["view"]
        self.assertEqual(patient["pending"], IDLE)
        self.assertFalse(patient["progress"].get("failure") or patient["progress"].get("held"))
        self.assertTrue(coverage["complete"] and coverage["publication_eligible"])
        self.assertEqual(coverage["summary"], {"current": True, "published": True})
        sources = coverage["sources"]
        useful = len(expected) + int(no_facts)
        self.assertEqual(coverage["status"], "complete" if useful else "empty")
        self.assertEqual((sources["total"], sources["observed_empty"], sources["excluded"]),
                         (useful + empty + excluded, empty, excluded))
        for field in ("eligible", "scanned", "audited"):
            self.assertEqual(sources[field], useful)
        self.assertEqual(_counts(self.root, pid), (1, slots))
        self.assertIsNotNone(view)
        self.assertEqual(view["coverage"]["unreflected"], 0)
        self.assertFalse(view["coverage"]["partial"])
        self.assertFalse(view["historical_facts"])
        facts = {f["id"]: f for f in view["facts"]}
        self.assertEqual(len(facts), len(view["facts"]))
        self.assertEqual(len(facts), len(expected))
        self.assertEqual(len(view["summary"]), len(expected))
        cited = set()
        for sentence in view["summary"]:
            fid, = sentence["fact_ids"]
            fact = facts[fid]
            cited.add(fid)
            self.assertTrue(fact["project_id"] == pid)
            self.assertTrue(sentence["text"] == fact["quote"])
            self.assertTrue(expected.get(fact["message_id"]) == fact["quote"])
            if fact["message_id"]:
                self.assertEqual(fact["source"], "chat")
                self.assertEqual(fact["category"], "medication_management")
                self.assertTrue([d["value"] for d in fact["details"] if d["key"] == "drug_name"]
                                == [MEDICATIONS[fact["quote"]]])
            else:
                self.assertEqual(fact["source"], "attachment_ocr" if fact["quote"] == PAGE else "karte_summary")
        self.assertTrue(cited == set(facts))
        self.assertTrue({f["message_id"] for f in facts.values()} == set(expected))

    def unpublished(self, patients, status, *, summary_due=False):
        patient = patients["1"]
        self.assertEqual(patient["pending"], {**IDLE, "A": summary_due})
        self.assertEqual(patient["coverage"]["status"], status)
        self.assertFalse(patient["coverage"]["complete"])
        self.assertFalse(patient["coverage"]["publication_eligible"])
        self.assertFalse(patient["coverage"]["summary"]["published"])
        self.assertTrue(patient["view"] is None)
        self.assertEqual(_counts(self.root, 1), (0, 0))

    def test_same_ledger_through_edit_deletion_chart_switch_and_restart(self):
        def check(step, t, slots, expected, *, excluded=0, hook=medicines, **options):
            with self.subTest(step=step):
                patients = self.visit(t, pids=BOTH, hook=hook, **options)
                self.published(patients, 1, slots, expected, excluded=excluded)
                self.published(patients, 2, 1, {21: OTHER})

        first = [(1, 11, ORIGINAL), (2, 21, OTHER)]
        check("initial", 0, 1, {0: OLD, 11: ORIGINAL}, posts=first, hook=initial_chart,
              scans=(ORIGINAL, OTHER, OLD), extracted=2, summaries=2)
        # Use the exact same post timestamp. Each subsequent change is >3h later.
        check("reimport", 0, 1, {0: OLD, 11: ORIGINAL}, posts=first)
        check("addition", 10900, 2, {0: OLD, 11: ORIGINAL, 12: ADDED}, posts=[(1, 12, ADDED)],
              scans=(ADDED,), extracted=1, summaries=1)
        check("edit", 21800, 3, {0: OLD, 11: EDITED, 12: ADDED}, posts=[(1, 11, EDITED)],
              hook=changed, scans=(EDITED,), extracted=1, summaries=1)
        check("deletion", 32700, 4, {0: OLD, 12: ADDED}, posts=[(1, 11, "", "deleted")],
              hook=changed, excluded=1, summaries=1)
        # Switch charts the next day after four generations. The chart changes the chat's binding.
        check("switch", 60000, 5, {0: NEW, 12: ADDED}, hook=switch_chart, excluded=1,
              scans=(ADDED, NEW), summaries=1)
        check("restart", 60100, 5, {0: NEW, 12: ADDED}, excluded=1)

    def test_incomplete_fetch_cannot_publish_empty_checkpoint(self):
        patients = self.visit(360, posts=[(1, 11, "")], hook=incomplete, waiting=True)
        self.unpublished(patients, "acquisition_incomplete", summary_due=True)
        patients = self.visit(420, posts=[(1, 11, "")])
        self.published(patients, 1, 0, {}, empty=1)
        self.published(self.visit(480), 1, 0, {}, empty=1)

    def test_late_attachment_is_an_independent_original(self):
        patients = self.visit(900, posts=[(1, 11, "")], hook=missing_file, waiting=True)
        self.unpublished(patients, "attachment_extraction_pending", summary_due=True)
        self.assertEqual(patients["1"]["coverage"]["attachments"]["pending"], 1)
        patients = self.visit(1200, hook=receive_file, attachment=True, scans=(PAGE,), summaries=1)
        self.assertEqual(patients["1"]["coverage"]["attachments"]["ocr_complete"], 1)
        self.published(patients, 1, 1, {0: PAGE}, empty=1)
        self.published(self.visit(1300, hook=enable_ocr), 1, 1, {0: PAGE}, empty=1)

    def test_no_applicable_facts_still_requires_a_scan(self):
        patients = self.visit(3000, posts=[(1, 11, NOTICE)], hook=no_facts, scans=(NOTICE,),
                              extracted=1, admission=True, semantic="off")
        self.published(patients, 1, 0, {}, no_facts=True)
        self.published(self.visit(3100, admission=True, semantic="off"), 1, 0, {}, no_facts=True)

    def test_held_scan_does_not_block_another_patient(self):
        for attempt, t in enumerate((1800, 2401, 3602, 6003, 10804)):
            patients = self.visit(t, posts=[] if attempt else [(1, 11, ORIGINAL)],
                                  fault=("B", 500), scans=(ORIGINAL,), extracted=int(attempt == 0))
            self.unpublished(patients, "held" if attempt == 4 else "failed")
        patients = self.visit(10805, pids=BOTH, hook=medicines, posts=[(2, 21, OTHER)],
                              waiting=True, scans=(OTHER,), extracted=1, summaries=1)
        self.unpublished(patients, "held")
        self.published(patients, 2, 1, {21: OTHER})
        again = self.visit(10806, pids=BOTH, waiting=True)
        self.unpublished(again, "held")
        self.published(again, 2, 1, {21: OTHER})


if __name__ == "__main__":
    if os.environ.get("MCS_TEST_SANDBOX") != "1":
        raise SystemExit("Use scripts/run_tests.sh --synthetic-benchmark")
    unittest.main()
