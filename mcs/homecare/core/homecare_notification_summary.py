"""職員ごとの閲覧範囲に従い、通知一覧・患者別の要点・申し送りの表示内容を組み立てる。"""
from __future__ import annotations

import time

import homecare_links
import homecare_records as records
from homecare_notification_recipients import current_duty_staff_ids
from homecare_store import in_values
from mcs_util import positive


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


def bookmarked_ids(db, staff_id, item_type, ids):
    """Return the subset of ``ids`` bookmarked by ``staff_id`` under ``item_type``."""
    if not ids:
        return set()
    marks, params = in_values(ids)
    return {row[0] for row in db.execute(
        f"SELECT item_id FROM staff_bookmarks WHERE staff_id=? AND item_type=? AND item_id IN ({marks})",
        (staff_id, item_type, *params),
    )}


def hydrate_notifications(db, rows, *, actor=None, now=None):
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
    mcs_recent = hydrate_notifications(db, mcs_rows, actor=actor, now=now)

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
