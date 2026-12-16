"""ローカル運用のテナント内通知: 通知の生成・既読管理・個人設定・MCS新着同期・期限超過検知・引き継ぎサマリー。"""
from __future__ import annotations

from datetime import datetime
import time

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

# Non-PHI fixed titles used for OS/browser notifications so lock screens never leak patient details.
OS_TITLES = {
    "mcs_post": "新しいMCS投稿が届きました",
    "mcs_urgent": "緊急の確認が必要なMCS投稿があります",
    "message": "新しい院内連絡が届きました",
    "mention": "あなた宛ての院内連絡があります",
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
    "messages": True,
    "mentions": True,
    "tasks": True,
    "task_overdue": True,
    "browser_notify": False,
    "quiet_start": "",
    "quiet_end": "",
}
PREF_BOOL_FIELDS = (
    "mcs_posts", "mcs_urgent", "mcs_mine_only", "messages",
    "mentions", "tasks", "task_overdue", "browser_notify",
)
PREF_FIELDS = (*PREF_BOOL_FIELDS, "quiet_start", "quiet_end")


def _clip(text, limit):
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def active_staff_ids(db):
    """Active staff members in this tenant."""
    return [row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM staff WHERE active=1 ORDER BY staff_id")]


def prefs(db, staff_id):
    """Notification preferences for one staff member, filled with defaults."""
    records.require_actor(db, staff_id)
    row = db.execute("SELECT * FROM staff_notification_prefs WHERE staff_id=?", (staff_id,)).fetchone()
    if row is None:
        return {"staff_id": staff_id, **DEFAULT_PREFS, "updated_at": None}
    out = {"staff_id": staff_id, "updated_at": row["updated_at"]}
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
    if bool(next_vals["quiet_start"]) != bool(next_vals["quiet_end"]):
        bad.extend(["quiet_start", "quiet_end"])
    if bad:
        raise records.InvalidFields(bad)
    now = time.time()
    db.execute(
        "INSERT INTO staff_notification_prefs("
        "staff_id, mcs_posts, mcs_urgent, mcs_mine_only, messages, mentions, tasks, task_overdue, "
        "browser_notify, quiet_start, quiet_end, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(staff_id) DO UPDATE SET "
        "mcs_posts=excluded.mcs_posts, mcs_urgent=excluded.mcs_urgent, mcs_mine_only=excluded.mcs_mine_only, "
        "messages=excluded.messages, mentions=excluded.mentions, tasks=excluded.tasks, "
        "task_overdue=excluded.task_overdue, browser_notify=excluded.browser_notify, "
        "quiet_start=excluded.quiet_start, quiet_end=excluded.quiet_end, updated_at=excluded.updated_at",
        (actor, *(int(next_vals[f]) for f in PREF_BOOL_FIELDS),
         next_vals["quiet_start"], next_vals["quiet_end"], now),
    )
    audit(db, actor, "notification_prefs.update", actor,
          {k: current[k] for k in PREF_FIELDS}, next_vals)
    return {"staff_id": actor, **next_vals, "updated_at": now}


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


def _hydrate_notifications(db, rows):
    if not rows:
        return []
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
    out = []
    for r in rows:
        item = dict(r)
        item["read"] = item["read_at"] is not None
        item["actor_name"] = staff_names.get(item["actor_staff_id"]) if item["actor_staff_id"] else None
        item["patient_name"] = patient_names.get(item["patient_id"]) if item["patient_id"] else None
        out.append(item)
    return out


def listing(db, *, actor, unread_only=False, category=None, limit=50, before=None):
    """List notifications for ``actor`` with unread counts by category."""
    records.require_actor(db, actor)
    limit = max(1, min(int(limit or 50), 100))
    clauses = ["recipient_staff_id=?", "dismissed_at IS NULL"]
    args = [actor]
    if unread_only:
        clauses.append("read_at IS NULL")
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
    items = _hydrate_notifications(db, rows[:limit])
    counts = unread_counts(db, actor=actor)
    return {
        "items": items,
        "next_before": items[-1]["notification_id"] if has_more and items else None,
        "unread_total": counts["total"],
        "unread_urgent": counts["urgent"],
        "unread_by_category": counts["by_category"],
        "latest_id": counts["latest_id"],
    }


def unread_counts(db, *, actor):
    """Compact unread counts and latest notification ID for one staff member."""
    records.require_actor(db, actor)
    by_cat = {}
    total = 0
    urgent = 0
    for row in db.execute(
        "SELECT category, severity, COUNT(*) AS n FROM staff_notifications "
        "WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
        "GROUP BY category, severity",
        (actor,),
    ):
        n = row["n"]
        total += n
        if row["severity"] == "urgent":
            urgent += n
        by_cat[row["category"]] = by_cat.get(row["category"], 0) + n
    latest = db.execute(
        "SELECT COALESCE(MAX(notification_id), 0) FROM staff_notifications "
        "WHERE recipient_staff_id=? AND dismissed_at IS NULL",
        (actor,),
    ).fetchone()[0]
    return {
        "total": total,
        "urgent": urgent,
        "by_category": by_cat,
        "latest_id": int(latest or 0),
    }


def poll(db, *, actor, after_id=0, now=None):
    """Lightweight poll payload: counts, newly arrived notifications after ``after_id``, and quiet-hour flag."""
    records.require_actor(db, actor)
    after = max(0, int(after_id or 0))
    pref = prefs(db, actor)
    counts = unread_counts(db, actor=actor)
    new_rows = []
    if after > 0 and counts["latest_id"] > after:
        rows = db.execute(
            "SELECT * FROM staff_notifications "
            "WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
            "AND notification_id>? ORDER BY notification_id ASC LIMIT 20",
            (actor, after),
        ).fetchall()
        new_rows = _hydrate_notifications(db, rows)
    return {
        "latest_id": counts["latest_id"],
        "unread_total": counts["total"],
        "unread_urgent": counts["urgent"],
        "unread_by_category": counts["by_category"],
        "new_items": new_rows,
        "quiet_active": in_quiet_hours(pref, now=now),
        "browser_notify": pref["browser_notify"],
    }


def mark_read_tx(db, notification_ids, *, actor):
    """Mark one or more notifications owned by ``actor`` as read."""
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
    cursor = db.execute(
        f"UPDATE staff_notifications SET read_at=? "
        f"WHERE recipient_staff_id=? AND read_at IS NULL AND dismissed_at IS NULL AND notification_id IN ({marks})",
        (now, actor, *ids),
    )
    return {"updated": cursor.rowcount, "read_at": now}


def mark_read(db, notification_ids, *, actor):
    """Mark specified notifications as read."""
    with transaction(db):
        return mark_read_tx(db, notification_ids, actor=actor)


def mark_all_read_tx(db, *, actor, category=None, up_to_id=None):
    """Mark all unread notifications for ``actor`` (optionally filtered) as read."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    clauses = ["recipient_staff_id=?", "read_at IS NULL", "dismissed_at IS NULL"]
    args = [actor]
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
    now = time.time()
    cursor = db.execute(
        f"UPDATE staff_notifications SET read_at=? WHERE {' AND '.join(clauses)}",
        (now, *args),
    )
    return {"updated": cursor.rowcount, "read_at": now}


def mark_all_read(db, *, actor, category=None, up_to_id=None):
    """Mark all unread notifications for ``actor`` as read."""
    with transaction(db):
        return mark_all_read_tx(db, actor=actor, category=category, up_to_id=up_to_id)


def dismiss_tx(db, notification_id, *, actor):
    """Hide one notification from ``actor``'s inbox without deleting the record."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if type(notification_id) is not int or notification_id <= 0:
        raise records.InvalidFields(["notification_id"])
    now = time.time()
    cursor = db.execute(
        "UPDATE staff_notifications SET dismissed_at=?, read_at=COALESCE(read_at, ?) "
        "WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NULL",
        (now, now, notification_id, actor),
    )
    if not cursor.rowcount:
        raise ValueError("not_found")
    return {"notification_id": notification_id, "dismissed_at": now}


def dismiss(db, notification_id, *, actor):
    """Hide one notification from ``actor``'s inbox."""
    with transaction(db):
        return dismiss_tx(db, notification_id, actor=actor)


def sync_overdue_tasks(db, *, today=None):
    """Emit at-most-once-per-day overdue notifications for open/in-progress tasks past their due date."""
    today = today or site_today()
    rows = db.execute(
        "SELECT t.task_id, t.title, t.due_date, t.due_time, t.priority, "
        "t.assignee_staff_id, t.created_by, t.patient_id, t.project_id, t.mcs_message_id, "
        "p.name AS patient_name "
        "FROM tenant_tasks t LEFT JOIN patients p ON p.patient_id=t.patient_id "
        "WHERE t.status IN ('open', 'in_progress') AND t.due_date IS NOT NULL AND t.due_date<?",
        (today,),
    ).fetchall()
    if not rows:
        return 0
    total = 0
    with transaction(db):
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


def _staff_mcs_sender_map(db):
    """Map external mcs_sender IDs to staff_id so staff aren't notified of their own MCS posts."""
    rows = db.execute(
        "SELECT staff_id, external_id FROM staff_identities WHERE kind='mcs_sender' AND ended_at IS NULL"
    ).fetchall()
    return {str(row["external_id"]).strip(): row["staff_id"] for row in rows if row["external_id"]}


def _staff_care_patients(db):
    """Map staff_id to the set of patient_ids on their active care team."""
    out = {}
    for row in db.execute("SELECT staff_id, patient_id FROM care_team WHERE ended_at IS NULL"):
        out.setdefault(row["staff_id"], set()).add(row["patient_id"])
    return out


def sync_mcs_posts(db, mcs_events, *, generation_id, max_message_id):
    """Ingest newly observed MCS posts into staff notifications idempotently.

    On the very first run (no baseline stored yet), records ``max_message_id`` as the baseline without
    flooding staff with historical posts. Thereafter, emits notifications for each new post in ``mcs_events``
    while respecting per-staff preferences, care-team scope, and self-post suppression.
    """
    now = time.time()
    last_gen = _sync_state(db, "mcs_last_generation")
    last_id_raw = _sync_state(db, "mcs_last_message_id")
    if last_id_raw is None:
        with transaction(db):
            _set_sync_state_tx(db, "mcs_last_message_id", int(max_message_id or 0), now)
            if generation_id:
                _set_sync_state_tx(db, "mcs_last_generation", generation_id, now)
        return 0
    if generation_id and last_gen == generation_id and not mcs_events:
        return 0
    last_id = int(last_id_raw)
    fresh = [ev for ev in (mcs_events or ()) if int(ev.get("message_id") or 0) > last_id]
    if not fresh:
        if generation_id and last_gen != generation_id:
            with transaction(db):
                _set_sync_state_tx(db, "mcs_last_generation", generation_id, now)
        return 0

    staff_ids = active_staff_ids(db)
    prefs_by_staff = _prefs_map(db, staff_ids)
    sender_to_staff = _staff_mcs_sender_map(db)
    care_patients = _staff_care_patients(db)
    # Reverse map: project_id -> set of linked patient_ids
    project_patients = {}
    for row in homecare_links.current_rows(db):
        project_patients.setdefault(row["project_id"], set()).add(row["patient_id"])

    emitted = 0
    new_max = max(last_id, *(int(ev["message_id"]) for ev in fresh))
    with transaction(db):
        for ev in fresh:
            msg_id = int(ev["message_id"])
            project_id = int(ev["project_id"])
            urgent = bool(ev.get("urgent"))
            category = "mcs_urgent" if urgent else "mcs_post"
            severity = "urgent" if urgent else "normal"
            sender_id = str(ev.get("sender_id") or "").strip()
            self_staff = sender_to_staff.get(sender_id)
            linked_pids = project_patients.get(project_id, set())
            single_pid = next(iter(linked_pids)) if len(linked_pids) == 1 else None

            recipients = []
            for sid in staff_ids:
                if sid == self_staff:
                    continue
                pref = prefs_by_staff.get(sid, DEFAULT_PREFS)
                if pref.get("mcs_mine_only") and not urgent:
                    if not (linked_pids & care_patients.get(sid, set())):
                        continue
                recipients.append(sid)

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
        _set_sync_state_tx(db, "mcs_last_message_id", new_max, now)
        if generation_id:
            _set_sync_state_tx(db, "mcs_last_generation", generation_id, now)
    return emitted


def handover_summary(db, *, actor, today=None, hours=24):
    """Shift handover summary: unacknowledged important messages, due/overdue tasks, and recent MCS activity."""
    records.require_actor(db, actor)
    today = today or site_today()
    since = time.time() - max(1, min(int(hours or 24), 168)) * 3600

    # 1. Important or pinned unarchived messages (excluding direct messages not addressed to actor)
    msg_rows = db.execute(
        "SELECT m.message_id, m.channel, m.patient_id, m.project_id, m.mcs_message_id, "
        "m.title, m.body, m.priority, m.pinned, m.author_staff_id, m.created_at, "
        "s.name AS author_name, p.name AS patient_name, "
        "(SELECT COUNT(*) FROM tenant_message_acks a WHERE a.message_id=m.message_id) AS ack_count, "
        "EXISTS(SELECT 1 FROM tenant_message_acks a WHERE a.message_id=m.message_id AND a.staff_id=?) AS acked_by_me "
        "FROM tenant_messages m "
        "JOIN staff s ON s.staff_id=m.author_staff_id "
        "LEFT JOIN patients p ON p.patient_id=m.patient_id "
        "WHERE m.archived_at IS NULL AND m.parent_id IS NULL "
        "AND (m.pinned=1 OR m.priority IN ('important', 'urgent') OR m.created_at>=?) "
        "AND (m.channel != 'direct' OR m.author_staff_id=? "
        "     OR EXISTS(SELECT 1 FROM tenant_message_mentions mm WHERE mm.message_id=m.message_id AND mm.staff_id=?)) "
        "ORDER BY m.pinned DESC, CASE m.priority WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 ELSE 2 END, "
        "m.created_at DESC LIMIT 30",
        (actor, since, actor, actor),
    ).fetchall()
    messages = [{**dict(r), "pinned": bool(r["pinned"]), "acked_by_me": bool(r["acked_by_me"])} for r in msg_rows]

    # 2. Active tasks: overdue, due today, urgent/high, or assigned to actor
    task_rows = db.execute(
        "SELECT t.task_id, t.title, t.detail, t.status, t.priority, t.assignee_staff_id, t.created_by, "
        "t.patient_id, t.project_id, t.mcs_message_id, t.due_date, t.due_time, t.version, t.updated_at, "
        "a.name AS assignee_name, c.name AS creator_name, p.name AS patient_name "
        "FROM tenant_tasks t "
        "LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        "JOIN staff c ON c.staff_id=t.created_by "
        "LEFT JOIN patients p ON p.patient_id=t.patient_id "
        "WHERE t.status IN ('open', 'in_progress') "
        "ORDER BY CASE WHEN t.due_date IS NOT NULL AND t.due_date<? THEN 0 "
        "              WHEN t.due_date=? THEN 1 "
        "              WHEN t.priority='urgent' THEN 2 "
        "              WHEN t.priority='high' THEN 3 ELSE 4 END, "
        "COALESCE(t.due_date, '9999-12-31'), t.task_id DESC LIMIT 40",
        (today, today),
    ).fetchall()
    tasks = []
    overdue_count = 0
    due_today_count = 0
    for r in task_rows:
        item = dict(r)
        is_overdue = bool(r["due_date"] and r["due_date"] < today)
        is_today = bool(r["due_date"] and r["due_date"] == today)
        item["overdue"] = is_overdue
        item["due_today"] = is_today
        if is_overdue:
            overdue_count += 1
        elif is_today:
            due_today_count += 1
        tasks.append(item)

    # 3. Recent MCS notifications for this staff member
    mcs_rows = db.execute(
        "SELECT * FROM staff_notifications "
        "WHERE recipient_staff_id=? AND dismissed_at IS NULL "
        "AND category IN ('mcs_post', 'mcs_urgent') AND created_at>=? "
        "ORDER BY CASE severity WHEN 'urgent' THEN 0 ELSE 1 END, notification_id DESC LIMIT 25",
        (actor, since),
    ).fetchall()
    mcs_recent = _hydrate_notifications(db, mcs_rows)

    return {
        "today": today,
        "hours": max(1, min(int(hours or 24), 168)),
        "counts": {
            "unacked_messages": sum(1 for m in messages if not m["acked_by_me"]),
            "overdue_tasks": overdue_count,
            "due_today_tasks": due_today_count,
            "open_tasks": len(tasks),
            "mcs_recent": len(mcs_recent),
            "mcs_unread": sum(1 for n in mcs_recent if not n["read"]),
        },
        "messages": messages,
        "tasks": tasks,
        "mcs_recent": mcs_recent,
    }
