"""患者ごとの確認事項を原文根拠つきで集約する読取り。臨床状態の推論はしない。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re
import sqlite3

from clinical_dates import written_day
from mcs_queries import JST
from patient_context import DETAIL_LABELS, LABELS, noncurrent_detail
from patient_observation_view import _assertion_key
import patient_context_view as views

# Keep extracted requests distinct from written quotes. Both link back to the source post.
REVIEW_SECTIONS = (
    ("adherence", "残薬・服薬"),
    ("adverse", "副作用の申告"),
    ("requests", "依頼・返答"),
    ("followup", "次回確認事項"),
    ("condition", "状態・測定"),
)
REVIEW_LIMIT = 20
_ADHERENCE_KEYS = frozenset({
    "residual_quantity", "missed_doses", "actual_dose", "actual_frequency", "self_management",
    "supporter", "support_method", "medication_manager", "storage_status", "storage_place",
})
_ADHERENCE_WORDS = re.compile(r"残薬|飲み忘れ|服薬|服用|内服|一包化|配薬|お薬カレンダー|服薬カレンダー|持参薬")
_CONDITION_CATEGORIES = frozenset({"observations", "symptoms", "course", "incidents"})
_TEXT_LIMIT = 500
_DETAIL_LIMIT = 240


def _bounded(value, limit=_TEXT_LIMIT):
    if isinstance(value, (dict, list, tuple)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if value is None:
        return ""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _time_value(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    try:
        at = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=JST)
    try:
        return at.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _stamp(ts):
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return "日時未取得"
    try:
        return datetime.fromtimestamp(ts, JST).strftime("%m/%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return "日時未取得"


def _details(item):
    temporal = item.get("temporal") or {}
    mention = item.get("mention") or {}
    if (item.get("revision_state") or item.get("unverified") or item.get("negated")
            or mention.get("unverified") or mention.get("negated") or item.get("assertion") == "negated"
            or temporal.get("unknown") or temporal.get("negated") or temporal.get("period") not in (None, "current")
            or item.get("view_bucket") not in (None, "current")):
        return []
    quote = item.get("quote") or ""
    rows = []
    for detail in item.get("details") or []:
        if not isinstance(detail, dict):
            continue
        key, value = detail.get("key"), detail.get("value")
        if not isinstance(key, str) or value in (None, ""):
            continue
        if item.get("category") == "medication_management":
            evidence = detail.get("evidence")
            if (not isinstance(value, str) or not isinstance(evidence, str) or value not in evidence
                    or quote.count(value) != 1 or len(quote) > _TEXT_LIMIT
                    or noncurrent_detail(quote, evidence, value, key=key, subject=item.get("subject"))):
                return []
            if key in ("actual_dose", "actual_frequency") and (
                    temporal.get("period") != "current" or temporal.get("negated") is not False):
                return []
        label = DETAIL_LABELS.get(key, (key,))[0]
        rows.append({"key": key, "label": label, "value": _bounded(value, _DETAIL_LIMIT)})
    return rows


_CONTEXT_FIELDS = ("subject", "reported_subject", "temporal", "temporality", "assertion",
                   "mention", "view_bucket", "evidence_span", "revision_state")
_SOURCE_FIELDS = ("parent_message_id", "source_key", "attachment_id", "page", "source_artifact_id")


def _post_id(item):
    key = "parent_message_id" if item.get("source") == "attachment_ocr" else "message_id"
    mid = item.get(key)
    return mid if type(mid) is int and mid > 0 else None


def _source_line(item, message):
    who = " ".join(part for part in (item.get("profession"), item.get("sender")) if part) or "投稿者未取得"
    reference = f"投稿{message}"
    if item.get("source") == "attachment_ocr":
        reference += f" 添付{item.get('attachment_id')}（{item.get('page')}ページ・OCR）"
    return f"{_stamp(_time_value(item.get('posted_at_ts')))} {who} {reference}"


def _identity(project_id, item):
    # Compare the complete assertion before shortening any display values.
    extra = {key: item.get(key) for key in (*_CONTEXT_FIELDS, *_SOURCE_FIELDS) if key != "source_key"}
    raw = json.dumps([project_id, _assertion_key(item), extra], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _row(project_id, item):
    text = _bounded(item.get("quote"))
    message = _post_id(item)
    details = _details(item)
    mention = item.get("mention") or {}
    return {
        "id": _identity(project_id, item),
        "project_id": project_id,
        "message_id": message,
        "posted_at_ts": _time_value(item.get("posted_at_ts")),
        "category": item.get("category"),
        "category_label": LABELS.get(item.get("category"), (item.get("category") or "記載",))[0],
        "text": text,
        "details": details,
        "summary_allowed": bool(details) and item.get("category") != "observations",
        "source": _source_line(item, message),
        "text_kind": "quote",
        "quote": text,
        "unverified": item.get("unverified") is True or mention.get("unverified") is True,
        **{key: item.get(key) for key in (*_CONTEXT_FIELDS, *_SOURCE_FIELDS)},
        "source_kind": item.get("source") or "chat",
    }


def _limited(rows):
    rows = sorted(rows, key=lambda row: (row.get("posted_at_ts") or 0, row.get("message_id") or 0), reverse=True)
    return rows[:REVIEW_LIMIT], len(rows)


def _request_row(project_id, item):
    at = item.get("at")
    ts = _time_value(item.get("posted_at_ts") if item.get("posted_at_ts") is not None else at)
    text = _bounded(item.get("text"))
    sender = item.get("sender") or "投稿者未取得"
    message = item.get("message_id")
    return {
        "id": _identity(project_id, {**item, "category": "requests"}),
        "project_id": project_id,
        "message_id": message,
        "posted_at_ts": ts,
        "category": "requests",
        "category_label": "依頼",
        "text": text,
        "details": [],
        "source": f"{_stamp(ts)} {sender} 投稿{message}",
        "source_kind": "chat",
        "text_kind": "action",
        "action": text,
        "quote": None,
        "reply_events": [dict(event) for event in item.get("reply_events") or [] if isinstance(event, dict)],
        "reply_evaluation": item.get("reply_evaluation"),
        "state_label": item.get("reply"),
        "reply_state": item.get("reply_state"),
        "unverified": item.get("unverified") is True,
        "reply_conflict": item.get("reply_conflict") is True,
    }


def merge_measurements(parts):
    """Keep the newest written days and count all verified records across rooms."""
    rows = [row for part in parts for row in part["items"]]
    rows.sort(key=lambda row: (row["day"], row["posted_at_ts"] or 0, row["message_id"]), reverse=True)
    total = sum(part["total"] for part in parts)
    return {"items": rows[:REVIEW_LIMIT], "total": total, "truncated": total > REVIEW_LIMIT,
            "unconfirmed": sum(part["unconfirmed"] for part in parts),
            "reasons": sorted({reason for part in parts for reason in part.get("reasons", ())}),
            "incomplete": any(part["incomplete"] for part in parts)}


def _measurements(db, ev, cfg, incomplete):
    try:
        result = views.observations(db, ev, cfg=cfg)
    except (sqlite3.Error, OSError):
        return {"items": [], "total": 0, "truncated": False, "unconfirmed": 0,
                "reasons": ["read_failed"], "incomplete": True}
    checks = result["source_checks"]
    context = ev["coverage"].get("context") or {}
    reasons = []
    if incomplete or context.get("unscanned") or context.get("incomplete") or ev.get("unanalysed_posts"):
        reasons.append("analysis_incomplete")
    if not result["scope_valid"] or result["scope_rejected"] or checks["unavailable"]:
        reasons.append("source_unavailable")
    if checks["limited"]:
        reasons.append("source_limit")
    rows = []
    for group in result["series"]:
        for record in group["records"]:
            source = record["items"][0]
            day = written_day(record["event_date_text"])
            # An accepted series has one value per record, already checked against the source.
            value = next(detail["value"] for detail in source["details"]
                         if detail.get("key") == "value" and isinstance(detail.get("value"), str)
                         and detail["value"].strip())
            row = {"project_id": ev["project_id"], "message_id": _post_id(source),
                   "day": day[1].isoformat(), "label": group["name"], "value": value,
                   "unit": group["unit"], "condition": group.get("condition"),
                   "date_kind": record.get("event_date_kind"), "posted_at_ts": _time_value(record["posted_at_ts"])}
            if source["source"] == "attachment_ocr":
                row.update(attachment_id=source["attachment_id"], page=source["page"])
            rows.append(row)
    return merge_measurements([{"items": rows, "total": len(rows), "incomplete": bool(reasons),
                                "reasons": reasons, "unconfirmed": len(result["unconfirmed"])}])


def review(db, project_id, *, cfg=None) -> dict:
    """Source-linked review queues of one MCS room: medication adherence, adverse-event reports,
    requests, written follow-ups, and condition/measurement mentions.

    Request actions are extracted summaries. Other rows are citations. Neither establishes
    an unfinished request or a current symptom; the reply wording keeps the same distinction as the existing reply view."""
    ev = views.evidence(db, project_id, cfg=cfg)
    queues = {key: [] for key, _label in REVIEW_SECTIONS}
    seen = {key: set() for key, _label in REVIEW_SECTIONS}

    def add(section, item):
        row = _row(project_id, item)
        marker = row["id"]
        if not row["text"] or marker in seen[section]:
            return
        seen[section].add(marker)
        queues[section].append(row)

    for item in ev.get("items") or []:
        if not isinstance(item, dict) or _post_id(item) is None:
            continue
        category = item.get("category")
        detail_keys = {detail.get("key") for detail in item.get("details") or [] if isinstance(detail, dict)}
        written = f"{item.get('text') or ''}\n{item.get('quote') or ''}"
        if category == "medication_management" and (detail_keys & _ADHERENCE_KEYS or _ADHERENCE_WORDS.search(written)):
            add("adherence", item)
        if category == "adverse_events":
            add("adverse", item)
        if category == "followup":
            add("followup", item)
        if category in _CONDITION_CATEGORIES:
            add("condition", item)

    talk = views.replies(db, project_id)
    requests = []
    for item in talk.get("items") or []:
        if isinstance(item, dict) and _post_id(item) is not None:
            requests.append(_request_row(project_id, item))
    queues["requests"] = requests

    import notify_views
    now = (ev.get("snapshot") or {}).get("generated_at")
    sections = []
    for key, label in REVIEW_SECTIONS:
        items, total = _limited(queues[key])
        sections.append({"key": key, "label": label, "items": items, "total": total,
                         "truncated": total > len(items), "limit": REVIEW_LIMIT})
    incomplete = notify_views.analysis_incomplete(ev)
    return {"project_id": project_id, "as_of": ev.get("as_of"),
            "analysis_incomplete": incomplete,
            "measurements": _measurements(db, ev, cfg, incomplete),
            "status": notify_views.context_status_lines(db, project_id, ev, now=now),
            "sections": sections}
