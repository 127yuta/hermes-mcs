"""ケアボード患者ワークスペース読取りの合成統合: 台帳・薬局・MCS引用を1回で返す。"""
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_links
import homecare_testkit as kit
import ledger
import local_chat_homecare
import mcs_util
import patient_context_refresh
import patient_context_view
import pharmacy_api
import pharmacy_prescriptions as prescriptions
from patient_context import extract_context
from rx_testkit import line as rx_line
from semantic_testkit import _message, _patient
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
def workspace(tmp_path, monkeypatch, request):
    mode = getattr(request, "param", "single")
    mcs = _db(tmp_path, ())
    mcs.save_messages([_post(mid, body) for mid, body in BODIES.items()], project_id=1)
    for mid, body in BODIES.items():
        _artifact(mcs, "extract_v1", mid, {"patient_context": extract_context(body)},
                  {"hash": _hash_of(mcs, mid)})
    if mode in ("merged", "changed", "held", "missing"):
        mcs.db.execute("UPDATE patients SET karte_id=90, is_archived=0 WHERE project_id=1")
        if mode != "missing":
            _patient(mcs, 22)
            mcs.db.execute("UPDATE patients SET project_type='patient', karte_id=?, is_archived=0 WHERE project_id=22",
                           (91 if mode == "changed" else 90,))
    elif mode == "shared":
        mcs.db.execute("UPDATE patients SET project_type='group' WHERE project_id=1")
    mcs.db.commit()
    mcs.close()
    snapshot = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
    assert snapshot

    db = kit.connect(tmp_path / "homecare.db")
    staff = kit.first_staff(db)
    actor = staff["staff_id"]
    patient_id = kit.patient(db, actor)["patient_id"]
    if mode in ("merged", "changed", "held", "missing"):
        with db:
            db.executemany("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,created_at) "
                           "VALUES(?,90,?,0)", [(1, "medical"), (22, "patient")])
    homecare_links.link(db, patient_id, 1, actor=actor,
                        kind="facility_group" if mode == "shared" else "patient_room")
    if mode == "held":
        with db:
            db.execute("UPDATE mcs_patient_channels SET hold_reason='identity_changed' WHERE project_id=22")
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
    yield SimpleNamespace(server=server, patient_id=patient_id, actor=actor)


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


@pytest.mark.parametrize("workspace", ["merged"], indirect=True)
def test_secondary_room_can_open_current_merged_workspace(workspace):
    result = _answer(workspace, f"project=22&patient={workspace.patient_id}")
    assert result["mcs"]["project_ids"] == [1, 22]
    assert result["patient"]["patient_id"] == workspace.patient_id


@pytest.mark.parametrize("workspace", ["changed", "held", "missing"], indirect=True)
def test_secondary_room_cannot_borrow_surviving_room_identity(workspace):
    for suffix in ("", f"&patient={workspace.patient_id}"):
        with pytest.raises(ValueError, match="^project_not_allowed$"):
            _answer(workspace, "project=22" + suffix)
    result = _answer(workspace, "project=1")
    assert result["mcs"]["project_id"] == 1
    assert "project_ids" not in result["mcs"]
    assert result["review"]


@pytest.mark.parametrize("workspace", ["shared"], indirect=True)
def test_shared_room_never_identifies_a_resident_or_supplies_personal_review(workspace):
    patient = f"patient={workspace.patient_id}"
    for suffix in ("", "&" + patient):
        with pytest.raises(ValueError, match="^project_not_allowed$"):
            _answer(workspace, "project=1" + suffix)
    result = _answer(workspace, patient)
    assert result["review"] is None and "review_project_ids" not in result
    db = kit.connect(workspace.server.homecare)
    try:
        other = kit.patient(db, workspace.actor, name="合成 次郎")
        homecare_links.link(db, other["patient_id"], 1, actor=workspace.actor, kind="facility_group")
    finally:
        db.close()
    for suffix in ("", "&" + patient):
        with pytest.raises(ValueError, match="^patient_link_ambiguous$"):
            _answer(workspace, "project=1" + suffix)


def test_workspace_requires_matching_patient_and_launch_scope(workspace):
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        _answer(workspace, f"project=1&patient={workspace.patient_id + 1}")
    workspace.server.allowed = {2}
    for suffix in ("", f"&patient={workspace.patient_id}"):
        with pytest.raises(ValueError, match="^project_not_allowed$"):
            _answer(workspace, "project=1" + suffix)


@pytest.mark.parametrize("workspace", ["single", "merged", "shared"], indirect=True)
def test_chat_part_reads_only_workspace_material(workspace, monkeypatch):
    monkeypatch.setattr(homecare_api.homecare_profiles, "for_patient", lambda *args: {
        "emergency_phone": "000-0000-0000", "reaction_details": "合成の副作用の申告"})
    query = f"patient={workspace.patient_id}"
    full = _answer(workspace, query)

    def unexpected(*args, **kwargs):
        pytest.fail("chat requested visit sheet or forecast data")

    for module, name in ((homecare_api.homecare_keypersons, "for_patient"),
                         (homecare_api.homecare_facilities, "residencies_on"),
                         (homecare_api.homecare_files, "of_patient"),
                         (homecare_api.team, "current"), (homecare_api.homecare_professionals, "active"),
                         (homecare_api.visits, "done"), (homecare_api.visits, "upcoming"),
                         (pharmacy_api, "sheet"), (pharmacy_api.pharmacy_expected, "expected_with_width")):
        monkeypatch.setattr(module, name, unexpected)
    chat = _answer(workspace, query + "&part=chat")
    fields = ("patient_id", "name", "caution_note", "version", "conditions", "allergies")
    assert chat["patient"] == {key: full["patient"][key] for key in fields}
    assert chat["mcs"] == {**full["mcs"], "since": None}
    assert [item["key"] for part in chat["profile_sections"] for item in part["items"]] == ["reaction_details"]
    assert any(item["key"] == "emergency_phone" for part in full["profile_sections"] for item in part["items"])
    for key in ("review", "review_project_ids", "snapshot"):
        assert chat.get(key) == full.get(key)
    events = full["workspace_modules"]["pharmacy"]["prescription_events"]
    assert chat["workspace_modules"] == {"pharmacy": {"prescription_events": events}}
    assert not {"modules", "files", "team", "professionals", "recent_visits", "next_visits"}.intersection(chat)


def test_chat_part_keeps_scope_checks_and_rejects_unknown_part(workspace):
    for part in ("", "overview", "details"):
        with pytest.raises(ValueError, match="^bad_request$"):
            _answer(workspace, "project=1&part=" + part)
    workspace.server.allowed = {2}
    query = f"patient={workspace.patient_id}"
    assert _answer(workspace, query + "&part=chat") == _answer(workspace, query)
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        _answer(workspace, "project=1&part=chat")
