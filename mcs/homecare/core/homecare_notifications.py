"""ローカル運用のテナント内通知: 通知・スヌーズ・しおり・当番連携・個人設定・MCS新着/後追い緊急同期・引き継ぎ。"""
from __future__ import annotations

from datetime import datetime
import json
import re
import time

import homecare_duties
import homecare_links
import homecare_records as records
from homecare_store import audit, transaction
from homecare_visits import SITE_TIME, site_today

CATEGORIES = (
    "mcs_post", "mcs_urgent", "message", "mention",
    "task_assigned", "task_updated", "task_overdue", "task_completed", "handover",
)
SEVERITIES = ("info", "normal", "important", "urgent")
ENTITY_TYPES = ("mcs_message", "tenant_message", "tenant_task", "patient")
BOOKMARK_TYPES = ("notification", "message", "task")
MAX_SNOOZE_SECONDS = 14 * 86400

# Non-PHI fixed titles used for OS/browser notifications so lock screens never leak patient details.
OS_TITLES = {
    "mcs_post": "新しいMCS投稿が届きました",
    "mcs_urgent": "緊急の確認が必要なMCS投稿があります",
    "message": "新しいテナント内連絡が届きました",
    "mention": "あなた宛てのテナント内連絡があります",
    "task_assigned": "新しいタスクが割り当てられました",
    "task_updated": "担当タスクに更新があります",
    "task_overdue": "期限を過ぎたタスクがあります",
    "task_completed": "依頼したタスクが完了しました",
    "handover": "新しい引き継ぎ事項があります",
}

CATEGORY_PREF_MAP = {
    "mcs_post": "mcs_posts",
    "mcs_urgent": "mcs_urgent",
    "message": "messages",
    "mention": "mentions",
    "task_assigned": "tasks",
    "task_updated": "tasks",
    "task_completed": "tasks",
    "task_overdue": "task_overdue",
    "handover": "messages",
}

DEFAULT_PREFS = {
    "mcs_posts": True,
    "mcs_urgent": True,
    "mcs_mine_only": False,
    "duty_override": True,
    "messages": True,
    "mentions": True,
    "tasks": True,
    "task_overdue": True,
    "browser_notify": False,
    "quiet_start": "",
    "quiet_end": "",
}
PREF_BOOL_FIELDS = (
    "mcs_posts", "mcs_urgent", "mcs_mine_only", "duty_override",
    "messages", "mentions", "tasks", "task_overdue", "browser_notify",
)
PREF_FIELDS = (*PREF_BOOL_FIELDS, "quiet_start", "quiet_end")


def _clip(text, limit):
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def project_scope_sql(column, allowed_projects):
    """SQL clause and parameters restricting nullable ``column`` to ``allowed_projects`` when scoped."""
    if allowed_projects is None:
        return "1=1", ()
    allowed = sorted(pid for pid in allowed_projects if type(pid) is int and pid > 0)
    if not allowed:
        return f"{column} IS NULL", ()
    marks = ",".join("?" for _ in allowed)
    return f"({column} IS NULL OR {column} IN ({marks}))", tuple(allowed)


def resolve_patient_and_project(db, patient_id, project_id, allowed_projects=None):
    """Cross-fill and verify linked patient_id <-> project_id so MCS timeline and patient sheet stay unified."""
    if project_id is not None and allowed_projects is not None and project_id not in allowed_projects:
        raise ValueError("project_not_allowed")
    if patient_id is not None and project_id is not None:
        linked_pid = homecare_links.patient_of(db, project_id)
        if linked_pid is not None and linked_pid != patient_id:
            raise records.InvalidFields(["project_id"])
        link = homecare_links.link_of(db, patient_id)
        if link is not None and link["project_id"] != project_id:
            raise records.InvalidFields(["project_id"])
        residents = homecare_links.residents_of(db, project_id)
        if residents and patient_id not in residents:
            raise records.InvalidFields(["project_id"])
    elif project_id is not None and patient_id is None:
        linked_pid = homecare_links.patient_of(db, project_id)
        if linked_pid is not None:
            patient_id = linked_pid
    elif patient_id is not None and project_id is None:
        link = homecare_links.link_of(db, patient_id)
        if link is not None and link.get("kind") != "facility_group":
            cand = link["project_id"]
            if allowed_projects is None or cand in allowed_projects:
                project_id = cand
    return patient_id, project_id


def active_staff_ids(db):
    """Active staff members in this tenant."""
    return [row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM staff WHERE active=1 ORDER BY staff_id")]


def current_duty_staff_ids(db, now=None):
    """Active staff currently on duty in the office timezone (JST)."""
    dt = datetime.fromtimestamp(time.time() if now is None else now, SITE_TIME)
    return homecare_duties.duty_staff_ids(db, dt.hour * 60 + dt.minute)


_MENTION_BOUNDARY = re.compile(r"^(?:$|[\s、。,.!?！？:：;；/／()（）\[\]「」『』<>@＠]|(?:さん|様|先生|氏|君)(?=$|[\s、。,.!?！？:：;；/／()（）\[\]「」『』<>@＠]))")


def parse_text_mention_tokens(db, text):
    """Parse ordered unique ``(kind, value)`` mention tokens from non-quoted lines of ``text``."""
    raw = str(text or "")
    if "@" not in raw and "＠" not in raw:
        return []
    # Strip quoted lines so quote-replies never re-mention previously quoted tokens.
    active_lines = [
        line for line in raw.splitlines()
        if not line.lstrip().startswith((">", "＞"))
    ]
    if not active_lines:
        return []
    normalized = "\n".join(active_lines).replace("＠", "@")
    if "@" not in normalized:
        return []

    staff_rows = db.execute(
        "SELECT staff_id, name FROM staff WHERE active=1 ORDER BY length(name) DESC, staff_id ASC"
    ).fetchall()
    # Build longest-first token table: (match_str, case_insensitive, target_kind, value)
    candidates = [
        ("全員", False, "all", None),
        ("all", True, "all", None),
        ("当番", False, "duty", None),
        ("onduty", True, "duty", None),
    ]
    for r in staff_rows:
        raw_name = r["name"].strip()
        compact_name = "".join(raw_name.split())
        if raw_name:
            candidates.append((raw_name, False, "staff", r["staff_id"]))
        if compact_name and compact_name != raw_name:
            candidates.append((compact_name, False, "staff", r["staff_id"]))
    candidates.sort(key=lambda item: len(item[0]), reverse=True)

    tokens = []
    pos = 0
    length = len(normalized)
    while pos < length:
        at_idx = normalized.find("@", pos)
        if at_idx < 0:
            break
        # Require start-of-string or whitespace/punctuation before '@' (avoid emails like a@b)
        if at_idx > 0 and not re.match(r"[\s、。,.!?！？:：;；/／()（）\[\]「」『』<>]", normalized[at_idx - 1]):
            pos = at_idx + 1
            continue
        rest = normalized[at_idx + 1:]
        matched_len = 0
        for token, ci, kind, val in candidates:
            tlen = len(token)
            if len(rest) < tlen:
                continue
            head = rest[:tlen]
            if (head.lower() == token if ci else head == token):
                if _MENTION_BOUNDARY.match(rest[tlen:]):
                    matched_len = tlen
                    pair = (kind, val)
                    if pair not in tokens:
                        tokens.append(pair)
                    break
        pos = at_idx + 1 + matched_len
    return tokens


def resolve_text_mention_sources(db, text, *, now=None):
    """Resolve non-quoted mention tokens in ``text`` into per-source staff sets and ordered recipients."""
    tokens = parse_text_mention_tokens(db, text)
    if not tokens:
        return {
            "ordered": [],
            "via_name": set(),
            "via_duty": set(),
            "via_all": set(),
            "has_duty": False,
            "has_all": False,
        }
    found = []
    via_name = set()
    via_duty = set()
    via_all = set()
    has_duty = False
    has_all = False
    for kind, val in tokens:
        if kind == "all":
            if not has_all:
                has_all = True
                all_ids = active_staff_ids(db)
                via_all.update(all_ids)
                for sid in all_ids:
                    if sid not in found:
                        found.append(sid)
        elif kind == "duty":
            if not has_duty:
                has_duty = True
                duty_ids = current_duty_staff_ids(db, now=now)
                via_duty.update(duty_ids)
                for sid in duty_ids:
                    if sid not in found:
                        found.append(sid)
        else:
            via_name.add(val)
            if val not in found:
                found.append(val)
    return {
        "ordered": found,
        "via_name": via_name,
        "via_duty": via_duty,
        "via_all": via_all,
        "has_duty": has_duty,
        "has_all": has_all,
    }


def resolve_text_mentions(db, text, *, now=None):
    """Extract staff IDs mentioned in non-quoted lines of ``text`` via @氏名, @全員/@all, or @当番/@onduty.

    Uses longest-match positional scanning with token boundary checks so a shorter staff name never
    matches as a prefix of a longer staff name, and quoted lines (starting with ``>`` / ``＞``) never
    re-trigger mentions (such as a rotated ``@当番``).
    """
    return resolve_text_mention_sources(db, text, now=now)["ordered"]


def prefs(db, staff_id, *, now=None):
    """Notification preferences for one staff member, filled with defaults and live on-duty state."""
    records.require_actor(db, staff_id)
    row = db.execute("SELECT * FROM staff_notification_prefs WHERE staff_id=?", (staff_id,)).fetchone()
    on_duty = staff_id in current_duty_staff_ids(db, now=now)
    if row is None:
        return {"staff_id": staff_id, **DEFAULT_PREFS, "on_duty": on_duty, "updated_at": None}
    out = {"staff_id": staff_id, "on_duty": on_duty, "updated_at": row["updated_at"]}
    for field in PREF_BOOL_FIELDS:
        out[field] = bool(row[field])
    out["quiet_start"] = row["quiet_start"]
    out["quiet_end"] = row["quiet_end"]
    return out


def _prefs_map(db, staff_ids):
    if not staff_ids:
        return {}
    marks = ",".join("?" for _ in staff_ids)
    rows = {row["staff_id"]: row for row in db.execute(
        f"SELECT * FROM staff_notification_prefs WHERE staff_id IN ({marks})", tuple(staff_ids))}
    out = {}
    for sid in staff_ids:
        row = rows.get(sid)
        if row is None:
            out[sid] = dict(DEFAULT_PREFS)
        else:
            item = {field: bool(row[field]) for field in PREF_BOOL_FIELDS}
            item["quiet_start"] = row["quiet_start"]
            item["quiet_end"] = row["quiet_end"]
            out[sid] = item
    return out


def in_quiet_hours(pref, now=None):
    """Whether ``now`` (JST wall clock) falls inside ``pref``'s quiet window."""
    start = (pref or {}).get("quiet_start") or ""
    end = (pref or {}).get("quiet_end") or ""
    if not start or not end or start == end:
        return False
    dt = datetime.fromtimestamp(time.time() if now is None else now, SITE_TIME)
    hhmm = dt.strftime("%H:%M")
    if start < end:
        return start <= hhmm < end
    return hhmm >= start or hhmm < end


def update_prefs_tx(db, values, *, actor):
    """Validate and save one staff member's notification preferences inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict) or records.unknown_fields(values, PREF_FIELDS):
        raise records.InvalidFields(["values"])
    current = prefs(db, actor)
    bad = []
    next_vals = {}
    for field in PREF_BOOL_FIELDS:
        if field in values:
            if type(values[field]) is not bool:
                bad.append(field)
            else:
                next_vals[field] = values[field]
        else:
            next_vals[field] = current[field]
    for field in ("quiet_start", "quiet_end"):
        if field in values:
            val = values[field]
            if val in (None, ""):
                next_vals[field] = ""
            elif records.clock_time(val):
                next_vals[field] = val
            else:
                bad.append(field)
        else:
            next_vals[field] = current[field]
    if bad:
        raise records.InvalidFields(bad)
    if bool(next_vals["quiet_start"]) != bool(next_vals["quiet_end"]):
        raise records.InvalidFields(["quiet_start", "quiet_end"])
    now = time.time()
    db.execute(
        "INSERT INTO staff_notification_prefs("
        "staff_id, mcs_posts, mcs_urgent, mcs_mine_only, duty_override, messages, mentions, "
        "tasks, task_overdue, browser_notify, quiet_start, quiet_end, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(staff_id) DO UPDATE SET "
        "mcs_posts=excluded.mcs_posts, mcs_urgent=excluded.mcs_urgent, mcs_mine_only=excluded.mcs_mine_only, "
        "duty_override=excluded.duty_override, messages=excluded.messages, mentions=excluded.mentions, "
        "tasks=excluded.tasks, task_overdue=excluded.task_overdue, browser_notify=excluded.browser_notify, "
        "quiet_start=excluded.quiet_start, quiet_end=excluded.quiet_end, updated_at=excluded.updated_at",
        (actor, *(int(next_vals[f]) for f in PREF_BOOL_FIELDS),
         next_vals["quiet_start"], next_vals["quiet_end"], now),
    )
    audit(db, actor, "notification_prefs.update", actor,
          {k: current[k] for k in PREF_FIELDS}, next_vals)
    return {"staff_id": actor, **next_vals, "on_duty": current["on_duty"], "updated_at": now}


def update_prefs(db, values, *, actor):
    """Save one staff member's notification preferences."""
    with transaction(db):
        return update_prefs_tx(db, values, actor=actor)


def emit_tx(
    db,
    *,
    recipients,
    category,
    severity="normal",
    title,
    summary="",
    os_title=None,
    entity_type,
    entity_id,
    dedupe_key,
    patient_id=None,
    project_id=None,
    mcs_message_id=None,
    actor_staff_id=None,
    respect_prefs=True,
    created_at=None,
):
    """Insert deduplicated notifications for ``recipients`` inside an active transaction."""
    if not db.in_transaction:
        raise RuntimeError("notification emit outside transaction")
    if category not in CATEGORIES or severity not in SEVERITIES or entity_type not in ENTITY_TYPES:
        raise ValueError("bad_request")
    clean_title = _clip(title, 160)
    if not clean_title:
        raise ValueError("bad_request")
    clean_summary = _clip(summary, 400)
    safe_os_title = _clip(os_title or OS_TITLES[category], 80)
    clean_key = _clip(dedupe_key, 200)
    if not clean_key:
        raise ValueError("bad_request")
    unique_recipients = list(dict.fromkeys(
        sid for sid in recipients if type(sid) is int and sid > 0))
    if not unique_recipients:
        return []
    pref_key = CATEGORY_PREF_MAP[category]
    prefs_by_staff = _prefs_map(db, unique_recipients) if respect_prefs else {}
    active = {row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM staff WHERE active=1 AND staff_id IN ("
        + ",".join("?" for _ in unique_recipients) + ")",
        tuple(unique_recipients),
    )}
    now = time.time() if created_at is None else float(created_at)
    inserted = []
    for sid in unique_recipients:
        if sid not in active:
            continue
        if respect_prefs and not prefs_by_staff.get(sid, DEFAULT_PREFS).get(pref_key, True):
            continue
        cursor = db.execute(
            "INSERT OR IGNORE INTO staff_notifications("
            "recipient_staff_id, category, severity, title, summary, os_title, "
            "entity_type, entity_id, patient_id, project_id, mcs_message_id, "
            "actor_staff_id, dedupe_key, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, category, severity, clean_title, clean_summary, safe_os_title,
             entity_type, entity_id, patient_id, project_id, mcs_message_id,
             actor_staff_id, clean_key, now),
        )
        if cursor.rowcount:
            inserted.append(cursor.lastrowid)
    return inserted


def delivered_recipients(db, notification_ids):
    """Return recipient staff IDs for actually inserted ``notification_ids``."""
    if not notification_ids:
        return set()
    marks = ",".join("?" for _ in notification_ids)
    return {
        row[0]
        for row in db.execute(
            f"SELECT recipient_staff_id FROM staff_notifications WHERE notification_id IN ({marks})",
            tuple(notification_ids),
        )
    }


def bookmarked_ids(db, staff_id, item_type, ids):
    """Return the subset of ``ids`` bookmarked by ``staff_id`` under ``item_type``."""
    if not ids:
        return set()
    marks = ",".join("?" for _ in ids)
    return {row[0] for row in db.execute(
        f"SELECT item_id FROM staff_bookmarks WHERE staff_id=? AND item_type=? AND item_id IN ({marks})",
        (staff_id, item_type, *ids),
    )}


def toggle_bookmark_tx(db, item_type, item_id, *, actor, note="", allowed_projects=None):
    """Toggle a staff member's personal bookmark on a notification, message, or task."""
    if not db.in_transaction:
        raise RuntimeError("bookmark write outside transaction")
    records.require_actor(db, actor)
    if item_type not in BOOKMARK_TYPES:
        raise records.InvalidFields(["item_type"])
    if type(item_id) is not int or item_id <= 0:
        raise records.InvalidFields(["item_id"])
    bad = []
    clean_note = records.text_field({"note": note}, bad, "note", 200)
    if bad:
        raise records.InvalidFields(bad)
    # Verify target exists, is within allowed_projects, and belongs to / is visible to actor
    if item_type == "notification":
        scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
        exists = db.execute(
            f"SELECT 1 FROM staff_notifications "
            f"WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql}",
            (item_id, actor, *scope_args),
        ).fetchone()
    elif item_type == "message":
        m_scope_sql, m_scope_args = project_scope_sql("m.project_id", allowed_projects)
        exists = db.execute(
            f"SELECT 1 FROM tenant_messages m "
            f"LEFT JOIN tenant_messages pm ON pm.message_id=m.parent_id "
            f"WHERE m.message_id=? AND m.archived_at IS NULL "
            f"AND (m.parent_id IS NULL OR pm.archived_at IS NULL) "
            f"AND {m_scope_sql} "
            f"AND (m.channel != 'direct' "
            f"     OR (m.parent_id IS NULL AND m.author_staff_id=?) "
            f"     OR (m.parent_id IS NOT NULL AND pm.author_staff_id=?) "
            f"     OR EXISTS(SELECT 1 FROM tenant_message_mentions mm "
            f"               WHERE mm.message_id=COALESCE(m.parent_id, m.message_id) AND mm.staff_id=?))",
            (item_id, *m_scope_args, actor, actor, actor),
        ).fetchone()
    else:
        t_scope_sql, t_scope_args = project_scope_sql("project_id", allowed_projects)
        exists = db.execute(
            f"SELECT 1 FROM tenant_tasks WHERE task_id=? AND {t_scope_sql}",
            (item_id, *t_scope_args),
        ).fetchone()
    if exists is None:
        raise ValueError("not_found")

    existing = db.execute(
        "SELECT 1 FROM staff_bookmarks WHERE staff_id=? AND item_type=? AND item_id=?",
        (actor, item_type, item_id),
    ).fetchone()
    now = time.time()
    if existing is not None:
        db.execute(
            "DELETE FROM staff_bookmarks WHERE staff_id=? AND item_type=? AND item_id=?",
            (actor, item_type, item_id),
        )
        audit(db, actor, "bookmark.remove", item_id, {"item_type": item_type}, None)
        return {"item_type": item_type, "item_id": item_id, "bookmarked": False}
    db.execute(
        "INSERT INTO staff_bookmarks(staff_id, item_type, item_id, note, created_at) VALUES(?,?,?,?,?)",
        (actor, item_type, item_id, clean_note, now),
    )
    audit(db, actor, "bookmark.add", item_id, None, {"item_type": item_type, "note": clean_note})
    return {"item_type": item_type, "item_id": item_id, "bookmarked": True, "created_at": now}


def toggle_bookmark(db, item_type, item_id, *, actor, note="", allowed_projects=None):
    """Toggle a staff bookmark inside a transaction."""
    with transaction(db):
        return toggle_bookmark_tx(
            db, item_type, item_id, actor=actor, note=note, allowed_projects=allowed_projects)


def snooze_tx(db, notification_id, *, actor, until_ts=None, minutes=None, allowed_projects=None, now=None):
    """Snooze a notification until ``until_ts`` (or ``now + minutes*60``), clearing snooze when ``until_ts`` is 0/None and ``minutes`` is 0/None."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if type(notification_id) is not int or notification_id <= 0:
        raise records.InvalidFields(["notification_id"])
    current_ts = time.time() if now is None else float(now)
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    row = db.execute(
        f"SELECT notification_id FROM staff_notifications "
        f"WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql}",
        (notification_id, actor, *scope_args),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")

    clear_until = until_ts is None or (type(until_ts) in (int, float) and until_ts == 0)
    clear_min = minutes is None or (type(minutes) is int and minutes == 0)
    if clear_until and clear_min:
        db.execute(
            "UPDATE staff_notifications SET snoozed_until=NULL, snooze_alerted_at=NULL WHERE notification_id=?",
            (notification_id,),
        )
        return {"notification_id": notification_id, "snoozed_until": None}

    if minutes is not None:
        if type(minutes) is not int or minutes <= 0 or minutes * 60 > MAX_SNOOZE_SECONDS:
            raise records.InvalidFields(["minutes"])
        target = current_ts + minutes * 60
    else:
        if type(until_ts) not in (int, float) or until_ts <= current_ts or until_ts - current_ts > MAX_SNOOZE_SECONDS:
            raise records.InvalidFields(["until_ts"])
        target = float(until_ts)

    db.execute(
        "UPDATE staff_notifications SET read_at=NULL, snoozed_until=?, snooze_alerted_at=NULL "
        "WHERE notification_id=?",
        (target, notification_id),
    )
    audit(db, actor, "notification.snooze", notification_id, None, {"snoozed_until": target})
    return {"notification_id": notification_id, "snoozed_until": target}


def snooze(db, notification_id, *, actor, until_ts=None, minutes=None, allowed_projects=None, now=None):
    """Snooze or unsnooze a notification."""
    with transaction(db):
        return snooze_tx(
            db, notification_id, actor=actor, until_ts=until_ts, minutes=minutes,
            allowed_projects=allowed_projects, now=now)


def _hydrate_notifications(db, rows, *, actor=None, now=None):
    if not rows:
        return []
    now = time.time() if now is None else float(now)
    nids = [r["notification_id"] for r in rows]
    staff_ids = {r["actor_staff_id"] for r in rows if r["actor_staff_id"] is not None}
    patient_ids = {r["patient_id"] for r in rows if r["patient_id"] is not None}
    staff_names = {}
    if staff_ids:
        marks = ",".join("?" for _ in staff_ids)
        staff_names = dict(db.execute(
            f"SELECT staff_id, name FROM staff WHERE staff_id IN ({marks})", tuple(staff_ids)))
    patient_names = {}
    if patient_ids:
        marks = ",".join("?" for _ in patient_ids)
        patient_names = dict(db.execute(
            f"SELECT patient_id, name FROM patients WHERE patient_id IN ({marks})", tuple(patient_ids)))
    saved = bookmarked_ids(db, actor, "notification", nids) if actor is not None else set()
    out = []
    for r in rows:
        item = dict(r)
        snoozed_until = item.get("snoozed_until")
        item["snoozed_active"] = bool(snoozed_until and snoozed_until > now)
        item["snoozed_due"] = bool(snoozed_until and snoozed_until <= now and item["read_at"] is None)
        item["read"] = item["read_at"] is not None
        item["bookmarked"] = item["notification_id"] in saved
        item["actor_name"] = staff_names.get(item["actor_staff_id"]) if item["actor_staff_id"] else None
        item["patient_name"] = patient_names.get(item["patient_id"]) if item["patient_id"] else None
        out.append(item)
    return out


def listing(
    db,
    *,
    actor,
    unread_only=False,
    snoozed_only=False,
    bookmarked_only=False,
    category=None,
    limit=50,
    before=None,
    allowed_projects=None,
    now=None,
):
    """List notifications for ``actor`` with unread and snoozed counts."""
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    limit = max(1, min(int(limit or 50), 100))
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    clauses = ["recipient_staff_id=?", "dismissed_at IS NULL", scope_sql]
    args = [actor, *scope_args]
    if snoozed_only:
        clauses.append("snoozed_until IS NOT NULL AND snoozed_until>?")
        args.append(now)
    elif unread_only:
        clauses.append("read_at IS NULL AND (snoozed_until IS NULL OR snoozed_until<=?)")
        args.append(now)
    if bookmarked_only:
        clauses.append(
            "EXISTS(SELECT 1 FROM staff_bookmarks bm WHERE bm.staff_id=? "
            "AND bm.item_type='notification' AND bm.item_id=notification_id)")
        args.append(actor)
    if category:
        if category not in CATEGORIES:
            raise ValueError("bad_request")
        clauses.append("category=?")
        args.append(category)
    if before is not None:
        clauses.append("notification_id<?")
        args.append(int(before))
    where = " AND ".join(clauses)
    rows = db.execute(
        f"SELECT * FROM staff_notifications WHERE {where} ORDER BY notification_id DESC LIMIT ?",
        (*args, limit + 1),
    ).fetchall()
    has_more = len(rows) > limit
    items = _hydrate_notifications(db, rows[:limit], actor=actor, now=now)
    counts = unread_counts(db, actor=actor, allowed_projects=allowed_projects, now=now)
    return {
        "items": items,
        "next_before": items[-1]["notification_id"] if has_more and items else None,
        "unread_total": counts["total"],
        "unread_urgent": counts["urgent"],
        "snoozed_total": counts["snoozed"],
        "bookmarked_total": counts["bookmarked"],
        "unread_by_category": counts["by_category"],
        "latest_id": counts["latest_id"],
    }


def unread_counts(db, *, actor, allowed_projects=None, now=None):
    """Compact unread counts (excluding active snoozes), snoozed count, bookmark count, and latest ID."""
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    by_cat = {}
    total = 0
    urgent = 0
    for row in db.execute(
        f"SELECT category, severity, COUNT(*) AS n FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
        f"AND (snoozed_until IS NULL OR snoozed_until<=?) AND {scope_sql} "
        f"GROUP BY category, severity",
        (actor, now, *scope_args),
    ):
        n = row["n"]
        total += n
        if row["severity"] == "urgent":
            urgent += n
        by_cat[row["category"]] = by_cat.get(row["category"], 0) + n
    snoozed = db.execute(
        f"SELECT COUNT(*) FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND snoozed_until IS NOT NULL "
        f"AND snoozed_until>? AND {scope_sql}",
        (actor, now, *scope_args),
    ).fetchone()[0]
    n_scope_sql, n_scope_args = project_scope_sql("n.project_id", allowed_projects)
    bookmarked = db.execute(
        f"SELECT COUNT(*) FROM staff_notifications n "
        f"JOIN staff_bookmarks bm ON bm.staff_id=n.recipient_staff_id "
        f"AND bm.item_type='notification' AND bm.item_id=n.notification_id "
        f"WHERE n.recipient_staff_id=? AND n.dismissed_at IS NULL AND {n_scope_sql}",
        (actor, *n_scope_args),
    ).fetchone()[0]
    latest = db.execute(
        f"SELECT COALESCE(MAX(notification_id), 0) FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql}",
        (actor, *scope_args),
    ).fetchone()[0]
    return {
        "total": total,
        "urgent": urgent,
        "snoozed": int(snoozed or 0),
        "bookmarked": int(bookmarked or 0),
        "by_category": by_cat,
        "latest_id": int(latest or 0),
    }


def release_due_snoozes(db, *, actor, allowed_projects=None, now=None):
    """Return due snoozed notifications that have not yet re-alerted ``actor`` and mark them alerted atomically."""
    now = time.time() if now is None else float(now)
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    probe = db.execute(
        f"SELECT 1 FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
        f"AND snoozed_until IS NOT NULL AND snoozed_until<=? AND snooze_alerted_at IS NULL "
        f"AND {scope_sql} LIMIT 1",
        (actor, now, *scope_args),
    ).fetchone()
    if probe is None:
        return []
    claimed = []
    with transaction(db):
        rows = db.execute(
            f"SELECT * FROM staff_notifications "
            f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
            f"AND snoozed_until IS NOT NULL AND snoozed_until<=? AND snooze_alerted_at IS NULL "
            f"AND {scope_sql} ORDER BY snoozed_until ASC, notification_id ASC LIMIT 10",
            (actor, now, *scope_args),
        ).fetchall()
        for r in rows:
            cur = db.execute(
                "UPDATE staff_notifications SET snooze_alerted_at=? "
                "WHERE notification_id=? AND snoozed_until=? AND snooze_alerted_at IS NULL "
                "AND read_at IS NULL AND dismissed_at IS NULL",
                (now, r["notification_id"], r["snoozed_until"]),
            )
            if cur.rowcount:
                claimed.append(r)
    return _hydrate_notifications(db, claimed, actor=actor, now=now)


def poll(db, *, actor, after_id=0, initial=False, allowed_projects=None, due_snoozes=None, now=None):
    """Lightweight poll payload: counts, new notifications, due snoozed reminders, on-duty and quiet flags."""
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    after = max(0, int(after_id or 0))
    pref = prefs(db, actor, now=now)
    counts = unread_counts(db, actor=actor, allowed_projects=allowed_projects, now=now)
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    new_rows = []
    cursor_id = counts["latest_id"]
    has_more_new = False
    if not initial and counts["latest_id"] > after:
        rows = db.execute(
            f"SELECT * FROM staff_notifications "
            f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
            f"AND (snoozed_until IS NULL OR snoozed_until<=?) "
            f"AND notification_id>? AND {scope_sql} ORDER BY notification_id ASC LIMIT 21",
            (actor, now, after, *scope_args),
        ).fetchall()
        has_more_new = len(rows) > 20
        delivered = rows[:20]
        new_rows = _hydrate_notifications(db, delivered, actor=actor, now=now)
        if has_more_new and delivered:
            cursor_id = int(delivered[-1]["notification_id"])
    if due_snoozes:
        existing_ids = {item["notification_id"] for item in new_rows}
        for item in due_snoozes:
            if item["notification_id"] not in existing_ids:
                new_rows.append(item)
    return {
        "latest_id": cursor_id,
        "has_more_new": has_more_new,
        "unread_total": counts["total"],
        "unread_urgent": counts["urgent"],
        "snoozed_total": counts["snoozed"],
        "bookmarked_total": counts["bookmarked"],
        "unread_by_category": counts["by_category"],
        "new_items": new_rows,
        "on_duty": pref["on_duty"],
        "quiet_active": in_quiet_hours(pref, now=now),
        "browser_notify": pref["browser_notify"],
    }


def mark_read_tx(db, notification_ids, *, actor, allowed_projects=None):
    """Mark one or more notifications owned by ``actor`` inside ``allowed_projects`` as read and clear any snooze."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(notification_ids, list) or not notification_ids or len(notification_ids) > 200:
        raise records.InvalidFields(["notification_ids"])
    ids = []
    for nid in notification_ids:
        if type(nid) is not int or nid <= 0:
            raise records.InvalidFields(["notification_ids"])
        ids.append(nid)
    now = time.time()
    marks = ",".join("?" for _ in ids)
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    cursor = db.execute(
        f"UPDATE staff_notifications SET read_at=COALESCE(read_at, ?), snoozed_until=NULL "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND notification_id IN ({marks}) AND {scope_sql}",
        (now, actor, *ids, *scope_args),
    )
    return {"updated": cursor.rowcount, "read_at": now}


def mark_read(db, notification_ids, *, actor, allowed_projects=None):
    """Mark specified notifications as read."""
    with transaction(db):
        return mark_read_tx(db, notification_ids, actor=actor, allowed_projects=allowed_projects)


def mark_all_read_tx(db, *, actor, category=None, up_to_id=None, allowed_projects=None, now=None):
    """Mark all currently active unread notifications inside ``allowed_projects`` (preserving future snoozes) as read."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    clauses = [
        "recipient_staff_id=?",
        "read_at IS NULL",
        "dismissed_at IS NULL",
        "(snoozed_until IS NULL OR snoozed_until<=?)",
        scope_sql,
    ]
    args = [actor, now, *scope_args]
    if category:
        if category not in CATEGORIES:
            raise ValueError("bad_request")
        clauses.append("category=?")
        args.append(category)
    if up_to_id is not None:
        if type(up_to_id) is not int or up_to_id <= 0:
            raise records.InvalidFields(["up_to_id"])
        clauses.append("notification_id<=?")
        args.append(up_to_id)
    cursor = db.execute(
        f"UPDATE staff_notifications SET read_at=?, snoozed_until=NULL WHERE {' AND '.join(clauses)}",
        (now, *args),
    )
    return {"updated": cursor.rowcount, "read_at": now}


def mark_all_read(db, *, actor, category=None, up_to_id=None, allowed_projects=None):
    """Mark all unread notifications inside ``allowed_projects`` for ``actor`` as read."""
    with transaction(db):
        return mark_all_read_tx(
            db, actor=actor, category=category, up_to_id=up_to_id, allowed_projects=allowed_projects)


def dismiss_tx(db, notification_id, *, actor, allowed_projects=None):
    """Hide one notification from ``actor``'s inbox without deleting the record."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if type(notification_id) is not int or notification_id <= 0:
        raise records.InvalidFields(["notification_id"])
    now = time.time()
    scope_sql, scope_args = project_scope_sql("project_id", allowed_projects)
    cursor = db.execute(
        f"UPDATE staff_notifications SET dismissed_at=?, read_at=COALESCE(read_at, ?), snoozed_until=NULL "
        f"WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql}",
        (now, now, notification_id, actor, *scope_args),
    )
    if not cursor.rowcount:
        raise ValueError("not_found")
    return {"notification_id": notification_id, "dismissed_at": now}


def dismiss(db, notification_id, *, actor, allowed_projects=None):
    """Hide one notification from ``actor``'s inbox."""
    with transaction(db):
        return dismiss_tx(db, notification_id, actor=actor, allowed_projects=allowed_projects)


def sync_overdue_tasks(db, *, today=None):
    """Emit at-most-once-per-day overdue notifications for open/in-progress tasks past their due date."""
    today = today or site_today()
    probe = db.execute(
        "SELECT 1 FROM tenant_tasks "
        "WHERE status IN ('open', 'in_progress') AND due_date IS NOT NULL AND due_date<? LIMIT 1",
        (today,),
    ).fetchone()
    if probe is None:
        return 0
    total = 0
    with transaction(db):
        rows = db.execute(
            "SELECT t.task_id, t.title, t.due_date, t.due_time, t.priority, "
            "t.assignee_staff_id, t.created_by, t.patient_id, t.project_id, t.mcs_message_id, "
            "p.name AS patient_name "
            "FROM tenant_tasks t LEFT JOIN patients p ON p.patient_id=t.patient_id "
            "WHERE t.status IN ('open', 'in_progress') AND t.due_date IS NOT NULL AND t.due_date<?",
            (today,),
        ).fetchall()
        for row in rows:
            targets = [sid for sid in (row["assignee_staff_id"], row["created_by"]) if sid is not None]
            if not targets:
                continue
            prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
            due_text = f"{row['due_date']}{' ' + row['due_time'] if row['due_time'] else ''}"
            created = emit_tx(
                db,
                recipients=targets,
                category="task_overdue",
                severity="urgent" if row["priority"] in ("urgent", "high") else "important",
                title=f"期限超過: {prefix}{row['title']}",
                summary=f"期限 {due_text} を過ぎています。対応状況を確認してください。",
                entity_type="tenant_task",
                entity_id=row["task_id"],
                patient_id=row["patient_id"],
                project_id=row["project_id"],
                mcs_message_id=row["mcs_message_id"],
                dedupe_key=f"task_overdue:{row['task_id']}:{today}",
            )
            total += len(created)
    return total


def _sync_state(db, key):
    row = db.execute("SELECT value FROM notification_sync_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row is not None else None


def _set_sync_state_tx(db, key, value, now):
    db.execute(
        "INSERT INTO notification_sync_state(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, str(value), now),
    )


def project_sync_cursors(db):
    """Saved per-project ``(first_seen, message_id)`` cursors in ``notification_sync_state``."""
    out = {}
    for row in db.execute("SELECT key, value FROM notification_sync_state WHERE key LIKE 'mcs_proj_cursor:%'"):
        raw_pid = row["key"].split(":", 1)[1]
        if not raw_pid.isdigit():
            continue
        try:
            data = json.loads(row["value"])
            out[int(raw_pid)] = (float(data.get("first_seen") or 0.0), int(data.get("message_id") or 0))
        except (TypeError, ValueError):
            continue
    return out


def urgent_sync_cursor(db, scope_tag="all"):
    """Saved ``(first_seen_at, item_id)`` cursor for late-urgent follow-up paging within ``scope_tag``."""
    raw = _sync_state(db, f"mcs_urgent_cursor:{scope_tag}")
    if not raw:
        baseline = _sync_state(db, "mcs_urgent_baseline_ts")
        if baseline is None:
            return None
        try:
            return (float(baseline), "")
        except ValueError:
            return None
    try:
        data = json.loads(raw)
        return (float(data.get("ts") or 0.0), str(data.get("item_id") or ""))
    except (TypeError, ValueError):
        return None


def _staff_mcs_sender_map(db):
    """Map external mcs_sender IDs to staff_id so staff aren't notified of their own MCS posts."""
    rows = db.execute(
        "SELECT staff_id, external_id FROM staff_identities WHERE kind='mcs_sender' AND ended_at IS NULL"
    ).fetchall()
    return {str(row["external_id"]).strip(): row["staff_id"] for row in rows if row["external_id"]}


def _care_team_state(db):
    """Return ``(active_by_staff, ever_assigned_patients)`` honoring the office-default rule (#546)."""
    active_by_staff = {}
    ever_assigned = set()
    for row in db.execute("SELECT staff_id, patient_id, ended_at FROM care_team"):
        ever_assigned.add(row["patient_id"])
        if row["ended_at"] is None:
            active_by_staff.setdefault(row["staff_id"], set()).add(row["patient_id"])
    return active_by_staff, ever_assigned


def _late_urgent_key(project_id, message_id):
    return f"mcs_urgent_late:{project_id}:{message_id}"


def _early_alerts(db, staff_ids, fresh):
    """A follow-up can reach staff before the post's page, even in an earlier snapshot."""
    keys = [_late_urgent_key(int(ev["project_id"]), int(ev["message_id"])) for ev in fresh]
    if not keys or not staff_ids:
        return set()
    # Look up the existing recipient/key index once per page. Read/dismissed alerts still count.
    return {(sid, key) for sid, key in db.execute(
        "SELECT recipient_staff_id, dedupe_key FROM staff_notifications "
        f"WHERE recipient_staff_id IN ({','.join('?' for _ in staff_ids)}) "
        f"AND dedupe_key IN ({','.join('?' for _ in keys)})",
        (*staff_ids, *keys),
    )}


def sync_mcs_posts(
    db,
    mcs_events,
    *,
    generation_id,
    max_message_id,
    urgent_followups=(),
    more_pending=False,
    project_baselines=None,
    scope_tag="all",
    urgent_cursor_advance=None,
    now=None,
):
    """Ingest newly observed MCS posts and late-promoted urgent follow-ups idempotently.

    - Tracks per-project ``(first_seen, message_id)`` cursors when ``project_baselines`` / ``first_seen``
      are supplied, so catch-up posts with older external IDs and scope-widening restarts never miss alerts.
    - Uses ``homecare_links.personal_projects`` (``kind='patient_room'``) to attach individual ``patient_id``;
      facility group rooms never attribute posts to one resident even when only one resident is linked.
    - Advances per-scope urgent follow-up paging cursors so >100 older open urgent items never block new promotions.
    """
    now = time.time() if now is None else float(now)
    gen_key = "mcs_last_generation" if scope_tag == "all" else f"mcs_last_generation:{scope_tag}"
    last_gen = _sync_state(db, gen_key)
    last_id_raw = _sync_state(db, "mcs_last_message_id")
    existing_proj_cursors = project_sync_cursors(db)

    # First-ever initialization (or initializing brand-new projects without flooding historical posts)
    if last_id_raw is None and not existing_proj_cursors:
        max_urgent_ts = max([now, *(float(u.get("first_seen_at") or 0) for u in (urgent_followups or ()))])
        max_urgent_item = ""
        if urgent_followups:
            best = max(urgent_followups, key=lambda u: (float(u.get("first_seen_at") or 0.0), str(u.get("item_id") or "")))
            if float(best.get("first_seen_at") or 0.0) >= max_urgent_ts:
                max_urgent_item = str(best.get("item_id") or "")
        with transaction(db):
            _set_sync_state_tx(db, "mcs_last_message_id", int(max_message_id or 0), now)
            _set_sync_state_tx(db, "mcs_urgent_baseline_ts", max_urgent_ts, now)
            _set_sync_state_tx(
                db, f"mcs_urgent_cursor:{scope_tag}",
                json.dumps({"ts": max_urgent_ts, "item_id": max_urgent_item}), now,
            )
            if project_baselines:
                for pid, (fs, mid) in project_baselines.items():
                    _set_sync_state_tx(
                        db, f"mcs_proj_cursor:{int(pid)}",
                        json.dumps({"first_seen": float(fs or 0.0), "message_id": int(mid or 0)}), now,
                    )
            if generation_id and not more_pending:
                _set_sync_state_tx(db, gen_key, generation_id, now)
        return 0

    if generation_id and last_gen == generation_id and not mcs_events and not urgent_followups and not project_baselines:
        return 0

    last_id = int(last_id_raw or 0)
    urgent_baseline = float(_sync_state(db, "mcs_urgent_baseline_ts") or 0.0)
    cur_urgent = urgent_sync_cursor(db, scope_tag) or (urgent_baseline, "")

    baseline_map = {
        int(k): (float(v[0] or 0.0), int(v[1] or 0))
        for k, v in (project_baselines or {}).items()
    }
    fresh = []
    for ev in (mcs_events or ()):
        pid = int(ev.get("project_id") or 0)
        mid = int(ev.get("message_id") or 0)
        if mid <= 0:
            continue
        if "first_seen" in ev and ev["first_seen"] is not None:
            fs = float(ev["first_seen"])
            cur = existing_proj_cursors.get(pid)
            if cur is None:
                base_cur = baseline_map.get(pid)
                if base_cur is not None:
                    if (mid > base_cur[1] if base_cur[0] == 0.0 else (fs, mid) > base_cur):
                        fresh.append(ev)
                elif mid > last_id or (fs, mid) > (0.0, 0):
                    fresh.append(ev)
            elif (mid > cur[1] if cur[0] == 0.0 else (fs, mid) > cur):
                fresh.append(ev)
        elif mid > last_id:
            fresh.append(ev)

    fresh_ids = {int(ev["message_id"]) for ev in fresh}
    late_urgents = []
    for u in (urgent_followups or ()):
        u_mid = int(u.get("message_id") or 0)
        u_ts = float(u.get("first_seen_at") or 0.0)
        u_item = str(u.get("item_id") or "")
        if u_mid <= 0 or u_mid in fresh_ids:
            continue
        if (u_ts, u_item) > cur_urgent and u_ts > urgent_baseline:
            late_urgents.append(u)

    if not fresh and not late_urgents:
        if (generation_id and not more_pending and last_gen != generation_id) or urgent_cursor_advance or project_baselines:
            with transaction(db):
                if project_baselines:
                    for pid, (fs, mid) in project_baselines.items():
                        if int(pid) not in existing_proj_cursors:
                            _set_sync_state_tx(
                                db, f"mcs_proj_cursor:{int(pid)}",
                                json.dumps({"first_seen": float(fs or 0.0), "message_id": int(mid or 0)}), now,
                            )
                if urgent_cursor_advance is not None:
                    adv_ts, adv_item = urgent_cursor_advance
                    if (float(adv_ts), str(adv_item)) > cur_urgent:
                        _set_sync_state_tx(
                            db, f"mcs_urgent_cursor:{scope_tag}",
                            json.dumps({"ts": float(adv_ts), "item_id": str(adv_item)}), now,
                        )
                if generation_id and not more_pending:
                    _set_sync_state_tx(db, gen_key, generation_id, now)
        return 0

    staff_ids = active_staff_ids(db)
    prefs_by_staff = _prefs_map(db, staff_ids)
    sender_to_staff = _staff_mcs_sender_map(db)
    duty_staff = set(current_duty_staff_ids(db, now=now))
    care_patients, ever_assigned = _care_team_state(db)
    link_rows = homecare_links.current_rows(db)
    project_patients = {}
    for row in link_rows:
        project_patients.setdefault(row["project_id"], set()).add(row["patient_id"])
    # Only 1:1 personal patient_room links may stamp patient_id on an MCS notification.
    personal_patient_by_project = {
        proj_id: pat_id for pat_id, proj_id in homecare_links.personal_projects(link_rows).items()
    }

    def select_recipients(linked_pids, self_staff, urgent):
        # Office default (#546): a linked patient with zero care_team history belongs to everyone.
        has_office_default = any(pid not in ever_assigned for pid in linked_pids)
        targets = []
        for sid in staff_ids:
            if sid == self_staff:
                continue
            pref = prefs_by_staff.get(sid, DEFAULT_PREFS)
            if not urgent and pref.get("mcs_mine_only"):
                on_duty_pass = pref.get("duty_override", True) and sid in duty_staff
                in_care = bool(linked_pids & care_patients.get(sid, set())) or has_office_default
                if not (on_duty_pass or in_care):
                    continue
            targets.append(sid)
        return targets

    emitted = 0
    new_max = max([last_id, *(int(ev["message_id"]) for ev in fresh)]) if fresh else last_id
    updated_proj_cursors = dict(existing_proj_cursors)
    max_urgent_seen = cur_urgent
    with transaction(db):
        if project_baselines:
            for pid, (fs, mid) in project_baselines.items():
                if int(pid) not in updated_proj_cursors:
                    updated_proj_cursors[int(pid)] = (float(fs or 0.0), int(mid or 0))
                    _set_sync_state_tx(
                        db, f"mcs_proj_cursor:{int(pid)}",
                        json.dumps({"first_seen": float(fs or 0.0), "message_id": int(mid or 0)}), now,
                    )

        early_alerts = _early_alerts(db, staff_ids, fresh)
        for ev in fresh:
            msg_id = int(ev["message_id"])
            project_id = int(ev["project_id"])
            urgent = bool(ev.get("urgent"))
            category = "mcs_urgent" if urgent else "mcs_post"
            severity = "urgent" if urgent else "normal"
            sender_id = str(ev.get("sender_id") or "").strip()
            self_staff = sender_to_staff.get(sender_id)
            linked_pids = project_patients.get(project_id, set())
            single_pid = personal_patient_by_project.get(project_id)
            recipients = select_recipients(linked_pids, self_staff, urgent)
            if early_alerts:
                late_key = _late_urgent_key(project_id, msg_id)
                recipients = [sid for sid in recipients if (sid, late_key) not in early_alerts]

            patient_label = _clip(ev.get("patient_name") or f"MCS ID {project_id}", 60)
            sender_label = _clip(ev.get("sender_name") or "投稿者不明", 40)
            if ev.get("body_missing"):
                snippet = "本文未取得の新着投稿があります。MCS画面または再取得後に確認してください。"
            else:
                snippet = _clip(ev.get("summary") or ev.get("body_preview") or "新しい投稿が届きました。", 260)
            prefix = "【緊急MCS】" if urgent else "【MCS】"
            title = f"{prefix}{patient_label}（{sender_label}）"
            created = emit_tx(
                db,
                recipients=recipients,
                category=category,
                severity=severity,
                title=title,
                summary=snippet,
                entity_type="mcs_message",
                entity_id=msg_id,
                patient_id=single_pid,
                project_id=project_id,
                mcs_message_id=msg_id,
                dedupe_key=f"mcs:{project_id}:{msg_id}",
                created_at=ev.get("posted_at_ts") or now,
            )
            emitted += len(created)
            if urgent:
                for sid in recipients:
                    db.execute(
                        "INSERT OR IGNORE INTO notification_sync_state(key, value, updated_at) VALUES(?,?,?)",
                        (f"mcs_urgent_sent:{project_id}:{msg_id}:{sid}", "1", now),
                    )
            if "first_seen" in ev and ev["first_seen"] is not None:
                cand = (float(ev["first_seen"]), msg_id)
                prev = updated_proj_cursors.get(project_id)
                if prev is None or cand > prev:
                    updated_proj_cursors[project_id] = cand

        for u in late_urgents:
            msg_id = int(u.get("message_id") or 0)
            project_id = int(u["project_id"])
            u_key = (float(u.get("first_seen_at") or 0.0), str(u.get("item_id") or ""))
            if u_key > max_urgent_seen:
                max_urgent_seen = u_key
            if msg_id <= 0:
                continue
            sender_id = str(u.get("sender_id") or "").strip()
            self_staff = sender_to_staff.get(sender_id)
            linked_pids = project_patients.get(project_id, set())
            single_pid = personal_patient_by_project.get(project_id)
            candidates = select_recipients(linked_pids, self_staff, True)
            recipients = [
                sid for sid in candidates
                if _sync_state(db, f"mcs_urgent_sent:{project_id}:{msg_id}:{sid}") is None
            ]
            if not recipients:
                continue
            patient_label = _clip(u.get("patient_name") or f"MCS ID {project_id}", 60)
            sender_label = _clip(u.get("sender_name") or "投稿者不明", 40)
            snippet = _clip(u.get("body_preview") or "緊急の確認項目として検出されました。", 260)
            created = emit_tx(
                db,
                recipients=recipients,
                category="mcs_urgent",
                severity="urgent",
                title=f"【緊急MCS・後追い検出】{patient_label}（{sender_label}）",
                summary=snippet,
                entity_type="mcs_message",
                entity_id=msg_id,
                patient_id=single_pid,
                project_id=project_id,
                mcs_message_id=msg_id,
                dedupe_key=_late_urgent_key(project_id, msg_id),
                created_at=u.get("first_seen_at") or now,
            )
            emitted += len(created)

        for pid, (fs, mid) in updated_proj_cursors.items():
            if existing_proj_cursors.get(pid) != (fs, mid):
                _set_sync_state_tx(
                    db, f"mcs_proj_cursor:{pid}",
                    json.dumps({"first_seen": fs, "message_id": mid}), now,
                )
        if urgent_cursor_advance is not None:
            adv = (float(urgent_cursor_advance[0]), str(urgent_cursor_advance[1]))
            if adv > max_urgent_seen:
                max_urgent_seen = adv
        if max_urgent_seen > cur_urgent:
            _set_sync_state_tx(
                db, f"mcs_urgent_cursor:{scope_tag}",
                json.dumps({"ts": max_urgent_seen[0], "item_id": max_urgent_seen[1]}), now,
            )
        if scope_tag == "all" and not more_pending and new_max > last_id:
            _set_sync_state_tx(db, "mcs_last_message_id", new_max, now)
        if generation_id and not more_pending:
            _set_sync_state_tx(db, gen_key, generation_id, now)
    return emitted


def patient_brief(db, patient_id, *, actor, allowed_projects=None, today=None):
    """Compact summary of open tasks and recent/unresolved tenant messages for one patient sheet."""
    records.require_actor(db, actor)
    today = today or site_today()
    scope_sql, scope_args = project_scope_sql("m.project_id", allowed_projects)
    msg_rows = db.execute(
        f"SELECT m.message_id, m.channel, m.patient_id, m.project_id, m.mcs_message_id, "
        f"m.title, m.body, m.priority, m.pinned, m.needs_resolution, m.resolved_at, "
        f"m.author_staff_id, m.created_at, s.name AS author_name, "
        f"EXISTS(SELECT 1 FROM tenant_message_acks a WHERE a.message_id=m.message_id AND a.staff_id=?) AS acked_by_me, "
        f"(SELECT COUNT(*) FROM tenant_messages r WHERE r.parent_id=m.message_id AND r.archived_at IS NULL) AS reply_count "
        f"FROM tenant_messages m JOIN staff s ON s.staff_id=m.author_staff_id "
        f"WHERE m.archived_at IS NULL AND m.parent_id IS NULL AND m.patient_id=? AND {scope_sql} "
        f"AND (m.channel != 'direct' OR m.author_staff_id=? "
        f"     OR EXISTS(SELECT 1 FROM tenant_message_mentions mm WHERE mm.message_id=m.message_id AND mm.staff_id=?)) "
        f"ORDER BY (m.needs_resolution=1 AND m.resolved_at IS NULL) DESC, m.pinned DESC, m.created_at DESC LIMIT 8",
        (actor, int(patient_id), *scope_args, actor, actor),
    ).fetchall()

    t_scope_sql, t_scope_args = project_scope_sql("t.project_id", allowed_projects)
    task_rows = db.execute(
        f"SELECT t.task_id, t.title, t.status, t.priority, t.assignee_staff_id, t.due_date, t.due_time, "
        f"t.project_id, t.mcs_message_id, t.version, a.name AS assignee_name, c.name AS creator_name "
        f"FROM tenant_tasks t LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        f"JOIN staff c ON c.staff_id=t.created_by "
        f"WHERE t.patient_id=? AND t.status IN ('open', 'in_progress') AND {t_scope_sql} "
        f"ORDER BY CASE WHEN t.due_date IS NOT NULL AND t.due_date<? THEN 0 "
        f"              WHEN t.priority='urgent' THEN 1 ELSE 2 END, COALESCE(t.due_date, '9999-12-31'), t.task_id DESC LIMIT 10",
        (int(patient_id), *t_scope_args, today),
    ).fetchall()

    return {
        "patient_id": int(patient_id),
        "messages": [
            {**dict(r), "pinned": bool(r["pinned"]), "needs_resolution": bool(r["needs_resolution"]),
             "acked_by_me": bool(r["acked_by_me"])}
            for r in msg_rows
        ],
        "tasks": [
            {**dict(r), "overdue": bool(r["due_date"] and r["due_date"] < today),
             "due_today": bool(r["due_date"] and r["due_date"] == today)}
            for r in task_rows
        ],
    }


def handover_summary(db, *, actor, today=None, hours=24, allowed_projects=None):
    """Shift handover summary: unacknowledged/unresolved messages, due/overdue tasks, and recent MCS activity."""
    records.require_actor(db, actor)
    today = today or site_today()
    now = time.time()
    since = now - max(1, min(int(hours or 24), 168)) * 3600

    m_scope_sql, m_scope_args = project_scope_sql("m.project_id", allowed_projects)
    msg_where = (
        f"m.archived_at IS NULL AND m.parent_id IS NULL AND {m_scope_sql} "
        f"AND (m.pinned=1 OR (m.needs_resolution=1 AND m.resolved_at IS NULL) "
        f"     OR m.priority IN ('important', 'urgent') OR m.created_at>=?) "
        f"AND (m.channel != 'direct' OR m.author_staff_id=? "
        f"     OR EXISTS(SELECT 1 FROM tenant_message_mentions mm WHERE mm.message_id=m.message_id AND mm.staff_id=?))"
    )
    msg_agg = db.execute(
        f"SELECT "
        f"COALESCE(SUM(CASE WHEN m.author_staff_id != ? "
        f"  AND NOT EXISTS(SELECT 1 FROM tenant_message_acks a WHERE a.message_id=m.message_id AND a.staff_id=?) "
        f"  THEN 1 ELSE 0 END), 0) AS unacked_n, "
        f"COALESCE(SUM(CASE WHEN m.needs_resolution=1 AND m.resolved_at IS NULL THEN 1 ELSE 0 END), 0) AS unres_n "
        f"FROM tenant_messages m WHERE {msg_where}",
        (actor, actor, *m_scope_args, since, actor, actor),
    ).fetchone()
    unacked_messages_total = int(msg_agg["unacked_n"] or 0)
    unresolved_messages_total = int(msg_agg["unres_n"] or 0)

    msg_rows = db.execute(
        f"SELECT m.message_id, m.channel, m.patient_id, m.project_id, m.mcs_message_id, "
        f"m.title, m.body, m.priority, m.pinned, m.needs_resolution, m.resolved_at, "
        f"m.author_staff_id, m.created_at, s.name AS author_name, p.name AS patient_name, "
        f"(SELECT COUNT(*) FROM tenant_message_acks a WHERE a.message_id=m.message_id) AS ack_count, "
        f"EXISTS(SELECT 1 FROM tenant_message_acks a WHERE a.message_id=m.message_id AND a.staff_id=?) AS acked_by_me "
        f"FROM tenant_messages m "
        f"JOIN staff s ON s.staff_id=m.author_staff_id "
        f"LEFT JOIN patients p ON p.patient_id=m.patient_id "
        f"WHERE {msg_where} "
        f"ORDER BY (m.needs_resolution=1 AND m.resolved_at IS NULL) DESC, m.pinned DESC, "
        f"CASE m.priority WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 ELSE 2 END, "
        f"m.created_at DESC LIMIT 30",
        (actor, *m_scope_args, since, actor, actor),
    ).fetchall()
    messages = [
        {**dict(r), "pinned": bool(r["pinned"]), "needs_resolution": bool(r["needs_resolution"]),
         "acked_by_me": bool(r["acked_by_me"])}
        for r in msg_rows
    ]

    t_scope_sql, t_scope_args = project_scope_sql("t.project_id", allowed_projects)
    task_agg = db.execute(
        f"SELECT COUNT(*) AS open_n, "
        f"COALESCE(SUM(CASE WHEN t.due_date IS NOT NULL AND t.due_date<? THEN 1 ELSE 0 END), 0) AS overdue_n, "
        f"COALESCE(SUM(CASE WHEN t.due_date=? THEN 1 ELSE 0 END), 0) AS today_n "
        f"FROM tenant_tasks t WHERE t.status IN ('open', 'in_progress') AND {t_scope_sql}",
        (today, today, *t_scope_args),
    ).fetchone()
    open_tasks_total = int(task_agg["open_n"] or 0)
    overdue_count = int(task_agg["overdue_n"] or 0)
    due_today_count = int(task_agg["today_n"] or 0)

    task_rows = db.execute(
        f"SELECT t.task_id, t.title, t.detail, t.status, t.priority, t.assignee_staff_id, t.created_by, "
        f"t.patient_id, t.project_id, t.mcs_message_id, t.due_date, t.due_time, t.version, t.updated_at, "
        f"a.name AS assignee_name, c.name AS creator_name, p.name AS patient_name "
        f"FROM tenant_tasks t "
        f"LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        f"JOIN staff c ON c.staff_id=t.created_by "
        f"LEFT JOIN patients p ON p.patient_id=t.patient_id "
        f"WHERE t.status IN ('open', 'in_progress') AND {t_scope_sql} "
        f"ORDER BY CASE WHEN t.due_date IS NOT NULL AND t.due_date<? THEN 0 "
        f"              WHEN t.due_date=? THEN 1 "
        f"              WHEN t.priority='urgent' THEN 2 "
        f"              WHEN t.priority='high' THEN 3 ELSE 4 END, "
        f"COALESCE(t.due_date, '9999-12-31'), t.task_id DESC LIMIT 40",
        (*t_scope_args, today, today),
    ).fetchall()
    tasks = []
    for r in task_rows:
        item = dict(r)
        item["overdue"] = bool(r["due_date"] and r["due_date"] < today)
        item["due_today"] = bool(r["due_date"] and r["due_date"] == today)
        tasks.append(item)

    n_scope_sql, n_scope_args = project_scope_sql("project_id", allowed_projects)
    mcs_agg = db.execute(
        f"SELECT COUNT(*) AS recent_n, "
        f"COALESCE(SUM(CASE WHEN read_at IS NULL AND (snoozed_until IS NULL OR snoozed_until<=?) THEN 1 ELSE 0 END), 0) AS unread_n "
        f"FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL "
        f"AND category IN ('mcs_post', 'mcs_urgent') AND created_at>=? AND {n_scope_sql}",
        (now, actor, since, *n_scope_args),
    ).fetchone()
    mcs_recent_total = int(mcs_agg["recent_n"] or 0)
    mcs_unread_total = int(mcs_agg["unread_n"] or 0)

    mcs_rows = db.execute(
        f"SELECT * FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL "
        f"AND category IN ('mcs_post', 'mcs_urgent') AND created_at>=? AND {n_scope_sql} "
        f"ORDER BY CASE severity WHEN 'urgent' THEN 0 ELSE 1 END, notification_id DESC LIMIT 25",
        (actor, since, *n_scope_args),
    ).fetchall()
    mcs_recent = _hydrate_notifications(db, mcs_rows, actor=actor, now=now)

    duty_ids = current_duty_staff_ids(db, now=now)
    duty_staff = []
    if duty_ids:
        marks = ",".join("?" for _ in duty_ids)
        duty_staff = [dict(r) for r in db.execute(
            f"SELECT staff_id, name FROM staff WHERE staff_id IN ({marks}) ORDER BY staff_id", tuple(duty_ids))]

    return {
        "today": today,
        "hours": max(1, min(int(hours or 24), 168)),
        "duty_staff": duty_staff,
        "counts": {
            "unacked_messages": unacked_messages_total,
            "unresolved_messages": unresolved_messages_total,
            "overdue_tasks": overdue_count,
            "due_today_tasks": due_today_count,
            "open_tasks": open_tasks_total,
            "mcs_recent": mcs_recent_total,
            "mcs_unread": mcs_unread_total,
        },
        "messages": messages,
        "tasks": tasks,
        "mcs_recent": mcs_recent,
    }
