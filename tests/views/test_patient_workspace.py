"""ケアボード患者ワークスペース読取りの合成統合: 台帳・薬局・MCS引用を1回で返す。"""
from types import SimpleNamespace

import pytest

import homecare_links
import homecare_testkit as kit
import ledger
import local_chat_homecare
import mcs_util
import patient_context_refresh
import patient_context_view
import pharmacy_prescriptions as prescriptions
from patient_context import extract_context
from rx_testkit import line as rx_line
from semantic_testkit import _message
from test_read_model import _artifact, _db, _hash_of


BODIES = {
    1: "対象薬: 架空薬\n残薬: 3日分",
    2: "副作用症状: 架空発疹",
    3: "次回確認事項: 架空薬の残数",
    4: "体温: 37.0℃",
}


def _post(mid, body):
    return _message(mid, body=body, posted_at=f"2026-11-{10 + mid}T09:00:00+09:00")


def _prescription(patient_id, issued_on, amount, single):
    return {"patient_id": patient_id, "issued_on": issued_on, "institution": "合成病院",
            "prescriber": "合成医", "prescription_kind": "",
            "lines": [rx_line("合成錠A", amount=amount, single=single, per_day=3,
                              usage="1日3回 朝昼夕食後", days=14)]}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    mcs = _db(tmp_path, ())
    mcs.save_messages([_post(mid, body) for mid, body in BODIES.items()], project_id=1)
    for mid, body in BODIES.items():
        _artifact(mcs, "extract_v1", mid, {"patient_context": extract_context(body)},
                  {"hash": _hash_of(mcs, mid)})
    mcs.db.commit()
    mcs.close()
    snapshot = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
    assert snapshot

    db = kit.connect(tmp_path / "homecare.db")
    staff = kit.first_staff(db)
    actor = staff["staff_id"]
    patient_id = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, patient_id, 1, actor=actor)
    prescriptions.create(db, _prescription(patient_id, "2026-11-06", "3", "1"), actor=actor)
    prescriptions.create(db, _prescription(patient_id, "2026-11-20", "6", "2"), actor=actor)
    db.close()

    monkeypatch.setattr(mcs_util, "load_config", lambda: {})
    monkeypatch.setattr(patient_context_refresh, "context_view_read",
                        lambda conn, pid, cfg=None: (None, {"complete": True, "status": "complete", "sources": {}}))
    monkeypatch.setattr(patient_context_view, "replies", lambda db, project_id: {"items": [
        {"message_id": 5, "at": "2026-11-15T10:30:00+09:00", "text": "残薬を数えてください",
         "sender": "看護師 合成", "reply": "返信の記録なし", "reply_state": None, "unverified": False},
    ]})
    server = SimpleNamespace(homecare=tmp_path / "homecare.db", homecare_registry=kit.REGISTRY,
                             snapshot=snapshot, allowed=None)
    yield SimpleNamespace(server=server, patient_id=patient_id)


def _answer(workspace, query):
    return local_chat_homecare.answer(workspace.server, "GET", "patient-workspace", query)


def test_project_resolves_one_workspace_with_sheet_pharmacy_events_and_review(workspace):
    result = _answer(workspace, "project=1")
    assert result["patient"]["patient_id"] == workspace.patient_id
    assert result["mcs"]["project_id"] == 1 and result["mcs"]["kind"] == "patient_room"
    assert result["snapshot"]

    pharmacy = result["workspace_modules"]["pharmacy"]
    events = pharmacy["prescription_events"]
    assert events["total"] == 2 and events["truncated"] is False
    newest = events["items"][0]
    assert newest["comparison_state"] == "ok"
    assert newest["differences"] == ["変更 合成錠A（1回量 1錠 → 2錠、1日量 3錠 → 6錠）"]
    assert pharmacy["expected"]

    sections = {section["key"]: section for section in result["review"]["sections"]}
    assert sections["adherence"]["total"] == 1
    assert sections["adverse"]["total"] == 1
    assert sections["requests"]["total"] == 1
    assert sections["followup"]["total"] == 1
    assert sections["condition"]["total"] == 1
    assert sections["adherence"]["items"][0]["message_id"] == 1
    assert sections["requests"]["items"][0]["message_id"] == 5
    assert "review_project_ids" not in result
    assert local_chat_homecare.mcs_subject("GET", "patient-workspace", "project=1", None, result) == (1, [1])


def test_workspace_rejects_unknown_mismatched_and_extra_room_arguments(workspace):
    with pytest.raises(ValueError, match="patient_not_linked"):
        _answer(workspace, "project=999")
    with pytest.raises(ValueError, match="project_not_allowed"):
        _answer(workspace, f"patient={workspace.patient_id}&project=999")
    with pytest.raises(ValueError, match="bad_arguments"):
        _answer(workspace, "project=1&extra=1")
    with pytest.raises(ValueError, match="bad_request"):
        _answer(workspace, "project=abc")


def test_restricted_workspace_keeps_only_the_registration_shell(workspace):
    workspace.server.allowed = {2}
    result = _answer(workspace, f"patient={workspace.patient_id}")
    assert result["clinical_restricted"] is True
    assert result["patient"]["patient_id"] == workspace.patient_id
    assert "workspace_modules" not in result and "review" not in result
