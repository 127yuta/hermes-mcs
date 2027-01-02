"""発言番号を維持した話者区間保存と取消・期限・復元の試験（#1672）。完全合成データのみを使用する。"""
from __future__ import annotations

import base64
import copy
import sqlite3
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
import homecare_store
import homecare_testkit
import homecare_transcription
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = 86400
TAG = "c" * 32


def _diarization_registry():
    actor = REGISTRY.system_actors.get("core.audio_retention")
    if (
        actor is not None
        and actor.writes("audio.diarization.save")
        and actor.writes("audio.diarization.delete")
        and actor.writes("audio.diarization.purged")
    ):
        return REGISTRY
    extended = copy.copy(REGISTRY)
    extended.system_actors = {
        **REGISTRY.system_actors,
        "core.audio_retention": homecare_modules.SystemActor(
            "録音の保存期限",
            (*actor.kinds, "audio.diarization."),
        ),
    }
    return extended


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
            "start_time": "09:00",
            "status": "planned",
        },
        actor=actor,
    )["visit_id"]


def _recorded(db, actor, visit_id, *, statements=((0, 16000, "合成の発言です"),), now=1000.0, seconds=2):
    ctx = _session(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        for sec in range(seconds):
            audio.piece_tx(
                db, visit_id, seg["audio_id"], sec, base64.b64encode(b"\x05" * 32000).decode(),
                actor=actor, actor_context=ctx, now=now + sec + 1,
            )
        audio.stop_tx(db, visit_id, seg["audio_id"], seconds - 1, actor=actor, actor_context=ctx, reason="stopped", now=now + seconds)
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


@pytest.fixture
def world(db):
    actor = records.create(
        db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    patient = records.create(
        db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, patient, 11, actor=actor)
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


def test_old_db_compatibility_with_and_without_audio_and_forward_upgrade(tmp_path):
    core_before = homecare_testkit.through(homecare_modules.CORE, "delivered_documents", tmp_path / "core_0085")
    old_modules = (core_before, *REGISTRY.modules[1:])
    old_path = tmp_path / "legacy.db"
    db = homecare_store.connect(old_path, old_modules)
    try:
        actor = records.create(
            db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
            actor=None, registry=REGISTRY,
        )["staff_id"]
        patient = records.create(
            db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
        )["patient_id"]
        # 録音も文字もない旧DBで安全に動作する。
        assert diarization.latest(db, patient) is None
        assert diarization.allowed(db, patient) is False
        res = diarization.visible_spans(db, 1, 1)
        assert (res["state"], res["visible"], res["reason"], res["spans"]) == ("unprocessed", False, "not_migrated", [])
        with transaction(db):
            assert diarization.discard_diarization_tx(db, reason="expired") == []
            assert diarization.purge_diarization_spans_tx(db)["purged"] == 0
            assert diarization.reevaluate_after_restore_tx(db)["expired"] == 0

        # 録音と文字がある旧DBから 0086/0087 へ前進移行しても既存データが壊れない。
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
        audio_id = _recorded(db, actor, visit_id, now=1000.0)
    finally:
        db.close()

    upgraded = homecare_store.connect(old_path, REGISTRY.modules)
    try:
        assert homecare_transcription.segments(upgraded, visit_id, audio_id, 1)[0]["text"] == "合成の発言です"
        res = diarization.visible_spans(upgraded, audio_id, 1, now=1005.0)
        assert (res["state"], res["visible"], res["reason"]) == ("unprocessed", False, "unprocessed")
    finally:
        upgraded.close()


def test_silent_two_speakers_same_n_cross_audio_isolation_and_corrupted_refs(world):
    db, actor, patient = world
    reg = _diarization_registry()
    visit_id = _new_visit(db, actor, patient)
    now = 1000.0

    # 無音録音: state='none', spans=[] は保存でき、state='ready' は拒否される。
    silent_audio = _recorded(db, actor, visit_id, statements=(), now=now)
    with pytest.raises(records.InvalidFields):
        with transaction(db):
            diarization.save_diarization_tx(
                db, audio_id=silent_audio, transcript_version=1, config_digest="a" * 64,
                state="ready", spans=[], actor=actor, registry=reg, now=now + 5,
            )
    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=silent_audio, transcript_version=1, config_digest="a" * 64,
            state="none", spans=[], actor=actor, registry=reg, now=now + 5,
        )
    silent_view = diarization.visible_spans(db, silent_audio, 1, now=now + 6)
    assert (silent_view["state"], silent_view["visible"], silent_view["reason"], silent_view["spans"]) == (
        "none", False, "none", [],
    )

    # 同一 n=0 に2話者＋時刻重複、さらに別録音の同じ n=0。
    audio_a = _recorded(db, actor, visit_id, statements=((0, 16000, "合成前半と後半"),), now=now)
    audio_b = _recorded(db, actor, visit_id, statements=((0, 16000, "別録音の先頭"),), now=now)

    # 録音跨ぎ参照を拒否する。
    with pytest.raises(records.InvalidFields) as exc:
        with transaction(db):
            diarization.save_diarization_tx(
                db, audio_id=audio_a, transcript_version=1, config_digest="b" * 64, state="ready",
                spans=[{
                    "audio_id": audio_b, "segment_n": 0, "char_start": 0, "char_end": 3,
                    "start_sample": 0, "end_sample": 8000, "speaker_label": "S1", "kind": "single",
                }],
                actor=actor, registry=reg, now=now + 5,
            )
    assert exc.value.fields == ["audio_id"]

    # 破損参照（存在しない n・範囲外・禁止キー・不正JSON）を拒否する。
    bad_spans = [
        {"segment_n": 9, "char_start": 0, "char_end": 2, "start_sample": 0, "end_sample": 1000, "speaker_label": "S1", "kind": "single"},
        {"segment_n": 0, "char_start": 4, "char_end": 4, "start_sample": 0, "end_sample": 1000, "speaker_label": "S1", "kind": "single"},
        {"segment_n": 0, "char_start": 0, "char_end": 99, "start_sample": 0, "end_sample": 1000, "speaker_label": "S1", "kind": "single"},
        {"segment_n": 0, "char_start": 0, "char_end": 2, "start_sample": 5000, "end_sample": 5000, "speaker_label": "S1", "kind": "single"},
        {"segment_n": 0, "char_start": 0, "char_end": 2, "start_sample": 0, "end_sample": 20000, "speaker_label": "S1", "kind": "single"},
        {"segment_n": 0, "char_start": 0, "char_end": 2, "start_sample": 0, "end_sample": 1000, "speaker_label": "S1", "kind": "single", "candidates_json": "{}"},
        {"segment_n": 0, "char_start": 0, "char_end": 2, "start_sample": 0, "end_sample": 1000, "speaker_label": "S1", "kind": "single", "voiceprint": [0.1]},
    ]
    for bad in bad_spans:
        with pytest.raises(records.InvalidFields):
            with transaction(db):
                diarization.save_diarization_tx(
                    db, audio_id=audio_a, transcript_version=1, config_digest="b" * 64,
                    state="ready", spans=[bad], actor=actor, registry=reg, now=now + 5,
                )

    # 同一 n=0 に2話者（時刻重複あり）を保存。発言番号 n=0 は維持される。
    with transaction(db):
        diar_a = diarization.save_diarization_tx(
            db, audio_id=audio_a, transcript_version=1, config_digest="b" * 64, state="ready",
            spans=[
                {
                    "segment_n": 0, "char_start": 0, "char_end": 4,
                    "start_sample": 0, "end_sample": 10000,
                    "speaker_label": "S1", "kind": "single", "candidates": ["S1"], "confidence": 0.92,
                },
                {
                    "segment_n": 0, "char_start": 4, "char_end": 7,
                    "start_sample": 8000, "end_sample": 16000,
                    "speaker_label": "S2", "kind": "overlap", "candidates": ["S1", "S2"], "confidence": 0.65,
                },
            ],
            actor=actor, registry=reg, now=now + 5,
        )
        diarization.save_diarization_tx(
            db, audio_id=audio_b, transcript_version=1, config_digest="c" * 64, state="ready",
            spans=[{
                "segment_n": 0, "char_start": 0, "char_end": 6,
                "start_sample": 0, "end_sample": 16000,
                "speaker_label": "S1", "kind": "single", "candidates": ["S1"], "confidence": 0.88,
            }],
            actor=actor, registry=reg, now=now + 5,
        )

    assert len(homecare_transcription.segments(db, visit_id, audio_a, 1)) == 1
    view_a = diarization.visible_spans(db, audio_a, 1, now=now + 10)
    view_b = diarization.visible_spans(db, audio_b, 1, now=now + 10)
    assert view_a["visible"] is True and [s["speaker_label"] for s in view_a["spans"]] == ["S1", "S2"]
    assert view_b["visible"] is True and [s["speaker_label"] for s in view_b["spans"]] == ["S1"]
    assert diarization.visible_spans(db, audio_a, 1, segment_ns=[1], now=now + 10)["spans"] == []

    # DB上で span の audio_id が破損した場合も非表示にする。
    db.execute(
        "UPDATE visit_transcript_speaker_spans SET audio_id=? WHERE diarization_id=?",
        (audio_b, diar_a["diarization_id"]),
    )
    corrupted = diarization.visible_spans(db, audio_a, 1, now=now + 10)
    assert (corrupted["visible"], corrupted["state"], corrupted["reason"], corrupted["spans"]) == (
        False, "hidden", "corrupted", [],
    )


def test_thirty_day_boundaries_confirmation_and_post_expiry_confirmation(world):
    db, actor, patient = world
    reg = _diarization_registry()
    now = 1000.0

    # 未確定は録音から30日。
    visit_unconfirmed = _new_visit(db, actor, patient)
    audio_u = _recorded(db, actor, visit_unconfirmed, now=now)
    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_u, transcript_version=1, config_digest="d" * 64, state="ready",
            spans=[{
                "segment_n": 0, "char_start": 0, "char_end": 5,
                "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
            }],
            actor=actor, registry=reg, now=now + 5,
        )
    assert diarization.visible_spans(db, audio_u, 1, now=now + 30 * DAY - 1)["visible"] is True
    at_boundary = diarization.visible_spans(db, audio_u, 1, now=now + 30 * DAY)
    assert (at_boundary["visible"], at_boundary["reason"]) == (False, "expired")
    after_boundary = diarization.visible_spans(db, audio_u, 1, now=now + 30 * DAY + 1)
    assert (after_boundary["visible"], after_boundary["reason"]) == (False, "expired")

    # 期限後確定では復活しない。
    with transaction(db):
        assert retention.mark_confirmed_tx(db, visit_unconfirmed, now + 31 * DAY) == 0
    assert diarization.visible_spans(db, audio_u, 1, now=now + 31 * DAY)["visible"] is False

    # 期限内の確定は確定から30日へ一度だけ延長される。
    visit_confirmed = _new_visit(db, actor, patient)
    audio_c = _recorded(db, actor, visit_confirmed, now=now)
    with transaction(db):
        diarization.save_diarization_tx(
            db, audio_id=audio_c, transcript_version=1, config_digest="e" * 64, state="ready",
            spans=[{
                "segment_n": 0, "char_start": 0, "char_end": 5,
                "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
            }],
            actor=actor, registry=reg, now=now + 5,
        )
        confirmed_at = now + 10 * DAY
        assert retention.mark_confirmed_tx(db, visit_confirmed, confirmed_at) == 1
    assert diarization.visible_spans(db, audio_c, 1, now=now + 30 * DAY + 1)["visible"] is True
    assert diarization.visible_spans(db, audio_c, 1, now=confirmed_at + 30 * DAY - 1)["visible"] is True
    assert diarization.visible_spans(db, audio_c, 1, now=confirmed_at + 30 * DAY)["reason"] == "expired"


def _save_for_expiry(db, actor, patient, reg, now):
    visit_id = _new_visit(db, actor, patient)
    audio_id = _recorded(db, actor, visit_id, now=now)
    with transaction(db):
        saved = diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="f" * 64, state="ready",
            spans=[{
                "segment_n": 0, "char_start": 0, "char_end": 5,
                "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
            }],
            actor=actor, registry=reg, now=now + 5,
        )
    return visit_id, audio_id, saved


@pytest.mark.parametrize("withdrawal", ["revoke", "decline"])
def test_consent_writes_report_expired_spans_until_removed(world, withdrawal):
    db, actor, patient = world
    reg = _diarization_registry()
    now = 1000.0
    _save_for_expiry(db, actor, patient, reg, now)
    with transaction(db):
        diarization.discard_diarization_tx(db, reason="expired", registry=reg, now=now + 31 * DAY)

    def write(action, version, **fields):
        return homecare_api.write(
            db, "audio-diarization-consent." + action,
            {"patient": patient, "actor": actor, "expected_version": version, **fields},
            registry=reg, allowed={11}, actor_context=_session(actor),
        )

    values = {"explained_on": visits.site_today(), "recipient": "self", "explanation_version": "v2"}
    agreed = write("record", 1, values={**values, "decision": "agreed"})
    assert agreed["record"]["decision"] == "agreed"
    assert (agreed["purged_diarizations"], agreed["pending_diarizations"]) == (0, 1)
    if withdrawal == "revoke":
        result = write("revoke", 2, revoked_on=visits.site_today())
    else:
        result = write("record", 2, values={**values, "decision": "declined"})
    assert (result["purged_diarizations"], result["pending_diarizations"]) == (1, 0)
    assert diarization.pending_diarizations(db, patient) == 0


def test_purge_failure_retry_never_revives_keeps_text_and_separates_audit(world, monkeypatch):
    db, actor, patient = world
    reg = _diarization_registry()
    now = 1000.0
    visit_id, audio_id, saved = _save_for_expiry(db, actor, patient, reg, now)

    # 論理削除（audio.diarization.delete）で即時非表示。物理行はまだ残り purged は 0 件。
    with transaction(db):
        discarded = diarization.discard_diarization_tx(db, reason="expired", registry=reg, now=now + 31 * DAY)
    assert discarded == [saved["diarization_id"]]
    assert diarization.visible_spans(db, audio_id, 1, now=now + 10)["visible"] is False
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='audio.diarization.delete'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='audio.diarization.purged'").fetchone()[0] == 0

    # 物理削除失敗: 復活せず、文字は読め、purged 監査は記録されない。
    real_delete = diarization._delete_spans

    def fail_once(_db, _diarization_id):
        raise sqlite3.OperationalError("synthetic purge failure")

    monkeypatch.setattr(diarization, "_delete_spans", fail_once)
    with transaction(db):
        failed = diarization.purge_diarization_spans_tx(db, registry=reg, now=now + 31 * DAY + 1)
    assert failed == {"purged": 0, "deleted_spans": 0, "failed": 1}
    assert diarization.pending_diarizations(db, patient) == 1
    assert diarization.visible_spans(db, audio_id, 1, now=now + 10)["visible"] is False
    assert homecare_transcription.segments(db, visit_id, audio_id, 1)[0]["text"] == "合成の発言です"
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='audio.diarization.purged'").fetchone()[0] == 0

    # 再試行で物理削除完了し、purged 監査が1回だけ残る。文字は引き続き読める。
    monkeypatch.setattr(diarization, "_delete_spans", real_delete)
    with transaction(db):
        retried = diarization.purge_diarization_spans_tx(db, registry=reg, now=now + 31 * DAY + 2)
        second = diarization.purge_diarization_spans_tx(db, registry=reg, now=now + 31 * DAY + 3)
    assert retried == {"purged": 1, "deleted_spans": 1, "failed": 0}
    assert diarization.pending_diarizations(db, patient) == 0
    assert second == {"purged": 0, "deleted_spans": 0, "failed": 0}
    assert db.execute(
        "SELECT count(*) FROM visit_transcript_speaker_spans WHERE diarization_id=?",
        (saved["diarization_id"],),
    ).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='audio.diarization.purged'").fetchone()[0] == 1
    assert homecare_transcription.segments(db, visit_id, audio_id, 1)[0]["text"] == "合成の発言です"

    # 監査ログに会話本文・声の特徴量・本人名を含めない。
    for row in db.execute(
        "SELECT after_json FROM audit_events WHERE kind LIKE 'audio.diarization.%'"
    ):
        assert "合成" not in row["after_json"]
        assert "voiceprint" not in row["after_json"]


def test_delayed_save_guard_restore_reevaluation_and_offsite_exclusion(world):
    db, actor, patient = world
    reg = _diarization_registry()
    now = time.time()
    visit_id = _new_visit(db, actor, patient)
    audio_id = _recorded(db, actor, visit_id, now=now)
    sample_span = [{
        "segment_n": 0, "char_start": 0, "char_end": 5,
        "start_sample": 0, "end_sample": 16000, "speaker_label": "S1", "kind": "single",
    }]

    # 正常保存後、オフサイト除外の状態を区別できる。
    with transaction(db):
        saved = diarization.save_diarization_tx(
            db, audio_id=audio_id, transcript_version=1, config_digest="1" * 64,
            state="ready", spans=sample_span, actor=actor, registry=reg, now=now + 5,
        )
    assert diarization.visible_spans(db, audio_id, 1, now=now + 6)["visible"] is True

    # 復元保留（.ledger-mark が進んでいる）では確認前に即時非表示になり、再評価で設定も無効化される。
    mark_path = audio.root_for(db) / ".ledger-mark"
    mark_path.write_text(str(audio.ledger_mark(db) + 1))
    assert audio.restored(db) is True
    held_view = diarization.visible_spans(db, audio_id, 1, now=now + 6)
    assert (held_view["visible"], held_view["state"], held_view["reason"]) == (False, "hidden", "restored_hold")

    # 期限経過後の復元再評価で失効扱いに確定し、確認後に有効化しても再表示されない。
    with transaction(db):
        reeval = diarization.reevaluate_after_restore_tx(db, registry=reg, now=now + 31 * DAY)
    assert reeval["disabled"] is True and reeval["expired"] == 1 and reeval["restored"] is True
    mark_path.write_text(str(audio.ledger_mark(db)))
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    assert diarization.visible_spans(db, audio_id, 1, now=now + 10)["visible"] is False

    # 撤回後の遅延保存を拒否する。
    visit2 = _new_visit(db, actor, patient)
    audio2 = _recorded(db, actor, visit2, now=now)
    with transaction(db):
        diarization.revoke_tx(db, patient, revoked_on=visits.site_today(), expected_version=1, actor=actor)
    with pytest.raises(Conflict, match="audio_not_allowed"):
        with transaction(db):
            diarization.save_diarization_tx(
                db, audio_id=audio2, transcript_version=1, config_digest="2" * 64,
                state="ready", spans=sample_span, actor=actor, registry=reg, now=now + 5,
            )

    # オフサイト除外 SQL と整合する表示判定。
    db.execute("DELETE FROM visit_transcript_speaker_spans WHERE diarization_id=?", (saved["diarization_id"],))
    db.execute(
        "UPDATE visit_transcript_diarizations SET state='offsite_excluded',segment_count=0,version=version+1 "
        "WHERE diarization_id=?",
        (saved["diarization_id"],),
    )
    offsite_view = diarization.visible_spans(db, audio_id, 1, now=now + 10)
    assert (offsite_view["state"], offsite_view["visible"], offsite_view["reason"], offsite_view["spans"]) == (
        "offsite_excluded", False, "offsite_excluded", [],
    )


def test_restore_reevaluation_reads_a_ledger_from_before_meeting_recordings(tmp_path):
    core_before = homecare_testkit.through(homecare_modules.CORE, "visit_transcript_roles_and_edits",
                                           tmp_path / "core_0090")
    db = homecare_store.connect(tmp_path / "before_meetings.db", (core_before, *REGISTRY.modules[1:]))
    try:
        with transaction(db):
            assert diarization.reevaluate_after_restore_tx(db, restored_state=False)["withdrawn"] == 0
        # 分離の行がある台帳でも、会議の列が無いまま再確認と表示の判定ができる。
        actor = records.create(
            db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
            actor=None, registry=REGISTRY,
        )["staff_id"]
        patient = records.create(
            db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
        )["patient_id"]
        links.link(db, patient, 11, actor=actor)
        _set_flag(db, audio.ENABLED_KEY, True, actor)
        _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
        homecare_api.write(
            db, "audio-consent.record",
            {"actor": actor, "patient": patient, "expected_version": 0,
             "values": {"explained_on": visits.site_today(), "recipient": "self", "recording": "agreed"}},
            registry=REGISTRY, allowed=None,
        )
        with transaction(db):
            diarization.record_tx(
                db, patient, {"explained_on": visits.site_today(), "explanation_version": "v1",
                              "recipient": "self", "decision": "agreed"},
                expected_version=0, actor=actor,
            )
        now = time.time() - 60.0
        _visit_id, audio_id, _saved = _save_for_expiry(db, actor, patient, _diarization_registry(), now)
        with transaction(db):
            assert diarization.reevaluate_after_restore_tx(db, restored_state=False)["withdrawn"] == 0
        assert diarization.visible_spans(db, audio_id, 1)["state"] == "ready"
        assert diarization.listed_states(db, [(audio_id, 1, "ready")]) == {audio_id: "ready"}
    finally:
        db.close()
