"""訪問録音文字の話者役割・発言例外・保持期限の試験（#1693）。完全合成データのみを使用する。"""
from __future__ import annotations

import base64
import json
import sqlite3
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_diarization_store as diarization
import homecare_audio_manager as manager
import homecare_audio_retention as retention
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_transcript_curation as curation
import homecare_transcription
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
TAG = "a" * 32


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


def _recorded(db, actor, visit_id, *, statements=((0, 16000, "合成前半の発言合成後半の発言"),), now=1000.0):
    ctx = _session(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        for sec in range(2):
            audio.piece_tx(
                db, visit_id, seg["audio_id"], sec, base64.b64encode(b"\x03" * 32000).decode(),
                actor=actor, actor_context=ctx, now=now + sec + 1,
            )
        audio.stop_tx(db, visit_id, seg["audio_id"], 1, actor=actor, actor_context=ctx, reason="stopped", now=now + 2)
    audio_id = seg["audio_id"]
    db.execute(
        "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
        "VALUES(?,1,?,?,?,1,1)",
        (audio_id, "0" * 64, "ready" if statements else "silent", len(statements)),
    )
    db.executemany(
        "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,?,?,?,?)",
        [(audio_id, n, start, end, text) for n, (start, end, text) in enumerate(statements)],
    )
    return audio_id


def _world(db, *, with_diarization_consent=True):
    actor = records.create(
        db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 21, actor=actor)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    homecare_api.write(
        db,
        "audio-consent.record",
        {
            "actor": actor,
            "patient": patient,
            "expected_version": 0,
            "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"},
        },
        registry=REGISTRY,
        allowed=None,
    )
    if with_diarization_consent:
        with transaction(db):
            diarization.record_tx(
                db,
                patient,
                {
                    "explained_on": visits.site_today(),
                    "explanation_version": "v1",
                    "recipient": "self",
                    "decision": "agreed",
                },
                expected_version=0,
                actor=actor,
            )
    return db, actor, patient


def test_canonical_person_group_does_not_assume_own_staff():
    assert curation.canonical_person_group("patient") == "patient"
    assert curation.canonical_person_group("family") == "family"
    assert curation.canonical_person_group("unknown") == "unknown"
    assert curation.canonical_person_group("cleared") == "unknown"

    for role in ("pharmacist", "physician", "nurse", "caregiver", "other"):
        assert curation.canonical_person_group(role) == "other"
        assert curation.canonical_person_group(role, is_own_staff=False) == "other"
        assert curation.canonical_person_group(role, is_own_staff=True) == "staff"
        detail_ext = curation.person_group_detail(role, is_own_staff=False)
        assert detail_ext == {"role": role, "person_group": "other", "is_own_staff": False}
        detail_own = curation.person_group_detail(role, is_own_staff=True)
        assert detail_own == {"role": role, "person_group": "staff", "is_own_staff": True}

    # 患者・家族は is_own_staff=True を渡しても staff に化けない。
    assert curation.canonical_person_group("patient", is_own_staff=True) == "patient"
    assert curation.canonical_person_group("family", is_own_staff=True) == "family"
    assert curation.person_group_detail("patient", is_own_staff=True)["is_own_staff"] is False

    with pytest.raises(records.InvalidFields):
        curation.canonical_person_group("invalid_role")


def test_append_only_triggers_guard_speaker_role_and_segment_tables(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, now=now)
    ctx = _session(actor)

    with transaction(db):
        ev = curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            speaker_label="S1", role="patient", display_name="合成ご本人",
            expected_version=0, operation_id="op-role-append-01", actor=actor, actor_context=ctx, now=now + 5,
        )
        ov = curation.set_segment_speaker_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=0, char_end=4, role="family", display_name="合成家族",
            subject_role="patient", certainty="reported",
            expected_version=0, operation_id="op-seg-append-01", actor=actor, actor_context=ctx, now=now + 6,
        )

    for sql, params in (
        ("UPDATE visit_transcript_speaker_roles SET role='other' WHERE role_event_id=?", (ev["role_event_id"],)),
        ("DELETE FROM visit_transcript_segment_speakers WHERE override_id=?", (ov["override_id"],)),
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(sql, params)


def test_priority_override_over_speaker_role_over_machine_and_clear(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    text = "合成前半の発言合成後半の発言"  # 14 chars
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, text),), now=now)
    ctx = _session(actor)

    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="1" * 64, state="ready",
            spans=[
                {
                    "segment_n": 0, "char_start": 0, "char_end": 7,
                    "start_sample": 0, "end_sample": 8000, "speaker_label": "S1", "kind": "single",
                },
                {
                    "segment_n": 0, "char_start": 7, "char_end": 14,
                    "start_sample": 8000, "end_sample": 16000, "speaker_label": "S2", "kind": "single",
                },
            ],
            actor=actor, registry=REGISTRY, now=now + 3,
        )

    # ③ 機械原判定のみ
    v0 = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        actor_context=ctx, now=now + 4,
    )
    assert [(s["char_start"], s["char_end"], s["source"], s["speaker_label"], s["role"]) for s in v0["segments"][0]["spans"]] == [
        (0, 7, "machine", "S1", "unknown"),
        (7, 14, "machine", "S2", "unknown"),
    ]

    # ② 録音全体の匿名話者役割
    with transaction(db):
        curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            speaker_label="S1", role="patient", display_name="合成太郎",
            expected_version=0, operation_id="op-role-s1-0001", actor=actor, actor_context=ctx, now=now + 5,
        )
        curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            speaker_label="S2", role="pharmacist", display_name="他薬局担当",
            expected_version=0, operation_id="op-role-s2-0001", actor=actor, actor_context=ctx, now=now + 6,
        )

    v1 = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        actor_context=ctx, now=now + 7,
    )
    spans1 = v1["segments"][0]["spans"]
    assert spans1[0]["source"] == "speaker_role"
    assert spans1[0]["role"] == "patient"
    assert spans1[0]["person_group"] == "patient"
    assert spans1[0]["display_name"] == "合成太郎"
    assert spans1[1]["source"] == "speaker_role"
    assert spans1[1]["role"] == "pharmacist"
    assert spans1[1]["person_group"] == "other"
    assert spans1[1]["is_own_staff"] is False

    # ① 発言内文字範囲の手動例外が ② より優先される
    with transaction(db):
        curation.set_segment_speaker_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=4, char_end=10, role="family", display_name="合成長女",
            subject_role="patient", certainty="reported",
            expected_version=0, operation_id="op-seg-ov-0001", actor=actor, actor_context=ctx, now=now + 8,
        )

    v2 = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        include_history=True, actor_context=ctx, now=now + 9,
    )
    spans2 = v2["segments"][0]["spans"]
    assert [(s["char_start"], s["char_end"], s["source"], s["role"], s["subject_role"], s["certainty"]) for s in spans2] == [
        (0, 4, "speaker_role", "patient", "unknown", "direct"),
        (4, 10, "segment_override", "family", "patient", "reported"),
        (10, 14, "speaker_role", "pharmacist", "unknown", "direct"),
    ]
    # 機械原判定は残っている
    assert len(v2["segments"][0]["machine_spans"]) == 2
    assert len(v2["segments"][0]["override_history"]) == 1

    # cleared で発言例外を取り消すと ② に戻る
    with transaction(db):
        curation.set_segment_speaker_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=4, char_end=10, role="cleared",
            expected_version=1, operation_id="op-seg-clear-01", actor=actor, actor_context=ctx, now=now + 10,
        )
    v3 = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        include_history=True, actor_context=ctx, now=now + 11,
    )
    assert [(s["char_start"], s["char_end"], s["source"], s["role"]) for s in v3["segments"][0]["spans"]] == [
        (0, 7, "speaker_role", "patient"),
        (7, 14, "speaker_role", "pharmacist"),
    ]
    assert len(v3["segments"][0]["override_history"]) == 2

    # cleared で録音全体の S1 役割を取り消すと ③ 機械判定に戻る
    with transaction(db):
        curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            speaker_label="S1", role="cleared",
            expected_version=1, operation_id="op-role-s1-clr1", actor=actor, actor_context=ctx, now=now + 12,
        )
    v4 = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        include_history=True, actor_context=ctx, now=now + 13,
    )
    assert [(s["char_start"], s["char_end"], s["source"], s["role"]) for s in v4["segments"][0]["spans"]] == [
        (0, 7, "machine", "unknown"),
        (7, 14, "speaker_role", "pharmacist"),
    ]
    assert len(v4["speaker_role_history"]["S1"]) == 2
    # 取り消した話者は現在の役割に出さず、設定し直すための最新版だけを返す。
    assert "S1" not in v4["speaker_roles"]
    assert v4["speaker_role_versions"] == {"S1": 2, "S2": 1}


def test_a_role_can_be_saved_after_the_speakers_were_separated_again(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の発言"),), now=now)
    ctx = _session(actor)

    def separate(digest, at):
        with transaction(db):
            diarization.save_diarization_tx(
                db, audio_id=audio_id, transcript_version=1, config_digest=digest * 64, state="ready",
                spans=[{"segment_n": 0, "char_start": 0, "char_end": 5, "start_sample": 0, "end_sample": 16000,
                        "speaker_label": "S1", "kind": "single"}],
                actor=actor, registry=REGISTRY, now=at)

    def save(role, expected_version, at):
        with transaction(db):
            return curation.set_speaker_role_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                speaker_label="S1", role=role, expected_version=expected_version,
                operation_id=f"op-resep-{expected_version}", actor=actor, actor_context=ctx, now=at)

    def view(at):
        return curation.effective_speakers_for_segments(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            actor_context=ctx, now=at)

    separate("1", now + 3)
    save("patient", 0, now + 4)
    separate("2", now + 5)
    # 前の分離版の役割は使わないが、保存に要る版は返す。
    again = view(now + 6)
    assert again["speaker_roles"] == {}
    assert again["speaker_role_versions"] == {"S1": 1}
    assert save("family", again["speaker_role_versions"]["S1"], now + 7)["version"] == 2
    assert view(now + 8)["speaker_roles"]["S1"]["role"] == "family"


def test_an_assignment_belongs_to_the_separation_it_was_made_for(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = time.time() - 60.0
    audio_id = _recorded(db, actor, visit_id, now=now, statements=((0, 16000, "合成の発言"), (16000, 32000, "合成の返事")))
    ctx = _session(actor)

    def separate(digest, labels, at):
        with transaction(db):
            diarization.save_diarization_tx(
                db, audio_id=audio_id, transcript_version=1, config_digest=digest * 64, state="ready",
                spans=[{"segment_n": n, "char_start": 0, "char_end": 5, "start_sample": n * 16000,
                        "end_sample": (n + 1) * 16000, "speaker_label": label, "kind": "single"}
                       for n, label in enumerate(labels)],
                actor=actor, registry=REGISTRY, now=at)

    def save(label, role, expected_version, op, **more):
        return homecare_api.write(
            db, "audio.transcript.speaker_role",
            {"actor": actor, "patient": patient, "visit": visit_id, "audio": audio_id, "transcript_version": 1,
             "speaker_label": label, "role": role, "expected_version": expected_version, "operation_id": op, **more},
            registry=REGISTRY, allowed=None, actor_context=ctx)

    def ask(name):
        return homecare_api.read(
            db, name, {"patient": str(patient), "visit": str(visit_id), "audio": str(audio_id), "version": "1"},
            registry=REGISTRY, allowed=None, actor_context=ctx)

    # 分離前の版0は割当て可能な版ではない。
    with pytest.raises(Conflict, match="version_conflict"):
        save("S1", "family", 0, "op-sep-before-001", diarization_version=0)
    separate("1", ("S1", "S2"), now + 3)
    first = ask("transcript-speakers")
    assert (first["diarization_version"], first["roles_need_reassign"]) == (1, False)
    # 版を送らない画面と、版0を送る古い画面の割当ては受け付けない。
    for more in ({}, {"diarization_version": 0}, {"diarization_version": None}):
        with pytest.raises(Conflict, match="version_conflict"):
            save("S1", "family", 0, "op-sep-old-screen", **more)
    save("S1", "family", 0, "op-sep-first-0001", diarization_version=1)
    save("S2", "patient", 0, "op-sep-first-0002", diarization_version=1)
    # これまで版0で保存された割当て（行は残る）。
    db.execute(
        "INSERT INTO visit_transcript_speaker_roles(audio_id,visit_id,patient_id,transcript_version,diarization_version,"
        "speaker_label,role,display_name,operation_id,version,actor,created_at) VALUES(?,?,?,1,0,'S3','nurse','',"
        "'op-sep-version-0',1,?,?)", (audio_id, visit_id, patient, actor, now + 4))
    assert set(ask("transcript-speakers")["speaker_roles"]) == {"S1", "S2"}
    # S3 は今の話者に居ないので、付け直しを求め続けない。
    assert ask("transcript-speakers")["roles_need_reassign"] is False
    assert "roles_need_reassign" not in ask("transcript-segments")

    separate("2", ("S2", "S1"), now + 5)
    again = ask("transcript-speakers")
    assert (again["diarization_version"], again["speaker_roles"], again["roles_need_reassign"]) == (2, {}, True)
    listed = ask("transcript-segments")
    assert listed["roles_need_reassign"] is True
    assert all("speakers" not in item for item in listed["items"])
    # やり直しの前に開いた画面は、前の版を送るので断る。
    with pytest.raises(Conflict, match="version_conflict"):
        save("S1", "family", 1, "op-sep-stale-0001", diarization_version=1)
    save("S1", "patient", 1, "op-sep-again-0001", diarization_version=2)
    assert ask("transcript-speakers")["roles_need_reassign"] is True, "S2 は未割当て"
    save("S2", "cleared", 1, "op-sep-again-0002", diarization_version=2)
    done = ask("transcript-speakers")
    assert (set(done["speaker_roles"]), done["roles_need_reassign"]) == ({"S1"}, False)
    assert db.execute("SELECT count(*) FROM visit_transcript_speaker_roles").fetchone()[0] == 5


def test_an_unversioned_assignment_changes_the_whole_recording(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の発言"),), now=now)
    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="1" * 64, state="ready",
            spans=[{"segment_n": 0, "char_start": 0, "char_end": 5, "start_sample": 0, "end_sample": 16000,
                    "speaker_label": "S1", "kind": "single"}],
            actor=actor, registry=REGISTRY, now=now + 3)
    db.execute(
        "INSERT INTO visit_transcript_speaker_roles(audio_id,visit_id,patient_id,transcript_version,diarization_version,"
        "speaker_label,role,display_name,operation_id,version,actor,created_at) VALUES(?,?,?,1,0,'S1','nurse','',"
        "'op-impact-version-0',1,?,?)", (audio_id, visit_id, patient, actor, now + 4))
    (impact,) = curation.transcript_change_impacts(db, patient_id=patient, visit_id=visit_id, audio_id=audio_id)
    assert (impact["action"], impact["segment_n"], impact["char_start"]) == ("speaker_role", None, None)


def test_a_statement_keeps_its_role_but_not_its_voice_number_after_separating_again(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の発言"),), now=now)
    ctx = _session(actor)

    def separate(digest, at):
        with transaction(db):
            diarization.save_diarization_tx(
                db, audio_id=audio_id, transcript_version=1, config_digest=digest * 64, state="ready",
                spans=[{"segment_n": 0, "char_start": 0, "char_end": 5, "start_sample": 0, "end_sample": 16000,
                        "speaker_label": "S1", "kind": "single"}],
                actor=actor, registry=REGISTRY, now=at)

    def shown(at):
        (span,) = curation.effective_speakers_for_segments(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            actor_context=ctx, now=at)["segments"][0]["spans"]
        return span["source"], span["role"], span["speaker_label"]

    def save(at):
        with transaction(db):
            return curation.set_segment_speaker_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1, segment_n=0,
                speaker_label="S1", role="family", expected_version=0, operation_id="op-seg-voice-001",
                actor=actor, actor_context=ctx, now=at)

    separate("1", now + 3)
    first = save(now + 4)
    assert first["speaker_label"] == "S1" and save(now + 5) == first
    assert shown(now + 5) == ("segment_override", "family", "S1")
    separate("2", now + 6)
    assert shown(now + 7) == ("segment_override", "family", "")
    assert save(now + 7) == {**first, "speaker_label": ""}


def test_segment_override_works_without_diarization(db):
    db, actor, patient = _world(db, with_diarization_consent=False)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "前半話者と後半話者"),), now=now)
    ctx = _session(actor)

    # 話者分離同意なしでは匿名話者役割は設定できない。
    with pytest.raises(Conflict, match="audio_not_allowed"):
        with transaction(db):
            curation.set_speaker_role_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                speaker_label="S1", role="patient",
                expected_version=0, operation_id="op-nodiar-role1", actor=actor, actor_context=ctx, now=now + 4,
            )

    # 話者分離なしでも発言単位・範囲単位の手動例外は記録できる。
    with transaction(db):
        curation.set_segment_speaker_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, role="patient",
            expected_version=0, operation_id="op-nodiar-seg01", actor=actor, actor_context=ctx, now=now + 5,
        )
        curation.set_segment_speaker_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=5, char_end=9, role="caregiver", subject_role="patient", certainty="reported",
            expected_version=1, operation_id="op-nodiar-seg02", actor=actor, actor_context=ctx, now=now + 6,
        )

    view = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        actor_context=ctx, now=now + 7,
    )
    assert [(s["char_start"], s["char_end"], s["source"], s["role"], s["person_group"], s["certainty"]) for s in view["segments"][0]["spans"]] == [
        (0, 5, "segment_override", "patient", "patient", "direct"),
        (5, 9, "segment_override", "caregiver", "other", "reported"),
    ]


def test_the_statement_list_carries_assigned_speakers(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = time.time() - 60.0
    audio_id = _recorded(db, actor, visit_id, now=now, statements=((0, 16000, "合成の発言"), (16000, 32000, "合成の返事")))
    ctx = _session(actor)
    target = dict(patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1, actor=actor, actor_context=ctx)
    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="1" * 64, state="ready",
            spans=[{"segment_n": n, "char_start": 0, "char_end": 5, "start_sample": n * 16000, "end_sample": (n + 1) * 16000,
                    "speaker_label": f"S{n + 1}", "kind": "single"} for n in range(2)],
            actor=actor, registry=REGISTRY, now=now + 3)

    def listed():
        return homecare_api.read(
            db, "transcript-segments",
            {"patient": str(patient), "visit": str(visit_id), "audio": str(audio_id), "version": "1"},
            registry=REGISTRY, allowed=None, actor_context=ctx)["items"]

    def shown():
        return [[(s["source"], s["role"]) for s in item.get("speakers", ())] for item in listed()]

    plain = listed()
    assert all(set(item) == {"n", "start_sample", "end_sample", "text"} for item in plain)
    with transaction(db):
        curation.set_speaker_role_tx(db, **target, speaker_label="S1", role="patient", expected_version=0,
                                     operation_id="op-list-role-1", now=now + 4)
    assert shown() == [[("speaker_role", "patient")], []]
    assert listed()[1] == plain[1]
    # 発言ごとの割当ては、話者の役割より優先する。
    with transaction(db):
        curation.set_segment_speaker_tx(db, **target, segment_n=0, role="family", expected_version=0,
                                        operation_id="op-list-seg-1", now=now + 5)
    assert shown() == [[("segment_override", "family")], []]
    # 話者分離の同意を取り消すと、話者の役割は出さず、発言ごとの割当てだけを残す。
    with transaction(db):
        curation.set_segment_speaker_tx(db, **target, segment_n=0, role="cleared", expected_version=1,
                                        operation_id="op-list-seg-2", now=now + 6)
        curation.set_segment_speaker_tx(db, **target, segment_n=1, role="nurse", expected_version=0,
                                        operation_id="op-list-seg-3", now=now + 7)
    assert shown() == [[("speaker_role", "patient")], [("segment_override", "nurse")]]
    with transaction(db):
        diarization.revoke_tx(db, patient, revoked_on=visits.site_today(), expected_version=1, actor=actor)
    assert shown() == [[], [("segment_override", "nurse")]]


def test_idempotency_conflict_isolation_and_audit_privacy(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_a = _recorded(db, actor, visit_id, statements=((0, 16000, "録音Aの合成発言"),), now=now)
    audio_b = _recorded(db, actor, visit_id, statements=((0, 16000, "録音Bの合成発言"),), now=now + 10)
    ctx = _session(actor)

    patient_count_before = db.execute("SELECT count(*) FROM patients").fetchone()[0]
    staff_count_before = db.execute("SELECT count(*) FROM staff").fetchone()[0]
    keyperson_count_before = db.execute("SELECT count(*) FROM patient_keypersons").fetchone()[0]
    mcs_link_count_before = db.execute("SELECT count(*) FROM patient_mcs_links").fetchone()[0]

    secret_display = "合成秘密表示名XYZ"
    with transaction(db):
        first = curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_a, transcript_version=1,
            speaker_label="S1", role="family", display_name=secret_display,
            expected_version=0, operation_id="op-idem-role-01", actor=actor, actor_context=ctx, now=now + 20,
        )
        # 同一 operation_id 再送は冪等
        replay = curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_a, transcript_version=1,
            speaker_label="S1", role="family", display_name=secret_display,
            expected_version=0, operation_id="op-idem-role-01", actor=actor, actor_context=ctx, now=now + 21,
        )
    assert replay == first

    # 同一 operation_id で内容違いは version_conflict
    with pytest.raises(Conflict, match="version_conflict"):
        with transaction(db):
            curation.set_speaker_role_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_a, transcript_version=1,
                speaker_label="S1", role="nurse", display_name="",
                expected_version=0, operation_id="op-idem-role-01", actor=actor, actor_context=ctx, now=now + 22,
            )

    # 古い expected_version での新規書き込みは version_conflict
    with pytest.raises(Conflict, match="version_conflict"):
        with transaction(db):
            curation.set_speaker_role_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_a, transcript_version=1,
                speaker_label="S1", role="nurse",
                expected_version=0, operation_id="op-stale-ver-01", actor=actor, actor_context=ctx, now=now + 23,
            )

    # 別録音 audio_b へは一切波及しない
    view_b = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_b, transcript_version=1,
        actor_context=ctx, now=now + 24,
    )
    assert view_b["speaker_roles"] == {}

    # 台帳・名簿・MCSリンクへ一切自動登録しない
    assert db.execute("SELECT count(*) FROM patients").fetchone()[0] == patient_count_before
    assert db.execute("SELECT count(*) FROM staff").fetchone()[0] == staff_count_before
    assert db.execute("SELECT count(*) FROM patient_keypersons").fetchone()[0] == keyperson_count_before
    assert db.execute("SELECT count(*) FROM patient_mcs_links").fetchone()[0] == mcs_link_count_before

    # 監査ログに自由表示名や本文が残らない
    audits = db.execute("SELECT after_json FROM audit_events WHERE kind LIKE 'audio.transcript.%'").fetchall()
    assert audits
    for row in audits:
        payload = row["after_json"] or ""
        assert secret_display not in payload
        assert "録音Aの合成発言" not in payload
        parsed = json.loads(payload)
        assert parsed["has_display_name"] is True

    # 範囲外患者・未サインインを拒否
    with pytest.raises(ValueError, match="project_not_allowed"):
        curation.effective_speakers_for_segments(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_a, transcript_version=1,
            actor_context=ctx, allowed={999}, now=now + 25,
        )
    with pytest.raises(ValueError, match="auth_required"):
        curation.effective_speakers_for_segments(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_a, transcript_version=1,
            actor_context=None, now=now + 25,
        )


def test_retention_expiry_and_diarization_withdrawal_hide_and_purge(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の保持期限試験発言"),), now=now)
    ctx = _session(actor)

    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="2" * 64, state="ready",
            spans=[{
                "segment_n": 0, "char_start": 0, "char_end": 11,
                "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
            }],
            actor=actor, registry=REGISTRY, now=now + 3,
        )
        curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            speaker_label="S1", role="family", display_name="合成期限表示名",
            expected_version=0, operation_id="op-ret-role-001", actor=actor, actor_context=ctx, now=now + 4,
        )
        curation.set_segment_speaker_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=0, char_end=5, speaker_label="S1", role="family", display_name="合成発言表示名",
            subject_role="patient", certainty="reported",
            expected_version=0, operation_id="op-ret-seg-0001", actor=actor, actor_context=ctx, now=now + 5,
        )

    # 期限切れ時刻では purge 前でも即時非表示となる。
    expired_at = now + (audio.KEEP_DAYS + 1) * DAY
    expired_view = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        include_history=True, actor_context=ctx, now=expired_at,
    )
    assert expired_view["roles_visible"] is False
    assert expired_view["speaker_roles"] == {}
    assert expired_view["speaker_role_history"] == {}
    assert expired_view["segments"][0]["spans"][0]["display_name"] == ""
    assert expired_view["segments"][0]["spans"][0]["speaker_label"] == ""

    # purge_expired_roles_tx が追記クリアし、2回目は冪等に 0 件。
    with transaction(db):
        res1 = curation.purge_expired_roles_tx(db, reason="expired", registry=REGISTRY, now=expired_at)
        res2 = curation.purge_expired_roles_tx(db, reason="expired", registry=REGISTRY, now=expired_at + 1)
    assert res1["cleared_speaker_roles"] == 1
    assert res1["cleared_segment_names"] == 1
    assert res1["audio_ids"] == [audio_id]
    assert res2 == {"cleared_speaker_roles": 0, "cleared_segment_names": 0, "audio_ids": []}
    # 物理消去により匿名話者対応と表示名が DB に残らないこと。
    assert db.execute("SELECT count(*) FROM visit_transcript_speaker_roles WHERE audio_id=?", (audio_id,)).fetchone()[0] == 0
    assert [
        tuple(r)
        for r in db.execute(
            "SELECT speaker_label,display_name FROM visit_transcript_segment_speakers WHERE audio_id=?", (audio_id,)
        ).fetchall()
    ] == [("", "")]

    # 期限切れ後の新規 speaker_role 設定は拒否される。
    with pytest.raises(Conflict, match="audio_not_allowed"):
        with transaction(db):
            curation.set_speaker_role_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                speaker_label="S1", role="patient", display_name="再設定不可",
                expected_version=2, operation_id="op-ret-after-01", actor=actor, actor_context=ctx, now=expired_at + 2,
            )

    # 話者分離同意の撤回でも即時に非表示・破棄される。
    audio_id2 = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の同意撤回試験発言"),), now=now + 50)
    with transaction(db):
        curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id2, transcript_version=1,
            speaker_label="S2", role="nurse", display_name="合成訪問看護",
            expected_version=0, operation_id="op-wd-role-0001", actor=actor, actor_context=ctx, now=now + 55,
        )
        diarization.revoke_tx(
            db, patient, revoked_on=visits.site_today(), expected_version=1, actor=actor,
        )
        purged_wd = curation.purge_expired_roles_tx(
            db, reason="diarization_revoked", patient_id=patient, actor=actor, now=now + 56,
        )
    assert purged_wd["cleared_speaker_roles"] == 1
    wd_view = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id2, transcript_version=1,
        actor_context=ctx, now=now + 57,
    )
    assert wd_view["roles_visible"] is False
    assert wd_view["speaker_roles"] == {}

    # 原音削除（retention.discard_tx）でも即時非表示になる。
    with transaction(db):
        retention.discard_tx(db, reason="revoked", patient_id=patient, actor=actor, now=now + 60)
    assert curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id2, transcript_version=1,
        actor_context=ctx, now=now + 61,
    )["audio_playable"] is False


def test_names_on_statements_are_erased_when_the_separation_consent_is_withdrawn(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = time.time() - 60.0
    audio_id = _recorded(db, actor, visit_id, now=now, statements=((0, 16000, "合成の発言"),))
    ctx = _session(actor)
    target = dict(patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1, segment_n=0,
                  actor=actor, actor_context=ctx)

    def names():
        view = curation.effective_speakers_for_segments(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            include_history=True, actor_context=ctx)["segments"][0]
        return [row["display_name"] for row in (*view["spans"], *view["override_history"])]

    with transaction(db):
        curation.set_segment_speaker_tx(db, **target, role="family", display_name="合成の表示名", expected_version=0,
                                        operation_id="op-name-withdraw-1", now=now + 4)
    assert names() == ["合成の表示名"] * 2
    with transaction(db):
        diarization.revoke_tx(db, patient, revoked_on=visits.site_today(), expected_version=1, actor=actor)
    assert set(names()) == {""}, "消去の処理を待たずに、応答から外れる"
    with transaction(db):
        curation.purge_expired_roles_tx(db, reason="diarization_revoked", patient_id=patient, actor=actor)
    assert [tuple(row) for row in db.execute(
        "SELECT display_name,role FROM visit_transcript_segment_speakers WHERE audio_id=?", (audio_id,))] == [("", "family")]
    # 撤回後は、名前を付けて保存できない。役割だけは付けられる。
    with pytest.raises(Conflict, match="audio_not_allowed"):
        with transaction(db):
            curation.set_segment_speaker_tx(db, **target, role="family", display_name="合成の表示名", expected_version=1,
                                            operation_id="op-name-withdraw-2")


def test_switching_diarization_off_refuses_new_labels_and_hides_roles_without_deleting_them(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, now=now)
    assert diarization.screen_state(db, audio_id, 1, now=now + 3) == "none"
    with transaction(db):
        diarization.save_diarization_tx(db, audio_id=audio_id, transcript_version=1, config_digest="a" * 64,
                                        state="failed", spans=[], now=now + 3)
    assert diarization.screen_state(db, audio_id, 1, now=now + 4) == "failed"
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, False, actor)
    assert diarization.visible_spans(db, audio_id, 1, now=now + 4)["reason"] == "disabled"
    assert diarization.screen_state(db, audio_id, 1, now=now + 4) == "hidden"
    for write, extra in ((curation.set_speaker_role_tx, {"speaker_label": "S1", "role": "patient"}),
                         (curation.set_segment_speaker_tx, {"segment_n": 0, "speaker_label": "S1",
                                                            "role": "patient"})):
        with pytest.raises(Conflict, match="audio_not_allowed"), transaction(db):
            write(db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                  expected_version=0, operation_id="op-off-label-001", actor=actor, actor_context=_session(actor),
                  now=now + 5, **extra)


def _ready_speakers(db, audio_id, *, now):
    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="a" * 64, state="ready",
            spans=[{"segment_n": 0, "char_start": 0, "char_end": 5, "start_sample": 0, "end_sample": 16000,
                    "speaker_label": "S1", "kind": "single"}], now=now)


def test_switching_diarization_off_hides_saved_roles_and_keeps_the_rows(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0
    audio_id = _recorded(db, actor, visit_id, now=now)
    ctx = _session(actor)
    _ready_speakers(db, audio_id, now=now + 3)
    target = dict(patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1, actor_context=ctx)
    with transaction(db):
        curation.set_speaker_role_tx(db, speaker_label="S1", role="patient", display_name="合成ご本人",
                                     expected_version=0, operation_id="op-off-keep-001", actor=actor,
                                     now=now + 4, **target)
    assert curation.effective_speakers_for_segments(db, now=now + 5, **target)["speaker_roles"]
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, False, actor)
    view = curation.effective_speakers_for_segments(db, now=now + 6, **target)
    assert view["roles_visible"] is False and view["speaker_roles"] == {}
    assert not any(span["display_name"] or span["speaker_label"] for span in view["segments"][0]["spans"])
    assert db.execute("SELECT count(*) FROM visit_transcript_speaker_roles WHERE audio_id=?",
                      (audio_id,)).fetchone()[0] == 1
    with transaction(db):  # 番号を付けない発言単位の役割は書ける
        curation.set_segment_speaker_tx(db, segment_n=0, speaker_label="", role="family", expected_version=0,
                                        operation_id="op-off-keep-002", actor=actor, now=now + 7, **target)


def test_speakers_are_not_offered_while_off_even_before_any_diarization(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    audio_id = _recorded(db, actor, visit_id, now=1000.0)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, False, actor)
    view = curation.effective_speakers_for_segments(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        actor_context=_session(actor), now=1005.0)
    assert view["roles_visible"] is False


@pytest.mark.parametrize("case,expected", [
    ("failed_row", "failed"), ("job_of_newer_text", "failed"), ("text_not_ready", "none"), ("cancelled", "hidden"),
])
def test_the_list_and_the_text_screen_show_the_same_speaker_state(db, case, expected):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = time.time() - 60.0
    audio_id = _recorded(db, actor, visit_id, now=now)
    with transaction(db):
        diarization.save_diarization_tx(db, audio_id=audio_id, transcript_version=1, config_digest="a" * 64,
                                        state="failed", spans=[], now=now + 3)
    if case == "job_of_newer_text":
        db.execute("UPDATE visit_transcripts SET version=2 WHERE audio_id=?", (audio_id,))
        consent_id = db.execute("SELECT consent_id FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()[0]
        db.execute(
            "INSERT INTO visit_transcript_jobs(audio_id,audio_version,recording_consent_id,config_digest,"
            "diarizer_mode,stage,diarization_state,updated_at) VALUES(?,1,?,?,'none','done','failed',?)",
            (audio_id, consent_id, "b" * 64, now + 4))
    elif case == "text_not_ready":
        db.execute("UPDATE visit_transcripts SET state='failed',segment_count=0 WHERE audio_id=?", (audio_id,))
    elif case == "cancelled":
        db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (visit_id,))
    listed = manager.list_recordings(db, registry=REGISTRY, allowed=None, actor=actor,
                                     actor_context=_session(actor))["items"]
    shown = homecare_api.read(db, "transcript", {"patient": str(patient), "visit": str(visit_id)},
                              registry=REGISTRY, allowed=None, actor_context=_session(actor))["recordings"]
    assert [item["diarization_state"] for item in listed] == [expected]
    assert [item["diarization_state"] for item in shown] == [expected]
    if case in ("failed_row", "cancelled"):  # 現行の文字版に行がある場合は、1件の判定とも一致する
        assert diarization.screen_state(db, audio_id, 1) == expected
