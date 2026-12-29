"""訪問会話の使い道分離・異なる申告の並列比較・残薬申告の処方照合・夜間頓用時系列照合を行う。"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import date, timedelta
import json
import re
import time
import unicodedata

import homecare_audio as audio
from homecare_auth import require_level
import homecare_links as links
from homecare_records import (
    InvalidFields,
    calendar_date,
    qualifications,
    record_id,
    require_actor,
    require_same_version,
    text_field,
    unknown_fields,
)
from homecare_store import Conflict, audit, read_snapshot, transaction
from homecare_visits import CARE_VISITS
from mcs_util import positive
import pharmacy_hearing_origins as origins
import pharmacy_hearings as hearings
import pharmacy_home_observations as home_observations
import pharmacy_prescriptions as prescriptions
import pharmacy_residuals as residuals
from pharmacy_staff import PHARMACIST, require_pharmacist
import pharmacy_transcript_sources as transcript_sources
from snapshot_access import table_exists

USAGE_CATEGORIES = ("wish", "family_report", "schedule_change", "observation", "other")
CLAIM_DECISIONS = ("different_claim", "same_event", "separate_event", "deferred")
NIGHT_CATEGORIES = ("order", "preparation", "usage_report", "symptom", "evaluation")
NIGHT_LINK_STATES = ("linked", "repost", "deferred", "unlinked")
TIME_CERTAINTIES = ("exact", "approximate", "unknown")

_CLINICAL_ONLY_PURPOSES = frozenset({"doctor", "care_manager", "plan", "organize"})
_CERTAINTIES = ("direct", "reported", "unknown")
_OP_MIN = 8
_OP_MAX = 80
_MAX_BATCH_SELECTIONS = 50
_HEX32 = re.compile(r"^[0-9a-f]{32}$")

# VA42 曖昧性検出パターン（薬効・投与可否・残数自動計算には一切使わず、人の確認要否のみを判定する）。
_PACK_UNIT_RE = re.compile(r"(?:[0-9０-９一二三四五六七八九十半数何]+)\s*包|一包化|分包")
_ONE_PACK_RE = re.compile(r"一包化|分包|パック")
_MIXING_RE = re.compile(r"混合|混ぜ|混和|合剤")
_PRN_RE = re.compile(r"頓用|頓服|痛い時|眠れない時|不眠時|発熱時|必要時")
_OLD_BAG_OR_RESERVE_RE = re.compile(r"旧袋|古い袋|前の袋|以前の袋|予備|ストック|別袋|別の袋|昔の薬|余り袋")
_FAMILY_MANAGED_RE = re.compile(r"家族管理|家族が管理|家族が保管|家族保管|娘が|息子が|嫁が|夫が|妻が|ヘルパーが預|預けて")
_STORAGE_UNKNOWN_RE = re.compile(r"未確認|不明|わからない|分からない|どこか|見当たらない|棚の奥|引き出し")
_STRENGTH_SUFFIX_RE = re.compile(
    r"(?:[\s　]*[0-9]+(?:\.[0-9]+)?\s*(?:mg|mcg|μg|ug|g|ml|mL|L|%|％|単位|IU|錠|包|カプセル|枚|本|袋|滴|回))+[\s　]*$"
    r"|[\s　]+[0-9]+(?:\.[0-9]+)?$"
)
_NIGHT_TIME_RE = re.compile(r"(?:(午前|午後|深夜|夜間|夜|未明|夕方|朝)\s*の?\s*)?([0-9０-９]{1,2})\s*(?:[:：時])\s*(?:([0-9０-９]{1,2})分?|(半)(?![錠包量分日]))?")


def _is_int(value) -> bool:
    return type(value) is int


def _is_nonneg_int(value) -> bool:
    return type(value) is int and value >= 0


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _clean_text(value, field: str, limit: int, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise InvalidFields([field])
    cleaned = value.strip()
    if len(cleaned) > limit or _has_control(cleaned):
        raise InvalidFields([field])
    if required and not cleaned:
        raise InvalidFields([field])
    return cleaned


def _validate_operation_id(operation_id) -> str:
    if (
        not isinstance(operation_id, str)
        or not (_OP_MIN <= len(operation_id) <= _OP_MAX)
        or operation_id != operation_id.strip()
        or _has_control(operation_id)
    ):
        raise InvalidFields(["operation_id"])
    return operation_id


def _session_valid(db, actor_context, now: float) -> bool:
    if not isinstance(actor_context, dict):
        return False
    if audio.caller_blocker(db, actor_context) is not None:
        return False
    tag = actor_context.get("session_tag")
    if tag is not None and (not isinstance(tag, str) or not _HEX32.fullmatch(tag)):
        return False
    session_id = actor_context.get("session_id")
    if session_id is not None:
        if not positive(session_id) or not table_exists(db, "staff_sessions"):
            return False
        row = db.execute(
            "SELECT 1 FROM staff_sessions WHERE rowid=? AND staff_id=? "
            "AND revoked_at IS NULL AND expires_at>? AND (idle_deadline IS NULL OR idle_deadline>?)",
            (session_id, actor_context.get("staff_id"), now, now),
        ).fetchone()
        if row is None:
            return False
    return True


def _require_signed_in_actor(db, actor_context, *, actor: int | None = None, now: float | None = None) -> tuple[int, bool]:
    now_val = time.time() if now is None else float(now)
    if not isinstance(actor_context, dict):
        raise ValueError("auth_required")
    blocker = audio.caller_blocker(db, actor_context)
    if blocker is not None:
        raise ValueError(blocker)
    if not _session_valid(db, actor_context, now_val):
        raise ValueError("auth_required")
    staff_id = actor_context.get("staff_id")
    if not positive(staff_id):
        raise ValueError("actor_required")
    if actor is not None and actor != staff_id:
        raise ValueError("actor_required")
    require_actor(db, staff_id)
    roles = qualifications(db, staff_id)
    if not roles:
        raise ValueError("not_qualified")
    return staff_id, PHARMACIST in roles


def _require_pharmacy_visit(db, patient_id: int, visit_id: int, allowed) -> dict:
    if not positive(patient_id):
        raise InvalidFields(["patient_id"])
    if not positive(visit_id):
        raise InvalidFields(["visit_id"])
    links.require_patient_scope(db, patient_id, allowed)
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, allowed)
    row = db.execute(
        f"SELECT visit_id,patient_id,visit_date,start_time,status,version,kind FROM {CARE_VISITS} "
        "WHERE patient_id=? AND visit_id=? AND kind GLOB 'pharmacy.*'",
        (patient_id, visit_id),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["status"] == "cancelled":
        raise ValueError("visit_cancelled")
    return dict(row)


def _normalize_unique_fact_ids(fact_ids, *, min_count: int) -> list[int]:
    if not isinstance(fact_ids, (list, tuple)):
        raise InvalidFields(["fact_ids"])
    seen: set[int] = set()
    ordered: list[int] = []
    for raw in fact_ids:
        if not positive(raw):
            raise InvalidFields(["fact_ids"])
        if raw not in seen:
            seen.add(raw)
            ordered.append(raw)
    if len(ordered) < min_count or len(ordered) > 100:
        raise InvalidFields(["fact_ids"])
    return ordered


def _load_transcript_segment(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    correction_version: int | None,
    actor_context: dict,
    allowed,
) -> dict:
    """発言本文・確認版・指紋を 3C 契約（またはローカルフォールバック）から解決する。"""
    if (
        not positive(audio_id)
        or not positive(transcript_version)
        or not _is_nonneg_int(segment_n)
        or (correction_version is not None and not _is_nonneg_int(correction_version))
    ):
        raise InvalidFields(["audio_id", "transcript_version", "segment_n"])
    curation = transcript_sources._resolve_curation_module()
    if curation is not None:
        view = curation.confirmed_segment_view(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            audio_id=audio_id,
            transcript_version=transcript_version,
            segment_n=segment_n,
            correction_version=correction_version,
            actor_context=actor_context,
            allowed=allowed,
        )
        cv = view["correction_version"]
        body = view["confirmed_text"]
        field = transcript_sources.format_transcript_field(segment_n, cv)
        digest = transcript_sources.transcript_source_digest(audio_id, transcript_version, segment_n, cv, body)
        return {
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "segment_n": segment_n,
            "correction_version": cv,
            "field": field,
            "body": body,
            "raw_text": view["raw_text"],
            "position_map": view["position_map"],
            "source_digest": digest,
            "is_corrected": bool(view["is_corrected"]),
            "has_gap": bool(view["has_gap"]),
            "playable": bool(view["playable"]),
            "recorded_at": view["recorded_at"],
        }

    if correction_version not in (None, 0):
        raise ValueError("not_found")
    row = db.execute(
        "SELECT a.audio_id,a.visit_id,a.patient_id,a.created_at,a.has_gap,a.state,a.samples,"
        "a.delete_after,a.deleted_at,a.purged_at,a.consent_id,"
        "t.version AS transcript_version,t.state AS transcript_state,s.text AS body "
        "FROM visit_audio a "
        "JOIN visit_transcripts t ON t.audio_id=a.audio_id "
        "JOIN visit_transcript_segments s ON s.audio_id=a.audio_id AND s.n=? "
        "WHERE a.audio_id=? AND a.visit_id=? AND a.patient_id=?",
        (segment_n, audio_id, visit_id, patient_id),
    ).fetchone()
    if row is None or row["transcript_version"] != transcript_version:
        raise ValueError("not_found")
    if row["transcript_state"] != "ready":
        raise Conflict("audio_not_allowed")
    body = row["body"]
    field = transcript_sources.format_transcript_field(segment_n, 0)
    digest = transcript_sources.transcript_source_digest(audio_id, transcript_version, segment_n, 0, body)
    return {
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": 0,
        "field": field,
        "body": body,
        "raw_text": body,
        "source_digest": digest,
        "is_corrected": False,
        "has_gap": bool(row["has_gap"]),
        "playable": audio.playable(db, row),
        "recorded_at": row["created_at"],
    }


def _speaker_hint_for_span(effective_spans: list[dict], position_map: list[dict], start: int, end: int) -> dict:
    """確認済み話者役割のみを5区分へ変換して補助ヒントとして返す。匿名話者番号は一切返さない。

    選択範囲は確認文の位置、話者の範囲は認識原文の位置なので、原文の位置へ直して重なりを調べる。
    話者を確認していない部分に掛かるときは、範囲全体を不明とする。
    """
    curation = transcript_sources._resolve_curation_module()
    if curation is None or not effective_spans:
        return {"speaker": "unknown", "speaker_name": "", "certainty_hint": "unknown", "role_confirmed": False}
    raw_range = curation.raw_range_of_confirmed(position_map, start, end)
    overlapping = [
        sp for sp in effective_spans
        if raw_range is not None and sp["char_start"] < raw_range[1] and sp["char_end"] > raw_range[0]
    ]
    roles = {sp["role"] for sp in overlapping}
    if len(roles) != 1 or roles & {"unknown", "cleared"}:
        return {"speaker": "unknown", "speaker_name": "", "certainty_hint": "unknown", "role_confirmed": False}
    role = next(iter(roles))
    own_flags = {bool(sp.get("is_own_staff")) for sp in overlapping}
    is_own = len(own_flags) == 1 and next(iter(own_flags))
    try:
        group = curation.canonical_person_group(role, is_own_staff=is_own)
    except ValueError:
        return {"speaker": "unknown", "speaker_name": "", "certainty_hint": "unknown", "role_confirmed": False}
    display_names = {
        (sp.get("display_name") or "").strip()
        for sp in overlapping
        if (sp.get("display_name") or "").strip()
    }
    name = next(iter(display_names)) if len(display_names) == 1 else ""
    if name:
        try:
            transcript_sources.validate_hearing_speaker_not_anonymous(group, name)
        except ValueError:
            name = ""
    certainties = {sp.get("certainty") for sp in overlapping if sp.get("certainty") in _CERTAINTIES}
    certainty_hint = next(iter(certainties)) if len(certainties) == 1 else "unknown"
    return {
        "speaker": group,
        "speaker_name": name,
        "certainty_hint": certainty_hint,
        "role_confirmed": True,
    }


def _resolve_live_fact(db, *, patient_id: int, fact_id: int, actor_context: dict, allowed) -> dict:
    """聞き取り事実1件の生存・権限・出典整合を検証して返す。閲覧不可・撤回・版不一致時は ok=False。"""
    if not positive(fact_id):
        return {"ok": False, "reason": "invalid_fields", "fact_id": fact_id}
    row = db.execute(
        f"SELECT f.*,s.name AS author,v.visit_date AS current_date_of_visit,v.status AS visit_status,"
        "next.fact_id AS replaced_by "
        f"FROM pharmacy_hearing_facts f "
        f"JOIN {CARE_VISITS} v ON v.patient_id=f.patient_id AND v.visit_id=f.visit_id "
        "JOIN staff s ON s.staff_id=f.actor "
        "LEFT JOIN pharmacy_hearing_facts next ON next.supersedes=f.fact_id "
        "WHERE f.fact_id=? AND f.patient_id=?",
        (fact_id, patient_id),
    ).fetchone()
    if row is None:
        return {"ok": False, "reason": "not_found", "fact_id": fact_id}
    item = dict(row)
    if item["visit_status"] == "cancelled":
        return {"ok": False, "reason": "visit_cancelled", "fact_id": fact_id}
    if item["withdrawn"]:
        return {"ok": False, "reason": "withdrawn", "fact_id": fact_id}
    if item["replaced_by"] is not None:
        return {"ok": False, "reason": "superseded", "fact_id": fact_id}
    if item["visit_date"] != item["current_date_of_visit"]:
        return {"ok": False, "reason": "visit_date_changed", "fact_id": fact_id}

    item.pop("identity_key", None)
    item["purposes"] = json.loads(item["purposes"])

    if item["source_kind"] == "transcript":
        try:
            segment_n, correction_version = transcript_sources.parse_transcript_field(item["field"])
        except ValueError:
            return {"ok": False, "reason": "invalid_field", "fact_id": fact_id}
        resolved = transcript_sources.resolve_hearing_transcript_source(
            db,
            patient_id=patient_id,
            visit_id=item["visit_id"],
            audio_id=item["source_id"],
            transcript_version=item["source_version"],
            segment_n=segment_n,
            correction_version=correction_version,
            start=item["start"],
            end=item["end"],
            digest=item["source_digest"],
            actor_context=actor_context,
            allowed=allowed,
        )
        if not resolved["ok"] or resolved["stale"]:
            return {
                "ok": False,
                "reason": resolved.get("reason") or "source_unavailable",
                "fact_id": fact_id,
            }
        item.update(
            quote=resolved["quote"],
            recorded_at=resolved["recorded_at"],
            is_corrected=resolved["is_corrected"],
            has_gap=resolved["has_gap"],
            playable=resolved["playable"],
            segment_n=segment_n,
            correction_version=correction_version,
        )
        return {"ok": True, "reason": None, "fact": item}

    try:
        live = hearings.live_fact(db, patient_id, fact_id)
    except Conflict:
        return {"ok": False, "reason": "source_unavailable", "fact_id": fact_id}
    live.update(is_corrected=False, has_gap=False, playable=False, segment_n=None, correction_version=None)
    return {"ok": True, "reason": None, "fact": live}


# ---- VA40 (#1699): 発言から希望/家族報告/予定の分離と冪等バッチ保存 ----

def prepare_transcript_usage_context(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    selections,
    actor_context,
    allowed,
) -> dict:
    """選択発言から役割・対象・直接/伝聞・発生日・適用期間・既存重複採用を整理して返す。

    未確認項目は空欄のまま保持し、録音時刻を服薬時刻・発生日に流用しない。
    本人希望や支援変更の選択だけで担当者・生活ルール・状態を自動上書きしない。
    """
    with nullcontext() if db.in_transaction else read_snapshot(db):
        _actor, clinical = _require_signed_in_actor(db, actor_context)
        visit = _require_pharmacy_visit(db, patient_id, visit_id, allowed)
        if not isinstance(selections, (list, tuple)) or not 1 <= len(selections) <= _MAX_BATCH_SELECTIONS:
            raise InvalidFields(["selections"])

        default_seg = _load_transcript_segment(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            audio_id=audio_id,
            transcript_version=transcript_version,
            segment_n=segment_n,
            correction_version=None,
            actor_context=actor_context,
            allowed=allowed,
        )

        effective_spans: list[dict] = []
        curation = transcript_sources._resolve_curation_module()
        if curation is not None:
            try:
                sp_info = curation.effective_speakers_for_segments(
                    db,
                    patient_id=patient_id,
                    visit_id=visit_id,
                    audio_id=audio_id,
                    transcript_version=transcript_version,
                    segment_ns=[segment_n],
                    actor_context=actor_context,
                    allowed=allowed,
                )
                for entry in sp_info.get("segments") or ():
                    if entry.get("segment_n") == segment_n:
                        effective_spans = entry.get("spans") or []
                        break
            except (ValueError, Conflict):
                effective_spans = []

        seg_cache: dict[int, dict] = {default_seg["correction_version"]: default_seg}
        allowed_kinds = list(hearings.KINDS) if clinical else [k for k in hearings.KINDS if k != "assessment"]
        allowed_purposes = (
            list(hearings.PURPOSES)
            if clinical
            else [p for p in hearings.PURPOSES if p not in _CLINICAL_ONLY_PURPOSES]
        )

        prepared_items = []
        for idx, raw_sel in enumerate(selections):
            if not isinstance(raw_sel, dict):
                raise InvalidFields(["selections"])
            bad = unknown_fields(
                raw_sel,
                (
                    "start",
                    "end",
                    "correction_version",
                    "usage_category",
                    "speaker",
                    "speaker_name",
                    "subject",
                    "subject_name",
                    "kind",
                    "certainty",
                    "observed_on",
                    "starts_on",
                    "ends_on",
                    "purposes",
                ),
            )
            if bad:
                raise InvalidFields(bad)

            cv = raw_sel.get("correction_version")
            if cv is None:
                seg = default_seg
            else:
                if not _is_nonneg_int(cv):
                    raise InvalidFields(["correction_version"])
                if cv not in seg_cache:
                    seg_cache[cv] = _load_transcript_segment(
                        db,
                        patient_id=patient_id,
                        visit_id=visit_id,
                        audio_id=audio_id,
                        transcript_version=transcript_version,
                        segment_n=segment_n,
                        correction_version=cv,
                        actor_context=actor_context,
                        allowed=allowed,
                    )
                seg = seg_cache[cv]

            start = raw_sel.get("start")
            end = raw_sel.get("end")
            body = seg["body"]
            if not _is_nonneg_int(start) or not _is_int(end) or not (0 <= start < end <= len(body)):
                raise InvalidFields(["start", "end"])
            quote = body[start:end]
            if not quote.strip():
                raise InvalidFields(["start", "end"])

            hint = _speaker_hint_for_span(effective_spans, seg.get("position_map") or [], start, end)
            speaker = raw_sel.get("speaker")
            if speaker is None:
                speaker = hint["speaker"]
            speaker_name = raw_sel.get("speaker_name")
            if speaker_name is None:
                speaker_name = hint["speaker_name"]
            subject = raw_sel.get("subject", "unknown")
            subject_name = raw_sel.get("subject_name", "")
            transcript_sources.validate_hearing_speaker_not_anonymous(
                speaker, speaker_name, subject=subject, subject_name=subject_name
            )

            kind = raw_sel.get("kind", "statement")
            if kind not in hearings.KINDS:
                raise InvalidFields(["kind"])
            certainty = raw_sel.get("certainty")
            if certainty is None:
                certainty = "unknown"
            if certainty not in _CERTAINTIES:
                raise InvalidFields(["certainty"])

            usage_category = raw_sel.get("usage_category", "other")
            if usage_category not in USAGE_CATEGORIES:
                raise InvalidFields(["usage_category"])

            observed_on = raw_sel.get("observed_on", "")
            starts_on = raw_sel.get("starts_on", "")
            ends_on = raw_sel.get("ends_on", "")
            for day_key, day_val in (("observed_on", observed_on), ("starts_on", starts_on), ("ends_on", ends_on)):
                if not isinstance(day_val, str) or (day_val != "" and not calendar_date(day_val)):
                    raise InvalidFields([day_key])
            if starts_on and ends_on and ends_on < starts_on:
                raise InvalidFields(["ends_on"])

            raw_purposes = raw_sel.get("purposes", [])
            if not isinstance(raw_purposes, list) or any(p not in hearings.PURPOSES for p in raw_purposes):
                raise InvalidFields(["purposes"])
            purposes = sorted(set(raw_purposes))

            overlap_rows = db.execute(
                "SELECT f.fact_id,f.version,f.start,f.end,f.speaker,f.speaker_name,f.subject,f.subject_name,"
                "f.kind,f.certainty,f.observed_on,f.starts_on,f.ends_on,f.purposes "
                "FROM pharmacy_hearing_facts f "
                "LEFT JOIN pharmacy_hearing_facts next ON next.supersedes=f.fact_id "
                "WHERE f.patient_id=? AND f.visit_id=? AND f.source_kind='transcript' "
                "AND f.source_id=? AND f.source_version=? AND f.field=? "
                "AND f.withdrawn=0 AND next.fact_id IS NULL AND f.start<? AND f.end>? "
                "ORDER BY f.fact_id",
                (patient_id, visit_id, audio_id, transcript_version, seg["field"], end, start),
            ).fetchall()
            overlaps = []
            for ov in overlap_rows:
                ov_purposes = json.loads(ov["purposes"])
                exact_span = ov["start"] == start and ov["end"] == end
                exact_dup = (
                    exact_span
                    and ov["speaker"] == speaker
                    and (speaker == "patient" or ov["speaker_name"] == speaker_name.strip())
                    and ov["subject"] == subject
                    and (subject == "patient" or ov["subject_name"] == subject_name.strip())
                    and ov["kind"] == kind
                    and ov["certainty"] == certainty
                    and ov["observed_on"] == observed_on
                    and ov["starts_on"] == starts_on
                    and ov["ends_on"] == ends_on
                    and sorted(ov_purposes) == purposes
                )
                overlaps.append({
                    "fact_id": ov["fact_id"],
                    "version": ov["version"],
                    "start": ov["start"],
                    "end": ov["end"],
                    "purposes": ov_purposes,
                    "exact_span": exact_span,
                    "exact_duplicate": exact_dup,
                })

            prepared_items.append({
                "index": idx,
                "source_kind": "transcript",
                "source_id": audio_id,
                "source_version": transcript_version,
                "segment_n": segment_n,
                "correction_version": seg["correction_version"],
                "field": seg["field"],
                "source_digest": seg["source_digest"],
                "start": start,
                "end": end,
                "quote": quote,
                "usage_category": usage_category,
                "speaker": speaker,
                "speaker_name": speaker_name.strip(),
                "subject": subject,
                "subject_name": subject_name.strip(),
                "kind": kind,
                "certainty": certainty,
                "observed_on": observed_on,
                "starts_on": starts_on,
                "ends_on": ends_on,
                "purposes": purposes,
                "speaker_hint": hint,
                "needs_certainty_confirmation": certainty == "unknown",
                "needs_date_confirmation": observed_on == "",
                "recording_time_reused": False,
                "existing_overlaps": overlaps,
                "has_existing_overlap": bool(overlaps),
                "requires_pharmacist": bool(kind == "assessment" or (_CLINICAL_ONLY_PURPOSES & set(purposes))),
            })

        return {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "visit_date": visit["visit_date"],
            "visit_version": visit["version"],
            "audio_id": audio_id,
            "transcript_version": transcript_version,
            "segment_n": segment_n,
            "correction_version": default_seg["correction_version"],
            "field": default_seg["field"],
            "source_digest": default_seg["source_digest"],
            "is_corrected": default_seg["is_corrected"],
            "has_gap": default_seg["has_gap"],
            "playable": default_seg["playable"],
            "recorded_at": default_seg["recorded_at"],
            "clinical_actor": clinical,
            "allowed_kinds": allowed_kinds,
            "allowed_purposes": allowed_purposes,
            "recording_time_reused": False,
            "auto_apply_blocked": True,
            "manual_confirm_required": True,
            "never_auto_overwrite": ("assignee", "life_rule", "wish_status", "patient_status"),
            "items": prepared_items,
        }


def save_transcript_facts_batch_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    expected_visit_version: int,
    selections,
    operation_id: str | None = None,
    actor: int,
    actor_context,
    allowed,
    registry=None,
) -> dict:
    """文字起こし由来の複数事実を同一範囲・同一用途の再送に対し冪等1件で保存する。

    担当者・生活ルール・本人希望状態・残薬・処方を一切自動更新しない。
    """
    if not db.in_transaction:
        raise RuntimeError("transcript facts batch write outside transaction")
    require_level("clinical_draft")
    staff_id, clinical = _require_signed_in_actor(db, actor_context, actor=actor)
    visit = _require_pharmacy_visit(db, patient_id, visit_id, allowed)
    require_same_version(visit, expected_visit_version)
    if operation_id is not None:
        operation_id = _validate_operation_id(operation_id)
    if not isinstance(selections, (list, tuple)) or not 1 <= len(selections) <= _MAX_BATCH_SELECTIONS:
        raise InvalidFields(["selections"])

    fact_ids: list[int] = []
    created_ids: list[int] = []
    reused_ids: list[int] = []

    for raw in selections:
        if not isinstance(raw, dict):
            raise InvalidFields(["selections"])
        bad = unknown_fields(
            raw,
            (
                "audio_id",
                "source_id",
                "transcript_version",
                "source_version",
                "segment_n",
                "correction_version",
                "field",
                "source_digest",
                "start",
                "end",
                "speaker",
                "speaker_name",
                "subject",
                "subject_name",
                "kind",
                "certainty",
                "observed_on",
                "starts_on",
                "ends_on",
                "purposes",
                "supersedes",
                "supplements",
                "expected_version",
                "reason",
            ),
        )
        if bad:
            raise InvalidFields(bad)

        audio_id = raw.get("audio_id", raw.get("source_id"))
        t_ver = raw.get("transcript_version", raw.get("source_version"))
        if "field" in raw and raw["field"] is not None:
            segment_n, correction_version = transcript_sources.parse_transcript_field(raw["field"])
        else:
            segment_n = raw.get("segment_n")
            correction_version = raw.get("correction_version", 0)
            if not _is_nonneg_int(segment_n) or not _is_nonneg_int(correction_version):
                raise InvalidFields(["segment_n", "correction_version"])
        field = transcript_sources.format_transcript_field(segment_n, correction_version)

        start = raw.get("start")
        end = raw.get("end")
        digest = raw.get("source_digest")
        if not positive(audio_id) or not positive(t_ver) or not _is_nonneg_int(start) or not _is_int(end) or end <= start:
            raise InvalidFields(["start", "end"])
        if not isinstance(digest, str) or len(digest) != 64:
            raise InvalidFields(["source_digest"])

        resolved = transcript_sources.resolve_hearing_transcript_source(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            audio_id=audio_id,
            transcript_version=t_ver,
            segment_n=segment_n,
            correction_version=correction_version,
            start=start,
            end=end,
            digest=digest,
            actor_context=actor_context,
            allowed=allowed,
        )
        if not resolved["ok"] or resolved["stale"]:
            raise Conflict("version_conflict")

        speaker = raw.get("speaker")
        subject = raw.get("subject")
        kind = raw.get("kind")
        certainty = raw.get("certainty")
        val_errors: list[str] = []
        if speaker not in hearings.PEOPLE:
            val_errors.append("speaker")
        if subject not in hearings.PEOPLE:
            val_errors.append("subject")
        if kind not in hearings.KINDS:
            val_errors.append("kind")
        if certainty not in _CERTAINTIES:
            val_errors.append("certainty")
        speaker_name = text_field(raw, val_errors, "speaker_name", 60)
        subject_name = text_field(raw, val_errors, "subject_name", 60)
        observed_on = raw.get("observed_on", "")
        starts_on = raw.get("starts_on", "")
        ends_on = raw.get("ends_on", "")
        for key_name, val in (("observed_on", observed_on), ("starts_on", starts_on), ("ends_on", ends_on)):
            if not isinstance(val, str) or (val != "" and not calendar_date(val)):
                val_errors.append(key_name)
        if not val_errors and starts_on and ends_on and ends_on < starts_on:
            val_errors.append("ends_on")
        raw_purposes = raw.get("purposes")
        if not isinstance(raw_purposes, list) or any(p not in hearings.PURPOSES for p in raw_purposes):
            val_errors.append("purposes")
        if val_errors:
            raise InvalidFields(val_errors)

        transcript_sources.validate_hearing_speaker_not_anonymous(
            speaker, speaker_name, subject=subject, subject_name=subject_name
        )

        previous = raw.get("supersedes")
        supplements = raw.get("supplements")
        if previous is not None and supplements is not None:
            raise InvalidFields(["supplements"])
        before = None
        ref = previous if previous is not None else supplements
        if ref is not None:
            rows = hearings._facts(db, patient_id, visit=visit_id, ident=record_id(ref), history=True)
            if not rows or rows[0]["withdrawn"]:
                raise InvalidFields(["id"])
            before = rows[0]
            require_same_version(before, raw.get("expected_version"))
        reason_errors: list[str] = []
        reason = text_field(raw, reason_errors, "reason", 200, required=previous is not None)
        if reason_errors:
            raise InvalidFields(reason_errors)

        purposes_sorted = sorted(set(raw_purposes))
        purposes_json = json.dumps(purposes_sorted)
        needs_pharmacist = bool(
            (previous is not None and before["actor"] != staff_id)
            or kind == "assessment"
            or (_CLINICAL_ONLY_PURPOSES & set(purposes_sorted))
            or (
                before is not None
                and (
                    before["kind"] == "assessment"
                    or bool(_CLINICAL_ONLY_PURPOSES & set(json.loads(before["purposes"])))
                )
            )
        )
        if needs_pharmacist:
            if registry is not None:
                require_pharmacist(db, staff_id, registry)
            elif not clinical:
                raise ValueError("pharmacist_required")

        data = {
            "source_kind": "transcript",
            "source_id": audio_id,
            "source_version": t_ver,
            "field": field,
            "source_digest": resolved["source_digest"],
            "start": start,
            "end": end,
            "speaker": speaker,
            "speaker_name": speaker_name,
            "subject": subject,
            "subject_name": subject_name,
            "kind": kind,
            "certainty": certainty,
            "observed_on": observed_on,
            "starts_on": starts_on,
            "ends_on": ends_on,
            "purposes": purposes_json,
            "patient_id": patient_id,
            "visit_id": visit_id,
            "visit_date": visit["visit_date"],
            "visit_version": visit["version"],
            "supersedes": record_id(previous) if previous is not None else None,
            "supplements": record_id(supplements) if supplements is not None else None,
            "withdrawn": 0,
            "version": before["version"] + 1 if previous is not None else 1,
            "reason": reason,
        }
        key = origins.digest({k: v for k, v in data.items() if k not in ("purposes", "reason", "visit_version")})
        existing = db.execute("SELECT * FROM pharmacy_hearing_facts WHERE identity_key=?", (key,)).fetchone()
        if existing:
            if (
                existing["reason"] != reason
                or existing["purposes"] != data["purposes"]
                or db.execute("SELECT 1 FROM pharmacy_hearing_facts WHERE supersedes=?", (existing["fact_id"],)).fetchone()
            ):
                raise Conflict("version_conflict")
            fid = existing["fact_id"]
            if fid not in fact_ids:
                fact_ids.append(fid)
            if fid not in created_ids and fid not in reused_ids:
                reused_ids.append(fid)
            continue

        if before and before["replaced_by"]:
            raise Conflict("version_conflict")

        where = hearings.same_fact_sql("f")
        duplicate = db.execute(
            "WITH RECURSIVE prior(id) AS (SELECT ? UNION ALL SELECT p.supersedes FROM pharmacy_hearing_facts p "
            "JOIN prior ON p.fact_id=prior.id WHERE p.supersedes IS NOT NULL) "
            "SELECT f.fact_id,f.purposes,f.withdrawn,f.speaker_name,f.subject_name,n.fact_id AS replaced "
            "FROM pharmacy_hearing_facts f "
            f"LEFT JOIN pharmacy_hearing_facts n ON n.supersedes=f.fact_id WHERE {where} AND f.fact_id NOT IN prior "
            "ORDER BY f.fact_id DESC LIMIT 1",
            (data["supersedes"] or 0, *[data[k] for k in hearings.FACT_IDENTITY]),
        ).fetchone()
        if duplicate:
            if (
                ref is not None
                or duplicate["replaced"]
                or duplicate["withdrawn"]
                or any(duplicate[k] != data[k] for k in ("purposes", "speaker_name", "subject_name"))
            ):
                raise Conflict("version_conflict")
            fid = duplicate["fact_id"]
            if fid not in fact_ids:
                fact_ids.append(fid)
            if fid not in created_ids and fid not in reused_ids:
                reused_ids.append(fid)
            continue

        now_val = time.time()
        data.update(identity_key=key, actor=staff_id, created_at=now_val)
        fid = hearings.insert_fact_tx(db, data)
        details = {k: data[k] for k in ("patient_id", "visit_id", "version", "supersedes", "supplements", "withdrawn")}
        audit(db, staff_id, "pharmacy.hearing.save", fid, None, details)

        if table_exists(db, "pharmacy_transcript_provenance"):
            transcript_sources.record_provenance_tx(
                db,
                patient_id=patient_id,
                visit_id=visit_id,
                target_kind="hearing",
                target_id=fid,
                target_version=data["version"],
                field=field,
                origin_kind="transcript_hearing",
                actor=staff_id,
                excerpt=resolved["quote"],
                audio_id=audio_id,
                transcript_version=t_ver,
                segment_n=segment_n,
                correction_version=correction_version,
                hearing_fact_id=fid,
                span_start=start,
                span_end=end,
                now=now_val,
            )

        fact_ids.append(fid)
        created_ids.append(fid)

    return {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "visit_version": visit["version"],
        "fact_ids": fact_ids,
        "created_fact_ids": created_ids,
        "reused_fact_ids": reused_ids,
        "count": len(fact_ids),
        "operation_id": operation_id,
    }


# ---- VA41 (#1700): 異なる申告の並列比較・人の判断記録 ----

def _claim_resolutions_for_pair(db, patient_id: int, visit_id: int, sorted_ids: list[int]) -> list[dict]:
    if not table_exists(db, "pharmacy_transcript_claim_resolutions"):
        return []
    key_json = json.dumps(sorted_ids, separators=(",", ":"))
    rows = db.execute(
        "SELECT r.*,s.name AS actor_name,n.resolution_id AS replaced_by "
        "FROM pharmacy_transcript_claim_resolutions r "
        "JOIN staff s ON s.staff_id=r.actor "
        "LEFT JOIN pharmacy_transcript_claim_resolutions n ON n.supersedes=r.resolution_id "
        "WHERE r.patient_id=? AND r.visit_id=? ORDER BY r.resolution_id DESC",
        (patient_id, visit_id),
    ).fetchall()
    matched = []
    for row in rows:
        try:
            stored_ids = sorted(json.loads(row["fact_ids_json"]))
        except (TypeError, ValueError):
            continue
        if json.dumps(stored_ids, separators=(",", ":")) != key_json:
            continue
        item = dict(row)
        item["fact_ids"] = stored_ids
        item["current"] = item["replaced_by"] is None
        matched.append(item)
    return matched


def compare_conflicting_claims(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_ids,
    actor_context,
    allowed,
) -> dict:
    """2件以上の申告を並列返却する。最後の発言・職種・多数決で正解を決めず、片方撤回/閲覧不可時は保留・非表示にする。"""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        _require_signed_in_actor(db, actor_context)
        visit = _require_pharmacy_visit(db, patient_id, visit_id, allowed)
        ordered_ids = _normalize_unique_fact_ids(fact_ids, min_count=2)
        sorted_ids = sorted(ordered_ids)

        claims = []
        unavailable: list[dict] = []
        for fid in ordered_ids:
            res = _resolve_live_fact(db, patient_id=patient_id, fact_id=fid, actor_context=actor_context, allowed=allowed)
            if not res["ok"]:
                unavailable.append({"fact_id": fid, "reason": res["reason"]})
                continue
            fact = res["fact"]
            claims.append({
                "fact_id": fact["fact_id"],
                "version": fact["version"],
                "visit_id": fact["visit_id"],
                "visit_date": fact["visit_date"],
                "source_kind": fact["source_kind"],
                "source_id": fact["source_id"],
                "source_version": fact["source_version"],
                "field": fact["field"],
                "start": fact["start"],
                "end": fact["end"],
                "quote": fact["quote"],
                "speaker": fact["speaker"],
                "speaker_name": fact["speaker_name"],
                "subject": fact["subject"],
                "subject_name": fact["subject_name"],
                "kind": fact["kind"],
                "certainty": fact["certainty"],
                "observed_on": fact["observed_on"],
                "starts_on": fact["starts_on"],
                "ends_on": fact["ends_on"],
                "recorded_at": fact["recorded_at"],
                "is_corrected": bool(fact.get("is_corrected")),
                "has_gap": bool(fact.get("has_gap")),
                "author": fact.get("author", ""),
            })

        resolutions = _claim_resolutions_for_pair(db, patient_id, visit_id, sorted_ids)
        latest_resolution = next((r for r in resolutions if r["current"]), None)

        if unavailable:
            # 片方でも撤回・閲覧不可なら、残った片方だけを事実として見せない（非表示・保留）。
            return {
                "patient_id": patient_id,
                "visit_id": visit_id,
                "visit_date": visit["visit_date"],
                "fact_ids": ordered_ids,
                "comparison_state": "held",
                "visible": False,
                "hold_reason": "counterpart_unavailable",
                "unavailable": unavailable,
                "claims": [],
                "differences": None,
                "auto_winner": None,
                "recommended_truth": None,
                "resolution_basis": "human_required",
                "prohibited_rules": ("latest_utterance", "profession_hierarchy", "majority_vote"),
                "latest_resolution": latest_resolution,
                "resolutions": resolutions,
                "handoff_refs": {
                    "carryover_ref": {
                        "kind": "carryover",
                        "patient_id": patient_id,
                        "visit_id": visit_id,
                        "fact_ids": sorted_ids,
                        "resolution_id": latest_resolution["resolution_id"] if latest_resolution else None,
                        "held": True,
                    },
                    "inquiry_ref": None,
                },
            }

        differences = {
            "speakers_differ": len({(c["speaker"], c["speaker_name"]) for c in claims}) > 1,
            "certainties_differ": len({c["certainty"] for c in claims}) > 1,
            "dates_differ": len({c["observed_on"] for c in claims}) > 1,
            "quotes_differ": len({c["quote"] for c in claims}) > 1,
        }
        return {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "visit_date": visit["visit_date"],
            "fact_ids": ordered_ids,
            "comparison_state": "ready",
            "visible": True,
            "hold_reason": "",
            "unavailable": [],
            "claims": claims,
            "differences": differences,
            "auto_winner": None,
            "recommended_truth": None,
            "resolution_basis": "human_required",
            "prohibited_rules": ("latest_utterance", "profession_hierarchy", "majority_vote"),
            "decisions_allowed": CLAIM_DECISIONS,
            "latest_resolution": latest_resolution,
            "resolutions": resolutions,
            "handoff_refs": {
                "carryover_ref": {
                    "kind": "carryover",
                    "patient_id": patient_id,
                    "visit_id": visit_id,
                    "fact_ids": sorted_ids,
                    "resolution_id": latest_resolution["resolution_id"] if latest_resolution else None,
                    "held": False,
                },
                "inquiry_ref": {
                    "kind": "inquiry",
                    "patient_id": patient_id,
                    "visit_id": visit_id,
                    "fact_ids": sorted_ids,
                    "resolution_id": latest_resolution["resolution_id"] if latest_resolution else None,
                    "category": "other",
                    "auto_generated_proposal": False,
                },
            },
        }


def record_claim_resolution_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_ids,
    decision: str,
    drug_name: str = "",
    event_date: str = "",
    confirm_target: str = "",
    hold_reason: str = "",
    operation_id: str,
    supersedes: int | None = None,
    expected_version: int | None = None,
    actor: int,
    actor_context,
    allowed,
) -> dict:
    """異なる申告の並列比較に対する人の判断を追記専用テーブルへ冪等に記録する。"""
    if not db.in_transaction:
        raise RuntimeError("claim resolution write outside transaction")
    require_level("clinical_draft")
    staff_id, _clinical = _require_signed_in_actor(db, actor_context, actor=actor)
    _require_pharmacy_visit(db, patient_id, visit_id, allowed)

    if decision not in CLAIM_DECISIONS:
        raise InvalidFields(["decision"])
    ordered_ids = _normalize_unique_fact_ids(fact_ids, min_count=2)
    sorted_ids = sorted(ordered_ids)
    fact_ids_json = json.dumps(sorted_ids, separators=(",", ":"))
    drug_clean = _clean_text(drug_name, "drug_name", 120)
    date_clean = _clean_text(event_date, "event_date", 20)
    if date_clean and not calendar_date(date_clean):
        raise InvalidFields(["event_date"])
    target_clean = _clean_text(confirm_target, "confirm_target", 80)
    reason_clean = _clean_text(hold_reason, "hold_reason", 200)
    op_id = _validate_operation_id(operation_id)

    sup_id = None if supersedes is None else record_id(supersedes)

    existing = db.execute(
        "SELECT * FROM pharmacy_transcript_claim_resolutions WHERE operation_id=?",
        (op_id,),
    ).fetchone()
    if existing is not None:
        if (
            existing["patient_id"] == patient_id
            and existing["visit_id"] == visit_id
            and existing["actor"] == staff_id
            and existing["fact_ids_json"] == fact_ids_json
            and existing["decision"] == decision
            and existing["drug_name"] == drug_clean
            and existing["event_date"] == date_clean
            and existing["confirm_target"] == target_clean
            and existing["hold_reason"] == reason_clean
            and existing["supersedes"] == sup_id
        ):
            rec = dict(existing)
            rec["fact_ids"] = sorted_ids
            rec["idempotent"] = True
            return rec
        raise Conflict("version_conflict")

    # すべての事実が対象患者に属することを確認し、非表示・保留状態で確定系判断を許さない。
    owned = db.execute(
        "SELECT fact_id FROM pharmacy_hearing_facts WHERE patient_id=? AND fact_id IN (SELECT value FROM json_each(?))",
        (patient_id, fact_ids_json),
    ).fetchall()
    if len(owned) != len(sorted_ids):
        raise ValueError("not_found")

    comparison = compare_conflicting_claims(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        fact_ids=sorted_ids,
        actor_context=actor_context,
        allowed=allowed,
    )
    if not comparison["visible"] and decision != "deferred":
        raise Conflict("version_conflict")

    version = 1
    if sup_id is not None:
        prior = db.execute(
            "SELECT * FROM pharmacy_transcript_claim_resolutions WHERE resolution_id=? AND patient_id=? AND visit_id=?",
            (sup_id, patient_id, visit_id),
        ).fetchone()
        if prior is None:
            raise ValueError("not_found")
        require_same_version(prior, expected_version)
        already = db.execute(
            "SELECT 1 FROM pharmacy_transcript_claim_resolutions WHERE supersedes=?",
            (sup_id,),
        ).fetchone()
        if already is not None:
            raise Conflict("version_conflict")
        version = prior["version"] + 1
    # 別の画面が先に記録した判断を見ないまま、新しい判断を並べて記録させない。
    latest = comparison["latest_resolution"]
    if latest is not None and sup_id != latest["resolution_id"]:
        raise Conflict("version_conflict")

    now_val = time.time()
    res_id = db.execute(
        "INSERT INTO pharmacy_transcript_claim_resolutions("
        "patient_id,visit_id,drug_name,event_date,fact_ids_json,decision,confirm_target,"
        "hold_reason,operation_id,version,supersedes,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            patient_id,
            visit_id,
            drug_clean,
            date_clean,
            fact_ids_json,
            decision,
            target_clean,
            reason_clean,
            op_id,
            version,
            sup_id,
            staff_id,
            now_val,
        ),
    ).lastrowid

    # 監査には会話本文・薬剤自由文・保留理由文を複製せず、ID・区分・版のみ記録する。
    audit(
        db,
        staff_id,
        "pharmacy.transcript.claim_resolution",
        res_id,
        None,
        {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "fact_ids": sorted_ids,
            "decision": decision,
            "version": version,
            "supersedes": sup_id,
            "operation_id": op_id,
        },
    )
    saved = dict(
        db.execute(
            "SELECT * FROM pharmacy_transcript_claim_resolutions WHERE resolution_id=?",
            (res_id,),
        ).fetchone()
    )
    saved["fact_ids"] = sorted_ids
    saved["idempotent"] = False
    saved["handoff_refs"] = {
        "carryover_ref": {
            "kind": "carryover",
            "patient_id": patient_id,
            "visit_id": visit_id,
            "fact_ids": sorted_ids,
            "resolution_id": res_id,
        },
        "inquiry_ref": (
            {
                "kind": "inquiry",
                "patient_id": patient_id,
                "visit_id": visit_id,
                "fact_ids": sorted_ids,
                "resolution_id": res_id,
                "category": "other",
                "auto_generated_proposal": False,
            }
            if comparison["visible"]
            else None
        ),
    }
    return saved


# ---- VA42 (#1701): 残薬申告→当時の処方版・現物残薬確認との分離照合 ----

def _norm_drug_text(text: str) -> str:
    return re.sub(r"[\s　]+", "", unicodedata.normalize("NFKC", text or "")).lower()


def _base_drug_name(name: str) -> str:
    norm = unicodedata.normalize("NFKC", name or "").strip()
    base = _STRENGTH_SUFFIX_RE.sub("", norm).strip()
    return _norm_drug_text(base or norm)


def _line_matches_quote(line: dict, quote_norm: str) -> bool:
    full = _norm_drug_text(line.get("drug_name", ""))
    base = _base_drug_name(line.get("drug_name", ""))
    if full and len(full) >= 2 and full in quote_norm:
        return True
    if base and len(base) >= 2 and base in quote_norm:
        return True
    return False


def _one_pack_positions(rx: dict) -> set[int]:
    positions: set[int] = set()
    for group in rx.get("prep_groups") or ():
        if group.get("kind") != "one_pack":  # 別包・粉砕の行は、一包化の中身ではない。
            continue
        for key in ("members", "positions", "lines"):
            for item in group.get(key) or ():
                if isinstance(item, int):
                    positions.add(item)
                elif isinstance(item, dict) and isinstance(item.get("position"), int):
                    positions.add(item["position"])
    return positions


def _mix_positions(rx: dict) -> set[int]:
    positions: set[int] = set()
    for mix in rx.get("mixes") or ():
        for key in ("members", "positions", "lines"):
            for item in mix.get(key) or ():
                if isinstance(item, int):
                    positions.add(item)
                elif isinstance(item, dict) and isinstance(item.get("position"), int):
                    positions.add(item["position"])
    return positions


def link_leftover_claim_to_prescription(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_id: int,
    prescription_id: int | None = None,
    storage_location: str = "",
    actor_context,
    allowed,
) -> dict:
    """残薬申告を、訪問日以前に交付された処方・現物残薬確認行・セット範囲と分離照合して返す。

    処方は現在の登録内容（現行版）で、訪問後に訂正されていれば訂正後の内容になる。訪問時の版は復元しない。

    申告だけで残数・処方を変更せず、包数から錠数/日数を逆算しない。
    """
    with nullcontext() if db.in_transaction else read_snapshot(db):
        _require_signed_in_actor(db, actor_context)
        visit = _require_pharmacy_visit(db, patient_id, visit_id, allowed)
        visit_date = visit["visit_date"]
        storage_clean = _clean_text(storage_location, "storage_location", 200)

        fact_res = _resolve_live_fact(
            db, patient_id=patient_id, fact_id=record_id(fact_id), actor_context=actor_context, allowed=allowed
        )
        if not fact_res["ok"]:
            if fact_res["reason"] == "not_found":
                raise ValueError("not_found")
            raise Conflict("version_conflict")
        fact = fact_res["fact"]
        if fact["visit_id"] != visit_id:
            raise ValueError("not_found")
        quote = fact["quote"]
        quote_norm = _norm_drug_text(quote)

        if prescription_id is not None:
            rx_id = record_id(prescription_id)
            links.require_row_patient_scope(db, "pharmacy_prescriptions", "prescription_id", rx_id, allowed)
            rx_row = db.execute(
                "SELECT prescription_id,patient_id,issued_on,voided_at,version FROM pharmacy_prescriptions "
                "WHERE prescription_id=? AND patient_id=?",
                (rx_id, patient_id),
            ).fetchone()
            if rx_row is None:
                raise ValueError("not_found")
            if rx_row["voided_at"] is not None:
                raise ValueError("prescription_voided")
            if rx_row["issued_on"] > visit_date:
                raise InvalidFields(["prescription_id"])
            rx_ids = [rx_id]
        else:
            rx_ids = [
                r["prescription_id"]
                for r in db.execute(
                    f"SELECT prescription_id FROM pharmacy_prescriptions "
                    f"WHERE patient_id=? AND {prescriptions.EFFECTIVE} AND issued_on<=? "
                    "ORDER BY issued_on DESC, prescription_id DESC",
                    (patient_id, visit_date),
                ).fetchall()
            ]

        courses = prescriptions.courses_by_id(db, rx_ids, positions=True) if rx_ids else {}
        prescriptions_at_visit = []
        matched_lines: list[dict] = []

        for rx_id in rx_ids:
            rx = courses.get(rx_id)
            if rx is None:
                continue
            pack_pos = _one_pack_positions(rx)
            mix_pos = _mix_positions(rx)
            rx_matched = []
            for line in rx.get("lines") or ():
                if not _line_matches_quote(line, quote_norm):
                    continue
                pos = line.get("position")
                is_one_pack = bool(line.get("one_pack") or (pos in pack_pos))
                is_mixing = bool(line.get("mixing") or line.get("mix_no") or (pos in mix_pos))
                is_prn = line.get("line_kind") == "prn"
                entry = {
                    "prescription_id": rx["prescription_id"],
                    "prescription_version": rx["version"],
                    "issued_on": rx["issued_on"],
                    "institution": rx["institution"],
                    "position": pos,
                    "rp_no": line.get("rp_no"),
                    "drug_name": line["drug_name"],
                    "code_system": line.get("code_system") or "",
                    "drug_code": line.get("drug_code") or "",
                    "dose": line.get("dose") or "",
                    "usage": line.get("usage") or "",
                    "line_kind": line.get("line_kind") or "",
                    "days": line.get("days"),
                    "started_on": line.get("started_on"),
                    "ended_on": line.get("ended_on"),
                    "one_pack": is_one_pack,
                    "mixing": is_mixing,
                    "prn": is_prn,
                    "base_drug": _base_drug_name(line["drug_name"]),
                }
                rx_matched.append(entry)
                matched_lines.append(entry)
            prescriptions_at_visit.append({
                "prescription_id": rx["prescription_id"],
                "version": rx["version"],
                "issued_on": rx["issued_on"],
                "institution": rx["institution"],
                "line_count": len(rx.get("lines") or ()),
                "matched_lines": rx_matched,
            })

        # 現物残薬確認行・訪問確認状態・居宅での現物セット範囲（すべて職員確認側の正本として分離返却）。
        visit_check = residuals.check(db, patient_id, visit_id)
        residual_rows = [
            {
                "item_key": row["item_key"],
                "version": row["version"],
                "visit_id": row["visit_id"],
                "drug_name": row["drug_name"],
                "code_system": row["code_system"],
                "drug_code": row["drug_code"],
                "quantity": row["quantity"],
                "unit": row["unit"],
                "storage": row["storage"],
                "appearance": row["appearance"],
                "action": row["action"],
                "reason": row["reason"],
                "reuse": bool(row["reuse"]),
            }
            for row in db.execute(
                "SELECT * FROM pharmacy_residual_items WHERE patient_id=? AND visit_id=? AND removed=0 ORDER BY item_key DESC",
                (patient_id, visit_id),
            ).fetchall()
        ]
        observations = [
            {
                "observation_id": obs["observation_id"],
                "version": obs["version"],
                "place_kind": obs["place_kind"],
                "place_note": obs.get("place_note", ""),
                "timing": obs["timing"],
                "starts_on": obs["starts_on"],
                "ends_on": obs["ends_on"],
                "result": obs["result"],
                "source": obs["source"],
                "witnessed": bool(obs["witnessed"]),
                "stale": bool(obs["stale"]),
                "targets": obs["targets"],
            }
            for obs in home_observations.history(db, patient_id, visit=visit_id)
            if obs["current"] and not obs["stale"]
        ]

        ambiguity_reasons: list[str] = []

        def _add_reason(code: str) -> None:
            if code not in ambiguity_reasons:
                ambiguity_reasons.append(code)

        if not matched_lines:
            _add_reason("no_matching_prescription")
        elif len(matched_lines) > 1:
            by_base: dict[str, set[tuple[str, str, str, str]]] = {}
            for ml in matched_lines:
                by_base.setdefault(ml["base_drug"], set()).add(
                    (ml["code_system"], ml["drug_code"], ml["drug_name"], ml["dose"])
                )
            if any(len(variants) > 1 for variants in by_base.values()):
                _add_reason("same_drug_different_strength")
            _add_reason("multiple_candidates")

        if any(ml["one_pack"] for ml in matched_lines) or _ONE_PACK_RE.search(quote):
            _add_reason("one_pack")
        if any(ml["mixing"] for ml in matched_lines) or _MIXING_RE.search(quote):
            _add_reason("mixing")
        if any(ml["prn"] for ml in matched_lines) or _PRN_RE.search(quote):
            _add_reason("prn")
        if _PACK_UNIT_RE.search(quote):
            _add_reason("pack_unit_unconvertible")

        combined_storage_text = f"{quote} {storage_clean}"
        if _OLD_BAG_OR_RESERVE_RE.search(combined_storage_text):
            _add_reason("old_bag_or_reserve")
        if _FAMILY_MANAGED_RE.search(combined_storage_text):
            _add_reason("family_managed")

        storage_unconfirmed = bool(
            not storage_clean
            or _STORAGE_UNKNOWN_RE.search(combined_storage_text)
        )
        if storage_unconfirmed:
            _add_reason("storage_unconfirmed")

        target_status = "undetermined" if ambiguity_reasons else "matched_candidate"

        carryover_ref = (
            {
                "kind": "carryover",
                "patient_id": patient_id,
                "visit_id": visit_id,
                "fact_id": fact["fact_id"],
                "storage_location": storage_clean,
                "unconfirmed_storage": storage_unconfirmed,
                "ambiguity_reasons": list(ambiguity_reasons),
            }
            if storage_unconfirmed or target_status == "undetermined"
            else None
        )

        return {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "visit_date": visit_date,
            "target_status": target_status,
            "ambiguity_reasons": ambiguity_reasons,
            "speaker_claim": {
                "fact_id": fact["fact_id"],
                "version": fact["version"],
                "speaker": fact["speaker"],
                "speaker_name": fact["speaker_name"],
                "subject": fact["subject"],
                "subject_name": fact["subject_name"],
                "certainty": fact["certainty"],
                "observed_on": fact["observed_on"],
                "quote": quote,
                "source_kind": fact["source_kind"],
                "source_id": fact["source_id"],
                "source_version": fact["source_version"],
                "field": fact["field"],
                "storage_location_mentioned": storage_clean,
                "is_staff_verified": False,
            },
            "staff_verified": {
                "visit_check": visit_check,
                "residual_items": residual_rows,
                "home_observations": observations,
                "verified_count_present": bool(residual_rows),
                "derived_from_claim": False,
            },
            "prescriptions_at_visit": prescriptions_at_visit,
            "matched_lines": matched_lines,
            "pack_conversion_performed": False,
            "derived_tablets": None,
            "derived_days": None,
            "residual_modified": False,
            "prescription_modified": False,
            "carryover_ref": carryover_ref,
        }


# ---- VA43 (#1702): 夜間頓用・症状・使用後変化の時系列照合 ----

def _parse_event_clock_minutes(event_time_text: str, time_certainty: str) -> int:
    """時系列整列専用の補助時刻（分）。unknown や解釈不能時は末尾へ置き、録音時刻は使わない。"""
    if time_certainty == "unknown" or not event_time_text:
        return 9999
    norm = unicodedata.normalize("NFKC", event_time_text)
    match = _NIGHT_TIME_RE.search(norm)
    if match is None:
        return 9999
    period, hour_s, minute_s, half = match.groups()
    hour = int(hour_s)
    minute = 30 if half else int(minute_s or 0)
    if not (0 <= hour <= 29 and 0 <= minute <= 59):
        return 9999
    if period in ("午後", "夕方") and 1 <= hour <= 11:
        hour += 12
    elif period in ("午前", "深夜", "夜間", "夜", "未明") and hour == 12:
        hour = 0
    elif period in ("深夜", "夜間", "夜") and 6 <= hour <= 11:
        if hour < 8:  # 夜の6時・7時は朝か晩か決められないので、並べ替えに使わない。
            return 9999
        hour += 12
    return hour * 60 + minute


def _night_order(rows: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """``(日付, 分)`` の並べ替えキー。晩（18時以降）の出来事がある日の0〜5時台は、同じ夜の続きとしてその後ろへ置く。

    晩の出来事が無い日は時刻のまま並べる（2時に使って朝7時に確かめた順を保つ）。前の日に晩の出来事があり、
    日付が翌日で記録された0〜5時台は、日付の順だけで前の晩の後ろに並ぶので動かさない。
    """
    evenings = {day for day, minutes in rows if 18 * 60 <= minutes < 9999}

    def continues(day: str, minutes: int) -> bool:
        if minutes >= 6 * 60 or day not in evenings:
            return False
        return (date.fromisoformat(day) - timedelta(days=1)).isoformat() not in evenings

    return [(day, minutes + 24 * 60 if continues(day, minutes) else minutes) for day, minutes in rows]


def reconcile_night_prn_timeline(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_ids,
    actor_context,
    allowed,
) -> dict:
    """指示・準備/持参・実使用報告・症状・評価を区別して時系列整列し、再掲を実使用回数へ加算しない。"""
    with nullcontext() if db.in_transaction else read_snapshot(db):
        _require_signed_in_actor(db, actor_context)
        visit = _require_pharmacy_visit(db, patient_id, visit_id, allowed)
        visit_date = visit["visit_date"]
        ordered_ids = _normalize_unique_fact_ids(fact_ids, min_count=1)

        links_by_fact: dict[int, list[dict]] = {}
        if table_exists(db, "pharmacy_transcript_night_links"):
            rows = db.execute(
                "SELECT l.*,s.name AS actor_name FROM pharmacy_transcript_night_links l "
                "JOIN staff s ON s.staff_id=l.actor "
                "WHERE l.patient_id=? AND l.visit_id=? AND l.fact_id IN (SELECT value FROM json_each(?)) "
                "ORDER BY l.link_id DESC",
                (patient_id, visit_id, json.dumps(ordered_ids)),
            ).fetchall()
            for row in rows:
                links_by_fact.setdefault(row["fact_id"], []).append(dict(row))

        # 参考表示用の頓用処方（投与可否・次回量・緊急性は一切判定しない）。
        prn_rx_ids = [
            r["prescription_id"]
            for r in db.execute(
                f"SELECT prescription_id FROM pharmacy_prescriptions "
                f"WHERE patient_id=? AND {prescriptions.EFFECTIVE} AND issued_on<=? "
                "ORDER BY issued_on DESC, prescription_id DESC",
                (patient_id, visit_date),
            ).fetchall()
        ]
        prn_orders = []
        if prn_rx_ids:
            for rx in prescriptions.courses_by_id(db, prn_rx_ids, positions=True).values():
                for line in rx.get("lines") or ():
                    if line.get("line_kind") == "prn":
                        prn_orders.append({
                            "prescription_id": rx["prescription_id"],
                            "prescription_version": rx["version"],
                            "issued_on": rx["issued_on"],
                            "position": line.get("position"),
                            "drug_name": line["drug_name"],
                            "usage": line.get("usage") or "",
                            "dose": line.get("dose") or "",
                        })

        entries = []
        unavailable: list[dict] = []
        for fid in ordered_ids:
            res = _resolve_live_fact(db, patient_id=patient_id, fact_id=fid, actor_context=actor_context, allowed=allowed)
            if not res["ok"]:
                unavailable.append({"fact_id": fid, "reason": res["reason"]})
                continue
            fact = res["fact"]
            fact_links = links_by_fact.get(fid, [])
            latest = fact_links[0] if fact_links else None
            category = latest["category"] if latest else None
            link_state = latest["link_state"] if latest else "unlinked"
            event_key = latest["event_key"] if latest else ""
            drug_name = latest["drug_name"] if latest else ""
            event_time_text = latest["event_time_text"] if latest else ""
            time_certainty = latest["time_certainty"] if latest else "unknown"
            hold_reason = latest["hold_reason"] if latest else ""
            counts_as_usage = bool(category == "usage_report" and link_state == "linked")
            entries.append({
                "fact_id": fact["fact_id"],
                "fact_version": fact["version"],
                "link_id": latest["link_id"] if latest else None,
                "speaker": fact["speaker"],
                "speaker_name": fact["speaker_name"],
                "subject": fact["subject"],
                "certainty": fact["certainty"],
                "observed_on": fact["observed_on"],
                "quote": fact["quote"],
                "category": category,
                "link_state": link_state,
                "event_key": event_key,
                "drug_name": drug_name,
                "event_time_text": event_time_text,
                "time_certainty": time_certainty,
                "hold_reason": hold_reason,
                "counts_as_usage": counts_as_usage,
                "recording_time_reused": False,
                "link_history_count": len(fact_links),
                "_sort_day": fact["observed_on"] or visit_date,
                "_sort_min": _parse_event_clock_minutes(event_time_text, time_certainty),
            })

        order = _night_order([(item.pop("_sort_day"), item.pop("_sort_min")) for item in entries])
        entries = [item for _key, item in sorted(zip(order, entries), key=lambda pair: (pair[0], pair[1]["fact_id"]))]

        counted_keys: set[str] = set()
        repost_count = 0
        deferred_count = 0
        unlinked_count = 0
        category_counts = {c: 0 for c in NIGHT_CATEGORIES}
        category_counts["unclassified"] = 0
        evaluations = []

        for item in entries:
            cat = item["category"]
            if cat in category_counts:
                category_counts[cat] += 1
            else:
                category_counts["unclassified"] += 1

            state = item["link_state"]
            if state == "repost":
                repost_count += 1
            elif state == "deferred":
                deferred_count += 1
            elif state == "unlinked":
                unlinked_count += 1

            if item["counts_as_usage"]:
                key = f"event:{item['event_key']}" if item["event_key"] else f"link:{item['link_id']}"
                counted_keys.add(key)

            if cat == "evaluation":
                # 複数回の使用後反応を1つにまとめず、個別の評価行として保持する。
                evaluations.append({
                    "link_id": item["link_id"],
                    "fact_id": item["fact_id"],
                    "event_key": item["event_key"],
                    "link_state": state,
                    "event_time_text": item["event_time_text"],
                    "time_certainty": item["time_certainty"],
                    "speaker": item["speaker"],
                    "quote": item["quote"],
                })

        return {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "visit_date": visit_date,
            "fact_ids": ordered_ids,
            "unavailable": unavailable,
            "timeline": entries,
            "prn_orders": prn_orders,
            "usage_summary": {
                "reported_usage_count": len(counted_keys),
                "repost_count": repost_count,
                "deferred_count": deferred_count,
                "unlinked_count": unlinked_count,
                "category_counts": category_counts,
                "repost_excluded_from_count": True,
                "deferred_excluded_from_count": True,
            },
            "evaluations": evaluations,
            "evaluations_merged": False,
            "auto_judgments": {
                "administration_confirmed": None,
                "causality": None,
                "dosing_eligibility": None,
                "next_dose": None,
                "urgency": None,
            },
            "emergency_contact_triggered": False,
            "post_recording_emergency_use_allowed": False,
        }


def record_night_link_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_id: int,
    category: str,
    link_state: str,
    event_key: str = "",
    drug_name: str = "",
    event_time_text: str = "",
    time_certainty: str = "unknown",
    hold_reason: str = "",
    expected_link_id: int | None,
    operation_id: str,
    actor: int,
    actor_context,
    allowed,
) -> dict:
    """夜間頓用・症状・使用後変化の時系列照合リンクを追記専用テーブルへ冪等に記録する。

    expected_link_id は画面が見ていた最新のリンク（未リンクなら None）。今の最新と違えば追記しない。"""
    if not db.in_transaction:
        raise RuntimeError("night link write outside transaction")
    require_level("clinical_draft")
    staff_id, _clinical = _require_signed_in_actor(db, actor_context, actor=actor)
    _require_pharmacy_visit(db, patient_id, visit_id, allowed)

    fid = record_id(fact_id)
    if category not in NIGHT_CATEGORIES:
        raise InvalidFields(["category"])
    if link_state not in NIGHT_LINK_STATES:
        raise InvalidFields(["link_state"])
    if time_certainty not in TIME_CERTAINTIES:
        raise InvalidFields(["time_certainty"])
    if expected_link_id is not None and not (type(expected_link_id) is int and expected_link_id > 0):
        raise InvalidFields(["expected_link_id"])
    event_key_clean = _clean_text(event_key, "event_key", 80)
    drug_clean = _clean_text(drug_name, "drug_name", 120)
    time_clean = _clean_text(event_time_text, "event_time_text", 40)
    reason_clean = _clean_text(hold_reason, "hold_reason", 200)
    op_id = _validate_operation_id(operation_id)

    existing = db.execute(
        "SELECT * FROM pharmacy_transcript_night_links WHERE operation_id=?",
        (op_id,),
    ).fetchone()
    if existing is not None:
        if (
            existing["patient_id"] == patient_id
            and existing["visit_id"] == visit_id
            and existing["fact_id"] == fid
            and existing["category"] == category
            and existing["link_state"] == link_state
            and existing["event_key"] == event_key_clean
            and existing["drug_name"] == drug_clean
            and existing["event_time_text"] == time_clean
            and existing["time_certainty"] == time_certainty
            and existing["hold_reason"] == reason_clean
            and existing["actor"] == staff_id
        ):
            rec = dict(existing)
            rec["idempotent"] = True
            return rec
        raise Conflict("version_conflict")

    fact_res = _resolve_live_fact(db, patient_id=patient_id, fact_id=fid, actor_context=actor_context, allowed=allowed)
    if not fact_res["ok"]:
        if fact_res["reason"] == "not_found":
            raise ValueError("not_found")
        raise Conflict("version_conflict")
    latest_link_id = db.execute(
        "SELECT MAX(link_id) FROM pharmacy_transcript_night_links WHERE patient_id=? AND visit_id=? AND fact_id=?",
        (patient_id, visit_id, fid),
    ).fetchone()[0]
    if latest_link_id != expected_link_id:
        raise Conflict("version_conflict")

    now_val = time.time()
    link_id = db.execute(
        "INSERT INTO pharmacy_transcript_night_links("
        "patient_id,visit_id,fact_id,category,link_state,event_key,drug_name,"
        "event_time_text,time_certainty,hold_reason,operation_id,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            patient_id,
            visit_id,
            fid,
            category,
            link_state,
            event_key_clean,
            drug_clean,
            time_clean,
            time_certainty,
            reason_clean,
            op_id,
            staff_id,
            now_val,
        ),
    ).lastrowid

    # 監査には会話本文・薬剤自由文・時刻自由文・保留理由文を複製せず、ID・区分・状態のみ記録する。
    audit(
        db,
        staff_id,
        "pharmacy.transcript.night_link",
        link_id,
        None,
        {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "fact_id": fid,
            "category": category,
            "link_state": link_state,
            "time_certainty": time_certainty,
            "operation_id": op_id,
        },
    )
    saved = dict(
        db.execute("SELECT * FROM pharmacy_transcript_night_links WHERE link_id=?", (link_id,)).fetchone()
    )
    saved["idempotent"] = False
    return saved


# ---- pharmacy_api.py 配線用の薄い READS / WRITES ハンドラー ----

def _parse_int_list_param(raw) -> list[int]:
    if isinstance(raw, (list, tuple)):
        values = list(raw)
    elif isinstance(raw, str) and raw.strip():
        values = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        raise InvalidFields(["fact_ids"])
    parsed = []
    for item in values:
        parsed.append(record_id(item))
    return parsed


def read_usage_context(db, params, ctx) -> dict:
    """GET api/hc/pharmacy/transcript-usage-context 用のハンドラー。"""
    raw_sel = params.get("selections")
    if isinstance(raw_sel, str):
        try:
            selections = json.loads(raw_sel)
        except ValueError:
            raise InvalidFields(["selections"]) from None
    else:
        selections = raw_sel
    raw_seg = params.get("segment")
    if _is_nonneg_int(raw_seg):
        segment_n = raw_seg
    elif isinstance(raw_seg, str) and raw_seg.isascii() and raw_seg.isdigit():
        segment_n = int(raw_seg)
    else:
        segment_n = -1
    return prepare_transcript_usage_context(
        db,
        patient_id=record_id(params.get("patient")),
        visit_id=record_id(params.get("visit")),
        audio_id=record_id(params.get("audio")),
        transcript_version=record_id(params.get("version")),
        segment_n=segment_n,
        selections=selections,
        actor_context=ctx.actor_context,
        allowed=ctx.allowed,
    )


def write_facts_batch(db, body, op, ctx) -> dict:
    """POST api/hc/pharmacy/transcript-facts.batch 用のハンドラー。"""
    if unknown_fields(body, ("actor", "patient", "visit", "expected_visit_version", "selections", "operation_id")):
        raise InvalidFields(["values"])
    with transaction(db):
        record = save_transcript_facts_batch_tx(
            db,
            patient_id=record_id(body.get("patient")),
            visit_id=record_id(body.get("visit")),
            expected_visit_version=body.get("expected_visit_version"),
            selections=body.get("selections"),
            operation_id=body.get("operation_id"),
            actor=ctx.actor,
            actor_context=ctx.actor_context,
            allowed=ctx.allowed,
            registry=ctx.registry,
        )
        return {"record": record}


def read_claim_compare(db, params, ctx) -> dict:
    """GET api/hc/pharmacy/transcript-claims 用のハンドラー。"""
    return compare_conflicting_claims(
        db,
        patient_id=record_id(params.get("patient")),
        visit_id=record_id(params.get("visit")),
        fact_ids=_parse_int_list_param(params.get("fact_ids")),
        actor_context=ctx.actor_context,
        allowed=ctx.allowed,
    )


def write_claim_resolution(db, body, op, ctx) -> dict:
    """POST api/hc/pharmacy/transcript-claim.resolve 用のハンドラー。"""
    if unknown_fields(
        body,
        (
            "actor",
            "patient",
            "visit",
            "fact_ids",
            "decision",
            "drug_name",
            "event_date",
            "confirm_target",
            "hold_reason",
            "operation_id",
            "supersedes",
            "expected_version",
        ),
    ):
        raise InvalidFields(["values"])
    with transaction(db):
        record = record_claim_resolution_tx(
            db,
            patient_id=record_id(body.get("patient")),
            visit_id=record_id(body.get("visit")),
            fact_ids=body.get("fact_ids"),
            decision=body.get("decision"),
            drug_name=body.get("drug_name", ""),
            event_date=body.get("event_date", ""),
            confirm_target=body.get("confirm_target", ""),
            hold_reason=body.get("hold_reason", ""),
            operation_id=body.get("operation_id"),
            supersedes=body.get("supersedes"),
            expected_version=body.get("expected_version"),
            actor=ctx.actor,
            actor_context=ctx.actor_context,
            allowed=ctx.allowed,
        )
        return {"record": record}


def read_leftover_link(db, params, ctx) -> dict:
    """GET api/hc/pharmacy/transcript-leftover 用のハンドラー。"""
    fact_id = record_id(params.get("fact"))
    if "fact_ids" in params and _parse_int_list_param(params["fact_ids"]) != [fact_id]:
        raise InvalidFields(["fact_ids"])
    # HTTP accepts prescription_id. Keep the old spelling for direct callers only.
    if "prescription_id" in params and "prescription" in params:
        raise InvalidFields(["prescription_id"])
    rx_raw = params.get("prescription_id", params.get("prescription"))
    rx_id = None if rx_raw in (None, "") else record_id(rx_raw)
    return link_leftover_claim_to_prescription(
        db,
        patient_id=record_id(params.get("patient")),
        visit_id=record_id(params.get("visit")),
        fact_id=fact_id,
        prescription_id=rx_id,
        # Do not put free-text storage locations in HTTP query strings.
        storage_location=params.get("storage_location", ""),
        actor_context=ctx.actor_context,
        allowed=ctx.allowed,
    )


def read_night_timeline(db, params, ctx) -> dict:
    """GET api/hc/pharmacy/transcript-night-prn 用のハンドラー。"""
    return reconcile_night_prn_timeline(
        db,
        patient_id=record_id(params.get("patient")),
        visit_id=record_id(params.get("visit")),
        fact_ids=_parse_int_list_param(params.get("fact_ids")),
        actor_context=ctx.actor_context,
        allowed=ctx.allowed,
    )


def write_night_link(db, body, op, ctx) -> dict:
    """POST api/hc/pharmacy/transcript-night-link.save 用のハンドラー。"""
    if unknown_fields(
        body,
        (
            "actor",
            "patient",
            "visit",
            "fact_id",
            "category",
            "link_state",
            "event_key",
            "drug_name",
            "event_time_text",
            "time_certainty",
            "hold_reason",
            "expected_link_id",
            "operation_id",
        ),
    ):
        raise InvalidFields(["values"])
    if "expected_link_id" not in body:
        raise InvalidFields(["expected_link_id"])
    with transaction(db):
        record = record_night_link_tx(
            db,
            patient_id=record_id(body.get("patient")),
            visit_id=record_id(body.get("visit")),
            fact_id=body.get("fact_id"),
            category=body.get("category"),
            link_state=body.get("link_state"),
            event_key=body.get("event_key", ""),
            drug_name=body.get("drug_name", ""),
            event_time_text=body.get("event_time_text", ""),
            time_certainty=body.get("time_certainty", "unknown"),
            hold_reason=body.get("hold_reason", ""),
            expected_link_id=body["expected_link_id"],
            operation_id=body.get("operation_id"),
            actor=ctx.actor,
            actor_context=ctx.actor_context,
            allowed=ctx.allowed,
        )
        return {"record": record}
