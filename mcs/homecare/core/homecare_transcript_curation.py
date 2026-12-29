"""訪問録音文字の話者役割・発言話者例外と原文保持の訂正・確認状態管理（#1693・#1695）。

認識原文（``visit_transcript_segments``）は1文字も変更せず、匿名話者（``S1``..``S999``）の役割、
発言単位・文字範囲ごとの手動話者例外、原文指紋を固定した人の訂正・元戻し・聞取不能・要確認を
すべて追記専用テーブルで履歴管理する。匿名話者対応と任意表示名は原音より長く保持せず、
患者台帳・職員名簿・MCS参加者への自動登録や辞書自動登録は一切行わない。
監査ログには会話本文・訂正本文・自由表示名を複製せず、ID・版・範囲・操作種別のみを記録する。
"""
from __future__ import annotations

import hashlib
import json
import re
import time

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_links as links
from homecare_records import InvalidFields, require_actor
from homecare_store import Conflict, audit, system_audit
from mcs_util import positive
from snapshot_access import table_exists

SYSTEM = "core.audio_retention"

SPEAKER_ROLES = (
    "patient",
    "family",
    "pharmacist",
    "physician",
    "nurse",
    "caregiver",
    "other",
    "unknown",
)
ALL_ROLE_EVENTS = (*SPEAKER_ROLES, "cleared")
PERSON_GROUPS = ("patient", "family", "staff", "other", "unknown")
CERTAINTIES = ("direct", "reported", "unknown")
CORRECTION_ACTIONS = ("correct", "revert", "inaudible", "needs_check")
PURGE_REASONS = ("expired", "revoked", "diarization_revoked", "refused", "visit_cancelled", "offsite_excluded")

_PROFESSION_OR_OTHER_ROLES = frozenset({"pharmacist", "physician", "nurse", "caregiver", "other"})
_ANON_SPEAKER_LABEL = re.compile(r"S[1-9][0-9]{0,2}")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")

DISPLAY_NAME_MAX_LENGTH = 40
CORRECTED_TEXT_MAX_LENGTH = 500
OPERATION_ID_MIN_LENGTH = 8
OPERATION_ID_MAX_LENGTH = 80


def _core_registry():
    import homecare_modules
    return homecare_modules.Registry([])


def _has_table(db, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _is_int(value) -> bool:
    return type(value) is int


def _has_control(text: str, *, allow_newline: bool = False) -> bool:
    for ch in text:
        code = ord(ch)
        if code == 127:
            return True
        if code < 32:
            if allow_newline and ch in ("\n", "\t"):
                continue
            return True
    return False


def _validate_operation_id(operation_id) -> str:
    if (
        not isinstance(operation_id, str)
        or not (OPERATION_ID_MIN_LENGTH <= len(operation_id) <= OPERATION_ID_MAX_LENGTH)
        or operation_id != operation_id.strip()
        or _has_control(operation_id)
    ):
        raise InvalidFields(["operation_id"])
    return operation_id


def _validate_anon_speaker_label(value, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise InvalidFields(["speaker_label"])
    if allow_empty and value == "":
        return ""
    if not _ANON_SPEAKER_LABEL.fullmatch(value):
        raise InvalidFields(["speaker_label"])
    return value


def _validate_display_name(value, *, role: str) -> str:
    if not isinstance(value, str):
        raise InvalidFields(["display_name"])
    cleaned = value.strip()
    if len(cleaned) > DISPLAY_NAME_MAX_LENGTH or _has_control(cleaned):
        raise InvalidFields(["display_name"])
    if role == "cleared" and cleaned:
        raise InvalidFields(["display_name"])
    return cleaned


def _validate_corrected_text(value, *, action: str) -> str:
    if not isinstance(value, str):
        raise InvalidFields(["corrected_text"])
    if len(value) > CORRECTED_TEXT_MAX_LENGTH or _has_control(value, allow_newline=True):
        raise InvalidFields(["corrected_text"])
    if action != "correct" and value != "":
        raise InvalidFields(["corrected_text"])
    return value


def canonical_person_group(role: str, *, is_own_staff: bool = False) -> str:
    """8役割を既存の5区分（patient/family/staff/other/unknown）へ変換する。

    職種名（pharmacist/physician/nurse/caregiver）だけで自事業所の職員とみなさず、
    ``is_own_staff=False`` の既定では ``other`` として区別する。
    """
    if not isinstance(role, str) or role not in ALL_ROLE_EVENTS:
        raise InvalidFields(["role"])
    if role == "patient":
        return "patient"
    if role == "family":
        return "family"
    if role in _PROFESSION_OR_OTHER_ROLES:
        return "staff" if bool(is_own_staff) else "other"
    return "unknown"


def person_group_detail(role: str, *, is_own_staff: bool = False) -> dict:
    """役割と5区分、自事業所職員フラグを構造化して返す。"""
    group = canonical_person_group(role, is_own_staff=is_own_staff)
    own = bool(is_own_staff) and role in _PROFESSION_OR_OTHER_ROLES
    return {
        "role": role,
        "person_group": group,
        "is_own_staff": own,
    }


def original_span_digest(raw_text: str, char_start: int, char_end: int) -> str:
    """認識原文の対象区間と発言全文を固定する SHA-256 指紋を返す（Python文字インデックス基準）。"""
    if not isinstance(raw_text, str):
        raise InvalidFields(["text"])
    if not _is_int(char_start) or not _is_int(char_end) or not (0 <= char_start < char_end <= len(raw_text)):
        raise InvalidFields(["char_range"])
    payload = json.dumps(
        ["transcript_original_v1", char_start, char_end, raw_text[char_start:char_end], raw_text],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def transcript_source_digest(
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    correction_version: int,
    body: str,
) -> str:
    """文字発言の特定確認版における本文全体を固定する SHA-256 指紋を返す。"""
    if (
        not positive(audio_id)
        or not positive(transcript_version)
        or not _is_int(segment_n)
        or segment_n < 0
        or not _is_int(correction_version)
        or correction_version < 0
        or not isinstance(body, str)
    ):
        raise InvalidFields(["source_digest"])
    payload = json.dumps(
        ["transcript", audio_id, transcript_version, f"seg:{segment_n}:c:{correction_version}", body],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def session_valid(db, actor_context, now: float) -> bool:
    """会話の閲覧に必要な職員の認証状態を確認する。患者の閲覧範囲は呼出元で照合する。"""
    if not isinstance(actor_context, dict):
        return False
    if audio.caller_blocker(db, actor_context) is not None:
        return False
    tag = actor_context.get("session_tag")
    if tag is not None and (not isinstance(tag, str) or not _HEX32.fullmatch(tag)):
        return False
    session_id = actor_context.get("session_id")
    if session_id is not None:
        if not positive(session_id) or not _has_table(db, "staff_sessions"):
            return False
        row = db.execute(
            "SELECT 1 FROM staff_sessions WHERE rowid=? AND staff_id=? "
            "AND revoked_at IS NULL AND expires_at>? AND (idle_deadline IS NULL OR idle_deadline>?)",
            (session_id, actor_context.get("staff_id"), now, now),
        ).fetchone()
        if row is None:
            return False
    return True


def _require_signed_in(db, actor_context, *, actor: int | None = None, now: float) -> None:
    if not isinstance(actor_context, dict):
        raise ValueError("auth_required")
    reason = audio.caller_blocker(db, actor_context)
    if reason is not None:
        raise ValueError(reason)
    if not session_valid(db, actor_context, now):
        raise ValueError("auth_required")
    if actor is not None and actor_context.get("staff_id") != actor:
        raise ValueError("auth_required")


def _load_audio_transcript(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    allowed: set[int] | None,
    require_ready: bool = False,
):
    """患者範囲・訪問・録音・文字版の整合を検証して行を返す。範囲外は not_found と区別しない。"""
    if not positive(patient_id):
        raise InvalidFields(["patient_id"])
    if not positive(visit_id):
        raise InvalidFields(["visit_id"])
    if not positive(audio_id):
        raise InvalidFields(["audio_id"])
    if not positive(transcript_version):
        raise InvalidFields(["transcript_version"])
    links.require_patient_scope(db, patient_id, allowed)
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, allowed)

    visit_row = db.execute(
        "SELECT visit_id,patient_id,status FROM visits WHERE visit_id=?",
        (visit_id,),
    ).fetchone()
    if visit_row is None or visit_row["patient_id"] != patient_id:
        raise ValueError("not_found")
    audio_row = db.execute(
        "SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=? AND patient_id=?",
        (audio_id, visit_id, patient_id),
    ).fetchone()
    if audio_row is None:
        raise ValueError("not_found")
    transcript_row = db.execute(
        "SELECT audio_id,version,state,segment_count FROM visit_transcripts WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    if transcript_row is None:
        raise ValueError("not_found")
    if transcript_row["state"] == "offsite_excluded":
        raise Conflict("audio_not_allowed")
    if transcript_row["version"] != transcript_version:
        raise ValueError("not_found")
    if require_ready and transcript_row["state"] != "ready":
        raise Conflict("audio_not_allowed")
    return visit_row, audio_row, transcript_row


def _load_segment(db, *, audio_id: int, transcript_row, segment_n: int):
    if not _is_int(segment_n) or segment_n < 0:
        raise InvalidFields(["segment_n"])
    count = db.execute(
        "SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?",
        (audio_id,),
    ).fetchone()[0]
    if count != transcript_row["segment_count"]:
        raise ValueError("invalid_fields")
    seg = db.execute(
        "SELECT n,start_sample,end_sample,text FROM visit_transcript_segments WHERE audio_id=? AND n=?",
        (audio_id, segment_n),
    ).fetchone()
    if seg is None:
        raise ValueError("not_found")
    return seg


def _audio_retention_alive(db, visit_row, audio_row, *, now: float) -> bool:
    """原音が保持期限内かつ同意・非キャンセル・非復元保留の状態にあるか。"""
    if (
        audio_row["state"] == "deleted"
        or audio_row["deleted_at"] is not None
        or audio_row["purged_at"] is not None
        or audio_row["delete_after"] <= now
    ):
        return False
    if visit_row["status"] == "cancelled" or audio.refused(db, audio_row["visit_id"]):
        return False
    if audio.restored(db):
        return False
    rec_holder = consent.recording_consent(db, audio_row["patient_id"])
    return rec_holder is not None and rec_holder["consent_id"] == audio_row["consent_id"]


def _display_names_alive(db, visit_row, audio_row, *, now: float) -> bool:
    """任意表示名を保存・表示してよい状態か。話者分離の同意を取り消した患者では、発言ごとの表示名も使わない。"""
    if not _audio_retention_alive(db, visit_row, audio_row, now=now):
        return False
    patient_id = audio_row["patient_id"]
    return diarization.diarization_consent(db, patient_id) is not None or db.execute(
        "SELECT 1 FROM audio_diarization_consents WHERE patient_id=? AND decision='agreed' LIMIT 1", (patient_id,)
    ).fetchone() is None


def _diarization_retention_alive(db, visit_row, audio_row, transcript_version: int, *, now: float) -> bool:
    """匿名話者対応を保持・表示してよい状態か（原音有効かつ話者分離同意が有効で未撤回）。"""
    if not _audio_retention_alive(db, visit_row, audio_row, now=now):
        return False
    if diarization.diarization_consent(db, audio_row["patient_id"]) is None:
        return False
    if _has_table(db, "visit_transcript_diarizations"):
        drow = db.execute(
            "SELECT state,deleted_at FROM visit_transcript_diarizations "
            "WHERE audio_id=? AND transcript_version=? ORDER BY diarization_version DESC LIMIT 1",
            (audio_row["audio_id"], transcript_version),
        ).fetchone()
        if drow is not None and (
            drow["deleted_at"] is not None or drow["state"] in ("withdrawn", "expired", "offsite_excluded")
        ):
            return False
    return True


def _current_diarization(db, audio_id: int, transcript_version: int):
    """いまの話者分離（最後の版）の行。無ければ None。匿名番号は版ごとに付け直すので、割当ての照合に使う。"""
    if not _has_table(db, "visit_transcript_diarizations"):
        return None
    return db.execute(
        "SELECT diarization_id,diarization_version,created_at FROM visit_transcript_diarizations "
        "WHERE audio_id=? AND transcript_version=? ORDER BY diarization_version DESC LIMIT 1",
        (audio_id, transcript_version),
    ).fetchone()


def _roles_need_reassign(db, current, role_rows) -> bool:
    """今の話者分離と照合できない役割が残り、付け直しがまだか。``role_rows`` は話者ごとに版の昇順。"""
    latest = {row["speaker_label"]: row for row in role_rows}
    stale = {
        label for label, row in latest.items()
        if row["role"] != "cleared" and row["diarization_version"] != current["diarization_version"]
    }
    if not stale:
        return False
    if all(row["diarization_version"] != current["diarization_version"] for row in role_rows):
        return True
    # やり直しで居なくなった番号は付け直せない。今も居る番号だけを待つ。
    return any(
        row["speaker_label"] in stale
        for row in db.execute(
            "SELECT DISTINCT speaker_label FROM visit_transcript_speaker_spans WHERE diarization_id=?",
            (current["diarization_id"],),
        )
    )


# ---- VA34: 話者役割・発言例外・保持期限 ----

def _public_role_event(row) -> dict:
    return {
        "role_event_id": row["role_event_id"],
        "audio_id": row["audio_id"],
        "visit_id": row["visit_id"],
        "patient_id": row["patient_id"],
        "transcript_version": row["transcript_version"],
        "diarization_version": row["diarization_version"],
        "speaker_label": row["speaker_label"],
        "role": row["role"],
        "person_group": canonical_person_group(row["role"], is_own_staff=False),
        "is_own_staff": False,
        "display_name": row["display_name"],
        "operation_id": row["operation_id"],
        "version": row["version"],
        "actor": row["actor"],
        "created_at": row["created_at"],
    }


def _public_segment_override(row, *, current_diar, allow_display_name: bool = True) -> dict:
    # 役割は文字の範囲に残す。番号は表示できる現行の話者分離より後に付けたものに限る。
    allow_speaker_label = current_diar is not None and row["created_at"] >= current_diar["created_at"]
    return {
        "override_id": row["override_id"],
        "audio_id": row["audio_id"],
        "visit_id": row["visit_id"],
        "patient_id": row["patient_id"],
        "transcript_version": row["transcript_version"],
        "segment_n": row["segment_n"],
        "char_start": row["char_start"],
        "char_end": row["char_end"],
        "speaker_label": row["speaker_label"] if allow_speaker_label else "",
        "role": row["role"],
        "person_group": canonical_person_group(row["role"], is_own_staff=False),
        "is_own_staff": False,
        "display_name": row["display_name"] if allow_display_name else "",
        "subject_role": row["subject_role"],
        "certainty": row["certainty"],
        "operation_id": row["operation_id"],
        "version": row["version"],
        "actor": row["actor"],
        "created_at": row["created_at"],
    }


def set_speaker_role_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    speaker_label: str,
    role: str,
    display_name: str = "",
    diarization_version: int | None = None,
    expected_version: int,
    operation_id: str,
    actor: int,
    actor_context: dict | None,
    allowed: set[int] | None = None,
    now: float | None = None,
) -> dict:
    """録音内の匿名話者（S1..S999）に対する役割・任意表示名を追記する。

    同一 ``operation_id`` の再送は冪等に既存結果を返し、版競合は ``Conflict("version_conflict")`` を送出する。
    ``diarization_version`` は職員が見ていた話者分離の版で、今の版と違えば別の声への割当てになるため競合とする。
    録音内のみで閉じ、患者台帳・職員名簿・MCS参加者への自動登録や別録音照合は一切行わない。
    """
    if not db.in_transaction:
        raise RuntimeError("speaker role write outside transaction")
    now = time.time() if now is None else float(now)
    require_actor(db, actor)
    _require_signed_in(db, actor_context, actor=actor, now=now)

    speaker_label = _validate_anon_speaker_label(speaker_label, allow_empty=False)
    if not isinstance(role, str) or role not in ALL_ROLE_EVENTS:
        raise InvalidFields(["role"])
    display_name = _validate_display_name(display_name, role=role)
    operation_id = _validate_operation_id(operation_id)
    if not _is_int(expected_version) or expected_version < 0:
        raise InvalidFields(["expected_version"])
    if diarization_version is not None and (not _is_int(diarization_version) or diarization_version < 0):
        raise InvalidFields(["diarization_version"])

    visit_row, audio_row, _transcript = _load_audio_transcript(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        audio_id=audio_id,
        transcript_version=transcript_version,
        allowed=allowed,
    )

    current_diar = _current_diarization(db, audio_id, transcript_version)
    resolved_diar_ver = current_diar["diarization_version"] if current_diar is not None else 0
    if diarization_version is not None and (not resolved_diar_ver or diarization_version != resolved_diar_ver):
        raise Conflict("version_conflict")

    existing = db.execute(
        "SELECT * FROM visit_transcript_speaker_roles WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if existing is not None:
        if (
            existing["actor"] == actor
            and existing["patient_id"] == patient_id
            and existing["visit_id"] == visit_id
            and existing["audio_id"] == audio_id
            and existing["transcript_version"] == transcript_version
            and existing["speaker_label"] == speaker_label
            and existing["role"] == role
            and existing["display_name"] == display_name
            and existing["version"] - 1 == expected_version
            and (diarization_version is None or existing["diarization_version"] == diarization_version)
        ):
            if existing["role"] != "cleared" and not _diarization_retention_alive(
                db, visit_row, audio_row, transcript_version, now=now
            ):
                raise Conflict("audio_not_allowed")
            return _public_role_event(existing)
        raise Conflict("version_conflict")

    if role != "cleared" and not _diarization_retention_alive(
        db, visit_row, audio_row, transcript_version, now=now
    ):
        raise Conflict("audio_not_allowed")

    current_version = db.execute(
        "SELECT coalesce(max(version), 0) FROM visit_transcript_speaker_roles "
        "WHERE audio_id=? AND transcript_version=? AND speaker_label=?",
        (audio_id, transcript_version, speaker_label),
    ).fetchone()[0]
    if expected_version != current_version:
        raise Conflict("version_conflict")

    next_version = current_version + 1
    role_event_id = db.execute(
        "INSERT INTO visit_transcript_speaker_roles("
        "audio_id,visit_id,patient_id,transcript_version,diarization_version,"
        "speaker_label,role,display_name,operation_id,version,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            audio_id,
            visit_id,
            patient_id,
            transcript_version,
            resolved_diar_ver,
            speaker_label,
            role,
            display_name,
            operation_id,
            next_version,
            actor,
            now,
        ),
    ).lastrowid

    # 監査には自由表示名を複製しない。
    audit(
        db,
        actor,
        "audio.transcript.speaker_role",
        role_event_id,
        None,
        {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "diarization_version": resolved_diar_ver,
            "speaker_label": speaker_label,
            "role": role,
            "has_display_name": bool(display_name),
            "version": next_version,
            "operation_id": operation_id,
        },
    )
    row = db.execute(
        "SELECT * FROM visit_transcript_speaker_roles WHERE role_event_id=?",
        (role_event_id,),
    ).fetchone()
    return _public_role_event(row)


def set_segment_speaker_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    char_start: int | None = None,
    char_end: int | None = None,
    speaker_label: str = "",
    role: str,
    display_name: str = "",
    subject_role: str = "unknown",
    certainty: str = "direct",
    expected_version: int,
    operation_id: str,
    actor: int,
    actor_context: dict | None,
    allowed: set[int] | None = None,
    now: float | None = None,
) -> dict:
    """発言単位または発言内文字範囲ごとの手動話者・役割・伝聞例外を追記する。

    録音全体の役割割当より優先され、話者分離なし・重複・複数話者・``cleared`` による取消に対応する。
    """
    if not db.in_transaction:
        raise RuntimeError("segment speaker write outside transaction")
    now = time.time() if now is None else float(now)
    require_actor(db, actor)
    _require_signed_in(db, actor_context, actor=actor, now=now)

    if not isinstance(role, str) or role not in ALL_ROLE_EVENTS:
        raise InvalidFields(["role"])
    speaker_label = _validate_anon_speaker_label(speaker_label, allow_empty=True)
    if role == "cleared" and speaker_label:
        raise InvalidFields(["speaker_label"])
    display_name = _validate_display_name(display_name, role=role)
    if not isinstance(subject_role, str) or subject_role not in PERSON_GROUPS:
        raise InvalidFields(["subject_role"])
    if not isinstance(certainty, str) or certainty not in CERTAINTIES:
        raise InvalidFields(["certainty"])
    operation_id = _validate_operation_id(operation_id)
    if not _is_int(expected_version) or expected_version < 0:
        raise InvalidFields(["expected_version"])

    visit_row, audio_row, transcript_row = _load_audio_transcript(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        audio_id=audio_id,
        transcript_version=transcript_version,
        allowed=allowed,
        require_ready=True,
    )
    seg = _load_segment(db, audio_id=audio_id, transcript_row=transcript_row, segment_n=segment_n)
    raw_len = len(seg["text"])
    if char_start is None and char_end is None:
        char_start, char_end = 0, raw_len
    elif not _is_int(char_start) or not _is_int(char_end) or not (0 <= char_start < char_end <= raw_len):
        raise InvalidFields(["char_range"])

    existing = db.execute(
        "SELECT * FROM visit_transcript_segment_speakers WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if existing is not None:
        if (
            existing["actor"] == actor
            and existing["patient_id"] == patient_id
            and existing["visit_id"] == visit_id
            and existing["audio_id"] == audio_id
            and existing["transcript_version"] == transcript_version
            and existing["segment_n"] == segment_n
            and existing["char_start"] == char_start
            and existing["char_end"] == char_end
            and existing["speaker_label"] == speaker_label
            and existing["role"] == role
            and existing["display_name"] == display_name
            and existing["subject_role"] == subject_role
            and existing["certainty"] == certainty
            and existing["version"] - 1 == expected_version
        ):
            diar_alive = diarization.diarization_enabled(db) and _diarization_retention_alive(
                db, visit_row, audio_row, transcript_version, now=now
            )
            return _public_segment_override(
                existing,
                allow_display_name=_display_names_alive(db, visit_row, audio_row, now=now),
                current_diar=_current_diarization(db, audio_id, transcript_version) if diar_alive else None,
            )
        raise Conflict("version_conflict")

    if speaker_label and not _diarization_retention_alive(
        db, visit_row, audio_row, transcript_version, now=now
    ):
        raise Conflict("audio_not_allowed")
    if display_name and not _display_names_alive(db, visit_row, audio_row, now=now):
        raise Conflict("audio_not_allowed")

    current_version = db.execute(
        "SELECT coalesce(max(version), 0) FROM visit_transcript_segment_speakers "
        "WHERE audio_id=? AND transcript_version=? AND segment_n=?",
        (audio_id, transcript_version, segment_n),
    ).fetchone()[0]
    if expected_version != current_version:
        raise Conflict("version_conflict")

    next_version = current_version + 1
    override_id = db.execute(
        "INSERT INTO visit_transcript_segment_speakers("
        "audio_id,visit_id,patient_id,transcript_version,segment_n,char_start,char_end,"
        "speaker_label,role,display_name,subject_role,certainty,operation_id,version,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            audio_id,
            visit_id,
            patient_id,
            transcript_version,
            segment_n,
            char_start,
            char_end,
            speaker_label,
            role,
            display_name,
            subject_role,
            certainty,
            operation_id,
            next_version,
            actor,
            now,
        ),
    ).lastrowid

    # 監査には本文・自由表示名を複製しない。
    audit(
        db,
        actor,
        "audio.transcript.segment_speaker",
        override_id,
        None,
        {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "segment_n": segment_n,
            "char_start": char_start,
            "char_end": char_end,
            "speaker_label": speaker_label,
            "role": role,
            "subject_role": subject_role,
            "certainty": certainty,
            "has_display_name": bool(display_name),
            "version": next_version,
            "operation_id": operation_id,
        },
    )
    row = db.execute(
        "SELECT * FROM visit_transcript_segment_speakers WHERE override_id=?",
        (override_id,),
    ).fetchone()
    return _public_segment_override(
        row, current_diar=_current_diarization(db, audio_id, transcript_version)
        if speaker_label and diarization.diarization_enabled(db) else None,
    )


def _coalesce_effective_spans(items: list[dict]) -> list[dict]:
    if not items:
        return []
    merged = [dict(items[0])]
    compare_keys = (
        "source",
        "speaker_label",
        "role",
        "person_group",
        "is_own_staff",
        "display_name",
        "subject_role",
        "certainty",
        "override_id",
        "role_event_id",
    )
    for item in items[1:]:
        prev = merged[-1]
        same_base = prev["char_end"] == item["char_start"] and all(prev[k] == item[k] for k in compare_keys)
        if same_base and (
            prev["source"] == "segment_override"
            or (
                prev["machine_speaker_label"] == item["machine_speaker_label"]
                and prev["machine_kind"] == item["machine_kind"]
            )
        ):
            prev["char_end"] = item["char_end"]
            if prev["machine_speaker_label"] != item["machine_speaker_label"]:
                prev["machine_speaker_label"] = None
            if prev["machine_kind"] != item["machine_kind"]:
                prev["machine_kind"] = None
        else:
            merged.append(dict(item))
    return merged


def _resolve_segment_effective_spans(
    raw_len: int,
    machine_spans: list[dict],
    overrides: list[dict],
    active_roles: dict[str, dict],
    *,
    names_visible: bool,
    roles_visible: bool,
) -> list[dict]:
    if raw_len <= 0:
        return []
    points = {0, raw_len}
    for sp in machine_spans:
        cs = max(0, min(raw_len, sp["char_start"]))
        ce = max(0, min(raw_len, sp["char_end"]))
        if cs < ce:
            points.add(cs)
            points.add(ce)
    for ov in overrides:
        cs = max(0, min(raw_len, ov["char_start"]))
        ce = max(0, min(raw_len, ov["char_end"]))
        if cs < ce:
            points.add(cs)
            points.add(ce)
    ordered = sorted(points)
    pieces = []
    for start, end in zip(ordered, ordered[1:]):
        if start >= end:
            continue
        covering_machine = [
            sp for sp in machine_spans if sp["char_start"] <= start and sp["char_end"] >= end
        ]
        if len(covering_machine) == 1:
            m_label = covering_machine[0]["speaker_label"]
            m_kind = covering_machine[0]["kind"]
        elif len(covering_machine) > 1:
            m_label = "overlap"
            m_kind = "overlap"
        else:
            m_label = None
            m_kind = None

        covering_overrides = [
            ov for ov in overrides if ov["char_start"] <= start and ov["char_end"] >= end
        ]
        latest_ov = covering_overrides[-1] if covering_overrides else None
        if latest_ov is not None and latest_ov["role"] != "cleared":
            role = latest_ov["role"]
            pieces.append({
                "char_start": start,
                "char_end": end,
                "source": "segment_override",
                "speaker_label": latest_ov["speaker_label"] if roles_visible else "",
                "role": role,
                "person_group": canonical_person_group(role, is_own_staff=False),
                "is_own_staff": False,
                "display_name": latest_ov["display_name"] if names_visible else "",
                "subject_role": latest_ov["subject_role"],
                "certainty": latest_ov["certainty"],
                "machine_speaker_label": m_label,
                "machine_kind": m_kind,
                "override_id": latest_ov["override_id"],
                "role_event_id": None,
            })
            continue

        if m_label is not None and roles_visible:
            role_row = active_roles.get(m_label)
            if role_row is not None:
                role = role_row["role"]
                pieces.append({
                    "char_start": start,
                    "char_end": end,
                    "source": "speaker_role",
                    "speaker_label": m_label,
                    "role": role,
                    "person_group": canonical_person_group(role, is_own_staff=False),
                    "is_own_staff": False,
                    "display_name": role_row["display_name"],
                    "subject_role": "unknown",
                    "certainty": "direct",
                    "machine_speaker_label": m_label,
                    "machine_kind": m_kind,
                    "override_id": None,
                    "role_event_id": role_row["role_event_id"],
                })
                continue
            pieces.append({
                "char_start": start,
                "char_end": end,
                "source": "machine",
                "speaker_label": m_label,
                "role": "unknown",
                "person_group": "unknown",
                "is_own_staff": False,
                "display_name": "",
                "subject_role": "unknown",
                "certainty": "direct",
                "machine_speaker_label": m_label,
                "machine_kind": m_kind,
                "override_id": None,
                "role_event_id": None,
            })
            continue

        pieces.append({
            "char_start": start,
            "char_end": end,
            "source": "unassigned",
            "speaker_label": "",
            "role": "unknown",
            "person_group": "unknown",
            "is_own_staff": False,
            "display_name": "",
            "subject_role": "unknown",
            "certainty": "direct",
            "machine_speaker_label": m_label,
            "machine_kind": m_kind,
            "override_id": None,
            "role_event_id": None,
        })
    return _coalesce_effective_spans(pieces)


def effective_speakers_for_segments(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_ns: list[int] | tuple[int, ...] | set[int] | None = None,
    include_history: bool = False,
    actor_context: dict | None = None,
    allowed: set[int] | None = None,
    now: float | None = None,
) -> dict:
    """各発言の実効話者・役割・伝聞区分を優先順位①発言例外→②話者役割→③機械原判定で解決して返す。

    原音削除・期限切れ・話者分離同意撤回時は匿名話者対応と任意表示名を即時非表示とする。
    """
    now = time.time() if now is None else float(now)
    visit_row, audio_row, transcript_row = _load_audio_transcript(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        audio_id=audio_id,
        transcript_version=transcript_version,
        allowed=allowed,
    )
    _require_signed_in(db, actor_context, now=now)

    if segment_ns is not None:
        if not isinstance(segment_ns, (list, tuple, set)) or any(not _is_int(n) or n < 0 for n in segment_ns):
            raise InvalidFields(["segment_ns"])
        filter_ns = set(segment_ns)
    else:
        filter_ns = None

    seg_rows = db.execute(
        "SELECT n,start_sample,end_sample,text FROM visit_transcript_segments WHERE audio_id=? ORDER BY n",
        (audio_id,),
    ).fetchall()
    if len(seg_rows) != transcript_row["segment_count"]:
        raise ValueError("invalid_fields")
    if filter_ns is not None:
        seg_rows = [row for row in seg_rows if row["n"] in filter_ns]

    names_visible = _display_names_alive(db, visit_row, audio_row, now=now)
    diar_view = diarization.visible_spans(
        db, audio_id, transcript_version, segment_ns=filter_ns, now=now
    )
    diar_policy_hidden = diar_view["state"] == "hidden" and diar_view["reason"] in (
        "disabled", "restored_hold", "withdrawn", "expired", "visit_cancelled", "refused",
    )
    roles_visible = (
        not diar_policy_hidden
        and _diarization_retention_alive(db, visit_row, audio_row, transcript_version, now=now)
    )
    machine_by_seg: dict[int, list[dict]] = {}
    if diar_view["visible"] and roles_visible:
        for sp in diar_view["spans"]:
            machine_by_seg.setdefault(sp["segment_n"], []).append(sp)

    active_roles: dict[str, dict] = {}
    speaker_role_versions: dict[str, int] = {}
    role_history: dict[str, list[dict]] = {}
    current_diar = _current_diarization(db, audio_id, transcript_version)
    current_diar_version = current_diar["diarization_version"] if current_diar is not None else 0
    roles_need_reassign = False
    if roles_visible and _has_table(db, "visit_transcript_speaker_roles"):
        role_rows = db.execute(
            "SELECT * FROM visit_transcript_speaker_roles "
            "WHERE audio_id=? AND transcript_version=? "
            "ORDER BY speaker_label, version ASC",
            (audio_id, transcript_version),
        ).fetchall()
        for row in role_rows:
            # 版は話者分離の版をまたいで採番し、保存時もそう照合する。役割は現在の分離版のものだけを使う。
            # 版0は、どの分離結果に対する割当てか分からない古い記録なので使わない。
            speaker_role_versions[row["speaker_label"]] = int(row["version"])
            if current_diar is None or row["diarization_version"] != current_diar_version:
                continue
            item = _public_role_event(row)
            role_history.setdefault(row["speaker_label"], []).append(item)
            if row["role"] == "cleared":
                active_roles.pop(row["speaker_label"], None)
            else:
                active_roles[row["speaker_label"]] = item
        if current_diar is not None and diar_view["visible"]:
            roles_need_reassign = _roles_need_reassign(db, current_diar, role_rows)

    overrides_by_seg: dict[int, list[dict]] = {}
    if _has_table(db, "visit_transcript_segment_speakers"):
        ov_rows = db.execute(
            "SELECT * FROM visit_transcript_segment_speakers "
            "WHERE audio_id=? AND transcript_version=? ORDER BY segment_n, version ASC",
            (audio_id, transcript_version),
        ).fetchall()
        for row in ov_rows:
            if filter_ns is not None and row["segment_n"] not in filter_ns:
                continue
            overrides_by_seg.setdefault(row["segment_n"], []).append(
                _public_segment_override(
                    row,
                    allow_display_name=names_visible,
                    current_diar=current_diar if roles_visible else None,
                )
            )

    segments_out = []
    for seg in seg_rows:
        n = seg["n"]
        m_spans = machine_by_seg.get(n, [])
        ovs = overrides_by_seg.get(n, [])
        effective = _resolve_segment_effective_spans(
            len(seg["text"]),
            m_spans,
            ovs,
            active_roles,
            names_visible=names_visible,
            roles_visible=roles_visible,
        )
        entry = {
            "segment_n": n,
            "override_version": ovs[-1]["version"] if ovs else 0,
            "spans": effective,
            "machine_spans": m_spans,
        }
        if include_history:
            entry["override_history"] = ovs
        segments_out.append(entry)

    result = {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "diarization_state": diar_view["state"],
        "diarization_visible": bool(diar_view["visible"] and roles_visible),
        "diarization_version": current_diar_version,
        "roles_need_reassign": roles_need_reassign,
        "roles_visible": roles_visible,
        "audio_playable": audio.playable(db, audio_row, now=now),
        "speaker_roles": active_roles,
        "speaker_role_versions": speaker_role_versions,
        "segments": segments_out,
    }
    if include_history:
        result["speaker_role_history"] = role_history
    return result


def purge_expired_roles_tx(
    db,
    *,
    reason: str = "expired",
    patient_id: int | None = None,
    visit_id: int | None = None,
    audio_id: int | None = None,
    actor: int | None = None,
    allow_inactive_actor: bool = False,
    registry=None,
    now: float | None = None,
) -> dict:
    """保持期限切れ・原音削除・同意撤回となった録音の匿名話者役割と任意表示名を追記クリアする。

    テーブルは追記専用（APPEND_ONLY）のため DELETE/UPDATE を行わず、``role='cleared'`` または
    匿名ラベル・表示名を空にした追記行で破棄し、本文や表示名を含めずに監査する。
    """
    if not db.in_transaction:
        raise RuntimeError("role purge outside transaction")
    if reason not in PURGE_REASONS:
        raise InvalidFields(["reason"])
    if actor is not None:
        if allow_inactive_actor:
            if not positive(actor) or db.execute("SELECT 1 FROM staff WHERE staff_id=?", (actor,)).fetchone() is None:
                raise ValueError("not_found")
        else:
            require_actor(db, actor)

    now = time.time() if now is None else float(now)
    has_roles = _has_table(db, "visit_transcript_speaker_roles")
    has_seg = _has_table(db, "visit_transcript_segment_speakers")
    if not has_roles and not has_seg:
        return {"cleared_speaker_roles": 0, "cleared_segment_names": 0, "audio_ids": []}

    filters, args = [], []
    if audio_id is not None:
        if not positive(audio_id):
            raise InvalidFields(["audio_id"])
        filters.append("a.audio_id=?")
        args.append(audio_id)
    if visit_id is not None:
        if not positive(visit_id):
            raise InvalidFields(["visit_id"])
        filters.append("a.visit_id=?")
        args.append(visit_id)
    if patient_id is not None:
        if not positive(patient_id):
            raise InvalidFields(["patient_id"])
        filters.append("a.patient_id=?")
        args.append(patient_id)
    where_sql = ("WHERE " + " AND ".join(filters)) if filters else ""

    audio_rows = db.execute(
        "SELECT a.*, v.status AS visit_status FROM visit_audio a "
        "JOIN visits v ON v.visit_id=a.visit_id "
        f"{where_sql} ORDER BY a.audio_id",
        tuple(args),
    ).fetchall()

    explicit_withdrawal = reason in ("revoked", "diarization_revoked", "refused", "visit_cancelled", "offsite_excluded")
    reg = registry or _core_registry() if actor is None else None
    total_roles = 0
    total_seg = 0
    touched_audio_ids = []

    for arow in audio_rows:
        aid = arow["audio_id"]
        vrow = {"visit_id": arow["visit_id"], "patient_id": arow["patient_id"], "status": arow["visit_status"]}
        audio_alive = _audio_retention_alive(db, vrow, arow, now=now)
        diar_consent_ok = diarization.diarization_consent(db, arow["patient_id"]) is not None

        audio_cleared_roles = 0
        audio_cleared_seg = 0

        if has_roles:
            role_tvs = [
                r["transcript_version"]
                for r in db.execute(
                    "SELECT DISTINCT transcript_version FROM visit_transcript_speaker_roles WHERE audio_id=?",
                    (aid,),
                ).fetchall()
            ]
            for tv in role_tvs:
                diar_alive = (
                    audio_alive
                    and diar_consent_ok
                    and _diarization_retention_alive(db, vrow, arow, tv, now=now)
                )
                if not explicit_withdrawal and diar_alive:
                    continue
                # 原音消去・話者分離撤回時は匿名話者対応と任意表示名を DB から物理削除する。
                deleted = db.execute(
                    "DELETE FROM visit_transcript_speaker_roles WHERE audio_id=? AND transcript_version=?",
                    (aid, tv),
                ).rowcount
                audio_cleared_roles += deleted

        if has_seg:
            seg_groups = db.execute(
                "SELECT DISTINCT transcript_version, segment_n FROM visit_transcript_segment_speakers "
                "WHERE audio_id=? ORDER BY transcript_version, segment_n",
                (aid,),
            ).fetchall()
            for grp in seg_groups:
                tv, sn = grp["transcript_version"], grp["segment_n"]
                diar_alive = (
                    audio_alive
                    and diar_consent_ok
                    and _diarization_retention_alive(db, vrow, arow, tv, now=now)
                )
                clear_names = explicit_withdrawal or not _display_names_alive(db, vrow, arow, now=now)
                if not clear_names and diar_alive:
                    continue
                # 過去行を含む匿名話者番号・任意表示名を物理消去し、確定済み役割区分のみ残す。
                if clear_names:
                    scrubbed = db.execute(
                        "UPDATE visit_transcript_segment_speakers SET speaker_label='',display_name='' "
                        "WHERE audio_id=? AND transcript_version=? AND segment_n=? "
                        "AND (speaker_label<>'' OR display_name<>'')",
                        (aid, tv, sn),
                    ).rowcount
                else:
                    scrubbed = db.execute(
                        "UPDATE visit_transcript_segment_speakers SET speaker_label='' "
                        "WHERE audio_id=? AND transcript_version=? AND segment_n=? AND speaker_label<>''",
                        (aid, tv, sn),
                    ).rowcount
                audio_cleared_seg += scrubbed

        if audio_cleared_roles or audio_cleared_seg:
            total_roles += audio_cleared_roles
            total_seg += audio_cleared_seg
            touched_audio_ids.append(aid)
            after = {
                "patient_id": arow["patient_id"],
                "visit_id": arow["visit_id"],
                "audio_id": aid,
                "reason": reason,
                "cleared_speaker_roles": audio_cleared_roles,
                "cleared_segment_names": audio_cleared_seg,
            }
            if actor is None:
                system_audit(db, reg, SYSTEM, "audio.diarization.roles_purged", aid, None, after)
            else:
                audit(db, actor, "audio.diarization.roles_purged", aid, None, after)

    return {
        "cleared_speaker_roles": total_roles,
        "cleared_segment_names": total_seg,
        "audio_ids": touched_audio_ids,
    }


# ---- VA36: 原文保持の訂正・確認状態 ----

def _public_correction(row) -> dict:
    return {
        "correction_id": row["correction_id"],
        "audio_id": row["audio_id"],
        "visit_id": row["visit_id"],
        "patient_id": row["patient_id"],
        "transcript_version": row["transcript_version"],
        "segment_n": row["segment_n"],
        "char_start": row["char_start"],
        "char_end": row["char_end"],
        "original_digest": row["original_digest"],
        "action": row["action"],
        "corrected_text": row["corrected_text"],
        "reverts_correction_id": row["reverts_correction_id"],
        "heard_audio": bool(row["heard_audio"]),
        "operation_id": row["operation_id"],
        "version": row["version"],
        "actor": row["actor"],
        "created_at": row["created_at"],
    }


def _replay_corrections(rows) -> tuple[list[dict], list[dict], list[dict], set[int]]:
    """訂正履歴から有効な訂正・聞取不能・要確認・取消済みID集合を復元する。"""
    reverted_ids = {row["reverts_correction_id"] for row in rows if row["action"] == "revert"}
    active_correct = []
    active_inaudible = []
    active_needs_check = []
    for row in rows:
        if row["action"] == "revert" or row["correction_id"] in reverted_ids:
            continue
        item = _public_correction(row)
        if row["action"] == "correct":
            active_correct.append(item)
        elif row["action"] == "inaudible":
            active_inaudible.append(item)
        elif row["action"] == "needs_check":
            active_needs_check.append(item)
    active_correct.sort(key=lambda r: (r["char_start"], r["char_end"], r["correction_id"]))
    active_inaudible.sort(key=lambda r: (r["char_start"], r["char_end"], r["correction_id"]))
    active_needs_check.sort(key=lambda r: (r["char_start"], r["char_end"], r["correction_id"]))
    return active_correct, active_inaudible, active_needs_check, reverted_ids


def _build_confirmed_text(raw_text: str, active_correct: list[dict]) -> tuple[str, list[dict]]:
    """認識原文と適用中の非重複訂正一覧から確認文と正確な文字位置対応マップを構築する。"""
    parts = []
    position_map = []
    raw_pos = 0
    conf_pos = 0
    raw_len = len(raw_text)

    for corr in active_correct:
        s, e = corr["char_start"], corr["char_end"]
        if not (0 <= s < e <= raw_len) or s < raw_pos:
            raise Conflict("version_conflict")
        if corr["original_digest"] != original_span_digest(raw_text, s, e):
            raise Conflict("version_conflict")
        if raw_pos < s:
            chunk = raw_text[raw_pos:s]
            parts.append(chunk)
            position_map.append({
                "raw_start": raw_pos,
                "raw_end": s,
                "confirmed_start": conf_pos,
                "confirmed_end": conf_pos + len(chunk),
                "kind": "original",
                "is_human_edit": False,
                "correction_id": None,
            })
            conf_pos += len(chunk)
        rep = corr["corrected_text"]
        parts.append(rep)
        position_map.append({
            "raw_start": s,
            "raw_end": e,
            "confirmed_start": conf_pos,
            "confirmed_end": conf_pos + len(rep),
            "kind": "corrected",
            "is_human_edit": True,
            "correction_id": corr["correction_id"],
        })
        conf_pos += len(rep)
        raw_pos = e

    if raw_pos < raw_len:
        tail = raw_text[raw_pos:raw_len]
        parts.append(tail)
        position_map.append({
            "raw_start": raw_pos,
            "raw_end": raw_len,
            "confirmed_start": conf_pos,
            "confirmed_end": conf_pos + len(tail),
            "kind": "original",
            "is_human_edit": False,
            "correction_id": None,
        })

    return "".join(parts), position_map


def confirmed_segment_text(raw_text: str, corrections) -> str:
    """同じ発言の訂正履歴から、取消と原文の照合を反映した本文を返す。"""
    active, _, _, _ = _replay_corrections(corrections)
    return _build_confirmed_text(raw_text, active)[0]


def iter_corrected_segment_texts(raw_text: str, corrections):
    """外部向けの引用照合専用。版順の履歴から、実際に成立した訂正文を取消前も含めて返す。"""
    active = {}
    for row in corrections:
        if row["action"] == "correct":
            active[row["correction_id"]] = row
        elif row["action"] == "revert":
            if active.pop(row["reverts_correction_id"], None) is None:
                continue
        else:
            continue
        if active:
            ordered = sorted(active.values(), key=lambda item: item["char_start"])
            yield _build_confirmed_text(raw_text, ordered)[0]


def apply_corrections(db, audio_id: int, transcript_version: int, segments: list[dict]) -> tuple[list[dict], int]:
    """発言の一覧の本文を人の訂正後の確認文に替え、最後の訂正番号（無ければ0）とともに返す。"""
    if not table_exists(db, "visit_transcript_corrections"):
        return segments, 0
    by_segment: dict[int, list] = {}
    latest = 0
    for row in db.execute(
        "SELECT * FROM visit_transcript_corrections WHERE audio_id=? AND transcript_version=? ORDER BY correction_id",
        (audio_id, transcript_version),
    ):
        by_segment.setdefault(row["segment_n"], []).append(row)
        latest = row["correction_id"]
    return [
        {**seg, "text": confirmed_segment_text(seg["text"], by_segment[seg["n"]])}
        if seg["n"] in by_segment else seg
        for seg in segments
    ], latest


def raw_range_of_confirmed(position_map: list[dict], start: int, end: int) -> tuple[int, int] | None:
    """確認文の文字範囲に当たる認識原文の範囲を返す。訂正した語に掛かるときは、その語の原文全体を含める。"""
    parts = [p for p in position_map if p["confirmed_start"] < end and start < p["confirmed_end"]]
    if not parts:
        return None
    first, last = parts[0], parts[-1]
    raw_start, raw_end = first["raw_start"], last["raw_end"]
    if first["kind"] == "original":
        raw_start += max(0, start - first["confirmed_start"])
    if last["kind"] == "original":
        raw_end -= max(0, last["confirmed_end"] - end)
    return raw_start, raw_end


def add_correction_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    char_start: int,
    char_end: int,
    action: str,
    corrected_text: str = "",
    reverts_correction_id: int | None = None,
    heard_audio: bool = False,
    expected_version: int,
    operation_id: str,
    actor: int,
    actor_context: dict | None,
    allowed: set[int] | None = None,
    now: float | None = None,
    original_digest: str | None = None,
) -> dict:
    """認識原文を変更せず、原文指紋を固定した人の訂正・元戻し・聞取不能・要確認を追記する。

    重なった未取消訂正への新規訂正は ``Conflict("version_conflict")``、同一 ``operation_id`` 再送は冪等。
    原音消去後（``not audio.playable(...)``）は ``heard_audio=True`` を拒否する。
    """
    if not db.in_transaction:
        raise RuntimeError("correction write outside transaction")
    now = time.time() if now is None else float(now)
    require_actor(db, actor)
    _require_signed_in(db, actor_context, actor=actor, now=now)

    if not isinstance(action, str) or action not in CORRECTION_ACTIONS:
        raise InvalidFields(["action"])
    if type(heard_audio) is not bool:
        raise InvalidFields(["heard_audio"])
    corrected_text = _validate_corrected_text(corrected_text, action=action)
    operation_id = _validate_operation_id(operation_id)
    if not _is_int(expected_version) or expected_version < 0:
        raise InvalidFields(["expected_version"])
    if action == "revert":
        if not positive(reverts_correction_id):
            raise InvalidFields(["reverts_correction_id"])
    elif reverts_correction_id is not None:
        raise InvalidFields(["reverts_correction_id"])
    if original_digest is not None and (not isinstance(original_digest, str) or not _HEX64.fullmatch(original_digest)):
        raise InvalidFields(["original_digest"])

    _visit_row, audio_row, transcript_row = _load_audio_transcript(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        audio_id=audio_id,
        transcript_version=transcript_version,
        allowed=allowed,
        require_ready=True,
    )
    seg = _load_segment(db, audio_id=audio_id, transcript_row=transcript_row, segment_n=segment_n)
    raw_text = seg["text"]
    if not _is_int(char_start) or not _is_int(char_end) or not (0 <= char_start < char_end <= len(raw_text)):
        raise InvalidFields(["char_range"])

    computed_digest = original_span_digest(raw_text, char_start, char_end)
    if original_digest is not None and original_digest != computed_digest:
        raise Conflict("version_conflict")

    existing = db.execute(
        "SELECT * FROM visit_transcript_corrections WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if existing is not None:
        if (
            existing["actor"] == actor
            and existing["patient_id"] == patient_id
            and existing["visit_id"] == visit_id
            and existing["audio_id"] == audio_id
            and existing["transcript_version"] == transcript_version
            and existing["segment_n"] == segment_n
            and existing["char_start"] == char_start
            and existing["char_end"] == char_end
            and existing["original_digest"] == computed_digest
            and existing["action"] == action
            and existing["corrected_text"] == corrected_text
            and existing["reverts_correction_id"] == reverts_correction_id
            and bool(existing["heard_audio"]) == heard_audio
            and existing["version"] - 1 == expected_version
        ):
            return _public_correction(existing)
        raise Conflict("version_conflict")

    if heard_audio and not audio.playable(db, audio_row, now=now):
        raise Conflict("audio_not_allowed")

    rows = db.execute(
        "SELECT * FROM visit_transcript_corrections "
        "WHERE audio_id=? AND transcript_version=? AND segment_n=? ORDER BY version ASC",
        (audio_id, transcript_version, segment_n),
    ).fetchall()
    current_version = rows[-1]["version"] if rows else 0
    if expected_version != current_version:
        raise Conflict("version_conflict")

    active_correct, active_inaudible, active_needs_check, reverted_ids = _replay_corrections(rows)

    if action == "revert":
        target = next((r for r in rows if r["correction_id"] == reverts_correction_id), None)
        if target is None:
            raise ValueError("not_found")
        if target["action"] == "revert":
            raise Conflict("not_reversible")
        if target["correction_id"] in reverted_ids:
            raise Conflict("already_reversed")
        if target["char_start"] != char_start or target["char_end"] != char_end:
            raise InvalidFields(["char_range"])
        if target["original_digest"] != computed_digest:
            raise Conflict("version_conflict")
    elif action == "correct":
        if corrected_text == raw_text[char_start:char_end]:
            raise InvalidFields(["corrected_text"])
        if any(c["char_start"] < char_end and char_start < c["char_end"] for c in active_correct):
            raise Conflict("version_conflict")
    elif action == "inaudible":
        if any(c["char_start"] < char_end and char_start < c["char_end"] for c in active_inaudible):
            raise Conflict("version_conflict")
    elif action == "needs_check":
        if any(c["char_start"] < char_end and char_start < c["char_end"] for c in active_needs_check):
            raise Conflict("version_conflict")

    next_version = current_version + 1
    correction_id = db.execute(
        "INSERT INTO visit_transcript_corrections("
        "audio_id,visit_id,patient_id,transcript_version,segment_n,char_start,char_end,"
        "original_digest,action,corrected_text,reverts_correction_id,heard_audio,"
        "operation_id,version,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            audio_id,
            visit_id,
            patient_id,
            transcript_version,
            segment_n,
            char_start,
            char_end,
            computed_digest,
            action,
            corrected_text,
            reverts_correction_id,
            int(heard_audio),
            operation_id,
            next_version,
            actor,
            now,
        ),
    ).lastrowid

    # 監査には原文・訂正本文を複製しない。
    audit(
        db,
        actor,
        "audio.transcript.correction",
        correction_id,
        None,
        {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "segment_n": segment_n,
            "char_start": char_start,
            "char_end": char_end,
            "action": action,
            "reverts_correction_id": reverts_correction_id,
            "heard_audio": heard_audio,
            "version": next_version,
            "operation_id": operation_id,
        },
    )
    row = db.execute(
        "SELECT * FROM visit_transcript_corrections WHERE correction_id=?",
        (correction_id,),
    ).fetchone()
    return _public_correction(row)


def confirmed_segment_view(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    correction_version: int | None = None,
    include_history: bool = False,
    actor_context: dict | None = None,
    allowed: set[int] | None = None,
    now: float | None = None,
    internal_check: bool = False,
) -> dict:
    """発言の原文・確認文・原文↔確認文の位置対応マップ・適用中訂正一覧・確認版を返す。"""
    now = time.time() if now is None else float(now)
    _visit_row, audio_row, transcript_row = _load_audio_transcript(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        audio_id=audio_id,
        transcript_version=transcript_version,
        allowed=allowed,
        require_ready=True,
    )
    if not internal_check:
        _require_signed_in(db, actor_context, now=now)
    seg = _load_segment(db, audio_id=audio_id, transcript_row=transcript_row, segment_n=segment_n)
    raw_text = seg["text"]

    if _has_table(db, "visit_transcript_corrections"):
        all_rows = db.execute(
            "SELECT * FROM visit_transcript_corrections "
            "WHERE audio_id=? AND transcript_version=? AND segment_n=? ORDER BY version ASC",
            (audio_id, transcript_version, segment_n),
        ).fetchall()
    else:
        all_rows = []
    latest_version = all_rows[-1]["version"] if all_rows else 0

    if correction_version is None:
        target_version = latest_version
    else:
        if not _is_int(correction_version) or correction_version < 0:
            raise InvalidFields(["correction_version"])
        if correction_version > latest_version:
            raise ValueError("not_found")
        target_version = correction_version

    scoped_rows = [r for r in all_rows if r["version"] <= target_version]
    active_correct, active_inaudible, active_needs_check, _reverted = _replay_corrections(scoped_rows)
    confirmed_text, position_map = _build_confirmed_text(raw_text, active_correct)

    result = {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "raw_text": raw_text,
        "confirmed_text": confirmed_text,
        "position_map": position_map,
        "active_corrections": active_correct,
        "inaudible_spans": active_inaudible,
        "needs_check_spans": active_needs_check,
        "correction_version": target_version,
        "latest_correction_version": latest_version,
        "is_corrected": bool(active_correct),
        "has_human_edits": bool(active_correct or active_inaudible or active_needs_check),
        "origin": "human_corrected" if active_correct else "machine_asr",
        "source_digest": transcript_source_digest(
            audio_id, transcript_version, segment_n, target_version, confirmed_text
        ),
        "raw_source_digest": transcript_source_digest(
            audio_id, transcript_version, segment_n, 0, raw_text
        ),
        "playable": audio.playable(db, audio_row, now=now),
        "has_gap": bool(audio_row["has_gap"]),
        "recorded_at": audio_row["created_at"],
    }
    if include_history:
        result["history"] = [_public_correction(r) for r in scoped_rows]
    return result


# ---- 3D 共有契約: 文字引用照合・変更影響範囲 ----

def _ref_fail(
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    correction_version: int,
    reason: str,
) -> dict:
    return {
        "ok": False,
        "stale": True,
        "reason": reason,
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": correction_version,
        "body": "",
        "excerpt": "",
        "source_digest": "",
        "is_corrected": False,
        "has_gap": False,
        "playable": False,
        "recorded_at": None,
    }


def resolve_transcript_reference(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    correction_version: int,
    start: int,
    end: int,
    digest: str,
    actor_context: dict | None,
    allowed: set[int] | None,
    internal_check: bool = False,
) -> dict:
    """文字引用の患者範囲・サインイン・版・文字範囲・指紋を厳密検証して本文と抜粋を返す。

    権限なし・存在しない・版不一致・指紋不一致・オフサイト除外時は ``ok=False, stale=True`` で本文を返さない。
    """
    common = {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": correction_version,
    }
    if (
        not positive(patient_id)
        or not positive(visit_id)
        or not positive(audio_id)
        or not positive(transcript_version)
        or not _is_int(segment_n)
        or segment_n < 0
        or not _is_int(correction_version)
        or correction_version < 0
    ):
        return _ref_fail(**common, reason="invalid_fields")
    if not _is_int(start) or not _is_int(end) or start < 0 or end <= start:
        return _ref_fail(**common, reason="invalid_range")
    if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
        return _ref_fail(**common, reason="digest_mismatch")

    # 範囲外の患者 ID は存在しない ID と同じ応答にして存在有無を漏らさない。
    if allowed is not None:
        inside = links.in_scope_patient_ids(db, allowed)
        if inside is not None and patient_id not in inside:
            return _ref_fail(**common, reason="not_found")

    now = time.time()
    if not internal_check and not session_valid(db, actor_context, now):
        return _ref_fail(**common, reason="auth_required")

    visit_row = db.execute(
        "SELECT visit_id,patient_id,status FROM visits WHERE visit_id=?",
        (visit_id,),
    ).fetchone()
    if visit_row is None or visit_row["patient_id"] != patient_id:
        return _ref_fail(**common, reason="not_found")
    audio_row = db.execute(
        "SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=? AND patient_id=?",
        (audio_id, visit_id, patient_id),
    ).fetchone()
    if audio_row is None:
        return _ref_fail(**common, reason="not_found")

    transcript_row = db.execute(
        "SELECT audio_id,version,state,segment_count FROM visit_transcripts WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    if transcript_row is None:
        return _ref_fail(**common, reason="not_found")
    if transcript_row["state"] == "offsite_excluded":
        return _ref_fail(**common, reason="offsite_excluded")
    if transcript_row["version"] != transcript_version:
        return _ref_fail(**common, reason="version_mismatch")
    if transcript_row["state"] != "ready":
        return _ref_fail(**common, reason="not_found")

    count = db.execute(
        "SELECT count(*) FROM visit_transcript_segments WHERE audio_id=?",
        (audio_id,),
    ).fetchone()[0]
    if count != transcript_row["segment_count"]:
        return _ref_fail(**common, reason="corrupted")
    seg = db.execute(
        "SELECT n,start_sample,end_sample,text FROM visit_transcript_segments WHERE audio_id=? AND n=?",
        (audio_id, segment_n),
    ).fetchone()
    if seg is None:
        return _ref_fail(**common, reason="not_found")
    raw_text = seg["text"]

    if _has_table(db, "visit_transcript_corrections"):
        all_rows = db.execute(
            "SELECT * FROM visit_transcript_corrections "
            "WHERE audio_id=? AND transcript_version=? AND segment_n=? ORDER BY version ASC",
            (audio_id, transcript_version, segment_n),
        ).fetchall()
    else:
        all_rows = []
    latest_version = all_rows[-1]["version"] if all_rows else 0
    if correction_version > latest_version:
        return _ref_fail(**common, reason="version_mismatch")

    if correction_version == 0:
        body = raw_text
        is_corrected = False
    else:
        scoped_rows = [r for r in all_rows if r["version"] <= correction_version]
        active_correct, _inaudible, _needs_check, _reverted = _replay_corrections(scoped_rows)
        try:
            body, _pos_map = _build_confirmed_text(raw_text, active_correct)
        except Conflict:
            return _ref_fail(**common, reason="digest_mismatch")
        is_corrected = bool(active_correct)

    if end > len(body):
        return _ref_fail(**common, reason="invalid_range")

    expected_digest = transcript_source_digest(
        audio_id, transcript_version, segment_n, correction_version, body
    )
    if digest != expected_digest:
        return _ref_fail(**common, reason="digest_mismatch")

    is_stale = correction_version < latest_version
    return {
        "ok": True,
        "stale": is_stale,
        "reason": "superseded" if is_stale else None,
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": correction_version,
        "body": body,
        "excerpt": body[start:end],
        "source_digest": expected_digest,
        "is_corrected": is_corrected,
        "has_gap": bool(audio_row["has_gap"]),
        "playable": audio.playable(db, audio_row, now=now),
        "recorded_at": audio_row["created_at"],
    }


def transcript_change_impacts(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
) -> list[dict]:
    """指定録音に対する訂正・元戻し・役割変更の変更範囲一覧を本文なしで返す。"""
    if not positive(patient_id) or not positive(visit_id) or not positive(audio_id):
        return []
    audio_row = db.execute(
        "SELECT a.audio_id,a.visit_id,a.patient_id,t.version AS transcript_version,t.state AS transcript_state "
        "FROM visit_audio a LEFT JOIN visit_transcripts t USING(audio_id) "
        "WHERE a.audio_id=? AND a.visit_id=? AND a.patient_id=?",
        (audio_id, visit_id, patient_id),
    ).fetchone()
    if audio_row is None or audio_row["transcript_state"] == "offsite_excluded":
        return []

    impacts: list[dict] = []

    if _has_table(db, "visit_transcript_corrections"):
        for row in db.execute(
            "SELECT segment_n,char_start,char_end,version,action,created_at "
            "FROM visit_transcript_corrections "
            "WHERE patient_id=? AND visit_id=? AND audio_id=? "
            "ORDER BY created_at ASC, correction_id ASC",
            (patient_id, visit_id, audio_id),
        ):
            impacts.append({
                "segment_n": row["segment_n"],
                "char_start": row["char_start"],
                "char_end": row["char_end"],
                "correction_version": row["version"],
                "action": row["action"],
                "created_at": row["created_at"],
            })

    if _has_table(db, "visit_transcript_segment_speakers"):
        for row in db.execute(
            "SELECT segment_n,char_start,char_end,role,created_at "
            "FROM visit_transcript_segment_speakers "
            "WHERE patient_id=? AND visit_id=? AND audio_id=? "
            "ORDER BY created_at ASC, override_id ASC",
            (patient_id, visit_id, audio_id),
        ):
            impacts.append({
                "segment_n": row["segment_n"],
                "char_start": row["char_start"],
                "char_end": row["char_end"],
                "correction_version": None,
                "action": "segment_speaker_cleared" if row["role"] == "cleared" else "segment_speaker_role",
                "created_at": row["created_at"],
            })

    if _has_table(db, "visit_transcript_speaker_roles"):
        spans_by_tv_dv_label: dict[tuple[int, int, str], list[tuple[int, int, int]]] = {}
        if _has_table(db, "visit_transcript_diarizations") and _has_table(db, "visit_transcript_speaker_spans"):
            for sp in db.execute(
                "SELECT d.transcript_version, d.diarization_version, s.speaker_label, "
                "s.segment_n, s.char_start, s.char_end "
                "FROM visit_transcript_speaker_spans s "
                "JOIN visit_transcript_diarizations d ON d.diarization_id=s.diarization_id "
                "WHERE s.audio_id=? AND d.deleted_at IS NULL AND d.state='ready' "
                "ORDER BY d.diarization_version ASC, s.segment_n ASC, s.char_start ASC, s.span_id ASC",
                (audio_id,),
            ):
                tv = sp["transcript_version"]
                dv = sp["diarization_version"]
                spans_by_tv_dv_label.setdefault((tv, dv, sp["speaker_label"]), []).append(
                    (sp["segment_n"], sp["char_start"], sp["char_end"])
                )
        for row in db.execute(
            "SELECT transcript_version,diarization_version,speaker_label,role,created_at "
            "FROM visit_transcript_speaker_roles "
            "WHERE patient_id=? AND visit_id=? AND audio_id=? "
            "ORDER BY created_at ASC, role_event_id ASC",
            (patient_id, visit_id, audio_id),
        ):
            action_name = "speaker_role_cleared" if row["role"] == "cleared" else "speaker_role"
            tv = row["transcript_version"]
            # 版0はどの分離結果に対する割当てか分からないので、範囲を決めずに録音全体の変更として返す。
            matched = spans_by_tv_dv_label.get((tv, row["diarization_version"], row["speaker_label"]))
            if matched:
                for seg_n, cs, ce in matched:
                    impacts.append({
                        "segment_n": seg_n,
                        "char_start": cs,
                        "char_end": ce,
                        "correction_version": None,
                        "action": action_name,
                        "created_at": row["created_at"],
                    })
            else:
                impacts.append({
                    "segment_n": None,
                    "char_start": None,
                    "char_end": None,
                    "correction_version": None,
                    "action": action_name,
                    "created_at": row["created_at"],
                })

    impacts.sort(
        key=lambda item: (
            item["created_at"],
            -1 if item["segment_n"] is None else item["segment_n"],
            -1 if item["char_start"] is None else item["char_start"],
            0 if item["correction_version"] is None else item["correction_version"],
            item["action"],
        )
    )
    return impacts
