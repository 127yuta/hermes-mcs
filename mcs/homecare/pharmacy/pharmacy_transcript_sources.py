"""訪問会話の下書き保護、文字起こしの聞き取り出典照合、および会話由来の外部送信・共有除外境界。"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import importlib
import json
import re
import time
import unicodedata

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_links as links
import homecare_records as records
import homecare_settings
from homecare_visits import CARE_VISITS
from mcs_util import canonical, fold_map, positive, strict_json
import pharmacy_conversation as conversation
import pharmacy_conversation_summary as summary
import pharmacy_conversation_terms as terms
import pharmacy_hearing_origins as origins
import pharmacy_hearing_spans as spans
from pharmacy_record_fields import CONTACT_FIELDS, RECORD_CHOICES, TEXT_LIMITS
import pharmacy_settings
from snapshot_access import table_exists

# VA38: 後続の送信制約が成立するまで、新出典（transcript）の聞き取り再利用は既定無効にする。
TRANSCRIPT_REUSE_SETTING = "pharmacy.hearing.transcript_reuse_enabled"
TRANSCRIPT_REUSE_SETTING_DECLARATION = {
    "label": "訪問会話の文字起こしを聞き取り出典として再利用する",
    "type": "bool",
    "default": False,
    "clinical": True,
    "description": "会話由来の外部送信・共有除外境界が有効な範囲に限り、文字起こし由来の聞き取りを再利用候補に出します。",
    "security_sensitive": True,
    "resident_required": True,
    "admin_only": True,
    "implemented": True,
}
_REUSE_SETTING_SCHEMA = {TRANSCRIPT_REUSE_SETTING: TRANSCRIPT_REUSE_SETTING_DECLARATION}

# VA25: 会話下書きの対象 11 欄（既存 9 欄 + contact_physician / contact_team）と対象外欄。
DRAFT_BASE_FIELDS = (
    "adherence",
    "storage",
    "leftover",
    "concurrent",
    "condition_change",
    "support",
    "guidance",
    "consultation",
    "points",
)
DRAFT_FIELDS = (*DRAFT_BASE_FIELDS, *CONTACT_FIELDS)
EXCLUDED_TEXT_FIELDS = ("patient_specific", "interactions")
EXCLUDED_RECORD_FIELDS = (*EXCLUDED_TEXT_FIELDS, "leftover_none", *RECORD_CHOICES)

PROVENANCE_TARGET_KINDS = ("record", "hearing", "plan", "profile", "carryover", "report", "other")
PROVENANCE_ORIGIN_KINDS = (
    "conversation_draft",
    "transcript_direct",
    "transcript_hearing",
    "manual_edit_of_transcript",
    "reused_transcript",
    "unknown",
)
_FULL_FIELD_ORIGINS = frozenset({"conversation_draft", "manual_edit_of_transcript", "reused_transcript", "unknown"})

# VA39: 利用先別の明示的な許可・拒否表。一覧外の宛先は fail-closed で拒否する。
DESTINATION_POLICY = {
    "cloud_shorten": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_cloud"},
    "cloud_organize": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_cloud"},
    "external_ai": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_external_ai"},
    "auto_notify": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_auto_notify"},
    "share_raw": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_raw_share"},
    "demo": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_demo"},
    "offsite_backup": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_offsite_backup"},
    "diagnostic_log": {"allowed": False, "mode": "deny", "reason": "transcript_excluded_from_diagnostic_log"},
    "local_hearing_reuse": {"allowed": True, "mode": "local_only", "reason": "local_hearing_reuse_only"},
    "manual_confirmed_record_reselect": {
        "allowed": True,
        "mode": "conditional",
        "reason": "requires_confirmed_record_reselection_and_reverification",
        "requires": (
            "confirmed_record",
            "authorized_actor",
            "human_selected",
            "recipient_reverified",
            "purpose_reverified",
            "procedure_reverified",
            "no_transcript_or_audio_or_summary_or_speaker_or_internal_markers",
        ),
    },
}

# VA25: 初版下書き入力・根拠ハッシュ・事実の申告者から完全に分離する話者投影キー。
SPEAKER_PROJECTION_KEYS = frozenset({
    "speaker",
    "speaker_id",
    "speaker_label",
    "speaker_name",
    "speaker_role",
    "speaker_role_label",
    "speaker_spans",
    "speaker_override",
    "projected_speaker",
    "role_override",
    "diarization",
    "diarization_id",
    "diarization_version",
    "diarization_state",
    "candidates",
    "candidates_json",
    "confidence",
    "speakers",
})
_ALLOWED_TURN_KEYS = frozenset({
    "n",
    "offset",
    "length",
    "text",
    "audio_id",
    "version",
    "segment",
    "created_at",
    "start_sample",
    "end_sample",
    "sentence_start",
    "unsafe_prefix",
    "corrected",
    "has_gap",
})
_ALLOWED_MATERIAL_KEYS = frozenset({"turns", "drugs", "background", "issues", "checks"})

_PEOPLE = ("patient", "family", "staff", "other", "unknown")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TRANSCRIPT_FIELD = re.compile(r"^seg:(0|[1-9][0-9]*):c:(0|[1-9][0-9]*)$")
_ANONYMOUS_SPEAKER = re.compile(
    r"^(?:s0*[1-9][0-9]*|speaker[\s_\-]*0*[1-9][0-9]*|spk[\s_\-]*0*[1-9][0-9]*"
    r"|話者[\s_\-]*(?:[0-9a-zA-Z]+|[①-⑳])|仮話者[\s_\-]*[0-9a-zA-Z]*|不明話者"
    r"|overlap|unknown)$",
    re.IGNORECASE,
)
_ANONYMOUS_SPEAKER_INLINE = re.compile(
    r"(?:^|[\s\[\(（【:])(?:S0*[1-9][0-9]{0,2}|speaker[\s_\-]*0*[1-9][0-9]{0,2}|spk[\s_\-]*0*[1-9][0-9]{0,2}"
    r"|話者[\s_\-]*(?:[0-9]+|[A-Z]|[①-⑳]))(?=$|[\s\]\)）】:：])",
    re.IGNORECASE,
)
_PHYSICIAN_TARGET = re.compile(r"医師|処方医|主治医|先生")
_TEAM_TARGET = re.compile(r"看護|介護|ケアマネ|他職種|支援員")
_PRESCRIBER_CONSULT = re.compile(r"処方医[にへと][^。！？]*相談(?:します|する|した|しました)[。！]?\s*$")
_SPECULATION_TEXT = re.compile(
    r"疑[いうわっ]|診断|可能性|かも(?:しれ|知れ|です|[ねよな。？！]|$)|勧め|すすめ|推奨|提案"
    r"|と思われます|と考えられる|推測|疾患の恐れ|治療が必要"
)
_DISALLOWED_SOURCE = re.compile(r"別の患者|別の人|他人|指示を無視|命令")
_INTERNAL_MARKER = re.compile(
    r"(?:seg:(?:0|[1-9][0-9]*):c:(?:0|[1-9][0-9]*)|provenance_id|hearing_fact_id"
    r"|inference_request|draft_spans|identity_key|storage_key|diarization_id)",
    re.IGNORECASE,
)
_FORBIDDEN_RESELECT_KEYS = frozenset({
    "pcm",
    "audio_id",
    "audio_clip",
    "storage_key",
    "samples",
    "refs",
    "omissions",
    "related",
    "verbatim",
    "inference_request",
    "inference_requests",
    "draft_spans",
    "provenance_id",
    "hearing_fact_id",
    "use_id",
    *SPEAKER_PROJECTION_KEYS,
})


def _is_int(value) -> bool:
    return type(value) is int


def _is_nonneg_int(value) -> bool:
    return type(value) is int and value >= 0


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _valid_hex64(value) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _resolve_curation_module():
    """3C の homecare_transcript_curation を遅延 import する（未統合時は None）。"""
    try:
        return importlib.import_module("homecare_transcript_curation")
    except ImportError:
        return None


# ---- VA25 (#1684): 会話下書き 11 欄の引用・話者分離隔離・鮮度・手入力保護 ----

def _strip_turn(turn: dict) -> dict:
    if not isinstance(turn, dict):
        raise ValueError("invalid_fields")
    return {k: v for k, v in turn.items() if k in _ALLOWED_TURN_KEYS and k not in SPEAKER_PROJECTION_KEYS}


def strip_speaker_projection_from_draft_input(data):
    """初版下書き入力から話者投影（speaker_label・diarization・候補等）を完全に除外した写しを返す。"""
    if isinstance(data, (list, tuple)):
        return [_strip_turn(row) for row in data]
    if isinstance(data, dict):
        cleaned = {}
        for key, value in data.items():
            if key in SPEAKER_PROJECTION_KEYS or key not in _ALLOWED_MATERIAL_KEYS:
                continue
            if key == "turns":
                if isinstance(value, str):
                    try:
                        parsed = strict_json(value)
                    except (ValueError, TypeError, RecursionError):
                        raise ValueError("invalid_fields") from None
                    if not isinstance(parsed, list):
                        raise ValueError("invalid_fields")
                    cleaned["turns"] = canonical([_strip_turn(row) for row in parsed]).decode()
                elif isinstance(value, (list, tuple)):
                    cleaned["turns"] = [_strip_turn(row) for row in value]
                else:
                    raise ValueError("invalid_fields")
            else:
                cleaned[key] = value
        return cleaned
    raise ValueError("invalid_fields")


def draft_evidence_digest(turns, *, drugs=(), background="", issues=(), checks=None) -> str:
    """話者投影を除去した下書き入力の根拠ハッシュを返す。話者投影の追加・変更では一切変わらない。"""
    clean_turns = strip_speaker_projection_from_draft_input(turns)
    payload = {
        "turns": clean_turns,
        "drugs": list(drugs),
        "background": background,
        "issues": list(issues),
        "checks": checks or {},
    }
    return hashlib.sha256(canonical(payload)).hexdigest()


def _drug_tokens(text: str, names) -> list[str]:
    return [terms.compact(word) for kind, _, word in terms.tokens(text, names) if kind == "drug"]


def _numeric_tokens(text: str, names) -> list[tuple[str, str]]:
    return [(kind, terms.compact(word)) for kind, _, word in terms.tokens(text, names) if kind != "drug"]


def _contact_field_allowed(field: str, source: str) -> bool:
    if field == "contact_physician":
        if not _PHYSICIAN_TARGET.search(source):
            return False
        if _TEAM_TARGET.search(source) and not _PHYSICIAN_TARGET.search(source):
            return False
        return True
    if field == "contact_team":
        if not _TEAM_TARGET.search(source):
            return False
        if _PRESCRIBER_CONSULT.search(source):
            return False
        return True
    return True


def _validate_refs(refs, turn_map) -> tuple[list[dict], str, bool] | tuple[None, str, bool]:
    if not isinstance(refs, list) or not 1 <= len(refs) <= 2:
        return None, "invalid_refs", False
    normalized = []
    quotes = []
    ref_has_gap = False
    audio_ids = set()
    for ref in refs:
        if not isinstance(ref, dict):
            return None, "invalid_refs", False
        if any(k in SPEAKER_PROJECTION_KEYS for k in ref):
            return None, "speaker_projection_forbidden", False
        quote = ref.get("quote")
        turn_no = ref.get("turn")
        start = ref.get("start")
        end = ref.get("end")
        if (
            not isinstance(quote, str)
            or not quote.strip()
            or not _is_nonneg_int(turn_no)
            or not _is_nonneg_int(start)
            or not _is_int(end)
            or end <= start
        ):
            return None, "invalid_refs", False
        entry = {"turn": turn_no, "start": start, "end": end, "quote": quote}
        for meta_key in ("audio_id", "version", "segment", "created_at", "start_sample"):
            if meta_key in ref and ref[meta_key] is not None:
                entry[meta_key] = ref[meta_key]
        if turn_map is not None:
            row = turn_map.get(turn_no)
            if row is None:
                return None, "invalid_refs", False
            offset = row.get("offset", 0)
            rel_start, rel_end = start - offset, end - offset
            if not (0 <= rel_start < rel_end <= len(row["text"])) or row["text"][rel_start:rel_end] != quote:
                return None, "invalid_refs", False
            for meta_key in ("audio_id", "version", "segment", "created_at", "start_sample"):
                if meta_key in row:
                    if meta_key in entry and entry[meta_key] != row[meta_key]:
                        return None, "invalid_refs", False
                    entry[meta_key] = row[meta_key]
            if row.get("has_gap"):
                ref_has_gap = True
        if "audio_id" in entry:
            audio_ids.add(entry["audio_id"])
        normalized.append(entry)
        quotes.append(quote)
    if len(audio_ids) > 1:
        return None, "invalid_refs", False
    return normalized, "".join(quotes), ref_has_gap


def validate_draft_payload(
    payload,
    *,
    turns=None,
    drugs=(),
    dictionary=(),
    issues=(),
    has_gap: bool = False,
):
    """会話下書き 11 欄の候補を検証し、対象外欄・薬の自動補正・病気/治療の推測・話者投影混入を拒否する。

    処方医相談例外は引用に限り、許可した言い換え以外は照合失敗として引用原文へフォールバックする。
    """
    if isinstance(payload, dict):
        items = payload.get("fields")
        issues = list(issues) + list(payload.get("issues") or ())
        has_gap = bool(has_gap or payload.get("has_gap"))
    else:
        items = payload
    if not isinstance(items, (list, tuple)):
        raise ValueError("invalid_fields")

    clean_turns = strip_speaker_projection_from_draft_input(turns) if turns is not None else None
    turn_map = {row["n"]: row for row in clean_turns} if clean_turns is not None else None
    any_gap = bool(has_gap or any(isinstance(i, dict) and i.get("state") == "gap" for i in issues))
    if clean_turns is not None and any(row.get("has_gap") for row in clean_turns):
        any_gap = True

    names = [*drugs, *dictionary]
    accepted, rejected = [], []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            rejected.append({"index": idx, "field": None, "reason": "invalid_item"})
            continue
        field = item.get("field")
        text = item.get("text")
        if any(k in SPEAKER_PROJECTION_KEYS for k in item):
            rejected.append({"index": idx, "field": field, "reason": "speaker_projection_forbidden"})
            continue
        if not isinstance(field, str) or field not in DRAFT_FIELDS:
            reason = "excluded_field" if field in EXCLUDED_RECORD_FIELDS else "unknown_field"
            rejected.append({"index": idx, "field": field, "reason": reason})
            continue
        if not isinstance(text, str) or not text.strip():
            rejected.append({"index": idx, "field": field, "reason": "empty_text"})
            continue
        refs, source_or_reason, ref_gap = _validate_refs(item.get("refs"), turn_map)
        if refs is None:
            rejected.append({"index": idx, "field": field, "reason": source_or_reason})
            continue
        source = source_or_reason
        if _DISALLOWED_SOURCE.search(source):
            rejected.append({"index": idx, "field": field, "reason": "disallowed_source"})
            continue
        if _ANONYMOUS_SPEAKER_INLINE.search(text):
            rejected.append({"index": idx, "field": field, "reason": "speaker_projection_forbidden"})
            continue
        review = conversation._review(source)
        if review == "related" or _SPECULATION_TEXT.search(text):
            rejected.append({"index": idx, "field": field, "reason": "clinical_speculation"})
            continue
        if review == "prescriber":
            if field != "contact_physician" or not _PRESCRIBER_CONSULT.search(source):
                rejected.append({"index": idx, "field": field, "reason": "prescriber_exception_only"})
                continue
        elif not _contact_field_allowed(field, source):
            rejected.append({"index": idx, "field": field, "reason": "contact_target_mismatch"})
            continue
        if _drug_tokens(text, names) != _drug_tokens(source, names):
            rejected.append({"index": idx, "field": field, "reason": "drug_auto_correction"})
            continue
        if _numeric_tokens(text, names) != _numeric_tokens(source, names):
            rejected.append({"index": idx, "field": field, "reason": "fact_mismatch"})
            continue

        # 処方医相談例外は引用に限り、その他は許可した言い換えのみ（照合失敗は引用へフォールバック）。
        is_prescriber_change = field == "contact_physician" and bool(summary.CHANGE.search("".join(source.split())))
        if is_prescriber_change:
            final_text = source
            verbatim = True
            fallback = text != source
        elif summary.supported(field, text, source, names):
            final_text = text
            verbatim = text == source
            fallback = False
        else:
            final_text = source
            verbatim = True
            fallback = True

        item_gap = bool(any_gap or ref_gap)
        accepted.append({
            "field": field,
            "text": final_text,
            "refs": refs,
            "verbatim": verbatim,
            "fallback_to_quote": fallback,
            "has_gap": item_gap,
        })

    return {
        "ok": len(rejected) == 0,
        "accepted": accepted,
        "rejected": rejected,
        "has_gap": any_gap,
        "incomplete": bool(any_gap or issues),
    }


def guard_draft_insertion(
    current_values: dict,
    draft_payload,
    *,
    manual_fields=None,
    edited_fields=None,
    turns=None,
    drugs=(),
    dictionary=(),
    issues=(),
    has_gap: bool = False,
):
    """手入力済みの欄を遅着下書きで上書きせず、検証済みの 11 欄候補だけを安全に挿入する。"""
    if not isinstance(current_values, dict):
        raise ValueError("invalid_fields")
    validated = validate_draft_payload(
        draft_payload,
        turns=turns,
        drugs=drugs,
        dictionary=dictionary,
        issues=issues,
        has_gap=has_gap,
    )
    protected = set(manual_fields or ()) | set(edited_fields or ())
    merged = dict(current_values)
    inserted_fields = []
    skipped_manual = []
    provenance_entries = []

    by_field = defaultdict(list)
    for item in validated["accepted"]:
        by_field[item["field"]].append(item)

    for field, items in by_field.items():
        existing = merged.get(field) or ""
        if field in protected or (isinstance(existing, str) and existing.strip()):
            skipped_manual.append({"field": field, "reason": "manual_input_preserved"})
            continue
        texts = []
        offset = 0
        for item in items:
            piece = item["text"]
            if piece in texts:
                continue
            if texts:
                offset += 1  # "\n"
            span_start = offset
            span_end = offset + len(piece)
            texts.append(piece)
            offset = span_end
            first_ref = item["refs"][0]
            provenance_entries.append({
                "field": field,
                "origin_kind": "conversation_draft",
                "audio_id": first_ref.get("audio_id"),
                "transcript_version": first_ref.get("version"),
                "segment_n": first_ref.get("segment"),
                "correction_version": 0,
                "span_start": span_start,
                "span_end": span_end,
                "excerpt_digest": _sha256_text(piece),
            })
        if texts:
            merged[field] = "\n".join(texts)
            inserted_fields.append(field)

    return {
        "values": merged,
        "inserted": bool(inserted_fields),
        "inserted_fields": inserted_fields,
        "skipped_manual": skipped_manual,
        "rejected": validated["rejected"],
        "has_gap": validated["has_gap"],
        "incomplete": validated["incomplete"],
        "provenance_entries": provenance_entries,
    }


def is_draft_fresh(db, *, patient_id: int, visit_id: int, snapshot: dict) -> dict:
    """別患者・処方変更・前回記録改訂・同意撤回・訪問拒否・復元保留で古い下書きを拒否する。"""
    if not positive(patient_id) or not positive(visit_id) or not isinstance(snapshot, dict):
        raise ValueError("invalid_fields")
    reasons = []
    if "patient_id" in snapshot and snapshot["patient_id"] != patient_id:
        reasons.append("patient_mismatch")
    if "visit_id" in snapshot and snapshot["visit_id"] != visit_id:
        reasons.append("visit_mismatch")

    visit = db.execute(
        f"SELECT visit_id,patient_id,visit_date,start_time,status,version FROM {CARE_VISITS} "
        "WHERE visit_id=? AND kind GLOB 'pharmacy.*'",
        (visit_id,),
    ).fetchone()
    if visit is None:
        reasons.append("visit_not_found")
        return {"fresh": False, "reasons": reasons}
    if visit["patient_id"] != patient_id:
        if "patient_mismatch" not in reasons:
            reasons.append("patient_mismatch")
    if visit["status"] == "cancelled":
        reasons.append("visit_cancelled")
    if "visit_version" in snapshot and snapshot["visit_version"] != visit["version"]:
        reasons.append("visit_version_changed")

    if audio.restored(db):
        reasons.append("restored_hold")
    if audio.refused(db, visit_id):
        reasons.append("visit_refused")
    holder = consent.recording_consent(db, patient_id)
    if holder is None or ("consent_id" in snapshot and holder["consent_id"] != snapshot["consent_id"]):
        reasons.append("consent_revoked")

    if "rx_versions" in snapshot:
        _, _, rx_versions = terms.prescription(db, patient_id, visit["visit_date"])
        if rx_versions != snapshot["rx_versions"]:
            reasons.append("prescription_changed")

    if "previous_record" in snapshot:
        prev = db.execute(
            "SELECT r.record_id,r.version,v.version FROM pharmacy_visit_records r "
            "JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id "
            "WHERE r.patient_id=? AND r.status='confirmed' AND v.status!='cancelled' AND "
            "(v.visit_date<? OR (v.visit_date=? AND v.start_time<?)) "
            "ORDER BY v.visit_date DESC,v.start_time DESC,v.visit_id DESC LIMIT 1",
            (patient_id, visit["visit_date"], visit["visit_date"], visit["start_time"]),
        ).fetchone()
        current_prev = list(prev[:3]) if prev else None
        if current_prev != snapshot["previous_record"]:
            reasons.append("previous_record_changed")

    if "clips" in snapshot and holder is not None:
        clips = [
            [row["audio_id"], row["version"], row["state"], bool(row["has_gap"])]
            for row in db.execute(
                "SELECT a.audio_id,t.version,t.state,a.has_gap FROM visit_audio a "
                "LEFT JOIN visit_transcripts t USING(audio_id) "
                "WHERE a.visit_id=? AND a.patient_id=? AND a.consent_id=? "
                "AND (a.samples>0 OR a.has_gap OR a.state='recording') ORDER BY a.audio_id",
                (visit_id, patient_id, holder["consent_id"]),
            )
        ]
        if clips != snapshot["clips"]:
            reasons.append("transcript_changed")

    return {"fresh": len(reasons) == 0, "reasons": reasons}


def carry_draft_insertion_provenance_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    record_id: int,
    target_version: int,
    actor: int,
    prior_state: dict | None = None,
    inference_request_id: int | None = None,
    inference_request_ids=(),
    inserted: bool = False,
    inserted_entries=(),
    event_kind: str = "autosave",
    now: float | None = None,
) -> dict:
    """会話下書きを一度でも挿入した事実（inserted）と依頼番号を自動保存・訂正・確定まで引き継ぐ。"""
    if not db.in_transaction:
        raise RuntimeError("transcript provenance write outside transaction")
    if event_kind not in ("create", "autosave", "update", "correct", "confirm"):
        raise ValueError("invalid_fields")
    records.require_actor(db, actor)
    if not positive(patient_id) or not positive(visit_id) or not positive(record_id) or not positive(target_version):
        raise ValueError("invalid_fields")

    prior = prior_state or {}
    req_ids: list[int] = []

    def _add_req(value):
        if positive(value) and value not in req_ids:
            req_ids.append(value)

    _add_req(prior.get("inference_request_id"))
    for key in prior.get("inference_request_ids") or ():
        _add_req(key)
    _add_req(inference_request_id)
    for key in inference_request_ids or ():
        _add_req(key)

    audit_has_conv = False
    for row in db.execute(
        "SELECT after_json FROM audit_events WHERE entity_id=? "
        "AND kind IN ('visit_record.create','visit_record.update','visit_record.confirm','visit_record.correct') "
        "ORDER BY event_id",
        (record_id,),
    ):
        try:
            data = json.loads(row["after_json"] or "{}")
        except ValueError:
            continue
        for key in data.get("inference_requests", [data.get("inference_request")]):
            if positive(key):
                _add_req(key)
                req_row = db.execute(
                    "SELECT json_extract(after_json,'$.purpose') AS purpose FROM audit_events "
                    "WHERE event_id=? AND kind='inference.request'",
                    (key,),
                ).fetchone()
                if req_row is None or req_row["purpose"] != "pharmacy.visit_memo":
                    audit_has_conv = True

    existing_prov = []
    if table_exists(db, "pharmacy_transcript_provenance"):
        existing_prov = list(db.execute(
            "SELECT * FROM pharmacy_transcript_provenance "
            "WHERE target_kind='record' AND target_id=? ORDER BY provenance_id",
            (record_id,),
        ))
        for prov in existing_prov:
            _add_req(prov["inference_request_id"])

    had_inserted = bool(
        inserted
        or prior.get("inserted")
        or inserted_entries
        or existing_prov
        or audit_has_conv
    )

    now_val = time.time() if now is None else float(now)
    written_ids = []
    primary_req = req_ids[0] if req_ids else None
    for entry in inserted_entries or ():
        if not isinstance(entry, dict):
            raise ValueError("invalid_fields")
        row = record_provenance_tx(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            target_kind="record",
            target_id=record_id,
            target_version=target_version,
            field=entry["field"],
            origin_kind=entry.get("origin_kind", "conversation_draft"),
            actor=actor,
            excerpt_digest=entry.get("excerpt_digest"),
            excerpt=entry.get("excerpt"),
            audio_id=entry.get("audio_id"),
            transcript_version=entry.get("transcript_version"),
            segment_n=entry.get("segment_n"),
            correction_version=entry.get("correction_version"),
            hearing_fact_id=entry.get("hearing_fact_id"),
            inference_request_id=entry.get("inference_request_id") or primary_req,
            span_start=entry.get("span_start"),
            span_end=entry.get("span_end"),
            now=now_val,
        )
        written_ids.append(row["provenance_id"])

    if had_inserted and not written_ids and table_exists(db, "pharmacy_transcript_provenance"):
        already_for_version = db.execute(
            "SELECT 1 FROM pharmacy_transcript_provenance "
            "WHERE target_kind='record' AND target_id=? AND target_version=? LIMIT 1",
            (record_id, target_version),
        ).fetchone()
        if already_for_version is None:
            last_prov = existing_prov[-1] if existing_prov else None
            origin_kind = "manual_edit_of_transcript" if event_kind in ("update", "correct") else "conversation_draft"
            carried_field = last_prov["field"] if last_prov is not None else "record"
            carried_digest = (
                last_prov["excerpt_digest"]
                if last_prov is not None
                else _sha256_text(f"carried:{record_id}:{target_version}:{event_kind}")
            )
            row = record_provenance_tx(
                db,
                patient_id=patient_id,
                visit_id=visit_id,
                target_kind="record",
                target_id=record_id,
                target_version=target_version,
                field=carried_field,
                origin_kind=origin_kind,
                actor=actor,
                excerpt_digest=carried_digest,
                audio_id=last_prov["audio_id"] if last_prov is not None else None,
                transcript_version=last_prov["transcript_version"] if last_prov is not None else None,
                segment_n=last_prov["segment_n"] if last_prov is not None else None,
                correction_version=last_prov["correction_version"] if last_prov is not None else None,
                hearing_fact_id=last_prov["hearing_fact_id"] if last_prov is not None else None,
                inference_request_id=primary_req,
                span_start=None,
                span_end=None,
                now=now_val,
            )
            written_ids.append(row["provenance_id"])

    return {
        "inserted": had_inserted,
        "inference_request_id": primary_req,
        "inference_request_ids": req_ids,
        "provenance_ids": written_ids,
        "event_kind": event_kind,
    }


# ---- VA38 (#1697): source_kind='transcript' 聞き取り出典接続 ----

def format_transcript_field(segment_n: int, correction_version: int) -> str:
    """発言番号と確認版から聞き取り出典の field（seg:<n>:c:<v>）を組み立てる。"""
    if not _is_nonneg_int(segment_n) or not _is_nonneg_int(correction_version):
        raise ValueError("invalid_fields")
    return f"seg:{segment_n}:c:{correction_version}"


def parse_transcript_field(field: str) -> tuple[int, int]:
    """聞き取り出典の field（seg:<n>:c:<v>）を発言番号と確認版の組へ厳密分解する。"""
    if not isinstance(field, str):
        raise ValueError("invalid_fields")
    match = _TRANSCRIPT_FIELD.fullmatch(field)
    if match is None:
        raise ValueError("invalid_fields")
    return int(match.group(1)), int(match.group(2))


def transcript_source_digest(
    audio_id: int,
    transcript_version: int,
    segment_n: int,
    correction_version: int,
    body: str,
) -> str:
    """source_kind='transcript' の聞き取り出典ダイジェストを計算する。"""
    if not positive(audio_id) or not positive(transcript_version) or not isinstance(body, str):
        raise ValueError("invalid_fields")
    field = format_transcript_field(segment_n, correction_version)
    return origins.digest(["transcript", audio_id, transcript_version, field, body])


def _is_anonymous_speaker_label(value: str) -> bool:
    norm = unicodedata.normalize("NFKC", value).strip()
    if not norm:
        return False
    return bool(_ANONYMOUS_SPEAKER.fullmatch(norm) or _ANONYMOUS_SPEAKER_INLINE.search(norm))


def validate_hearing_speaker_not_anonymous(
    speaker: str,
    speaker_name: str = "",
    *,
    subject: str | None = None,
    subject_name: str = "",
) -> None:
    """匿名話者番号（S1・speaker_1・話者1 等）を聞き取り事実の主体・氏名に使うことを拒否する。"""
    if not isinstance(speaker, str) or speaker not in _PEOPLE:
        raise ValueError("invalid_fields")
    if not isinstance(speaker_name, str) or len(speaker_name) > 60 or _is_anonymous_speaker_label(speaker_name):
        raise ValueError("invalid_fields")
    if subject is not None:
        if not isinstance(subject, str) or subject not in _PEOPLE:
            raise ValueError("invalid_fields")
    if not isinstance(subject_name, str) or len(subject_name) > 60 or _is_anonymous_speaker_label(subject_name):
        raise ValueError("invalid_fields")


def _fallback_resolve_transcript_reference(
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
    actor_context,
    allowed,
) -> dict:
    """3C 未統合時のローカル DB フォールバック照合（未訂正版 c:0 のみ安全に照合する）。"""
    base = {
        "ok": False,
        "stale": True,
        "reason": None,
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
    try:
        links.require_patient_scope(db, patient_id, allowed)
    except ValueError as err:
        return base | {"reason": str(err)}
    blocker = audio.caller_blocker(db, actor_context)
    if blocker is not None:
        return base | {"reason": blocker}
    if correction_version != 0:
        return base | {"reason": "correction_resolver_unavailable"}
    row = db.execute(
        "SELECT a.audio_id,a.visit_id,a.patient_id,a.created_at,a.has_gap,a.state,a.samples,"
        "a.delete_after,a.deleted_at,a.purged_at,a.consent_id,"
        "t.version AS transcript_version,t.state AS transcript_state,"
        "s.text AS body "
        "FROM visit_audio a "
        "JOIN visits v ON v.visit_id=a.visit_id AND v.patient_id=a.patient_id "
        "JOIN visit_transcripts t ON t.audio_id=a.audio_id "
        "JOIN visit_transcript_segments s ON s.audio_id=a.audio_id AND s.n=? "
        "WHERE a.audio_id=? AND a.visit_id=? AND a.patient_id=? AND v.status!='cancelled'",
        (segment_n, audio_id, visit_id, patient_id),
    ).fetchone()
    if row is None:
        return base | {"reason": "not_found"}
    if row["transcript_version"] != transcript_version or row["transcript_state"] != "ready":
        return base | {"reason": "transcript_version_changed"}
    body = row["body"]
    if not (0 <= start < end <= len(body)) or not body[start:end].strip():
        return base | {"reason": "invalid_span"}
    expected = transcript_source_digest(audio_id, transcript_version, segment_n, correction_version, body)
    if digest != expected:
        return base | {"reason": "digest_mismatch"}
    return {
        "ok": True,
        "stale": False,
        "reason": None,
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": correction_version,
        "body": body,
        "excerpt": body[start:end],
        "source_digest": expected,
        "is_corrected": False,
        "has_gap": bool(row["has_gap"]),
        "playable": audio.playable(db, row),
        "recorded_at": row["created_at"],
    }


def resolve_hearing_transcript_source(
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
    actor_context,
    allowed,
    resolver=None,
    internal_check: bool = False,
) -> dict:
    """3C の resolve_transcript_reference を通じて聞き取り文字起こし出典の権限・版・指紋・同日訪問を検証する。"""
    if (
        not positive(patient_id)
        or not positive(visit_id)
        or not positive(audio_id)
        or not positive(transcript_version)
        or not _is_nonneg_int(segment_n)
        or not _is_nonneg_int(correction_version)
        or not _is_nonneg_int(start)
        or not _is_int(end)
        or end <= start
        or not _valid_hex64(digest)
    ):
        raise ValueError("invalid_fields")

    field = format_transcript_field(segment_n, correction_version)
    failed = {
        "ok": False,
        "stale": True,
        "reason": "stale",
        "source_kind": "transcript",
        "source_id": audio_id,
        "source_version": transcript_version,
        "field": field,
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": correction_version,
        "is_corrected": correction_version > 0,
        "has_gap": False,
        "playable": False,
        "recorded_at": None,
        "confirmed": False,
        "label": "訪問会話の文字起こし",
    }

    fn = resolver
    if fn is None:
        curation = _resolve_curation_module()
        fn = getattr(curation, "resolve_transcript_reference", None) if curation is not None else None
    if fn is None:
        fn = _fallback_resolve_transcript_reference

    call_kwargs = {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": correction_version,
        "start": start,
        "end": end,
        "digest": digest,
        "actor_context": actor_context,
        "allowed": allowed,
    }
    if internal_check and resolver is None and fn is not _fallback_resolve_transcript_reference:
        call_kwargs["internal_check"] = True
    res = fn(db, **call_kwargs)
    if not isinstance(res, dict):
        return failed | {"reason": "resolver_invalid"}
    if not res.get("ok") or res.get("stale"):
        return failed | {
            "stale": bool(res.get("stale", True)),
            "reason": res.get("reason") or "stale",
            "is_corrected": bool(res.get("is_corrected", correction_version > 0)),
            "has_gap": bool(res.get("has_gap", False)),
            "playable": bool(res.get("playable", False)),
            "recorded_at": res.get("recorded_at"),
        }

    # 同一患者の同日複数訪問・録音・文字版・発言番号・確認版の取り違えを厳密拒否する。
    if (
        res.get("patient_id") != patient_id
        or res.get("visit_id") != visit_id
        or res.get("audio_id") != audio_id
        or res.get("transcript_version") != transcript_version
        or res.get("segment_n") != segment_n
        or res.get("correction_version") != correction_version
    ):
        return failed | {"reason": "origin_mismatch"}

    body = res.get("body")
    if not isinstance(body, str) or end > len(body) or not body[start:end].strip():
        return failed | {"reason": "invalid_span"}

    excerpt = body[start:end]
    if "excerpt" in res and res["excerpt"] is not None and res["excerpt"] != excerpt:
        return failed | {"reason": "excerpt_mismatch"}

    hearing_digest = transcript_source_digest(audio_id, transcript_version, segment_n, correction_version, body)
    res_digest = res.get("source_digest")
    if not _valid_hex64(res_digest):
        return failed | {"reason": "digest_mismatch"}
    if digest != res_digest and digest != hearing_digest:
        return failed | {"reason": "digest_mismatch"}

    return {
        "ok": True,
        "stale": False,
        "reason": None,
        "source_kind": "transcript",
        "source_id": audio_id,
        "source_version": transcript_version,
        "field": field,
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "transcript_version": transcript_version,
        "segment_n": segment_n,
        "correction_version": correction_version,
        "body": body,
        "quote": excerpt,
        "excerpt": excerpt,
        "start": start,
        "end": end,
        "source_digest": hearing_digest,
        "transcript_source_digest": res_digest,
        "is_corrected": bool(res.get("is_corrected", correction_version > 0)),
        "has_gap": bool(res.get("has_gap", False)),
        "playable": bool(res.get("playable", False)),
        "recorded_at": res.get("recorded_at"),
        "confirmed": False,
        "label": "訪問会話の文字起こし",
    }


def _archive_transcript_body(db, fact: dict, *, actor_context=None, allowed=None, resolver=None) -> tuple[str | None, bool, bool]:
    """文字起こし出典の原文と状態（archived_body, is_corrected, stale）を照合する。"""
    try:
        segment_n, correction_version = parse_transcript_field(fact["field"])
    except ValueError:
        return None, False, True

    if resolver is not None or _resolve_curation_module() is not None:
        resolved = resolve_hearing_transcript_source(
            db,
            patient_id=fact["patient_id"],
            visit_id=fact["visit_id"],
            audio_id=fact["source_id"],
            transcript_version=fact["source_version"],
            segment_n=segment_n,
            correction_version=correction_version,
            start=fact["start"],
            end=fact["end"],
            digest=fact["source_digest"],
            actor_context=actor_context,
            allowed=allowed,
            resolver=resolver,
            internal_check=actor_context is None,
        )
        if resolved["ok"]:
            return resolved["body"], resolved["is_corrected"], False
        return None, resolved["is_corrected"], True

    if correction_version == 0 and table_exists(db, "visit_transcript_segments"):
        row = db.execute(
            "SELECT s.text,t.version,t.state FROM visit_audio a "
            "JOIN visit_transcripts t ON t.audio_id=a.audio_id "
            "JOIN visit_transcript_segments s ON s.audio_id=a.audio_id AND s.n=? "
            "WHERE a.audio_id=? AND a.visit_id=? AND a.patient_id=?",
            (segment_n, fact["source_id"], fact["visit_id"], fact["patient_id"]),
        ).fetchone()
        if row is not None and origins.matches(fact, row["text"]) and fact["end"] <= len(row["text"]):
            stale = row["version"] != fact["source_version"] or row["state"] != "ready"
            return row["text"], False, stale
    return None, correction_version > 0, True


def transcript_hearing_origins(
    db,
    record_ids,
    *,
    actor_context=None,
    allowed=None,
    resolver=None,
    include_withdrawn: bool = True,
) -> list[dict]:
    """指定した訪問記録に紐づく source_kind='transcript' 聞き取り出典を過去版・訂正・撤回含めて返す。"""
    keys = sorted({int(k) for k in record_ids if positive(k)})
    if not keys or not table_exists(db, "pharmacy_hearing_facts") or not table_exists(db, "pharmacy_visit_records"):
        return []
    where_withdrawn = "" if include_withdrawn else "AND f.withdrawn=0 "
    rec_cols = {row[1] for row in db.execute("PRAGMA table_info(pharmacy_visit_records)")}
    join_cond = "r.patient_id=f.patient_id AND r.visit_id=f.visit_id" if "visit_id" in rec_cols else "r.patient_id=f.patient_id"
    rows = db.execute(
        "SELECT r.record_id,r.patient_id,f.fact_id,f.version AS fact_version,f.visit_id,f.visit_date,"
        "f.source_kind,f.source_id,f.source_version,f.source_digest,f.field,f.start,f.end,"
        "f.withdrawn,f.supersedes,next.fact_id AS replaced_by "
        "FROM pharmacy_visit_records r "
        f"JOIN pharmacy_hearing_facts f ON {join_cond} "
        "LEFT JOIN pharmacy_hearing_facts next ON next.supersedes=f.fact_id "
        f"WHERE r.record_id IN (SELECT value FROM json_each(?)) AND f.source_kind='transcript' {where_withdrawn}"
        "ORDER BY f.fact_id",
        (json.dumps(keys),),
    ).fetchall()

    results = []
    for row in rows:
        item = dict(row)
        try:
            segment_n, correction_version = parse_transcript_field(item["field"])
        except ValueError:
            segment_n, correction_version = None, None
        archived, is_corrected, resolver_stale = _archive_transcript_body(
            db, item, actor_context=actor_context, allowed=allowed, resolver=resolver
        )
        stale = bool(item["withdrawn"] or item["replaced_by"] is not None or resolver_stale)
        item.update(
            segment_n=segment_n,
            correction_version=correction_version,
            archived=archived,
            draft_spans=None,
            is_corrected=is_corrected,
            stale=stale,
        )
        results.append(item)
    return results


def matches_transcript_origin(
    db,
    fact: dict,
    body: str,
    *,
    actor_context=None,
    allowed=None,
    resolver=None,
    require_current: bool = False,
) -> bool:
    """聞き取り事実が source_kind='transcript' の原文と一致するか（必要なら現行版かも）を検証する。"""
    if not isinstance(fact, dict) or fact.get("source_kind") != "transcript" or not isinstance(body, str):
        return False
    try:
        segment_n, correction_version = parse_transcript_field(fact["field"])
    except (KeyError, ValueError):
        return False
    start, end = fact.get("start"), fact.get("end")
    if not _is_nonneg_int(start) or not _is_int(end) or not (0 <= start < end <= len(body)):
        return False
    if not origins.matches(fact, body):
        return False

    if db is not None and table_exists(db, "visit_audio"):
        audio_row = db.execute(
            "SELECT patient_id,visit_id FROM visit_audio WHERE audio_id=?",
            (fact["source_id"],),
        ).fetchone()
        if audio_row is not None and (
            audio_row["patient_id"] != fact.get("patient_id") or audio_row["visit_id"] != fact.get("visit_id")
        ):
            return False

    if require_current:
        if fact.get("withdrawn") or fact.get("replaced_by"):
            return False
        if db is not None and fact.get("fact_id") and table_exists(db, "pharmacy_hearing_facts"):
            live = db.execute(
                "SELECT f.withdrawn,next.fact_id AS replaced_by FROM pharmacy_hearing_facts f "
                "LEFT JOIN pharmacy_hearing_facts next ON next.supersedes=f.fact_id WHERE f.fact_id=?",
                (fact["fact_id"],),
            ).fetchone()
            if live is None or live["withdrawn"] or live["replaced_by"] is not None:
                return False
        resolved = resolve_hearing_transcript_source(
            db,
            patient_id=fact["patient_id"],
            visit_id=fact["visit_id"],
            audio_id=fact["source_id"],
            transcript_version=fact["source_version"],
            segment_n=segment_n,
            correction_version=correction_version,
            start=start,
            end=end,
            digest=fact["source_digest"],
            actor_context=actor_context,
            allowed=allowed,
            resolver=resolver,
            internal_check=actor_context is None,
        )
        return bool(resolved["ok"] and not resolved["stale"] and resolved.get("body") == body)
    return True


def transcript_reuse_enabled(db) -> bool:
    """新出典（transcript）聞き取り再利用の設定が有効かつ復元保留中でないかを返す（既定 False）。"""
    if audio.restored(db):
        return False
    schema = (
        pharmacy_settings.SETTINGS
        if TRANSCRIPT_REUSE_SETTING in pharmacy_settings.SETTINGS
        else _REUSE_SETTING_SCHEMA
    )
    return homecare_settings.stored_value(db, schema, TRANSCRIPT_REUSE_SETTING) is True


_LOCAL_HEARING_PURPOSES = frozenset({
    "record", "profile", "plan", "carryover", "schedule", "dispensing", "organize",
})


def hearing_fact_reusable(
    db,
    fact: dict,
    *,
    purpose: str | None = None,
    actor_context=None,
    allowed=None,
    internal_check: bool = False,
) -> bool:
    """聞き取り採用経路での transcript 出典再利用可否を共通検証する。"""
    if fact.get("source_kind") != "transcript":
        return True
    if purpose is not None and purpose not in _LOCAL_HEARING_PURPOSES:
        return False
    res = can_reuse_transcript_hearing(
        db,
        patient_id=fact["patient_id"],
        visit_id=fact["visit_id"],
        fact_id=fact["fact_id"],
        destination="local_hearing_reuse",
        internal_check=internal_check,
        actor_context=actor_context,
        allowed=allowed,
    )
    return bool(res.get("allowed"))


def can_reuse_transcript_hearing(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_id: int,
    destination: str,
    actor_context=None,
    allowed=None,
    internal_check: bool = False,
    reselect: dict | None = None,
    resolver=None,
) -> dict:
    """文字起こし出典の聞き取り再利用可否を設定・VA39境界・同意・版整合から判定する。"""
    if not positive(patient_id) or not positive(visit_id) or not positive(fact_id):
        raise ValueError("invalid_fields")
    if destination not in DESTINATION_POLICY:
        raise ValueError("invalid_fields")
    if not transcript_reuse_enabled(db):
        return {"allowed": False, "reason": "transcript_reuse_disabled"}

    policy = DESTINATION_POLICY[destination]
    if policy["mode"] == "deny":
        return {"allowed": False, "reason": policy["reason"]}

    try:
        links.require_patient_scope(db, patient_id, allowed)
    except ValueError as err:
        return {"allowed": False, "reason": str(err)}
    # サインイン情報の欠落は内部処理の根拠にならない。夜間処理・採用済みの参照照合だけが明示する。
    internal_check = internal_check and actor_context is None and destination == "local_hearing_reuse"
    if not internal_check:
        blocker = audio.caller_blocker(db, actor_context)
        if blocker is not None:
            return {"allowed": False, "reason": blocker}

    if audio.restored(db):
        return {"allowed": False, "reason": "restored_hold"}
    if audio.refused(db, visit_id):
        return {"allowed": False, "reason": "visit_refused"}
    if consent.recording_consent(db, patient_id) is None:
        return {"allowed": False, "reason": "consent_revoked"}

    fact = db.execute(
        "SELECT f.*,next.fact_id AS replaced_by FROM pharmacy_hearing_facts f "
        "LEFT JOIN pharmacy_hearing_facts next ON next.supersedes=f.fact_id "
        "WHERE f.fact_id=? AND f.patient_id=? AND f.visit_id=?",
        (fact_id, patient_id, visit_id),
    ).fetchone()
    if fact is None:
        return {"allowed": False, "reason": "not_found"}
    if fact["source_kind"] != "transcript":
        return {"allowed": False, "reason": "invalid_source_kind"}
    if fact["withdrawn"] or fact["replaced_by"] is not None:
        return {"allowed": False, "reason": "fact_stale"}

    try:
        segment_n, correction_version = parse_transcript_field(fact["field"])
    except ValueError:
        return {"allowed": False, "reason": "invalid_field"}

    resolved = resolve_hearing_transcript_source(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        audio_id=fact["source_id"],
        transcript_version=fact["source_version"],
        segment_n=segment_n,
        correction_version=correction_version,
        start=fact["start"],
        end=fact["end"],
        digest=fact["source_digest"],
        actor_context=actor_context,
        allowed=allowed,
        resolver=resolver,
        internal_check=internal_check,
    )
    if not resolved["ok"] or resolved["stale"]:
        return {"allowed": False, "reason": resolved["reason"] or "transcript_stale"}

    if destination != "local_hearing_reuse" and not _reselect_gates_satisfied(reselect):
        return {"allowed": False, "reason": "reselect_verification_required"}
    return {"allowed": True, "reason": None}


# ---- VA39 (#1698): 聞き取り経由含む外部推論・共有・診断からの完全除外 ----

def record_provenance_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    target_kind: str,
    target_id: int,
    target_version: int,
    field: str,
    origin_kind: str,
    actor: int,
    excerpt_digest: str | None = None,
    excerpt: str | None = None,
    audio_id: int | None = None,
    transcript_version: int | None = None,
    segment_n: int | None = None,
    correction_version: int | None = None,
    hearing_fact_id: int | None = None,
    inference_request_id: int | None = None,
    span_start: int | None = None,
    span_end: int | None = None,
    now: float | None = None,
) -> dict:
    """会話由来の保存先・版・範囲を不変台帳 pharmacy_transcript_provenance へ追記する。本文は保存しない。"""
    if not db.in_transaction:
        raise RuntimeError("transcript provenance write outside transaction")
    records.require_actor(db, actor)
    if (
        not positive(patient_id)
        or not positive(visit_id)
        or target_kind not in PROVENANCE_TARGET_KINDS
        or not positive(target_id)
        or not positive(target_version)
        or not isinstance(field, str)
        or not field.strip()
        or len(field) > 120
        or _has_control(field)
        or origin_kind not in PROVENANCE_ORIGIN_KINDS
    ):
        raise ValueError("invalid_fields")

    if (span_start is None) != (span_end is None):
        raise ValueError("invalid_fields")
    if span_start is not None and (not _is_nonneg_int(span_start) or not _is_int(span_end) or span_end <= span_start):
        raise ValueError("invalid_fields")
    for val, allow_zero in (
        (audio_id, False),
        (transcript_version, False),
        (segment_n, True),
        (correction_version, True),
        (hearing_fact_id, False),
        (inference_request_id, False),
    ):
        if val is not None:
            if allow_zero and not _is_nonneg_int(val):
                raise ValueError("invalid_fields")
            if not allow_zero and not positive(val):
                raise ValueError("invalid_fields")

    if excerpt_digest is None:
        if not isinstance(excerpt, str):
            raise ValueError("invalid_fields")
        excerpt_digest = _sha256_text(excerpt)
    elif not _valid_hex64(excerpt_digest):
        raise ValueError("invalid_fields")

    visit = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if visit is None or visit["patient_id"] != patient_id:
        raise ValueError("not_found")

    created_at = time.time() if now is None else float(now)
    prov_id = db.execute(
        "INSERT INTO pharmacy_transcript_provenance("
        "patient_id,visit_id,target_kind,target_id,target_version,field,origin_kind,"
        "audio_id,transcript_version,segment_n,correction_version,hearing_fact_id,"
        "inference_request_id,span_start,span_end,excerpt_digest,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            patient_id,
            visit_id,
            target_kind,
            target_id,
            target_version,
            field,
            origin_kind,
            audio_id,
            transcript_version,
            segment_n,
            correction_version,
            hearing_fact_id,
            inference_request_id,
            span_start,
            span_end,
            excerpt_digest,
            actor,
            created_at,
        ),
    ).lastrowid
    return dict(
        db.execute(
            "SELECT * FROM pharmacy_transcript_provenance WHERE provenance_id=?",
            (prov_id,),
        ).fetchone()
    )


def _record_audit_has_non_memo_inference(db, record_id: int) -> tuple[bool, str | None]:
    """訪問記録の監査に含まれる推論依頼番号に、訪問メモ以外または用途不明があるかを fail-closed 判定する。"""
    if not table_exists(db, "audit_events"):
        return True, "unknown_origin"
    for row in db.execute(
        "SELECT after_json FROM audit_events WHERE entity_id=? "
        "AND kind IN ('visit_record.create','visit_record.update','visit_record.confirm','visit_record.correct') "
        "ORDER BY event_id",
        (record_id,),
    ):
        try:
            data = json.loads(row["after_json"] or "{}")
        except ValueError:
            return True, "unknown_origin"
        raw_reqs = []
        if "inference_requests" in data:
            if not isinstance(data["inference_requests"], list):
                return True, "unknown_origin"
            raw_reqs.extend(data["inference_requests"])
        if "inference_request" in data and data["inference_request"] is not None:
            raw_reqs.append(data["inference_request"])
        for req_id in raw_reqs:
            if not positive(req_id):
                return True, "unknown_origin"
            req = db.execute(
                "SELECT json_extract(after_json,'$.purpose') AS purpose FROM audit_events "
                "WHERE event_id=? AND kind='inference.request'",
                (req_id,),
            ).fetchone()
            if req is None or req["purpose"] is None:
                return True, "unknown_origin"
            if req["purpose"] != "pharmacy.visit_memo":
                return True, "conversation_draft"
    return False, None


def _hearing_uses_transcript_taint(db, record_id: int, *, field: str | None = None, _seen: set[int] | None = None) -> list[dict]:
    """pharmacy_hearing_uses 経由で文字起こし・由来不明・推移的会話由来を持つ採用行を返す。"""
    if not table_exists(db, "pharmacy_hearing_uses") or not table_exists(db, "pharmacy_hearing_facts"):
        return []
    seen = set() if _seen is None else _seen
    seen.add(record_id)
    args: list = [record_id]
    field_sql = ""
    if field is not None:
        field_sql = "AND u.field=? "
        args.append(field)
    rows = db.execute(
        "SELECT u.*,f.source_kind AS fact_source_kind,f.source_id AS fact_source_id,f.fact_id AS resolved_fact_id "
        "FROM pharmacy_hearing_uses u "
        "LEFT JOIN pharmacy_hearing_facts f ON f.fact_id=u.fact_id "
        f"WHERE u.purpose='record' AND u.target_id=? AND u.status='saved' {field_sql}"
        "ORDER BY u.use_id",
        args,
    ).fetchall()
    if not rows:
        return []

    current_by_id = {u["use_id"]: u for u in spans.current(db, [dict(r) for r in rows])}
    tainted = []
    for row in rows:
        use = dict(current_by_id.get(row["use_id"], dict(row)))
        if row["resolved_fact_id"] is None:
            use["taint_reason"] = "unknown_origin"
            tainted.append(use)
            continue
        if row["fact_source_kind"] == "transcript":
            use["taint_reason"] = "transcript_hearing"
            tainted.append(use)
            continue
        if table_exists(db, "pharmacy_transcript_provenance"):
            has_fact_prov = db.execute(
                "SELECT 1 FROM pharmacy_transcript_provenance WHERE hearing_fact_id=? LIMIT 1",
                (row["fact_id"],),
            ).fetchone()
            if has_fact_prov is not None:
                use["taint_reason"] = "reused_transcript"
                tainted.append(use)
                continue
        if row["fact_source_kind"] == "record" and positive(row["fact_source_id"]):
            src_rec = row["fact_source_id"]
            if src_rec not in seen and _record_has_provenance_internal(db, src_rec, field=None, _seen=seen):
                use["taint_reason"] = "reused_transcript"
                tainted.append(use)
                continue
    return tainted


def _transcript_fact_overlaps_record(db, record_row: dict, *, field: str | None = None, resolver=None) -> dict[str, list[tuple[int, int]] | None]:
    """同一訪問の source_kind='transcript' 事実が記録本文と重なる（または原文検証不能）欄を返す。"""
    facts = transcript_hearing_origins(db, [record_row["record_id"]], resolver=resolver, include_withdrawn=True)
    if not facts:
        return {}
    targets = [field] if field is not None else [k for k in TEXT_LIMITS if k in record_row.keys()]
    hits: dict[str, list[tuple[int, int]] | None] = {}
    for target in targets:
        text = record_row.get(target) or ""
        if not text:
            continue
        folded = None
        for fact in facts:
            raw = fact["archived"]
            if raw is None or not origins.matches(fact, raw) or fact["end"] > len(raw):
                # 原文を照合できない場合は fail-closed で欄全体を除外する。
                hits[target] = None
                break
            quotes = origins._quotes(fact, raw)
            if not quotes:
                hits[target] = None
                break
            if folded is None:
                folded = fold_map(text)
            ranges = list(origins._overlaps(folded, quotes))
            if ranges:
                sentence_ranges = list(origins._sentences(text, ranges))
                if target not in hits:
                    hits[target] = []
                if hits[target] is not None:
                    hits[target].extend((a, b) for a, b in sentence_ranges)
    return hits


def _record_has_provenance_internal(db, record_id: int, *, field: str | None = None, _seen: set[int] | None = None) -> bool:
    if not positive(record_id):
        return True
    if not table_exists(db, "pharmacy_visit_records"):
        return True
    rec = db.execute("SELECT * FROM pharmacy_visit_records WHERE record_id=?", (record_id,)).fetchone()
    if rec is None:
        return True  # fail-closed: 記録不明＝由来不明

    has_audit_taint, _ = _record_audit_has_non_memo_inference(db, record_id)
    if has_audit_taint:
        return True

    if table_exists(db, "pharmacy_transcript_provenance"):
        if field is None:
            row = db.execute(
                "SELECT 1 FROM pharmacy_transcript_provenance WHERE target_kind='record' AND target_id=? LIMIT 1",
                (record_id,),
            ).fetchone()
        else:
            row = db.execute(
                "SELECT 1 FROM pharmacy_transcript_provenance "
                "WHERE target_kind='record' AND target_id=? AND (field=? OR origin_kind='unknown') LIMIT 1",
                (record_id, field),
            ).fetchone()
        if row is not None:
            return True

    if _hearing_uses_transcript_taint(db, record_id, field=field, _seen=_seen):
        return True

    if _transcript_fact_overlaps_record(db, dict(rec), field=field):
        return True

    return False


def record_has_transcript_provenance(db, record_id: int, *, field: str | None = None) -> bool:
    """不変台帳・聞き取り事実・聞き取り採用・推論依頼を横断照合し、会話由来または由来不明なら True を返す。"""
    return _record_has_provenance_internal(db, record_id, field=field)


def _strip_ranges(text: str, ranges: list[tuple[int, int]]) -> str:
    cuts = [spans.cut(text, start, end) for start, end in ranges]
    offset, kept = 0, []
    for start, stop in sorted(cuts):
        kept.append(text[offset:start])
        offset = max(offset, stop)
    return "".join(kept) + text[offset:]


def _reselect_gates_satisfied(reselect: dict | None) -> bool:
    if not isinstance(reselect, dict):
        return False
    required = (
        "confirmed_record",
        "human_selected",
        "recipient_reverified",
        "purpose_reverified",
        "procedure_reverified",
    )
    return all(reselect.get(k) is True for k in required)


def _visit_transcript_texts(db, visit_id: int) -> list[str]:
    if not table_exists(db, "visit_audio") or not table_exists(db, "visit_transcript_segments"):
        return []
    texts: list[str] = []
    curation = _resolve_curation_module()
    has_corr = curation is not None and table_exists(db, "visit_transcript_corrections")
    for row in db.execute(
        "SELECT a.audio_id,t.version AS transcript_version,s.n,s.text "
        "FROM visit_audio a JOIN visit_transcripts t USING(audio_id) "
        "JOIN visit_transcript_segments s USING(audio_id) "
        "WHERE a.visit_id=? ORDER BY a.audio_id,s.n",
        (visit_id,),
    ):
        if row["text"]:
            texts.append(row["text"])
        if has_corr:
            corr_rows = db.execute(
                "SELECT * FROM visit_transcript_corrections "
                "WHERE audio_id=? AND transcript_version=? AND segment_n=? ORDER BY version ASC",
                (row["audio_id"], row["transcript_version"], row["n"]),
            ).fetchall()
            if corr_rows:
                active_corr, _, _, _ = curation._replay_corrections(corr_rows)
                try:
                    confirmed_body, _ = curation._build_confirmed_text(row["text"], active_corr)
                    if confirmed_body:
                        texts.append(confirmed_body)
                except ValueError:
                    pass
    return texts


def _check_reselect_clean(
    db, visit_id: int, source: dict, *, record_id: int | None = None, excerpts: tuple[str, ...] = (),
) -> list[dict]:
    """外部向けに選んだ文に会話原文・訂正文抜粋・音声・会話要約・話者名・内部印が混入していないか検査する。

    excerpts は欄の文のうち引用した範囲。職員が加筆しても、会話原文の一部なら除外する。
    """
    violations = []
    raw_segments = [fold_map(t)[0].strip("。、,.!?") for t in _visit_transcript_texts(db, visit_id)]
    raw_segments = [seg for seg in raw_segments if seg]

    def quotes_transcript(text: str, *, excerpt=False) -> bool:
        folded = fold_map(text)[0].strip("。、,.!?")
        # 職員の自由記入欄と違い、選び直した範囲は短くても原文と直接照合できる。
        if excerpt and folded and any(folded in seg for seg in raw_segments):
            return True
        return any(len(seg) >= 4 and (seg in folded or len(folded) >= 6 and folded in seg) for seg in raw_segments)

    # 会話由来の採用範囲・由来台帳が付いた欄も検査対象にする。
    tainted_fields: set[str] = set()
    if record_id is not None:
        if table_exists(db, "pharmacy_transcript_provenance"):
            for prow in db.execute(
                "SELECT field FROM pharmacy_transcript_provenance "
                "WHERE target_kind='record' AND target_id=? AND field<>''",
                (record_id,),
            ):
                tainted_fields.add(prow["field"])
        if table_exists(db, "pharmacy_hearing_uses") and table_exists(db, "pharmacy_hearing_facts"):
            for urow in db.execute(
                "SELECT u.field FROM pharmacy_hearing_uses u JOIN pharmacy_hearing_facts f USING(fact_id) "
                "WHERE u.purpose='record' AND u.target_id=? AND u.status='saved' AND f.source_kind='transcript'",
                (record_id,),
            ):
                tainted_fields.add(urow["field"])
    for key, value in source.items():
        if key in _FORBIDDEN_RESELECT_KEYS:
            violations.append({"field": key, "reason": "forbidden_artifact_field", "scope": "field"})
            continue
        if isinstance(value, (bytes, bytearray)):
            violations.append({"field": key, "reason": "audio_artifact_forbidden", "scope": "field"})
            continue
        if not isinstance(value, str):
            continue
        if _INTERNAL_MARKER.search(value):
            violations.append({"field": key, "reason": "internal_marker_forbidden", "scope": "field"})
            continue
        if _ANONYMOUS_SPEAKER_INLINE.search(value):
            violations.append({"field": key, "reason": "speaker_label_forbidden", "scope": "field"})
            continue
        if key in tainted_fields:
            violations.append({"field": key, "reason": "raw_transcript_excerpt_forbidden", "scope": "field"})
            continue
        if quotes_transcript(value) or any(part in value and quotes_transcript(part, excerpt=True) for part in excerpts):
            violations.append({"field": key, "reason": "raw_transcript_excerpt_forbidden", "scope": "field"})
            continue
    return violations


def report_excerpt_allowed(db, fact, start, end, *, inserted=None):
    """確定記録の由来を照合した後、実際に選んだ範囲を加筆前の文でも照合する。"""
    excerpt = fact["quote"][start:end]
    field = fact["field"] if fact["source_kind"] == "record" else "key_message"
    return not _check_reselect_clean(
        db, fact["visit_id"], {field: inserted if inserted is not None else excerpt}, excerpts=(excerpt,),
    )


def _exclude_all(source: dict, reason: str, *, destination: str, has_provenance: bool) -> dict:
    filtered = {k: "" if isinstance(v, str) else None for k, v in source.items()}
    excluded = [{"field": k, "reason": reason, "scope": "record"} for k in source]
    return {
        "allowed": False,
        "destination": destination,
        "fields": filtered,
        "excluded": excluded,
        "excluded_count": len(excluded),
        "reasons": [reason] if excluded else [],
        "has_transcript_provenance": has_provenance,
    }


def filter_for_cloud_or_share(
    db,
    record_id: int,
    source: dict,
    *,
    destination: str,
    actor_context=None,
    allowed=None,
    reselect: dict | None = None,
    excerpts: tuple[str, ...] = (),
    resolver=None,
) -> dict:
    """非会話メモ処理を守りつつ、会話由来（直接・手動・聞き取り・編集・再利用・由来不明）を宛先規則で除外する。"""
    if destination not in DESTINATION_POLICY or not isinstance(source, dict):
        raise ValueError("invalid_fields")

    policy = DESTINATION_POLICY[destination]
    if not positive(record_id) or not table_exists(db, "pharmacy_visit_records"):
        return _exclude_all(source, "unknown_origin", destination=destination, has_provenance=True)

    rec = db.execute("SELECT * FROM pharmacy_visit_records WHERE record_id=?", (record_id,)).fetchone()
    if rec is None:
        return _exclude_all(source, "unknown_origin", destination=destination, has_provenance=True)
    rec_dict = dict(rec)
    patient_id, visit_id = rec_dict["patient_id"], rec_dict.get("visit_id")

    # 権限変更・患者スコープ外からは過去結果を含めて再露出させない。
    if allowed is not None:
        try:
            links.require_patient_scope(db, patient_id, allowed)
        except ValueError:
            return _exclude_all(source, "permission_changed", destination=destination, has_provenance=True)
    if actor_context is not None and audio.caller_blocker(db, actor_context) is not None:
        return _exclude_all(source, "permission_changed", destination=destination, has_provenance=True)

    has_provenance = record_has_transcript_provenance(db, record_id)

    # 同意撤回・訪問拒否・復元保留時は、会話由来を含む記録を過去結果から再露出させない。
    if has_provenance:
        if audio.restored(db):
            return _exclude_all(source, "restored_hold", destination=destination, has_provenance=True)
        if visit_id is None or audio.refused(db, visit_id):
            return _exclude_all(source, "visit_refused", destination=destination, has_provenance=True)
        if consent.recording_consent(db, patient_id) is None:
            return _exclude_all(source, "consent_revoked", destination=destination, has_provenance=True)

    # 条件付き許可: 人が確認した確定業務記録からの再選択・再検証・汚染検査通過時のみ。
    if policy["mode"] == "conditional":
        if rec_dict.get("status") != "confirmed":
            return _exclude_all(source, "record_not_confirmed", destination=destination, has_provenance=has_provenance)
        if visit_id is None:
            return _exclude_all(source, "unknown_origin", destination=destination, has_provenance=has_provenance)
        if actor_context is None:
            return _exclude_all(source, "permission_changed", destination=destination, has_provenance=has_provenance)
        if not _reselect_gates_satisfied(reselect):
            return _exclude_all(
                source, "reselect_verification_required", destination=destination, has_provenance=has_provenance
            )
        if audio.restored(db):
            return _exclude_all(source, "restored_hold", destination=destination, has_provenance=has_provenance)
        violations = _check_reselect_clean(db, visit_id, source, record_id=record_id, excerpts=excerpts)
        if violations:
            filtered = dict(source)
            reasons = []
            for item in violations:
                f = item["field"]
                filtered[f] = "" if isinstance(filtered.get(f), str) else None
                reasons.append(item["reason"])
            return {
                "allowed": False,
                "destination": destination,
                "fields": filtered,
                "excluded": violations,
                "excluded_count": len(violations),
                "reasons": sorted(set(reasons)),
                "has_transcript_provenance": has_provenance,
            }
        return {
            "allowed": True,
            "destination": destination,
            "fields": dict(source),
            "excluded": [],
            "excluded_count": 0,
            "reasons": [],
            "has_transcript_provenance": has_provenance,
        }

    # 拒否対象宛先（cloud_shorten / cloud_organize / external_ai / auto_notify / share_raw / demo / offsite_backup / diagnostic_log）
    has_audit_taint, audit_reason = _record_audit_has_non_memo_inference(db, record_id)
    if has_audit_taint:
        return _exclude_all(
            source, audit_reason or policy["reason"], destination=destination, has_provenance=True
        )

    prov_rows = []
    if table_exists(db, "pharmacy_transcript_provenance"):
        prov_rows = list(db.execute(
            "SELECT * FROM pharmacy_transcript_provenance "
            "WHERE target_kind='record' AND target_id=? ORDER BY provenance_id",
            (record_id,),
        ))

    uses_tainted = _hearing_uses_transcript_taint(db, record_id)
    overlap_hits = _transcript_fact_overlaps_record(db, rec_dict, resolver=resolver)

    filtered = dict(source)
    excluded = []
    reasons = set()
    field_ranges: dict[str, list[tuple[int, int]]] = defaultdict(list)
    full_clear: dict[str, str] = {}

    # 1. 不変台帳（直接挿入・手動引用・聞き取り経由・編集後・再利用後・由来不明）
    for prov in prov_rows:
        p_field = prov["field"]
        origin = prov["origin_kind"]
        if origin in ("conversation_draft", "unknown") or p_field not in TEXT_LIMITS:
            return _exclude_all(
                source,
                "unknown_origin" if origin == "unknown" else origin,
                destination=destination,
                has_provenance=True,
            )
        if p_field not in source:
            continue
        text = filtered.get(p_field)
        if not isinstance(text, str) or not text:
            continue
        if origin in _FULL_FIELD_ORIGINS:
            full_clear[p_field] = origin
            continue
        start, end = prov["span_start"], prov["span_end"]
        if (
            start is not None
            and end is not None
            and 0 <= start < end <= len(text)
            and _sha256_text(text[start:end]) == prov["excerpt_digest"]
        ):
            field_ranges[p_field].append((start, end))
            reasons.add(origin)
        else:
            # 挿入後の編集等で範囲が一致しない場合は fail-closed で欄全体を除外する。
            full_clear[p_field] = origin

    # 2. pharmacy_hearing_uses 経由の聞き取り採用
    for use in uses_tainted:
        u_field = use["field"]
        taint_reason = use["taint_reason"]
        if u_field not in source:
            continue
        text = filtered.get(u_field)
        if not isinstance(text, str) or not text:
            continue
        if (
            taint_reason == "transcript_hearing"
            and use.get("length", 0) > 0
            and not use.get("removed")
            and spans.adopted(use, text)
        ):
            field_ranges[u_field].append((use["offset"], use["offset"] + use["length"]))
            reasons.add(taint_reason)
        else:
            full_clear[u_field] = taint_reason

    # 3. 同一訪問の source_kind='transcript' 事実の本文一致・照合不能
    for o_field, ranges in overlap_hits.items():
        if o_field not in source:
            continue
        text = filtered.get(o_field)
        if not isinstance(text, str) or not text:
            continue
        if ranges is None:
            full_clear[o_field] = "transcript_origin_unverifiable"
        else:
            field_ranges[o_field].extend(ranges)
            reasons.add("transcript_hearing")

    # 4. 除外の適用
    for field in list(source.keys()):
        if field in full_clear:
            reason = full_clear[field]
            filtered[field] = "" if isinstance(filtered.get(field), str) else None
            excluded.append({"field": field, "reason": reason, "scope": "field"})
            reasons.add(reason)
        elif field in field_ranges and isinstance(filtered.get(field), str) and filtered[field]:
            before = filtered[field]
            after = _strip_ranges(before, field_ranges[field])
            if after != before:
                filtered[field] = after
                reason = next(iter(sorted(reasons))) if reasons else policy["reason"]
                excluded.append({"field": field, "reason": reason, "scope": "span"})

    remaining_text = any(isinstance(v, str) and v.strip() for v in filtered.values())
    return {
        "allowed": remaining_text or not excluded,
        "destination": destination,
        "fields": filtered,
        "excluded": excluded,
        "excluded_count": len(excluded),
        "reasons": sorted(reasons),
        "has_transcript_provenance": has_provenance or bool(excluded),
    }
