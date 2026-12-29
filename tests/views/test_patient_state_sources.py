"""合成の固定資料を再表示しても、引用時点は取得時点に置き換わらない。"""
from contextlib import closing
import json

from extract_testkit import _hash, _message
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import mcs_view
import patient_state_sources


def test_scoped_publication_keeps_source_time_and_reuses_only_the_same_generation(tmp_path):
    path = str(tmp_path / "ledger.db")
    with closing(ledger.Ledger(path)) as store:
        store.ensure_patient(1)
        for mid, text in ((1, "先月の記録では朝食は半量。"), (2, "本日、朝食は全量。")):
            store.save_messages([_message(mid, body=text, posted_at="2026-10-15T08:00:00+09:00", profession="看護師")])
            context = [dict(category="nutrition", text=text, evidence=text, subject="patient", details=[])]
            store.artifact_add("extract_v1", json.dumps(dict(patient_context=context)), project_id=1, message_id=mid,
                               meta={"hash": _hash(store, mid), VERSION_KEY: CURRENT_VERSION})
        snapshot = ledger.publish_snapshot(path, str(tmp_path / "snapshots"))
    with closing(mcs_view.View(snapshot)) as view:
        counts = []
        for _ in range(2):
            queries = []
            view.db.set_trace_callback(queries.append)
            data = patient_state_sources.reports(view, (1,), cfg={})
            view.db.set_trace_callback(None)
            counts.append(len(queries))
            assert data["status"] == "partial" and len(data["items"]) == 2
            quoted = next(r for r in data["items"] if r["source"]["message_id"] == 1)
            assert quoted["observed_text"] == "先月" and quoted["observed_day"] is None
            assert quoted["recorded_at"] and quoted["acquired_at"]
            original = patient_state_sources.original(view, (1,), cfg={}, source=quoted["source"])
            assert original["body_text"] == quoted["text"]
            assert patient_state_sources.original(view, (2,), cfg={}, source=quoted["source"]) is None
        assert counts[1] < counts[0]
