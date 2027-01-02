"""VA11: 単語時刻配列と話者区間の O(W+D) 統合規則・重複非複製・不明保持・文字不変を検証する。"""
from __future__ import annotations

import base64
import copy
import hashlib

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_diarization_score as diar_score
import homecare_audio_diarization_store as diar_store
import homecare_audio_diarizer as diar
import homecare_audio_merge as merge
import homecare_catalog
import homecare_links as links
import homecare_modules
import homecare_records as records
import homecare_transcription
import homecare_visits as visits
from homecare_store import transaction

SR = merge.SAMPLE_RATE
REGISTRY = homecare_catalog.registry(["pharmacy"])


def _word(
    idx: int,
    seg_n: int,
    cs: int,
    ce: int,
    s_sec: float | None,
    e_sec: float | None,
    *,
    status: str = "aligned",
) -> dict:
    return {
        "word_index": idx,
        "segment_n": seg_n,
        "char_start": cs,
        "char_end": ce,
        "start_sample": None if s_sec is None else int(round(s_sec * SR)),
        "end_sample": None if e_sec is None else int(round(e_sec * SR)),
        "status": status,
    }


def _diar_dict(rows: list[tuple[str, float, float]], *, status: str = "ok", adapter: str = "pyannote_local") -> dict:
    return {
        "status": status,
        "adapter": adapter,
        "config_digest": "a" * 64,
        "segments": [
            {
                "speaker_label": spk,
                "start_sample": int(round(s * SR)),
                "end_sample": int(round(e * SR)),
            }
            for spk, s, e in rows
        ],
    }


def test_patient_affirmation_then_family_negation_and_05s_tail_correction():
    # 本人の肯定「はい飲んでいます」の直後に家族の 0.5 秒訂正「いや飲んでいません」が同一発言末尾に入る。
    text = "はい飲んでいますいや飲んでいません"
    segments = [{"n": 0, "start_sample": 0, "end_sample": 4 * SR, "text": text}]
    words = [
        _word(0, 0, 0, 2, 0.0, 0.6),     # はい
        _word(1, 0, 2, 8, 0.6, 2.2),     # 飲んでいます
        _word(2, 0, 8, 10, 3.5, 3.7),    # いや (0.5秒訂正の前半)
        _word(3, 0, 10, 17, 3.7, 4.0),   # 飲んでいません (0.5秒訂正の後半)
    ]
    diar_out = _diar_dict([
        ("S1", 0.0, 2.5),
        ("S2", 3.5, 4.0),  # ちょうど 0.5 秒の訂正
    ])

    res = merge.merge_words_with_diarization(segments, words, diar_out, 4 * SR)
    assert res.merge_version == 1
    assert res.state == "ready"
    assert res.store_state == "ready"
    assert merge.verify_text_invariance(segments, res) is True

    # 元の n と文字列は 1 文字も変わらず、発言末尾に 0.5 秒の訂正スパンが残る。
    assert res.segments[0]["n"] == 0
    assert res.segments[0]["text"] == text
    assert len(res.spans) == 2
    s0, s1 = res.spans
    assert (s0.segment_n, s0.char_start, s0.char_end, s0.speaker_label, s0.kind) == (0, 0, 8, "S1", "single")
    assert text[s0.char_start:s0.char_end] == "はい飲んでいます"
    assert (s1.segment_n, s1.char_start, s1.char_end, s1.speaker_label, s1.kind) == (0, 8, 17, "S2", "single")
    assert text[s1.char_start:s1.char_end] == "いや飲んでいません"
    assert s1.end_sample - s1.start_sample == int(round(0.5 * SR))


def test_simultaneous_speech_keeps_candidates_and_never_duplicates_text():
    # A と B の同時発話。単一テキストを両話者へ複製せず、1 スパンに複数候補を保持する。
    text = "合成薬Aは0.5錠です"
    segments = [{"n": 0, "start_sample": 0, "end_sample": 3 * SR, "text": text}]
    words = [
        _word(0, 0, 0, 5, 0.0, 1.0),   # 合成薬Aは (S1 単独)
        _word(1, 0, 5, 9, 1.0, 2.0),   # 0.5錠 (S1 と S2 同時発話)
        _word(2, 0, 9, 11, 2.0, 3.0),  # です (S2 単独)
    ]
    diar_out = _diar_dict([
        ("S1", 0.0, 2.0),
        ("S2", 1.0, 3.0),
    ])

    res = merge.merge_words_with_diarization(segments, words, diar_out, 3 * SR)
    assert merge.verify_text_invariance(segments, res) is True
    assert len(res.spans) == 3

    sp0, sp1, sp2 = res.spans
    assert (sp0.kind, sp0.speaker_label, sp0.candidates) == ("single", "S1", ("S1",))
    assert (sp1.kind, sp1.speaker_label, sp1.candidates) == ("overlap", "overlap", ("S1", "S2"))
    assert (sp2.kind, sp2.speaker_label, sp2.candidates) == ("single", "S2", ("S2",))

    # 全スパンの文字を再連結しても元の文字列と厳密一致し、1 文字も複製されていない。
    reconstructed = "".join(text[sp.char_start:sp.char_end] for sp in res.spans)
    assert reconstructed == text


@pytest.mark.parametrize("count", [diar_store.MAX_CANDIDATES, diar_store.MAX_CANDIDATES + 1])
def test_many_simultaneous_speakers_keep_the_text_and_fit_the_store(count):
    segments = [{"n": 0, "start_sample": 0, "end_sample": SR, "text": "合成"}]
    speakers = [(f"S{i + 1}", 0.0, 1.0) for i in range(count)]
    result = merge.merge_words_with_diarization(segments, [_word(0, 0, 0, 2, 0.0, 1.0)], _diar_dict(speakers), SR)
    assert merge.verify_text_invariance(segments, result)
    span, = result.spans
    if count == diar_store.MAX_CANDIDATES:
        assert span.kind == "overlap" and len(span.candidates) == count
    else:
        assert (span.kind, span.speaker_label, span.candidates) == ("unknown", "unknown", ())
    diar_store._validate_candidates(span.to_store_dict())


def test_silence_boundary_missing_timestamp_reappearance_and_interrupted_recording():
    # 無音境界・話者再登場・時刻欠測（unaligned）・途中切断を 1 録音内で検証する。
    segments = [
        {"n": 0, "start_sample": 0, "end_sample": 4 * SR, "text": "開始無音中"},
        {"n": 1, "start_sample": 10 * SR, "end_sample": 14 * SR, "text": "再登場時刻欠測"},
        {"n": 2, "start_sample": 14 * SR, "end_sample": 16 * SR, "text": "切断後"},
    ]
    words = [
        _word(0, 0, 0, 2, 0.0, 1.0),                      # 開始 -> S1
        _word(1, 0, 2, 5, 2.0, 3.5),                      # 無音中 -> 無音内なので unknown（最寄りへ強制割当しない）
        _word(2, 1, 0, 3, 10.0, 11.5),                    # 再登場 -> S1 再登場
        _word(3, 1, 3, 7, None, None, status="unaligned"),  # 時刻欠測 -> unknown（最寄りへ強制割当しない）
        _word(4, 2, 0, 3, 14.5, 16.0),                    # 切断後（話者区間なし）-> unknown
    ]
    diar_out = _diar_dict([
        ("S1", 0.0, 1.2),
        ("S2", 5.0, 8.0),
        ("S1", 10.0, 12.0),  # S1 再登場、12秒以降で話者分離区間が途中終了
    ])

    res = merge.merge_words_with_diarization(segments, words, diar_out, 16 * SR)
    assert merge.verify_text_invariance(segments, res) is True
    assert [(w.word_index, w.kind, w.speaker_label) for w in res.words] == [
        (0, "single", "S1"),
        (1, "unknown", "unknown"),
        (2, "single", "S1"),
        (3, "unknown", "unknown"),
        (4, "unknown", "unknown"),
    ]
    # unaligned 語は偽の時刻を捏造しない。
    assert res.words[3].start_sample is None
    assert res.words[3].end_sample is None
    # 一方で保存用スパンは発言内の許容サンプル境界に収まる。
    unaligned_span = next(sp for sp in res.spans if sp.segment_n == 1 and sp.char_start == 3)
    assert 10 * SR <= unaligned_span.start_sample < unaligned_span.end_sample <= 14 * SR


def test_full_speaker_swap_is_score_invariant_while_partial_swap_is_error():
    segments = [
        {"n": 0, "start_sample": 0, "end_sample": 4 * SR, "text": "合成薬Aです"},
        {"n": 1, "start_sample": 4 * SR, "end_sample": 8 * SR, "text": "はい0.5錠"},
        {"n": 2, "start_sample": 8 * SR, "end_sample": 12 * SR, "text": "朝飲みます"},
        {"n": 3, "start_sample": 12 * SR, "end_sample": 16 * SR, "text": "了解です"},
    ]
    words = [
        _word(0, 0, 0, 6, 0.0, 4.0),
        _word(1, 1, 0, 6, 4.0, 8.0),
        _word(2, 2, 0, 5, 8.0, 12.0),
        _word(3, 3, 0, 4, 12.0, 16.0),
    ]
    ref_diar = _diar_dict([("S1", 0.0, 4.0), ("S2", 4.0, 8.0), ("S1", 8.0, 12.0), ("S2", 12.0, 16.0)])
    full_swap_diar = _diar_dict([("S2", 0.0, 4.0), ("S1", 4.0, 8.0), ("S2", 8.0, 12.0), ("S1", 12.0, 16.0)])
    partial_swap_diar = _diar_dict([("S1", 0.0, 4.0), ("S2", 4.0, 8.0), ("S2", 8.0, 12.0), ("S1", 12.0, 16.0)])

    ref_res = merge.merge_words_with_diarization(segments, words, ref_diar, 16 * SR)
    full_res = merge.merge_words_with_diarization(segments, words, full_swap_diar, 16 * SR)
    partial_res = merge.merge_words_with_diarization(segments, words, partial_swap_diar, 16 * SR)

    ref_eval = ref_res.to_eval_segments()
    score_full = diar_score.score_diarization_recording(ref_eval, full_res.to_eval_segments())
    score_partial = diar_score.score_diarization_recording(ref_eval, partial_res.to_eval_segments())

    # 全入替は DER=0, cpCER=0 で採点不変。
    assert score_full["der"]["der"] == pytest.approx(0.0)
    assert score_full["der"]["confusion_seconds"] == pytest.approx(0.0)
    assert score_full["cp_cer"]["cer"] == pytest.approx(0.0)

    # 後半だけの部分入替は話者混同として確実に誤り検出される。
    assert score_partial["der"]["confusion_seconds"] == pytest.approx(8.0)
    assert score_partial["der"]["der"] == pytest.approx(0.5)
    assert score_partial["cp_cer"]["cer"] > 0.0


def test_long_recording_sweep_line_avoids_quadratic_complexity_and_measures_peak():
    # 60 分相当（3,600 秒）の細かい単語（W=3,600）と細かい話者区間（D=1,800）。
    # 総当たりなら W*D = 6,480,000 回の比較になるところを O(W+D) で処理する。
    n_words = 3600
    n_diar = 1800
    total = n_words * SR

    segments = [
        {"n": i, "start_sample": i * SR, "end_sample": (i + 1) * SR, "text": "語"}
        for i in range(n_words)
    ]
    words = [
        {
            "word_index": i,
            "segment_n": i,
            "char_start": 0,
            "char_end": 1,
            "start_sample": i * SR,
            "end_sample": (i + 1) * SR,
            "status": "aligned",
        }
        for i in range(n_words)
    ]
    diar_rows = [
        (
            "S1" if j % 2 == 0 else "S2",
            float(j * 2),
            float(j * 2 + 2),
        )
        for j in range(n_diar)
    ]
    # 途中 2 箇所で短い重複区間を足す（10..12秒は既存S2なのでS1、100..102秒は既存S1なのでS2）。
    diar_rows.append(("S1", 10.0, 12.0))
    diar_rows.append(("S2", 100.0, 102.0))

    res = merge.merge_words_with_diarization(segments, words, _diar_dict(diar_rows), total)
    assert res.state == "ready"
    assert merge.verify_text_invariance(segments, res) is True

    m = res.metrics
    assert m.word_count == n_words
    assert m.diar_segment_count > 0
    assert m.peak_active_segments <= 3
    # O(W + D) の比較回数上限（総当たり 648 万回に対して数万回未満）。
    assert m.comparisons < 10 * (n_words + n_diar)
    assert m.elapsed_ms >= 0.0
    assert m.overlap_words == 4
    assert m.single_words == n_words - 4


def test_text_invariance_when_diarization_not_run_or_failed():
    original = [
        {"n": 0, "start_sample": 0, "end_sample": 2 * SR, "text": "合成の発言1です"},
        {"n": 1, "start_sample": 2 * SR, "end_sample": 4 * SR, "text": "合成の発言2です"},
    ]
    snapshot = copy.deepcopy(original)
    words = [
        _word(0, 0, 0, 8, 0.0, 2.0),
        _word(1, 1, 0, 8, 2.0, 4.0),
    ]

    # 1. 分離なし（not_run）
    res_not_run = merge.merge_words_with_diarization(
        original, words, diar.run_without_diarization(4 * SR), 4 * SR,
    )
    assert res_not_run.state == "not_run"
    assert res_not_run.store_state == "none"
    assert res_not_run.spans == ()
    assert res_not_run.to_store_spans() == []
    assert all(w.kind == "not_run" and w.speaker_label is None for w in res_not_run.words)
    assert res_not_run.metrics.not_run_words == 2
    assert merge.verify_text_invariance(snapshot, res_not_run) is True

    # 2. 分離失敗（failed / unavailable）
    failed_diar = diar.DiarizationOutput(
        adapter=diar.PYANNOTE_ADAPTER,
        config_name=diar.PYANNOTE_CONFIG_MPS,
        config_digest="b" * 64,
        status="unavailable",
        segments=(),
        total_samples=4 * SR,
        device_requested="mps",
        device_actual=None,
        fallback_occurred=False,
        load_seconds=None,
        run_seconds=None,
        release_seconds=None,
        unavailable_reason="mps_unavailable_no_unapproved_fallback",
    )
    res_failed = merge.merge_words_with_diarization(original, words, failed_diar, 4 * SR)
    assert res_failed.state == "failed"
    assert res_failed.store_state == "failed"
    assert res_failed.spans == ()
    assert res_failed.to_store_spans() == []
    assert res_failed.unavailable_reason == "mps_unavailable_no_unapproved_fallback"
    assert all(w.kind == "failed" and w.speaker_label is None for w in res_failed.words)
    assert res_failed.metrics.failed_words == 2
    assert merge.verify_text_invariance(snapshot, res_failed) is True
    assert original == snapshot


def test_identical_merge_rule_accepts_both_pyannote_and_fluidaudio_outputs_and_saves_to_store(
    tmp_path, db, monkeypatch,
):
    monkeypatch.setattr(homecare_transcription, "ready", lambda _db, **kwargs: True)

    text = "はい大丈夫ですいや違います"
    total = 4 * SR
    segments = [{"n": 0, "start_sample": 0, "end_sample": total, "text": text}]
    words = [
        _word(0, 0, 0, 7, 0.0, 2.0),   # はい大丈夫です
        _word(1, 0, 7, 13, 2.5, 4.0),  # いや違います
    ]
    pcm = b"\x02\x00" * total

    # 1. pyannote 合成出力
    p_weights = tmp_path / "p.bin"
    p_weights.write_bytes(b"synth-p")
    p_weights.chmod(0o400)
    p_sha = hashlib.sha256(b"synth-p").hexdigest()
    py_out = diar.PyannoteDiarizerAdapter(
        diar.pyannote_cpu_config(weights_sha256=p_sha),
        weights_path=p_weights,
        temp_root=tmp_path / "pw",
        worker=lambda **_kw: {
            "device_actual": "cpu",
            "load_seconds": 0.1,
            "run_seconds": 0.2,
            "speaker_diarization": [
                {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 2 * SR},
                {"speaker_label": "SPEAKER_01", "start_sample": int(2.5 * SR), "end_sample": total},
            ],
        },
    ).diarize(pcm, total)

    # FluidAudio 合成出力
    f_bin = tmp_path / "fa-bin"
    f_bin.write_bytes(b"#!/bin/sh\n")
    f_bin.chmod(0o500)
    f_mod = tmp_path / "fa-mod"
    f_mod.write_bytes(b"synth-fa")
    f_mod.chmod(0o400)
    fa_out = diar.FluidAudioOfflineAdapter(
        diar.fluidaudio_short_turn_config(
            build_sha256=hashlib.sha256(b"#!/bin/sh\n").hexdigest(),
            model_sha256=hashlib.sha256(b"synth-fa").hexdigest(),
        ),
        binary_path=f_bin,
        model_path=f_mod,
        temp_root=tmp_path / "fw",
        worker=lambda **_kw: {
            "device_actual": "cpu",
            "load_seconds": 0.05,
            "run_seconds": 0.1,
            "applied_config": {"mode": "offline", "step_ratio": 0.1, "min_duration_s": 0.0, "preserve_overlap": True},
            "segments": [
                {"speaker_label": "SPEAKER_00", "start_sample": 0, "end_sample": 2 * SR},
                {"speaker_label": "SPEAKER_01", "start_sample": int(2.5 * SR), "end_sample": total},
            ],
        },
    ).diarize(pcm, total)

    m_py = merge.merge_words_with_diarization(segments, words, py_out, total)
    m_fa = merge.merge_words_with_diarization(segments, words, fa_out, total)
    assert m_py.spans == m_fa.spans
    assert m_py.diarization_adapter == "pyannote_local"
    assert m_fa.diarization_adapter == "fluidaudio_diarizer"

    # homecare_audio_diarization_store.save_diarization_tx へそのまま保存できる完全互換性を検証。
    actor = records.create(
        db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 11, actor=actor)
    for flag in (audio.ENABLED_KEY, diar_store.DIARIZATION_ENABLED_KEY):
        if db.execute("SELECT 1 FROM homecare_settings WHERE key=?", (flag,)).fetchone():
            db.execute("UPDATE homecare_settings SET value_json='true' WHERE key=?", (flag,))
        else:
            db.execute(
                "INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                "VALUES(?,'core','true',?,1,1)",
                (flag, actor),
            )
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
        diar_store.record_tx(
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
    visit_id = visits.create(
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
    ctx = {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": "a" * 32}
    now = 1000.0
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg_row = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        for sec in range(4):
            audio.piece_tx(
                db, visit_id, seg_row["audio_id"], sec, base64.b64encode(b"\x02" * 32000).decode(),
                actor=actor, actor_context=ctx, now=now + sec + 1,
            )
        audio.stop_tx(db, visit_id, seg_row["audio_id"], 3, actor=actor, actor_context=ctx, reason="stopped", now=now + 4)
    audio_id = seg_row["audio_id"]
    db.execute(
        "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
        "VALUES(?,1,?,'ready',1,1,1)",
        (audio_id, "0" * 64),
    )
    db.execute(
        "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,0,0,?,?)",
        (audio_id, total, text),
    )

    ext_reg = copy.copy(REGISTRY)
    base_actor = REGISTRY.system_actors["core.audio_retention"]
    ext_reg.system_actors = {
        **REGISTRY.system_actors,
        "core.audio_retention": homecare_modules.SystemActor(
            "録音の保存期限", (*base_actor.kinds, "audio.diarization."),
        ),
    }

    with transaction(db):
        saved = diar_store.save_diarization_tx(
            db,
            audio_id=audio_id,
            transcript_version=1,
            config_digest=m_fa.diarization_config_digest,
            state=m_fa.store_state,
            spans=m_fa.to_store_spans(audio_id=audio_id),
            actor=actor,
            registry=ext_reg,
            now=now + 10,
        )
    assert saved["state"] == "ready"
    assert saved["segment_count"] == 2
    vis = diar_store.visible_spans(db, audio_id, 1, now=now + 11)
    assert vis["visible"] is True
    assert [(sp["char_start"], sp["char_end"], sp["speaker_label"], sp["kind"]) for sp in vis["spans"]] == [
        (0, 7, "S1", "single"),
        (7, 13, "S2", "single"),
    ]


def test_weak_coverage_boundary_tie_and_role_label_rejection():
    # 根拠薄弱（20%のみ交差）と非重複 50/50 境界跨ぎは最寄り話者へ強制割当せず unknown。
    segments = [{"n": 0, "start_sample": 0, "end_sample": 4 * SR, "text": "薄弱境界"}]
    words = [
        _word(0, 0, 0, 2, 0.0, 1.0),  # 0.0..0.2 だけ S1 と交差（20% < 50%）
        _word(1, 0, 2, 4, 2.0, 3.0),  # 2.0..2.5 S1、2.5..3.0 S2（非重複 50/50 拮抗）
    ]
    diar_out = _diar_dict([
        ("S1", 0.0, 0.2),
        ("S1", 2.0, 2.5),
        ("S2", 2.5, 3.0),
    ])
    res = merge.merge_words_with_diarization(segments, words, diar_out, 4 * SR)
    assert [(w.word_index, w.kind, w.speaker_label) for w in res.words] == [
        (0, "unknown", "unknown"),
        (1, "unknown", "unknown"),
    ]

    # 職種推定や実名ラベルは拒否される。
    bad_role = _diar_dict([("本人", 0.0, 4.0)])
    with pytest.raises(ValueError, match="invalid_fields"):
        merge.merge_words_with_diarization(segments, words, bad_role, 4 * SR)


def test_text_without_corrected_time_is_never_attributed_to_one_speaker():
    rate = 16000
    segments = [{"n": 0, "start_sample": 0, "end_sample": rate, "text": "飲んだ、いや"}]
    diar = [{"speaker_label": "S1", "start_sample": 0, "end_sample": 12800},
            {"speaker_label": "S2", "start_sample": 12800, "end_sample": rate}]
    rule = {"rule": "overlap_weighted", "version": "1.0", "params": {}}

    def spans(words, *, aligner_used=True):
        result = merge.merge_by_rule(segments, words, diar, rate, rule, aligner_used=aligner_used)
        assert merge.verify_text_invariance(segments, result)
        return [(s.char_start, s.char_end, s.speaker_label, s.kind) for s in result.spans]

    # 補正する構成で結果が空なら、末尾の訂正を含めて誰にも帰属させない。
    for words in (None, []):
        assert spans(words) == [(0, 6, "unknown", "unknown")]
    # 時刻補正の無い構成は、区間単位の扱いを変えない。
    assert spans(None, aligner_used=False) == [(0, 6, "S1", "single")]
    # 先頭だけ補正できた場合、残りは不明にする。
    partial = [{"word_index": 0, "segment_n": 0, "char_start": 0, "char_end": 4,
                "start_sample": 0, "end_sample": 8000, "status": "aligned"}]
    assert spans(partial) == [(0, 4, "S1", "single"), (4, 6, "unknown", "unknown")]
    # 明示した時刻なしも、最寄りの話者へ寄せない。
    unaligned = [{**partial[0], "char_end": 6, "start_sample": None, "end_sample": None, "status": "unaligned"}]
    assert spans(unaligned) == [(0, 6, "unknown", "unknown")]
