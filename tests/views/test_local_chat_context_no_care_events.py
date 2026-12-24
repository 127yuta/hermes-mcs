"""local_chat_view.read('context') skips unused care_events while preserving exact payload and scope checks."""
from contextlib import closing
from datetime import datetime, timezone
import json

import pytest

import extract_llm
import generation_store
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import local_chat_view as chat
import mcs_contract
import mcs_view
import patient_channels
import patient_channel_view
from patient_context import extract_context
import patient_context_view as pcv


def _build_snapshot(tmp_path):
    db_path = str(tmp_path / "ledger.db")
    snap_path = str(tmp_path / "snap")
    with closing(ledger.Ledger(db_path)) as lg:
        lg.ensure_patient(1)
        lg.db.execute(
            "UPDATE patients SET fetch_state='complete', history_floor=-1, "
            "patient_name='合成 患者', project_type='medical', karte_id=501 WHERE project_id=1"
        )
        lg.ensure_patient(2)
        lg.db.execute(
            "UPDATE patients SET fetch_state='complete', history_floor=-1, "
            "patient_name='合成 患者', project_type='patient', karte_id=501 WHERE project_id=2"
        )
        base_ts = 1790000000
        # Post in reverse SECTION_LABELS order so role_order stabilization is exercised.
        specials = {
            1: "栄養: 食事摂取量8割、水分摂取良好",
            2: "ADL: 室内歩行自立、階段は手すり使用",
            3: "服薬管理: アムロジピン5mg 朝1回内服継続",
            4: "病名: 高血圧症",
            5: "アレルギー: ペニシリン系で発疹あり",
        }
        msgs = []
        for mid, prefix in specials.items():
            ts = base_ts + mid * 3600
            body = f"{prefix}\n合成訪問記録{mid}。定期の訪問看護を実施。"
            msgs.append(mcs_contract.Message(
                message_id=mid, project_id=1, parent_id=None,
                sender_id=100, sender_name="合成 職員",
                sender_type="user", profession="看護師", organization="合成事業所",
                posted_at=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
                body_html=body, body_state="full", is_unread=False, reply_count=0))
        lg.save_messages(msgs, project_id=1)
        lg.save_messages([mcs_contract.Message(
            message_id=20, project_id=2, parent_id=None,
            sender_id=101, sender_name="合成 職員2",
            sender_type="user", profession="看護師", organization="合成事業所",
            posted_at=datetime.fromtimestamp(base_ts + 20 * 3600, timezone.utc).isoformat(),
            body_html="病名: 糖尿病\n合成訪問記録。", body_state="full", is_unread=False, reply_count=0)],
            project_id=2)
        for mid in (*specials, 20):
            row = lg.db.execute(
                "SELECT project_id, content_hash, body_text FROM messages WHERE message_id=?",
                (mid,),
            ).fetchone()
            pid, chash, body = row["project_id"], row["content_hash"], row["body_text"]
            lg.artifact_add(
                "extract_v1",
                json.dumps({"patient_context": extract_context(body)}, ensure_ascii=False),
                project_id=pid, message_id=mid,
                meta={"hash": chash, VERSION_KEY: CURRENT_VERSION},
            )
            lg.artifact_add(
                "extract_llm",
                json.dumps({"meds": [], "events": [{
                    "kind": "visit", "text": "定期の訪問看護を実施",
                    "evidence": "定期の訪問看護を実施", "subject": "patient",
                    "status": "completed", "event_day": "2026-09-20",
                }], "urgency": "routine"}, ensure_ascii=False),
                project_id=pid, message_id=mid,
                meta={"hash": chash, "extract_version": extract_llm.EXTRACT_VERSION},
            )
        lg.db.commit()
    return ledger.publish_snapshot(db_path, snap_path)


def _legacy_context(view, allowed, project, *, side=False):
    chat.require_project(project, allowed)
    projects = patient_channels.view_projects(view, allowed, project)
    records, statuses = [], {}
    for pid in projects:
        background = view.read("patient_context", project=pid, view="background")
        records.append(chat._context(view, pid, background))
        if side:
            statuses[pid] = {key: background[key] for key in ("coverage", "as_of")}
    result = records[0] if len(projects) == 1 else patient_channel_view.combined_context(projects, records)
    if side:
        result["side"] = chat._side_panels(view, projects, statuses)
    return result


@pytest.mark.parametrize("allowed", [{1}, None])
@pytest.mark.parametrize("side", [False, True])
def test_context_skips_care_events_and_matches_full_background_payload(tmp_path, monkeypatch, allowed, side):
    monkeypatch.setenv("MCS_ROOT", str(tmp_path))
    snap = _build_snapshot(tmp_path)
    generation_store._CACHE.clear()
    try:
        with closing(mcs_view.View(snap)) as view:
            expected = _legacy_context(view, allowed, 1, side=side)

        generation_store._CACHE.clear()
        monkeypatch.setattr(
            pcv, "care_events",
            lambda *args, **kwargs: pytest.fail("care_events must not be called by local_chat_view context"),
        )
        with closing(mcs_view.View(snap)) as view:
            actual = chat.read(view, allowed, "context", 1, side=side)

        assert actual == expected
        assert [section["key"] for section in actual["sections"]] == [
            "allergies", "diagnoses", "adl", "medication_management", "nutrition"
        ]
    finally:
        generation_store._CACHE.clear()


def test_context_enforces_project_scope_and_forwards_config(tmp_path, monkeypatch):
    monkeypatch.setenv("MCS_ROOT", str(tmp_path))
    snap = _build_snapshot(tmp_path)
    seen_cfg = []
    sentinel_cfg = {"attachment_ocr": {"enabled": False}}
    import mcs_util
    monkeypatch.setattr(mcs_util, "load_config", lambda: sentinel_cfg)
    real_evidence = pcv.evidence

    def record_evidence(db, project_id, *, cfg=None):
        seen_cfg.append((project_id, cfg))
        return real_evidence(db, project_id, cfg=cfg)

    monkeypatch.setattr(pcv, "evidence", record_evidence)
    monkeypatch.setattr(
        pcv, "care_events",
        lambda *args, **kwargs: pytest.fail("care_events must not be called"),
    )
    generation_store._CACHE.clear()
    try:
        with closing(mcs_view.View(snap)) as view:
            for bad_allowed, bad_pid in (({2}, 1), ({1}, 0), ({1}, -1), ({1}, "1")):
                with pytest.raises(ValueError, match="project_not_allowed"):
                    chat.read(view, bad_allowed, "context", bad_pid)
            assert seen_cfg == []

            chat.read(view, {1}, "context", 1)
            assert seen_cfg == [(1, sentinel_cfg)]
    finally:
        generation_store._CACHE.clear()
