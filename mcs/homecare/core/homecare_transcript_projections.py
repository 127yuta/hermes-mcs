"""訪問録音の話者ページ投影・訪問中の印・確認再開集約を提供する（#1682・#1691・#1692）。

既存の ``homecare_transcription.segments()`` と ``read_segments`` の応答契約・全件整合検査は変更せず、
オプトインのページ単位話者投影（VA23）、録音中・停止直後の「ここに印」と停止後確認（VA32）、
および「今日」・訪問予定向けの確認再開一括集約（VA33）を職種中立・標準ライブラリのみで提供する。
"""
from __future__ import annotations

from datetime import datetime
import json
import re
import time

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_audio_diarization_store as diarization
import homecare_links as links
import homecare_transcription as transcription
from homecare_records import InvalidFields, require_actor
from homecare_store import Conflict, audit, in_values
from mcs_util import positive, strict_json
from site_time import JST

DEFAULT_PAGE_LIMIT = 100
MAX_PAGE_LIMIT = 100
MAX_PAGE_SPANS = 500
MAX_PAGE_BYTES = 128 * 1024

MARK_OPERATION_ID_MIN_LEN = 8
MARK_OPERATION_ID_MAX_LEN = 80
MARK_LABEL_MAX_LEN = 40
BOUNDARY_WINDOW_SAMPLES = 5 * audio.SAMPLE_RATE
MANUAL_ENTRY_GUIDANCE = "該当位置の発言を確認できませんでした。必要に応じて訪問メモを手入力してください。"

REVIEW_STATES = ("unreviewed", "reviewed", "unused", "deferred")
_LISTED_TRANSCRIPT_STATES = ("ready", "silent", "offsite_excluded")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_SPEAKER_LABEL = re.compile(r"(?:S[1-9][0-9]{0,2}|speaker_[1-9][0-9]{0,2}|unknown|overlap)")

_MARK_COLUMNS = (
    "mark_id,audio_id,visit_id,patient_id,sample_offset,received_samples,"
    "client_seq,operation_id,label,actor,created_at"
)
_REVIEW_COLUMNS = (
    "review_id,staff_id,patient_id,visit_id,audio_id,transcript_version,"
    "state,last_segment_n,last_mark_id,version,created_at,updated_at"
)


def _is_int(value) -> bool:
    return type(value) is int


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _has_table(db, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _valid_speaker_label(value) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= diarization.SPEAKER_LABEL_MAX_LENGTH
        and bool(_SPEAKER_LABEL.fullmatch(value))
    )


def _require_signed_in(db, actor_context, now: float) -> dict:
    """有効な職員サインインセッションを照合する。未サインイン・失効・取消済みは拒否する。"""
    reason = audio.caller_blocker(db, actor_context)
    if reason is not None:
        raise ValueError(reason)
    tag = actor_context.get("session_tag")
    if tag is not None and (not isinstance(tag, str) or not _HEX32.fullmatch(tag)):
        raise ValueError("auth_required")
    session_id = actor_context.get("session_id")
    if session_id is not None:
        if not positive(session_id) or not _has_table(db, "staff_sessions"):
            raise ValueError("auth_required")
        row = db.execute(
            "SELECT 1 FROM staff_sessions WHERE rowid=? AND staff_id=? "
            "AND revoked_at IS NULL AND expires_at>? AND (idle_deadline IS NULL OR idle_deadline>?)",
            (session_id, actor_context.get("staff_id"), now, now),
        ).fetchone()
        if row is None:
            raise ValueError("auth_required")
    return actor_context


def _require_visit_and_patient(db, visit_id, patient_id, allowed):
    """範囲確認を先に行い、訪問と患者の一致を検証して訪問行を返す。"""
    bad = []
    if not positive(visit_id):
        bad.append("visit_id")
    if not positive(patient_id):
        bad.append("patient_id")
    if bad:
        raise InvalidFields(bad)
    links.require_patient_scope(db, patient_id, allowed)
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, allowed)
    visit = db.execute(
        "SELECT visit_id,patient_id,staff_id,status,visit_date,version FROM visits WHERE visit_id=?",
        (visit_id,),
    ).fetchone()
    if visit is None or visit["patient_id"] != patient_id:
        raise ValueError("not_found")
    return visit


def _require_audio_for_visit(db, visit_id: int, patient_id: int, audio_id):
    if not positive(audio_id):
        raise InvalidFields(["audio_id"])
    row = db.execute(
        "SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=? AND patient_id=?",
        (audio_id, visit_id, patient_id),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    return row


def _marks_retained(db, visit, audio_row, now_ts: float) -> bool:
    """visit_audio_marks は原音（visit_audio）の保存期限・同意・断り・復元の権限に従属する。"""
    if audio.restored(db):
        return False
    if (
        audio_row["state"] not in ("recording", "sealed", "interrupted")
        or audio_row["deleted_at"] is not None
        or audio_row["purged_at"] is not None
        or audio_row["delete_after"] <= now_ts
        or visit["status"] == "cancelled"
        or audio.refused(db, visit["visit_id"])
    ):
        return False
    rec_holder = consent.recording_consent(db, audio_row["patient_id"])
    return rec_holder is not None and rec_holder["consent_id"] == audio_row["consent_id"]


def _jst_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, JST).date().isoformat()


# ---- VA23 (#1682): ページ単位の話者投影 ----

def _hidden_projection(
    *,
    visit_id: int,
    patient_id: int,
    audio_id: int,
    version: int,
    items: list[dict],
    next_after,
    diar_row,
    state: str,
    reason: str | None,
) -> dict:
    return {
        "visit_id": visit_id,
        "patient_id": patient_id,
        "audio_id": audio_id,
        "version": version,
        "items": items,
        "next": next_after,
        "diarization_visible": False,
        "diarization_state": state,
        "diarization_reason": reason,
        "diarization_id": diar_row["diarization_id"] if diar_row is not None else None,
        "diarization_version": diar_row["diarization_version"] if diar_row is not None else None,
        "spans_by_segment": {},
        "span_count": 0,
        "truncated": False,
        "truncated_reason": None,
    }


def _decode_page_span(span, *, audio_id: int, audio_samples: int, page_seg_map: dict[int, dict]) -> dict | None:
    seg_n = span["segment_n"]
    if span["audio_id"] != audio_id or seg_n not in page_seg_map:
        return None
    seg = page_seg_map[seg_n]
    if (
        not _valid_speaker_label(span["speaker_label"])
        or span["char_start"] < 0
        or span["char_end"] <= span["char_start"]
        or span["char_end"] > len(seg["text"])
        or span["start_sample"] < seg["start_sample"]
        or span["end_sample"] <= span["start_sample"]
        or span["end_sample"] > seg["end_sample"]
        or span["end_sample"] > audio_samples
    ):
        return None
    try:
        candidates = strict_json(span["candidates_json"])
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(candidates, list) or any(
        (isinstance(c, str) and not _valid_speaker_label(c))
        or (isinstance(c, dict) and not _valid_speaker_label(c.get("speaker_label")))
        or not isinstance(c, (str, dict))
        for c in candidates
    ):
        return None
    return {
        "span_id": span["span_id"],
        "audio_id": span["audio_id"],
        "segment_n": seg_n,
        "char_start": span["char_start"],
        "char_end": span["char_end"],
        "start_sample": span["start_sample"],
        "end_sample": span["end_sample"],
        "speaker_label": span["speaker_label"],
        "kind": span["kind"],
        "candidates": candidates,
        "confidence": span["confidence"],
    }


def read_segment_speakers(
    db,
    visit_id,
    patient_id,
    audio_id,
    version,
    *,
    after=-1,
    limit=DEFAULT_PAGE_LIMIT,
    now=None,
    actor_context=None,
    allowed=None,
    max_page_spans=MAX_PAGE_SPANS,
    max_page_bytes=MAX_PAGE_BYTES,
) -> dict:
    """既存 ``segments()`` のページ境界と全件整合検査を維持したまま、当該ページの話者区間だけを1回の一括SQLで投影する。"""
    now_ts = time.time() if now is None else float(now)
    visit = _require_visit_and_patient(db, visit_id, patient_id, allowed)
    _require_signed_in(db, actor_context, now_ts)

    bad = []
    if not positive(audio_id):
        bad.append("audio_id")
    if not positive(version):
        bad.append("version")
    if not _is_int(after) or after < -1:
        bad.append("after")
    if not _is_int(limit) or not (1 <= limit <= MAX_PAGE_LIMIT):
        bad.append("limit")
    if not positive(max_page_spans):
        bad.append("max_page_spans")
    if not positive(max_page_bytes):
        bad.append("max_page_bytes")
    if bad:
        raise InvalidFields(bad)

    # 既存の segments() をそのまま呼び、0/1/99/100/101/200/201 件やページ外破損検出を維持する。
    later = transcription.segments(db, visit_id, audio_id, version, after=after, limit=limit + 1)
    page = later[:limit]
    next_after = page[-1]["n"] if len(later) > limit else None

    base_args = {
        "visit_id": visit_id,
        "patient_id": patient_id,
        "audio_id": audio_id,
        "version": version,
        "items": page,
        "next_after": next_after,
    }

    if (
        not _has_table(db, "visit_transcript_diarizations")
        or not _has_table(db, "visit_transcript_speaker_spans")
    ):
        return _hidden_projection(**base_args, diar_row=None, state="unprocessed", reason="not_migrated")

    diar_row = db.execute(
        "SELECT diarization_id,audio_id,transcript_version,diarization_version,state,"
        "segment_count,deleted_at,deleted_reason,purged_at "
        "FROM visit_transcript_diarizations "
        "WHERE audio_id=? AND transcript_version=? "
        "ORDER BY diarization_version DESC LIMIT 1",
        (audio_id, version),
    ).fetchone()
    if diar_row is None:
        return _hidden_projection(**base_args, diar_row=None, state="unprocessed", reason="unprocessed")

    stored_state = diar_row["state"]
    if stored_state == "offsite_excluded":
        return _hidden_projection(**base_args, diar_row=diar_row, state="offsite_excluded", reason="offsite_excluded")
    if stored_state == "failed":
        return _hidden_projection(**base_args, diar_row=diar_row, state="failed", reason="failed")
    if stored_state == "none":
        return _hidden_projection(**base_args, diar_row=diar_row, state="none", reason="none")
    if stored_state == "expired" or diar_row["deleted_reason"] == "expired":
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="expired")
    if stored_state == "withdrawn" or diar_row["deleted_at"] is not None:
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="withdrawn")

    if audio.restored(db):
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="restored_hold")
    if not diarization.diarization_enabled(db):
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="disabled")

    audio_row = db.execute(
        "SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=? AND patient_id=?",
        (audio_id, visit_id, patient_id),
    ).fetchone()
    if audio_row is None:
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="corrupted")

    transcript_row = db.execute(
        "SELECT version,state,segment_count FROM visit_transcripts WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    if transcript_row is None or transcript_row["version"] != version:
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="corrupted")
    if transcript_row["state"] == "offsite_excluded":
        return _hidden_projection(**base_args, diar_row=diar_row, state="offsite_excluded", reason="offsite_excluded")
    if transcript_row["state"] != "ready":
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="corrupted")

    if audio_row["delete_after"] <= now_ts or audio_row["deleted_reason"] == "expired":
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="expired")
    if audio_row["state"] == "deleted" or audio_row["deleted_at"] is not None or audio_row["purged_at"] is not None:
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="withdrawn")
    if visit["status"] == "cancelled":
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="visit_cancelled")
    if audio.refused(db, visit_id):
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="refused")

    rec_holder = consent.recording_consent(db, patient_id)
    if rec_holder is None or rec_holder["consent_id"] != audio_row["consent_id"]:
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="withdrawn")
    if diarization.diarization_consent(db, patient_id) is None:
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="withdrawn")

    total_span_count = db.execute(
        "SELECT count(*) FROM visit_transcript_speaker_spans WHERE diarization_id=?",
        (diar_row["diarization_id"],),
    ).fetchone()[0]
    if total_span_count != diar_row["segment_count"]:
        return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="corrupted")

    spans_by_segment: dict[int, list[dict]] = {}
    span_count = 0
    truncated = False
    truncated_reason = None

    if page:
        min_n = page[0]["n"]
        max_n = page[-1]["n"]
        page_seg_map = {seg["n"]: seg for seg in page}
        # 当該ページの segment_n 範囲だけを1回のバッチSQLで取得する（N+1禁止）。
        raw_spans = db.execute(
            "SELECT span_id,diarization_id,audio_id,segment_n,char_start,char_end,"
            "start_sample,end_sample,speaker_label,kind,candidates_json,confidence "
            "FROM visit_transcript_speaker_spans "
            "WHERE diarization_id=? AND segment_n BETWEEN ? AND ? "
            "ORDER BY segment_n, char_start, span_id "
            "LIMIT ?",
            (diar_row["diarization_id"], min_n, max_n, max_page_spans + 1),
        ).fetchall()

        current_bytes = 2  # "{}"
        for raw in raw_spans:
            decoded = _decode_page_span(
                raw,
                audio_id=audio_id,
                audio_samples=audio_row["samples"],
                page_seg_map=page_seg_map,
            )
            if decoded is None:
                return _hidden_projection(**base_args, diar_row=diar_row, state="hidden", reason="corrupted")
            if span_count >= max_page_spans:
                truncated = True
                truncated_reason = "max_page_spans"
                break
            entry_bytes = len(
                json.dumps(decoded, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            seg_n = decoded["segment_n"]
            if seg_n not in spans_by_segment:
                key_overhead = len(f'"{seg_n}":[]'.encode("utf-8")) + (1 if spans_by_segment else 0)
                added_bytes = key_overhead + entry_bytes
            else:
                added_bytes = 1 + entry_bytes
            if current_bytes + added_bytes > max_page_bytes:
                truncated = True
                truncated_reason = "max_page_bytes"
                break
            spans_by_segment.setdefault(seg_n, []).append(decoded)
            current_bytes += added_bytes
            span_count += 1

    return {
        "visit_id": visit_id,
        "patient_id": patient_id,
        "audio_id": audio_id,
        "version": version,
        "items": page,
        "next": next_after,
        "diarization_visible": True,
        "diarization_state": "ready",
        "diarization_reason": None,
        "diarization_id": diar_row["diarization_id"],
        "diarization_version": diar_row["diarization_version"],
        "spans_by_segment": spans_by_segment,
        "span_count": span_count,
        "truncated": truncated,
        "truncated_reason": truncated_reason,
    }


# ---- VA32 (#1691): 訪問中の印と停止後確認 ----

def add_mark_tx(
    db,
    *,
    visit_id,
    patient_id,
    audio_id,
    sample_offset,
    client_seq=None,
    operation_id,
    label="",
    actor,
    actor_context,
    allowed=None,
    now=None,
) -> dict:
    """録音中または停止直後の対象録音に「ここに印」を追記する。同一 operation_id の再送は冪等。"""
    if not db.in_transaction:
        raise RuntimeError("audio mark write outside transaction")
    now_ts = time.time() if now is None else float(now)
    require_actor(db, actor)

    visit = _require_visit_and_patient(db, visit_id, patient_id, allowed)
    _require_signed_in(db, actor_context, now_ts)
    if actor_context.get("staff_id") != actor:
        raise ValueError("auth_required")

    bad = []
    if not _is_int(sample_offset) or sample_offset < 0 or sample_offset > audio.VISIT_MAX_SAMPLES:
        bad.append("sample_offset")
    if client_seq is not None and (not _is_int(client_seq) or client_seq < 0):
        bad.append("client_seq")
    if (
        not isinstance(operation_id, str)
        or not operation_id.isascii()
        or operation_id != operation_id.strip()
        or _has_control(operation_id)
        or not (MARK_OPERATION_ID_MIN_LEN <= len(operation_id) <= MARK_OPERATION_ID_MAX_LEN)
    ):
        bad.append("operation_id")
    cleaned_label = "" if label is None else label
    if (
        not isinstance(cleaned_label, str)
        or _has_control(cleaned_label)
        or len(cleaned_label.strip()) > MARK_LABEL_MAX_LEN
    ):
        bad.append("label")
    else:
        cleaned_label = cleaned_label.strip()
    if bad:
        raise InvalidFields(bad)

    audio_row = _require_audio_for_visit(db, visit_id, patient_id, audio_id)

    if not _marks_retained(db, visit, audio_row, now_ts):
        raise Conflict("audio_not_allowed")

    existing = db.execute(
        f"SELECT {_MARK_COLUMNS} FROM visit_audio_marks WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if existing is not None:
        if (
            existing["audio_id"] != audio_id
            or existing["visit_id"] != visit_id
            or existing["patient_id"] != patient_id
            or existing["actor"] != actor
        ):
            raise Conflict("version_conflict")
        return {**dict(existing), "idempotent": True}

    received_samples = int(audio_row["samples"])
    mark_id = db.execute(
        "INSERT INTO visit_audio_marks("
        "audio_id,visit_id,patient_id,sample_offset,received_samples,"
        "client_seq,operation_id,label,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            audio_id,
            visit_id,
            patient_id,
            sample_offset,
            received_samples,
            client_seq,
            operation_id,
            cleaned_label,
            actor,
            now_ts,
        ),
    ).lastrowid
    # 監査にはIDとサンプル位置のみ記録し、自由記述や患者氏名は残さない。
    audit(
        db,
        actor,
        "audio.mark.add",
        mark_id,
        None,
        {
            "audio_id": audio_id,
            "visit_id": visit_id,
            "patient_id": patient_id,
            "sample_offset": sample_offset,
            "received_samples": received_samples,
        },
    )
    created = db.execute(
        f"SELECT {_MARK_COLUMNS} FROM visit_audio_marks WHERE mark_id=?",
        (mark_id,),
    ).fetchone()
    return {**dict(created), "idempotent": False}


def recording_stop_summary(
    db,
    visit_id,
    patient_id,
    audio_id,
    *,
    client_sent_samples=None,
    actor_context=None,
    allowed=None,
    now=None,
) -> dict:
    """録音停止時の受領済み範囲・送信未確認・欠け・文字化待ち状態と、この録音に紐づく印一覧を返す。"""
    now_ts = time.time() if now is None else float(now)
    visit = _require_visit_and_patient(db, visit_id, patient_id, allowed)
    if actor_context is not None:
        _require_signed_in(db, actor_context, now_ts)
    if client_sent_samples is not None and (not _is_int(client_sent_samples) or client_sent_samples < 0):
        raise InvalidFields(["client_sent_samples"])
    audio_row = _require_audio_for_visit(db, visit_id, patient_id, audio_id)

    received_samples = int(audio_row["samples"])
    received_seconds = received_samples // audio.SAMPLE_RATE
    unconfirmed_samples = (
        max(0, client_sent_samples - received_samples)
        if client_sent_samples is not None
        else 0
    )

    effective_audio_state = audio_row["state"]
    has_gap = bool(audio_row["has_gap"])
    if effective_audio_state != "deleted" and audio_row["delete_after"] <= now_ts:
        effective_audio_state = "deleted"
    elif effective_audio_state == "recording" and not audio._live(audio_row, now_ts):
        effective_audio_state = "interrupted"
        has_gap = True
    if unconfirmed_samples > 0:
        has_gap = True

    t_row = db.execute(
        "SELECT version,state,segment_count FROM visit_transcripts WHERE audio_id=?",
        (audio_id,),
    ).fetchone()
    if t_row is not None:
        transcript_state = t_row["state"]
        transcript_version = t_row["version"]
        segment_count = t_row["segment_count"]
    else:
        transcript_state = "recording" if effective_audio_state == "recording" else "unprocessed"
        transcript_version = None
        segment_count = 0

    job_stage = None
    deferred_reason = None
    next_attempt_at = None
    if _has_table(db, "visit_transcript_jobs"):
        j_row = db.execute(
            "SELECT stage,deferred_reason,next_attempt_at FROM visit_transcript_jobs WHERE audio_id=?",
            (audio_id,),
        ).fetchone()
        if j_row is not None:
            job_stage = j_row["stage"]
            deferred_reason = j_row["deferred_reason"]
            next_attempt_at = j_row["next_attempt_at"]

    marks_visible = _marks_retained(db, visit, audio_row, now_ts)
    marks = []
    if marks_visible and _has_table(db, "visit_audio_marks"):
        rows = db.execute(
            f"SELECT {_MARK_COLUMNS} FROM visit_audio_marks "
            "WHERE audio_id=? AND visit_id=? AND patient_id=? "
            "ORDER BY sample_offset, mark_id",
            (audio_id, visit_id, patient_id),
        ).fetchall()
        for row in rows:
            in_received = received_samples > 0 and row["sample_offset"] <= received_samples
            marks.append({
                **dict(row),
                "in_received_range": in_received,
                "in_missing_range": not in_received,
            })

    return {
        "visit_id": visit_id,
        "patient_id": patient_id,
        "audio_id": audio_id,
        "audio_state": effective_audio_state,
        "sample_rate": audio.SAMPLE_RATE,
        "received_samples": received_samples,
        "received_seconds": received_seconds,
        "client_sent_samples": client_sent_samples,
        "unconfirmed_samples": unconfirmed_samples,
        "has_gap": has_gap,
        "transcript_state": transcript_state,
        "transcript_version": transcript_version,
        "segment_count": segment_count,
        "job_stage": job_stage,
        "deferred_reason": deferred_reason,
        "next_attempt_at": next_attempt_at,
        "marks_visible": marks_visible,
        "marks": marks,
        "mark_count": len(marks),
    }


def _resolve_single_mark(
    offset: int,
    *,
    audio_samples: int,
    has_gap: bool,
    transcript_state: str,
    ordered_segs: list[dict],
) -> tuple[str, int | None, list[int], str | None, str | None]:
    """1件の印を認識済み発言へ対応付ける（matched / boundary / unresolvable）。"""
    if audio_samples <= 0:
        return "unresolvable", None, [], "no_audio", MANUAL_ENTRY_GUIDANCE
    if transcript_state == "silent" or not ordered_segs:
        return "unresolvable", None, [], "silent", MANUAL_ENTRY_GUIDANCE
    if offset > audio_samples:
        return "unresolvable", None, [], "missing_audio_range", MANUAL_ENTRY_GUIDANCE

    inclusive = [
        seg for seg in ordered_segs
        if seg["start_sample"] <= offset <= seg["end_sample"]
    ]
    if len(inclusive) > 1:
        return "boundary", None, [seg["n"] for seg in inclusive], "segment_boundary", None
    if len(inclusive) == 1:
        seg = inclusive[0]
        idx = ordered_segs.index(seg)
        if offset == seg["end_sample"] and idx + 1 < len(ordered_segs):
            nxt = ordered_segs[idx + 1]
            if nxt["start_sample"] - offset <= BOUNDARY_WINDOW_SAMPLES:
                return "boundary", None, [seg["n"], nxt["n"]], "segment_boundary", None
        if offset == seg["start_sample"] and idx > 0:
            prv = ordered_segs[idx - 1]
            if offset - prv["end_sample"] <= BOUNDARY_WINDOW_SAMPLES:
                return "boundary", None, [prv["n"], seg["n"]], "segment_boundary", None
        return "matched", seg["n"], [seg["n"]], None, None

    # どの発言の区間にも含まれない場合: 前後発言の境界近傍なら boundary、そうでなければ unresolvable。
    prev_seg = None
    next_seg = None
    for seg in ordered_segs:
        if seg["end_sample"] < offset:
            prev_seg = seg
        elif seg["start_sample"] > offset:
            next_seg = seg
            break
    if prev_seg is not None and next_seg is not None:
        if (
            offset - prev_seg["end_sample"] <= BOUNDARY_WINDOW_SAMPLES
            or next_seg["start_sample"] - offset <= BOUNDARY_WINDOW_SAMPLES
        ):
            return "boundary", None, [prev_seg["n"], next_seg["n"]], "segment_boundary", None

    if has_gap and offset > ordered_segs[-1]["end_sample"]:
        return "unresolvable", None, [], "missing_audio_range", MANUAL_ENTRY_GUIDANCE
    return "unresolvable", None, [], "silent_range", MANUAL_ENTRY_GUIDANCE


def resolve_marks_for_transcript(
    db,
    visit_id,
    patient_id,
    audio_id,
    version,
    *,
    actor_context=None,
    allowed=None,
    now=None,
) -> dict:
    """対象録音・文字版に紐づく印だけを認識済み発言へ対応付ける。別録音・旧版への解決は拒否する。"""
    now_ts = time.time() if now is None else float(now)
    visit = _require_visit_and_patient(db, visit_id, patient_id, allowed)
    if actor_context is not None:
        _require_signed_in(db, actor_context, now_ts)
    if not positive(version):
        raise InvalidFields(["version"])
    audio_row = _require_audio_for_visit(db, visit_id, patient_id, audio_id)

    t_row = db.execute(
        "SELECT version,state,segment_count FROM visit_transcripts WHERE audio_id=? AND version=?",
        (audio_id, version),
    ).fetchone()
    if t_row is None or t_row["state"] not in ("ready", "silent"):
        raise ValueError("not_found")

    segs = transcription.segments(db, visit_id, audio_id, version)
    ordered_segs = sorted(segs, key=lambda s: (s["start_sample"], s["end_sample"], s["n"]))
    can_play = (
        audio_row["state"] != "deleted"
        and audio_row["deleted_at"] is None
        and audio_row["delete_after"] > now_ts
        and bool(audio.playable(db, audio_row, now=now_ts))
    )
    marks_visible = _marks_retained(db, visit, audio_row, now_ts)
    audio_samples = int(audio_row["samples"])
    has_gap = bool(audio_row["has_gap"])

    mark_rows = (
        db.execute(
            f"SELECT {_MARK_COLUMNS} FROM visit_audio_marks "
            "WHERE audio_id=? AND visit_id=? AND patient_id=? "
            "ORDER BY sample_offset, mark_id",
            (audio_id, visit_id, patient_id),
        ).fetchall()
        if marks_visible and _has_table(db, "visit_audio_marks")
        else []
    )

    resolved = []
    for row in mark_rows:
        status, seg_n, candidates, reason, guidance = _resolve_single_mark(
            int(row["sample_offset"]),
            audio_samples=audio_samples,
            has_gap=has_gap,
            transcript_state=t_row["state"],
            ordered_segs=ordered_segs,
        )
        resolved.append({
            "mark_id": row["mark_id"],
            "audio_id": audio_id,
            "visit_id": visit_id,
            "patient_id": patient_id,
            "transcript_version": version,
            "sample_offset": row["sample_offset"],
            "received_samples": row["received_samples"],
            "client_seq": row["client_seq"],
            "label": row["label"],
            "created_at": row["created_at"],
            "status": status,
            "segment_n": seg_n,
            "candidate_segments": candidates,
            "reason": reason,
            "guidance": guidance,
            "playable": bool(can_play and status != "unresolvable"),
        })

    return {
        "visit_id": visit_id,
        "patient_id": patient_id,
        "audio_id": audio_id,
        "transcript_version": version,
        "transcript_state": t_row["state"],
        "playable": can_play,
        "marks_visible": marks_visible,
        "has_gap": has_gap,
        "marks": resolved,
    }


# ---- VA33 (#1692): 「今日」・訪問予定からの確認再開集約 ----

def _normalize_visit_ids(visit_ids) -> list[int]:
    if visit_ids is None or isinstance(visit_ids, (str, bytes, dict)):
        raise InvalidFields(["visit_ids"])
    seen: set[int] = set()
    ordered: list[int] = []
    for raw in visit_ids:
        if not positive(raw):
            raise InvalidFields(["visit_ids"])
        if raw not in seen:
            seen.add(raw)
            ordered.append(raw)
    return ordered


def _empty_summary_counts() -> dict[str, int]:
    return {
        "visits": 0,
        "with_recordings": 0,
        "processing": 0,
        "ready_unreviewed": 0,
        "has_gap": 0,
        "failed": 0,
        "deferred": 0,
        "reviewed": 0,
        "unused": 0,
        "record_confirmed": 0,
    }


def _select_resume_target(reviewable_entries: list[tuple[dict, dict | None]]) -> dict | None:
    """訪問内の閲覧可能な文字版から、確認再開の既定先（audio_id, transcript_version, last_segment_n, last_mark_id）を選ぶ。"""
    if not reviewable_entries:
        return None
    unreviewed = [
        pair for pair in reviewable_entries
        if (pair[1]["state"] if pair[1] is not None else "unreviewed") == "unreviewed"
    ]
    def _mark_if_valid(rec: dict, rev: dict | None) -> int | None:
        if rev is None or rev["last_mark_id"] is None:
            return None
        return rev["last_mark_id"] if rec.get("_marks_alive", True) else None

    if unreviewed:
        with_pos = [
            pair for pair in unreviewed
            if pair[1] is not None and (pair[1]["last_segment_n"] is not None or _mark_if_valid(pair[0], pair[1]) is not None)
        ]
        chosen_rec, chosen_rev = with_pos[0] if with_pos else unreviewed[0]
        return {
            "audio_id": chosen_rec["audio_id"],
            "transcript_version": chosen_rec["transcript_version"],
            "last_segment_n": chosen_rev["last_segment_n"] if chosen_rev is not None else None,
            "last_mark_id": _mark_if_valid(chosen_rec, chosen_rev),
        }

    deferred = [
        pair for pair in reviewable_entries
        if pair[1] is not None and pair[1]["state"] == "deferred"
    ]
    if deferred:
        deferred.sort(key=lambda pair: (-pair[1]["updated_at"], pair[0]["audio_id"]))
        chosen_rec, chosen_rev = deferred[0]
        return {
            "audio_id": chosen_rec["audio_id"],
            "transcript_version": chosen_rec["transcript_version"],
            "last_segment_n": chosen_rev["last_segment_n"],
            "last_mark_id": _mark_if_valid(chosen_rec, chosen_rev),
        }

    reviewed = [
        pair for pair in reviewable_entries
        if pair[1] is not None and pair[1]["state"] == "reviewed"
    ]
    if reviewed:
        reviewed.sort(key=lambda pair: (-pair[1]["updated_at"], -pair[0]["audio_id"]))
        chosen_rec, chosen_rev = reviewed[0]
        return {
            "audio_id": chosen_rec["audio_id"],
            "transcript_version": chosen_rec["transcript_version"],
            "last_segment_n": chosen_rev["last_segment_n"],
            "last_mark_id": _mark_if_valid(chosen_rec, chosen_rev),
        }
    return None


def review_summary_for_visits(
    db,
    visit_ids,
    *,
    staff_id,
    allowed=None,
    include_all_staff=False,
    now=None,
) -> dict:
    """閲覧許可内の訪問だけを対象に一括バッチSQLで録音・文字化・確認再開状態を集約する。

    範囲外訪問は結果にも件数にも含めない。本文・原音・患者氏名・私的下書きは返さず、推論も起動しない。
    """
    now_ts = time.time() if now is None else float(now)
    require_actor(db, staff_id)
    if type(include_all_staff) is not bool:
        raise InvalidFields(["include_all_staff"])
    ordered_ids = _normalize_visit_ids(visit_ids)
    if not ordered_ids:
        return {
            "staff_id": staff_id,
            "include_all_staff": include_all_staff,
            "counts": _empty_summary_counts(),
            "by_visit": {},
            "items": [],
        }

    inside_patients = links.in_scope_patient_ids(db, allowed)
    if inside_patients is not None and not inside_patients:
        return {
            "staff_id": staff_id,
            "include_all_staff": include_all_staff,
            "counts": _empty_summary_counts(),
            "by_visit": {},
            "items": [],
        }

    v_marks, v_args = in_values(ordered_ids)
    p_clause, p_args = links.patients_clause(inside_patients, "v.patient_id")
    has_visit_staff = _has_table(db, "visit_staff")

    if include_all_staff:
        visit_rows = db.execute(
            "SELECT v.visit_id,v.patient_id,v.staff_id,v.visit_date,v.start_time,"
            "v.actual_end_next_day,v.status "
            f"FROM visits v WHERE v.visit_id IN ({v_marks}){p_clause}",
            (*v_args, *p_args),
        ).fetchall()
    elif has_visit_staff:
        visit_rows = db.execute(
            "SELECT v.visit_id,v.patient_id,v.staff_id,v.visit_date,v.start_time,"
            "v.actual_end_next_day,v.status "
            f"FROM visits v WHERE v.visit_id IN ({v_marks}){p_clause} "
            "AND (v.staff_id=? OR EXISTS("
            "SELECT 1 FROM visit_staff vs WHERE vs.visit_id=v.visit_id AND vs.staff_id=?"
            "))",
            (*v_args, *p_args, staff_id, staff_id),
        ).fetchall()
    else:
        visit_rows = db.execute(
            "SELECT v.visit_id,v.patient_id,v.staff_id,v.visit_date,v.start_time,"
            "v.actual_end_next_day,v.status "
            f"FROM visits v WHERE v.visit_id IN ({v_marks}){p_clause} AND v.staff_id=?",
            (*v_args, *p_args, staff_id),
        ).fetchall()

    if not visit_rows:
        return {
            "staff_id": staff_id,
            "include_all_staff": include_all_staff,
            "counts": _empty_summary_counts(),
            "by_visit": {},
            "items": [],
        }

    visit_map = {row["visit_id"]: dict(row) for row in visit_rows}
    visible_visit_ids = [vid for vid in ordered_ids if vid in visit_map]
    vis_marks, vis_args = in_values(visible_visit_ids)

    # 同日再訪の判定（バッチ1回）: 許可範囲内で同一患者・同一日付の非取消訪問が2件以上あるか。
    visible_patient_ids = sorted({visit_map[vid]["patient_id"] for vid in visible_visit_ids})
    visible_dates = sorted({visit_map[vid]["visit_date"] for vid in visible_visit_ids})
    vp_marks, vp_args = in_values(visible_patient_ids)
    vd_marks, vd_args = in_values(visible_dates)
    same_day_counts = {
        (row["patient_id"], row["visit_date"]): row["cnt"]
        for row in db.execute(
            "SELECT patient_id,visit_date,count(*) AS cnt FROM visits "
            f"WHERE patient_id IN ({vp_marks}) AND visit_date IN ({vd_marks}) AND status<>'cancelled' "
            "GROUP BY patient_id,visit_date",
            (*vp_args, *vd_args),
        ).fetchall()
    }

    # 同行職員の担当判定（include_all_staff=True でも assigned_to_self を正確に返すため一括取得）。
    companion_visits: set[int] = set()
    if has_visit_staff:
        companion_visits = {
            row["visit_id"]
            for row in db.execute(
                f"SELECT visit_id FROM visit_staff WHERE staff_id=? AND visit_id IN ({vis_marks})",
                (staff_id, *vis_args),
            ).fetchall()
        }

    # 録音・文字版・ジョブを一括バッチ取得。
    has_jobs = _has_table(db, "visit_transcript_jobs")
    if has_jobs:
        audio_rows = db.execute(
            "SELECT a.audio_id,a.visit_id,a.patient_id,a.consent_id,a.state AS audio_state,"
            "a.samples,a.has_gap,a.created_at,a.updated_at,a.delete_after,"
            "a.record_confirmed_at,a.deleted_at,a.purged_at,"
            "t.version AS transcript_version,t.state AS transcript_state,t.segment_count,"
            "j.stage AS job_stage,j.deferred_reason AS job_deferred_reason "
            "FROM visit_audio a "
            "LEFT JOIN visit_transcripts t ON t.audio_id=a.audio_id "
            "LEFT JOIN visit_transcript_jobs j ON j.audio_id=a.audio_id "
            f"WHERE a.visit_id IN ({vis_marks}) "
            "ORDER BY a.visit_id, a.audio_id",
            vis_args,
        ).fetchall()
    else:
        audio_rows = db.execute(
            "SELECT a.audio_id,a.visit_id,a.patient_id,a.consent_id,a.state AS audio_state,"
            "a.samples,a.has_gap,a.created_at,a.updated_at,a.delete_after,"
            "a.record_confirmed_at,a.deleted_at,a.purged_at,"
            "t.version AS transcript_version,t.state AS transcript_state,t.segment_count,"
            "NULL AS job_stage,NULL AS job_deferred_reason "
            "FROM visit_audio a "
            "LEFT JOIN visit_transcripts t ON t.audio_id=a.audio_id "
            f"WHERE a.visit_id IN ({vis_marks}) "
            "ORDER BY a.visit_id, a.audio_id",
            vis_args,
        ).fetchall()

    # 印の保持条件（同意・拒否・復元保留）をバッチ1回ずつで一括取得（N+1 回避）。
    restored_hold = audio.restored(db)
    refused_visits = (
        {
            row["visit_id"]
            for row in db.execute(
                f"SELECT DISTINCT visit_id FROM visit_audio_refusals WHERE visit_id IN ({vis_marks})",
                vis_args,
            ).fetchall()
        }
        if _has_table(db, "visit_audio_refusals")
        else set()
    )
    active_consents: dict[int, int] = {}
    if _has_table(db, "audio_consents"):
        for row in db.execute(
            "SELECT c.patient_id,c.consent_id,c.recording FROM audio_consents c "
            "JOIN (SELECT patient_id,max(version) AS max_ver FROM audio_consents "
            f"WHERE patient_id IN ({vp_marks}) GROUP BY patient_id) m "
            "ON m.patient_id=c.patient_id AND m.max_ver=c.version",
            vp_args,
        ).fetchall():
            if row["recording"] == "agreed":
                active_consents[row["patient_id"]] = row["consent_id"]

    audios_by_visit: dict[int, list[dict]] = {vid: [] for vid in visible_visit_ids}
    for row in audio_rows:
        vid = row["visit_id"]
        if vid in audios_by_visit and row["patient_id"] == visit_map[vid]["patient_id"]:
            audios_by_visit[vid].append(dict(row))

    # 職員ごとの確認状態を一括バッチ取得。
    reviews_by_key: dict[tuple[int, int], dict] = {}
    if _has_table(db, "visit_transcript_reviews"):
        for row in db.execute(
            f"SELECT {_REVIEW_COLUMNS} FROM visit_transcript_reviews "
            f"WHERE staff_id=? AND visit_id IN ({vis_marks})",
            (staff_id, *vis_args),
        ).fetchall():
            reviews_by_key[(row["audio_id"], row["transcript_version"])] = dict(row)

    # 印の件数を一括バッチ取得。
    mark_counts_by_audio: dict[int, int] = {}
    if _has_table(db, "visit_audio_marks"):
        for row in db.execute(
            f"SELECT audio_id,count(*) AS cnt FROM visit_audio_marks "
            f"WHERE visit_id IN ({vis_marks}) GROUP BY audio_id",
            vis_args,
        ).fetchall():
            mark_counts_by_audio[row["audio_id"]] = int(row["cnt"])

    counts = _empty_summary_counts()
    by_visit: dict[int, dict] = {}
    items: list[dict] = []

    for vid in visible_visit_ids:
        visit = visit_map[vid]
        all_recs = audios_by_visit[vid]

        confirmed_timestamps = [
            rec["record_confirmed_at"] for rec in all_recs if rec["record_confirmed_at"] is not None
        ]
        record_confirmed = bool(confirmed_timestamps)
        record_confirmed_at = max(confirmed_timestamps) if confirmed_timestamps else None

        crosses_midnight = bool(visit["actual_end_next_day"])
        processing_n = 0
        ready_unreviewed_n = 0
        failed_n = 0
        deferred_n = 0
        reviewed_n = 0
        unused_n = 0
        offsite_n = 0
        has_gap = False
        listed_count = 0
        mark_count = 0
        reviewable_entries: list[tuple[dict, dict | None]] = []

        for rec in all_recs:
            created_day = _jst_date(rec["created_at"])
            updated_day = _jst_date(rec["updated_at"])
            if created_day != visit["visit_date"] or updated_day != created_day:
                crosses_midnight = True

            sound_kept = (
                rec["audio_state"] != "deleted"
                and rec["deleted_at"] is None
                and rec["delete_after"] > now_ts
            )
            marks_alive = (
                sound_kept
                and not restored_hold
                and vid not in refused_visits
                and active_consents.get(visit["patient_id"]) == rec.get("consent_id")
            )
            rec = dict(rec)
            rec["_marks_alive"] = marks_alive
            live_recording = (
                rec["audio_state"] == "recording"
                and sound_kept
                and (now_ts - rec["updated_at"] <= audio.IDLE_SECONDS)
            )
            if live_recording:
                eff_state = "recording"
            else:
                eff_state = rec["transcript_state"] or "unprocessed"

            if eff_state not in _LISTED_TRANSCRIPT_STATES and not sound_kept:
                continue

            listed_count += 1
            if marks_alive:
                mark_count += mark_counts_by_audio.get(rec["audio_id"], 0)
            rec_gap = bool(rec["has_gap"]) or (
                rec["audio_state"] == "recording" and sound_kept and not live_recording
            )
            if rec_gap:
                has_gap = True

            if eff_state in ("recording", "queued", "running", "unprocessed"):
                processing_n += 1
            elif eff_state == "failed":
                failed_n += 1
            elif eff_state == "offsite_excluded":
                offsite_n += 1
            elif eff_state in ("ready", "silent"):
                rev = reviews_by_key.get((rec["audio_id"], rec["transcript_version"]))
                reviewable_entries.append((rec, rev))
                rev_state = rev["state"] if rev is not None else "unreviewed"
                if rev_state == "unreviewed":
                    ready_unreviewed_n += 1
                elif rev_state == "deferred":
                    deferred_n += 1
                elif rev_state == "reviewed":
                    reviewed_n += 1
                elif rev_state == "unused":
                    unused_n += 1

        processing = processing_n > 0
        ready_unreviewed = ready_unreviewed_n > 0
        failed = failed_n > 0
        deferred = deferred_n > 0
        reviewed = (
            reviewed_n > 0
            and not ready_unreviewed
            and not deferred
            and not processing
            and not failed
        )
        unused = (
            unused_n > 0
            and not ready_unreviewed
            and not deferred
            and not processing
            and not failed
            and reviewed_n == 0
        )

        if ready_unreviewed:
            primary_state = "ready_unreviewed"
        elif deferred:
            primary_state = "deferred"
        elif processing:
            primary_state = "processing"
        elif failed:
            primary_state = "failed"
        elif reviewed:
            primary_state = "reviewed"
        elif unused:
            primary_state = "unused"
        elif offsite_n > 0:
            primary_state = "offsite_excluded"
        else:
            primary_state = "none"

        resume_target = _select_resume_target(reviewable_entries)
        review_version = 0
        if resume_target is not None:
            target_rev = reviews_by_key.get(
                (resume_target["audio_id"], resume_target["transcript_version"])
            )
            if target_rev is not None:
                review_version = int(target_rev["version"])
            resume_target["review_version"] = review_version

        summary_item = {
            "visit_id": vid,
            "patient_id": visit["patient_id"],
            "staff_id": visit["staff_id"],
            "visit_date": visit["visit_date"],
            "start_time": visit["start_time"],
            "visit_status": visit["status"],
            "assigned_to_self": visit["staff_id"] == staff_id or vid in companion_visits,
            "state": primary_state,
            "processing": processing,
            "ready_unreviewed": ready_unreviewed,
            "has_gap": has_gap,
            "failed": failed,
            "deferred": deferred,
            "reviewed": reviewed,
            "unused": unused,
            "recording_count": listed_count,
            "multiple_recordings": listed_count > 1,
            "same_day_revisit": same_day_counts.get((visit["patient_id"], visit["visit_date"]), 0) > 1,
            "crosses_midnight": crosses_midnight,
            "record_confirmed": record_confirmed,
            "record_confirmed_at": record_confirmed_at,
            "mark_count": mark_count,
            "review_version": review_version,
            "segment_counts": {
                "processing": processing_n,
                "ready_unreviewed": ready_unreviewed_n,
                "failed": failed_n,
                "deferred": deferred_n,
                "reviewed": reviewed_n,
                "unused": unused_n,
                "offsite_excluded": offsite_n,
            },
            "resume_target": resume_target,
        }

        by_visit[vid] = summary_item
        items.append(summary_item)

        counts["visits"] += 1
        if listed_count > 0:
            counts["with_recordings"] += 1
        if processing:
            counts["processing"] += 1
        if ready_unreviewed:
            counts["ready_unreviewed"] += 1
        if has_gap:
            counts["has_gap"] += 1
        if failed:
            counts["failed"] += 1
        if deferred:
            counts["deferred"] += 1
        if reviewed:
            counts["reviewed"] += 1
        if unused:
            counts["unused"] += 1
        if record_confirmed:
            counts["record_confirmed"] += 1

    return {
        "staff_id": staff_id,
        "include_all_staff": include_all_staff,
        "counts": counts,
        "by_visit": by_visit,
        "items": items,
    }


def set_review_state_tx(
    db,
    *,
    staff_id,
    patient_id,
    visit_id,
    audio_id,
    transcript_version,
    state,
    last_segment_n=None,
    last_mark_id=None,
    expected_version=None,
    actor_context,
    allowed=None,
    now=None,
) -> dict:
    """楽観ロック・患者範囲・サインイン・文字版一致を検証して確認再開状態を保存・更新する。

    確定済み訪問記録や録音本体の状態は一切変更しない。
    """
    if not db.in_transaction:
        raise RuntimeError("transcript review write outside transaction")
    now_ts = time.time() if now is None else float(now)
    require_actor(db, staff_id)

    _require_visit_and_patient(db, visit_id, patient_id, allowed)
    _require_signed_in(db, actor_context, now_ts)
    if actor_context.get("staff_id") != staff_id:
        raise ValueError("auth_required")

    bad = []
    if not positive(audio_id):
        bad.append("audio_id")
    if not positive(transcript_version):
        bad.append("transcript_version")
    if not isinstance(state, str) or state not in REVIEW_STATES:
        bad.append("state")
    if last_segment_n is not None and (not _is_int(last_segment_n) or last_segment_n < 0):
        bad.append("last_segment_n")
    if last_mark_id is not None and not positive(last_mark_id):
        bad.append("last_mark_id")
    if bad:
        raise InvalidFields(bad)

    _require_audio_for_visit(db, visit_id, patient_id, audio_id)

    t_row = db.execute(
        "SELECT version,state,segment_count FROM visit_transcripts WHERE audio_id=? AND version=?",
        (audio_id, transcript_version),
    ).fetchone()
    if t_row is None or t_row["state"] not in ("ready", "silent"):
        raise ValueError("not_found")

    if last_segment_n is not None:
        seg = db.execute(
            "SELECT 1 FROM visit_transcript_segments WHERE audio_id=? AND n=?",
            (audio_id, last_segment_n),
        ).fetchone()
        if seg is None:
            raise InvalidFields(["last_segment_n"])

    if last_mark_id is not None:
        mark = db.execute(
            "SELECT 1 FROM visit_audio_marks "
            "WHERE mark_id=? AND audio_id=? AND visit_id=? AND patient_id=?",
            (last_mark_id, audio_id, visit_id, patient_id),
        ).fetchone()
        if mark is None:
            raise InvalidFields(["last_mark_id"])

    existing = db.execute(
        f"SELECT {_REVIEW_COLUMNS} FROM visit_transcript_reviews "
        "WHERE staff_id=? AND audio_id=? AND transcript_version=?",
        (staff_id, audio_id, transcript_version),
    ).fetchone()

    if existing is None:
        if expected_version is not None and (not _is_int(expected_version) or expected_version != 0):
            raise Conflict("version_conflict")
        review_id = db.execute(
            "INSERT INTO visit_transcript_reviews("
            "staff_id,patient_id,visit_id,audio_id,transcript_version,"
            "state,last_segment_n,last_mark_id,version,created_at,updated_at"
            ") VALUES(?,?,?,?,?,?,?,?,1,?,?)",
            (
                staff_id,
                patient_id,
                visit_id,
                audio_id,
                transcript_version,
                state,
                last_segment_n,
                last_mark_id,
                now_ts,
                now_ts,
            ),
        ).lastrowid
        after_meta = {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "state": state,
            "last_segment_n": last_segment_n,
            "last_mark_id": last_mark_id,
            "version": 1,
        }
        audit(db, staff_id, "audio.review.save", review_id, None, after_meta)
    else:
        if not _is_int(expected_version) or expected_version != existing["version"]:
            raise Conflict("version_conflict")
        changed = db.execute(
            "UPDATE visit_transcript_reviews "
            "SET state=?,last_segment_n=?,last_mark_id=?,version=version+1,updated_at=? "
            "WHERE review_id=? AND version=?",
            (
                state,
                last_segment_n,
                last_mark_id,
                now_ts,
                existing["review_id"],
                expected_version,
            ),
        ).rowcount
        if changed != 1:
            raise Conflict("version_conflict")
        review_id = existing["review_id"]
        before_meta = {
            "patient_id": existing["patient_id"],
            "visit_id": existing["visit_id"],
            "audio_id": existing["audio_id"],
            "transcript_version": existing["transcript_version"],
            "state": existing["state"],
            "last_segment_n": existing["last_segment_n"],
            "last_mark_id": existing["last_mark_id"],
            "version": existing["version"],
        }
        after_meta = {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "state": state,
            "last_segment_n": last_segment_n,
            "last_mark_id": last_mark_id,
            "version": existing["version"] + 1,
        }
        audit(db, staff_id, "audio.review.save", review_id, before_meta, after_meta)

    saved = db.execute(
        f"SELECT {_REVIEW_COLUMNS} FROM visit_transcript_reviews WHERE review_id=?",
        (review_id,),
    ).fetchone()
    return dict(saved)
