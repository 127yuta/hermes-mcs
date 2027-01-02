"""VA32 (#1691): 訪問中の「ここに印」・停止後確認・発言対応付けの検証。

完全合成データのみを使用し、追記専用トリガー・冪等再送・原音非複製・ASR非起動・
同意撤回/削除/範囲外拒否・欠け範囲印の非移動・発言境界解決を検証する。
"""
from __future__ import annotations

import base64
import sqlite3
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_manager as audio_manager
import homecare_audio_retention as retention
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_transcript_projections as projections
import homecare_transcription
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
TAG = "e" * 32


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


def _session(actor):
    return {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": TAG}


def _set_flag(db, key, value, actor):
    raw = "true" if value else "false"
    if db.execute("SELECT 1 FROM homecare_settings WHERE key=?", (key,)).fetchone():
        db.execute(
            "UPDATE homecare_settings SET value_json=?,version=version+1,updated_by=?,updated_at=? WHERE key=?",
            (raw, actor, time.time(), key),
        )
    else:
        db.execute(
            "INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
            "VALUES(?,'core',?,?,1,1)",
            (key, raw, actor),
        )


def _new_visit(db, actor, patient):
    return visits.create(
        db,
        REGISTRY,
        {
            "patient_id": patient,
            "staff_id": actor,
            "kind": "pharmacy.home_visit",
            "visit_date": visits.site_today(),
            "start_time": "10:00",
            "status": "planned",
        },
        actor=actor,
    )["visit_id"]


def _start_recording(db, actor, visit_id, *, seconds=2, now=1000.0):
    ctx = _session(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        for sec in range(seconds):
            audio.piece_tx(
                db, visit_id, seg["audio_id"], sec, base64.b64encode(b"\x03" * 32000).decode(),
                actor=actor, actor_context=ctx, now=now + sec + 1,
            )
    return seg["audio_id"]


@pytest.fixture
def world(db):
    actor = records.create(
        db, "staff", {"name": "合成 職員A", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    other_staff = records.create(
        db, "staff", {"name": "合成 職員B", "qualifications": ["pharmacy.pharmacist"]},
        actor=actor, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    other_patient = records.create(
        db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 21, actor=actor)
    links.link(db, other_patient, 22, actor=actor)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    for pid in (patient, other_patient):
        homecare_api.write(
            db,
            "audio-consent.record",
            {
                "actor": actor,
                "patient": pid,
                "expected_version": 0,
                "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"},
            },
            registry=REGISTRY,
            allowed=None,
        )
    return db, actor, other_staff, patient, other_patient


def test_add_mark_during_recording_idempotent_append_only_and_no_asr_trigger(world):
    db, actor, _other_staff, patient, _other_patient = world
    visit_id = _new_visit(db, actor, patient)
    audio_id = _start_recording(db, actor, visit_id, seconds=2, now=1000.0)

    # 録音中に印を追記。サーバー側受領済み samples (32000) と audio_id に結ばれる。
    with transaction(db):
        first = projections.add_mark_tx(
            db,
            visit_id=visit_id,
            patient_id=patient,
            audio_id=audio_id,
            sample_offset=24000,
            client_seq=1,
            operation_id="mark-op-0001",
            label="服薬変更",
            actor=actor,
            actor_context=_session(actor),
            allowed={21},
            now=1003.0,
        )
    assert first["idempotent"] is False
    assert first["received_samples"] == 32000
    assert first["sample_offset"] == 24000
    assert first["label"] == "服薬変更"

    # 逐次 ASR / 文字起こしキューを起動していない。
    assert db.execute("SELECT count(*) FROM visit_transcripts WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0

    # 同一 operation_id の再送は冪等（新規行・監査重複なし）。
    with transaction(db):
        retry = projections.add_mark_tx(
            db,
            visit_id=visit_id,
            patient_id=patient,
            audio_id=audio_id,
            sample_offset=24000,
            client_seq=1,
            operation_id="mark-op-0001",
            label="服薬変更",
            actor=actor,
            actor_context=_session(actor),
            allowed={21},
            now=1004.0,
        )
    assert retry["idempotent"] is True
    assert retry["mark_id"] == first["mark_id"]
    assert db.execute("SELECT count(*) FROM visit_audio_marks WHERE audio_id=?", (audio_id,)).fetchone()[0] == 1
    audits = db.execute("SELECT after_json FROM audit_events WHERE kind='audio.mark.add'").fetchall()
    assert len(audits) == 1
    assert "服薬変更" not in audits[0]["after_json"]

    # APPEND_ONLY トリガーにより UPDATE / DELETE は両方拒否される。
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("UPDATE visit_audio_marks SET label='書換' WHERE mark_id=?", (first["mark_id"],))
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM visit_audio_marks WHERE mark_id=?", (first["mark_id"],))

    # 印の入力失敗があっても録音停止や訪問メモ手入力を妨げない。
    with pytest.raises(records.InvalidFields):
        with transaction(db):
            projections.add_mark_tx(
                db,
                visit_id=visit_id,
                patient_id=patient,
                audio_id=audio_id,
                sample_offset=-1,
                operation_id="short",
                actor=actor,
                actor_context=_session(actor),
                now=1005.0,
            )
    with transaction(db):
        stopped = audio.stop_tx(db, visit_id, audio_id, 1, actor=actor, actor_context=_session(actor), reason="stopped", now=1006.0)
    assert stopped["state"] == "sealed"
    # 停止直後の印追記も受け付ける。
    with transaction(db):
        after_stop = projections.add_mark_tx(
            db,
            visit_id=visit_id,
            patient_id=patient,
            audio_id=audio_id,
            sample_offset=31000,
            operation_id="mark-op-0002",
            label="停止直後",
            actor=actor,
            actor_context=_session(actor),
            now=1007.0,
        )
    assert after_stop["received_samples"] == 32000


def test_add_mark_rejects_revoked_deleted_cross_patient_and_unauthorized(world):
    db, actor, other_staff, patient, other_patient = world
    visit_id = _new_visit(db, actor, patient)
    other_visit = _new_visit(db, actor, other_patient)
    audio_id = _start_recording(db, actor, visit_id, seconds=1, now=1000.0)

    # 別患者・別訪問・範囲外・未サインイン・別職員なりすましは拒否。
    with pytest.raises(ValueError, match="not_found"):
        with transaction(db):
            projections.add_mark_tx(
                db, visit_id=visit_id, patient_id=other_patient, audio_id=audio_id,
                sample_offset=1000, operation_id="mark-bad-001", actor=actor, actor_context=_session(actor), now=1002.0,
            )
    with pytest.raises(ValueError, match="not_found"):
        with transaction(db):
            projections.add_mark_tx(
                db, visit_id=other_visit, patient_id=other_patient, audio_id=audio_id,
                sample_offset=1000, operation_id="mark-bad-002", actor=actor, actor_context=_session(actor), now=1002.0,
            )
    with pytest.raises(ValueError, match="project_not_allowed"):
        with transaction(db):
            projections.add_mark_tx(
                db, visit_id=visit_id, patient_id=patient, audio_id=audio_id,
                sample_offset=1000, operation_id="mark-bad-003", actor=actor,
                actor_context=_session(actor), allowed={22}, now=1002.0,
            )
    with pytest.raises(ValueError, match="auth_required"):
        with transaction(db):
            projections.add_mark_tx(
                db, visit_id=visit_id, patient_id=patient, audio_id=audio_id,
                sample_offset=1000, operation_id="mark-bad-004", actor=actor,
                actor_context=_session(other_staff), now=1002.0,
            )

    # 同意撤回・削除済みでは拒否。
    homecare_api.write(
        db,
        "audio-consent.revoke",
        {"actor": actor, "patient": patient, "expected_version": 1, "revoked_on": visits.site_today()},
        registry=REGISTRY,
        allowed=None,
    )
    with pytest.raises(Conflict, match="audio_not_allowed"):
        with transaction(db):
            projections.add_mark_tx(
                db, visit_id=visit_id, patient_id=patient, audio_id=audio_id,
                sample_offset=1000, operation_id="mark-bad-005", actor=actor,
                actor_context=_session(actor), now=1005.0,
            )


def test_stop_summary_keeps_missing_range_marks_on_own_segment_only(world):
    db, actor, _other_staff, patient, _other_patient = world
    visit_id = _new_visit(db, actor, patient)
    audio_a = _start_recording(db, actor, visit_id, seconds=2, now=1000.0)

    with transaction(db):
        # 欠け範囲（受領 32000 を超える 44000）の印を録音Aに付与。
        projections.add_mark_tx(
            db, visit_id=visit_id, patient_id=patient, audio_id=audio_a,
            sample_offset=44000, client_seq=2, operation_id="mark-gap-0001", label="途切れ位置",
            actor=actor, actor_context=_session(actor), now=1003.0,
        )
        audio.stop_tx(db, visit_id, audio_a, 2, actor=actor, actor_context=_session(actor), reason="interrupted", now=1004.0)

    # 続きを別区間 audio_b として録音しても、audio_a の欠け印は audio_b へ移らない。
    audio_b = _start_recording(db, actor, visit_id, seconds=1, now=1010.0)
    with transaction(db):
        audio.stop_tx(db, visit_id, audio_b, 0, actor=actor, actor_context=_session(actor), reason="stopped", now=1012.0)

    summary_a = projections.recording_stop_summary(
        db, visit_id, patient, audio_a, client_sent_samples=48000, now=1015.0,
    )
    assert summary_a["received_samples"] == 32000
    assert summary_a["unconfirmed_samples"] == 16000
    assert summary_a["has_gap"] is True
    assert summary_a["mark_count"] == 1
    assert summary_a["marks"][0]["audio_id"] == audio_a
    assert summary_a["marks"][0]["in_missing_range"] is True

    summary_b = projections.recording_stop_summary(
        db, visit_id, patient, audio_b, client_sent_samples=16000, now=1015.0,
    )
    assert summary_b["received_samples"] == 16000
    assert summary_b["unconfirmed_samples"] == 0
    assert summary_b["has_gap"] is False
    assert summary_b["mark_count"] == 0
    assert summary_b["marks"] == []


def test_resolve_marks_matched_boundary_unresolvable_and_strict_version(world):
    db, actor, _other_staff, patient, _other_patient = world
    visit_id = _new_visit(db, actor, patient)
    audio_id = _start_recording(db, actor, visit_id, seconds=4, now=1000.0)  # 64000 samples

    with transaction(db):
        # 1. 範囲内一致 (seg 0: 0..16000)
        m_inside = projections.add_mark_tx(
            db, visit_id=visit_id, patient_id=patient, audio_id=audio_id,
            sample_offset=8000, operation_id="mark-res-0001", label="発言中",
            actor=actor, actor_context=_session(actor), now=1002.0,
        )
        # 2. 発言境界 (seg 0: 0..16000 と seg 1: 18000..34000 の間 17000)
        m_boundary = projections.add_mark_tx(
            db, visit_id=visit_id, patient_id=patient, audio_id=audio_id,
            sample_offset=17000, operation_id="mark-res-0002", label="境界",
            actor=actor, actor_context=_session(actor), now=1003.0,
        )
        # 3. 欠け範囲 (samples=64000 を超える 72000)
        m_missing = projections.add_mark_tx(
            db, visit_id=visit_id, patient_id=patient, audio_id=audio_id,
            sample_offset=72000, operation_id="mark-res-0003", label="欠け",
            actor=actor, actor_context=_session(actor), now=1004.0,
        )
        audio.stop_tx(db, visit_id, audio_id, 4, actor=actor, actor_context=_session(actor), reason="interrupted", now=1005.0)

    db.execute(
        "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
        "VALUES(?,1,?,'ready',2,1,1)",
        (audio_id, "0" * 64),
    )
    db.executemany(
        "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,?,?,?,?)",
        [
            (audio_id, 0, 0, 16000, "合成の最初の発言"),
            (audio_id, 1, 18000, 34000, "合成の次の発言"),
        ],
    )

    resolved = projections.resolve_marks_for_transcript(db, visit_id, patient, audio_id, 1, now=1010.0)
    assert resolved["playable"] is True
    assert resolved["marks_visible"] is True
    by_id = {m["mark_id"]: m for m in resolved["marks"]}
    # 録音管理の詳細も同じ対応付けを返し、印から発言へ移れる。
    detail = audio_manager.get_recording_detail(
        db, audio_id, registry=REGISTRY, actor=actor, actor_context=_session(actor), now=1010.0,
    )
    keys = ("mark_id", "label", "status", "segment_n", "candidate_segments", "reason")
    assert [[m[k] for k in keys] for m in detail["marks"]] == [[m[k] for k in keys] for m in resolved["marks"]]
    assert [m["segment_n"] for m in detail["marks"]] == [0, None, None]

    assert by_id[m_inside["mark_id"]]["status"] == "matched"
    assert by_id[m_inside["mark_id"]]["segment_n"] == 0
    assert by_id[m_inside["mark_id"]]["candidate_segments"] == [0]
    assert by_id[m_inside["mark_id"]]["playable"] is True

    assert by_id[m_boundary["mark_id"]]["status"] == "boundary"
    assert by_id[m_boundary["mark_id"]]["segment_n"] is None
    assert by_id[m_boundary["mark_id"]]["candidate_segments"] == [0, 1]
    assert by_id[m_boundary["mark_id"]]["playable"] is True

    assert by_id[m_missing["mark_id"]]["status"] == "unresolvable"
    assert by_id[m_missing["mark_id"]]["reason"] == "missing_audio_range"
    assert by_id[m_missing["mark_id"]]["guidance"] == projections.MANUAL_ENTRY_GUIDANCE
    assert by_id[m_missing["mark_id"]]["playable"] is False

    # 文字版不一致は拒否される（古い印で別版・別録音を再生不可）。
    with pytest.raises(ValueError, match="not_found"):
        projections.resolve_marks_for_transcript(db, visit_id, patient, audio_id, 2, now=1010.0)

    # 無音録音では全印が unresolvable + 手入力案内になる。
    silent_audio = _start_recording(db, actor, visit_id, seconds=1, now=1020.0)
    with transaction(db):
        projections.add_mark_tx(
            db, visit_id=visit_id, patient_id=patient, audio_id=silent_audio,
            sample_offset=4000, operation_id="mark-sil-0001", actor=actor, actor_context=_session(actor), now=1021.0,
        )
        audio.stop_tx(db, visit_id, silent_audio, 0, actor=actor, actor_context=_session(actor), reason="stopped", now=1022.0)
    db.execute(
        "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
        "VALUES(?,1,?,'silent',0,1,1)",
        (silent_audio, "0" * 64),
    )
    silent_res = projections.resolve_marks_for_transcript(db, visit_id, patient, silent_audio, 1, now=1025.0)
    assert silent_res["marks"][0]["status"] == "unresolvable"
    assert silent_res["marks"][0]["reason"] == "silent"
    assert silent_res["marks"][0]["guidance"] == projections.MANUAL_ENTRY_GUIDANCE

    # 音声削除・期限切れでは visit_audio に従属して印・再生とも非表示になる。
    expired_now = 1000.0 + (audio.KEEP_DAYS + 1) * DAY
    with transaction(db):
        retention.discard_tx(db, reason="expired", visit_id=visit_id, actor=actor, now=expired_now)
    after_del = projections.resolve_marks_for_transcript(db, visit_id, patient, audio_id, 1, now=expired_now + 5.0)
    assert after_del["playable"] is False
    assert after_del["marks_visible"] is False
    assert after_del["marks"] == []
