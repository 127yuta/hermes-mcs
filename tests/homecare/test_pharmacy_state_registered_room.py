"""#928。自動登録室で投稿を削除し再公開した後の、現物の再確認と閲覧範囲。"""
from contextlib import closing, contextmanager
from dataclasses import replace
import json
import os
from types import SimpleNamespace
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_links
import homecare_mcs_import
import inference_dependency_loss
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import mcs_contract
import mcs_view
import patient_context_refresh as refresh
import patient_context_refresh_state as state
import pharmacy_state_review
from state_review_testkit import REGISTRY, World, home_case, home_save

CFG = {"extract": {"patient_context": {"enabled": True, "publication": True}},
       "semantic": {"mode": "assist", "summary_mode": "assist", "project_ids": None}}


def _automatic(db):
    w = World(db)
    room = dict(project_id=12, project_type="medical", karte_id=81, patient_name="合成自動", is_archived=0)
    homecare_mcs_import.sync(db, [room], registry=REGISTRY, generation="synthetic")
    w.patient, = db.execute("SELECT registered_patient_id FROM mcs_patient_channels WHERE project_id=12").fetchone()
    w.allowed = {12}
    assert not homecare_links.channel_history_heads(db, w.allowed)
    return w


def _post(store):
    store.ensure_patient(12)
    text = "合成錠を夕の区画に設置済み"
    post = mcs_contract.Message(message_id=3, project_id=12, parent_id=None, sender_id=1, sender_name="合成看護師",
        sender_type="user", profession="看護師", organization="", posted_at="2026-12-23T18:00:00+09:00",
        body_html=text, body_state="full", is_unread=False, reply_count=0)
    store.save_messages([post])
    digest, = store.db.execute("SELECT content_hash FROM messages WHERE message_id=3").fetchone()
    context = [dict(category="medication_management", text=text, evidence=text, subject="patient", details=[])]
    store.artifact_add("extract_llm", json.dumps(dict(patient_context=context)), project_id=12, message_id=3,
                       meta={"hash": digest, VERSION_KEY: CURRENT_VERSION,
                             "source_binding": inference_dependency_loss.source_binding(store.db, 12, 3)})
    return post


@contextmanager
def _published(w, path):
    snapshot = ledger.publish_snapshot(str(path), str(path.parent / "snapshots"))
    with closing(mcs_view.View(snapshot)) as view:
        def read(patient, reader, **params):
            assert patient == w.patient
            return reader(view, tuple(w.allowed), cfg=CFG, **params)

        w.reader.patient_read = read
        w.snapshot = view.meta
        yield


def _brief(w):
    ctx = SimpleNamespace(allowed=w.allowed, care_events=w.reader)
    brief = dict(snapshot=w.snapshot)
    pharmacy_state_review.supplement(w.db, ctx, w.patient, {"project_id": 12}, brief)
    return brief["state_comparison"]


def test_deleted_post_in_an_automatically_registered_room(db, tmp_path):
    w = _automatic(db)
    values = dict(home_case(w), observed_at="2026-12-23T18:00", timing="evening", result="empty")
    home_save(w, values)
    path = tmp_path / "ledger.db"
    with closing(ledger.Ledger(str(path))) as store, \
            patch.object(state, "acquire_run_lock", lambda: os.open(os.devnull, os.O_RDONLY)), \
            patch.object(refresh.local_llm, "resolve", return_value=("http://invalid.test", "synthetic")), \
            patch.object(refresh.local_llm, "admitted_probe_format", return_value="schema"), \
            patch.object(refresh.local_llm, "chat", side_effect=AssertionError("推論禁止")) as chat:
        post = _post(store)
        with _published(w, path):
            w.confirm(3, values["observed_at"], "設置済み", "family", target="合成錠 1錠 合成用法", scene="dinner",
                      role="check", place=values["place"], informant="家族", condition="カレンダー",
                      starts_on=values["starts_on"], ends_on=values["ends_on"], scale="", unit="", denominator="")
            pair, = w.read()["pairs"]
            w.write(pair, "resolve", "corrected", {}, "合成の整理理由")
        store.save_messages([replace(post, body_state="deleted", body_html="")])
        with _published(w, path):
            assert w.read()["status"] == "partial" and not _brief(w)["items"]
        with store.db:
            store.db.execute("UPDATE patients SET fetch_state='complete',fetch_reason=NULL,history_floor=-1 "
                             "WHERE project_id=12")
        step = refresh.run_due(store, CFG, deadline=time.monotonic() + 60, admit=lambda: True, local_admit=lambda: False)
        assert step["status"] == "progressed" and step["lane"] == "A"
        chat.assert_not_called()
        with patch.dict(CFG["extract"]["patient_context"], publication=False), _published(w, path):
            room = w.read()["rooms"][12]
            assert room["analysis"] == "excluded" and room["publication"] == "unpublished"
            assert not _brief(w)["items"]
        with _published(w, path):
            before = db.total_changes
            data = w.read()
            room = data["rooms"][12]
            assert room["analysis"] == "excluded" and room["publication"] == "published"
            brief = _brief(w)
            remaining, = brief["items"]
            assert remaining["counterpart_missing"] and remaining["source"]["kind"] == "observation"
            assert post.body_html not in str(brief) and "合成の整理理由" not in str(brief)
            w.allowed = {11}
            with TestCase().assertRaisesRegex(ValueError, "project_not_allowed"):
                w.read()
            assert db.total_changes == before
