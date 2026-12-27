"""合成の投稿と添付ページで、状態の原文を開くときの出所と版を確かめる。"""
from contextlib import closing
import json
from types import SimpleNamespace

from extract_testkit import _hash, _message
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import local_chat_view
import mcs_view
import mcs_util
import original_source_keys
import patient_context_plan
import patient_context_refresh
import patient_state_sources as sources
import read_model
from test_ocr_original_sources import seeded


def test_only_the_current_enabled_ocr_page_can_be_opened(tmp_path, monkeypatch):
    store, key = seeded(tmp_path)
    cfg = {"attachment_ocr": {"enabled": True, "executable": "/synthetic/ocr"}}
    with closing(store):
        source = original_source_keys.source(store.db, 1, key)
        quote = source["body_text"]
        facts = patient_context_plan.source_facts(source, [
            dict(category="medication_management", text=quote, evidence=quote, subject="patient", details=[])],
            workday_id="synthetic", discovery="scan", found_at=345)
        monkeypatch.setattr(patient_context_refresh, "context_view_read", lambda *a, **kw: (
            dict(facts=facts, summary=[], coverage={}, as_of=400), {"status": "complete"}))
        view = SimpleNamespace(db=store.db, meta={"generated_at": 500})
        result = sources.reports(view, (1,), cfg=cfg)
        assert result["status"] == "partial"  # The parent chat still lacks an extraction.
        store.artifact_add("extract_v1", json.dumps({"patient_context": []}), project_id=1, message_id=10,
                           meta={"hash": _hash(store, 10), VERSION_KEY: CURRENT_VERSION})
        result = sources.reports(view, (1,), cfg=cfg)
        assert result["status"] == "ok"
        row, = result["items"]
        assert row["found_at"] == 345 and row["acquired_at"] == 1
        ref = row["source"]
        assert ref["kind"] == "attachment_ocr" and ref["message_id"] == 10
        assert sources.original(view, (1,), cfg=cfg, source=ref) == dict(body_text=quote, attachment_id=1, page=1)
        assert sources.original(view, (2,), cfg=cfg, source=ref) is None
        assert sources.original(view, (1,), cfg={}, source=ref) is None
        assert sources.original(view, (1,), cfg=cfg, source=dict(ref, page=2)) is None
        store.db.execute("UPDATE attachments SET state='withdrawn'")
        store.db.commit()
        assert sources.original(view, (1,), cfg=cfg, source=ref) is None
        assert not sources.reports(view, (1,), cfg=cfg)["items"]


def test_equal_post_text_does_not_make_a_later_revision_the_original(tmp_path, monkeypatch):
    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    path = str(tmp_path / "ledger.db")
    with closing(ledger.Ledger(path)) as store:
        store.ensure_patient(1)
        for revision, text in enumerate(("朝食は半量。", "朝食は全量。", "朝食は半量。"), 1):
            store.save_messages([_message(10, body=text, posted_at="2026-10-02T08:00:00+09:00", profession="看護師")])
            context = [dict(category="nutrition", text=text, evidence=text, subject="patient", details=[])]
            store.artifact_add("extract_v1", json.dumps(dict(patient_context=context)), project_id=1, message_id=10,
                               meta={"hash": _hash(store, 10), VERSION_KEY: CURRENT_VERSION})
            snap = ledger.publish_snapshot(path, str(tmp_path / "snapshots"))
            with closing(mcs_view.View(snap)) as view:
                row, = sources.reports(view, (1,), cfg={})["items"]
                post = local_chat_view.read(view, {1}, "evidence", 1, message_id=10)["message"]
                assert post["source_revision"] == row["source"]["revision"] == revision
                if revision == 1:
                    before, original = post["source_hash"], row["source"]
                if revision == 3:
                    assert post["source_hash"] == before
                    assert sources.original(view, (1,), cfg={}, source=original) is None
                    assert sources.original(view, (1,), cfg={}, source=row["source"])["body_text"] == text


def test_verification_reads_only_eligible_page_bodies_in_batches(tmp_path):
    with closing(ledger.Ledger(str(tmp_path / "ledger.db"))) as store:
        for project in [1, 2]:
            store.ensure_patient(project)
        for mid, project in [(1, 2), (2, 1), (3, 1), (4, 1), (5, 1)]:
            quote = f"朝食の報告{mid}"
            store.save_messages([_message(mid, body=quote, project_id=project)], project_id=project)
            context = [dict(category="nutrition", text=quote, evidence=quote, subject="patient", details=[])]
            store.artifact_add("extract_v1", json.dumps(dict(patient_context=context)), project_id=project,
                               message_id=mid, meta={"hash": _hash(store, mid), VERSION_KEY: CURRENT_VERSION})
        store.save_messages([_message(3, body="訂正後")], project_id=1)
        queries = []
        store.db.set_trace_callback(queries.append)
        page = read_model.read_model(store.db, "detail", excluded_project_ids={2}, limit=3)
        store.db.set_trace_callback(None)
        assert page["total"] == 4 and page["truncated"]
        assert [row["message_id"] for row in page["records"]] == [2, 3, 4]
        assert [bool(row["patient_context"]) for row in page["records"]] == [True, False, True]
        assert all("body_text" not in row for row in page["records"])
        batches = [q for q in queries if "content_hash, body_text FROM messages WHERE message_id IN" in q]
        assert len(batches) == 1 and "IN (2,3,4)" in batches[0]
        assert not any(q.startswith("SELECT body_text FROM messages WHERE project_id=") for q in queries)
        assert "朝食の報告" not in json.dumps(read_model.read_model(store.db, "aggregate"), ensure_ascii=False)
