"""訪問録音の録音中に使える機能の判定（#2093）。読むだけで、何も書かない。

保存用認識・仮字幕・発話ごとの先行処理・仮話者の可否を、開始・入力・推論・返却の前に ``decide`` 1つで毎回算出する。
値は不可の理由コードで、``None`` は可。``recording`` が不可なら録音自体の失効で、ほかも同じ理由になる。
``recording`` が ``None`` のときの不可は、その機能だけの失効で、録音は続ける。

仮字幕・先行処理・仮話者は既定で無効。説明範囲と承認済み能力が分からなければ不可にする。会議の録音の可否はここで決めない。
``generation`` は仮の結果の寿命で、値が変わったら破棄する。起動ごとの値を含むので、世代は同じプロセスの中でだけ比べる
（別のプロセスが確かめ直すときは ``instance`` を渡す）。端末の認可と患者の閲覧範囲は、呼出元の常駐サーバーと経路が確かめる。
"""
from __future__ import annotations

from dataclasses import dataclass
import secrets
import time

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_records as records
import homecare_settings
import homecare_transcription
from mcs_util import payload_hash

LIVE_PREVIEW_KEY = "core.audio.live_preview_enabled"
PRECOMPUTE_KEY = "core.audio.precompute_enabled"
LIVE_SPEAKER_KEY = "core.audio.live_speaker_enabled"
SETTINGS = {key: {"label": label, "type": "bool", "default": False}
            for key, label in ((LIVE_PREVIEW_KEY, "録音中に仮字幕を表示する"),
                               (PRECOMPUTE_KEY, "発話ごとに保存用認識を先に進める"),
                               (LIVE_SPEAKER_KEY, "録音中の匿名の話者区分を表示する"))}
# start は録音の行がない開始の前。ほかは録音中の片の入力・推論・応答を返す直前。
PHASES = ("start", "input", "infer", "respond")
FEATURES = ("transcription", "live_preview", "precompute", "live_speaker")
# 機能ごとの (切替えの設定, 説明に含まれる必要がある範囲, 承認に必要な能力)。
REQUIREMENTS = {
    "live_preview": (LIVE_PREVIEW_KEY, ("live_preview",), ("live_preview",)),
    "precompute": (PRECOMPUTE_KEY, ("live_preview",), ("live_preview", "precompute")),
    "live_speaker": (LIVE_SPEAKER_KEY, ("live_speaker",), ("live_speaker",)),
}
_BOOT = secrets.token_hex(16)
# 切って入れ直した間に判定が走らなくても、世代が変わるように版を含める設定。
_VERSIONED_KEYS = (audio.ENABLED_KEY, diarization.DIARIZATION_ENABLED_KEY, homecare_transcription.ENABLED,
                   LIVE_PREVIEW_KEY, PRECOMPUTE_KEY, LIVE_SPEAKER_KEY)


@dataclass(frozen=True)
class Decision:
    """不可の理由コード（``None`` は可）と、仮の結果の寿命。"""

    recording: str | None
    transcription: str | None
    live_preview: str | None
    precompute: str | None
    live_speaker: str | None
    generation: str | None = None
    speaker_generation: str | None = None


def no_capabilities():
    """構成の承認が渡されていないときの、承認済み能力。"""
    return frozenset()


def _denied(code):
    return Decision(recording=code, **dict.fromkeys(FEATURES, code))


def _switch(db, key):
    return homecare_settings.stored_value(db, SETTINGS, key) is True


def _recording_blocker(db, visit, row, actor_context, starting, now):
    """録音自体を続けられない理由。既存の開始と片の受付と同じ条件を確かめる。"""
    if audio.restored(db):
        return "restored"
    reason = audio.blocker(db, visit, starting=starting)
    if reason is not None:
        return reason
    context = actor_context or {}
    reason = audio.caller_blocker(db, actor_context) or audio.assignment_blocker(visit, context.get("staff_id"))
    if reason is not None:
        return reason
    if not context.get("session_tag") or not diarization._session_valid(db, context, now):
        return "auth_required"
    if row is None:
        return None
    if (row["actor"] != context["staff_id"] or row["session_tag"] != context["session_tag"]
            or row["patient_id"] != visit["patient_id"] or row["visit_date"] != visit["visit_date"]
            or row["consent_id"] != consent.recording_consent(db, visit["patient_id"])["consent_id"]):
        return "audio_not_allowed"
    return None if audio._live(row, now) else "recording_ended"


def _generation(db, visit, row, config_digest, instance):
    marks = ",".join("?" * len(_VERSIONED_KEYS))
    switches = db.execute(f"SELECT key,version FROM homecare_settings WHERE key IN ({marks}) ORDER BY key",
                          _VERSIONED_KEYS).fetchall()
    return payload_hash({
        "instance": instance, "audio": row["audio_id"], "patient": visit["patient_id"], "visit": visit["visit_id"],
        "visit_version": visit["version"], "staff": row["actor"],
        "qualifications": records.qualifications(db, row["actor"]), "session": row["session_tag"],
        "consent": row["consent_id"], "config": config_digest,
        "switches": [[item["key"], item["version"]] for item in switches],
    })


def decide(db, *, phase, demo, actor_context, visit_id=None, meeting_id=None, audio_id=None, generation=None,
           transcription_ready=None, capabilities=no_capabilities, explained=consent.explained_live_scope,
           config_digest=None, instance=None, now=None):
    """この訪問でいま使える機能。``phase`` が start 以外なら ``audio_id`` の録音を照合する。

    ``demo`` は体験版のサーバーかどうか。``capabilities()`` は承認済み構成の能力の集合、``config_digest`` はその構成の
    識別値、``explained(db, patient_id)`` は現行の説明に含まれる録音中の利用を返す。切替えが無効なら、どちらも呼ばない。
    ``generation`` に前回の値を渡すと、変わっていた場合は録音中の機能を ``generation_changed`` にする。
    保存用認識の準備は構成の実体を読むので、開始と、先行処理がほかの条件を満たすときだけ確かめる。確かめていない
    ``transcription`` は ``not_checked``。呼出元が確認済みなら ``transcription_ready`` で渡す。
    ``meeting_id`` を渡すとすべて ``meeting`` を返すので、会議の録音の可否にはこの関数を使わない。"""
    if phase not in PHASES:
        raise ValueError("bad_request")
    if meeting_id is not None:
        return _denied("meeting")
    if (phase == "start") != (audio_id is None):
        raise ValueError("bad_request")
    now = time.time() if now is None else now
    starting = phase == "start"
    visit = audio._visit(db, visit_id)
    row = None if starting else audio._row(db, visit_id, audio_id)
    patient_id = visit["patient_id"]
    reason = _recording_blocker(db, visit, row, actor_context, starting, now)
    if reason is not None:
        return _denied(reason)
    if transcription_ready is None and starting:
        transcription_ready = True  # 開始の判定は保存用認識を audio.blocker が確かめ済み
    current = None if starting else _generation(db, visit, row, config_digest, instance or _BOOT)
    stale = generation is not None and generation != current
    covered = approved = None
    live = {}
    for feature, (key, scopes, abilities) in REQUIREMENTS.items():
        if demo:
            live[feature] = "demo"
        elif not _switch(db, key):
            live[feature] = "off"
        elif feature == "live_speaker" and not diarization.allowed(db, patient_id, visit_id=visit_id, now=now):
            live[feature] = "no_diarization"
        else:
            covered = explained(db, patient_id) if covered is None else covered
            if not set(scopes) <= set(covered):
                live[feature] = "scope_unknown"
                continue
            approved = capabilities() if approved is None else approved
            if not set(abilities) <= set(approved):
                live[feature] = "not_approved"
                continue
            if feature == "precompute":
                if transcription_ready is None:
                    transcription_ready = audio._transcription_ready(db, patient_id)
                if not transcription_ready:
                    live[feature] = "transcription_not_ready"
                    continue
            live[feature] = "generation_changed" if stale else None
    transcription = ("not_checked" if transcription_ready is None else
                     None if transcription_ready else "transcription_not_ready")
    speaker = None
    if current is not None and live["live_speaker"] is None:
        speaker = payload_hash([current, diarization.diarization_consent(db, patient_id)["diarization_consent_id"]])
    return Decision(recording=None, transcription=transcription, generation=current, speaker_generation=speaker, **live)
