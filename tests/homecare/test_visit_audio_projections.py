"""VA23 (#1682): ページ単位の話者投影（homecare_transcript_projections.read_segment_speakers）の検証。

完全合成の台帳・合成の発言・合成の話者区間のみを使い、既存の segments() 契約維持・バッチSQL・
サイズ/件数上限切り詰め・可視制御（未実行・同意撤回・期限切れ・オフサイト除外・破損）を検証する。
"""
from __future__ import annotations

import base64
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_diarization_store as diarization
import homecare_audio_retention as retention
import homecare_catalog
import homecare_links as links
import homecare_modules
import homecare_records as records
import homecare_sessions as sessions
import homecare_store
import homecare_testkit
import homecare_transcript_projections as projections
import homecare_transcription
import homecare_visits as visits
from homecare_store import transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
TAG = "d" * 32


@pytest.fixture(autouse=True)
def transcription_ready(monkeypatch):
    monkeypatch.setattr(homecare_transcription, "ready", lambda db, **kwargs: True)


def _session(actor, *, session_id=None):
    ctx = {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": TAG}
    if session_id is not None:
        ctx["session_id"] = session_id
    return ctx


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
            "start_time": "09:00",
            "status": "planned",
        },
        actor=actor,
    )["visit_id"]


def _recorded(db, actor, visit_id, *, statements, seconds=4, now=1000.0):
    ctx = _session(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        for sec in range(seconds):
            audio.piece_tx(
                db, visit_id, seg["audio_id"], sec, base64.b64encode(b"\x02" * 32000).decode(),
                actor=actor, actor_context=ctx, now=now + sec + 1,
            )
        audio.stop_tx(db, visit_id, seg["audio_id"], seconds - 1, actor=actor, actor_context=ctx, reason="stopped", now=now + seconds)
    audio_id = seg["audio_id"]
    db.execute(
        "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
        "VALUES(?,1,?,?,?,1,1)",
        (audio_id, "0" * 64, "ready" if statements else "silent", len(statements)),
    )
    if statements:
        db.executemany(
            "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,?,?,?,?)",
            [(audio_id, n, start, end, text) for n, (start, end, text) in enumerate(statements)],
        )
    return audio_id


def _save_spans(db, actor, audio_id, spans, *, transcript_version=1, state="ready", now=1010.0):
    with transaction(db):
        return diarization.save_diarization_tx(
            db,
            audio_id=audio_id,
            transcript_version=transcript_version,
            config_digest="a" * 64,
            state=state,
            spans=spans,
            actor=actor,
            registry=REGISTRY,
            now=now,
        )


@pytest.fixture
def world(db):
    actor = records.create(
        db, "staff", {"name": "合成 職員A", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    other_patient = records.create(
        db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 11, actor=actor)
    links.link(db, other_patient, 12, actor=actor)
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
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
        with transaction(db):
            diarization.record_tx(
                db,
                pid,
                {
                    "explained_on": visits.site_today(),
                    "explanation_version": "v1",
                    "recipient": "self",
                    "decision": "agreed",
                },
                expected_version=0,
                actor=actor,
            )
    return db, actor, patient, other_patient


@pytest.mark.parametrize("total", [0, 1, 99, 100, 101, 200, 201])
def test_page_boundaries_match_read_segments_and_preserve_order(world, total):
    db, actor, patient, _other = world
    visit_id = _new_visit(db, actor, patient)
    statements = tuple((n * 100, n * 100 + 80, f"合成発言{n:03d}") for n in range(total))
    seconds = max(2, (total * 100) // 16000 + 2)
    audio_id = _recorded(db, actor, visit_id, statements=statements, seconds=seconds, now=1000.0)

    if total > 0:
        spans = []
        for n, (start, end, text) in enumerate(statements):
            # 同一発言に2区間（複数話者・重複）を入れても発言行数・順序が変わらないことを検証する。
            mid_char = max(1, len(text) // 2)
            mid_sample = start + (end - start) // 2
            spans.append({
                "segment_n": n, "char_start": 0, "char_end": mid_char,
                "start_sample": start, "end_sample": mid_sample,
                "speaker_label": "S1", "kind": "single",
            })
            spans.append({
                "segment_n": n, "char_start": mid_char, "char_end": len(text),
                "start_sample": mid_sample, "end_sample": end,
                "speaker_label": "S2", "kind": "overlap", "candidates": ["S1", "S2"],
            })
        _save_spans(db, actor, audio_id, spans, now=1010.0)

    collected_items = []
    after = -1
    while True:
        params = {"patient": str(patient), "visit": str(visit_id), "audio": str(audio_id), "version": "1"}
        if after >= 0:
            params["after"] = str(after)
        legacy = homecare_api.read(
            db, "transcript-segments", params, registry=REGISTRY, allowed={11}, actor_context=_session(actor),
        )
        proj = projections.read_segment_speakers(
            db, visit_id, patient, audio_id, 1,
            after=after, limit=100, now=1020.0, actor_context=_session(actor), allowed={11},
        )
        assert proj["items"] == legacy["items"]
        assert proj["next"] == legacy["next"]
        if total == 0:
            assert proj["diarization_visible"] is False
            assert proj["spans_by_segment"] == {}
        else:
            assert proj["diarization_visible"] is True
            page_ns = {item["n"] for item in proj["items"]}
            assert set(proj["spans_by_segment"].keys()) == page_ns
            for n in page_ns:
                assert len(proj["spans_by_segment"][n]) == 2
        collected_items.extend(proj["items"])
        if proj["next"] is None:
            break
        after = proj["next"]

    assert [item["n"] for item in collected_items] == list(range(total))


def test_single_batch_span_query_no_n_plus_one(world):
    db, actor, patient, _other = world
    visit_id = _new_visit(db, actor, patient)
    statements = tuple((n * 100, n * 100 + 80, f"合成発言{n:03d}") for n in range(150))
    audio_id = _recorded(db, actor, visit_id, statements=statements, seconds=4, now=1000.0)
    spans = [
        {
            "segment_n": n, "char_start": 0, "char_end": len(text),
            "start_sample": start, "end_sample": end,
            "speaker_label": "S1", "kind": "single",
        }
        for n, (start, end, text) in enumerate(statements)
    ]
    _save_spans(db, actor, audio_id, spans, now=1010.0)

    def trace_span_queries(limit):
        queries = []
        db.set_trace_callback(queries.append)
        try:
            res = projections.read_segment_speakers(
                db, visit_id, patient, audio_id, 1,
                after=-1, limit=limit, now=1020.0, actor_context=_session(actor), allowed={11},
            )
        finally:
            db.set_trace_callback(None)
        span_selects = [
            q for q in queries
            if "FROM visit_transcript_speaker_spans" in q and "count(*)" not in q.lower()
        ]
        return res, span_selects

    res_1, q_1 = trace_span_queries(1)
    res_100, q_100 = trace_span_queries(100)
    assert len(q_1) == 1
    assert len(q_100) == 1
    assert "BETWEEN" in q_100[0].upper()
    assert len(res_1["spans_by_segment"]) == 1
    assert len(res_100["spans_by_segment"]) == 100
    assert 100 not in res_100["spans_by_segment"]


def test_out_of_page_integrity_checks_and_truncation_limits(world):
    db, actor, patient, _other = world
    visit_id = _new_visit(db, actor, patient)
    statements = tuple((n * 100, n * 100 + 80, f"合成発言{n:03d}") for n in range(105))
    audio_id = _recorded(db, actor, visit_id, statements=statements, seconds=4, now=1000.0)
    spans = [
        {
            "segment_n": n, "char_start": 0, "char_end": len(text),
            "start_sample": start, "end_sample": end,
            "speaker_label": "S1", "kind": "single",
            "candidates": ["S1", "S2"],
        }
        for n, (start, end, text) in enumerate(statements)
    ]
    _save_spans(db, actor, audio_id, spans, now=1010.0)

    # 件数上限による切り詰め
    capped_spans = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1,
        after=-1, limit=100, now=1020.0, actor_context=_session(actor), max_page_spans=10,
    )
    assert capped_spans["diarization_visible"] is True
    assert capped_spans["truncated"] is True
    assert capped_spans["truncated_reason"] == "max_page_spans"
    assert capped_spans["span_count"] == 10
    assert len(capped_spans["items"]) == 100  # 発言自体は切り詰めない

    # バイトサイズ上限による切り詰め
    capped_bytes = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1,
        after=-1, limit=100, now=1020.0, actor_context=_session(actor), max_page_bytes=400,
    )
    assert capped_bytes["diarization_visible"] is True
    assert capped_bytes["truncated"] is True
    assert capped_bytes["truncated_reason"] == "max_page_bytes"
    assert 0 < capped_bytes["span_count"] < 100
    assert len(capped_bytes["items"]) == 100

    # ページ外（n=103）の総数不一致・型破損も既存 segments() 同様に検出される。
    db.execute("UPDATE visit_transcripts SET segment_count=106 WHERE audio_id=?", (audio_id,))
    with pytest.raises(ValueError, match="invalid_fields"):
        projections.read_segment_speakers(
            db, visit_id, patient, audio_id, 1, after=-1, limit=100, now=1020.0, actor_context=_session(actor),
        )
    db.execute("UPDATE visit_transcripts SET segment_count=105 WHERE audio_id=?", (audio_id,))
    db.execute("UPDATE visit_transcript_segments SET n='broken' WHERE audio_id=? AND n=103", (audio_id,))
    with pytest.raises(TypeError):
        projections.read_segment_speakers(
            db, visit_id, patient, audio_id, 1, after=-1, limit=100, now=1020.0, actor_context=_session(actor),
        )


def test_visibility_gates_hide_speakers_while_keeping_transcript_readable(world):
    db, actor, patient, other_patient = world
    visit_id = _new_visit(db, actor, patient)
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の会話テキスト"),), now=1000.0)

    # 未実行
    unprocessed = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1, now=1010.0, actor_context=_session(actor), allowed={11},
    )
    assert unprocessed["diarization_visible"] is False
    assert unprocessed["diarization_state"] == "unprocessed"
    assert unprocessed["spans_by_segment"] == {}
    assert unprocessed["items"][0]["text"] == "合成の会話テキスト"

    # 話者区間を保存すると可視になる
    _save_spans(db, actor, audio_id, [{
        "segment_n": 0, "char_start": 0, "char_end": 9,
        "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
    }], now=1010.0)
    visible = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1, now=1020.0, actor_context=_session(actor), allowed={11},
    )
    assert visible["diarization_visible"] is True
    assert visible["spans_by_segment"][0][0]["speaker_label"] == "S1"

    # 期限切れでは非表示（文字は継続閲覧）
    expired = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1, now=1000.0 + 31 * DAY, actor_context=_session(actor), allowed={11},
    )
    assert expired["diarization_visible"] is False
    assert expired["diarization_reason"] == "expired"
    assert expired["spans_by_segment"] == {}
    assert expired["items"][0]["text"] == "合成の会話テキスト"

    # オフサイト除外では非表示（文字は継続閲覧）
    db.execute(
        "UPDATE visit_transcript_diarizations SET state='offsite_excluded',segment_count=0 WHERE audio_id=?",
        (audio_id,),
    )
    offsite = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1, now=1020.0, actor_context=_session(actor), allowed={11},
    )
    assert offsite["diarization_visible"] is False
    assert offsite["diarization_state"] == "offsite_excluded"
    assert offsite["spans_by_segment"] == {}
    assert offsite["items"][0]["text"] == "合成の会話テキスト"

    # 話者分離の同意撤回では非表示（文字は継続閲覧）
    db.execute(
        "UPDATE visit_transcript_diarizations SET state='ready',segment_count=1 WHERE audio_id=?",
        (audio_id,),
    )
    with transaction(db):
        diarization.revoke_tx(
            db, patient, revoked_on=visits.site_today(), expected_version=1, actor=actor,
        )
    revoked = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1, now=1020.0, actor_context=_session(actor), allowed={11},
    )
    assert revoked["diarization_visible"] is False
    assert revoked["diarization_reason"] == "withdrawn"
    assert revoked["spans_by_segment"] == {}
    assert revoked["items"][0]["text"] == "合成の会話テキスト"

    # 未サインイン・失効セッション・範囲外・別患者は拒否
    with pytest.raises(ValueError, match="auth_required"):
        projections.read_segment_speakers(db, visit_id, patient, audio_id, 1, now=1020.0, actor_context=None)
    with transaction(db):
        db.execute("UPDATE staff SET tailscale_login='staff-a@example.com' WHERE staff_id=?", (actor,))
        sessions.create_session(db, actor, "staff-a@example.com", now=1000.0)
        sid = db.execute("SELECT rowid AS session_id FROM staff_sessions WHERE staff_id=?", (actor,)).fetchone()["session_id"]
        db.execute("UPDATE staff_sessions SET revoked_at=1005.0 WHERE rowid=?", (sid,))
    with pytest.raises(ValueError, match="auth_required"):
        projections.read_segment_speakers(
            db, visit_id, patient, audio_id, 1, now=1020.0, actor_context=_session(actor, session_id=sid),
        )
    with pytest.raises(ValueError, match="project_not_allowed"):
        projections.read_segment_speakers(
            db, visit_id, patient, audio_id, 1, now=1020.0, actor_context=_session(actor), allowed={12},
        )
    with pytest.raises(ValueError, match="not_found"):
        projections.read_segment_speakers(
            db, visit_id, other_patient, audio_id, 1, now=1020.0, actor_context=_session(actor),
        )
    with pytest.raises(ValueError, match="not_found"):
        projections.read_segment_speakers(
            db, visit_id, patient, audio_id, 2, now=1020.0, actor_context=_session(actor),
        )

    # 録音削除後も文字は閲覧でき、話者分離は非表示のまま。
    with transaction(db):
        retention.discard_tx(db, reason="revoked", patient_id=patient, actor=actor, now=1030.0)
    after_audio_del = projections.read_segment_speakers(
        db, visit_id, patient, audio_id, 1, now=1035.0, actor_context=_session(actor),
    )
    assert after_audio_del["diarization_visible"] is False
    assert after_audio_del["items"][0]["text"] == "合成の会話テキスト"


def test_corrupted_span_fails_closed_and_old_db_stays_readable(tmp_path):
    core_before = homecare_testkit.through(homecare_modules.CORE, "delivered_documents", tmp_path / "core_0085")
    old_modules = (core_before, *REGISTRY.modules[1:])
    old_path = tmp_path / "legacy_proj.db"
    db = homecare_store.connect(old_path, old_modules)
    try:
        actor = records.create(
            db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
            actor=None, registry=REGISTRY,
        )["staff_id"]
        patient = records.create(
            db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
        )["patient_id"]
        _set_flag(db, audio.ENABLED_KEY, True, actor)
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
        visit_id = _new_visit(db, actor, patient)
        audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "旧DBの会話"),), now=1000.0)
        res = projections.read_segment_speakers(
            db, visit_id, patient, audio_id, 1, now=1010.0, actor_context=_session(actor),
        )
        assert res["diarization_visible"] is False
        assert res["diarization_reason"] == "not_migrated"
        assert res["items"][0]["text"] == "旧DBの会話"
    finally:
        db.close()

    # 現行スキーマで破損した区間（char_end 超過）を fail-closed で非表示にする。
    upgraded = homecare_store.connect(old_path, REGISTRY.modules)
    try:
        _set_flag(upgraded, diarization.DIARIZATION_ENABLED_KEY, True, actor)
        with transaction(upgraded):
            diarization.record_tx(
                upgraded,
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
        _save_spans(upgraded, actor, audio_id, [{
            "segment_n": 0, "char_start": 0, "char_end": 5,
            "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
        }], now=1010.0)
        upgraded.execute("UPDATE visit_transcript_speaker_spans SET char_end=99 WHERE audio_id=?", (audio_id,))
        corrupted = projections.read_segment_speakers(
            upgraded, visit_id, patient, audio_id, 1, now=1020.0, actor_context=_session(actor),
        )
        assert corrupted["diarization_visible"] is False
        assert corrupted["diarization_reason"] == "corrupted"
        assert corrupted["spans_by_segment"] == {}
        assert corrupted["items"][0]["text"] == "旧DBの会話"
    finally:
        upgraded.close()


@pytest.mark.parametrize("route,extra", [
    ("transcript-segments", "limit"),
    ("transcript-segment-confirmed", "correction_version"),
    ("transcript-segment-confirmed", "include_history"),
])
def test_text_reads_refuse_arguments_they_would_ignore(world, route, extra):
    db, actor, patient, _other = world
    visit_id = _new_visit(db, actor, patient)
    audio_id = _recorded(db, actor, visit_id, statements=((0, 16000, "合成の発言です"),), now=time.time() - 60.0)
    params = {"patient": str(patient), "visit": str(visit_id), "audio": str(audio_id), "version": "1"}
    if route == "transcript-segment-confirmed":
        params["segment"] = "0"

    def read(query):
        return homecare_api.read(db, route, query, registry=REGISTRY, allowed={11}, actor_context=_session(actor))

    read(params)
    with pytest.raises(records.InvalidFields) as refused:
        read({**params, extra: "1"})
    assert refused.value.fields == [extra]
