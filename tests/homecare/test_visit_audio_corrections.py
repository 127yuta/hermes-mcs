"""訪問録音文字の原文保持訂正・確認状態・3D引用照合契約の試験（#1695）。完全合成データのみを使用する。"""
from __future__ import annotations

import base64
import json
import sqlite3
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_diarization_store as diarization
import homecare_audio_retention as retention
import homecare_catalog
import homecare_inference_runs as runs
import homecare_links as links
import homecare_records as records
import homecare_transcript_curation as curation
import homecare_transcription
import homecare_visits as visits
import pharmacy_conversation as conversation
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
TAG = "b" * 32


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
            "start_time": "11:00",
            "status": "planned",
        },
        actor=actor,
    )["visit_id"]


def _recorded(db, actor, visit_id, *, statements=((0, 16000, "合成の血圧は120て\u3099す"),), now=None):
    now = time.time() - 10.0 if now is None else now
    ctx = _session(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        for sec in range(2):
            audio.piece_tx(
                db, visit_id, seg["audio_id"], sec, base64.b64encode(b"\x07" * 32000).decode(),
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


def _world(db):
    actor = records.create(
        db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 31, actor=actor)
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


def test_append_only_triggers_and_raw_segment_immutability(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    raw = "合成の服薬は朝2錠"
    now = time.time() - 10.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, raw),), now=now)
    ctx = _session(actor)

    with transaction(db):
        corr = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=7, char_end=9, action="correct", corrected_text="1錠",
            heard_audio=True, expected_version=0, operation_id="op-corr-app-001",
            actor=actor, actor_context=ctx, now=now + 5,
        )

    # 原文テーブルは1文字も変更されない。
    seg_row = db.execute(
        "SELECT n,start_sample,end_sample,text FROM visit_transcript_segments WHERE audio_id=? AND n=0",
        (audio_id,),
    ).fetchone()
    assert dict(seg_row) == {"n": 0, "start_sample": 0, "end_sample": 16000, "text": raw}

    # 追記専用トリガーが UPDATE/DELETE を拒否する。
    for sql, params in (
        ("UPDATE visit_transcript_corrections SET corrected_text='改変' WHERE correction_id=?", (corr["correction_id"],)),
        ("DELETE FROM visit_transcript_corrections WHERE correction_id=?", (corr["correction_id"],)),
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(sql, params)


def test_correction_position_map_emoji_nfd_revert_and_origin_flags(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    # 絵文字 + NFD 結合文字（か + U+3099、た + U+3099）を含む合成原文
    raw = "薬💊をか\u3099朝に飲んた\u3099"
    assert len(raw) == 11
    now = time.time() - 10.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, raw),), now=now)
    ctx = _session(actor)

    v0 = curation.confirmed_segment_view(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, actor_context=ctx, now=now + 3,
    )
    assert v0["raw_text"] == raw
    assert v0["confirmed_text"] == raw
    assert v0["correction_version"] == 0
    assert v0["is_corrected"] is False
    assert v0["origin"] == "machine_asr"

    # [3, 5) = "か\u3099" -> "がちゃんと"、[5, 7) = "朝に" -> "夕方に"
    with transaction(db):
        c1 = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=3, char_end=5, action="correct", corrected_text="がちゃんと",
            heard_audio=True, expected_version=0, operation_id="op-nfd-corr-001",
            actor=actor, actor_context=ctx, now=now + 4,
        )
        c2 = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=5, char_end=7, action="correct", corrected_text="夕方に",
            heard_audio=False, expected_version=1, operation_id="op-nfd-corr-002",
            actor=actor, actor_context=ctx, now=now + 5,
        )

    v2 = curation.confirmed_segment_view(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, include_history=True, actor_context=ctx, now=now + 6,
    )
    assert v2["raw_text"] == raw
    assert v2["confirmed_text"] == "薬💊をがちゃんと夕方に飲んた\u3099"
    assert v2["correction_version"] == 2
    assert v2["is_corrected"] is True
    assert v2["origin"] == "human_corrected"
    assert len(v2["active_corrections"]) == 2

    # position_map が原文と確認文を隙間なく正確に対応付けている。
    pmap = v2["position_map"]
    assert pmap[0]["raw_start"] == 0 and pmap[-1]["raw_end"] == len(raw)
    assert pmap[0]["confirmed_start"] == 0 and pmap[-1]["confirmed_end"] == len(v2["confirmed_text"])
    reconstructed = []
    for entry in pmap:
        if entry["is_human_edit"]:
            assert entry["kind"] == "corrected"
            reconstructed.append(v2["confirmed_text"][entry["confirmed_start"]:entry["confirmed_end"]])
        else:
            assert entry["kind"] == "original"
            assert raw[entry["raw_start"]:entry["raw_end"]] == v2["confirmed_text"][entry["confirmed_start"]:entry["confirmed_end"]]
            reconstructed.append(raw[entry["raw_start"]:entry["raw_end"]])
    assert "".join(reconstructed) == v2["confirmed_text"]

    # c1 を元戻しすると c2 のみ適用中になる。
    with transaction(db):
        curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=3, char_end=5, action="revert", reverts_correction_id=c1["correction_id"],
            heard_audio=False, expected_version=2, operation_id="op-nfd-rev-0001",
            actor=actor, actor_context=ctx, now=now + 7,
        )
    v3 = curation.confirmed_segment_view(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, actor_context=ctx, now=now + 8,
    )
    assert v3["confirmed_text"] == "薬💊をか\u3099夕方に飲んた\u3099"
    assert v3["correction_version"] == 3
    assert [c["correction_id"] for c in v3["active_corrections"]] == [c2["correction_id"]]

    # c2 も元戻しすると原文に戻り is_corrected=False。
    with transaction(db):
        curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=5, char_end=7, action="revert", reverts_correction_id=c2["correction_id"],
            heard_audio=False, expected_version=3, operation_id="op-nfd-rev-0002",
            actor=actor, actor_context=ctx, now=now + 9,
        )
    v4 = curation.confirmed_segment_view(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, actor_context=ctx, now=now + 10,
    )
    assert v4["confirmed_text"] == raw
    assert v4["is_corrected"] is False
    assert v4["origin"] == "machine_asr"


def test_a_correction_outdates_the_conversation_draft_and_the_next_one_uses_it(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = time.time() - 10.0
    audio_id = _recorded(db, actor, visit_id, now=now, statements=(
        (0, 4000, "合成薬を1錠飲みました。"), (4000, 8000, "合成の雑音です。")))

    def material():
        data, revision = runs._material(db, conversation.PURPOSE, patient, visit_id, None)
        return [(row["text"], row["length"]) for row in json.loads(data["turns"])], revision

    def add(segment_n, action, **extra):
        with transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                segment_n=segment_n, action=action, expected_version=0, operation_id=f"op-draft-{segment_n}",
                actor=actor, actor_context=_session(actor), now=now + 4, **extra)

    turns, first = material()
    assert turns[0] == ("合成薬を1錠飲みました。", 12) and material()[1] == first
    add(0, "correct", char_start=4, char_end=5, corrected_text="12")
    turns, second = material()
    assert turns[0] == ("合成薬を12錠飲みました。", 13) and second != first
    # 聞き取れない印は文を変えないが、前の下書きは古くなる。
    add(1, "inaudible", char_start=3, char_end=5)
    after, third = material()
    assert after == turns and third != second


def test_the_statement_list_carries_saved_corrections(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = time.time() - 10.0
    audio_id = _recorded(db, actor, visit_id, now=now, statements=(
        (0, 4000, "合成薬を1錠"), (4000, 8000, "合成の発言"), (8000, 12000, "合成の雑音")))
    ctx = _session(actor)

    def listed(version=1, actor_context=ctx, allowed=None):
        return homecare_api.read(
            db, "transcript-segments",
            {"patient": str(patient), "visit": str(visit_id), "audio": str(audio_id), "version": str(version)},
            registry=REGISTRY, allowed=allowed, actor_context=actor_context)["items"]

    def add(segment_n, expected_version, action, **extra):
        with transaction(db):
            return curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                segment_n=segment_n, action=action, expected_version=expected_version,
                operation_id=f"op-list-{segment_n}-{expected_version}", actor=actor, actor_context=ctx, now=now + 4, **extra)

    plain = listed()
    assert all(set(item) == {"n", "start_sample", "end_sample", "text"} for item in plain)
    saved = add(0, 0, "correct", char_start=4, char_end=5, corrected_text="2")
    add(2, 0, "inaudible", char_start=3, char_end=5)
    first, second, third = listed()
    view = curation.confirmed_segment_view(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1, segment_n=0, actor_context=ctx)
    # 既存の欄は認識原文のまま残し、確認文と訂正の全項目を足す。
    assert {key: first[key] for key in plain[0]} == plain[0]
    assert (first["confirmed_text"], first["is_corrected"], first["correction_version"]) == ("合成薬を2錠", True, 1)
    for key in ("raw_text", "position_map", "active_corrections", "latest_correction_version"):
        assert first[key] == view[key]
    assert second == plain[1]
    assert (third["is_corrected"], third["confirmed_text"], len(third["inaudible_spans"])) == (False, "合成の雑音", 1)
    # 取り消すと原文に戻るが、次の訂正に要る版は進んだまま返す。
    add(0, 1, "revert", char_start=4, char_end=5, reverts_correction_id=saved["correction_id"])
    first = listed()[0]
    assert (first["confirmed_text"], first["is_corrected"], first["latest_correction_version"]) == ("合成薬を1錠", False, 2)
    # 版・サインイン・患者範囲の条件は変わらない。
    with pytest.raises(ValueError, match="not_found"):
        listed(version=2)
    with pytest.raises(ValueError):
        listed(actor_context=None)
    with pytest.raises(ValueError):
        listed(allowed={999})


def test_overlap_conflict_idempotency_digest_and_audit_privacy(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    raw = "合成の血圧は140でした"
    now = time.time() - 10.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, raw),), now=now)
    ctx = _session(actor)

    secret_correction = "合成秘密訂正値135"
    with transaction(db):
        c1 = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=6, char_end=9, action="correct", corrected_text=secret_correction,
            heard_audio=True, expected_version=0, operation_id="op-ovlp-corr-01",
            actor=actor, actor_context=ctx, now=now + 4,
        )
        # 同一 operation_id 再送は冪等。
        c1_again = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=6, char_end=9, action="correct", corrected_text=secret_correction,
            heard_audio=True, expected_version=0, operation_id="op-ovlp-corr-01",
            actor=actor, actor_context=ctx, now=now + 5,
        )
    assert c1_again == c1

    # 重なった未取消訂正に対する新規訂正は version_conflict。
    with pytest.raises(Conflict, match="version_conflict"):
        with transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                segment_n=0, char_start=7, char_end=10, action="correct", corrected_text="130で",
                heard_audio=False, expected_version=1, operation_id="op-ovlp-corr-02",
                actor=actor, actor_context=ctx, now=now + 6,
            )

    # 指紋不一致は version_conflict。
    with pytest.raises(Conflict, match="version_conflict"):
        with transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                segment_n=0, char_start=0, char_end=2, action="needs_check",
                expected_version=1, operation_id="op-bad-digest-1",
                actor=actor, actor_context=ctx, now=now + 6, original_digest="f" * 64,
            )

    # 元戻し後は同範囲への再訂正が可能。二重元戻しは already_reversed、元戻しの元戻しは not_reversible。
    with transaction(db):
        rev = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=6, char_end=9, action="revert", reverts_correction_id=c1["correction_id"],
            expected_version=1, operation_id="op-ovlp-rev-001",
            actor=actor, actor_context=ctx, now=now + 7,
        )
    with pytest.raises(Conflict, match="already_reversed"):
        with transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                segment_n=0, char_start=6, char_end=9, action="revert", reverts_correction_id=c1["correction_id"],
                expected_version=2, operation_id="op-ovlp-rev-002",
                actor=actor, actor_context=ctx, now=now + 8,
            )
    with pytest.raises(Conflict, match="not_reversible"):
        with transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                segment_n=0, char_start=6, char_end=9, action="revert", reverts_correction_id=rev["correction_id"],
                expected_version=2, operation_id="op-ovlp-rev-003",
                actor=actor, actor_context=ctx, now=now + 8,
            )
    with transaction(db):
        c2 = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=6, char_end=9, action="correct", corrected_text="132",
            expected_version=2, operation_id="op-ovlp-corr-03",
            actor=actor, actor_context=ctx, now=now + 9,
        )
    assert c2["version"] == 3

    # 監査ログに原文も訂正本文も複製されない。
    audits = db.execute("SELECT after_json FROM audit_events WHERE kind='audio.transcript.correction'").fetchall()
    assert len(audits) == 3
    for row in audits:
        text_json = row["after_json"] or ""
        assert raw not in text_json
        assert secret_correction not in text_json
        assert "132" not in text_json
        parsed = json.loads(text_json)
        assert {"patient_id", "visit_id", "audio_id", "segment_n", "char_start", "char_end", "action"} <= set(parsed)


def test_heard_audio_rejected_after_audio_deleted_or_expired(db):
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    now = time.time() - 10.0
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の聞き直し確認文"),), now=now)
    ctx = _session(actor)

    # 原音消去後は heard_audio=True を拒否し、heard_audio=False のみ受け付ける。
    with transaction(db):
        retention.discard_tx(db, reason="revoked", patient_id=patient, actor=actor, now=now + 4)

    with pytest.raises(Conflict, match="audio_not_allowed"):
        with transaction(db):
            curation.add_correction_tx(
                db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
                segment_n=0, char_start=0, char_end=3, action="inaudible",
                heard_audio=True, expected_version=0, operation_id="op-heard-del-01",
                actor=actor, actor_context=ctx, now=now + 5,
            )

    with transaction(db):
        ok = curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=0, char_end=3, action="inaudible",
            heard_audio=False, expected_version=0, operation_id="op-heard-del-02",
            actor=actor, actor_context=ctx, now=now + 6,
        )
    assert ok["heard_audio"] is False


def test_resolve_transcript_reference_and_change_impacts_contract(db, monkeypatch):
    # 訂正値「125」が実行時刻の桁と偶然一致しないよう、録音と再生期限の判定に同じ時計を使う。
    now = 1_800_000_000.0
    monkeypatch.setattr(time, "time", lambda: now + 10)
    db, actor, patient = _world(db)
    visit_id = _new_visit(db, actor, patient)
    raw = "合成の血糖値は朝110でした"
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, raw),), now=now)
    ctx = _session(actor)

    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="3" * 64, state="ready",
            spans=[{
                "segment_n": 0, "char_start": 0, "char_end": len(raw),
                "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
            }],
            actor=actor, registry=REGISTRY, now=now + 2,
        )

    v0 = curation.confirmed_segment_view(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, actor_context=ctx, now=now + 3,
    )
    # correction_version=0 の正常照合
    ref0 = curation.resolve_transcript_reference(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, correction_version=0, start=3, end=11, digest=v0["source_digest"],
        actor_context=ctx, allowed={31},
    )
    assert ref0["ok"] is True
    assert ref0["stale"] is False
    assert ref0["reason"] is None
    assert ref0["body"] == raw
    assert ref0["excerpt"] == "血糖値は朝110"
    assert ref0["is_corrected"] is False
    assert ref0["has_gap"] is False
    assert ref0["playable"] is True
    assert ref0["recorded_at"] is not None

    # 訂正 v1 と役割変更・発言例外を追加
    with transaction(db):
        curation.set_speaker_role_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            speaker_label="S1", role="patient", display_name="合成秘密氏名",
            expected_version=0, operation_id="op-3d-role-0001", actor=actor, actor_context=ctx, now=now + 4,
        )
        curation.set_segment_speaker_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=0, char_end=5, role="family", display_name="合成秘密家族",
            subject_role="patient", certainty="reported",
            expected_version=0, operation_id="op-3d-seg-00001", actor=actor, actor_context=ctx, now=now + 5,
        )
        curation.add_correction_tx(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, char_start=8, char_end=11, action="correct", corrected_text="125",
            heard_audio=True, expected_version=0, operation_id="op-3d-corr-0001",
            actor=actor, actor_context=ctx, now=now + 6,
        )

    v1 = curation.confirmed_segment_view(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, actor_context=ctx, now=now + 7,
    )
    # 最新確認版 v1 は ok=True, stale=False
    ref1 = curation.resolve_transcript_reference(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, correction_version=1, start=3, end=11, digest=v1["source_digest"],
        actor_context=ctx, allowed={31},
    )
    assert ref1["ok"] is True
    assert ref1["stale"] is False
    assert ref1["body"] == "合成の血糖値は朝125でした"
    assert ref1["excerpt"] == "血糖値は朝125"
    assert ref1["is_corrected"] is True

    # 旧確認版 v0 は原文そのままを検証しつつ stale=True を返す
    ref0_stale = curation.resolve_transcript_reference(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, correction_version=0, start=3, end=11, digest=v0["source_digest"],
        actor_context=ctx, allowed={31},
    )
    assert ref0_stale["ok"] is True
    assert ref0_stale["stale"] is True
    assert ref0_stale["reason"] == "superseded"
    assert ref0_stale["body"] == raw

    # 権限なし・範囲外・版不一致・指紋不一致・範囲外文字位置はすべて ok=False, stale=True, body=""
    refusals = [
        dict(correction_version=1, start=3, end=11, digest=v1["source_digest"], actor_context=None, allowed={31}),
        dict(correction_version=1, start=3, end=11, digest=v1["source_digest"], actor_context=ctx, allowed={999}),
        dict(correction_version=2, start=3, end=11, digest=v1["source_digest"], actor_context=ctx, allowed={31}),
        dict(correction_version=1, start=3, end=11, digest="0" * 64, actor_context=ctx, allowed={31}),
        dict(correction_version=1, start=0, end=999, digest=v1["source_digest"], actor_context=ctx, allowed={31}),
    ]
    for case in refusals:
        ans = curation.resolve_transcript_reference(
            db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
            segment_n=0, **case,
        )
        assert ans["ok"] is False
        assert ans["stale"] is True
        assert ans["body"] == ""
        assert ans["excerpt"] == ""
        assert ans["source_digest"] == ""

    # transcript_change_impacts は本文・表示名を一切含まず変更範囲一覧を返す。
    impacts = curation.transcript_change_impacts(db, patient_id=patient, visit_id=visit_id, audio_id=audio_id)
    assert len(impacts) == 3
    serialized = json.dumps(impacts, ensure_ascii=False)
    for forbidden in (raw, "125", "合成秘密氏名", "合成秘密家族", "S1"):
        assert forbidden not in serialized
    expected = [
        {"action": "speaker_role", "segment_n": 0, "char_start": 0, "char_end": len(raw),
         "correction_version": None, "created_at": now + 4},
        {"action": "segment_speaker_role", "segment_n": 0, "char_start": 0, "char_end": 5,
         "correction_version": None, "created_at": now + 5},
        {"action": "correct", "segment_n": 0, "char_start": 8, "char_end": 11,
         "correction_version": 1, "created_at": now + 6},
    ]
    assert impacts == expected
    # 辞書の等値比較だけでは True と 1、整数と浮動小数点数を区別できない。
    for item, wanted in zip(impacts, expected, strict=True):
        for key, value in wanted.items():
            assert type(item[key]) is type(value)

    # オフサイト除外後は ok=False, stale=True, reason="offsite_excluded", body=""
    db.execute("DELETE FROM visit_transcript_segments WHERE audio_id=?", (audio_id,))
    db.execute("UPDATE visit_transcripts SET state='offsite_excluded',segment_count=0 WHERE audio_id=?", (audio_id,))
    ref_offsite = curation.resolve_transcript_reference(
        db, patient_id=patient, visit_id=visit_id, audio_id=audio_id, transcript_version=1,
        segment_n=0, correction_version=1, start=3, end=11, digest=v1["source_digest"],
        actor_context=ctx, allowed={31},
    )
    assert ref_offsite["ok"] is False
    assert ref_offsite["stale"] is True
    assert ref_offsite["reason"] == "offsite_excluded"
    assert ref_offsite["body"] == ""
    assert curation.transcript_change_impacts(db, patient_id=patient, visit_id=visit_id, audio_id=audio_id) == []
