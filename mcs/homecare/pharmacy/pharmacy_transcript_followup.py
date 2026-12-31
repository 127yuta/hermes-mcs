"""訪問会話からの約束用件化・宛先別再利用・変更時再確認・次回訪問質問戻しを管理する。

VA44 (#1703)・VA45 (#1704)・VA46 (#1705)・VA47 (#1706) の共通バックエンド。
自動 MCS 投稿・自動電話発信・自動外部通知・自動予定変更・一括確定・一括提供・会話原文の外部直送・
確定済み記録の自動上書きは一切行わない。監査イベントには会話本文や話者名を含めない。
"""
from __future__ import annotations

import calendar
from contextlib import nullcontext
from datetime import date, timedelta
import hashlib
import json
import re
import time
import unicodedata

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_contacts as contacts
import homecare_documents as documents
import homecare_links as links
import homecare_notifications as notifications
import homecare_records as records
from homecare_auth import require_level
from homecare_store import Conflict, audit, read_snapshot, transaction
import homecare_transcript_curation as curation
from homecare_visits import site_today
from mcs_util import payload_hash, positive
import pharmacy_change_documents as change_documents
import pharmacy_hearing_evidence as hearing_evidence
import pharmacy_hearing_spans as hearing_spans
import pharmacy_hearings as hearings
import pharmacy_plan_hearings as plan_hearings
import pharmacy_report_delivery
import pharmacy_reuse as reuse
import pharmacy_visit_report as visit_report
from pharmacy_reuse_writes import AppendedText, append_text
import pharmacy_transcript_sources as transcript_sources
import pharmacy_wishes as wishes
from pharmacy_record_fields import LABELS
from pharmacy_staff import PHARMACIST
from snapshot_access import table_exists

# ---- 共通定数 ----

PROMISE_TARGET_KINDS = ("carryover", "inquiry", "contact", "task")
PROMISE_ASSIGNEE_KINDS = ("pharmacy_staff", "family", "patient", "other", "undecided")
PROMISE_STATUSES = ("open", "answered", "cancelled", "deferred")

SELECTIVE_PURPOSES = ("record", "profile", "plan", "carryover", "doctor", "care_manager")
EXTERNAL_PURPOSES = frozenset({"doctor", "care_manager"})
INTERNAL_PURPOSES = frozenset({"record", "profile", "plan", "carryover"})

RECONFIRM_TARGET_KINDS = ("record", "hearing_use", "report", "promise", "carryover", "plan")
RECONFIRM_STATUSES = ("pending", "resolved", "dismissed")

QUESTION_METHODS = ("patient", "companion", "physical", "phone_ok", "undecided")
QUESTION_METHOD_LABELS = {
    "patient": "本人に確認",
    "companion": "同席者に確認",
    "physical": "現物を確認",
    "phone_ok": "電話で確認可",
    "undecided": "確認方法未定",
}
QUESTION_STATES = ("open", "candidate_resolved", "partial", "answered", "carried_over")
QUESTION_STATE_LABELS = {
    "open": "未確認",
    "candidate_resolved": "解決候補あり（要確認）",
    "partial": "一部回答",
    "answered": "回答済み",
    "carried_over": "次回へ持越し",
}

RECONFIRM_REASON_LABELS = {
    "transcript_corrected": "会話の文字が訂正されました",
    "transcript_reverted": "会話の訂正が元に戻されました",
    "transcript_inaudible": "聞取不能の印が付きました",
    "transcript_needs_check": "要確認の印が付きました",
    "speaker_role_changed": "話者の役割が変わりました",
    "speaker_role_cleared": "話者の役割が取り消されました",
    "segment_speaker_changed": "発言の話者・伝聞区分が変わりました",
    "segment_speaker_cleared": "発言の話者例外が取り消されました",
    "fact_superseded": "聞き取り事実が訂正されました",
    "fact_withdrawn": "聞き取り事実が撤回されました",
    "disclosure_impact": "共有許可・転記範囲の再確認が必要です",
    "prescription_changed": "関連する処方が変更されました",
    "consent_revoked": "録音の同意が取り消されました",
}

_OPERATION_ID_MIN = 8
_OPERATION_ID_MAX = 80

_WEEKDAY_MAP = {"月": 0, "火": 1, "水": 2, "木": 3, "金": 4, "土": 5, "日": 6}
_ISO_DATE_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
_JP_MD_RE = re.compile(r"^(\d{1,2})月(\d{1,2})日$")
_DAYS_AFTER_RE = re.compile(r"^(\d{1,3})日(?:後|以内)$")
_WEEKS_AFTER_RE = re.compile(r"^(\d{1,2})週間(?:後|以内)$")
_MONTHS_AFTER_RE = re.compile(r"^(\d{1,2})(?:か月|ヶ月|カ月|箇月)(?:後|以内)$")
_NEXT_WEEK_WD_RE = re.compile(r"^来週(?:の)?([月火水木金土日])(?:曜日|曜)?$")
_THIS_WEEK_WD_RE = re.compile(r"^今週(?:の)?([月火水木金土日])(?:曜日|曜)?$")
_FOLLOWING_WD_RE = re.compile(r"^(?:次の|今度の)([月火水木金土日])(?:曜日|曜)?$")
_AMBIGUOUS_HINTS = frozenset({
    "来週", "来月", "次回", "次回訪問", "次回訪問時", "今度", "また今度",
    "そのうち", "なるべく早く", "早めに", "近日中", "未定", "確認後", "後日",
})

_FORBIDDEN_AUTO_FLAGS = frozenset({
    "is_doctor_order", "as_doctor_order", "auto_post_mcs", "auto_mcs_post",
    "auto_call", "auto_phone", "auto_notify", "auto_reschedule",
    "auto_confirm", "bulk_confirm", "bulk_provide", "overwrite_confirmed",
})

_WISH_HINTS = re.compile(r"希望|したい|したくない|嫌|いや|やめて|拒否|不安|つらい|困る")
_FAMILY_PRIVATE_HINTS = re.compile(r"家族|家庭|仕事|介護疲れ|相続|金銭|夫婦|嫁|姑|私事|内緒|言わないで")

_GENERIC_ACK_TOKENS = frozenset({
    "承知", "承知しました", "了解", "了解しました", "ありがとう", "ありがとうございます",
    "よろしく", "お願いします", "確認", "確認しました", "連絡", "対応", "次回", "訪問",
    "あり", "なし", "はい", "いいえ", "メモ", "記録", "報告", "予定", "変更", "相談",
})
_TOKEN_SPLIT_RE = re.compile(r"[A-Za-z0-9０-９一-龥ァ-ヶー]{2,}")


# ---- 共通検証ヘルパー ----

def _is_int(value) -> bool:
    return type(value) is int


def _is_nonneg_int(value) -> bool:
    return type(value) is int and value >= 0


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


def _validate_operation_id(operation_id, *, min_len: int = _OPERATION_ID_MIN) -> str:
    if (
        not isinstance(operation_id, str)
        or not (min_len <= len(operation_id) <= _OPERATION_ID_MAX)
        or operation_id != operation_id.strip()
        or _has_control(operation_id)
    ):
        raise records.InvalidFields(["operation_id"])
    return operation_id


def _validate_text(value, field: str, max_len: int, *, required: bool = False, allow_newline: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise records.InvalidFields([field])
    cleaned = value.strip()
    if required and not cleaned:
        raise records.InvalidFields([field])
    if len(cleaned) > max_len or _has_control(cleaned, allow_newline=allow_newline):
        raise records.InvalidFields([field])
    return cleaned


def _require_signed_in(db, actor_context, *, actor: int | None = None, now: float | None = None) -> int:
    now_val = time.time() if now is None else float(now)
    if not isinstance(actor_context, dict):
        raise ValueError("auth_required")
    blocker = audio.caller_blocker(db, actor_context)
    if blocker is not None:
        raise ValueError(blocker)
    if not curation.session_valid(db, actor_context, now_val):
        raise ValueError("auth_required")
    staff_id = actor_context.get("staff_id")
    if not positive(staff_id):
        raise ValueError("auth_required")
    if actor is not None and staff_id != actor:
        raise ValueError("auth_required")
    return staff_id


def _require_scope_and_actor(
    db,
    *,
    patient_id: int,
    visit_id: int | None = None,
    actor: int | None = None,
    actor_context: dict | None = None,
    allowed: set[int] | None = None,
    now: float | None = None,
) -> tuple[int, list[str]]:
    if not positive(patient_id):
        raise records.InvalidFields(["patient_id"])
    if visit_id is not None and not positive(visit_id):
        raise records.InvalidFields(["visit_id"])
    links.require_patient_scope(db, patient_id, allowed)
    if visit_id is not None:
        links.require_row_patient_scope(db, "visits", "visit_id", visit_id, allowed)
    signed_in_actor = _require_signed_in(db, actor_context, actor=actor, now=now)
    effective_actor = signed_in_actor if actor is None else actor
    records.require_actor(db, effective_actor)
    roles = records.qualifications(db, effective_actor)
    if not roles:
        raise ValueError("not_qualified")
    return effective_actor, roles


def _load_visit(db, patient_id: int, visit_id: int) -> dict:
    row = db.execute(
        "SELECT visit_id,patient_id,visit_date,start_time,status,version FROM visits "
        "WHERE visit_id=? AND patient_id=?",
        (visit_id, patient_id),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["status"] == "cancelled":
        raise ValueError("visit_cancelled")
    return dict(row)


def _reject_forbidden_auto_flags(details: dict | None) -> None:
    if not details:
        return
    if not isinstance(details, dict):
        raise records.InvalidFields(["details"])
    for key in _FORBIDDEN_AUTO_FLAGS:
        if details.get(key):
            raise records.InvalidFields([key])


def _normalize_topic_text(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text or "").strip().lower()
    return re.sub(r"[\s　・、。,.!！?？「」『』（）()]+", "", norm)


# ---- VA44 (#1703): 相対期日解決・約束→既存用件化 ----

def _add_months(base: date, months: int) -> date:
    total = (base.month - 1) + months
    year = base.year + total // 12
    month = (total % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(base.day, last_day))


def resolve_relative_due_date(visit_date: str, relative_hint: str | None) -> dict:
    """訪問日を基準に相対的な期日表現を暦日へ解決する。曖昧表現は空欄のまま未定とする。"""
    if not isinstance(visit_date, str) or not records.calendar_date(visit_date):
        raise records.InvalidFields(["visit_date"])
    base = date.fromisoformat(visit_date)
    raw = "" if relative_hint is None else str(relative_hint)
    hint = unicodedata.normalize("NFKC", raw).strip()
    if not hint:
        return {
            "visit_date": visit_date,
            "relative_hint": "",
            "due_on": "",
            "resolved": False,
            "ambiguous": False,
            "basis": "undecided",
            "note": "期日の指定はありません。",
        }

    def _ok(target: date, basis: str, note: str) -> dict:
        return {
            "visit_date": visit_date,
            "relative_hint": hint,
            "due_on": target.isoformat(),
            "resolved": True,
            "ambiguous": False,
            "basis": basis,
            "note": note,
        }

    def _ambiguous(note: str) -> dict:
        return {
            "visit_date": visit_date,
            "relative_hint": hint,
            "due_on": "",
            "resolved": False,
            "ambiguous": True,
            "basis": "undecided",
            "note": note,
        }

    if hint in _AMBIGUOUS_HINTS:
        return _ambiguous("具体的な日付が定まらない表現のため、期日は空欄のままにしています。")

    iso_match = _ISO_DATE_RE.fullmatch(hint)
    if iso_match:
        y, m, d = (int(g) for g in iso_match.groups())
        try:
            target = date(y, m, d)
        except ValueError:
            raise records.InvalidFields(["relative_hint"]) from None
        return _ok(target, "exact_date", f"指定された日付（{target.isoformat()}）を使用します。")

    md_match = _JP_MD_RE.fullmatch(hint)
    if md_match:
        m, d = int(md_match.group(1)), int(md_match.group(2))
        year = base.year
        try:
            candidate = date(year, m, d)
        except ValueError:
            raise records.InvalidFields(["relative_hint"]) from None
        if candidate < base:
            try:
                candidate = date(year + 1, m, d)
            except ValueError:
                raise records.InvalidFields(["relative_hint"]) from None
        return _ok(candidate, "month_day", f"訪問日 {visit_date} 以降の直近該当日から算出しました。")

    if hint in ("今日", "本日", "当日"):
        return _ok(base, "same_day", f"訪問日当日（{visit_date}）を基準にしました。")
    if hint in ("明日", "翌日"):
        return _ok(base + timedelta(days=1), "days_offset", f"訪問日 {visit_date} の翌日から算出しました。")
    if hint in ("明後日", "あさって"):
        return _ok(base + timedelta(days=2), "days_offset", f"訪問日 {visit_date} の2日後から算出しました。")
    if hint in ("月末", "今月末"):
        last_day = calendar.monthrange(base.year, base.month)[1]
        return _ok(date(base.year, base.month, last_day), "month_end", f"訪問月の末日（{base.year}-{base.month:02d}-{last_day:02d}）を算出しました。")

    days_match = _DAYS_AFTER_RE.fullmatch(hint)
    if days_match:
        days = int(days_match.group(1))
        if not 1 <= days <= 365:
            raise records.InvalidFields(["relative_hint"])
        return _ok(base + timedelta(days=days), "days_offset", f"訪問日 {visit_date} から {days} 日後を算出しました。")

    weeks_match = _WEEKS_AFTER_RE.fullmatch(hint)
    if weeks_match:
        weeks = int(weeks_match.group(1))
        if not 1 <= weeks <= 52:
            raise records.InvalidFields(["relative_hint"])
        return _ok(base + timedelta(days=weeks * 7), "weeks_offset", f"訪問日 {visit_date} から {weeks} 週間後を算出しました。")

    months_match = _MONTHS_AFTER_RE.fullmatch(hint)
    if months_match:
        months = int(months_match.group(1))
        if not 1 <= months <= 24:
            raise records.InvalidFields(["relative_hint"])
        return _ok(_add_months(base, months), "months_offset", f"訪問日 {visit_date} から {months} か月後を算出しました。")

    nw_match = _NEXT_WEEK_WD_RE.fullmatch(hint)
    if nw_match:
        wd = _WEEKDAY_MAP[nw_match.group(1)]
        monday_of_visit_week = base - timedelta(days=base.weekday())
        target = monday_of_visit_week + timedelta(days=7 + wd)
        return _ok(target, "next_weekday", f"訪問日 {visit_date} の翌週{nw_match.group(1)}曜日を算出しました。")

    tw_match = _THIS_WEEK_WD_RE.fullmatch(hint)
    if tw_match:
        wd = _WEEKDAY_MAP[tw_match.group(1)]
        monday_of_visit_week = base - timedelta(days=base.weekday())
        target = monday_of_visit_week + timedelta(days=wd)
        if target < base:
            return _ambiguous("訪問日より前の曜日を指しているため、期日は空欄にしました。")
        return _ok(target, "this_weekday", f"訪問日 {visit_date} の週の{tw_match.group(1)}曜日を算出しました。")

    fw_match = _FOLLOWING_WD_RE.fullmatch(hint)
    if fw_match:
        wd = _WEEKDAY_MAP[fw_match.group(1)]
        delta = (wd - base.weekday()) % 7
        delta = 7 if delta == 0 else delta
        return _ok(base + timedelta(days=delta), "following_weekday", f"訪問日 {visit_date} 以降の次の{fw_match.group(1)}曜日を算出しました。")

    return _ambiguous("日付を一意に確定できない表現のため、期日は空欄のままにしています。")


def _verify_existing_promise_target(db, patient_id: int, target_kind: str, target_id: int) -> None:
    table_col = {
        "carryover": ("visit_carryovers", "carryover_id"),
        "inquiry": ("pharmacy_inquiries", "inquiry_id"),
        "contact": ("contact_logs", "contact_id"),
        "task": ("tenant_tasks", "task_id"),
    }[target_kind]
    row = db.execute(
        f"SELECT patient_id FROM {table_col[0]} WHERE {table_col[1]}=?",
        (target_id,),
    ).fetchone()
    if row is None or row["patient_id"] != patient_id:
        raise ValueError("not_found")


def _create_underlying_promise_target_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    target_kind: str,
    summary: str,
    counterparty: str,
    assignee_staff_id: int | None,
    due_on: str,
    actor: int,
    now: float,
    details: dict | None,
) -> int:
    """既存モデル（carryover / inquiry下書き / task非通知 / contact記録）のみローカル作成する。"""
    text = _validate_text(summary, "summary", 200, required=True, allow_newline=True)
    if target_kind == "carryover":
        carry_id = db.execute(
            "INSERT INTO visit_carryovers(patient_id,from_visit_id,body,actor,created_at) VALUES(?,?,?,?,?)",
            (patient_id, visit_id, text, actor, now),
        ).lastrowid
        audit(db, actor, "visit_carryover.add", carry_id, None, {
            "patient_id": patient_id,
            "from_visit_id": visit_id,
            "carryover_id": carry_id,
        })
        return carry_id

    if target_kind == "inquiry":
        # 必ず下書き（status='draft'）として作成し、送信・確定・医師指示化は行わない。
        kind = (details or {}).get("inquiry_kind", "inquiry")
        if kind not in ("inquiry", "proposal"):
            raise records.InvalidFields(["inquiry_kind"])
        category = (details or {}).get("category", "other")
        if category not in ("residual", "duplicate", "interaction", "form", "support", "other"):
            raise records.InvalidFields(["category"])
        target_drug = _validate_text((details or {}).get("target_drug", ""), "target_drug", 100)
        inquiry_id = db.execute(
            "INSERT INTO pharmacy_inquiries("
            "patient_id,kind,category,visit_id,target_drug,content,rationale,to_whom,channel,status,"
            "created_by,created_at,updated_at"
            ") VALUES(?,?,?,?,?,?,'',?,'','draft',?,?,?)",
            (patient_id, kind, category, visit_id, target_drug, text, counterparty[:100], actor, now, now),
        ).lastrowid
        audit(db, actor, "pharmacy.inquiry.save", inquiry_id, None, {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "inquiry_id": inquiry_id,
            "status": "draft",
        })
        return inquiry_id

    if target_kind == "task":
        # 通知自動発火（staff_notifications）を一切起こさずローカルの未着手タスクとして作成する。
        title = _validate_text(text, "summary", 160, required=True)
        priority = (details or {}).get("priority", "normal")
        if priority not in ("low", "normal", "high", "urgent"):
            raise records.InvalidFields(["priority"])
        due_val = due_on if due_on else None
        task_id = db.execute(
            "INSERT INTO tenant_tasks("
            "title,detail,status,priority,assignee_staff_id,created_by,patient_id,visit_id,"
            "checklist_json,due_date,due_time,version,created_at,updated_at"
            ") VALUES(?,?,'open',?,?,?,?,?,'[]',?,'',1,?,?)",
            (title, "", priority, assignee_staff_id, actor, patient_id, visit_id, due_val, now, now),
        ).lastrowid
        audit(db, actor, "task.create", task_id, None, {
            "patient_id": patient_id,
            "visit_id": visit_id,
            "task_id": task_id,
            "status": "open",
            "auto_notify": False,
        })
        return task_id

    # target_kind == "contact": 登録済み宛先を明示しない限り連絡記録を捏造しない。
    raise records.InvalidFields(["target_id"])


def _promise_public(row, *, reported_only: bool, extra: dict | None = None) -> dict:
    item = dict(row)
    item.update({
        "reported_only": reported_only,
        "doctor_order_prohibited": reported_only,
        "auto_actions_executed": 0,
    })
    if extra:
        item.update(extra)
    return item


def find_or_create_promise_link_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_id: int,
    target_kind: str,
    actor: int,
    actor_context: dict | None,
    operation_id: str,
    allowed: set[int] | None = None,
    target_id: int | None = None,
    counterparty: str = "",
    assignee_kind: str = "undecided",
    assignee_staff_id: int | None = None,
    due_on: str = "",
    relative_hint: str | None = None,
    hold_reason: str = "",
    status: str = "open",
    summary: str = "",
    details: dict | None = None,
    now: float | None = None,
) -> dict:
    """選択範囲から既存の次回確認・照会下書き・連絡・タスクへ重複防止・冪等リンクを作成する（VA44）。

    同一患者・訪問・出典・目的の既存用件があれば新規作成せず既存行を返す。
    患者・家族の伝聞を医師指示化せず、相手不明は未定として扱い、自動MCS投稿・電話・通知は一切行わない。
    """
    if not db.in_transaction:
        raise RuntimeError("promise link write outside transaction")
    now_val = time.time() if now is None else float(now)
    _reject_forbidden_auto_flags(details)
    _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        actor=actor,
        actor_context=actor_context,
        allowed=allowed,
        now=now_val,
    )
    operation_id = _validate_operation_id(operation_id)
    if not positive(fact_id):
        raise records.InvalidFields(["fact_id"])
    if target_kind not in PROMISE_TARGET_KINDS:
        raise records.InvalidFields(["target_kind"])
    if assignee_kind not in PROMISE_ASSIGNEE_KINDS:
        raise records.InvalidFields(["assignee_kind"])
    if status not in PROMISE_STATUSES:
        raise records.InvalidFields(["status"])
    if assignee_staff_id is not None:
        if not positive(assignee_staff_id) or assignee_kind != "pharmacy_staff":
            raise records.InvalidFields(["assignee_staff_id"])
        records.require_actor(db, assignee_staff_id)

    counterparty = _validate_text(counterparty, "counterparty", 80)
    if counterparty in ("不明", "未定"):
        counterparty = ""
    hold_reason = _validate_text(hold_reason, "hold_reason", 200)

    visit = _load_visit(db, patient_id, visit_id)
    fact = db.execute(
        "SELECT f.*,next.fact_id AS replaced_by FROM pharmacy_hearing_facts f "
        "LEFT JOIN pharmacy_hearing_facts next ON next.supersedes=f.fact_id "
        "WHERE f.fact_id=? AND f.patient_id=? AND f.visit_id=?",
        (fact_id, patient_id, visit_id),
    ).fetchone()
    if fact is None:
        raise ValueError("not_found")
    if fact["withdrawn"] or fact["replaced_by"] is not None:
        raise Conflict("version_conflict")
    if fact["source_kind"] == "transcript":
        reuse_check = transcript_sources.can_reuse_transcript_hearing(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            fact_id=fact_id,
            destination="local_hearing_reuse",
            actor_context=actor_context,
            allowed=allowed,
            reselect=_LOCAL_REUSE_RESELECT,
        )
        if not reuse_check["allowed"]:
            raise ValueError("copy_not_allowed")
    # 登録先はどれも次回以降に続く用件なので、「次回確認」への利用が許可された聞き取りだけを使う。
    permitted = wishes.permissions(
        db, patient_id, "carryover", [{**dict(fact), "purposes": json.loads(fact["purposes"])}],
    )
    if fact_id not in permitted:
        raise ValueError("copy_not_allowed")

    reported_only = bool(
        fact["certainty"] != "direct"
        or (fact["speaker"] in ("patient", "family", "unknown") and fact["kind"] == "statement")
    )

    due_resolution = None
    due_on = _validate_text(due_on, "due_on", 10)
    if not due_on and relative_hint is not None:
        due_resolution = resolve_relative_due_date(visit["visit_date"], relative_hint)
        due_on = due_resolution["due_on"]
    elif due_on and not records.calendar_date(due_on):
        raise records.InvalidFields(["due_on"])

    # 1. operation_id による冪等再送判定
    by_op = db.execute(
        "SELECT * FROM pharmacy_transcript_promise_links WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if by_op is not None:
        if (
            by_op["actor"] == actor
            and by_op["patient_id"] == patient_id
            and by_op["visit_id"] == visit_id
            and by_op["fact_id"] == fact_id
            and by_op["target_kind"] == target_kind
            and (target_id is None or by_op["target_id"] == target_id)
            and by_op["counterparty"] == counterparty
            and by_op["assignee_kind"] == assignee_kind
            and by_op["due_on"] == due_on
            and by_op["status"] == status
        ):
            return _promise_public(by_op, reported_only=reported_only, extra={
                "created": False,
                "idempotent": True,
                "existing": True,
                "duplicate_prevented": False,
                "due_resolution": due_resolution,
            })
        raise Conflict("version_conflict")

    # 2. 同一患者・訪問・出典・目的の既存アクティブ用件があれば二重登録せず返す
    existing = db.execute(
        "SELECT * FROM pharmacy_transcript_promise_links "
        "WHERE patient_id=? AND visit_id=? AND fact_id=? AND target_kind=? AND status<>'cancelled' "
        "ORDER BY promise_link_id DESC LIMIT 1",
        (patient_id, visit_id, fact_id, target_kind),
    ).fetchone()
    if existing is not None:
        return _promise_public(existing, reported_only=reported_only, extra={
            "created": False,
            "idempotent": False,
            "existing": True,
            "duplicate_prevented": True,
            "due_resolution": due_resolution,
        })

    # 3. 紐付け先の検証またはローカル新規作成（外部自動実行ゼロ）
    if target_id is not None:
        if not positive(target_id):
            raise records.InvalidFields(["target_id"])
        _verify_existing_promise_target(db, patient_id, target_kind, target_id)
        resolved_target_id = target_id
    else:
        resolved_target_id = _create_underlying_promise_target_tx(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            target_kind=target_kind,
            summary=summary,
            counterparty=counterparty,
            assignee_staff_id=assignee_staff_id,
            due_on=due_on,
            actor=actor,
            now=now_val,
            details=details,
        )

    link_id = db.execute(
        "INSERT INTO pharmacy_transcript_promise_links("
        "patient_id,visit_id,fact_id,target_kind,target_id,counterparty,assignee_kind,"
        "assignee_staff_id,due_on,hold_reason,status,operation_id,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            patient_id,
            visit_id,
            fact_id,
            target_kind,
            resolved_target_id,
            counterparty,
            assignee_kind,
            assignee_staff_id,
            due_on,
            hold_reason,
            status,
            operation_id,
            actor,
            now_val,
        ),
    ).lastrowid

    # 監査には会話本文・話者名・自由記述を含めない。
    audit(db, actor, "pharmacy.transcript.promise_link", link_id, None, {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "fact_id": fact_id,
        "target_kind": target_kind,
        "target_id": resolved_target_id,
        "assignee_kind": assignee_kind,
        "assignee_staff_id": assignee_staff_id,
        "due_on": due_on,
        "status": status,
        "reported_only": reported_only,
        "has_counterparty": bool(counterparty),
        "has_hold_reason": bool(hold_reason),
        "operation_id": operation_id,
    })

    row = db.execute(
        "SELECT * FROM pharmacy_transcript_promise_links WHERE promise_link_id=?",
        (link_id,),
    ).fetchone()
    return _promise_public(row, reported_only=reported_only, extra={
        "created": True,
        "idempotent": False,
        "existing": False,
        "duplicate_prevented": False,
        "due_resolution": due_resolution,
    })


def list_promise_links(
    db,
    *,
    patient_id: int,
    visit_id: int | None = None,
    fact_id: int | None = None,
    actor_context: dict | None = None,
    allowed: set[int] | None = None,
) -> dict:
    """患者・訪問に紐づく約束用件リンク一覧を返す。"""
    _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        actor_context=actor_context,
        allowed=allowed,
    )
    where, args = ["l.patient_id=?"], [patient_id]
    if visit_id is not None:
        where.append("l.visit_id=?")
        args.append(visit_id)
    if fact_id is not None:
        if not positive(fact_id):
            raise records.InvalidFields(["fact_id"])
        where.append("l.fact_id=?")
        args.append(fact_id)
    rows = db.execute(
        "SELECT l.*,f.speaker,f.certainty,f.kind AS fact_kind FROM pharmacy_transcript_promise_links l "
        "JOIN pharmacy_hearing_facts f ON f.fact_id=l.fact_id "
        "WHERE " + " AND ".join(where) + " ORDER BY l.promise_link_id DESC",
        args,
    ).fetchall()
    items = []
    for row in rows:
        reported_only = bool(
            row["certainty"] != "direct"
            or (row["speaker"] in ("patient", "family", "unknown") and row["fact_kind"] == "statement")
        )
        base = {k: row[k] for k in row.keys() if k not in ("speaker", "certainty", "fact_kind")}
        items.append(_promise_public(base, reported_only=reported_only))
    return {"patient_id": patient_id, "visit_id": visit_id, "items": items}


# ---- VA45 (#1704): 必要範囲の宛先別再利用 ----

def _load_confirmed_record(db, patient_id: int, visit_id: int, record_id: int | None):
    if record_id is not None:
        if not positive(record_id):
            raise records.InvalidFields(["record_id"])
        row = db.execute(
            "SELECT * FROM pharmacy_visit_records WHERE record_id=? AND patient_id=? AND visit_id=?",
            (record_id, patient_id, visit_id),
        ).fetchone()
        if row is None:
            raise ValueError("not_found")
        return dict(row) if row["status"] == "confirmed" else None
    row = db.execute(
        "SELECT * FROM pharmacy_visit_records WHERE patient_id=? AND visit_id=? AND status='confirmed' "
        "ORDER BY record_id DESC LIMIT 1",
        (patient_id, visit_id),
    ).fetchone()
    return dict(row) if row is not None else None


def _fact_risk_flags(db, patient_id: int, fact: dict, seen_quotes: set[str], has_confirmed_record: bool) -> list[str]:
    flags = []
    quote = fact.get("quote") or ""
    has_wish = False
    if table_exists(db, "pharmacy_wishes"):
        has_wish = db.execute(
            "SELECT 1 FROM pharmacy_wishes WHERE patient_id=? AND fact_id=? LIMIT 1",
            (patient_id, fact["fact_id"]),
        ).fetchone() is not None
    if has_wish or (fact["speaker"] == "patient" and bool(_WISH_HINTS.search(quote))):
        flags.append("personal_wish")
    if fact["speaker"] == "family" or fact["subject"] == "family" or bool(_FAMILY_PRIVATE_HINTS.search(quote)):
        flags.append("family_private")
    if fact["certainty"] != "direct" or (fact["source_kind"] == "transcript" and not has_confirmed_record):
        flags.append("unconfirmed")
    norm_quote = _normalize_topic_text(quote)
    if norm_quote and norm_quote in seen_quotes:
        flags.append("duplicate_utterance")
    elif norm_quote:
        seen_quotes.add(norm_quote)
    return flags


_LOCAL_REUSE_RESELECT = {
    "confirmed_record": True,
    "human_selected": True,
    "recipient_reverified": True,
    "purpose_reverified": True,
    "procedure_reverified": True,
}


def _external_destination_check(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact: dict,
    purpose: str,
    confirmed_record: dict | None,
    is_pharmacist: bool,
    actor_context: dict | None,
    allowed: set[int] | None,
    reselect: dict | None = None,
    selected_quote: str | None = None,
    addition: str = "",
    destination_field: str = "",
    copying: bool = True,
) -> dict:
    """外部の宛先へ採れるかを返す。copying を偽にすると、本文を渡さない見送りとして、写すときだけの再確認を省く。"""
    if not is_pharmacist:
        return {"allowed": False, "reason": "pharmacist_required", "ranges": []}
    if confirmed_record is None:
        return {"allowed": False, "reason": "confirmed_record_required", "ranges": []}
    portions: dict = {}
    permits = wishes.permissions(db, patient_id, purpose, [fact], portions=portions)
    if fact["fact_id"] not in permits:
        return {"allowed": False, "reason": "wish_restricted", "ranges": []}
    c_ranges = hearing_evidence.confirmed_ranges(db, fact, confirmed_record, copying=copying)
    p_ranges = hearing_evidence.permitted_ranges(c_ranges, portions, purpose, fact["fact_id"])
    if not p_ranges:
        return {"allowed": False, "reason": "outside_confirmed_record", "ranges": []}
    eligible = {
        "allowed": True,
        "reason": None,
        "ranges": p_ranges,
        "wish_id": permits[fact["fact_id"]],
        "confirmed_record_id": confirmed_record["record_id"],
        "confirmed_record_version": confirmed_record["version"],
    }
    if not copying:
        return eligible

    # VA39: 外部向けは確定業務記録からの手動再選択・再検証を通過したものだけ許可する。
    effective_reselect = reselect
    confirmed_fields = {
        k: confirmed_record[k]
        for k in ("consultation", "support", "points", "guidance", "condition_change", "adherence")
        if k in confirmed_record and confirmed_record[k] and (fact["source_kind"] != "record" or k == fact["field"])
    }
    if selected_quote is not None:
        if not any(selected_quote in text for text in confirmed_fields.values()):
            return {"allowed": False, "reason": "outside_confirmed_record", "ranges": []}
        inserted_preview = "\n".join(filter(None, (selected_quote, addition.strip())))
        source_field = fact["field"] if fact["source_kind"] == "record" else destination_field or "selected"
        sample_source = {source_field: inserted_preview}
    else:
        sample_source = confirmed_fields
    va39 = transcript_sources.filter_for_cloud_or_share(
        db,
        confirmed_record["record_id"],
        sample_source,
        destination="manual_confirmed_record_reselect",
        actor_context=actor_context,
        allowed=allowed,
        reselect=effective_reselect,
        excerpts=(selected_quote,) if selected_quote is not None else (),
    )
    if not va39["allowed"]:
        reason = va39["reasons"][0] if va39["reasons"] else "va39_excluded"
        return {"allowed": False, "reason": reason, "ranges": [], "va39_excluded": va39["excluded"]}
    return eligible


_RELATION_FOR_PURPOSE = {
    "doctor": frozenset({"physician", "prescribing_physician", "doctor", "primary_physician", "attending_physician"}),
    "care_manager": frozenset({"care_manager", "caremanager"}),
}
_RECORD_EDIT_FIELDS = frozenset({
    "adherence", "storage", "leftover", "concurrent", "condition_change",
    "interactions", "support", "guidance", "consultation", "points",
    "patient_specific", "contact_physician", "contact_team",
})
_PLAN_EDIT_FIELDS = frozenset({"policy", "management", "guidance"})
_PROFILE_EDIT_FIELDS = frozenset({"supplies", "pending", "request"})
_REPORT_EDIT_FIELDS = frozenset({"key_message"})


def _verify_and_apply_reuse_target_tx(
    db,
    registry,
    *,
    patient_id: int,
    visit_id: int,
    purpose: str,
    target_id: int,
    target_version: int,
    field: str,
    inserted: str,
    decision: str,
    actor: int,
    allowed: set[int] | None,
    now_val: float,
) -> tuple[int, int, AppendedText, int | None, int | None, str | None]:
    """保存先テーブルの所属・訪問一致・状態・版・欄を検証し、saved 時は下書き本文を実際に更新する（確定・提供しない）。"""
    if purpose == "record":
        if field not in _RECORD_EDIT_FIELDS:
            raise records.InvalidFields(["field"])
        row = db.execute(
            "SELECT * FROM pharmacy_visit_records WHERE record_id=? AND patient_id=? AND visit_id=?",
            (target_id, patient_id, visit_id),
        ).fetchone()
        if row is None:
            raise ValueError("not_found")
        if row["status"] != "draft" or row["version"] != target_version:
            raise Conflict("version_conflict")
        # 「残薬なし」の判断は人が薬歴で見直す。引用の追加で食い違わせない。
        if decision == "saved" and field == "leftover" and row["leftover_none"]:
            raise Conflict("residual_conflict")
        text = append_text(row[field], inserted)
        next_ver = target_version
        if decision == "saved":
            next_ver = target_version + 1
            cur = db.execute(
                f'UPDATE pharmacy_visit_records SET "{field}"=?, version=?, updated_at=? '
                "WHERE record_id=? AND patient_id=? AND visit_id=? AND version=? AND status='draft'",
                (text.value, next_ver, now_val, target_id, patient_id, visit_id, target_version),
            )
            if cur.rowcount != 1:
                raise Conflict("version_conflict")
        return target_id, next_ver, text, None, None, None

    if purpose == "carryover":
        if field != "body":
            raise records.InvalidFields(["field"])
        text = append_text("", inserted)
        if decision == "saved":
            body_text = inserted.strip()
            if not body_text or len(body_text) > 200:
                raise records.InvalidFields(["start", "end"])
            cid = db.execute(
                "INSERT INTO visit_carryovers(patient_id,from_visit_id,body,actor,created_at) VALUES(?,?,?,?,?)",
                (patient_id, visit_id, body_text, actor, now_val),
            ).lastrowid
            return cid, 1, text.saved_as(body_text), None, None, None
        return target_id, target_version, text, None, None, None

    if purpose == "plan":
        if field not in _PLAN_EDIT_FIELDS:
            raise records.InvalidFields(["field"])
        row = db.execute(
            "SELECT * FROM pharmacy_care_plans WHERE plan_id=? AND patient_id=?",
            (target_id, patient_id),
        ).fetchone()
        if row is None:
            raise ValueError("not_found")
        if row["status"] != "draft" or row["version"] != target_version:
            raise Conflict("version_conflict")
        text = append_text(row[field], inserted)
        next_ver = target_version
        if decision == "saved":
            next_ver = target_version + 1
            cur = db.execute(
                f'UPDATE pharmacy_care_plans SET "{field}"=?, version=?, updated_at=? '
                "WHERE plan_id=? AND patient_id=? AND version=? AND status='draft'",
                (text.value, next_ver, now_val, target_id, patient_id, target_version),
            )
            if cur.rowcount != 1:
                raise Conflict("version_conflict")
        return target_id, next_ver, text, None, None, None

    if purpose == "profile":
        if target_id != patient_id or field not in _PROFILE_EDIT_FIELDS:
            raise records.InvalidFields(["target_id", "field"])
        import homecare_profiles as profiles
        row = records.get(db, "patient", patient_id)
        if row is None:
            raise ValueError("not_found")
        if row["version"] != target_version:
            raise Conflict("version_conflict")
        text = append_text(profiles.for_patient(db, patient_id).get(field), inserted)
        next_ver = target_version
        if decision == "saved":
            updated = records.update_tx(
                db, "patient", patient_id, {"profile": {field: text.value}},
                expected_version=target_version, actor=actor, registry=registry,
            )
            next_ver = updated["version"]
            text = text.saved_as(profiles.for_patient(db, patient_id).get(field, ""))
        return patient_id, next_ver, text, None, None, None

    if purpose in EXTERNAL_PURPOSES:
        if field not in _REPORT_EDIT_FIELDS:
            raise records.InvalidFields(["field"])
        row = db.execute(
            "SELECT document_id,patient_id,visit_id,kind,version,status,draft_json,"
            "recipient_organization_id,recipient_contact_id,recipient_relation "
            "FROM documents WHERE document_id=? AND patient_id=? AND visit_id=?",
            (target_id, patient_id, visit_id),
        ).fetchone()
        if row is None:
            raise ValueError("not_found")
        if row["kind"] != "pharmacy.visit_report":
            raise ValueError("copy_not_allowed")
        if row["status"] not in ("draft", "correcting") or row["version"] != target_version:
            raise Conflict("version_conflict")
        if row["recipient_relation"] not in _RELATION_FOR_PURPOSE[purpose]:
            raise ValueError("copy_not_allowed")
        text = append_text(documents.draft_values(row).get(field), inserted)
        next_ver = target_version
        if decision == "saved":
            updated = documents.save_draft_tx(
                db, registry, target_id, {field: text.value},
                expected_version=target_version, actor=actor, allowed=allowed,
            )
            next_ver = updated["version"]
            text = text.saved_as(updated["values"][field])
        return (
            target_id,
            next_ver,
            text,
            row["recipient_organization_id"],
            row["recipient_contact_id"],
            row["recipient_relation"],
        )

    raise records.InvalidFields(["purpose"])


def _applies_to_target(db, patient_id: int, fact: dict, purpose: str, *, target_id: int | None = None) -> bool:
    """適用期間が保存先の日に掛かるか。日の決め方は pharmacy_reuse の保存先と同じ。計画書を指定しないときは、使える下書きが1件でもあればよい。"""
    if purpose == "profile":
        days = [site_today()]
    elif purpose == "plan":
        days = [
            row["valid_from"] or site_today()
            for row in db.execute(
                "SELECT valid_from FROM pharmacy_care_plans "
                "WHERE patient_id=? AND status='draft' AND (? IS NULL OR plan_id=?)",
                (patient_id, target_id, target_id),
            )
        ] or [site_today()]
    elif purpose == "carryover":
        # 申し送りは、適用が始まる日以降の訪問で使う。
        days = [max(fact["visit_date"], fact["starts_on"] or fact["visit_date"])]
    else:
        days = [fact["visit_date"]]
    return any(hearing_evidence.applicable(fact, day) for day in days)


_SELECTIVE_FIELD_LABELS = {
    "record": {key: label for key, label in LABELS.items() if key in _RECORD_EDIT_FIELDS},
    "profile": reuse._PROFILE,
    "plan": reuse._PLAN,
    "carryover": {"body": "本文"},
    **{purpose: reuse._REPORT for purpose in EXTERNAL_PURPOSES},
}


def _selective_targets(db, fact: dict, purpose: str) -> list[dict]:
    """保存先として選べる下書きの番号・版・名前・欄。無ければ空にし、画面に番号を推測させない。"""
    patient_id, visit_id = fact["patient_id"], fact["visit_id"]
    if purpose == "record":
        found = [
            (row["record_id"], row["version"], "この訪問の記録の下書き")
            for row in db.execute(
                "SELECT record_id,version FROM pharmacy_visit_records "
                "WHERE patient_id=? AND visit_id=? AND status='draft' ORDER BY record_id",
                (patient_id, visit_id),
            )
        ]
    elif purpose == "profile":
        found = [(patient_id, records.get(db, "patient", patient_id)["version"], "患者の基本情報")]
    elif purpose == "plan":
        found = [
            (row["plan_id"], row["version"], f"計画書の下書き（適用開始 {row['valid_from'] or '未定'}）")
            for row in db.execute(
                "SELECT plan_id,version,valid_from FROM pharmacy_care_plans "
                "WHERE patient_id=? AND status='draft' ORDER BY plan_id",
                (patient_id,),
            ).fetchall()
            if _applies_to_target(db, patient_id, fact, purpose, target_id=row["plan_id"])
        ]
    elif purpose == "carryover":
        # 次回確認は保存のたびに新しく登録する。番号は元の訪問で、上書きする相手は無い。
        found = [(visit_id, fact["current_visit_version"], "次回確認（新しく登録）")]
    else:
        found = [
            (row["document_id"], row["version"], "　".join(filter(None, (row["office"], row["contact"]))) + " 宛ての下書き")
            for row in db.execute(
                "SELECT d.document_id,d.version,d.recipient_relation,o.name AS office,c.name AS contact FROM documents d "
                "JOIN organizations o ON o.organization_id=d.recipient_organization_id "
                "LEFT JOIN organization_contacts c ON c.contact_id=d.recipient_contact_id AND c.organization_id=o.organization_id "
                "WHERE d.patient_id=? AND d.visit_id=? AND d.kind='pharmacy.visit_report' "
                "AND d.status IN ('draft','correcting') AND d.binding_json IS NOT NULL ORDER BY d.document_id",
                (patient_id, visit_id),
            )
            if row["recipient_relation"] in _RELATION_FOR_PURPOSE[purpose]
        ]
    fields = [{"field": key, "label": label} for key, label in _SELECTIVE_FIELD_LABELS[purpose].items()]
    return [{"target_id": ident, "target_version": version, "label": label, "fields": fields}
            for ident, version, label in found]


def build_selective_reuse_plan(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_ids,
    record_id: int | None = None,
    actor_context: dict | None = None,
    allowed: set[int] | None = None,
) -> dict:
    """宛先別の個別再利用計画を返す（VA45）。全件初期未選択、一括確定・一括提供は禁止。"""
    actor, roles = _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        actor_context=actor_context,
        allowed=allowed,
    )
    is_pharmacist = PHARMACIST in roles
    visit = _load_visit(db, patient_id, visit_id)
    if not isinstance(fact_ids, (list, tuple)) or not 1 <= len(fact_ids) <= 50:
        raise records.InvalidFields(["fact_ids"])
    ordered_ids: list[int] = []
    for fid in fact_ids:
        if not positive(fid):
            raise records.InvalidFields(["fact_ids"])
        if fid not in ordered_ids:
            ordered_ids.append(fid)

    confirmed_record = _load_confirmed_record(db, patient_id, visit_id, record_id)
    seen_quotes: set[str] = set()
    items = []

    for fid in ordered_ids:
        try:
            fact = hearings.live_fact(db, patient_id, fid)
        except Conflict:
            items.append({
                "fact_id": fid,
                "available": False,
                "default_selected": False,
                "reason": "fact_stale",
                "risk_flags": ["unconfirmed"],
                "destinations": [],
            })
            continue
        if fact["visit_id"] != visit_id:
            raise ValueError("not_found")

        risk_flags = _fact_risk_flags(db, patient_id, fact, seen_quotes, confirmed_record is not None)
        prior_uses = [
            dict(r)
            for r in db.execute(
                "SELECT use_id,operation_id,purpose,target_id,target_version,field,start,end,status,created_at "
                "FROM pharmacy_hearing_uses WHERE patient_id=? AND visit_id=? AND fact_id=? ORDER BY use_id DESC",
                (patient_id, visit_id, fid),
            ).fetchall()
        ]
        saved_keys = {(u["purpose"], u["target_id"], u["field"], u["start"], u["end"]) for u in prior_uses if u["status"] == "saved"}

        destinations = []
        for purpose in SELECTIVE_PURPOSES:
            if purpose not in fact["purposes"]:
                continue
            if not _applies_to_target(db, patient_id, fact, purpose):
                destinations.append({
                    "purpose": purpose,
                    "allowed": False,
                    "default_selected": False,
                    "reason": "outside_period",
                    "requires_individual_operation_id": True,
                    "ranges": [],
                })
                continue
            if purpose in INTERNAL_PURPOSES:
                permits = wishes.permissions(db, patient_id, purpose, [fact])
                if fid not in permits:
                    destinations.append({
                        "purpose": purpose,
                        "allowed": False,
                        "default_selected": False,
                        "reason": "wish_restricted",
                        "requires_individual_operation_id": True,
                        "ranges": [],
                    })
                    continue
                if fact["source_kind"] == "transcript":
                    reuse_check = transcript_sources.can_reuse_transcript_hearing(
                        db,
                        patient_id=patient_id,
                        visit_id=visit_id,
                        fact_id=fid,
                        destination="local_hearing_reuse",
                        actor_context=actor_context,
                        allowed=allowed,
                        reselect=_LOCAL_REUSE_RESELECT,
                    )
                    if not reuse_check["allowed"]:
                        destinations.append({
                            "purpose": purpose,
                            "allowed": False,
                            "default_selected": False,
                            "reason": reuse_check["reason"],
                            "requires_individual_operation_id": True,
                            "ranges": [],
                        })
                        continue
                if purpose == "plan" and not is_pharmacist:
                    destinations.append({
                        "purpose": purpose,
                        "allowed": False,
                        "default_selected": False,
                        "reason": "pharmacist_required",
                        "requires_individual_operation_id": True,
                        "ranges": [],
                    })
                    continue
                destinations.append({
                    "purpose": purpose,
                    "allowed": True,
                    "default_selected": False,
                    "reason": None,
                    "wish_id": permits[fid],
                    "requires_individual_operation_id": True,
                    "already_saved_count": sum(1 for k in saved_keys if k[0] == purpose),
                    "ranges": [[0, len(fact["quote"])]],
                })
            else:
                ext = _external_destination_check(
                    db,
                    patient_id=patient_id,
                    visit_id=visit_id,
                    fact=fact,
                    purpose=purpose,
                    confirmed_record=confirmed_record,
                    is_pharmacist=is_pharmacist,
                    actor_context=actor_context,
                    allowed=allowed,
                    reselect={
                        "confirmed_record": True,
                        "human_selected": True,
                        "recipient_reverified": True,
                        "purpose_reverified": True,
                        "procedure_reverified": True,
                    },
                )
                destinations.append({
                    "purpose": purpose,
                    "allowed": ext["allowed"],
                    "default_selected": False,
                    "reason": ext["reason"],
                    "wish_id": ext.get("wish_id"),
                    "confirmed_record_id": ext.get("confirmed_record_id"),
                    "confirmed_record_version": ext.get("confirmed_record_version"),
                    "requires_individual_operation_id": True,
                    "requires_reselect_verification": True,
                    "already_saved_count": sum(1 for k in saved_keys if k[0] == purpose),
                    "ranges": ext["ranges"],
                })

        for destination in destinations:
            destination["targets"] = _selective_targets(db, fact, destination["purpose"]) if destination["allowed"] else []

        items.append({
            "fact_id": fid,
            "fact_version": fact["version"],
            "source_kind": fact["source_kind"],
            "speaker": fact["speaker"],
            "subject": fact["subject"],
            "certainty": fact["certainty"],
            "quote": fact["quote"],
            "available": True,
            "default_selected": False,
            "risk_flags": risk_flags,
            "destinations": destinations,
            "history": [
                {k: u[k] for k in ("use_id", "purpose", "target_id", "target_version", "field", "start", "end", "status", "created_at")}
                for u in prior_uses
            ],
        })

    return {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "visit_version": visit["version"],
        "actor": actor,
        "confirmed_record_id": confirmed_record["record_id"] if confirmed_record else None,
        "all_default_selected": False,
        "bulk_confirm_allowed": False,
        "bulk_provide_allowed": False,
        "items": items,
    }


def lookup_selective_reuse_receipt(
    db,
    *,
    patient_id: int,
    visit_id: int,
    fact_id: int,
    operation_id: str,
    actor: int,
    actor_context: dict | None,
    allowed: set[int] | None = None,
) -> dict:
    """個別再利用の操作番号に対する保存結果を照会する（再実行防止用）。"""
    _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        actor=actor,
        actor_context=actor_context,
        allowed=allowed,
    )
    operation_id = _validate_operation_id(operation_id, min_len=16)
    if not positive(fact_id):
        raise records.InvalidFields(["fact_id"])
    row = db.execute(
        "SELECT * FROM pharmacy_hearing_uses WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if row is None:
        return {"found": False, "status": "unknown", "operation_id": operation_id, "record": None}
    if (
        row["actor"] != actor
        or row["patient_id"] != patient_id
        or row["visit_id"] != visit_id
        or row["fact_id"] != fact_id
    ):
        raise Conflict("version_conflict")
    return {
        "found": True,
        "status": row["status"],
        "operation_id": operation_id,
        "record": {
            k: row[k]
            for k in (
                "use_id", "operation_id", "patient_id", "visit_id", "visit_version",
                "fact_id", "fact_version", "purpose", "target_id", "target_version",
                "field", "start", "end", "status", "created_at",
            )
        },
    }


def record_selective_reuse_tx(
    db,
    registry,
    *,
    patient_id: int,
    visit_id: int,
    fact_id: int,
    purpose: str,
    target_id: int,
    field: str,
    start: int,
    end: int,
    operation_id: str,
    actor: int,
    actor_context: dict | None,
    allowed: set[int] | None = None,
    record_id: int | None = None,
    target_version: int = 1,
    decision: str = "saved",
    addition: str = "",
    reselect: dict | None = None,
    recipient_organization_id: int | None = None,
    recipient_contact_id: int | None = None,
    recipient_relation: str | None = None,
    details: dict | None = None,
    now: float | None = None,
) -> dict:
    """宛先ごとに1件ずつ個別 operation_id で再利用決定を記録する（VA45）。一括確定・一括提供は禁止。"""
    if not db.in_transaction:
        raise RuntimeError("selective reuse write outside transaction")
    now_val = time.time() if now is None else float(now)
    _reject_forbidden_auto_flags(details)
    _, roles = _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        actor=actor,
        actor_context=actor_context,
        allowed=allowed,
        now=now_val,
    )
    operation_id = _validate_operation_id(operation_id, min_len=16)
    if not positive(fact_id) or not positive(target_id) or not positive(target_version):
        raise records.InvalidFields(["fact_id"])
    if purpose not in SELECTIVE_PURPOSES:
        raise records.InvalidFields(["purpose"])
    field = _validate_text(field, "field", 60, required=True)
    if decision not in ("saved", "rejected"):
        raise records.InvalidFields(["decision"])
    addition = _validate_text(addition, "addition", 500, allow_newline=True)
    if decision == "rejected" and addition:
        raise records.InvalidFields(["addition"])
    if not _is_nonneg_int(start) or not _is_int(end) or end <= start:
        raise records.InvalidFields(["start", "end"])

    visit = _load_visit(db, patient_id, visit_id)
    fact = hearings.live_fact(db, patient_id, fact_id)
    if fact["visit_id"] != visit_id:
        raise ValueError("not_found")
    if end > len(fact["quote"]) or not fact["quote"][start:end].strip():
        raise records.InvalidFields(["start", "end"])

    req_digest = payload_hash({
        "patient_id": patient_id,
        "visit_id": visit_id,
        "fact_id": fact_id,
        "purpose": purpose,
        "target_id": target_id,
        "field": field,
        "start": start,
        "end": end,
        "decision": decision,
        "addition": addition,
    })

    # 1. operation_id 冪等再送チェック
    existing_op = db.execute(
        "SELECT * FROM pharmacy_hearing_uses WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if existing_op is not None:
        if (
            existing_op["actor"] == actor
            and existing_op["patient_id"] == patient_id
            and existing_op["visit_id"] == visit_id
            and existing_op["fact_id"] == fact_id
            and existing_op["purpose"] == purpose
            and existing_op["request_digest"] == req_digest
        ):
            return {
                "use_id": existing_op["use_id"],
                "operation_id": operation_id,
                "patient_id": patient_id,
                "visit_id": visit_id,
                "fact_id": fact_id,
                "purpose": purpose,
                "target_id": existing_op["target_id"],
                "target_version": existing_op["target_version"],
                "field": existing_op["field"],
                "start": existing_op["start"],
                "end": existing_op["end"],
                "status": existing_op["status"],
                "idempotent": True,
                "confirmed": False,
                "provided": False,
                "auto_actions_executed": 0,
            }
        raise Conflict("version_conflict")

    # 2. 同一範囲・宛先の二重保存防止
    if decision == "saved":
        target = {"purpose": purpose, "target_id": target_id, "field": field}
        if reuse.already_saved(db, patient_id, fact_id, target, {"start": start, "end": end}):
            raise Conflict("version_conflict")
        # 期間外の採用を保存すると、訪問記録を確定できなくなる。
        if not _applies_to_target(db, patient_id, fact, purpose, target_id=target_id):
            raise ValueError("copy_not_allowed")

    is_pharmacist = PHARMACIST in roles
    wish_id = 0
    selected_quote = fact["quote"][start:end]
    if purpose in EXTERNAL_PURPOSES:
        if not is_pharmacist:
            raise ValueError("pharmacist_required")
        confirmed_record = _load_confirmed_record(db, patient_id, visit_id, record_id)
        ext = _external_destination_check(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            fact=fact,
            purpose=purpose,
            confirmed_record=confirmed_record,
            is_pharmacist=is_pharmacist,
            actor_context=actor_context,
            allowed=allowed,
            reselect=reselect,
            selected_quote=selected_quote,
            addition=addition,
            destination_field=field,
            copying=decision == "saved",
        )
        if not ext["allowed"]:
            if ext["reason"] == "pharmacist_required":
                raise ValueError("pharmacist_required")
            raise ValueError("copy_not_allowed")
        if not any(a <= start < end <= b for a, b in ext["ranges"]):
            raise ValueError("copy_not_allowed")
        wish_id = ext["wish_id"]
    else:
        if purpose == "plan" and not is_pharmacist:
            raise ValueError("pharmacist_required")
        permits = wishes.permissions(db, patient_id, purpose, [fact])
        if fact_id not in permits:
            raise ValueError("copy_not_allowed")
        wish_id = permits[fact_id]
        if fact["source_kind"] == "transcript":
            reuse_check = transcript_sources.can_reuse_transcript_hearing(
                db,
                patient_id=patient_id,
                visit_id=visit_id,
                fact_id=fact_id,
                destination="local_hearing_reuse",
                actor_context=actor_context,
                allowed=allowed,
                reselect=_LOCAL_REUSE_RESELECT,
            )
            if not reuse_check["allowed"]:
                raise ValueError("copy_not_allowed")

    inserted = "\n".join(filter(None, (selected_quote, addition)))
    resolved_target_id, resolved_target_version, text, doc_org, doc_contact, doc_rel = (
        _verify_and_apply_reuse_target_tx(
            db,
            registry,
            patient_id=patient_id,
            visit_id=visit_id,
            purpose=purpose,
            target_id=target_id,
            target_version=target_version,
            field=field,
            inserted=inserted,
            decision=decision,
            actor=actor,
            allowed=allowed,
            now_val=now_val,
        )
    )
    eff_org = doc_org if doc_org is not None else recipient_organization_id
    eff_contact = doc_contact if doc_contact is not None else recipient_contact_id
    eff_rel = doc_rel if doc_rel is not None else recipient_relation
    # 既存の文に追記した場合も、受領記録と由来台帳が同じ保存先の範囲を指すようにする。
    offset = text.offset
    inserted = text.inserted
    ins_digest = hearing_spans.digest(inserted)
    fld_digest = hearing_spans.digest(text.value)
    use_id = db.execute(
        "INSERT INTO pharmacy_hearing_uses("
        "operation_id,request_digest,patient_id,visit_id,visit_version,fact_id,fact_version,"
        "wish_id,start,end,purpose,target_id,target_version,field,"
        "recipient_organization_id,recipient_contact_id,recipient_relation,"
        "status,offset,length,inserted_digest,field_digest,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            operation_id,
            req_digest,
            patient_id,
            visit_id,
            visit["version"],
            fact_id,
            fact["version"],
            wish_id,
            start,
            end,
            purpose,
            resolved_target_id,
            resolved_target_version,
            field,
            eff_org,
            eff_contact,
            eff_rel,
            decision,
            offset,
            len(inserted),
            ins_digest,
            fld_digest,
            actor,
            now_val,
        ),
    ).lastrowid

    # 報告書へ採った範囲は受領記録と結び付け、元の発言の撤回や変更を確定の前に見つける。
    if decision == "saved" and purpose in EXTERNAL_PURPOSES:
        documents.pin_manual_tx(
            db, registry, resolved_target_id, field, hearing_evidence.HEARING, use_id, actor=actor, allowed=allowed,
        )

    # 会話由来の保存は不変由来台帳（VA39）へも追記する。
    provenance_id = None
    if decision == "saved" and fact["source_kind"] == "transcript" and table_exists(db, "pharmacy_transcript_provenance"):
        seg_n, corr_v = transcript_sources.parse_transcript_field(fact["field"])
        prov_target_kind = "report" if purpose in EXTERNAL_PURPOSES else purpose
        if prov_target_kind not in transcript_sources.PROVENANCE_TARGET_KINDS:
            prov_target_kind = "other"
        prov = transcript_sources.record_provenance_tx(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            target_kind=prov_target_kind,
            target_id=resolved_target_id,
            target_version=resolved_target_version,
            field=field,
            origin_kind="reused_transcript",
            actor=actor,
            excerpt=inserted,
            audio_id=fact["source_id"],
            transcript_version=fact["source_version"],
            segment_n=seg_n,
            correction_version=corr_v,
            hearing_fact_id=fact_id,
            span_start=offset,
            span_end=offset + len(inserted),
            now=now_val,
        )
        provenance_id = prov["provenance_id"]

    # 監査には本文・話者名を載せない。
    audit(db, actor, "pharmacy.transcript.selective_reuse", use_id, None, {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "fact_id": fact_id,
        "purpose": purpose,
        "target_id": resolved_target_id,
        "target_version": resolved_target_version,
        "field": field,
        "start": start,
        "end": end,
        "status": decision,
        "operation_id": operation_id,
        "provenance_id": provenance_id,
    })

    return {
        "use_id": use_id,
        "operation_id": operation_id,
        "patient_id": patient_id,
        "visit_id": visit_id,
        "fact_id": fact_id,
        "purpose": purpose,
        "target_id": resolved_target_id,
        "target_version": resolved_target_version,
        "field": field,
        "start": start,
        "end": end,
        "status": decision,
        "provenance_id": provenance_id,
        "idempotent": False,
        "confirmed": False,
        "provided": False,
        "auto_actions_executed": 0,
    }


# ---- VA46 (#1705): 変更時の影響範囲再確認 ----

def _action_to_reason(action: str) -> str:
    return {
        "correct": "transcript_corrected",
        "revert": "transcript_reverted",
        "inaudible": "transcript_inaudible",
        "needs_check": "transcript_needs_check",
        "speaker_role": "speaker_role_changed",
        "speaker_role_cleared": "speaker_role_cleared",
        "segment_speaker_role": "segment_speaker_changed",
        "segment_speaker_cleared": "segment_speaker_cleared",
    }.get(action, "transcript_corrected")


def _spans_overlap(a_start: int | None, a_end: int | None, b_start: int | None, b_end: int | None) -> bool:
    if a_start is None or a_end is None or b_start is None or b_end is None:
        return True
    return a_start < b_end and b_start < a_end


def _changed_since(impact: dict, segment_n: int, correction_version: int | None, confirmed_at: float) -> bool:
    """人が確かめた後に、その発言へ加わった変更か。

    訂正は版で比べる。話者の変更は訂正の版を持たないので、聞き取りの事実（無ければ出典）を保存した時刻で比べる。
    採用の時刻は使わない。事実の保存から採用までの話者の変更は、採用のときに確かめていないため。同時刻は変更ありとする。
    """
    if impact["segment_n"] is not None and impact["segment_n"] != segment_n:
        return False
    if impact["correction_version"] is None:
        return impact["created_at"] >= confirmed_at
    return correction_version is None or impact["correction_version"] > correction_version


def _raw_span(db, fact: dict, start: int, end: int, *, allowed, now: float) -> tuple[int | None, int | None]:
    """事実の本文の位置を認識原文の位置へ直す。直せないときは範囲不明とし、発言全体の変更を再確認の対象にする。"""
    if not fact["correction_version"]:
        return start, end
    try:
        view = curation.confirmed_segment_view(
            db,
            patient_id=fact["patient_id"],
            visit_id=fact["visit_id"],
            audio_id=fact["source_id"],
            transcript_version=fact["source_version"],
            segment_n=fact["segment_n"],
            correction_version=fact["correction_version"],
            allowed=allowed,
            now=now,
            internal_check=True,
        )
    except ValueError:
        return None, None
    return curation.raw_range_of_confirmed(view["position_map"], start, end) or (None, None)


def _use_target_kind(use: dict) -> str:
    if use["purpose"] in EXTERNAL_PURPOSES:
        return "report"
    return use["purpose"] if use["purpose"] in ("record", "carryover", "plan") else "hearing_use"


def _current_adoptions(db, uses: list[dict], provs: list[dict]) -> tuple[list[dict], list[dict]]:
    """外した引用の受領記録と、その引用から書かれた（自動保存で引き継いだ分を含む）出典を除く。

    台帳は追記専用で、引用を外しても行は残る。同じ文の引用が同じ欄に残っていれば、出典も残す。
    """
    removed = reuse.removed_uses(db, uses)
    plan_removed = plan_hearings.removals(db, sorted({u["target_id"] for u in uses if u["purpose"] == "plan"}))
    removed |= {u["use_id"] for u in uses if u["purpose"] == "plan" and (u["target_id"], u["use_id"]) in plan_removed}

    def quote_key(use):
        return use["fact_id"], _use_target_kind(use), use["target_id"], use["field"], use["inserted_digest"]

    live = [u for u in uses if u["use_id"] not in removed]
    gone = {quote_key(u) for u in uses if u["use_id"] in removed} - {quote_key(u) for u in live}
    return live, [
        p for p in provs
        if (p["hearing_fact_id"], p["target_kind"], p["target_id"], p["field"], p["excerpt_digest"]) not in gone
    ]


def _open_promise_targets(db, patient_id, promises, allowed, registry):
    """追記専用の約束には登録時の状態しかない。用件の現在の状態と版を種類ごとに照合する。"""
    ids = {kind: set() for kind in PROMISE_TARGET_KINDS}
    active = [p for p in promises if p["status"] in ("open", "deferred")]
    for p in active:
        ids[p["target_kind"]].add(p["target_id"])

    targets = {}
    if ids["task"]:
        scope, args = notifications.project_scope_sql(db, "t.project_id", allowed)
        for row in db.execute(
            "SELECT t.task_id,t.status,t.version FROM tenant_tasks t WHERE t.patient_id=? "
            "AND t.task_id IN (SELECT value FROM json_each(?)) AND t.status IN ('open','in_progress') "
            f"AND {scope}", (patient_id, json.dumps(sorted(ids["task"])), *args),
        ):
            targets["task", row["task_id"]] = row["status"], row["version"]
    if ids["inquiry"]:
        for row in db.execute(
            "SELECT i.inquiry_id,i.status,i.version FROM pharmacy_inquiries i "
            "LEFT JOIN pharmacy_prescriptions rx ON rx.prescription_id=i.prescription_id AND rx.patient_id=i.patient_id "
            "WHERE i.patient_id=? AND i.inquiry_id IN (SELECT value FROM json_each(?)) "
            "AND i.status IN ('draft','sent') AND i.answered_at IS NULL AND rx.voided_at IS NULL",
            (patient_id, json.dumps(sorted(ids["inquiry"]))),
        ):
            targets["inquiry", row["inquiry_id"]] = row["status"], row["version"]
    if ids["carryover"]:
        # 訪問の訂正で要再確認になった印は、既存の一覧と同じく完了に数えない。
        for row in db.execute(
            "SELECT c.carryover_id,count(m.mark_id)+1 AS version FROM visit_carryovers c "
            "LEFT JOIN visit_carryover_results m USING(carryover_id) "
            "WHERE c.patient_id=? AND c.carryover_id IN (SELECT value FROM json_each(?)) "
            "GROUP BY c.carryover_id HAVING count(*) FILTER (WHERE m.action != 'carried')=0",
            (patient_id, json.dumps(sorted(ids["carryover"]))),
        ):
            targets["carryover", row["carryover_id"]] = "open", row["version"]
    if ids["contact"]:
        waiting = {r["thread_id"]: r["result"] for r in contacts.waiting_threads(db, registry, site_today(), {patient_id})}
        # 連絡の追記と打ち消しのどちらでも、古い画面からの確認を無効にする。
        for row in db.execute(
            "SELECT c.contact_id,c.thread_id,count(*) AS version FROM contact_logs c "
            "JOIN contact_logs t ON t.thread_id=c.thread_id AND t.patient_id=c.patient_id "
            "WHERE c.patient_id=? AND c.contact_id IN (SELECT value FROM json_each(?)) GROUP BY c.contact_id",
            (patient_id, json.dumps(sorted(ids["contact"]))),
        ):
            if row["thread_id"] in waiting:
                targets["contact", row["contact_id"]] = waiting[row["thread_id"]], row["version"]
    return {
        p["promise_link_id"]: targets[p["target_kind"], p["target_id"]]
        for p in active if (p["target_kind"], p["target_id"]) in targets
    }


def _target_lifecycle(db, patient_id: int, target_kind: str, target_id: int, open_promises: dict) -> dict | None:
    """採用先の状態から 編集中差分提示 / 確定後訂正経路 / 提供済み当時版参照 を区別する。"""
    if target_kind == "record" and table_exists(db, "pharmacy_visit_records"):
        row = db.execute(
            "SELECT status,version FROM pharmacy_visit_records WHERE record_id=? AND patient_id=?",
            (target_id, patient_id),
        ).fetchone()
        if row is not None:
            if row["status"] == "confirmed":
                return {
                    "target_status": "confirmed",
                    "target_version": row["version"],
                    "handling_mode": "confirmed_correction",
                    "handling_label": "確定済み：自動上書きせず訂正経路で再確認",
                    "auto_overwrite_allowed": False,
                }
            return {
                "target_status": row["status"],
                "target_version": row["version"],
                "handling_mode": "editing_diff",
                "handling_label": "編集中：差分を確認して見直し",
                "auto_overwrite_allowed": False,
            }
    if target_kind == "report" and table_exists(db, "documents"):
        row = db.execute(
            "SELECT status,version,confirmed_version,kind,visit_id,period_start,period_end,recipient_organization_id,"
            "recipient_contact_id,recipient_relation FROM documents WHERE document_id=? AND patient_id=?",
            (target_id, patient_id),
        ).fetchone()
        if row is not None:
            provided_on = None
            if table_exists(db, "document_provisions"):
                prov = db.execute(
                    "SELECT p.confirmed_version,p.provided_on FROM document_provisions p "
                    "WHERE p.document_id=? AND p.reverses IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM document_provisions r WHERE r.reverses=p.provision_id) "
                    "ORDER BY p.provision_id DESC LIMIT 1",
                    (target_id,),
                ).fetchone()
                if prov is not None:
                    provided_on = prov["provided_on"]
            if provided_on:
                target = None
                provision_state = pharmacy_report_delivery.VALID
                if row["kind"] == visit_report.KIND:
                    version = db.execute(
                        "SELECT values_json,binding_json,schema_version FROM document_versions WHERE document_id=? AND confirmed_version=?",
                        (target_id, prov["confirmed_version"]),
                    ).fetchone()
                    edition = {**dict(version or {}), "document_id": target_id, "patient_id": patient_id,
                               "kind": row["kind"], "visit_id": row["visit_id"], "period_start": row["period_start"],
                               "period_end": row["period_end"], "recipient_organization_id": row["recipient_organization_id"],
                               "recipient_contact_id": row["recipient_contact_id"], "recipient_relation": row["recipient_relation"],
                               "confirmed_version": prov["confirmed_version"]}
                    target = pharmacy_report_delivery.document_target_date(db, edition)
                    provision_state = pharmacy_report_delivery.state(target, provided_on)
                needs_check = provision_state in (pharmacy_report_delivery.BEFORE, pharmacy_report_delivery.UNKNOWN)
                return {
                    "target_status": "provided",
                    "target_version": row["version"],
                    "provided_on": provided_on,
                    "recorded_provided_on": provided_on,
                    "provision_target_date": target,
                    "provided_date_state": provision_state,
                    "handling_mode": "provided_historical_ref",
                    "handling_label": (f"提供の記録あり（{provided_on}）：日付の確認が必要。当時の版と宛先を確認" if needs_check
                                       else f"提供済み（{provided_on}）：当時の版と宛先を確認"),
                    "auto_overwrite_allowed": False,
                }
            if row["status"] == "confirmed":
                return {
                    "target_status": "confirmed",
                    "target_version": row["version"],
                    "handling_mode": "confirmed_correction",
                    "handling_label": "確定済み：自動上書きせず訂正経路で再確認",
                    "auto_overwrite_allowed": False,
                }
            return {
                "target_status": row["status"],
                "target_version": row["version"],
                "handling_mode": "editing_diff",
                "handling_label": "編集中：差分を確認して見直し",
                "auto_overwrite_allowed": False,
            }
    if target_kind == "plan" and table_exists(db, "pharmacy_care_plans"):
        row = db.execute(
            "SELECT status,version FROM pharmacy_care_plans WHERE plan_id=? AND patient_id=?",
            (target_id, patient_id),
        ).fetchone()
        if row is not None:
            if row["status"] == "confirmed":
                return {
                    "target_status": "confirmed",
                    "target_version": row["version"],
                    "handling_mode": "confirmed_correction",
                    "handling_label": "確定済み：自動上書きせず訂正経路で再確認",
                    "auto_overwrite_allowed": False,
                }
            return {
                "target_status": row["status"],
                "target_version": row["version"],
                "handling_mode": "editing_diff",
                "handling_label": "編集中：差分を確認して見直し",
                "auto_overwrite_allowed": False,
            }
    state = open_promises.get(target_id) if target_kind == "promise" else ("open", 1)
    if state is None:
        return None
    return {
        "target_status": state[0],
        "target_version": state[1],
        "handling_mode": "editing_diff",
        "handling_label": "未解決用件：内容を確認して更新",
        "auto_overwrite_allowed": False,
    }


def _prescription_change_affected_targets(
    db, patient_id: int, audio_created_at: float, document_ids: set[int]
) -> tuple[float | None, set[int]]:
    """録音以降の最新の処方変更時刻と、処方変更が重なっている文書IDを返す。"""
    rx_doc_ids: set[int] = set()
    if document_ids and table_exists(db, "documents"):
        try:
            for item in change_documents.document_reasons(db, patient_id, document_ids, history=True):
                rx_doc_ids.add(item["document_id"])
        except (ValueError, Conflict, KeyError):
            pass
    rx_changed_at = None
    if table_exists(db, "pharmacy_prescriptions"):
        # 取り消しも updated_at を進めるので、録音後の取り消しも変更に数える。
        rx_changed_at = db.execute(
            "SELECT max(updated_at) FROM pharmacy_prescriptions WHERE patient_id=? AND updated_at>=?",
            (patient_id, audio_created_at),
        ).fetchone()[0]
    return rx_changed_at, rx_doc_ids


def compute_change_reconfirmations(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    actor_context: dict | None = None,
    allowed: set[int] | None = None,
    registry=None,
    now: float | None = None,
) -> dict:
    """3C変更影響と採用先受領記録・共有影響を突き合わせ、採用済み影響範囲のみ抽出する（VA46）。

    表示しただけの箇所は除外し、通常の音声保存期限切れは確定事実を否定しない。
    処方変更と重なる場合は両方の理由を併記し、確定原文・確定記録は一切変更しない。
    """
    now_val = time.time() if now is None else float(now)
    _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        actor_context=actor_context,
        allowed=allowed,
        now=now_val,
    )
    if not positive(audio_id):
        raise records.InvalidFields(["audio_id"])
    visit = _load_visit(db, patient_id, visit_id)
    audio_row = db.execute(
        "SELECT * FROM visit_audio WHERE audio_id=? AND visit_id=? AND patient_id=?",
        (audio_id, visit_id, patient_id),
    ).fetchone()
    if audio_row is None:
        raise ValueError("not_found")

    c_holder = consent.recording_consent(db, patient_id)
    consent_revoked = c_holder is None or c_holder["consent_id"] != audio_row["consent_id"]
    normal_expiry = bool(
        not consent_revoked
        and (
            audio_row["delete_after"] <= now_val
            or audio_row["deleted_at"] is not None
            or audio_row["purged_at"] is not None
            or audio_row["state"] == "deleted"
        )
    )

    # 1. 3C transcript_change_impacts を取得
    raw_impacts = curation.transcript_change_impacts(db, patient_id=patient_id, visit_id=visit_id, audio_id=audio_id)

    # 2. 当該録音由来の hearing_facts と採用先を収集
    facts_by_id: dict[int, dict] = {}
    for row in db.execute(
        "SELECT f.*,next.fact_id AS replaced_by,next.withdrawn AS next_withdrawn "
        "FROM pharmacy_hearing_facts f "
        "LEFT JOIN pharmacy_hearing_facts next ON next.supersedes=f.fact_id "
        "WHERE f.patient_id=? AND f.visit_id=? AND f.source_kind='transcript' AND f.source_id=?",
        (patient_id, visit_id, audio_id),
    ).fetchall():
        item = dict(row)
        try:
            seg_n, corr_v = transcript_sources.parse_transcript_field(item["field"])
        except ValueError:
            seg_n, corr_v = None, None
        item["segment_n"] = seg_n
        item["correction_version"] = corr_v
        facts_by_id[item["fact_id"]] = item

    # 採用済み行（pharmacy_hearing_uses, pharmacy_transcript_promise_links, pharmacy_transcript_provenance）
    adopted_uses = []
    if facts_by_id and table_exists(db, "pharmacy_hearing_uses"):
        adopted_uses = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM pharmacy_hearing_uses WHERE patient_id=? AND visit_id=? AND status='saved' "
                "AND fact_id IN (SELECT value FROM json_each(?)) ORDER BY use_id",
                (patient_id, visit_id, json.dumps(sorted(facts_by_id))),
            ).fetchall()
        ]
    adopted_promises = []
    if facts_by_id and table_exists(db, "pharmacy_transcript_promise_links"):
        adopted_promises = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM pharmacy_transcript_promise_links WHERE patient_id=? AND visit_id=? "
                "AND fact_id IN (SELECT value FROM json_each(?)) ORDER BY promise_link_id",
                (patient_id, visit_id, json.dumps(sorted(facts_by_id))),
            ).fetchall()
        ]
    open_promises = _open_promise_targets(db, patient_id, adopted_promises, allowed, registry)
    adopted_provs = []
    if table_exists(db, "pharmacy_transcript_provenance"):
        adopted_provs = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM pharmacy_transcript_provenance WHERE patient_id=? AND visit_id=? AND audio_id=? "
                "AND target_kind IN ('record','report','carryover','plan') ORDER BY provenance_id",
                (patient_id, visit_id, audio_id),
            ).fetchall()
        ]

    adopted_uses, adopted_provs = _current_adoptions(db, adopted_uses, adopted_provs)

    # 採用済み事実 ID と未採用事実（破棄対象）を区別
    adopted_fact_ids = (
        {u["fact_id"] for u in adopted_uses}
        | {p["fact_id"] for p in adopted_promises}
        | {pr["hearing_fact_id"] for pr in adopted_provs if pr["hearing_fact_id"] is not None}
    )
    unadopted_fact_ids = sorted(set(facts_by_id) - adopted_fact_ids)

    # 3. 採用済みターゲットへ変更影響をマッピング（表示しただけの未採用箇所は除外）
    grouped: dict[tuple[int, str, int, str], dict] = {}
    matched_impact_indices: set[int] = set()
    impacts_by_target: dict[tuple[int, str, int, str], set[int]] = {}

    def _add_hit(seg_n: int, target_kind: str, target_id: int, target_field: str, target_version: int, reason: str,
                 fact_id: int | None = None, idx: int | None = None):
        if idx is not None:
            matched_impact_indices.add(idx)
        key = (seg_n, target_kind, target_id, target_field)
        entry = grouped.get(key)
        if entry is None:
            lifecycle = _target_lifecycle(db, patient_id, target_kind, target_id, open_promises)
            # 完了した用件に使った発言も採用済み。閲覧だけの箇所に数えず、再確認からだけ外す。
            if lifecycle is None:
                return
            entry = {
                "patient_id": patient_id,
                "visit_id": visit_id,
                "audio_id": audio_id,
                "segment_n": seg_n,
                "target_kind": target_kind,
                "target_id": target_id,
                "target_field": target_field,
                "target_version": max(target_version, lifecycle["target_version"]),
                "fact_ids": [],
                "reasons": [],
                **lifecycle,
            }
            grouped[key] = entry
        if idx is not None:
            impacts_by_target.setdefault(key, set()).add(idx)
        if fact_id is not None and fact_id not in entry["fact_ids"]:
            entry["fact_ids"].append(fact_id)
        if reason not in entry["reasons"]:
            entry["reasons"].append(reason)

    # 3a. pharmacy_hearing_uses に対する影響
    adopted_spans: dict[tuple[int, str, int, str], list[tuple[int | None, int | None]]] = {}
    for use in adopted_uses:
        fact = facts_by_id.get(use["fact_id"])
        if fact is None or fact["segment_n"] is None:
            continue
        seg_n = fact["segment_n"]
        tk = _use_target_kind(use)
        t_field = use["field"]
        t_id = use["target_id"]
        t_ver = use["target_version"]
        use_start, use_end = _raw_span(
            db, fact, fact["start"] + use["start"], fact["start"] + use["end"], allowed=allowed, now=now_val,
        )
        adopted_spans.setdefault((fact["fact_id"], tk, t_id, t_field), []).append((use_start, use_end))

        for idx, imp in enumerate(raw_impacts):
            if not _changed_since(imp, seg_n, fact["correction_version"], fact["created_at"]):
                continue
            if not _spans_overlap(imp["char_start"], imp["char_end"], use_start, use_end):
                continue
            _add_hit(seg_n, tk, t_id, t_field, t_ver, _action_to_reason(imp["action"]), fact["fact_id"], idx)

        if fact["withdrawn"]:
            _add_hit(seg_n, tk, t_id, t_field, t_ver, "fact_withdrawn", fact["fact_id"])
        elif fact["replaced_by"] is not None:
            reason = "fact_withdrawn" if fact["next_withdrawn"] else "fact_superseded"
            _add_hit(seg_n, tk, t_id, t_field, t_ver, reason, fact["fact_id"])

    # 3b. pharmacy_transcript_promise_links に対する影響
    for pl in adopted_promises:
        fact = facts_by_id.get(pl["fact_id"])
        if fact is None or fact["segment_n"] is None:
            continue
        seg_n = fact["segment_n"]
        fact_start, fact_end = _raw_span(db, fact, fact["start"], fact["end"], allowed=allowed, now=now_val)
        for idx, imp in enumerate(raw_impacts):
            if not _changed_since(imp, seg_n, fact["correction_version"], fact["created_at"]):
                continue
            if not _spans_overlap(imp["char_start"], imp["char_end"], fact_start, fact_end):
                continue
            _add_hit(seg_n, "promise", pl["promise_link_id"], pl["target_kind"], 1, _action_to_reason(imp["action"]), fact["fact_id"], idx)
        if fact["withdrawn"]:
            _add_hit(seg_n, "promise", pl["promise_link_id"], pl["target_kind"], 1, "fact_withdrawn", fact["fact_id"])
        elif fact["replaced_by"] is not None:
            reason = "fact_withdrawn" if fact["next_withdrawn"] else "fact_superseded"
            _add_hit(seg_n, "promise", pl["promise_link_id"], pl["target_kind"], 1, reason, fact["fact_id"])

    # 3c. pharmacy_transcript_provenance（下書き・手動引用由来）に対する影響
    for prov in adopted_provs:
        seg_n = prov["segment_n"]
        if seg_n is None:
            continue
        source_fact = facts_by_id.get(prov["hearing_fact_id"])
        confirmed_at = prov["created_at"] if source_fact is None else source_fact["created_at"]
        # 出典の span は保存先の文中の位置なので使わず、採用の受領記録か事実の範囲で比べる。どちらも無ければ発言全体とみなす。
        spans: list[tuple[int | None, int | None]] = [(None, None)]
        if source_fact is not None and source_fact["segment_n"] == seg_n:
            receipt = (source_fact["fact_id"], prov["target_kind"], prov["target_id"], prov["field"])
            spans = adopted_spans.get(receipt) or [_raw_span(
                db, source_fact, source_fact["start"], source_fact["end"], allowed=allowed, now=now_val,
            )]
        for idx, imp in enumerate(raw_impacts):
            if not _changed_since(imp, seg_n, prov["correction_version"], confirmed_at):
                continue
            if not any(_spans_overlap(imp["char_start"], imp["char_end"], start, end) for start, end in spans):
                continue
            _add_hit(
                seg_n,
                prov["target_kind"],
                prov["target_id"],
                prov["field"],
                prov["target_version"],
                _action_to_reason(imp["action"]),
                prov["hearing_fact_id"],
                idx,
            )

    # 3d. disclosure_impacts（訪問記録から報告書への共有・自動転記影響）
    doc_ids: set[int] = {item["target_id"] for item in grouped.values() if item["target_kind"] == "report"}
    if table_exists(db, "documents") and table_exists(db, "pharmacy_visit_records"):
        rec_rows = db.execute(
            "SELECT record_id,version FROM pharmacy_visit_records WHERE patient_id=? AND visit_id=?",
            (patient_id, visit_id),
        ).fetchall()
        doc_rows = db.execute(
            "SELECT document_id,version,recipient_relation,status,draft_json "
            "FROM documents WHERE patient_id=? AND visit_id=? AND status<>'discarded'",
            (patient_id, visit_id),
        ).fetchall()
        for doc in doc_rows:
            doc_ids.add(doc["document_id"])
            if doc["recipient_relation"] not in hearing_evidence.RELATIONS:
                continue
            try:
                values = json.loads(doc["draft_json"] or "{}") if doc["draft_json"] else {}
            except ValueError:
                values = {}
            for rec in rec_rows:
                try:
                    d_impacts = hearing_evidence.disclosure_impacts(
                        db, rec["record_id"], patient_id, doc["recipient_relation"], values,
                    )
                except Conflict:
                    continue
                for di in d_impacts:
                    if di["source_kind"] == "transcript" and di["source_id"] == audio_id and (di["restricted"] or di["uncertain"]):
                        try:
                            seg_n, _ = transcript_sources.parse_transcript_field(di["source_field"])
                        except ValueError:
                            seg_n = 0
                        _add_hit(seg_n, "report", doc["document_id"], di["field"], doc["version"], "disclosure_impact", di["fact_id"])

    # 4. 処方変更と重なる場合は両方の理由を併記（上書きしない）
    rx_changed_at, rx_doc_ids = _prescription_change_affected_targets(
        db, patient_id, audio_row["created_at"], doc_ids
    )
    for item in grouped.values():
        if (item["target_kind"] == "report" and item["target_id"] in rx_doc_ids) or (
            rx_changed_at is not None and item["target_kind"] in ("record", "report", "plan")
        ):
            if "prescription_changed" not in item["reasons"]:
                item["reasons"].append("prescription_changed")

    # 5. 既存の再確認キュー状態（pending / resolved / dismissed）を照合
    existing_by_key: dict[tuple[int, str, int, str], dict] = {}
    if table_exists(db, "pharmacy_transcript_reconfirmations"):
        for row in db.execute(
            "SELECT * FROM pharmacy_transcript_reconfirmations "
            "WHERE patient_id=? AND visit_id=? AND audio_id=? ORDER BY reconfirm_id ASC",
            (patient_id, visit_id, audio_id),
        ).fetchall():
            k = (row["segment_n"], row["target_kind"], row["target_id"], row["target_field"])
            existing_by_key[k] = dict(row)

    items = []
    for key in sorted(grouped):
        item = grouped[key]
        item["reasons"] = sorted(item["reasons"])
        item["reason_labels"] = [RECONFIRM_REASON_LABELS.get(r, r) for r in item["reasons"]]
        # 時刻も指紋も、この採用先に重なった変更だけから作る。同じ発言の別の部分の変更では、済んだ再確認を戻さない。
        events = [raw_impacts[idx] for idx in sorted(impacts_by_target.get(key, ()))]
        latest_event_at = max((float(imp["created_at"]) for imp in events), default=0.0)
        # 同じ理由のまま処方が再度変わった場合も、済んだ再確認と古い画面の照合値を無効にする。
        rx_event = {}
        if rx_changed_at is not None and "prescription_changed" in item["reasons"]:
            latest_event_at = max(latest_event_at, rx_changed_at)
            rx_event = {"prescription_updated_at": rx_changed_at}
        item["impact_digest"] = hashlib.sha256(
            json.dumps(
                {
                    "segment_n": item["segment_n"],
                    "target_kind": item["target_kind"],
                    "target_id": item["target_id"],
                    "target_field": item["target_field"],
                    "target_version": int(item["target_version"]),
                    "reasons": item["reasons"],
                    **rx_event,
                    "events": [
                        [imp["action"], imp["segment_n"], round(float(imp["created_at"]), 6), imp["correction_version"]]
                        for imp in events
                    ],
                },
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        prev = existing_by_key.get(key)
        if prev is not None:
            prev_reasons = sorted(json.loads(prev["reasons_json"]))
            # 新たな理由増加・同一理由での再訂正・保存先版更新があれば再確認必要（pending）へ戻す
            if (
                prev["status"] in ("resolved", "dismissed")
                and set(item["reasons"]).issubset(set(prev_reasons))
                and int(prev["target_version"]) >= int(item["target_version"])
                and float(prev["created_at"]) >= latest_event_at
            ):
                item["queue_status"] = prev["status"]
            else:
                item["queue_status"] = "pending"
            item["reconfirm_id"] = prev["reconfirm_id"]
        else:
            item["queue_status"] = "pending"
            item["reconfirm_id"] = None
        items.append(item)

    excluded_view_only_count = len(raw_impacts) - len(matched_impact_indices)
    return {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "visit_version": visit["version"],
        "audio_id": audio_id,
        "audio_retention_expired": normal_expiry,
        "consent_revoked": consent_revoked,
        "invalidates_confirmed_facts": False,
        "excluded_view_only_count": excluded_view_only_count,
        "discard_unadopted_fact_ids": unadopted_fact_ids,
        "items": items,
    }


def record_reconfirmation_tx(
    db,
    *,
    patient_id: int,
    visit_id: int,
    audio_id: int,
    segment_n: int,
    target_kind: str,
    target_id: int,
    reasons,
    operation_id: str,
    actor: int,
    actor_context: dict | None,
    allowed: set[int] | None = None,
    target_field: str = "",
    target_version: int = 1,
    status: str = "pending",
    expected_impact_digest: str | None = None,
    registry=None,
    now: float | None = None,
) -> dict:
    """再確認キュー項目を重複防止・理由併記・追記専用で記録する（VA46）。"""
    if not db.in_transaction:
        raise RuntimeError("reconfirmation write outside transaction")
    now_val = time.time() if now is None else float(now)
    _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=visit_id,
        actor=actor,
        actor_context=actor_context,
        allowed=allowed,
        now=now_val,
    )
    operation_id = _validate_operation_id(operation_id)
    if not positive(audio_id) or not _is_nonneg_int(segment_n):
        raise records.InvalidFields(["audio_id"])
    if target_kind not in RECONFIRM_TARGET_KINDS:
        raise records.InvalidFields(["target_kind"])
    if not positive(target_id) or not positive(target_version):
        raise records.InvalidFields(["target_id"])
    if status not in RECONFIRM_STATUSES:
        raise records.InvalidFields(["status"])
    target_field = _validate_text(target_field, "target_field", 60)

    if not isinstance(reasons, (list, tuple)) or not reasons:
        raise records.InvalidFields(["reasons"])
    clean_reasons = sorted({_validate_text(r, "reasons", 60, required=True) for r in reasons})
    reasons_json = json.dumps(clean_reasons, ensure_ascii=False)

    _load_visit(db, patient_id, visit_id)
    audio_row = db.execute(
        "SELECT 1 FROM visit_audio WHERE audio_id=? AND visit_id=? AND patient_id=?",
        (audio_id, visit_id, patient_id),
    ).fetchone()
    if audio_row is None:
        raise ValueError("not_found")

    # 1. operation_id 冪等判定
    by_op = db.execute(
        "SELECT * FROM pharmacy_transcript_reconfirmations WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if by_op is not None:
        if (
            by_op["actor"] == actor
            and by_op["patient_id"] == patient_id
            and by_op["visit_id"] == visit_id
            and by_op["audio_id"] == audio_id
            and by_op["segment_n"] == segment_n
            and by_op["target_kind"] == target_kind
            and by_op["target_id"] == target_id
            and by_op["target_field"] == target_field
            and by_op["status"] == status
        ):
            return dict(by_op) | {
                "reasons": json.loads(by_op["reasons_json"]),
                "created": False,
                "idempotent": True,
                "duplicate_prevented": False,
            }
        raise Conflict("version_conflict")

    # 2. 同一対象への重複 pending 登録防止（理由が増えた場合は両理由を併記して追記）
    latest = db.execute(
        "SELECT * FROM pharmacy_transcript_reconfirmations "
        "WHERE patient_id=? AND visit_id=? AND audio_id=? AND segment_n=? "
        "AND target_kind=? AND target_id=? AND target_field=? "
        "ORDER BY reconfirm_id DESC LIMIT 1",
        (patient_id, visit_id, audio_id, segment_n, target_kind, target_id, target_field),
    ).fetchone()
    if latest is not None and status == "pending" and latest["status"] == "pending":
        prev_reasons = sorted(json.loads(latest["reasons_json"]))
        if set(clean_reasons).issubset(set(prev_reasons)):
            return dict(latest) | {
                "reasons": prev_reasons,
                "created": False,
                "idempotent": False,
                "duplicate_prevented": True,
            }
        clean_reasons = sorted(set(prev_reasons) | set(clean_reasons))
        reasons_json = json.dumps(clean_reasons, ensure_ascii=False)

    # 3. resolved / dismissed 保存時は現在の影響・理由・保存先版を再照合し、古い画面からの誤解決を防ぐ
    if status in ("resolved", "dismissed"):
        current_reconf = compute_change_reconfirmations(
            db,
            patient_id=patient_id,
            visit_id=visit_id,
            audio_id=audio_id,
            actor_context=actor_context,
            allowed=allowed,
            registry=registry,
            now=now_val,
        )
        matched = next(
            (
                item for item in current_reconf["items"]
                if item["segment_n"] == segment_n
                and item["target_kind"] == target_kind
                and item["target_id"] == target_id
                and item["target_field"] == target_field
            ),
            None,
        )
        if matched is None:
            if expected_impact_digest is not None:
                raise Conflict("version_conflict")
        elif (
            not set(matched["reasons"]).issubset(set(clean_reasons))
            or int(matched["target_version"]) > int(target_version)
            or (expected_impact_digest is not None and expected_impact_digest != matched.get("impact_digest"))
        ):
            raise Conflict("version_conflict")

    reconfirm_id = db.execute(
        "INSERT INTO pharmacy_transcript_reconfirmations("
        "patient_id,visit_id,audio_id,segment_n,target_kind,target_id,target_field,"
        "target_version,reasons_json,status,operation_id,actor,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            patient_id,
            visit_id,
            audio_id,
            segment_n,
            target_kind,
            target_id,
            target_field,
            target_version,
            reasons_json,
            status,
            operation_id,
            actor,
            now_val,
        ),
    ).lastrowid

    # 監査には本文・話者名を載せない。
    audit(db, actor, "pharmacy.transcript.reconfirmation", reconfirm_id, None, {
        "patient_id": patient_id,
        "visit_id": visit_id,
        "audio_id": audio_id,
        "segment_n": segment_n,
        "target_kind": target_kind,
        "target_id": target_id,
        "target_field": target_field,
        "target_version": target_version,
        "reasons": clean_reasons,
        "status": status,
        "operation_id": operation_id,
    })

    row = db.execute(
        "SELECT * FROM pharmacy_transcript_reconfirmations WHERE reconfirm_id=?",
        (reconfirm_id,),
    ).fetchone()
    return dict(row) | {
        "reasons": clean_reasons,
        "created": True,
        "idempotent": False,
        "duplicate_prevented": False,
    }


# ---- VA47 (#1706): 聞き残しの次回訪問質問戻し ----

def _question_topic(drug_name: str, storage_location: str, question_summary: str) -> tuple[str, str, str]:
    """同じ用件かを比べる鍵。保管場所が違えば、別に確かめる用件とする。"""
    return tuple(_normalize_topic_text(text) for text in (drug_name, storage_location, question_summary))


def _row_topic(row) -> tuple[str, str, str]:
    return _question_topic(row["drug_name"], row["storage_location"], row["question_summary"])


def _member_operation_id(operation_id: str, question_id: int) -> str:
    return payload_hash(["next_question_member", operation_id, question_id])


def _question_successors(db, row) -> list[int]:
    """この操作で後継行を付けた質問の番号。先頭は操作の代表、続きは一緒に選んだ質問。"""
    if row["supersedes"] is None:
        return []
    return [row["supersedes"]] + [member["supersedes"] for member in db.execute(
        "SELECT supersedes,operation_id FROM pharmacy_transcript_next_questions "
        "WHERE patient_id=? AND question_id>? AND created_at=? AND supersedes IS NOT NULL ORDER BY question_id",
        (row["patient_id"], row["question_id"], row["created_at"]),
    ) if member["operation_id"] == _member_operation_id(row["operation_id"], member["supersedes"])]


def _question_to_replace(db, patient_id: int, question_id) -> dict:
    """後継行を付けられる質問を返す。ほかの操作が先に後継行を付けていれば競合とする。"""
    row = db.execute(
        "SELECT q.*,n.question_id AS replaced_by FROM pharmacy_transcript_next_questions q "
        "LEFT JOIN pharmacy_transcript_next_questions n ON n.supersedes=q.question_id "
        "WHERE q.question_id=? AND q.patient_id=?",
        (question_id, patient_id),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["replaced_by"] is not None:
        raise Conflict("version_conflict")
    return dict(row)


def _insert_question(db, values: dict) -> int:
    fields = ("patient_id", "source_visit_id", "fact_id", "target_visit_id", "method", "drug_name", "storage_location",
              "question_summary", "reason", "state", "resolution_note", "supersedes", "operation_id", "actor", "created_at")
    return db.execute(
        f"INSERT INTO pharmacy_transcript_next_questions({','.join(fields)}) VALUES({','.join('?' * len(fields))})",
        [values[field] for field in fields],
    ).lastrowid


def _question_public(row, *, source_visit_date: str = "", audio_expired: bool = False, recording_refused: bool = False) -> dict:
    item = dict(row)
    item.update({
        "method_label": QUESTION_METHOD_LABELS.get(item["method"], item["method"]),
        "state_label": QUESTION_STATE_LABELS.get(item["state"], item["state"]),
        "source_visit_date": source_visit_date,
        "audio_expired": audio_expired,
        "recording_refused": recording_refused,
        "can_manual_complete": True,
        "auto_closed": False,
    })
    return item


def save_next_question_tx(
    db,
    *,
    patient_id: int,
    source_visit_id: int,
    question_summary: str,
    actor: int,
    actor_context: dict | None,
    operation_id: str,
    allowed: set[int] | None = None,
    fact_id: int | None = None,
    target_visit_id: int | None = None,
    method: str = "undecided",
    drug_name: str = "",
    storage_location: str = "",
    reason: str = "",
    state: str = "open",
    resolution_note: str = "",
    supersedes: int | None = None,
    supersedes_ids: list[int] | tuple[int, ...] | None = None,
    now: float | None = None,
) -> dict:
    """前回の聞き残しを次回訪問前質問として追記保存する（VA47）。

    過去録音の期限切れや今回訪問の録音拒否があっても、手入力による登録・回答・一部回答・持越しを妨げない。
    ``supersedes_ids`` は一緒に記録すると選んだ質問。代表の ``supersedes`` も含めて、同じ用件で未完了の最新行だけを
    受け付け、1件でも合わなければ何も保存しない。選ばなかった質問には後継行を付けない。
    """
    if not db.in_transaction:
        raise RuntimeError("next question write outside transaction")
    now_val = time.time() if now is None else float(now)
    _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=source_visit_id,
        actor=actor,
        actor_context=actor_context,
        allowed=allowed,
        now=now_val,
    )
    operation_id = _validate_operation_id(operation_id)
    if method not in QUESTION_METHODS:
        raise records.InvalidFields(["method"])
    if state not in QUESTION_STATES:
        raise records.InvalidFields(["state"])

    question_summary = _validate_text(question_summary, "question_summary", 200, required=True)
    drug_name = _validate_text(drug_name, "drug_name", 120)
    storage_location = _validate_text(storage_location, "storage_location", 80)
    reason = _validate_text(reason, "reason", 200)
    resolution_note = _validate_text(resolution_note, "resolution_note", 200)

    source_visit = _load_visit(db, patient_id, source_visit_id)
    if target_visit_id is not None:
        if not positive(target_visit_id):
            raise records.InvalidFields(["target_visit_id"])
        links.require_row_patient_scope(db, "visits", "visit_id", target_visit_id, allowed)
        _load_visit(db, patient_id, target_visit_id)

    if fact_id is not None:
        if not positive(fact_id):
            raise records.InvalidFields(["fact_id"])
        fact_row = db.execute(
            "SELECT 1 FROM pharmacy_hearing_facts WHERE fact_id=? AND patient_id=? AND visit_id=?",
            (fact_id, patient_id, source_visit_id),
        ).fetchone()
        if fact_row is None:
            raise ValueError("not_found")

    if supersedes is not None and not positive(supersedes):
        raise records.InvalidFields(["supersedes"])
    if supersedes_ids is not None and (
        supersedes is None or not isinstance(supersedes_ids, (list, tuple)) or not all(map(positive, supersedes_ids))
    ):
        raise records.InvalidFields(["supersedes_ids"])
    member_ids = [mid for mid in dict.fromkeys(supersedes_ids or ()) if mid != supersedes]

    # 1. operation_id 冪等判定（一緒に選んだ質問の組と記入内容まで同じときだけ、保存済みの結果を返す）
    by_op = db.execute(
        "SELECT * FROM pharmacy_transcript_next_questions WHERE operation_id=?",
        (operation_id,),
    ).fetchone()
    if by_op is not None:
        if (
            by_op["actor"] == actor
            and by_op["patient_id"] == patient_id
            and by_op["source_visit_id"] == source_visit_id
            and by_op["target_visit_id"] == target_visit_id
            and by_op["question_summary"] == question_summary
            and by_op["method"] == method
            and by_op["state"] == state
            and by_op["resolution_note"] == resolution_note
            and by_op["supersedes"] == supersedes
        ):
            successors = _question_successors(db, by_op)
            if set(successors[1:]) == set(member_ids):
                return _question_public(by_op, source_visit_date=source_visit["visit_date"]) | {
                    "created": False,
                    "idempotent": True,
                    "duplicate_prevented": False,
                    "superseded_ids": successors,
                }
        raise Conflict("version_conflict")

    # 2. 後継を付ける質問の再確認。1件でも変わっていれば、挿入の前に全体を断る
    topic = _question_topic(drug_name, storage_location, question_summary)
    members: list[dict] = []
    if supersedes is not None:
        prior = _question_to_replace(db, patient_id, supersedes)
        if _row_topic(prior) != topic or prior["source_visit_id"] != source_visit_id or prior["fact_id"] != fact_id:
            raise records.InvalidFields(["supersedes"])
        if prior["state"] == "answered":
            raise Conflict("version_conflict")
        for mid in member_ids:
            member = _question_to_replace(db, patient_id, mid)
            if _row_topic(member) != topic:
                raise records.InvalidFields(["supersedes_ids"])
            if member["state"] == "answered":
                raise Conflict("version_conflict")
            _load_visit(db, patient_id, member["source_visit_id"])
            members.append(member)
    elif state == "open":
        # 同一用件の重複登録防止（同一患者・元訪問で、同じ用件の未完了行があれば返す）
        active_rows = db.execute(
            "SELECT q.* FROM pharmacy_transcript_next_questions q "
            "LEFT JOIN pharmacy_transcript_next_questions n ON n.supersedes=q.question_id "
            "WHERE q.patient_id=? AND q.source_visit_id=? AND n.question_id IS NULL "
            "AND q.state IN ('open','candidate_resolved','partial','carried_over') "
            "ORDER BY q.question_id DESC",
            (patient_id, source_visit_id),
        ).fetchall()
        for active in active_rows:
            if (
                active["fact_id"] == fact_id
                and _row_topic(active) == topic
            ):
                return _question_public(active, source_visit_date=source_visit["visit_date"]) | {
                    "created": False,
                    "idempotent": False,
                    "duplicate_prevented": True,
                }

    qid = _insert_question(db, {
        "patient_id": patient_id,
        "source_visit_id": source_visit_id,
        "fact_id": fact_id,
        "target_visit_id": target_visit_id,
        "method": method,
        "drug_name": drug_name,
        "storage_location": storage_location,
        "question_summary": question_summary,
        "reason": reason,
        "state": state,
        "resolution_note": resolution_note,
        "supersedes": supersedes,
        "operation_id": operation_id,
        "actor": actor,
        "created_at": now_val,
    })

    # 監査には会話本文・話者名を含めない。
    audit(db, actor, "pharmacy.transcript.next_question", qid, None, {
        "patient_id": patient_id,
        "source_visit_id": source_visit_id,
        "fact_id": fact_id,
        "target_visit_id": target_visit_id,
        "method": method,
        "state": state,
        "supersedes": supersedes,
        "operation_id": operation_id,
    })

    row = db.execute(
        "SELECT * FROM pharmacy_transcript_next_questions WHERE question_id=?",
        (qid,),
    ).fetchone()
    # 一緒に選んだ質問は、状態と確認メモだけを共有し、確認方法・理由・元訪問は各自のものを引き継ぐ。
    for member in members:
        # 対象の訪問は、この操作が代表の対象を変えたときと、次回へ持ち越したときだけ変える。
        moved = target_visit_id != prior["target_visit_id"] or (state == "carried_over" and target_visit_id is None)
        _insert_question(db, {
            **member,
            "target_visit_id": target_visit_id if moved else member["target_visit_id"],
            "state": state,
            "resolution_note": resolution_note,
            "supersedes": member["question_id"],
            "operation_id": _member_operation_id(operation_id, member["question_id"]),
            "actor": actor,
            "created_at": now_val,
        })

    refused_flag = bool(target_visit_id is not None and audio.refused(db, target_visit_id))
    return _question_public(
        row,
        source_visit_date=source_visit["visit_date"],
        recording_refused=refused_flag,
    ) | {
        "created": True,
        "idempotent": False,
        "duplicate_prevented": False,
        "superseded_ids": _question_successors(db, row),
    }


def _visit_audio_expired(db, patient_id: int, visit_id: int, now: float) -> bool:
    if not table_exists(db, "visit_audio"):
        return False
    rows = db.execute(
        "SELECT state,delete_after,deleted_at,purged_at FROM visit_audio WHERE patient_id=? AND visit_id=?",
        (patient_id, visit_id),
    ).fetchall()
    if not rows:
        return False
    return all(
        r["state"] == "deleted" or r["deleted_at"] is not None or r["purged_at"] is not None or r["delete_after"] <= now
        for r in rows
    )


def _current_questions(db, patient_id: int, target_visit_id: int | None, *, include_closed: bool = False) -> list:
    """対象の訪問で確かめる質問の最新行。一覧・内訳・照合は、すべてこの範囲から読む。"""
    where = ["q.patient_id=?", "n.question_id IS NULL"]
    args: list = [patient_id]
    if target_visit_id is not None:
        where.append("(q.target_visit_id IS NULL OR q.target_visit_id=?)")
        args.append(target_visit_id)
    if not include_closed:
        where.append("q.state<>'answered'")

    return db.execute(
        "SELECT q.*,v.visit_date AS source_visit_date FROM pharmacy_transcript_next_questions q "
        "JOIN visits v ON v.visit_id=q.source_visit_id "
        "LEFT JOIN pharmacy_transcript_next_questions n ON n.supersedes=q.question_id "
        "WHERE " + " AND ".join(where) + " ORDER BY q.question_id DESC",
        args,
    ).fetchall()


def list_previsit_questions(
    db,
    *,
    patient_id: int,
    target_visit_id: int | None = None,
    actor_context: dict | None = None,
    allowed: set[int] | None = None,
    include_closed: bool = False,
    now: float | None = None,
) -> dict:
    """次回訪問前の1枚へ出す聞き残し質問一覧を同一用件1行集約で返す（VA47）。"""
    now_val = time.time() if now is None else float(now)
    _require_scope_and_actor(
        db,
        patient_id=patient_id,
        visit_id=target_visit_id,
        actor_context=actor_context,
        allowed=allowed,
        now=now_val,
    )
    if target_visit_id is not None:
        _load_visit(db, patient_id, target_visit_id)

    rows = _current_questions(db, patient_id, target_visit_id, include_closed=include_closed)

    recording_refused = bool(target_visit_id is not None and audio.refused(db, target_visit_id))

    # 同一用件を1行へ集約する（薬剤名・保管場所・要約が同じものは最新の1行に統合し、統合IDを付記）。
    aggregated: dict[tuple[str, str, str], dict] = {}
    order: list[tuple[str, str, str]] = []
    for row in rows:
        topic_key = _row_topic(row)
        expired = _visit_audio_expired(db, patient_id, row["source_visit_id"], now_val)
        pub = _question_public(
            row,
            source_visit_date=row["source_visit_date"],
            audio_expired=expired,
            recording_refused=recording_refused,
        )
        if topic_key not in aggregated:
            pub["merged_question_ids"] = [row["question_id"]]
            pub["source_visit_ids"] = [row["source_visit_id"]]
            pub["topic_key"] = payload_hash(["next_question_topic", *topic_key])  # 後継行に変わっても同じ用件を見分ける
            aggregated[topic_key] = pub
            order.append(topic_key)
        else:
            head = aggregated[topic_key]
            head["merged_question_ids"].append(row["question_id"])
            if row["source_visit_id"] not in head["source_visit_ids"]:
                head["source_visit_ids"].append(row["source_visit_id"])

    items = [aggregated[k] for k in order]
    return {
        "patient_id": patient_id,
        "target_visit_id": target_visit_id,
        "recording_refused": recording_refused,
        "manual_entry_available": True,
        "items": items,
    }


def _same_topic_questions(db, *, patient_id, question_id, target_visit_id, actor_context, allowed) -> list:
    """開いた質問と同じ用件の、いま未完了の質問。開いた質問は、患者と対象の訪問の範囲で照合する。"""
    _require_scope_and_actor(db, patient_id=patient_id, visit_id=target_visit_id, actor_context=actor_context, allowed=allowed)
    if target_visit_id is not None:
        _load_visit(db, patient_id, target_visit_id)
    opened = db.execute(
        "SELECT * FROM pharmacy_transcript_next_questions WHERE question_id=? AND patient_id=? "
        "AND (? IS NULL OR target_visit_id IS NULL OR target_visit_id=?)",
        (question_id, patient_id, target_visit_id, target_visit_id),
    ).fetchone()
    if opened is None:
        raise ValueError("not_found")
    return [row for row in _current_questions(db, patient_id, target_visit_id) if _row_topic(row) == _row_topic(opened)]


def list_question_members(db, **scope) -> dict:
    """まとめて表示した質問の内訳。代表の行の内容を写さず、各質問の記録を返す。"""
    fields = ("question_id", "source_visit_id", "source_visit_date", "fact_id", "target_visit_id", "target_visit_date", "method",
              "method_label", "drug_name", "storage_location", "question_summary", "reason", "state", "state_label",
              "resolution_note")
    rows = _same_topic_questions(db, **scope)
    days = {}
    if targets := {row["target_visit_id"] for row in rows} - {None}:
        days = dict(db.execute(
            "SELECT visit_id,visit_date FROM visits WHERE visit_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(targets)),),
        ).fetchall())
    items = [_question_public(row, source_visit_date=row["source_visit_date"])
             | {"target_visit_date": days.get(row["target_visit_id"], "")} for row in rows]
    return {"items": [{field: item[field] for field in fields} for item in items]}


def question_evidence(db, registry, **scope) -> dict:
    """開いた質問を、元の訪問日以降の連絡記録と照合する。候補を示すだけで、質問の状態は変えない。

    MCSの返信と処方の変更は、範囲を決めて読める経路がないため照合せず、``unchecked`` で伝える。
    """
    rows = _same_topic_questions(db, **scope)
    if not any(row["question_id"] == scope["question_id"] for row in rows):
        raise Conflict("version_conflict")
    since = min(row["source_visit_date"] for row in rows)
    history = contacts.for_patient(db, registry, scope["patient_id"])
    logs = {row["contact_id"]: row for thread in history["items"] for row in thread["rows"]
            if row["memo"] and not row["reversed"] and row["contacted_at"][:10] >= since}
    found = reconcile_question_candidates(
        db, patient_id=scope["patient_id"], question_id=scope["question_id"],
        contact_logs=[{"contact_id": key, "memo": row["memo"]} for key, row in sorted(logs.items(), reverse=True)],
    )
    shown = ("contacted_at", "recipient_name", "channel_label", "direction_label", "result_label", "actor_name", "memo")
    return {
        "question_id": found["question_id"],
        "auto_closed": found["auto_closed"],
        "candidates": [{field: row[field] for field in ("source_kind", "source_id", "matched_terms")}
                       | {"record": {field: logs[row["source_id"]][field] for field in shown}} for row in found["candidates"]],
        "checked": {"source_kind": "contact_log", "since": since, "count": len(logs), "omitted": history["omitted"] > 0},
        "unchecked": ["mcs_reply", "rx_change"],
    }


def lookup_question_receipt(db, *, patient_id, operation_id, actor_context, allowed) -> dict:
    """結果が分からなかった記録の照会。同じ職員が同じ患者へ送った操作だけを返し、何も保存しない。"""
    actor, _ = _require_scope_and_actor(db, patient_id=patient_id, actor_context=actor_context, allowed=allowed)
    operation_id = _validate_operation_id(operation_id)
    row = db.execute(
        "SELECT * FROM pharmacy_transcript_next_questions WHERE operation_id=? AND patient_id=? AND actor=?",
        (operation_id, patient_id, actor),
    ).fetchone()
    return {"operation_id": operation_id, "record": row and {
        "question_id": row["question_id"], "state": row["state"], "superseded_ids": _question_successors(db, row)}}


def _extract_meaningful_tokens(text: str) -> set[str]:
    norm = unicodedata.normalize("NFKC", text or "").lower()
    tokens = set()
    for match in _TOKEN_SPLIT_RE.findall(norm):
        if match in _GENERIC_ACK_TOKENS:
            continue
        tokens.add(match)
        # 長い日本語句は先頭・末尾の名詞核でも照合できるよう 3 文字以上の複合語以外そのまま保持
        if len(match) >= 4:
            for sub in re.split(r"[のはがをにでともへやからまで]+", match):
                sub = sub.strip()
                if len(sub) >= 2 and sub not in _GENERIC_ACK_TOKENS:
                    tokens.add(sub)
    return tokens


def reconcile_question_candidates(
    db,
    *,
    patient_id: int,
    question_id: int,
    mcs_replies=(),
    contact_logs=(),
    rx_changes=(),
) -> dict:
    """MCS返信・連絡記録・処方変更から解決候補のみを提示する（VA47）。自動消込は一切行わない。"""
    if not positive(patient_id) or not positive(question_id):
        raise records.InvalidFields(["question_id"])
    row = db.execute(
        "SELECT * FROM pharmacy_transcript_next_questions WHERE question_id=? AND patient_id=?",
        (question_id, patient_id),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    # 最新の後継があればそれを対象とする
    current = row
    while True:
        nxt = db.execute(
            "SELECT * FROM pharmacy_transcript_next_questions WHERE supersedes=?",
            (current["question_id"],),
        ).fetchone()
        if nxt is None:
            break
        current = nxt

    drug_norm = _normalize_topic_text(current["drug_name"])
    storage_norm = _normalize_topic_text(current["storage_location"])
    summary_tokens = _extract_meaningful_tokens(current["question_summary"])
    if drug_norm:
        summary_tokens.add(drug_norm)
    if storage_norm:
        summary_tokens.add(storage_norm)

    candidates = []
    ignored = []

    def _evaluate(source_kind: str, entries):
        for idx, entry in enumerate(entries or ()):
            if not isinstance(entry, dict):
                ignored.append({"source_kind": source_kind, "index": idx, "reason": "invalid_entry"})
                continue
            entry_patient = entry.get("patient_id")
            if entry_patient is not None and entry_patient != patient_id:
                ignored.append({"source_kind": source_kind, "index": idx, "reason": "patient_mismatch"})
                continue
            parts = [
                str(entry.get(k) or "")
                for k in ("body", "memo", "summary", "text", "drug_name", "storage_location", "change_summary")
            ]
            combined = " ".join(p for p in parts if p).strip()
            combined_norm = _normalize_topic_text(combined)
            if not combined_norm:
                ignored.append({"source_kind": source_kind, "index": idx, "reason": "empty"})
                continue

            matched_terms = []
            if drug_norm and drug_norm in combined_norm:
                matched_terms.append(current["drug_name"])
            if storage_norm and storage_norm in combined_norm:
                matched_terms.append(current["storage_location"])

            entry_tokens = _extract_meaningful_tokens(combined)
            token_hits = sorted(summary_tokens & entry_tokens)
            for t in token_hits:
                if t not in matched_terms:
                    matched_terms.append(t)

            # 薬剤名がある質問は薬剤名一致（または保管場所+他語一致）を必須とし、
            # 「承知しました」や別薬剤の返信で誤一致・自動消込しない。
            if drug_norm:
                is_match = (drug_norm in combined_norm) or (
                    bool(storage_norm) and storage_norm in combined_norm and len(token_hits) >= 2
                )
            else:
                is_match = (bool(storage_norm) and storage_norm in combined_norm) or len(token_hits) >= 1

            if is_match:
                source_id = (
                    entry.get("id")
                    or entry.get("message_id")
                    or entry.get("contact_id")
                    or entry.get("prescription_id")
                    or idx + 1
                )
                candidates.append({
                    "source_kind": source_kind,
                    "source_id": source_id,
                    "matched_terms": matched_terms,
                    "summary": combined[:200],
                    "suggested_state": "candidate_resolved",
                })
            else:
                ignored.append({"source_kind": source_kind, "index": idx, "reason": "content_mismatch"})

    _evaluate("mcs_reply", mcs_replies)
    _evaluate("contact_log", contact_logs)
    _evaluate("rx_change", rx_changes)

    return {
        "question_id": current["question_id"],
        "patient_id": patient_id,
        "current_state": current["state"],
        "suggested_state": "candidate_resolved" if candidates else current["state"],
        "auto_closed": False,
        "requires_human_confirmation": bool(candidates),
        "candidates": candidates,
        "ignored_count": len(ignored),
        "note": (
            "関連する候補が見つかりました。内容を確認し、回答済み・一部回答・持越しを手動で記録してください。"
            if candidates
            else "一致する解決候補はありません。この質問は未確認のまま残ります。"
        ),
    }


# ---- API アダプター（pharmacy_api.py 配線用） ----

def _parse_int_list(raw) -> list[int]:
    if isinstance(raw, list):
        return [records.record_id(x) for x in raw]
    if isinstance(raw, str) and raw.strip():
        return [records.record_id(part.strip()) for part in raw.split(",") if part.strip()]
    raise records.InvalidFields(["fact_ids"])


def read(db, params, ctx):
    """GET api/hc/pharmacy/transcript-followup の共通読取口。"""
    part = params.get("part") or "questions"
    patient = records.record_id(params.get("patient"))
    # record_id は質問の番号。1件の質問を開く読取りだけで受け付ける。
    opens_question = part in ("question-members", "question-evidence")
    if "record_id" in params and not opens_question:
        raise ValueError("bad_request")
    with nullcontext() if db.in_transaction else read_snapshot(db):
        if part == "promises":
            visit = records.record_id(params["visit"]) if params.get("visit") else None
            fact = records.record_id(params["fact"]) if params.get("fact") else None
            return list_promise_links(
                db, patient_id=patient, visit_id=visit, fact_id=fact,
                actor_context=ctx.actor_context, allowed=ctx.allowed,
            )
        if part == "selective-plan":
            visit = records.record_id(params.get("visit"))
            fact_ids = _parse_int_list(params.get("fact_ids"))
            rec_id = records.record_id(params["record"]) if params.get("record") else None
            return build_selective_reuse_plan(
                db, patient_id=patient, visit_id=visit, fact_ids=fact_ids, record_id=rec_id,
                actor_context=ctx.actor_context, allowed=ctx.allowed,
            )
        if part == "selective-receipt":
            visit = records.record_id(params.get("visit"))
            fact = records.record_id(params.get("fact"))
            actor = (ctx.actor_context or {}).get("staff_id")
            return lookup_selective_reuse_receipt(
                db, patient_id=patient, visit_id=visit, fact_id=fact,
                operation_id=params.get("operation_id"), actor=actor,
                actor_context=ctx.actor_context, allowed=ctx.allowed,
            )
        if part == "reconfirmations":
            visit = records.record_id(params.get("visit"))
            aid = records.record_id(params.get("audio"))
            return compute_change_reconfirmations(
                db, patient_id=patient, visit_id=visit, audio_id=aid,
                actor_context=ctx.actor_context, allowed=ctx.allowed, registry=ctx.registry,
            )
        if part == "questions":
            target_visit = records.record_id(params["target_visit"]) if params.get("target_visit") else None
            include_closed = params.get("include_closed") == "1"
            return list_previsit_questions(
                db, patient_id=patient, target_visit_id=target_visit,
                actor_context=ctx.actor_context, allowed=ctx.allowed,
                include_closed=include_closed,
            )
        if part == "question-receipt":
            return lookup_question_receipt(
                db, patient_id=patient, operation_id=params.get("operation_id"),
                actor_context=ctx.actor_context, allowed=ctx.allowed,
            )
        if opens_question:
            scope = {
                "patient_id": patient,
                "question_id": records.record_id(params.get("record_id")),
                "target_visit_id": records.record_id(params["target_visit"]) if params.get("target_visit") else None,
                "actor_context": ctx.actor_context,
                "allowed": ctx.allowed,
            }
            return (list_question_members(db, **scope) if part == "question-members"
                    else question_evidence(db, ctx.registry, **scope))
        raise ValueError("bad_request")


def write(db, body, op, ctx):
    """POST api/hc/pharmacy/transcript-followup.* の共通書込口。"""
    require_level("clinical_confirm" if op == "transcript-followup.reuse" else "clinical_draft")
    if (
        type(ctx.staff_id) is not int
        or ctx.staff_id != ctx.actor
        or ("actor" in body and body["actor"] != ctx.actor)
    ):
        raise ValueError("actor_required")
    actor_context = ctx.actor_context or {"staff_id": ctx.actor, "auth_method": "session"}
    with transaction(db):
        if op == "transcript-followup.promise":
            result = find_or_create_promise_link_tx(
                db,
                patient_id=records.record_id(body.get("patient")),
                visit_id=records.record_id(body.get("visit")),
                fact_id=records.record_id(body.get("fact_id")),
                target_kind=body.get("target_kind"),
                target_id=records.record_id(body["target_id"]) if body.get("target_id") is not None else None,
                counterparty=body.get("counterparty", ""),
                assignee_kind=body.get("assignee_kind", "undecided"),
                assignee_staff_id=records.record_id(body["assignee_staff_id"]) if body.get("assignee_staff_id") is not None else None,
                due_on=body.get("due_on", ""),
                relative_hint=body.get("relative_hint"),
                hold_reason=body.get("hold_reason", ""),
                status=body.get("status", "open"),
                summary=body.get("summary", ""),
                details=body.get("details"),
                operation_id=body.get("operation_id"),
                actor=ctx.actor,
                actor_context=actor_context,
                allowed=ctx.allowed,
            )
            return {"record": result}
        if op == "transcript-followup.reuse":
            result = record_selective_reuse_tx(
                db,
                ctx.registry,
                patient_id=records.record_id(body.get("patient")),
                visit_id=records.record_id(body.get("visit")),
                fact_id=records.record_id(body.get("fact_id")),
                purpose=body.get("purpose"),
                target_id=records.record_id(body.get("target_id")),
                field=body.get("field"),
                start=body.get("start"),
                end=body.get("end"),
                operation_id=body.get("operation_id"),
                actor=ctx.actor,
                actor_context=actor_context,
                allowed=ctx.allowed,
                record_id=records.record_id(body["record_id"]) if body.get("record_id") is not None else None,
                target_version=body.get("target_version", 1),
                decision=body.get("decision", "saved"),
                addition=body.get("addition", ""),
                reselect=body.get("reselect"),
                recipient_organization_id=body.get("recipient_organization_id"),
                recipient_contact_id=body.get("recipient_contact_id"),
                recipient_relation=body.get("recipient_relation"),
                details=body.get("details"),
            )
            return {"record": result}
        if op == "transcript-followup.reconfirm":
            result = record_reconfirmation_tx(
                db,
                patient_id=records.record_id(body.get("patient")),
                visit_id=records.record_id(body.get("visit")),
                audio_id=records.record_id(body.get("audio_id")),
                segment_n=body.get("segment_n"),
                target_kind=body.get("target_kind"),
                target_id=records.record_id(body.get("target_id")),
                target_field=body.get("target_field", ""),
                target_version=body.get("target_version", 1),
                reasons=body.get("reasons"),
                status=body.get("status", "pending"),
                expected_impact_digest=body.get("expected_impact_digest"),
                registry=ctx.registry,
                operation_id=body.get("operation_id"),
                actor=ctx.actor,
                actor_context=actor_context,
                allowed=ctx.allowed,
            )
            return {"record": result}
        if op == "transcript-followup.question":
            result = save_next_question_tx(
                db,
                patient_id=records.record_id(body.get("patient")),
                source_visit_id=records.record_id(body.get("source_visit_id")),
                fact_id=records.record_id(body["fact_id"]) if body.get("fact_id") is not None else None,
                target_visit_id=records.record_id(body["target_visit_id"]) if body.get("target_visit_id") is not None else None,
                method=body.get("method", "undecided"),
                drug_name=body.get("drug_name", ""),
                storage_location=body.get("storage_location", ""),
                question_summary=body.get("question_summary", ""),
                reason=body.get("reason", ""),
                state=body.get("state", "open"),
                resolution_note=body.get("resolution_note", ""),
                supersedes=records.record_id(body["supersedes"]) if body.get("supersedes") is not None else None,
                supersedes_ids=body.get("supersedes_ids"),
                operation_id=body.get("operation_id"),
                actor=ctx.actor,
                actor_context=actor_context,
                allowed=ctx.allowed,
            )
            return {"record": result}
        raise ValueError("bad_request")
