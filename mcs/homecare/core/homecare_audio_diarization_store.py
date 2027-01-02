"""訪問録音の話者分離の独立同意と発言番号を維持した話者区間の保存・保持管理（#1671・#1672）。

録音同意（``audio_consents``）とは独立した ``audio_diarization_consents`` を持ち、
進行中録音の ``consent_id`` を変えずに話者分離の同意・撤回・説明版を記録する。
話者区間（``visit_transcript_diarizations``・``visit_transcript_speaker_spans``）は
既存の発言番号（``visit_transcript_segments.n``）を維持し、本人名・声紋・原音複製を保存しない。
保持期限は原音（``visit_audio.delete_after``）と連動させ、原音より長く残さない。
消去は論理削除（監査 ``audio.diarization.delete``）と物理削除（監査 ``audio.diarization.purged``）を
分離して追跡し、監査ログに会話本文・声の特徴量・本人名・ファイルパスを残さない。
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time

import homecare_audio as audio
import homecare_audio_consent as consent
from homecare_audio_isolation import MAX_SPEAKER_CANDIDATES
import homecare_links as links
import homecare_settings
import homecare_visits as visits
from homecare_records import InvalidFields, calendar_date, require_actor
from homecare_store import Conflict, audit, system_audit, in_values
from mcs_util import positive, strict_json

SYSTEM = "core.audio_retention"
DIARIZATION_ENABLED_KEY = "core.audio.diarization_enabled"
DIARIZATION_SETTING_DECLARATION = {
    "label": "訪問録音の話者分離を使う",
    "type": "bool",
    "default": False,
    "description": "話者分離の同意を記録した患者の訪問録音で、導入先のMac内だけで発言ごとの話者区分を補助表示します。"
                   "切っても、同意の取消しと話者区分の削除はこれまでどおり行います。",
    "security_sensitive": True,
    "resident_required": True,
    "admin_only": True,
    "implemented": True,
}
_SETTING_SCHEMA = {DIARIZATION_ENABLED_KEY: DIARIZATION_SETTING_DECLARATION}

RECIPIENTS = {"self": "本人", "family": "家族", "other": "その他の代理の方"}
DECISIONS = {"agreed": "同意する", "declined": "同意しない"}
ALL_DECISIONS = ("agreed", "declined", "revoked")
EXPLANATION_VERSION_MAX_LENGTH = 40
SPEAKER_LABEL_MAX_LENGTH = 32
MAX_CANDIDATES = MAX_SPEAKER_CANDIDATES

DIARIZATION_STATES = ("none", "ready", "failed", "withdrawn", "expired", "offsite_excluded")
SAVEABLE_STATES = ("none", "ready", "failed")
DELETE_REASONS = ("revoked", "diarization_revoked", "refused", "expired", "visit_cancelled", "offsite_excluded")
SPAN_KINDS = ("single", "overlap", "unknown")

_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_EXPLANATION_VERSION = re.compile(r"v[1-9][0-9]{0,2}(?:\.[0-9]{1,2})?")
_SPEAKER_LABEL = re.compile(r"(?:S[1-9][0-9]{0,2}|speaker_[1-9][0-9]{0,2}|unknown|overlap)")


def _valid_explanation_version(value):
    return isinstance(value, str) and len(value) <= EXPLANATION_VERSION_MAX_LENGTH and bool(
        _EXPLANATION_VERSION.fullmatch(value)
    )


def _valid_speaker_label(value):
    return isinstance(value, str) and len(value) <= SPEAKER_LABEL_MAX_LENGTH and bool(
        _SPEAKER_LABEL.fullmatch(value)
    )

_CONSENT_COLUMNS = (
    "diarization_consent_id,patient_id,version,explained_on,explanation_version,"
    "recipient,decision,revoked_on,actor,created_at"
)
_DIARIZATION_COLUMNS = (
    "diarization_id,audio_id,transcript_version,diarization_version,config_digest,"
    "state,segment_count,deleted_at,deleted_reason,purged_at,version,created_at,updated_at"
)
_SPAN_ALLOWED_KEYS = frozenset({
    "audio_id", "segment_n", "char_start", "char_end", "start_sample", "end_sample",
    "speaker_label", "kind", "candidates", "candidates_json", "confidence",
})

# 患者への説明文・個人端末・同席者の扱い・撤回時影響の運用案（#1671）。
# 説明運用の承認前は DIARIZATION_ENABLED_KEY を既定無効（False）のまま維持する。
CONSENT_POLICY_NOTES = {
    "explanation_text": (
        "訪問会話の録音とは別に、会話の中で誰の発言かを補助表示するための話者分離について説明し、"
        "個別の同意を記録します。処理は導入先のMac内だけで行い、外部の事業者へ音声や特徴量を送りません。"
        "声の特徴量（声紋）や本人氏名は保存せず、録音ごとの仮の話者番号だけを原音の保存期限内で扱います。"
        "話者分離の同意はいつでも撤回でき、撤回しても既存の文字記録は維持されます。"
    ),
    "personal_device": (
        "話者分離の利用・閲覧はサインイン済みの有効な職員セッションに限り、"
        "端末の取消しやサインアウト後は即時拒否します。"
        "個人端末内には音声・声の特徴量・話者区間データを永続保存しません。"
    ),
    "co_participants": (
        "訪問時に同席する家族・介護職員・他職種等へは、録音と話者分離の扱いを口頭で案内し、"
        "その訪問での録音拒否または話者分離の撤回で即時に停止できます。"
        "同席者の氏名や声の特徴量は台帳へ記録せず、録音限りの仮ラベルのみを用います。"
    ),
    "withdrawal_effects": {
        "recording_revoked": (
            "録音同意の撤回時は、音声アクセス・新規録音・話者分離・新規要約を即時停止し、"
            "音声と話者区間を削除します。既存の文字記録は維持します。"
        ),
        "diarization_revoked": (
            "話者分離のみ撤回時は、話者分離と表示を即時停止して話者区間を削除します。"
            "録音・再生および既存の文字記録は既存規則に従い維持します。"
        ),
        "re_agreed": (
            "拒否・撤回後に再同意した場合も、過去の音声や文字に対する自動再処理は行いません。"
        ),
    },
    "approval_gate": (
        "説明文および運用案の承認前は core.audio.diarization_enabled を既定無効（False）のまま維持し、"
        "未確認の患者に対しては話者分離を実行・表示しません。"
    ),
}


def _core_registry():
    import homecare_modules  # the declarations of the core only; no module's screens or routes are loaded
    return homecare_modules.Registry([])


def _has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _meeting_sql(db):
    """会議の患者を引く列と JOIN。会議録音（0091）より前の台帳へ戻した後は列が無いので、NULL にして JOIN を省く。"""
    if audio._has_meeting_column(db) and _has_table(db, "patient_meetings"):
        return "m.patient_id", "LEFT JOIN patient_meetings m ON m.meeting_id=a.meeting_id "
    return "NULL", ""


def _has_control(text):
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _valid_short_token(value, max_len):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= max_len
        and value == value.strip()
        and not _has_control(value)
    )


def _is_int(value):
    return type(value) is int


def _switched_on(db):
    schema = (
        homecare_settings.CORE_SCHEMA
        if DIARIZATION_ENABLED_KEY in homecare_settings.CORE_SCHEMA
        else _SETTING_SCHEMA
    )
    return homecare_settings.stored_value(db, schema, DIARIZATION_ENABLED_KEY) is True


def diarization_enabled(db):
    """Whether the office enabled diarization and the ledger is not under a restore hold."""
    return _switched_on(db) and not audio.restored(db)


def disable_tx(db, registry, *, reason):
    """Turn diarization off as the system (for example after a ledger restore). Nothing is written when already off."""
    if not db.in_transaction:
        raise RuntimeError("diarization setting write outside transaction")
    row = db.execute(
        "SELECT setting_id,value_json FROM homecare_settings WHERE key=?",
        (DIARIZATION_ENABLED_KEY,),
    ).fetchone()
    if row is None or row["value_json"] == "false":
        return False
    now = time.time()
    db.execute(
        "UPDATE homecare_settings SET value_json='false',version=version+1,updated_by=NULL,updated_at=? "
        "WHERE setting_id=?",
        (now, row["setting_id"]),
    )
    system_audit(
        db, registry or _core_registry(), SYSTEM, "settings.update", row["setting_id"],
        {"key": DIARIZATION_ENABLED_KEY, "value": row["value_json"] == "true"},
        {"key": DIARIZATION_ENABLED_KEY, "value": False, "reason": reason},
    )
    return True


# ---- VA12: 独立した話者分離同意 ----

def latest(db, patient_id):
    """The diarization consent row in effect for the patient, or None when none was ever recorded."""
    if not _has_table(db, "audio_diarization_consents"):
        return None
    row = db.execute(
        f"SELECT {_CONSENT_COLUMNS} FROM audio_diarization_consents "
        "WHERE patient_id=? ORDER BY version DESC LIMIT 1",
        (patient_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def history(db, patient_id):
    """Every diarization consent row of the patient, newest first."""
    if not _has_table(db, "audio_diarization_consents"):
        return []
    return [
        dict(row)
        for row in db.execute(
            f"SELECT {_CONSENT_COLUMNS} FROM audio_diarization_consents "
            "WHERE patient_id=? ORDER BY version DESC",
            (patient_id,),
        )
    ]


def diarization_consent(db, patient_id):
    """The row that allows diarization for this patient now, or None: only the latest row counts."""
    row = latest(db, patient_id)
    return row if row is not None and row["decision"] == "agreed" else None


def live_speaker_explained_versions(db, patient_id):
    """The consent versions whose explanation included the speaker labels while recording (#2093); none on an older
    ledger."""
    if not consent.has_column(db, "audio_diarization_consents", "live_speaker_explained"):
        return frozenset()
    return frozenset(row[0] for row in db.execute(
        "SELECT version FROM audio_diarization_consents WHERE patient_id=? AND live_speaker_explained=1",
        (patient_id,)))


def _session_valid(db, actor_context, now):
    if audio.caller_blocker(db, actor_context, now=now) is not None:
        return False
    tag = actor_context.get("session_tag")
    return tag is None or (isinstance(tag, str) and _HEX32.fullmatch(tag) is not None)


def allowed(db, patient_id, *, visit_id=None, actor_context=None, allowed_projects=None, now=None):
    """Whether diarization may run for this patient now: requires setting ON, no restore hold, active recording
    consent, and active diarization consent. Unrecorded or declined stays False."""
    if not positive(patient_id):
        return False
    now = time.time() if now is None else float(now)
    if allowed_projects is not None:
        inside = links.in_scope_patient_ids(db, allowed_projects)
        if inside is not None and patient_id not in inside:
            return False
    if actor_context is not None and not _session_valid(db, actor_context, now):
        return False
    if not diarization_enabled(db):
        return False
    if consent.recording_consent(db, patient_id) is None:
        return False
    if diarization_consent(db, patient_id) is None:
        return False
    if visit_id is not None:
        if not positive(visit_id):
            return False
        visit = db.execute(
            "SELECT patient_id,status FROM visits WHERE visit_id=?",
            (visit_id,),
        ).fetchone()
        if visit is None or visit["patient_id"] != patient_id or visit["status"] == "cancelled":
            return False
        if audio.refused(db, visit_id):
            return False
    return True


def _expected_consent(db, patient_id, expected_version):
    current = latest(db, patient_id)
    if not _is_int(expected_version) or expected_version != (current["version"] if current else 0):
        raise Conflict("version_conflict")
    return current


def _check_patient(db, patient_id, allowed_projects):
    if not positive(patient_id):
        raise InvalidFields(["patient"])
    links.require_patient_scope(db, patient_id, allowed_projects)
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")


def _insert_consent(db, patient_id, current, row, actor):
    version = (current["version"] if current else 0) + 1
    # The new column is named only when true: its default covers the rest, and an older ledger is written as before.
    sql = (
        "INSERT INTO audio_diarization_consents("
        "patient_id,version,explained_on,explanation_version,recipient,decision,revoked_on,actor,created_at,"
        "live_speaker_explained) VALUES(?,?,?,?,?,?,?,?,?,1)"
        if row.get("live_speaker_explained") else
        "INSERT INTO audio_diarization_consents("
        "patient_id,version,explained_on,explanation_version,recipient,decision,revoked_on,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?)"
    )
    consent_id = db.execute(
        sql,
        (
            patient_id,
            version,
            row["explained_on"],
            row["explanation_version"],
            row["recipient"],
            row["decision"],
            row.get("revoked_on"),
            actor,
            time.time(),
        ),
    ).lastrowid
    # Fixed codes, dates, explanation version and a yes/no only: never patient names or free text.
    after = {"patient_id": patient_id, "version": version, "decision": row["decision"],
             "recipient": row["recipient"], "explanation_version": row["explanation_version"]}
    if "live_speaker_explained" in row:  # only where the screen asked
        after["live_speaker_explained"] = row["live_speaker_explained"]
    audit(db, actor, "audio_diarization_consent.record", consent_id, None, after)
    return dict(
        db.execute(
            f"SELECT {_CONSENT_COLUMNS} FROM audio_diarization_consents WHERE diarization_consent_id=?",
            (consent_id,),
        ).fetchone()
    )


def record_tx(db, patient_id, values, *, expected_version, actor, allowed=None):
    """Record a diarization explanation and decision; ``(new row, previous row)``.

    Never alters ``audio_consents`` or any active recording's ``consent_id``, and re-agreeing never
    schedules automatic reprocessing of past audio. Works even when ``core.audio.diarization_enabled`` is False."""
    if not db.in_transaction:
        raise RuntimeError("diarization consent write outside transaction")
    require_actor(db, actor)
    _check_patient(db, patient_id, allowed)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = []
    explained_on = values.get("explained_on")
    if not calendar_date(explained_on) or explained_on > visits.site_today():
        bad.append("explained_on")
    explanation_version = values.get("explanation_version")
    if not _valid_explanation_version(explanation_version):
        bad.append("explanation_version")
    for field, choices in (("recipient", RECIPIENTS), ("decision", DECISIONS)):
        if not isinstance(values.get(field), str) or values[field] not in choices:
            bad.append(field)
    if consent.scope_refused(db, values, "live_speaker_explained", values.get("decision"), "live_speaker",
                             "audio_diarization_consents"):
        bad.append("live_speaker_explained")
    if set(values) - {"explained_on", "explanation_version", "recipient", "decision", "live_speaker_explained"}:
        bad.append("values")
    if bad:
        raise InvalidFields(sorted(bad))
    current = _expected_consent(db, patient_id, expected_version)
    row = dict(values)  # every key was checked above
    inserted = _insert_consent(db, patient_id, current, row, actor)
    if current is not None and current["decision"] == "agreed" and inserted["decision"] != "agreed":
        if _has_table(db, "visit_transcript_diarizations"):
            discard_diarization_tx(db, reason="diarization_revoked", patient_id=patient_id, actor=actor)
    return inserted, current


def revoke_tx(db, patient_id, *, revoked_on, expected_version, actor, allowed=None):
    """Withdraw a diarization consent; ``(new row, previous row)``. Earlier rows remain append-only.

    Marks the patient's active diarizations withdrawn in the same transaction without touching recording audio
    or transcripts. Allowed even when ``core.audio.diarization_enabled`` is False."""
    if not db.in_transaction:
        raise RuntimeError("diarization consent write outside transaction")
    require_actor(db, actor)
    _check_patient(db, patient_id, allowed)
    if not calendar_date(revoked_on) or revoked_on > visits.site_today():
        raise InvalidFields(["revoked_on"])
    current = _expected_consent(db, patient_id, expected_version)
    if current is None or current["decision"] != "agreed":
        raise Conflict("already_ended")
    if revoked_on < current["explained_on"]:
        raise InvalidFields(["revoked_on"])
    row = {
        "explained_on": current["explained_on"],
        "explanation_version": current["explanation_version"],
        "recipient": current["recipient"],
        "decision": "revoked",
        "revoked_on": revoked_on,
    }
    inserted = _insert_consent(db, patient_id, current, row, actor)
    if _has_table(db, "visit_transcript_diarizations"):
        discard_diarization_tx(db, reason="diarization_revoked", patient_id=patient_id, actor=actor)
    return inserted, current


def carry_withdrawals(db, newer):
    """Carry diarization declines and revocations from ``newer`` into a rolled-back ledger ``db``.

    Same safety contract as ``homecare_audio_consent.carry_withdrawals``: never imports an agreement,
    never replaces an existing refusal, keeps the first decline or revocation since the copy even if
    the patient agreed again later, and reads ``newer`` by position. Returns ``[(patient_id, actor), ...]``."""
    if not db.in_transaction:
        raise RuntimeError("diarization consent write outside transaction")
    if not _has_table(db, "audio_diarization_consents") or not _has_table(newer, "audio_diarization_consents"):
        return []
    ended = newer.execute(
        "SELECT patient_id,version,explained_on,explanation_version,recipient,decision,revoked_on,actor,created_at "
        "FROM audio_diarization_consents WHERE decision<>'agreed' ORDER BY patient_id,version"
    ).fetchall()
    patients = []
    for (
        patient_id, version, explained_on, explanation_version,
        recipient, decision, revoked_on, actor, created_at,
    ) in ended:
        current = latest(db, patient_id)
        held_version = current["version"] if current else 0
        if version <= held_version or (current is not None and current["decision"] != "agreed"):
            continue
        if current is None and db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
            continue
        if db.execute("SELECT 1 FROM staff WHERE staff_id=?", (actor,)).fetchone() is None:
            raise RuntimeError("homecare_consent_actor_missing")
        db.execute(
            "INSERT INTO audio_diarization_consents("
            "patient_id,version,explained_on,explanation_version,recipient,decision,revoked_on,actor,created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?)",
            (
                patient_id, held_version + 1, explained_on, explanation_version,
                recipient, decision, revoked_on, actor, created_at,
            ),
        )
        patients.append((patient_id, actor))
    _carry_narrowed_scope(db, newer)
    return patients


def _carry_narrowed_scope(db, newer):
    """The speaker-separation side of ``homecare_audio_consent``'s narrowing (#2093): after the refusals, an
    agreement made again since the copy without the speaker labels explained takes that scope away here too."""
    if not (consent.has_column(db, "audio_diarization_consents", "live_speaker_explained")
            and consent.has_column(newer, "audio_diarization_consents", "live_speaker_explained")):
        return
    for patient_id, version, actor, created_at in newer.execute(
            "SELECT patient_id,version,actor,created_at FROM audio_diarization_consents "
            "WHERE decision='agreed' AND live_speaker_explained=0 ORDER BY patient_id,version").fetchall():
        current = latest(db, patient_id)
        if current is None or version <= current["version"] \
                or current["version"] not in live_speaker_explained_versions(db, patient_id):
            continue
        if db.execute("SELECT 1 FROM staff WHERE staff_id=?", (actor,)).fetchone() is None:
            raise RuntimeError("homecare_consent_actor_missing")
        db.execute(
            "INSERT INTO audio_diarization_consents("
            "patient_id,version,explained_on,explanation_version,recipient,decision,actor,created_at"
            ") VALUES(?,?,?,?,?,'agreed',?,?)",
            (patient_id, current["version"] + 1, current["explained_on"], current["explanation_version"],
             current["recipient"], actor, created_at),
        )


# ---- VA13: 発言番号を維持した話者区間保存・可視判定・論理/物理削除・復元再評価 ----

def _validate_candidates(span):
    has_list = "candidates" in span
    has_json = "candidates_json" in span
    if has_list and has_json:
        raise InvalidFields(["candidates"])
    if has_json:
        raw = span["candidates_json"]
        if not isinstance(raw, str):
            raise InvalidFields(["candidates_json"])
        try:
            items = strict_json(raw)
        except (ValueError, RecursionError, TypeError):
            raise InvalidFields(["candidates_json"]) from None
    elif has_list:
        items = span["candidates"]
    else:
        items = []
    if not isinstance(items, list) or len(items) > MAX_CANDIDATES:
        raise InvalidFields(["candidates"])
    normalized = []
    for entry in items:
        if isinstance(entry, str):
            if not _valid_speaker_label(entry):
                raise InvalidFields(["candidates"])
            normalized.append(entry)
        elif isinstance(entry, dict):
            if set(entry) - {"speaker_label", "confidence"} or "speaker_label" not in entry:
                raise InvalidFields(["candidates"])
            if not _valid_speaker_label(entry["speaker_label"]):
                raise InvalidFields(["candidates"])
            conf = entry.get("confidence")
            if conf is not None:
                if (
                    isinstance(conf, bool)
                    or type(conf) not in (int, float)
                    or not math.isfinite(conf)
                    or not (0.0 <= conf <= 1.0)
                ):
                    raise InvalidFields(["candidates"])
                normalized.append({"speaker_label": entry["speaker_label"], "confidence": float(conf)})
            else:
                normalized.append({"speaker_label": entry["speaker_label"]})
        else:
            raise InvalidFields(["candidates"])
    return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))


def _validate_span(span, *, audio_id, audio_samples, seg_map):
    if not isinstance(span, dict):
        raise InvalidFields(["spans"])
    if set(span) - _SPAN_ALLOWED_KEYS:
        raise InvalidFields(["spans"])
    if "audio_id" in span and (not _is_int(span["audio_id"]) or span["audio_id"] != audio_id):
        raise InvalidFields(["audio_id"])
    segment_n = span.get("segment_n")
    if not _is_int(segment_n) or segment_n < 0 or segment_n not in seg_map:
        raise InvalidFields(["segment_n"])
    seg = seg_map[segment_n]
    char_start = span.get("char_start")
    char_end = span.get("char_end")
    if (
        not _is_int(char_start)
        or not _is_int(char_end)
        or char_start < 0
        or char_end <= char_start
        or char_end > len(seg["text"])
    ):
        raise InvalidFields(["char_range"])
    start_sample = span.get("start_sample")
    end_sample = span.get("end_sample")
    if (
        not _is_int(start_sample)
        or not _is_int(end_sample)
        or start_sample < 0
        or end_sample <= start_sample
        or start_sample < seg["start_sample"]
        or end_sample > seg["end_sample"]
        or end_sample > audio_samples
    ):
        raise InvalidFields(["sample_range"])
    speaker_label = span.get("speaker_label")
    if not _valid_speaker_label(speaker_label):
        raise InvalidFields(["speaker_label"])
    kind = span.get("kind")
    if not isinstance(kind, str) or kind not in SPAN_KINDS:
        raise InvalidFields(["kind"])
    candidates_json = _validate_candidates(span)
    confidence = span.get("confidence")
    if confidence is not None:
        if (
            isinstance(confidence, bool)
            or type(confidence) not in (int, float)
            or not math.isfinite(confidence)
            or not (0.0 <= confidence <= 1.0)
        ):
            raise InvalidFields(["confidence"])
        confidence = float(confidence)
    return (
        audio_id,
        segment_n,
        char_start,
        char_end,
        start_sample,
        end_sample,
        speaker_label,
        kind,
        candidates_json,
        confidence,
    )


def _audio_target_status(audio_row, refused_visits, refused_meetings):
    """Validate visit or conference target attached to a ``visit_audio`` row.
    Returns ``(ok, reason)`` where ``reason`` is ``None`` when allowed."""
    visit_id = audio_row["visit_id"]
    meeting_id = audio_row["meeting_id"] if "meeting_id" in audio_row.keys() else None
    if visit_id is not None:
        if audio_row["visit_patient_id"] is None or audio_row["patient_id"] != audio_row["visit_patient_id"]:
            return False, "corrupted"
        if audio_row["visit_status"] == "cancelled":
            return False, "visit_cancelled"
        if visit_id in refused_visits:
            return False, "refused"
        return True, None
    if meeting_id is not None:
        if audio_row["meeting_patient_id"] is None or audio_row["patient_id"] != audio_row["meeting_patient_id"]:
            return False, "corrupted"
        if meeting_id in refused_meetings:
            return False, "refused"
        return True, None
    return False, "corrupted"


def save_diarization_tx(
    db,
    *,
    audio_id,
    transcript_version,
    config_digest,
    state,
    spans,
    diarization_consent_id=None,
    actor=None,
    registry=None,
    now=None,
):
    """Validate and atomically store one diarization result and its speaker spans.

    Refuses delayed saves when diarization is disabled, under restore hold, expired, withdrawn,
    visit-cancelled, or missing valid recording/diarization consent."""
    if not db.in_transaction:
        raise RuntimeError("diarization write outside transaction")
    now = time.time() if now is None else float(now)
    if actor is not None:
        require_actor(db, actor)
    if not positive(audio_id):
        raise InvalidFields(["audio_id"])
    if not positive(transcript_version):
        raise InvalidFields(["transcript_version"])
    if not isinstance(config_digest, str) or not _HEX64.fullmatch(config_digest):
        raise InvalidFields(["config_digest"])
    if not isinstance(state, str) or state not in SAVEABLE_STATES:
        raise InvalidFields(["state"])
    if not isinstance(spans, (list, tuple)):
        raise InvalidFields(["spans"])

    if not diarization_enabled(db):
        raise ValueError("module_disabled")

    meeting_patient, meeting_join = _meeting_sql(db)
    audio_row = db.execute(
        "SELECT a.*, v.status AS visit_status, v.patient_id AS visit_patient_id, "
        f"{meeting_patient} AS meeting_patient_id "
        "FROM visit_audio a "
        "LEFT JOIN visits v ON v.visit_id=a.visit_id "
        f"{meeting_join}"
        "WHERE a.audio_id=?",
        (audio_id,),
    ).fetchone()
    if audio_row is None:
        raise ValueError("not_found")
    target_ok, _target_reason = _audio_target_status(
        audio_row, audio.refused_visits(db, [audio_row["visit_id"]]),
        audio.refused_meetings(db, [audio_row["meeting_id"] if "meeting_id" in audio_row.keys() else None]))
    if (
        not target_ok
        or audio_row["state"] not in ("sealed", "interrupted")
        or audio_row["deleted_at"] is not None
        or audio_row["purged_at"] is not None
        or audio_row["delete_after"] <= now
    ):
        raise Conflict("audio_not_allowed")
    rec_holder = consent.recording_consent(db, audio_row["patient_id"])
    if rec_holder is None or rec_holder["consent_id"] != audio_row["consent_id"]:
        raise Conflict("audio_not_allowed")
    diar_holder = diarization_consent(db, audio_row["patient_id"])
    if diar_holder is None:
        raise Conflict("audio_not_allowed")
    if diarization_consent_id is not None:
        if not positive(diarization_consent_id) or diar_holder["diarization_consent_id"] != diarization_consent_id:
            raise Conflict("audio_not_allowed")

    transcript = db.execute(
        "SELECT audio_id,version,state,segment_count FROM visit_transcripts WHERE audio_id=? AND version=?",
        (audio_id, transcript_version),
    ).fetchone()
    if transcript is None:
        raise ValueError("not_found")
    if transcript["state"] not in ("ready", "silent"):
        raise Conflict("audio_not_allowed")

    seg_rows = db.execute(
        "SELECT n,start_sample,end_sample,text FROM visit_transcript_segments WHERE audio_id=? ORDER BY n",
        (audio_id,),
    ).fetchall()
    if len(seg_rows) != transcript["segment_count"]:
        raise InvalidFields(["transcript"])
    seg_map = {row["n"]: row for row in seg_rows}

    if state in ("none", "failed"):
        if spans:
            raise InvalidFields(["spans"])
        validated = []
    else:
        if transcript["state"] != "ready" or not spans:
            raise InvalidFields(["spans"])
        validated = [
            _validate_span(span, audio_id=audio_id, audio_samples=audio_row["samples"], seg_map=seg_map)
            for span in spans
        ]

    prev_ver = db.execute(
        "SELECT coalesce(max(diarization_version), 0) FROM visit_transcript_diarizations "
        "WHERE audio_id=? AND transcript_version=?",
        (audio_id, transcript_version),
    ).fetchone()[0]
    diarization_version = prev_ver + 1

    diarization_id = db.execute(
        "INSERT INTO visit_transcript_diarizations("
        "audio_id,transcript_version,diarization_version,config_digest,state,segment_count,"
        "version,created_at,updated_at"
        ") VALUES(?,?,?,?,?,?,1,?,?)",
        (
            audio_id,
            transcript_version,
            diarization_version,
            config_digest,
            state,
            len(validated),
            now,
            now,
        ),
    ).lastrowid
    if validated:
        db.executemany(
            "INSERT INTO visit_transcript_speaker_spans("
            "diarization_id,audio_id,segment_n,char_start,char_end,start_sample,end_sample,"
            "speaker_label,kind,candidates_json,confidence"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(diarization_id, *item) for item in validated],
        )

    after = {
        "audio_id": audio_id,
        "visit_id": audio_row["visit_id"],
        "transcript_version": transcript_version,
        "diarization_version": diarization_version,
        "state": state,
        "segment_count": len(validated),
    }
    if actor is None:
        system_audit(db, registry or _core_registry(), SYSTEM, "audio.diarization.save", diarization_id, None, after)
    else:
        audit(db, actor, "audio.diarization.save", diarization_id, None, after)
    return dict(
        db.execute(
            f"SELECT {_DIARIZATION_COLUMNS} FROM visit_transcript_diarizations WHERE diarization_id=?",
            (diarization_id,),
        ).fetchone()
    )


def _visibility_result(audio_id, transcript_version, row, *, state, visible, reason, spans=()):
    return {
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "diarization_id": row["diarization_id"] if row is not None else None,
        "diarization_version": row["diarization_version"] if row is not None else None,
        "state": state,
        "visible": visible,
        "reason": reason,
        "spans": list(spans),
    }


def screen_state(db, audio_id, transcript_version, *, now=None):
    """その文字版の分離行の状態。分離していなければ "none"。表示の条件は ``visible_spans`` と同じ。"""
    now = time.time() if now is None else float(now)
    key = (audio_id, transcript_version)
    facts = _load_facts(db, [key]).get(key) if _diarization_tables(db) else None
    if facts is None:
        return "none"
    return _judge(facts, transcript_version, now)[0]


def listed_states(db, items, *, now=None):
    """録音の一覧と文字記録に出す話者分離の状態。``items`` は ``(audio_id, 文字版, 文字版の状態)``。

    文字版が ready でその版の分離行があれば、中身を出すときと同じ条件で判定する。それ以外は処理の記録の状態を返す。
    行が無いのに ready の記録は前の文字版のものなので "none" にする。問合せの回数は録音の件数に比例して増えない
    （同意は患者ごとに1回）。"""
    now = time.time() if now is None else float(now)
    items = list(items)
    if not items:
        return {}
    facts = {}
    if _diarization_tables(db):
        facts = _load_facts(db, [(audio_id, version) for audio_id, version, state in items if state == "ready"])
    jobs = {}
    if _has_table(db, "visit_transcript_jobs"):
        marks, params = in_values(sorted({item[0] for item in items}))
        jobs = {row["audio_id"]: row["diarization_state"] for row in db.execute(
            f"SELECT audio_id,diarization_state FROM visit_transcript_jobs WHERE audio_id IN ({marks})", params)}
    states = {}
    for audio_id, version, transcript_state in items:
        found = facts.get((audio_id, version)) if transcript_state == "ready" else None
        if transcript_state == "offsite_excluded":
            state = "offsite_excluded"
        elif found is not None:
            state = _judge(found, version, now)[0]
        else:
            state = jobs.get(audio_id)
            if state in (None, "ready", "not_run"):
                state = "none"
        states[audio_id] = state
    return states


def _diarization_tables(db):
    return _has_table(db, "visit_transcript_diarizations") and _has_table(db, "visit_transcript_speaker_spans")


def _load_facts(db, keys):
    """``(audio_id, 文字版)`` のうち分離行があるものについて、判定に使う値をまとめて読む。"""
    wanted = set(keys)
    if not wanted:
        return {}
    marks, params = in_values(sorted({audio_id for audio_id, _version in wanted}))
    rows = {}
    for row in db.execute(
        f"SELECT {_DIARIZATION_COLUMNS} FROM visit_transcript_diarizations "
        f"WHERE audio_id IN ({marks}) ORDER BY diarization_version",
        params,
    ):
        if (row["audio_id"], row["transcript_version"]) in wanted:
            rows[(row["audio_id"], row["transcript_version"])] = row
    if not rows:
        return {}
    marks, params = in_values(sorted({audio_id for audio_id, _version in rows}))
    meeting_patient, meeting_join = _meeting_sql(db)
    audio_rows = {row["audio_id"]: row for row in db.execute(
        "SELECT a.*, v.status AS visit_status, v.patient_id AS visit_patient_id, "
        f"{meeting_patient} AS meeting_patient_id "
        "FROM visit_audio a "
        "LEFT JOIN visits v ON v.visit_id=a.visit_id "
        f"{meeting_join}"
        f"WHERE a.audio_id IN ({marks})",
        params,
    )}
    transcripts = {row["audio_id"]: row for row in db.execute(
        f"SELECT audio_id,version,state,segment_count FROM visit_transcripts WHERE audio_id IN ({marks})", params)}
    refused_visits = audio.refused_visits(db, [row["visit_id"] for row in audio_rows.values()])
    refused_meetings = audio.refused_meetings(
        db, [row["meeting_id"] for row in audio_rows.values() if "meeting_id" in row.keys()])
    restored = audio.restored(db)
    switched_on = _switched_on(db)
    consents = {}  # 患者ごとに1回だけ読む
    facts = {}
    for key, row in rows.items():
        audio_row = audio_rows.get(key[0])
        holder, agreed, target = None, False, (False, "corrupted")
        if audio_row is not None:
            patient_id = audio_row["patient_id"]
            if patient_id not in consents:
                consents[patient_id] = (consent.recording_consent(db, patient_id),
                                        diarization_consent(db, patient_id) is not None)
            holder, agreed = consents[patient_id]
            target = _audio_target_status(audio_row, refused_visits, refused_meetings)
        facts[key] = {
            "row": row, "audio_row": audio_row, "transcript": transcripts.get(key[0]), "target": target,
            "recording_holder": holder, "diarization_agreed": agreed,
            "restored": restored, "switched_on": switched_on,
        }
    return facts


def _judge(facts, transcript_version, now):
    """分離行を表示してよいかの判定（ここだけに置く）。``(状態, 理由)`` を返し、表示できるときは ``("ready", None)``。"""
    row, audio_row, transcript = facts["row"], facts["audio_row"], facts["transcript"]
    stored_state = row["state"]
    if stored_state == "offsite_excluded":
        return "offsite_excluded", "offsite_excluded"
    if stored_state == "expired" or row["deleted_reason"] == "expired":
        return "hidden", "expired"
    if stored_state == "withdrawn" or row["deleted_at"] is not None:
        return "hidden", "withdrawn"
    if facts["restored"]:
        return "hidden", "restored_hold"
    if not facts["switched_on"]:
        return "hidden", "disabled"
    target_ok, target_reason = facts["target"]
    if audio_row is None or (not target_ok and target_reason == "corrupted"):
        return "hidden", "corrupted"
    # 失敗・話者なしの行は発言を出さないので、文字版の状態は問わない（無音の録音にも残る）。
    speakerless = stored_state in ("failed", "none")
    if not speakerless:
        if transcript is None or transcript["version"] != transcript_version:
            return "hidden", "corrupted"
        if transcript["state"] == "offsite_excluded":
            return "offsite_excluded", "offsite_excluded"
        if transcript["state"] != "ready":
            return "hidden", "corrupted"
    if audio_row["delete_after"] <= now or audio_row["deleted_reason"] == "expired":
        return "hidden", "expired"
    if audio_row["state"] == "deleted" or audio_row["deleted_at"] is not None or audio_row["purged_at"] is not None:
        return "hidden", "withdrawn"
    if not target_ok:
        return "hidden", target_reason or "corrupted"
    holder = facts["recording_holder"]
    if holder is None or holder["consent_id"] != audio_row["consent_id"]:
        return "hidden", "withdrawn"
    if not facts["diarization_agreed"]:
        return "hidden", "withdrawn"
    if speakerless:
        return stored_state, stored_state
    return "ready", None


def visible_spans(db, audio_id, transcript_version, *, segment_ns=None, now=None):
    """Return speaker spans with explicit state so callers distinguish unprocessed, failed, offsite-excluded,
    and hidden-by-policy results. Hides immediately on expiry, revocation, visit cancellation, restore hold,
    feature stop, or corrupted references."""
    now = time.time() if now is None else float(now)
    if not _diarization_tables(db):
        return _visibility_result(
            audio_id, transcript_version, None, state="unprocessed", visible=False, reason="not_migrated",
        )
    key = (audio_id, transcript_version)
    facts = _load_facts(db, [key]).get(key)
    if facts is None:
        return _visibility_result(
            audio_id, transcript_version, None, state="unprocessed", visible=False, reason="unprocessed",
        )
    row, audio_row, transcript = facts["row"], facts["audio_row"], facts["transcript"]
    state, reason = _judge(facts, transcript_version, now)
    if state != "ready":
        return _visibility_result(
            audio_id, transcript_version, row, state=state, visible=False, reason=reason,
        )

    seg_rows = db.execute(
        "SELECT n,start_sample,end_sample,text FROM visit_transcript_segments WHERE audio_id=?",
        (audio_id,),
    ).fetchall()
    if len(seg_rows) != transcript["segment_count"]:
        return _visibility_result(
            audio_id, transcript_version, row, state="hidden", visible=False, reason="corrupted",
        )
    seg_map = {seg["n"]: seg for seg in seg_rows}

    span_rows = db.execute(
        "SELECT span_id,diarization_id,audio_id,segment_n,char_start,char_end,start_sample,end_sample,"
        "speaker_label,kind,candidates_json,confidence "
        "FROM visit_transcript_speaker_spans WHERE diarization_id=? "
        "ORDER BY segment_n, char_start, span_id",
        (row["diarization_id"],),
    ).fetchall()
    if len(span_rows) != row["segment_count"]:
        return _visibility_result(
            audio_id, transcript_version, row, state="hidden", visible=False, reason="corrupted",
        )

    filter_ns = None if segment_ns is None else set(segment_ns)
    out = []
    for span in span_rows:
        if span["audio_id"] != audio_id or span["segment_n"] not in seg_map:
            return _visibility_result(
                audio_id, transcript_version, row, state="hidden", visible=False, reason="corrupted",
            )
        seg = seg_map[span["segment_n"]]
        if (
            not _valid_speaker_label(span["speaker_label"])
            or span["char_end"] > len(seg["text"])
            or span["start_sample"] < seg["start_sample"]
            or span["end_sample"] > seg["end_sample"]
            or span["end_sample"] > audio_row["samples"]
        ):
            return _visibility_result(
                audio_id, transcript_version, row, state="hidden", visible=False, reason="corrupted",
            )
        try:
            candidates = strict_json(span["candidates_json"])
        except (ValueError, TypeError, RecursionError):
            return _visibility_result(
                audio_id, transcript_version, row, state="hidden", visible=False, reason="corrupted",
            )
        if not isinstance(candidates, list) or any(
            (isinstance(c, str) and not _valid_speaker_label(c))
            or (isinstance(c, dict) and not _valid_speaker_label(c.get("speaker_label")))
            or not isinstance(c, (str, dict))
            for c in candidates
        ):
            return _visibility_result(
                audio_id, transcript_version, row, state="hidden", visible=False, reason="corrupted",
            )
        if filter_ns is not None and span["segment_n"] not in filter_ns:
            continue
        out.append({
            "span_id": span["span_id"],
            "audio_id": span["audio_id"],
            "segment_n": span["segment_n"],
            "char_start": span["char_start"],
            "char_end": span["char_end"],
            "start_sample": span["start_sample"],
            "end_sample": span["end_sample"],
            "speaker_label": span["speaker_label"],
            "kind": span["kind"],
            "candidates": candidates,
            "confidence": span["confidence"],
        })
    return _visibility_result(
        audio_id, transcript_version, row, state="ready", visible=True, reason=None, spans=out,
    )


def discard_diarization_tx(
    db,
    *,
    reason,
    patient_id=None,
    visit_id=None,
    audio_id=None,
    actor=None,
    allow_inactive_actor=False,
    registry=None,
    now=None,
):
    """Logically delete matching diarization rows inside the caller's transaction (audit ``audio.diarization.delete``).

    Physical deletion of ``visit_transcript_speaker_spans`` is performed separately by ``purge_diarization_spans_tx``."""
    if not db.in_transaction:
        raise RuntimeError("diarization deletion outside transaction")
    if not _has_table(db, "visit_transcript_diarizations"):
        return []
    if not isinstance(reason, str) or reason not in DELETE_REASONS:
        raise InvalidFields(["reason"])
    if actor is not None:
        if allow_inactive_actor:
            if not positive(actor) or db.execute("SELECT 1 FROM staff WHERE staff_id=?", (actor,)).fetchone() is None:
                raise ValueError("not_found")
        else:
            require_actor(db, actor)
    now = time.time() if now is None else float(now)

    if reason == "expired":
        target_state = "expired"
    elif reason == "offsite_excluded":
        target_state = "offsite_excluded"
    else:
        target_state = "withdrawn"

    if audio_id is not None:
        where, args = "d.audio_id=?", (audio_id,)
    elif visit_id is not None:
        where, args = "a.visit_id=?", (visit_id,)
    elif patient_id is not None:
        where, args = "a.patient_id=?", (patient_id,)
    elif reason == "expired":
        where, args = "(a.delete_after<=? OR (a.state='deleted' AND a.deleted_reason='expired'))", (now,)
    else:
        raise InvalidFields(["target"])

    rows = db.execute(
        "SELECT d.diarization_id,d.audio_id,a.visit_id "
        "FROM visit_transcript_diarizations d JOIN visit_audio a ON a.audio_id=d.audio_id "
        f"WHERE d.deleted_at IS NULL AND {where} ORDER BY d.diarization_id",
        args,
    ).fetchall()
    reg = registry or _core_registry() if actor is None else None
    for row in rows:
        db.execute(
            "UPDATE visit_transcript_diarizations "
            "SET state=?,deleted_at=?,deleted_reason=?,version=version+1,updated_at=? "
            "WHERE diarization_id=? AND deleted_at IS NULL",
            (target_state, now, reason, now, row["diarization_id"]),
        )
        after = {"audio_id": row["audio_id"], "visit_id": row["visit_id"], "reason": reason}
        if actor is None:
            system_audit(db, reg, SYSTEM, "audio.diarization.delete", row["diarization_id"], None, after)
        else:
            audit(db, actor, "audio.diarization.delete", row["diarization_id"], None, after)
    return [row["diarization_id"] for row in rows]


def _delete_spans(db, diarization_id):
    return db.execute(
        "DELETE FROM visit_transcript_speaker_spans WHERE diarization_id=?",
        (diarization_id,),
    ).rowcount


_PENDING_PURGE = (
    "FROM visit_transcript_diarizations d JOIN visit_audio a ON a.audio_id=d.audio_id "
    "WHERE d.deleted_at IS NOT NULL AND d.purged_at IS NULL"
)


def pending_diarizations(db, patient_id):
    """Count the patient's logically deleted rows still awaiting physical removal."""
    if not _has_table(db, "visit_transcript_diarizations"):
        return 0
    return db.execute(
        f"SELECT count(*) {_PENDING_PURGE} AND a.patient_id=?", (patient_id,),
    ).fetchone()[0]


def purge_diarization_spans_tx(db, *, registry=None, now=None, patient_id=None):
    """Physically delete speaker spans of logically deleted diarizations and stamp ``purged_at``.

    Each completed purge is audited once as ``audio.diarization.purged``. A failure leaves the row
    logically deleted (never revived) so the next pass retries it."""
    if not db.in_transaction:
        raise RuntimeError("diarization purge outside transaction")
    counts = {"purged": 0, "deleted_spans": 0, "failed": 0}
    if (
        not _has_table(db, "visit_transcript_diarizations")
        or not _has_table(db, "visit_transcript_speaker_spans")
    ):
        return counts
    now = time.time() if now is None else float(now)
    reg = registry or _core_registry()
    scope, args = (" AND a.patient_id=?", (patient_id,)) if patient_id is not None else ("", ())
    pending = db.execute(
        "SELECT d.diarization_id,d.audio_id,d.deleted_at,d.deleted_reason,a.visit_id "
        f"{_PENDING_PURGE}{scope} ORDER BY d.diarization_id", args,
    ).fetchall()
    for row in pending:
        sp = f"diar_purge_{row['diarization_id']}"
        db.execute(f"SAVEPOINT {sp}")
        try:
            removed = _delete_spans(db, row["diarization_id"])
            db.execute(
                "UPDATE visit_transcript_diarizations "
                "SET segment_count=0,purged_at=?,version=version+1,updated_at=? "
                "WHERE diarization_id=? AND purged_at IS NULL",
                (now, now, row["diarization_id"]),
            )
            system_audit(
                db, reg, SYSTEM, "audio.diarization.purged", row["diarization_id"], None,
                {
                    "audio_id": row["audio_id"],
                    "visit_id": row["visit_id"],
                    "reason": row["deleted_reason"],
                    "deleted_at": row["deleted_at"],
                    "removed_spans": removed,
                },
            )
            db.execute(f"RELEASE SAVEPOINT {sp}")
        except (sqlite3.Error, OSError):
            db.execute(f"ROLLBACK TO SAVEPOINT {sp}")
            db.execute(f"RELEASE SAVEPOINT {sp}")
            counts["failed"] += 1
            continue
        counts["purged"] += 1
        counts["deleted_spans"] += removed
    return counts


def reevaluate_after_restore_tx(db, *, registry=None, now=None, restored_state=None):
    """Re-evaluate diarization retention and consents after a ledger restore.

    Disables the diarization setting when under a restore hold, expires overdue rows, and withdraws rows
    whose audio, visit, or consent is no longer valid so stale data never reappears on confirmation."""
    if not db.in_transaction:
        raise RuntimeError("diarization restore evaluation outside transaction")
    if not _has_table(db, "visit_transcript_diarizations"):
        return {"expired": 0, "withdrawn": 0, "disabled": False, "restored": False}
    now = time.time() if now is None else float(now)
    reg = registry or _core_registry()
    is_restored = audio.restored(db) if restored_state is None else bool(restored_state)
    disabled = False
    if is_restored:
        disabled = disable_tx(
            db, reg,
            reason="台帳が前の状態に戻ったため。話者分離の同意の記録を確かめてから有効にしてください",
        )
    expired_ids = discard_diarization_tx(db, reason="expired", registry=reg, now=now)
    withdrawn_ids = []
    meeting_patient, meeting_join = _meeting_sql(db)
    meeting_id = "a.meeting_id" if meeting_join else "NULL"
    active = db.execute(
        f"SELECT d.diarization_id,d.audio_id,a.visit_id,{meeting_id} AS meeting_id,a.patient_id,a.consent_id,"
        "a.state AS audio_state,a.deleted_at AS audio_deleted_at,a.deleted_reason AS audio_deleted_reason,"
        f"v.status AS visit_status,v.patient_id AS visit_patient_id,{meeting_patient} AS meeting_patient_id "
        "FROM visit_transcript_diarizations d "
        "JOIN visit_audio a ON a.audio_id=d.audio_id "
        "LEFT JOIN visits v ON v.visit_id=a.visit_id "
        f"{meeting_join}"
        "WHERE d.deleted_at IS NULL ORDER BY d.diarization_id"
    ).fetchall()
    refused_visits = audio.refused_visits(db, [row["visit_id"] for row in active])
    refused_meetings = audio.refused_meetings(db, [row["meeting_id"] for row in active])
    for row in active:
        reason = None
        target_ok, target_reason = _audio_target_status(row, refused_visits, refused_meetings)
        if row["audio_state"] == "deleted" or row["audio_deleted_at"] is not None:
            reason = row["audio_deleted_reason"] if row["audio_deleted_reason"] in DELETE_REASONS else "revoked"
        elif not target_ok:
            reason = target_reason if target_reason in DELETE_REASONS else "revoked"
        else:
            rec_holder = consent.recording_consent(db, row["patient_id"])
            if rec_holder is None or rec_holder["consent_id"] != row["consent_id"]:
                reason = "revoked"
            elif diarization_consent(db, row["patient_id"]) is None:
                reason = "diarization_revoked"
        if reason is not None:
            withdrawn_ids.extend(
                discard_diarization_tx(db, reason=reason, audio_id=row["audio_id"], registry=reg, now=now)
            )
    return {
        "expired": len(expired_ids),
        "withdrawn": len(withdrawn_ids),
        "disabled": disabled,
        "restored": is_restored,
    }
