"""ローカル運用のテナント内通知: 通知・スヌーズ・しおり・当番連携・個人設定・MCS新着/後追い緊急同期・引き継ぎ。"""
from __future__ import annotations

from datetime import datetime
import json
import re
import sqlite3
import time

import homecare_duties
import homecare_links
import homecare_records as records
from homecare_store import Conflict, audit, escape_like, in_values, transaction
from mcs_util import payload_hash, positive
from homecare_visits import SITE_TIME

CATEGORIES = (
    "mcs_post", "mcs_urgent", "message", "mention",
    "task_assigned", "task_updated", "task_overdue", "task_completed",
    "system_alert", "system_notice",
)
SEVERITIES = ("info", "normal", "important", "urgent")
SORT_MODES = ("newest", "oldest", "severity")
SEVERITY_ORDER_SQL = (
    "CASE severity WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 "
    "WHEN 'normal' THEN 2 ELSE 3 END"
)
SEVERITY_RANKS = {"urgent": 0, "important": 1, "normal": 2, "info": 3}
# The severity page cursor is opaque to clients: the rank of the last row's severity
# and its notification id, so paging never skips or repeats rows sharing one rank.
_SEVERITY_CURSOR = re.compile(r"^s([0-3])x([1-9][0-9]{0,18})$")
ENTITY_TYPES = ("mcs_message", "tenant_message", "tenant_task", "patient", "system")
BOOKMARK_TYPES = ("notification", "message", "task")
MAX_SNOOZE_SECONDS = 14 * 86400
SNOOZE_REEMIT_WINDOW_S = 120.0
SNOOZE_MAX_REEMIT_SPAN_S = 3600.0
RETENTION_SECONDS = 90 * 86400
URGENT_SENT_RETENTION_SECONDS = 7 * 86400
_TITLE_LIMIT = 160
_SUMMARY_LIMIT = 400

# Non-PHI fixed titles used for OS/browser notifications so lock screens never leak patient details.
OS_TITLES = {
    "mcs_post": "新しいMCS投稿が届きました",
    "mcs_urgent": "緊急の確認が必要なMCS投稿があります",
    "message": "新しい事業所内の連絡が届きました",
    "mention": "あなた宛ての事業所内の連絡があります",
    "task_assigned": "新しいタスクが割り当てられました",
    "task_updated": "担当タスクに更新があります",
    "task_overdue": "期限を過ぎたタスクがあります",
    "task_completed": "依頼したタスクが完了しました",
    "system_alert": "システムの運用状況を確認してください",
    "system_notice": "システムのお知らせがあります",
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
    "system_alert": None,
    "system_notice": None,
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


def _compact(text):
    return " ".join(str(text or "").split())


def _clip(text, limit):
    cleaned = _compact(text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1] + "…"


def message_preview(heading, body, *, author_name, patient_name, channel, needs_resolution):
    """Build the full text before the notification limits are applied."""
    prefix = f"【{patient_name}】" if patient_name else ("【個別】" if channel == "direct" else "【事業所内の連絡】")
    if needs_resolution:
        prefix = f"【要返答】{prefix}"
    title = f"{prefix}{heading}" if heading else f"{prefix}{author_name}からの連絡"
    return title, f"{author_name}: {body}"


def project_scope_sql(db, column, allowed_projects):
    """SQL clause and parameters restricting nullable ``column`` to ``allowed_projects`` when scoped.

    A row without a room is in scope when it names no patient (an office-wide message or a system notice)
    or when its patient is inside the launch scope — a patient reached through a shared facility room keeps
    rows without a room of their own. A restricted launch never sees a row about a patient outside its
    scope (#1206). ``column`` is a fixed literal ending in ``project_id``, and the same table carries
    ``patient_id`` beside it."""
    if allowed_projects is None:
        return "1=1", ()
    patient_column = column[: -len("project_id")] + "patient_id"
    # A room can be reassigned. Its old rows still name the former patient.
    patients, patient_args = in_values(sorted(homecare_links.in_scope_patient_ids(db, allowed_projects)))
    rooms, room_args = in_values(sorted(pid for pid in allowed_projects if positive(pid)))
    return (
        f"(({column} IS NULL OR {column} IN ({rooms})) "
        f"AND ({patient_column} IS NULL OR {patient_column} IN ({patients})))",
        (*room_args, *patient_args),
    )


def visible_threads_sql(db, actor, allowed_projects, *, alias="m"):
    """Only active thread roots in scope, restricted to sender and current recipients for direct messages."""
    scope, args = project_scope_sql(db, f"{alias}.project_id", allowed_projects)
    clause = (
        f"{alias}.archived_at IS NULL AND {alias}.parent_id IS NULL AND {scope} "
        f"AND ({alias}.channel != 'direct' OR {alias}.author_staff_id=? OR EXISTS("
        f"SELECT 1 FROM tenant_message_mentions dm WHERE dm.message_id={alias}.message_id AND dm.staff_id=?))"
    )
    return clause, (*args, actor, actor)


def same_thread_scope_sql(message, root):
    """Require the room, patient and channel inherited at creation, including null references."""
    return (f"{message}.project_id IS {root}.project_id AND {message}.patient_id IS {root}.patient_id "
            f"AND {message}.channel={root}.channel")


def active_replies_sql(root):
    """FROM and WHERE for the replies ``r`` shown under one ``root`` row, for use inside EXISTS or COUNT.

    The index is named because SQLite otherwise reads every message of the root's channel again
    for each root; the exact unhinted plan depends on the SQLite version and statistics."""
    return ("FROM tenant_messages r INDEXED BY tenant_messages_parent "
            f"WHERE r.parent_id={root}.message_id AND r.archived_at IS NULL AND {same_thread_scope_sql('r', root)}")


def notification_scope_sql(db, actor, allowed_projects, *, alias="staff_notifications", require_thread=False):
    """Check the launch scope and the source of a message preview before paging, counting or restoring it."""
    scope, args = project_scope_sql(db, f"{alias}.project_id", allowed_projects)
    # Equality to the scoped notification below also scopes the root. Its audience
    # can change after delivery, including while a notification is hidden.
    thread, audience = visible_threads_sql(db, actor, None, alias="root")
    key = f"{alias}.dedupe_key"
    # entity_id opens the root. The first field after the prefix identifies the
    # actual post, including for a mention added while editing a reply.
    source = f"CAST(substr({key}, instr({key}, ':') + 1) AS INTEGER)"
    # Generic inbox entries with an opaque key need not link to a message.
    # Search always requires a working link, as do all tmsg previews.
    unlinked = "0" if require_thread else f"{key} NOT GLOB 'tmsg*'"
    clause = f"""
        {scope} AND ({alias}.entity_type!='tenant_message' OR COALESCE((
          SELECT {thread} AND root.patient_id IS {alias}.patient_id AND root.project_id IS {alias}.project_id
             AND ({key} NOT GLOB 'tmsg*' OR {key} GLOB 'tmsg:'||root.message_id||':*' OR EXISTS (
               SELECT 1 FROM tenant_messages src WHERE src.message_id={source}
                AND src.archived_at IS NULL AND COALESCE(src.parent_id,src.message_id)=root.message_id
                AND {same_thread_scope_sql("src", "root")}
                AND ({key} GLOB 'tmsg_edit:'||src.message_id||':*'
                     OR (src.parent_id IS NOT NULL AND {key} GLOB 'tmsg_reply:'||src.message_id||':*'))))
            FROM tenant_messages root WHERE root.message_id={alias}.entity_id
        ), {unlinked}))
    """
    return clause, (*args, *audience)


def message_reference_sql(db, actor, allowed_projects, message_ids):
    """Resolve just the requested messages to their visible roots, rejecting broken reply links."""
    visible, args = visible_threads_sql(db, actor, allowed_projects, alias="root")
    marks, id_args = in_values(message_ids)
    # SQLite can prefer a scan of every active feed entry for a set of IDs.
    # NOT INDEXED still allows direct INTEGER PRIMARY KEY lookups.
    query = (
        "FROM tenant_messages m NOT INDEXED JOIN tenant_messages root ON root.message_id=COALESCE(m.parent_id, m.message_id) "
        f"WHERE m.message_id IN ({marks}) AND m.archived_at IS NULL AND {same_thread_scope_sql('m', 'root')} "
        f"AND {visible}"
    )
    return query, (*id_args, *args)


UNACKED_MESSAGE_SQL = (
    "m.author_staff_id != ? AND NOT EXISTS("
    "SELECT 1 FROM tenant_message_acks ak WHERE ak.message_id=m.message_id AND ak.staff_id=?)"
)


def resolve_patient_and_project(db, patient_id, project_id, allowed_projects=None):
    """Cross-fill and verify linked patient_id <-> project_id so MCS timeline and patient sheet stay unified."""
    if project_id is not None and allowed_projects is not None and project_id not in allowed_projects:
        raise ValueError("project_not_allowed")
    if patient_id is not None and project_id is not None:
        if project_id in homecare_links.holds(db):
            raise records.InvalidFields(["project_id"])
        linked_pid = homecare_links.patient_of(db, project_id)
        if linked_pid is not None and linked_pid != patient_id:
            raise records.InvalidFields(["project_id"])
        projects = homecare_links.projects_of(db, patient_id)
        if projects and project_id not in projects:
            raise records.InvalidFields(["project_id"])
        residents = homecare_links.residents_of(db, project_id)
        if residents and patient_id not in residents:
            raise records.InvalidFields(["project_id"])
    elif project_id is not None and patient_id is None:
        linked_pid = homecare_links.patient_of(db, project_id)
        if linked_pid is not None:
            patient_id = linked_pid
    elif patient_id is not None and project_id is None:
        project_id = next((row["project_id"] for row in homecare_links.current_rows(db, patient_id=patient_id)
                           if row["kind"] == "patient_room"
                           and (allowed_projects is None or row["project_id"] in allowed_projects)), None)
    homecare_links.require_patient_scope(db, patient_id, allowed_projects)
    return patient_id, project_id


def active_staff_ids(db):
    """Active staff members in this tenant."""
    return [row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM staff WHERE active=1 ORDER BY staff_id")]


def admin_staff_ids(db):
    """Active administrator staff members in this tenant."""
    return [row["staff_id"] for row in db.execute(
        "SELECT staff_id FROM staff WHERE active=1 AND admin=1 ORDER BY staff_id")]


def current_duty_staff_ids(db, now=None):
    """Active staff currently on duty in the office timezone (JST)."""
    dt = datetime.fromtimestamp(time.time() if now is None else now, SITE_TIME)
    return homecare_duties.duty_staff_ids(db, dt.hour * 60 + dt.minute)


_MENTION_PUNCTUATION = r"\s、。,.!?！？:：;；/／()（）\[\]「」『』<>"
_MENTION_PREFIX = re.compile(rf"[{_MENTION_PUNCTUATION}]")
_MENTION_BOUNDARY = re.compile(rf"^(?:さん|様|先生|氏|君)?(?=$|[{_MENTION_PUNCTUATION}@＠])")
_MENTION_GROUPS = {"全員": "all", "all": "all", "当番": "duty", "onduty": "duty"}
_MENTION_WITH_ID = re.compile(r"^([^@\n]{1,60}?)（職員ID")
_MENTION_ID = re.compile(r" ([1-9][0-9]{0,18})）")


def _mention_target(rest, names, candidates):
    """Return one token and its length. A specified ID may never fall back to the name alone."""
    qualified = _MENTION_WITH_ID.match(rest)
    if qualified:
        label = qualified.group(1)
        identity = _MENTION_ID.match(rest, qualified.end())
        if not identity:
            raise records.InvalidFields(["mention_target"])
        target = int(identity.group(1))
        if label in names:
            if target in names[label] and _MENTION_BOUNDARY.match(rest[identity.end():]):
                return ("staff", target), identity.end()
            raise records.InvalidFields(["mention_target"])
        # A former name can include spaces and punctuation. Only treat the ID
        # as a separate citation if that sentence names its own matching person.
        parts = re.split(r"[。！？!?]", label)
        if len(parts) == 1 or target not in names.get(parts[-1].strip(), ()):
            raise records.InvalidFields(["mention_target"])
    for token in candidates:
        length = len(token)
        group = _MENTION_GROUPS.get(token)
        head = rest[:length]
        if (head.lower() if group else head) != token or not _MENTION_BOUNDARY.match(rest[length:]):
            continue
        if rest.startswith("（職員ID", length):
            raise records.InvalidFields(["mention_target"])
        if group:
            return (group, None), length
        if len(names[token]) != 1:
            raise records.InvalidFields(["mention_target"])
        return ("staff", next(iter(names[token]))), length
    if qualified:
        raise records.InvalidFields(["mention_target"])
    return None, 0


def parse_text_mention_tokens(db, text, *, previous=False, unqualified=None, new_bare_ids=()):
    """Parse unique mentions. Old text can still be corrected after staff names or membership change."""
    raw = str(text or "")
    if "@" not in raw and "＠" not in raw:
        return []
    normalized = "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith((">", "＞")))
    normalized = normalized.replace("＠", "@")
    if "@" not in normalized:
        return []

    names = {}
    for row in db.execute("SELECT staff_id, name FROM staff WHERE active=1"):
        name = row["name"].strip()
        for alias in (name, "".join(name.split())):
            if alias:
                names.setdefault(alias, set()).add(row["staff_id"])
    candidates = sorted(dict.fromkeys((*_MENTION_GROUPS, *names)), key=len, reverse=True)
    # Compare old spellings independently of resolving the rest of the line.
    # A later citation can refer to retired staff and invalidate the entire match.
    guarded = [name for name, ids in names.items() if ids.intersection(new_bare_ids)] if new_bare_ids else ()
    tokens = {}
    pos = 0
    while (marker := normalized.find("@", pos)) >= 0:
        pos = marker + 1
        if marker and not _MENTION_PREFIX.match(normalized[marker - 1]):
            continue
        if any(normalized.startswith(name, pos) and _MENTION_BOUNDARY.match(normalized[pos + len(name):])
               for name in guarded):
            raise records.InvalidFields(["mention_target"])
        try:
            token, length = _mention_target(normalized[pos:], names, candidates)
        except records.InvalidFields:
            if previous:
                continue
            raise
        if token:
            tokens[token] = None
            if unqualified is not None and token[0] == "staff" and not _MENTION_WITH_ID.match(normalized[pos:pos + length]):
                unqualified.add(token[1])
        pos += length
    return list(tokens)


def resolve_text_mention_sources(db, text, *, now=None, previous=False):
    """Resolve non-quoted mention tokens in ``text`` into per-source staff sets and ordered recipients."""
    bare = set()
    tokens = parse_text_mention_tokens(db, text, previous=previous, unqualified=bare)
    ordered = {}
    via_name = set()
    via_duty = set()
    via_all = set()
    for kind, val in tokens:
        if kind == "all":
            targets = active_staff_ids(db)
            via_all.update(targets)
        elif kind == "duty":
            targets = current_duty_staff_ids(db, now=now)
            via_duty.update(targets)
        else:
            targets = (val,)
            via_name.add(val)
        for sid in targets:
            ordered[sid] = None
    return {
        "ordered": list(ordered),
        "via_name": via_name,
        "unqualified": bare,
        "via_duty": via_duty,
        "via_all": via_all,
        "has_duty": ("duty", None) in tokens,
        "has_all": ("all", None) in tokens,
    }


def resolve_text_mentions(db, text, *, now=None, previous=False):
    """Extract staff IDs mentioned in non-quoted lines of ``text`` via @氏名, @全員/@all, or @当番/@onduty.

    Uses longest-match positional scanning with token boundary checks so a shorter staff name never
    matches as a prefix of a longer staff name, and quoted lines (starting with ``>`` / ``＞``) never
    re-trigger mentions (such as a rotated ``@当番``).
    """
    return resolve_text_mention_sources(db, text, now=now, previous=previous)["ordered"]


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
    marks, params = in_values(staff_ids)
    rows = {row["staff_id"]: row for row in db.execute(
        f"SELECT * FROM staff_notification_prefs WHERE staff_id IN ({marks})", params)}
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
    return _emit_tx(
        db, {}, recipients=recipients, category=category, severity=severity, title=title, summary=summary,
        os_title=os_title, entity_type=entity_type, entity_id=entity_id, dedupe_key=dedupe_key,
        patient_id=patient_id, project_id=project_id, mcs_message_id=mcs_message_id,
        actor_staff_id=actor_staff_id, respect_prefs=respect_prefs, created_at=created_at,
    )


def _emit_tx(db, delivery_prefs, *, recipients, category, severity, title, summary, entity_type, entity_id,
             dedupe_key, patient_id, project_id, mcs_message_id, created_at, os_title=None,
             actor_staff_id=None, respect_prefs=True):
    if not db.in_transaction:
        raise RuntimeError("notification emit outside transaction")
    if category not in CATEGORIES or severity not in SEVERITIES or entity_type not in ENTITY_TYPES:
        raise ValueError("bad_request")
    clean_title = _clip(title, _TITLE_LIMIT)
    if not clean_title:
        raise ValueError("bad_request")
    clean_summary = _clip(summary, _SUMMARY_LIMIT)
    safe_os_title = _clip(os_title or OS_TITLES[category], 80)
    clean_key = _clip(dedupe_key, 200)
    if not clean_key:
        raise ValueError("bad_request")
    unique_recipients = list(dict.fromkeys(
        sid for sid in recipients if positive(sid)))
    if not unique_recipients:
        return []
    pref_key = CATEGORY_PREF_MAP[category] if respect_prefs else None
    missing = [sid for sid in unique_recipients if sid not in delivery_prefs]
    if missing:
        settings = _prefs_map(db, missing) if pref_key else {}
        marks, params = in_values(missing)
        active = {row["staff_id"] for row in db.execute(
            f"SELECT staff_id FROM staff WHERE active=1 AND staff_id IN ({marks})", params,
        )}
        for sid in missing:
            # None means inactive. Active staff without a settings row use the defaults.
            delivery_prefs[sid] = settings.get(sid, DEFAULT_PREFS) if sid in active else None
    now = time.time() if created_at is None else float(created_at)
    inserted = []
    for sid in unique_recipients:
        pref = delivery_prefs[sid]
        if pref is None or (pref_key and not pref.get(pref_key, True)):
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
    marks, params = in_values(notification_ids)
    return {
        row[0]
        for row in db.execute(
            f"SELECT recipient_staff_id FROM staff_notifications WHERE notification_id IN ({marks})",
            params,
        )
    }


def bookmarked_ids(db, staff_id, item_type, ids):
    """Return the subset of ``ids`` bookmarked by ``staff_id`` under ``item_type``."""
    if not ids:
        return set()
    marks, params = in_values(ids)
    return {row[0] for row in db.execute(
        f"SELECT item_id FROM staff_bookmarks WHERE staff_id=? AND item_type=? AND item_id IN ({marks})",
        (staff_id, item_type, *params),
    )}


def toggle_bookmark_tx(db, item_type, item_id, *, actor, note="", allowed_projects=None):
    """Toggle a staff member's personal bookmark on a notification, message, or task."""
    if not db.in_transaction:
        raise RuntimeError("bookmark write outside transaction")
    records.require_actor(db, actor)
    if item_type not in BOOKMARK_TYPES:
        raise records.InvalidFields(["item_type"])
    if not positive(item_id):
        raise records.InvalidFields(["item_id"])
    bad = []
    clean_note = records.text_field({"note": note}, bad, "note", 200)
    if bad:
        raise records.InvalidFields(bad)
    # Verify target exists, is within allowed_projects, and belongs to / is visible to actor
    if item_type == "notification":
        scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
        exists = db.execute(
            f"SELECT 1 FROM staff_notifications "
            f"WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql}",
            (item_id, actor, *scope_args),
        ).fetchone()
    elif item_type == "message":
        source, args = message_reference_sql(db, actor, allowed_projects, (item_id,))
        exists = db.execute(f"SELECT 1 {source}", args).fetchone()
    else:
        t_scope_sql, t_scope_args = project_scope_sql(db, "project_id", allowed_projects)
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


def snooze_tx(db, notification_id, *, actor, until_ts=None, minutes=None, allowed_projects=None, now=None):
    """Snooze a notification until ``until_ts`` (or ``now + minutes*60``), clearing snooze when ``until_ts`` is 0/None and ``minutes`` is 0/None."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if not positive(notification_id):
        raise records.InvalidFields(["notification_id"])
    current_ts = time.time() if now is None else float(now)
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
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
        marks, params = in_values(staff_ids)
        staff_names = dict(db.execute(
            f"SELECT staff_id, name FROM staff WHERE staff_id IN ({marks})", params))
    patient_names = {}
    if patient_ids:
        marks, params = in_values(patient_ids)
        patient_names = dict(db.execute(
            f"SELECT patient_id, name FROM patients WHERE patient_id IN ({marks})", params))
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


# Start from this operator's saved IDs, including when the set is empty.
_BOOKMARKED_NOTIFICATIONS = (
    "notification_id IN (SELECT item_id FROM staff_bookmarks WHERE staff_id=? AND item_type='notification')"
)


def _full_message_preview(title, summary, heading, body, author_name, patient_name, channel, needs_resolution):
    full_title, full_summary = message_preview(
        heading, body, author_name=author_name, patient_name=patient_name,
        channel=channel, needs_resolution=needs_resolution)
    return title == _compact(full_title) and summary == _compact(full_summary)


# A reassignment notice to the former owner leads to the task details, never to a
# one-click completion of the new owner's work. Match task_unassign: exactly,
# keeping the separate task_unassigned: notices for open, unclaimed tasks.
_INBOX_TASK_SQL = ("n.dismissed_at IS NULL AND n.title NOT LIKE '%…' "
                   "AND COALESCE(n.dedupe_key,'') NOT GLOB 'task_unassign:*'")


def _inbox_ack_sql(db, actor):
    """Require an intact original message. The calling inbox or write already scopes the project."""
    # An ellipsis can be literal even at the limit. Only ambiguous previews need
    # the source text. SQLite length() and LIKE stop at an embedded NUL.
    try:
        db.execute("SELECT mcs_full_message_preview('', '', '', '', '', NULL, '', 0)").fetchone()
    except sqlite3.OperationalError:
        db.create_function("mcs_full_message_preview", 8, _full_message_preview, deterministic=True)
    visible, args = visible_threads_sql(db, actor, None)
    return f"""
        n.entity_type='tenant_message' AND n.dismissed_at IS NULL AND n.summary<>''
        AND n.dedupe_key IN ('tmsg:'||n.entity_id||':mention', 'tmsg:'||n.entity_id||':broadcast')
        AND EXISTS (
          SELECT 1 FROM tenant_messages m
           WHERE m.message_id=n.entity_id AND m.project_id IS n.project_id AND m.patient_id IS n.patient_id
             AND m.created_at=n.created_at AND m.updated_at=m.created_at AND m.version=1
             AND m.author_staff_id=n.actor_staff_id AND {visible} AND {UNACKED_MESSAGE_SQL}
             AND NOT EXISTS (SELECT 1 FROM tenant_messages r WHERE r.parent_id=m.message_id)
             AND CASE WHEN instr(n.title, char(0)) OR instr(n.summary, char(0)) THEN 0
                      WHEN (length(n.title)={_TITLE_LIMIT} AND n.title LIKE '%…')
                        OR (length(n.summary)={_SUMMARY_LIMIT} AND n.summary LIKE '%…')
                      THEN mcs_full_message_preview(n.title, n.summary, m.title, m.body,
                          (SELECT name FROM staff WHERE staff_id=m.author_staff_id),
                          (SELECT name FROM patients WHERE patient_id=m.patient_id), m.channel, m.needs_resolution)
                      ELSE 1 END
        )
    """, (*args, actor, actor)


def listing(
    db,
    *,
    actor,
    unread_only=False,
    snoozed_only=False,
    bookmarked_only=False,
    dismissed_only=False,
    category=None,
    severity=None,
    query="",
    sort=None,
    limit=50,
    before=None,
    allowed_projects=None,
    now=None,
    _counts_snapshot=False,
):
    """List notifications for ``actor`` with unread and snoozed counts."""
    import homecare_tasks
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    limit = max(1, min(int(limit or 50), 100))
    sort_mode = sort or "newest"
    if sort_mode not in SORT_MODES:
        raise ValueError("bad_request")
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    dismiss_clause = "dismissed_at IS NOT NULL" if dismissed_only else "dismissed_at IS NULL"
    clauses = ["recipient_staff_id=?", dismiss_clause, scope_sql]
    args = [actor, *scope_args]
    if not dismissed_only:
        if snoozed_only:
            clauses.append("snoozed_until IS NOT NULL AND snoozed_until>?")
            args.append(now)
        elif unread_only:
            clauses.append("read_at IS NULL AND (snoozed_until IS NULL OR snoozed_until<=?)")
            args.append(now)
    if bookmarked_only:
        clauses.append(_BOOKMARKED_NOTIFICATIONS)
        args.append(actor)
    if category:
        if category not in CATEGORIES:
            raise ValueError("bad_request")
        clauses.append("category=?")
        args.append(category)
    if severity:
        if severity not in SEVERITIES:
            raise ValueError("bad_request")
        clauses.append("severity=?")
        args.append(severity)
    q = str(query or "").strip()
    if q:
        like = f"%{escape_like(q)}%"
        clauses.append(
            "(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\' "
            "OR EXISTS(SELECT 1 FROM patients p WHERE p.patient_id=staff_notifications.patient_id "
            "AND p.name LIKE ? ESCAPE '\\'))"
        )
        args.extend([like, like, like])
    if before is not None:
        cursor = str(before)
        if sort_mode == "severity":
            match = _SEVERITY_CURSOR.match(cursor)
            if not match:
                raise ValueError("bad_request")
            rank, cursor_id = int(match.group(1)), int(match.group(2))
            if cursor_id >= 2**63:
                raise ValueError("bad_request")
            clauses.append(
                f"({SEVERITY_ORDER_SQL} > ? OR ({SEVERITY_ORDER_SQL} = ? AND notification_id < ?))"
            )
            args.extend([rank, rank, cursor_id])
        else:
            if not cursor.isdigit() or not 0 < int(cursor) < 2**63:
                raise ValueError("bad_request")
            if sort_mode == "oldest":
                clauses.append("notification_id>?")
            else:
                clauses.append("notification_id<?")
            args.append(int(cursor))
    where = " AND ".join(clauses)
    if sort_mode == "oldest":
        inner_order = "notification_id ASC"
        outer_order = "n.notification_id ASC"
    elif sort_mode == "severity":
        inner_order = f"{SEVERITY_ORDER_SQL}, notification_id DESC"
        outer_order = (
            "CASE n.severity WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 "
            "WHEN 'normal' THEN 2 ELSE 3 END, n.notification_id DESC"
        )
    else:
        inner_order = "notification_id DESC"
        outer_order = "n.notification_id DESC"
    # Join only the selected page. Both records must have the exact same (already
    # scoped) patient and project as the notification, including null identities.
    can_ack, ack_args = _inbox_ack_sql(db, actor)
    rows = db.execute(
        f"""
        WITH inbox AS MATERIALIZED (
          SELECT notification_id FROM staff_notifications WHERE {where} ORDER BY {inner_order} LIMIT ?
        )
        SELECT n.*,
               ({can_ack}) AS can_ack,
               CASE WHEN {_INBOX_TASK_SQL} AND t.updated_at<=n.created_at
                    AND t.status IN ('open','in_progress') THEN t.status END AS task_status,
               t.version AS task_version, t.assignee_staff_id AS task_assignee, t.visit_id AS task_visit_id,
               t.checklist_json AS task_steps
          FROM inbox JOIN staff_notifications n USING(notification_id)
          LEFT JOIN tenant_tasks t ON n.entity_type='tenant_task' AND t.task_id=n.entity_id
           AND t.project_id IS n.project_id AND t.patient_id IS n.patient_id
         ORDER BY {outer_order}
        """, (*args, limit + 1, *ack_args),
    ).fetchall()
    has_more = len(rows) > limit
    items = _hydrate_notifications(db, rows[:limit], actor=actor, now=now)
    attach_task_visits(db, items)
    for item in items:
        item["can_ack"] = bool(item["can_ack"])
        item["quick_task"] = {
            "task_id": item["entity_id"], "version": item.pop("task_version"),
            "status": item.pop("task_status"), "assignee_staff_id": item.pop("task_assignee"),
            "checklist_total": homecare_tasks.checklist_total(item.pop("task_steps")),
        }
        if item["quick_task"]["status"] is None:
            item["quick_task"] = None
    counts = unread_counts(db, actor=actor, allowed_projects=allowed_projects, now=now,
                           _counts_snapshot=_counts_snapshot)
    next_before = None
    if has_more and items:
        last = items[-1]
        if sort_mode == "severity":
            next_before = f"s{SEVERITY_RANKS.get(last['severity'], 3)}x{last['notification_id']}"
        else:
            next_before = last["notification_id"]
    return {
        "items": items,
        "next_before": next_before,
        "unread_total": counts["total"],
        "unread_urgent": counts["urgent"],
        "snoozed_total": counts["snoozed"],
        "bookmarked_total": counts["bookmarked"],
        "unread_by_category": counts["by_category"],
        "latest_id": counts["latest_id"],
    }


def unread_counts(db, *, actor, allowed_projects=None, now=None, _counts_snapshot=False):
    """Compact unread counts (excluding active snoozes), snoozed count, bookmark count, and latest ID."""
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    # Only the API owns a stable read snapshot here. Direct callers keep MAX last:
    # a first arrival between autocommit reads must not leave an older delivery cursor.
    snapshot = _counts_snapshot and db.in_transaction

    def latest_id():
        aggregate = "MAX(notification_id)" if snapshot else "COALESCE(MAX(notification_id), 0)"
        return db.execute(
            f"SELECT {aggregate} FROM staff_notifications "
            f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql}",
            (actor, *scope_args),
        ).fetchone()[0]

    latest = latest_id() if snapshot else None
    if snapshot and latest is None:
        return {"total": 0, "urgent": 0, "snoozed": 0, "bookmarked": 0, "by_category": {}, "latest_id": 0}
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
    bookmarked = db.execute(
        f"SELECT COUNT(*) FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql} "
        f"AND {_BOOKMARKED_NOTIFICATIONS}",
        (actor, *scope_args, actor),
    ).fetchone()[0]
    if latest is None:
        latest = latest_id()
    return {
        "total": total,
        "urgent": urgent,
        "snoozed": int(snoozed or 0),
        "bookmarked": int(bookmarked or 0),
        "by_category": by_cat,
        "latest_id": int(latest or 0),
    }


def release_due_snoozes(db, *, actor, allowed_projects=None, now=None):
    """Return due snoozed notifications for ``actor``, re-emitting unacknowledged ones after a cooldown window."""
    now = time.time() if now is None else float(now)
    reemit_before = now - SNOOZE_REEMIT_WINDOW_S
    min_due_ts = now - SNOOZE_MAX_REEMIT_SPAN_S
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    due_cond = "(snooze_alerted_at IS NULL OR (snooze_alerted_at<=? AND snoozed_until>=?))"
    probe = db.execute(
        f"SELECT 1 FROM staff_notifications "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
        f"AND snoozed_until IS NOT NULL AND snoozed_until<=? AND {due_cond} "
        f"AND {scope_sql} LIMIT 1",
        (actor, now, reemit_before, min_due_ts, *scope_args),
    ).fetchone()
    if probe is None:
        return []
    claimed = []
    with transaction(db):
        # The probe can avoid a write lock, but must not grant access to a later claim.
        scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
        # Never-delivered generations come first: a full page of re-emitting rows must not starve them.
        rows = db.execute(
            f"SELECT * FROM staff_notifications "
            f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NULL "
            f"AND snoozed_until IS NOT NULL AND snoozed_until<=? AND {due_cond} "
            f"AND {scope_sql} ORDER BY (snooze_alerted_at IS NOT NULL) ASC, snoozed_until ASC, "
            f"notification_id ASC LIMIT 10",
            (actor, now, reemit_before, min_due_ts, *scope_args),
        ).fetchall()
        for r in rows:
            cur = db.execute(
                "UPDATE staff_notifications SET snooze_alerted_at=? "
                "WHERE notification_id=? AND snoozed_until=? "
                "AND (snooze_alerted_at IS NULL OR snooze_alerted_at<=?) "
                "AND read_at IS NULL AND dismissed_at IS NULL",
                (now, r["notification_id"], r["snoozed_until"], reemit_before),
            )
            if cur.rowcount:
                claimed.append(r)
        return _hydrate_notifications(db, claimed, actor=actor, now=now)


def _snooze_generations(generations, ids):
    """Validate the optional ``{decimal notification id: snoozed_until}`` echo of the delivered generation."""
    if generations is None:
        return {}
    if not isinstance(generations, dict):
        raise records.InvalidFields(["snooze_generations"])
    wanted = {str(nid) for nid in ids}
    clean = {}
    for key, value in generations.items():
        if not isinstance(key, str) or not key.isdigit() or key not in wanted:
            raise records.InvalidFields(["snooze_generations"])
        if type(value) not in (int, float) or value <= 0:
            raise records.InvalidFields(["snooze_generations"])
        clean[int(key)] = float(value)
    return clean


def ack_snoozes_tx(db, notification_ids, *, actor, allowed_projects=None, now=None, generations=None):
    """Confirm client delivery of due snoozed notifications so they are not re-emitted.

    An ack consumes only a generation that was actually delivered: ``snooze_alerted_at`` is set when the
    reminder is released and cleared by every re-snooze, so an ack that outlives a re-snooze is a no-op
    instead of silently consuming a generation no client was shown. When the client echoes the
    ``snoozed_until`` it displayed (``generations``), the ack binds exactly that generation."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(notification_ids, list) or not notification_ids or len(notification_ids) > 50:
        raise records.InvalidFields(["notification_ids"])
    ids = []
    for nid in notification_ids:
        if type(nid) is not int or nid <= 0:
            raise records.InvalidFields(["notification_ids"])
        ids.append(nid)
    generation_map = _snooze_generations(generations, ids)
    now = time.time() if now is None else float(now)
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    acknowledged = 0
    for nid in ids:
        generation_cond = ""
        args = [nid, actor, now, *scope_args]
        if nid in generation_map:
            generation_cond = "AND snoozed_until=?"
            args.append(generation_map[nid])
        cursor = db.execute(
            f"UPDATE staff_notifications SET snoozed_until=NULL "
            f"WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NULL "
            f"AND snoozed_until IS NOT NULL AND snoozed_until<=? AND {scope_sql} "
            f"AND snooze_alerted_at IS NOT NULL {generation_cond}",
            tuple(args),
        )
        acknowledged += cursor.rowcount
    return {"acknowledged": acknowledged}


def poll(db, *, actor, after_id=0, initial=False, allowed_projects=None, due_snoozes=None, now=None,
         _counts_snapshot=False):
    """Lightweight poll payload: counts, new notifications, due snoozed reminders, on-duty and quiet flags."""
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    after = max(0, int(after_id or 0))
    pref = prefs(db, actor, now=now)
    counts = unread_counts(db, actor=actor, allowed_projects=allowed_projects, now=now,
                           _counts_snapshot=_counts_snapshot)
    # Withdrawing an older read preview changes neither unread counts nor the
    # latest ID. Use the inbox index without returning the hidden row or its time.
    scope, args = project_scope_sql(db, "project_id", allowed_projects)
    dismissed = db.execute(
        f"SELECT MAX(dismissed_at) FROM staff_notifications WHERE recipient_staff_id=? "
        f"AND dismissed_at IS NOT NULL AND {scope}", (actor, *args)).fetchone()[0]
    new_rows = []
    cursor_id = counts["latest_id"]
    has_more_new = False
    fetch_new = not initial and counts["latest_id"] > after
    if fetch_new or due_snoozes:
        scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    if fetch_new:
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
        # Release takes a write transaction before this read snapshot. A message
        # may have been withdrawn or a reminder rescheduled in between.
        marks, ids = in_values([item["notification_id"] for item in due_snoozes])
        current = dict(db.execute(
            f"SELECT notification_id, snoozed_until FROM staff_notifications "
            f"WHERE recipient_staff_id=? AND notification_id IN ({marks}) AND {scope_sql} "
            f"AND read_at IS NULL AND dismissed_at IS NULL AND snoozed_until<=? AND snooze_alerted_at IS NOT NULL",
            (actor, *ids, *scope_args, now)))
        existing_ids = {item["notification_id"] for item in new_rows}
        for item in due_snoozes:
            nid = item["notification_id"]
            if nid not in existing_ids and nid in current and current[nid] == item["snoozed_until"]:
                new_rows.append(item)
    return {
        "latest_id": cursor_id,
        "dismissal_revision": payload_hash(dismissed)[:16] if dismissed is not None else "",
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


def mark_entity_read_tx(db, *, actor, entity_type, entity_id, record, now, notification_id=None):
    """For an inbox action, consume only its current notification. Keep detail-view behavior."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    where = "recipient_staff_id=? AND entity_type=? AND entity_id=?"
    args = [now, actor, entity_type, entity_id]
    if notification_id is not None:
        if not positive(notification_id):
            raise records.InvalidFields(["notification_id"])
        where += (" AND notification_id=? AND dismissed_at IS NULL AND project_id IS ?"
                  " AND patient_id IS ? AND created_at>=?")
        args.extend((notification_id, record["project_id"], record["patient_id"], record["updated_at"]))
        if entity_type == "tenant_message":
            can_ack, ack_args = _inbox_ack_sql(db, actor)
            where += f" AND ({can_ack})"
            args.extend(ack_args)
        else:
            where += f" AND {_INBOX_TASK_SQL}"
    cursor = db.execute(
        f"UPDATE staff_notifications AS n SET read_at=COALESCE(read_at, ?), snoozed_until=NULL WHERE {where}",
        args,
    )
    if notification_id is not None and not cursor.rowcount:
        raise Conflict("version_conflict")


def mark_read_tx(db, notification_ids, *, actor, allowed_projects=None):
    """Mark one or more notifications owned by ``actor`` inside ``allowed_projects`` as read and clear any snooze."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if (not isinstance(notification_ids, list) or not 1 <= len(notification_ids) <= 200
            or not all(positive(nid) for nid in notification_ids)):
        raise records.InvalidFields(["notification_ids"])
    now = time.time()
    marks, params = in_values(notification_ids)
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    cursor = db.execute(
        f"UPDATE staff_notifications SET read_at=COALESCE(read_at, ?), snoozed_until=NULL "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND notification_id IN ({marks}) AND {scope_sql}",
        (now, actor, *params, *scope_args),
    )
    return {"updated": cursor.rowcount, "read_at": now}


def mark_read(db, notification_ids, *, actor, allowed_projects=None):
    """Mark specified notifications as read."""
    with transaction(db):
        return mark_read_tx(db, notification_ids, actor=actor, allowed_projects=allowed_projects)


def mark_unread_tx(db, notification_ids, *, actor, allowed_projects=None):
    """Mark one or more read notifications owned by ``actor`` inside ``allowed_projects`` as unread."""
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
    marks = ",".join("?" for _ in ids)
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    cursor = db.execute(
        f"UPDATE staff_notifications SET read_at=NULL "
        f"WHERE recipient_staff_id=? AND dismissed_at IS NULL AND read_at IS NOT NULL "
        f"AND notification_id IN ({marks}) AND {scope_sql}",
        (actor, *ids, *scope_args),
    )
    return {"updated": cursor.rowcount}


def mark_all_read_tx(db, *, actor, category=None, up_to_id=None, allowed_projects=None, now=None):
    """Mark all currently active unread notifications inside ``allowed_projects`` (preserving future snoozes) as read."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    now = time.time() if now is None else float(now)
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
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
        if not positive(up_to_id):
            raise records.InvalidFields(["up_to_id"])
        clauses.append("notification_id<=?")
        args.append(up_to_id)
    cursor = db.execute(
        f"UPDATE staff_notifications SET read_at=?, snoozed_until=NULL WHERE {' AND '.join(clauses)}",
        (now, *args),
    )
    return {"updated": cursor.rowcount, "read_at": now}


def dismiss_tx(db, notification_id, *, actor, allowed_projects=None):
    """Hide one notification from ``actor``'s inbox without deleting the record.

    Hiding an urgent MCS notification never marks it as read/confirmed so escalation logic stays honest."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if not positive(notification_id):
        raise records.InvalidFields(["notification_id"])
    now = time.time()
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    cursor = db.execute(
        f"UPDATE staff_notifications "
        f"SET dismissed_at=?, "
        f"    read_at=CASE WHEN category='mcs_urgent' THEN read_at ELSE COALESCE(read_at, ?) END, "
        f"    snoozed_until=NULL "
        f"WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NULL AND {scope_sql}",
        (now, now, notification_id, actor, *scope_args),
    )
    if not cursor.rowcount:
        raise ValueError("not_found")
    return {"notification_id": notification_id, "dismissed_at": now}


def undismiss_tx(db, notification_id, *, actor, allowed_projects=None):
    """Restore a previously hidden notification back to ``actor``'s inbox.

    A notification of an archived message stays hidden: the archive hid it because the message left the
    board, and a manual restore must not resurrect it."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    records.require_actor(db, actor)
    if type(notification_id) is not int or notification_id <= 0:
        raise records.InvalidFields(["notification_id"])
    scope_sql, scope_args = notification_scope_sql(db, actor, allowed_projects)
    cursor = db.execute(
        f"UPDATE staff_notifications SET dismissed_at=NULL "
        f"WHERE notification_id=? AND recipient_staff_id=? AND dismissed_at IS NOT NULL AND {scope_sql}",
        (notification_id, actor, *scope_args),
    )
    if not cursor.rowcount:
        raise ValueError("not_found")
    return {"notification_id": notification_id, "dismissed_at": None}


def undismiss(db, notification_id, *, actor, allowed_projects=None):
    """Restore a hidden notification back to ``actor``'s inbox."""
    with transaction(db):
        return undismiss_tx(db, notification_id, actor=actor, allowed_projects=allowed_projects)


def mcs_post_of(db, notification_id, *, actor, allowed_projects):
    """``(project_id, message_id)`` of one of ``actor``'s own MCS-post notifications inside the scope.

    The target of a reasoned dismissal or error report always comes from the stored notification,
    never from the page; another staff member's or an out-of-scope notification is ``not_found``."""
    if type(notification_id) is not int or notification_id <= 0:
        raise ValueError("bad_notification_id")
    scope_sql, scope_args = project_scope_sql(db, "project_id", allowed_projects)
    row = db.execute(
        "SELECT project_id, mcs_message_id FROM staff_notifications "
        f"WHERE notification_id=? AND recipient_staff_id=? AND entity_type='mcs_message' "
        f"AND project_id IS NOT NULL AND mcs_message_id IS NOT NULL AND {scope_sql}",
        (notification_id, actor, *scope_args),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    return int(row[0]), int(row[1])


def dismiss(db, notification_id, *, actor, allowed_projects=None):
    """Hide one notification from ``actor``'s inbox."""
    with transaction(db):
        return dismiss_tx(db, notification_id, actor=actor, allowed_projects=allowed_projects)


def sync_overdue_tasks(db, *, today=None, now_hhmm=None):
    """Emit at-most-once-per-day overdue notifications for open/in-progress tasks past their due date/time."""
    import homecare_tasks
    # One clock observation for the pair: separate reads can straddle midnight and combine
    # yesterday's date with 00:00, silently missing every due-time comparison of the new day.
    today, now_hhmm = homecare_tasks.site_reference(today, now_hhmm)
    # Polls normally find nothing new. Check both current recipients (including a
    # replacement assignee) before taking a writer lock, then recheck under it.
    pending = """
        WITH overdue AS (
            SELECT task_id, title, due_date, due_time, priority, assignee_staff_id, created_by,
                   patient_id, project_id, mcs_message_id, 'task_overdue:' || task_id || ':' || ? AS alert_key
            FROM tenant_tasks
            WHERE status IN ('open', 'in_progress') AND due_date IS NOT NULL
              AND (due_date<? OR (due_date=? AND COALESCE(due_time,'')!='' AND due_time<?))
        )
        SELECT t.*, p.name AS patient_name
        FROM overdue t LEFT JOIN patients p ON p.patient_id=t.patient_id
        WHERE EXISTS (
            SELECT 1 FROM staff s LEFT JOIN staff_notification_prefs pref ON pref.staff_id=s.staff_id
            WHERE s.staff_id IN (t.created_by, t.assignee_staff_id)
              AND s.active=1 AND COALESCE(pref.task_overdue, ?)
              AND NOT EXISTS (
                  SELECT 1 FROM staff_notifications n
                  WHERE n.recipient_staff_id=s.staff_id AND n.dedupe_key=t.alert_key
              )
        )
    """
    args = (today, today, today, now_hhmm, DEFAULT_PREFS["task_overdue"])
    total = 0
    if db.execute(pending + " LIMIT 1", args).fetchone() is not None:
        with transaction(db):
            rows = db.execute(pending, args).fetchall()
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
                    dedupe_key=row["alert_key"],
                )
                total += len(created)
    total += homecare_tasks.sync_overdue_unassigned(db, today=today, now_hhmm=now_hhmm)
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


def _repeat_urgent_key(project_id, message_id, round_no):
    return f"mcs_urgent_repeat:{project_id}:{message_id}:{round_no}"


def _repeat_request_key(project_id, message_id, round_no):
    return f"mcs_request_repeat:{project_id}:{message_id}:{round_no}"


URGENT_REPEAT_LOOKBACK_S = 2 * 86400
URGENT_REPEAT_NOTE = "この緊急投稿を開いた記録がまだありません。"
REQUEST_REPEAT_NOTE = "自事業所宛ての依頼を確認した記録がまだありません。"


def _urgent_sent_first_map(db):
    """Map ``(project_id, message_id)`` to the earliest recorded ``mcs_urgent_sent:*`` timestamp."""
    first_map = {}
    for row in db.execute(
            "SELECT key, updated_at FROM notification_sync_state "
            "WHERE key LIKE 'mcs\\_urgent\\_sent:%' ESCAPE '\\'"):
        parts = row["key"].split(":")
        if len(parts) < 4 or not parts[1].isdigit() or not parts[2].isdigit():
            continue
        post = (int(parts[1]), int(parts[2]))
        ts = float(row["updated_at"])
        prev = first_map.get(post)
        if prev is None or ts < prev:
            first_map[post] = ts
    return first_map


def urgent_repeat_state(db, *, now):
    """Posts with a recipient who has read no urgent MCS notification of the post yet still has one listed
    (neither hidden nor snoozed), and every past repeat round.

    A recipient counts as confirmed once any urgent notification of the post was read by them. Hiding is not
    a confirmation: a repeat hides the older unread alerts itself, so a hidden alert is only skipped.
    ``first_at`` is when the first alert of the post was delivered here (not when it was posted in MCS),
    so catch-up urgent posts older than 48h still re-alert on delivery time."""
    since = now - URGENT_REPEAT_LOOKBACK_S
    sent_first = _urgent_sent_first_map(db)
    recent_sent_posts = {post for post, ts in sent_first.items() if ts >= since}
    recent_mids = sorted({mid for _pid, mid in recent_sent_posts})
    posts, confirmed, rounds = {}, set(), {}
    select = (
        "SELECT notification_id, recipient_staff_id, project_id, mcs_message_id, patient_id, title, summary, dedupe_key, "
        "created_at, read_at, dismissed_at, snoozed_until FROM staff_notifications "
        "WHERE category='mcs_urgent' AND entity_type='mcs_message' AND project_id IS NOT NULL "
        "AND mcs_message_id IS NOT NULL AND "
    )
    query = select + "created_at>=?"
    qargs = (since,)
    if recent_mids:
        # Write the two range shapes as a UNION, not an OR: SQLite can then use the
        # category/time index for recent rows and the category/message index for the
        # older original rows instead of scanning every urgent notification ever kept.
        marks = ",".join("?" for _ in recent_mids)
        query += f" UNION {select}mcs_message_id IN ({marks})"
        qargs += tuple(recent_mids)
    query += " ORDER BY notification_id"
    for row in db.execute(query, qargs):
        post = (row["project_id"], row["mcs_message_id"])
        if row["created_at"] < since and post not in recent_sent_posts:
            continue
        sid = row["recipient_staff_id"]
        key = row["dedupe_key"]
        if key.startswith("mcs_urgent_repeat:"):
            try:
                round_no = int(key.rsplit(":", 1)[1])
            except ValueError:
                continue
            at = rounds.get((post, round_no))
            rounds[(post, round_no)] = row["created_at"] if at is None else min(at, row["created_at"])
        if row["read_at"] is not None:
            confirmed.add((post, sid))
            continue
        if row["dismissed_at"] is not None or (row["snoozed_until"] or 0) > now:
            continue
        entry = posts.setdefault(post, {"project_id": post[0], "message_id": post[1], "recipients": set(),
                                        "patient_id": row["patient_id"], "title": row["title"],
                                        "summary": row["summary"], "first_at": row["created_at"]})
        entry["recipients"].add(sid)
        if row["created_at"] < entry["first_at"]:
            entry["first_at"] = row["created_at"]
        if not key.startswith("mcs_urgent_repeat:"):
            entry["title"], entry["summary"] = row["title"], row["summary"]
    for post, entry in list(posts.items()):
        if confirmed:
            entry["recipients"] -= {sid for sid in entry["recipients"] if (post, sid) in confirmed}
        if not entry["recipients"]:
            del posts[post]
            continue
        sent = sent_first.get(post)
        if sent is not None:
            entry["first_at"] = float(sent)
    history = [{"post": post, "round": round_no, "at": at} for (post, round_no), at in rounds.items()]
    return {"posts": posts, "rounds": history}


def request_repeat_state(db, *, now, lookback_s=URGENT_REPEAT_LOOKBACK_S):
    """Keep the original request clock separate from visibility and the repeat history.

    A repeat hides the original without confirming it. Once that original falls out
    of the window, the recipient's newer repeats still count against the limits but
    cannot restart the request clock.
    """
    since = now - lookback_s
    posts, confirmed, rounds, originals = {}, set(), {}, {}
    for row in db.execute(
            "SELECT recipient_staff_id, project_id, mcs_message_id, patient_id, title, summary, dedupe_key, "
            "created_at, read_at, dismissed_at, snoozed_until FROM staff_notifications "
            "WHERE category='mcs_post' AND entity_type='mcs_message' AND project_id IS NOT NULL "
            "AND mcs_message_id IS NOT NULL AND created_at>=? ORDER BY notification_id", (since,)):
        post = (row["project_id"], row["mcs_message_id"])
        sid = row["recipient_staff_id"]
        key = row["dedupe_key"]
        if key.startswith("mcs_request_repeat:"):
            try:
                round_no = int(key.rsplit(":", 1)[1])
            except ValueError:
                continue
            at = rounds.get((post, round_no))
            rounds[(post, round_no)] = row["created_at"] if at is None else min(at, row["created_at"])
        else:
            by_staff = originals.setdefault(post, {})
            by_staff[sid] = min(by_staff.get(sid, row["created_at"]), row["created_at"])
        if row["read_at"] is not None:
            confirmed.add((post, sid))
            continue
        if row["dismissed_at"] is not None or (row["snoozed_until"] or 0) > now:
            continue
        entry = posts.setdefault(post, {"project_id": post[0], "message_id": post[1], "recipients": set(),
                                        "patient_id": row["patient_id"], "title": row["title"],
                                        "summary": row["summary"]})
        entry["recipients"].add(sid)
        if not key.startswith("mcs_request_repeat:"):
            entry["title"], entry["summary"] = row["title"], row["summary"]
    for post, entry in list(posts.items()):
        by_staff = originals.get(post, {})
        entry["recipients"].intersection_update(by_staff)
        if confirmed:
            entry["recipients"] -= {sid for sid in entry["recipients"] if (post, sid) in confirmed}
        if not entry["recipients"]:
            del posts[post]
        else:
            entry["first_at"] = min(by_staff.values())
    history = [{"post": post, "round": round_no, "at": at} for (post, round_no), at in rounds.items()]
    return {"posts": posts, "rounds": history}


def _repeat_eligible_recipients(db, post, category, recipients, now):
    """Re-verify, inside the delivery transaction, who the scan selected may still be re-alerted.

    The scan's recipient list is computed before the per-post transaction opens; a recipient who opened,
    hid or snoozed the alert in between must not be re-alerted. The same row rule as the scan applies:
    confirmed once any alert of the post was read, listed while one is neither hidden nor actively snoozed."""
    rows = db.execute(
        "SELECT recipient_staff_id, "
        "MAX(read_at IS NOT NULL) AS confirmed, "
        "MAX(read_at IS NULL AND dismissed_at IS NULL AND COALESCE(snoozed_until, 0)<=?) AS listed "
        "FROM staff_notifications "
        "WHERE category=? AND entity_type='mcs_message' AND project_id=? AND mcs_message_id=? "
        "GROUP BY recipient_staff_id",
        (now, category, post["project_id"], post["message_id"]),
    ).fetchall()
    state = {row["recipient_staff_id"]: row for row in rows}
    return [sid for sid in recipients
            if state.get(sid) is not None and not state[sid]["confirmed"] and state[sid]["listed"]]


def emit_request_repeat_tx(db, post, round_no, *, now):
    """Re-alert unconfirmed recipients of an own-office MCS request; older unread alerts are superseded."""
    if not db.in_transaction:
        raise RuntimeError("notification emit outside transaction")
    recipients = _repeat_eligible_recipients(db, post, "mcs_post", sorted(post["recipients"]), now)
    if not recipients:
        return []
    heading = re.sub(r"^【[^】]*】", "", post["title"] or "") or f"MCS ID {post['project_id']}"
    created = emit_tx(
        db,
        recipients=recipients,
        category="mcs_post",
        severity="important",
        title=f"【MCS依頼・再通知】{heading}",
        summary=REQUEST_REPEAT_NOTE + (post["summary"] or "").removeprefix(REQUEST_REPEAT_NOTE),
        entity_type="mcs_message",
        entity_id=post["message_id"],
        patient_id=post["patient_id"],
        project_id=post["project_id"],
        mcs_message_id=post["message_id"],
        dedupe_key=_repeat_request_key(post["project_id"], post["message_id"], round_no),
        created_at=now,
    )
    reached = sorted(delivered_recipients(db, created))
    if reached:
        db.execute(
            "UPDATE staff_notifications SET dismissed_at=? WHERE category='mcs_post' AND project_id=? "
            "AND mcs_message_id=? AND read_at IS NULL AND dismissed_at IS NULL "
            f"AND notification_id NOT IN ({','.join('?' for _ in created)}) "
            f"AND recipient_staff_id IN ({','.join('?' for _ in reached)})",
            (now, post["project_id"], post["message_id"], *created, *reached))
    return created


_ARCHIVE_ALERT_PREFIX = "sysalert:frontier_auto_archived:"


def _system_alert_recipients(db, admins, dedupe):
    """Exclude readers whose copy of this persistent event has already expired."""
    if not dedupe.startswith(_ARCHIVE_ALERT_PREFIX):
        return admins
    pending = {f"{dedupe}:{sid}": sid for sid in admins}
    marks, params = in_values(pending)
    for row in db.execute(f"SELECT key FROM notification_sync_state WHERE key IN ({marks})", params):
        pending.pop(row[0])
    return list(pending.values())


def sync_system_alerts(db, alerts, *, now=None):
    """Deliver deduplicated operational ``system_alert`` notifications to active administrators."""
    if not alerts:
        return 0
    now = time.time() if now is None else float(now)
    day = datetime.fromtimestamp(now, SITE_TIME).date().isoformat()
    emitted = 0
    with transaction(db):
        # The recipient list is read under the same write lock as the delivery: an administrator
        # deactivated or demoted in between is never alerted.
        admins = admin_staff_ids(db)
        if not admins:
            return 0
        for alert in alerts:
            code = str(alert.get("code") or "").strip()
            title = str(alert.get("title") or "").strip()
            if not code or not title:
                continue
            severity = alert.get("severity") if alert.get("severity") in SEVERITIES else "important"
            dedupe = str(alert.get("dedupe_key") or f"sysalert:{code}:{day}")
            created = emit_tx(
                db,
                recipients=_system_alert_recipients(db, admins, dedupe),
                category="system_alert",
                severity=severity,
                title=title,
                summary=str(alert.get("summary") or ""),
                entity_type="system",
                entity_id=0,
                dedupe_key=dedupe,
                respect_prefs=False,
                created_at=now,
            )
            emitted += len(created)
    return emitted


def sync_system_notices(db, notices, *, managers=(), now=None):
    """Deliver each announcement once per reader: to every active member, or to administrators and ``managers``."""
    if not notices:
        return 0
    now = time.time() if now is None else float(now)
    emitted = 0
    with transaction(db):
        everyone = [row["staff_id"] for row in db.execute("SELECT staff_id FROM staff WHERE active=1 ORDER BY staff_id")]
        restricted = [*admin_staff_ids(db), *managers]
        for notice in notices:
            emitted += len(emit_tx(
                db, recipients=everyone if notice["everyone"] else restricted, category="system_notice",
                severity=notice["severity"], title=notice["title"], summary=notice["summary"],
                entity_type="system", entity_id=0, dedupe_key=notice["key"], respect_prefs=False, created_at=now))
    return emitted


def prune_notifications_tx(db, now=None):
    """Prune read/dismissed notifications older than 90 days (keeping bookmarked ones) and urgent-sent keys older than 7 days."""
    if not db.in_transaction:
        raise RuntimeError("notification write outside transaction")
    now = time.time() if now is None else float(now)
    notif_cutoff = now - RETENTION_SECONDS
    sent_cutoff = now - URGENT_SENT_RETENTION_SECONDS
    expired = (
        "((read_at IS NOT NULL AND read_at < ?) OR (dismissed_at IS NOT NULL AND dismissed_at < ?)) "
        "AND notification_id NOT IN (SELECT item_id FROM staff_bookmarks WHERE item_type='notification')"
    )
    cutoffs = (notif_cutoff, notif_cutoff)
    # The ledger keeps archive events beyond inbox retention. Preserve only the
    # per-recipient key, including for rows delivered before this change.
    db.execute(
        "INSERT OR IGNORE INTO notification_sync_state(key, value, updated_at) "
        "SELECT dedupe_key || ':' || recipient_staff_id, '1', ? FROM staff_notifications "
        f"WHERE category='system_alert' AND dedupe_key GLOB ? AND {expired}",
        (now, _ARCHIVE_ALERT_PREFIX + "*", *cutoffs),
    )
    cur_notif = db.execute(f"DELETE FROM staff_notifications WHERE {expired}", cutoffs)
    cur_sent = db.execute(
        "DELETE FROM notification_sync_state "
        "WHERE key LIKE 'mcs\\_urgent\\_sent:%' ESCAPE '\\' AND updated_at < ?",
        (sent_cutoff,),
    )
    _set_sync_state_tx(db, "last_pruned_at", now, now)
    return {
        "deleted_notifications": cur_notif.rowcount,
        "deleted_urgent_sent": cur_sent.rowcount,
    }


def prune_notifications(db, now=None):
    """Prune expired notifications and urgent-sent sync markers inside a transaction."""
    with transaction(db):
        return prune_notifications_tx(db, now=now)


def emit_urgent_repeat_tx(db, post, round_no, *, now):
    """Re-alert the still-unconfirmed recipients of one urgent post; their older unread alert of it is superseded."""
    if not db.in_transaction:
        raise RuntimeError("notification emit outside transaction")
    recipients = _repeat_eligible_recipients(db, post, "mcs_urgent", sorted(post["recipients"]), now)
    if not recipients:
        return []
    heading = re.sub(r"^【[^】]*】", "", post["title"] or "") or f"MCS ID {post['project_id']}"
    created = emit_tx(
        db,
        recipients=recipients,
        category="mcs_urgent",
        severity="urgent",
        title=f"【緊急MCS・再通知】{heading}",
        summary=URGENT_REPEAT_NOTE + (post["summary"] or "").removeprefix(URGENT_REPEAT_NOTE),
        entity_type="mcs_message",
        entity_id=post["message_id"],
        patient_id=post["patient_id"],
        project_id=post["project_id"],
        mcs_message_id=post["message_id"],
        dedupe_key=_repeat_urgent_key(post["project_id"], post["message_id"], round_no),
        created_at=now,
    )
    reached = sorted(delivered_recipients(db, created))
    if reached:
        # The inbox keeps one row per post: the older unread alerts stay stored but leave the list, still unread.
        db.execute(
            "UPDATE staff_notifications SET dismissed_at=? WHERE category='mcs_urgent' AND project_id=? "
            "AND mcs_message_id=? AND read_at IS NULL AND dismissed_at IS NULL "
            f"AND notification_id NOT IN ({','.join('?' for _ in created)}) "
            f"AND recipient_staff_id IN ({','.join('?' for _ in reached)})",
            (now, post["project_id"], post["message_id"], *created, *reached))
    return created


def _early_alerts(db, staff_ids, fresh):
    """A follow-up can reach staff before the post's page, even in an earlier snapshot."""
    keys = [_late_urgent_key(int(ev["project_id"]), int(ev["message_id"])) for ev in fresh]
    if not keys or not staff_ids:
        return set()
    # Look up the existing recipient/key index once per page. Read/dismissed alerts still count.
    staff_marks, staff_args = in_values(staff_ids)
    key_marks, key_args = in_values(keys)
    return {(sid, key) for sid, key in db.execute(
        "SELECT recipient_staff_id, dedupe_key FROM staff_notifications "
        f"WHERE recipient_staff_id IN ({staff_marks}) AND dedupe_key IN ({key_marks})",
        (*staff_args, *key_args),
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
    - Uses each individual source in ``homecare_links.current_rows`` (``kind='patient_room'``) to attach ``patient_id``;
      facility group rooms never attribute posts to one resident even when only one resident is linked.
    - Advances per-scope urgent follow-up paging cursors so >100 older open urgent items never block new promotions.
    - Events marked ``quiet`` (non-urgent initial-import history) advance the cursors without alerting anyone.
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

    # Quiet history still advances the page. A separate late urgent may need recipients.
    needs_recipients = bool(late_urgents) or any(not ev.get("quiet") for ev in fresh)
    if needs_recipients:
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
            row["project_id"]: row["patient_id"] for row in link_rows if row["kind"] == "patient_room"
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
        # Save each new room once, after applying this page's progress below.
        if project_baselines:
            for pid, (fs, mid) in project_baselines.items():
                if int(pid) not in updated_proj_cursors:
                    updated_proj_cursors[int(pid)] = (float(fs or 0.0), int(mid or 0))

        # Selection predates the write lock. Check delivery separately, once per staff member
        # in this sync only: neither staff nor preferences change in this block.
        delivery_prefs = {}
        early_alerts = _early_alerts(db, staff_ids, fresh) if needs_recipients else set()
        for ev in fresh:
            msg_id = int(ev["message_id"])
            project_id = int(ev["project_id"])
            if "first_seen" in ev and ev["first_seen"] is not None:
                cand = (float(ev["first_seen"]), msg_id)
                prev = updated_proj_cursors.get(project_id)
                if prev is None or cand > prev:
                    updated_proj_cursors[project_id] = cand
            if ev.get("quiet"):
                # Initial-import history: the cursor passes it, nobody is alerted about pre-install posts.
                continue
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
            created = _emit_tx(
                db, delivery_prefs,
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
            created = _emit_tx(
                db, delivery_prefs,
                recipients=recipients,
                category="mcs_urgent",
                severity="urgent",
                title=f"【緊急MCS・あとから緊急と判明】{patient_label}（{sender_label}）",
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
            for sid in recipients:
                db.execute(
                    "INSERT OR IGNORE INTO notification_sync_state(key, value, updated_at) VALUES(?,?,?)",
                    (f"mcs_urgent_sent:{project_id}:{msg_id}:{sid}", "1", now),
                )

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


def attach_task_visits(db, items):
    """Add current visit context only to the scoped task page, never across a patient boundary."""
    keys = [(item.pop("task_visit_id", item.get("visit_id")), item.get("patient_id")) for item in items]
    ids = {vid for vid, patient in keys if vid and patient}
    if not ids:
        return
    marks, args = in_values(ids)
    visits = {(row["visit_id"], row["patient_id"]): dict(row) for row in db.execute(
        f"SELECT visit_id,patient_id,visit_date,start_time,status FROM visits WHERE visit_id IN ({marks})", args)}
    for item, key in zip(items, keys):
        visit = visits.get(key)
        if visit:
            item["visit"] = visit


def _open_task_rows(db, *, today, now_hhmm, allowed_projects, limit, patient_id=None):
    """Use one deadline and priority order for the shift and patient summaries."""
    import homecare_tasks
    rank_sql, rank_args = homecare_tasks.default_rank_sql(today, now_hhmm)
    scope, args = project_scope_sql(db, "t.project_id", allowed_projects)
    fields, join = "t.detail, p.name AS patient_name, ", "LEFT JOIN patients p ON p.patient_id=t.patient_id "
    if patient_id is not None:
        scope += " AND t.patient_id=?"
        args += (patient_id,)
        fields, join = "", ""
    rows = db.execute(
        f"SELECT t.task_id, t.title, {fields}t.status, t.priority, t.assignee_staff_id, t.created_by, "
        f"t.patient_id, t.project_id, t.mcs_message_id, t.visit_id AS task_visit_id, "
        f"t.due_date, t.due_time, t.version, t.updated_at, "
        f"t.checklist_json, ({rank_sql}) AS sort_rank, "
        f"a.name AS assignee_name, c.name AS creator_name FROM tenant_tasks t "
        f"LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        f"JOIN staff c ON c.staff_id=t.created_by {join}"
        f"WHERE t.status IN ('open', 'in_progress') AND {scope} "
        f"ORDER BY sort_rank, COALESCE(t.due_date, '9999-12-31'), t.updated_at DESC, t.task_id DESC LIMIT ?",
        (*rank_args, *args, limit),
    )
    items = []
    for row in rows:
        item = dict(row)
        rank = item.pop("sort_rank")
        item["checklist_total"] = homecare_tasks.checklist_total(item.pop("checklist_json"))
        item.update(overdue=rank == 0, due_today=rank == 1)
        items.append(item)
    attach_task_visits(db, items)
    return items


def _brief_messages(db, where, args, *, actor, limit, handover=False):
    """Use the same acknowledgement, status and reply evidence on both summaries."""
    fields = join = order = ""
    if handover:
        fields = ("p.name AS patient_name, "
                  "(SELECT COUNT(*) FROM tenant_message_acks a WHERE a.message_id=m.message_id) AS ack_count, ")
        join = "LEFT JOIN patients p ON p.patient_id=m.patient_id "
        order = "CASE m.priority WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 ELSE 2 END, "
    stamp = "m.created_at" if handover else "m.updated_at"
    rows = db.execute(
        f"SELECT m.message_id, m.channel, m.patient_id, m.project_id, m.mcs_message_id, {fields}"
        f"m.title, m.body, m.priority, m.pinned, m.needs_resolution, m.resolved_at, "
        f"m.author_staff_id, m.created_at, m.updated_at, s.name AS author_name, "
        f"EXISTS(SELECT 1 FROM tenant_message_acks a WHERE a.message_id=m.message_id AND a.staff_id=?) AS acked_by_me, "
        f"(SELECT COUNT(*) {active_replies_sql('m')}) AS reply_count "
        f"FROM tenant_messages m JOIN staff s ON s.staff_id=m.author_staff_id {join}"
        f"WHERE {where} "
        f"ORDER BY (m.needs_resolution=1 AND m.resolved_at IS NULL) DESC, m.pinned DESC, "
        f"{order}{stamp} DESC, m.message_id DESC LIMIT ?",
        (actor, *args, limit),
    )
    return [{**dict(r), "pinned": bool(r["pinned"]), "needs_resolution": bool(r["needs_resolution"]),
             "acked_by_me": bool(r["acked_by_me"]), "resolved": r["resolved_at"] is not None}
            for r in rows]


def patient_brief(db, patient_id, *, actor, allowed_projects=None, today=None):
    """Compact summary of open tasks and recent/unresolved tenant messages for one patient sheet."""
    import homecare_tasks
    records.require_actor(db, actor)
    today, now_hhmm = homecare_tasks.site_reference(today)
    visible, args = visible_threads_sql(db, actor, allowed_projects)
    message_limit, task_limit = 8, 10
    messages = _brief_messages(db, f"m.patient_id=? AND {visible}", (int(patient_id), *args),
                               actor=actor, limit=message_limit + 1)
    tasks = _open_task_rows(db, today=today, now_hhmm=now_hhmm, allowed_projects=allowed_projects,
                            patient_id=int(patient_id), limit=task_limit + 1)
    return {
        "patient_id": int(patient_id),
        "messages": messages[:message_limit],
        "more_messages": len(messages) > message_limit,
        "tasks": tasks[:task_limit],
        "more_tasks": len(tasks) > task_limit,
    }


def handover_summary(db, *, actor, today=None, hours=24, allowed_projects=None, overview=False):
    """Shift handover summary: unacknowledged/unresolved messages, due/overdue tasks, and recent MCS activity."""
    import homecare_tasks
    records.require_actor(db, actor)
    today, now_hhmm = homecare_tasks.site_reference(today)
    now = time.time()
    since = now - max(1, min(int(hours or 24), 168)) * 3600

    msg_where, msg_args = visible_threads_sql(db, actor, allowed_projects)
    # Today's counters link to the whole filtered feed. Only the shift view has a lookback window.
    if not overview:
        msg_where += (
            " AND (m.pinned=1 OR (m.needs_resolution=1 AND m.resolved_at IS NULL) "
            "OR m.priority IN ('important', 'urgent') OR m.created_at>=?)"
        )
        msg_args = (*msg_args, since)
    msg_agg = db.execute(
        f"SELECT COUNT(*) AS total_n, COUNT(*) FILTER (WHERE {UNACKED_MESSAGE_SQL}) AS unacked_n, "
        f"COUNT(*) FILTER (WHERE m.needs_resolution=1 AND m.resolved_at IS NULL) AS unres_n "
        f"FROM tenant_messages m WHERE {msg_where}",
        (actor, actor, *msg_args),
    ).fetchone()

    t_scope_sql, t_scope_args = project_scope_sql(db, "t.project_id", allowed_projects)
    task_agg = homecare_tasks.open_counts(
        db, actor=actor, today=today, now_hhmm=now_hhmm, scope_sql=t_scope_sql, scope_args=t_scope_args)
    counts = {
        "unacked_messages": msg_agg["unacked_n"],
        "unresolved_messages": msg_agg["unres_n"],
        "overdue_tasks": task_agg["overdue"],
        "due_today_tasks": task_agg["due_today"],
        "open_tasks": task_agg["total_open"],
    }
    if overview:
        return {"counts": counts}

    messages = _brief_messages(db, msg_where, msg_args, actor=actor, limit=30, handover=True)
    tasks = _open_task_rows(db, today=today, now_hhmm=now_hhmm, allowed_projects=allowed_projects, limit=40)

    n_scope_sql, n_scope_args = project_scope_sql(db, "project_id", allowed_projects)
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
        marks, params = in_values(duty_ids)
        duty_staff = [dict(r) for r in db.execute(
            f"SELECT staff_id, name FROM staff WHERE staff_id IN ({marks}) ORDER BY staff_id", params)]

    return {
        "today": today,
        "hours": max(1, min(int(hours or 24), 168)),
        "duty_staff": duty_staff,
        "counts": {
            **counts,
            "messages": msg_agg["total_n"],
            "mcs_recent": mcs_recent_total,
            "mcs_unread": mcs_unread_total,
        },
        "messages": messages,
        "tasks": tasks,
        "mcs_recent": mcs_recent,
    }
