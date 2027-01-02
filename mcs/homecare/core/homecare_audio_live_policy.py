"""訪問録音の録音中に使える機能の判定（#2093）。読むだけで、何も書かない。

保存用認識・仮字幕・発話ごとの先行処理・仮話者の可否を、開始・入力・推論・返却の前に ``decide`` 1つで毎回算出する。
値は不可の理由コードで、``None`` は可。``recording`` が不可なら録音自体の失効で、ほかも同じ理由になる。
``recording`` が ``None`` のときの不可は、その機能だけの失効で、録音は続ける。

仮字幕・先行処理・仮話者は既定で無効。説明範囲と承認済み能力が分からなければ不可にする。会議の録音の可否はここで決めない。
``generation`` は仮の結果の寿命で、値が変わったら破棄する。起動ごとの値を含むので、世代は同じプロセスの中でだけ比べる
（別のプロセスが確かめ直すときは ``instance`` を渡す。渡せる値は、起動ごとに1回作る実行の識別子だけ）。端末の認可と患者の閲覧範囲は、呼出元の常駐サーバーと経路が確かめる。
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import secrets
import time

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_records as records
import homecare_settings
import homecare_store
import homecare_transcription
from mcs_util import payload_hash, positive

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
_CONFIG_DIGEST = re.compile("[0-9a-f]{64}")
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


def switched_on(db, key):
    """Whether the office turned on one of the live features; none of them is offered on the settings screen yet."""
    return homecare_settings.stored_value(db, SETTINGS, key) is True


def _access_blocker(db, actor_context, now):
    """対象を読む前に確かめる理由。受け口と同じく、サインインの無い呼出しには訪問や録音の有無を返さない。"""
    if audio.restored(db):
        return "restored"
    context = actor_context or {}
    if not (context.get("session_tag") and diarization._session_valid(db, context, now)):
        return audio.caller_blocker(db, actor_context, now=now) or "auth_required"
    return None


def _recording_blocker(db, visit, row, actor_context, starting, transcription_ready, now):
    """訪問と録音の行を確かめた、録音自体を続けられない理由。復旧の保留とサインインは ``_access_blocker`` が先に確かめる。"""
    context = actor_context
    # 保存用認識はここでは実体を読まない。呼出元が不可を確かめた場合だけ反映する。
    reason = audio.blocker(db, visit, starting=starting, transcription_ready=transcription_ready is not False)
    reason = reason or audio.assignment_blocker(visit, context.get("staff_id"))
    if reason is not None:
        return reason
    if row is None:
        return audio.start_refusal(db, visit["visit_id"], context["session_tag"], now=now)
    holder = consent.recording_consent(db, visit["patient_id"])
    if holder is None:
        return "no_consent"
    if (row["actor"] != context["staff_id"] or row["session_tag"] != context["session_tag"]
            or row["patient_id"] != visit["patient_id"] or row["visit_date"] != visit["visit_date"]
            or row["consent_id"] != holder["consent_id"]):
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
        # 権限を外して戻した場合も新しい世代にする。
        "staff_version": db.execute("SELECT version FROM staff WHERE staff_id=?", (row["actor"],)).fetchone()[0],
        "consent": row["consent_id"], "config": config_digest,
        "switches": [[item["key"], item["version"]] for item in switches],
    })


def decide(db, *, phase, demo, actor_context, visit_id=None, meeting_id=None, audio_id=None, generation=None,
           speaker_generation=None, transcription_ready=None, capabilities=no_capabilities,
           explained=consent.explained_live_scope, config_digest=None, instance=None, now=None):
    """この訪問でいま使える機能。``phase`` が start 以外なら ``audio_id`` の録音を照合する。

    ``actor_context`` はサインインの情報。``session_id`` があればサインインの取消し・期限・無操作も確かめるので、
    リクエストの外で呼ぶ ``infer`` では、呼出し側が ``session_id`` を渡す（サインイン無しの起動では ``None``）。``demo`` は体験版のサーバーかどうか。
    ``capabilities()`` は承認済み構成の能力の集合、``config_digest`` はその構成の識別値（64桁の16進。無ければ録音中の
    機能は不可）、``explained(db, patient_id)`` は現行の説明に含まれる録音中の利用を返す。切替えが無効なら呼ばない。
    ``generation``・``speaker_generation`` に前回の値を渡すと、変わっていた場合は録音中の機能を
    ``generation_changed`` にする。``instance`` は起動ごとに1回作る実行の識別子で、省くとこのプロセスの値。

    台帳は1つの読取りで確かめる。保存用認識の準備は構成の実体を読むので取引の外で、開始と、先行処理がほかの条件を
    満たすときだけ確かめる。確かめていない ``transcription`` は ``not_checked``。取引の中から呼んで確認が要る場合は、
    確認済みの値を ``transcription_ready`` で渡す。渡さなければ ``ValueError("bad_request")``。``meeting_id`` を渡すとすべて ``meeting`` を返すので、会議の録音の可否には使わない。"""
    if phase not in PHASES:
        raise ValueError("bad_request")
    if meeting_id is not None:
        return _denied("meeting")
    starting = phase == "start"
    if starting:
        if audio_id is not None or generation is not None or speaker_generation is not None:
            raise ValueError("bad_request")
    elif not positive(audio_id):
        raise ValueError("bad_request")
    if instance is not None and (not isinstance(instance, str) or not instance):
        raise ValueError("bad_request")
    asked = {"starting": starting, "demo": demo, "actor_context": actor_context, "visit_id": visit_id,
             "audio_id": audio_id, "generation": generation, "speaker_generation": speaker_generation,
             "capabilities": capabilities, "explained": explained, "config_digest": config_digest,
             "instance": _BOOT if instance is None else instance, "now": time.time() if now is None else now}
    while True:
        if db.in_transaction:
            result = _decide(db, transcription_ready=transcription_ready, **asked)
        else:
            with homecare_store.read_snapshot(db):
                result = _decide(db, transcription_ready=transcription_ready, **asked)
        if isinstance(result, Decision):
            return result
        # 保存用認識の確認が要る患者。読取りを閉じてから確かめ、全体を読み直す。
        if db.in_transaction:
            raise ValueError("bad_request")  # 呼出元の取引を握ったまま構成の実体を読まない
        transcription_ready = bool(audio._transcription_ready(db, result))
        if now is None:
            asked["now"] = time.time()  # 確認の間に切れたサインインや途切れた録音を、読み直しで有効にしない


def _decide(db, *, starting, demo, actor_context, visit_id, audio_id, generation, speaker_generation,
            transcription_ready, capabilities, explained, config_digest, instance, now):
    """``Decision``。保存用認識の確認が先に要るときは、その患者の番号。"""
    reason = _access_blocker(db, actor_context, now)
    if reason is not None:
        return _denied(reason)
    visit = audio._visit(db, visit_id)
    row = None if starting else audio._row(db, visit_id, audio_id)
    patient_id = visit["patient_id"]
    reason = _recording_blocker(db, visit, row, actor_context, starting, transcription_ready, now)
    if reason is not None:
        return _denied(reason)
    if starting and transcription_ready is None:
        return patient_id
    current = None if starting else _generation(db, visit, row, config_digest, instance)
    stale = generation is not None and generation != current
    configured = isinstance(config_digest, str) and _CONFIG_DIGEST.fullmatch(config_digest) is not None
    covered = approved = speaker = None
    live = {}
    for feature, (key, scopes, abilities) in REQUIREMENTS.items():
        holder = None
        if demo:
            live[feature] = "demo"
            continue
        if not switched_on(db, key):
            live[feature] = "off"
            continue
        if feature == "live_speaker":
            if diarization.allowed(db, patient_id, visit_id=visit_id, now=now):
                holder = diarization.diarization_consent(db, patient_id)
            if holder is None:
                live[feature] = "no_diarization"
                continue
        covered = explained(db, patient_id) if covered is None else covered
        if not set(scopes) <= set(covered):
            live[feature] = "scope_unknown"
            continue
        approved = capabilities() if approved is None and configured else approved
        if not configured or not set(abilities) <= set(approved):
            live[feature] = "not_approved"
            continue
        if feature == "precompute":
            if transcription_ready is None:
                return patient_id
            if not transcription_ready:
                live[feature] = "transcription_not_ready"
                continue
        changed = stale
        if holder is not None and current is not None:
            speaker = payload_hash([current, holder["diarization_consent_id"]])
            changed = stale or speaker_generation not in (None, speaker)
        live[feature] = "generation_changed" if changed else None
    transcription = ("not_checked" if transcription_ready is None else
                     None if transcription_ready else "transcription_not_ready")
    return Decision(recording=None, transcription=transcription, generation=current, speaker_generation=speaker, **live)
