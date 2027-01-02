"""訪問録音の話者分離に対する独立同意の試験（#1671）。完全合成の台帳と合成 PCM のみを使用する。"""
from __future__ import annotations

import base64
import copy
import datetime
import sqlite3
import time

import pytest

import homecare_api
import homecare_audio as audio
import homecare_audio_consent as recording_consent
import homecare_audio_diarization_store as diarization
import homecare_catalog
import homecare_links as links
import homecare_modules
import homecare_records as records
import homecare_sessions as sessions
import homecare_store
import homecare_transcription
import homecare_visits as visits
from homecare_store import Conflict, transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])
TAG = "b" * 32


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


def _today(days=0):
    return (datetime.date.fromisoformat(visits.site_today()) + datetime.timedelta(days=days)).isoformat()


def _session_ctx(actor, *, tag=TAG, session_id=None):
    ctx = {"staff_id": actor, "resident": True, "auth_method": "session", "session_tag": tag}
    if session_id is not None:
        ctx["session_id"] = session_id
    return ctx


def _set_flag(db, key, value, actor):
    raw = "true" if value else "false"
    exists = db.execute("SELECT 1 FROM homecare_settings WHERE key=?", (key,)).fetchone()
    if exists:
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


def _agree_recording(db, actor, patient, expected=0, recording="agreed"):
    return homecare_api.write(
        db,
        "audio-consent.record",
        {
            "actor": actor,
            "patient": patient,
            "expected_version": expected,
            "values": {"explained_on": _today(), "recipient": "self", "recording": recording},
        },
        registry=REGISTRY,
        allowed=None,
    )["record"]


def _record_diarization(db, actor, patient, expected=0, allowed=None, **values):
    payload = {
        "explained_on": _today(),
        "explanation_version": "v1",
        "recipient": "self",
        "decision": "agreed",
        **values,
    }
    with transaction(db):
        return diarization.record_tx(
            db, patient, payload, expected_version=expected, actor=actor, allowed=allowed,
        )


def _new_visit(db, actor, patient):
    return visits.create(
        db,
        REGISTRY,
        {
            "patient_id": patient,
            "staff_id": actor,
            "kind": "pharmacy.home_visit",
            "visit_date": _today(),
            "start_time": "09:00",
            "status": "planned",
        },
        actor=actor,
    )["visit_id"]


@pytest.fixture
def world(db):
    actor = records.create(
        db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"], "tailscale_login": "staff@example"},
        actor=None, registry=REGISTRY,
    )["staff_id"]
    inside = records.create(
        db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    outside = records.create(
        db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=actor, registry=REGISTRY,
    )["patient_id"]
    links.link(db, inside, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    return db, actor, inside, outside


def test_legacy_recording_consent_and_unanswered_never_enable_diarization(world):
    db, actor, inside, _outside = world
    # 初期状態は設定OFF・未回答。
    assert diarization.latest(db, inside) is None
    assert diarization.history(db, inside) == []
    assert diarization.diarization_enabled(db) is False
    assert diarization.allowed(db, inside) is False

    # 旧同意（録音同意のみ）と設定ONでも、話者分離の同意が未回答なら分離不可。
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _agree_recording(db, actor, inside)
    assert diarization.diarization_enabled(db) is True
    assert diarization.allowed(db, inside) is False

    # 旧クライアントの録音同意 API は話者分離列を受け付けず契約を維持する。
    with pytest.raises(records.InvalidFields) as exc:
        homecare_api.write(
            db,
            "audio-consent.record",
            {
                "actor": actor,
                "patient": inside,
                "expected_version": 1,
                "values": {
                    "explained_on": _today(),
                    "recipient": "self",
                    "recording": "agreed",
                    "diarization": "agreed",
                },
            },
            registry=REGISTRY,
            allowed=None,
        )
    assert exc.value.fields == ["values"]


def test_decline_reagree_and_diarization_only_refusal(world):
    db, actor, inside, _outside = world
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _agree_recording(db, actor, inside)

    # 分離のみ拒否: 録音同意は有効のまま、話者分離のみ不可。
    declined, prev = _record_diarization(db, actor, inside, expected=0, decision="declined")
    assert prev is None
    assert (declined["version"], declined["decision"], declined["explanation_version"]) == (1, "declined", "v1")
    assert recording_consent.recording_consent(db, inside) is not None
    assert diarization.allowed(db, inside) is False

    # 拒否状態からは撤回できない。
    with pytest.raises(Conflict, match="already_ended"):
        with transaction(db):
            diarization.revoke_tx(db, inside, revoked_on=_today(), expected_version=1, actor=actor)

    # 同意再取得（版2）-> 撤回（版3）-> 再同意（版4）。
    agreed, prev = _record_diarization(db, actor, inside, expected=1, decision="agreed", explanation_version="v2")
    assert (agreed["version"], prev["version"], agreed["explanation_version"]) == (2, 1, "v2")
    assert diarization.allowed(db, inside) is True

    with transaction(db):
        revoked, prev = diarization.revoke_tx(db, inside, revoked_on=_today(), expected_version=2, actor=actor)
    assert (revoked["version"], revoked["decision"], revoked["revoked_on"], prev["version"]) == (3, "revoked", _today(), 2)
    assert diarization.allowed(db, inside) is False
    # 分離のみ撤回でも録音同意は維持される。
    assert recording_consent.recording_consent(db, inside) is not None

    reagreed, _ = _record_diarization(db, actor, inside, expected=3, decision="agreed", explanation_version="v3")
    assert (reagreed["version"], reagreed["decision"]) == (4, "agreed")
    assert [row["decision"] for row in diarization.history(db, inside)] == ["agreed", "revoked", "agreed", "declined"]


def test_recording_revocation_immediately_stops_diarization(world):
    db, actor, inside, _outside = world
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _agree_recording(db, actor, inside)
    _record_diarization(db, actor, inside, expected=0, decision="agreed")
    assert diarization.allowed(db, inside) is True

    # 録音同意を撤回すると、話者分離同意が残っていても分離不可になる。
    homecare_api.write(
        db,
        "audio-consent.revoke",
        {"actor": actor, "patient": inside, "expected_version": 1, "revoked_on": _today()},
        registry=REGISTRY,
        allowed=None,
    )
    assert diarization.allowed(db, inside) is False


def test_patient_card_can_record_and_revoke_only_diarization_while_disabled(world):
    db, actor, inside, outside = world
    recording = _agree_recording(db, actor, inside)
    ctx = {"registry": REGISTRY, "allowed": {11}, "actor_context": _session_ctx(actor)}
    route = "audio-diarization-consent"

    def read():
        return homecare_api.read(db, route, {"patient": str(inside)}, **ctx)

    initial = read()
    assert initial["consent"] is None and not initial["diarization_enabled"]
    assert initial["choices"]["decision"] == {"agreed": "同意する", "declined": "同意しない"}
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, route, {"patient": str(outside)}, **ctx)
    target = {"patient": inside, "actor": actor}
    values = {"explained_on": _today(), "explanation_version": "v2.1", "recipient": "family", "decision": "agreed"}
    saved = homecare_api.write(db, route + ".record", {**target, "expected_version": 0, "values": values}, **ctx)
    assert read()["consent"] == saved["record"]
    assert saved["record"]["explanation_version"] == "v2.1" and not read()["allowed"]
    withdrawal = {**target, "expected_version": saved["record"]["version"], "revoked_on": _today()}
    revoked = homecare_api.write(db, route + ".revoke", withdrawal, **ctx)
    assert revoked["pending_diarizations"] == 0 and read()["consent"]["decision"] == "revoked"
    assert recording_consent.recording_consent(db, inside) == recording


def test_patient_scope_other_patient_isolation_and_version_conflict(world):
    db, actor, inside, outside = world
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _agree_recording(db, actor, inside)
    _agree_recording(db, actor, outside)
    _record_diarization(db, actor, inside, expected=0, allowed={11})

    # 別患者には影響しない。
    assert diarization.allowed(db, inside, allowed_projects={11}) is True
    assert diarization.allowed(db, outside) is False
    assert diarization.allowed(db, outside, allowed_projects={11}) is False

    # 制限起動は範囲外患者への書込み・撤回を拒否する。
    with pytest.raises(ValueError, match="project_not_allowed"):
        _record_diarization(db, actor, outside, expected=0, allowed={11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        with transaction(db):
            diarization.revoke_tx(db, outside, revoked_on=_today(), expected_version=0, actor=actor, allowed={11})

    # 複数タブの古い版競合を拒否する。
    with pytest.raises(Conflict, match="version_conflict"):
        _record_diarization(db, actor, inside, expected=0, decision="declined")
    with pytest.raises(Conflict, match="version_conflict"):
        with transaction(db):
            diarization.revoke_tx(db, inside, revoked_on=_today(), expected_version=0, actor=actor)
    assert diarization.latest(db, inside)["decision"] == "agreed"


def test_device_session_revocation_and_missing_signin_block_diarization(world):
    db, actor, inside, _outside = world
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _agree_recording(db, actor, inside)
    _record_diarization(db, actor, inside, expected=0, decision="agreed")

    now = time.time()
    with transaction(db):
        raw_token = sessions.create_session(db, actor, "staff@example", now=now)
    session_id = db.execute("SELECT rowid FROM staff_sessions ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    tag = sessions.recording_tag(raw_token)

    # 有効なサインイン端末は許可。
    assert diarization.allowed(db, inside, actor_context=_session_ctx(actor, tag=tag, session_id=session_id), now=now) is True
    # サインインなしの呼び出しは不可。
    assert diarization.allowed(db, inside, actor_context={"staff_id": actor, "auth_method": "none"}, now=now) is False

    # 端末取消（session revoked）後は即時不可。
    db.execute("UPDATE staff_sessions SET revoked_at=? WHERE rowid=?", (now + 1, session_id))
    assert diarization.allowed(db, inside, actor_context=_session_ctx(actor, tag=tag, session_id=session_id), now=now + 2) is False
    # 録音の入口（開始・片・状態）も同じ確認を通る。
    assert audio.caller_blocker(db, _session_ctx(actor, tag=tag, session_id=session_id), now=now + 2) == "auth_required"
    assert audio.caller_blocker(db, _session_ctx(actor, tag=tag)) is None


def test_changing_diarization_consent_during_live_recording_keeps_pcm_intact(world):
    db, actor, inside, _outside = world
    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    rec = _agree_recording(db, actor, inside)
    visit_id = _new_visit(db, actor, inside)
    now = time.time()
    ctx = _session_ctx(actor)

    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        first = audio.piece_tx(
            db, visit_id, seg["audio_id"], 0, base64.b64encode(b"\x01" * 32000).decode(),
            actor=actor, actor_context=ctx, now=now + 1,
        )
    assert first["next_seq"] == 1

    # 録音中に話者分離の同意を記録・撤回しても audio_consents と進行中録音の consent_id は不変。
    _record_diarization(db, actor, inside, expected=0, decision="agreed")
    with transaction(db):
        diarization.revoke_tx(db, inside, revoked_on=_today(), expected_version=1, actor=actor)
    assert recording_consent.recording_consent(db, inside)["consent_id"] == rec["consent_id"]

    # 続きの PCM 送信が欠けずに通り、正常終了（has_gap=False）できる。
    with transaction(db):
        second = audio.piece_tx(
            db, visit_id, seg["audio_id"], 1, base64.b64encode(b"\x02" * 32000).decode(),
            actor=actor, actor_context=ctx, now=now + 2,
        )
        stopped = audio.stop_tx(db, visit_id, seg["audio_id"], 1, actor=actor, actor_context=ctx, reason="stopped", now=now + 2)
    assert second["next_seq"] == 2
    assert (stopped["state"], stopped["has_gap"], stopped["samples"]) == ("sealed", False, 32000)


def test_reagree_never_auto_reprocesses_past_audio_and_off_setting_allows_revoke_and_delete(world):
    db, actor, inside, outside = world
    reg = _diarization_registry()

    def pending(patient):
        return homecare_api.read(
            db, "audio-diarization-consent", {"patient": str(patient)},
            registry=reg, allowed={11, 12}, actor_context=_session_ctx(actor),
        )["pending_diarizations"]

    _set_flag(db, audio.ENABLED_KEY, True, actor)
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _agree_recording(db, actor, inside)
    _record_diarization(db, actor, inside, expected=0, decision="agreed")

    visit_id = _new_visit(db, actor, inside)
    now = time.time()
    ctx = _session_ctx(actor)
    shown = audio.status(db, visit_id, actor_context=ctx, now=now)
    with transaction(db):
        seg = audio.start_tx(
            db, visit_id, actor=actor, actor_context=ctx,
            expected_version=shown["visit_version"], consent_id=shown["consent_id"], now=now,
        )
        audio.piece_tx(
            db, visit_id, seg["audio_id"], 0, base64.b64encode(b"\x03" * 32000).decode(),
            actor=actor, actor_context=ctx, now=now + 1,
        )
        audio.stop_tx(db, visit_id, seg["audio_id"], 0, actor=actor, actor_context=ctx, reason="stopped", now=now + 1)
    audio_id = seg["audio_id"]
    db.execute(
        "INSERT INTO visit_transcripts(audio_id,audio_version,model_digest,state,segment_count,created_at,updated_at) "
        "VALUES(?,1,?,'ready',1,?,?)",
        (audio_id, "0" * 64, now, now),
    )
    db.execute(
        "INSERT INTO visit_transcript_segments(audio_id,n,start_sample,end_sample,text) VALUES(?,0,0,16000,'合成の会話')",
        (audio_id,),
    )
    with transaction(db):
        saved = diarization.save_diarization_tx(
            db,
            audio_id=audio_id,
            transcript_version=1,
            config_digest="1" * 64,
            state="ready",
            spans=[{
                "segment_n": 0, "char_start": 0, "char_end": 5,
                "start_sample": 0, "end_sample": 16000,
                "speaker_label": "S1", "kind": "single", "candidates": ["S1"], "confidence": 0.9,
            }],
            actor=actor,
            registry=reg,
            now=now + 2,
        )

    # 設定を OFF にした後でも、撤回と物理削除が可能。
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, False, actor)
    assert diarization.allowed(db, inside) is False
    assert pending(inside) == 0
    with transaction(db):
        revoked, _ = diarization.revoke_tx(db, inside, revoked_on=_today(), expected_version=1, actor=actor)
    assert pending(inside) == 1 and pending(outside) == 0
    with transaction(db):
        purged = diarization.purge_diarization_spans_tx(db, registry=reg, now=now + 3)
    assert revoked["decision"] == "revoked"
    assert purged["purged"] == 1 and purged["deleted_spans"] == 1
    assert pending(inside) == 0
    # 録音と文字は既存規則どおり維持される。
    assert db.execute("SELECT state FROM visit_audio WHERE audio_id=?", (audio_id,)).fetchone()[0] == "sealed"
    assert homecare_transcription.segments(db, visit_id, audio_id, 1)[0]["text"] == "合成の会話"

    # 再び設定ON＋再同意しても、過去音声の話者分離は自動再処理されず復活しない。
    _set_flag(db, diarization.DIARIZATION_ENABLED_KEY, True, actor)
    _record_diarization(db, actor, inside, expected=2, decision="agreed")
    assert db.execute(
        "SELECT count(*) FROM visit_transcript_diarizations WHERE audio_id=?", (audio_id,),
    ).fetchone()[0] == 1
    row = db.execute(
        "SELECT state,deleted_reason,purged_at FROM visit_transcript_diarizations WHERE diarization_id=?",
        (saved["diarization_id"],),
    ).fetchone()
    assert (row["state"], row["deleted_reason"]) == ("withdrawn", "diarization_revoked") and row["purged_at"] is not None
    assert diarization.visible_spans(db, audio_id, 1, now=now + 4)["visible"] is False


def test_append_only_guards_audit_redaction_policy_notes_and_rollback_carry(world, tmp_path):
    db, actor, inside, _outside = world
    _record_diarization(db, actor, inside, expected=0, decision="agreed")

    # append-only トリガーで UPDATE/DELETE 不可。
    for sql in (
        "UPDATE audio_diarization_consents SET decision='declined'",
        "DELETE FROM audio_diarization_consents",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(sql)

    # 監査には符号と説明版のみ。患者名や自由文は含めない。
    event = db.execute(
        "SELECT after_json FROM audit_events WHERE kind='audio_diarization_consent.record'"
    ).fetchone()
    assert '"decision": "agreed"' in event["after_json"]
    assert '"explanation_version": "v1"' in event["after_json"]
    assert "合成" not in event["after_json"]

    # 運用案が揃っている。
    assert set(diarization.CONSENT_POLICY_NOTES) >= {
        "explanation_text", "personal_device", "co_participants", "withdrawal_effects", "approval_gate",
    }

    # 更新ロールバック時の carry_withdrawals: 撤回後の再同意があっても撤回だけを引き継ぐ。
    newer_path = tmp_path / "newer.db"
    db.execute("VACUUM INTO ?", (str(newer_path),))
    newer = homecare_store.connect(newer_path, REGISTRY.modules)
    try:
        with transaction(newer):
            diarization.revoke_tx(newer, inside, revoked_on=_today(), expected_version=1, actor=actor)
        _record_diarization(newer, actor, inside, expected=2, decision="agreed", explanation_version="v2")
    finally:
        newer.close()

    plain = sqlite3.connect(newer_path)
    try:
        with transaction(db):
            carried = diarization.carry_withdrawals(db, plain)
            carried_again = diarization.carry_withdrawals(db, plain)
    finally:
        plain.close()
    assert carried == [(inside, actor)]
    assert carried_again == []
    assert [(r["version"], r["decision"]) for r in diarization.history(db, inside)] == [(2, "revoked"), (1, "agreed")]
