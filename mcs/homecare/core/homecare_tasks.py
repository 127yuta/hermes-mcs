"""テナント内タスク割り当て: 担当・期限・優先度・チェックリスト・元連絡リンク・経過コメント・通知自動発火。"""
from __future__ import annotations

import datetime
import json
import math
import re
import time

import homecare_links
import homecare_notifications as notifications
import homecare_records as records
from homecare_store import Conflict, audit, escape_like, in_values, transaction
from homecare_visits import SITE_TIME, site_today
from mcs_util import positive, strict_json

STATUSES = ("open", "in_progress", "done", "cancelled")
PRIORITIES = ("low", "normal", "high", "urgent")
DUE_BUCKETS = ("overdue", "today", "this_week", "none")
SORT_MODES = ("default", "due", "priority", "updated")
MAX_CHECKLIST_ITEMS = 30
MAX_BULK_ITEMS = 50
CREATE_FIELDS = (
    "title", "detail", "priority", "assignee_staff_id",
    "patient_id", "project_id", "mcs_message_id", "visit_id",
    "source_message_id", "checklist", "due_date", "due_time",
)
UPDATE_FIELDS = (
    "title", "detail", "status", "priority", "assignee_staff_id",
    "checklist", "due_date", "due_time", "completion_note", "version",
)
BULK_UPDATE_FIELDS = (
    "assignee_staff_id", "due_date", "due_time", "status", "completion_note",
)
# Shared overdue condition: table alias t, params (today, today, now_hhmm) as ISO date
# and "HH:MM" strings from a single site-time observation. Tasks due today without a
# due_time are not overdue yet.
OVERDUE_SQL = "(t.due_date < ? OR (t.due_date = ? AND t.due_time != '' AND t.due_time < ?))"

STATUS_LABELS = {
    "open": "未着手",
    "in_progress": "進行中",
    "done": "完了",
    "cancelled": "取消",
}
PRIORITY_LABELS = {
    "low": "低",
    "normal": "通常",
    "high": "高",
    "urgent": "緊急",
}


def _check_due(values, bad):
    due_date = values.get("due_date")
    if due_date in (None, ""):
        due_date = None
    elif not records.calendar_date(due_date):
        bad.append("due_date")
        due_date = None
    due_time = values.get("due_time", "")
    if due_time is None:
        due_time = ""
    if due_time != "" and not records.clock_time(due_time):
        bad.append("due_time")
        due_time = ""
    if due_time and due_date is None:
        bad.append("due_date")
    return due_date, due_time


def _clean_checklist(raw, bad):
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_CHECKLIST_ITEMS:
        bad.append("checklist")
        return []
    cleaned = []
    next_id = 1
    seen_ids = set()
    for entry in raw:
        if isinstance(entry, str):
            text = entry.strip()
            if not text:
                continue
            done = False
            cid = None
        elif isinstance(entry, dict):
            text = str(entry.get("text") or "").strip()
            done = entry.get("done", False)
            cid = entry.get("id")
        else:
            bad.append("checklist")
            return []
        if not text or len(text) > 160 or type(done) is not bool:
            bad.append("checklist")
            return []
        if cid is None:
            while next_id in seen_ids:
                next_id += 1
            cid = next_id
            next_id += 1
        elif type(cid) is not int or cid <= 0 or cid in seen_ids:
            bad.append("checklist")
            return []
        seen_ids.add(cid)
        cleaned.append({"id": cid, "text": text, "done": done})
    return cleaned


def _parse_checklist(raw_json):
    """Only an actual empty list means no steps. Do not repair a stored list by dropping entries."""
    try:
        items = strict_json(raw_json)
        bad = []
        cleaned = _clean_checklist(items, bad)
        return cleaned if not bad and cleaned == items else None
    except (TypeError, ValueError, RecursionError):
        return None


def checklist_total(raw_json):
    """Return the same step count for a notice or brief as on the task, including an unreadable count."""
    items = _parse_checklist(raw_json)
    return len(items) if items is not None else None


def _site_observation():
    # The site's date and time-of-day from one clock read: a pair split across two reads can
    # straddle midnight and combine yesterday's date with 00:00, misjudging every due-time comparison.
    observed = datetime.datetime.now(SITE_TIME)
    return observed.date().isoformat(), observed.strftime("%H:%M")


def site_reference(today=None, now_hhmm=None):
    # The effective (today, now_hhmm) pair; explicit test overrides win, the rest comes from a
    # single clock observation so the pair is never split across midnight.
    if today is not None and now_hhmm is not None:
        return today, now_hhmm
    observed_today, observed_hhmm = _site_observation()
    return (today if today is not None else observed_today,
            now_hhmm if now_hhmm is not None else observed_hhmm)


def _is_overdue(status, due_date, due_time, today, now_hhmm):
    if status not in ("open", "in_progress") or not due_date:
        return False
    if due_date < today:
        return True
    return bool(due_date == today and due_time and due_time < now_hhmm)


def overdue_fallback_recipients(db, *, now=None):
    """Return current on-duty staff IDs, falling back to active admins when nobody is on duty."""
    duty = notifications.current_duty_staff_ids(db, now=now)
    if duty:
        return duty
    return [
        row["staff_id"]
        for row in db.execute("SELECT staff_id FROM staff WHERE active=1 AND admin=1 ORDER BY staff_id")
    ]


def _emit_unassigned_overdue_tx(db, row, *, actor, today, now):
    targets = [sid for sid in overdue_fallback_recipients(db, now=now) if sid != actor]
    if not targets:
        return []
    prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
    due_text = f"{row['due_date']}{' ' + row['due_time'] if row['due_time'] else ''}"
    return notifications.emit_tx(
        db,
        recipients=targets,
        category="task_overdue",
        severity="urgent" if row["priority"] in ("urgent", "high") else "important",
        title=f"期限超過（未割当）: {prefix}{row['title']}",
        summary=f"期限 {due_text} を過ぎています。担当できる職員へ割り当ててください。",
        entity_type="tenant_task",
        entity_id=row["task_id"],
        patient_id=row["patient_id"],
        project_id=row["project_id"],
        mcs_message_id=row["mcs_message_id"],
        actor_staff_id=actor,
        dedupe_key=f"task_overdue:{row['task_id']}:{today}",
        created_at=now,
    )


def sync_overdue_unassigned(db, *, today=None, now_hhmm=None):
    """Emit at-most-once-per-day overdue notifications for unassigned tasks to on-duty staff or admins."""
    today, now_hhmm = site_reference(today, now_hhmm)
    now = time.time()
    fallback = overdue_fallback_recipients(db, now=now)
    if not fallback:
        return 0
    # A cheap outside probe first: this poll runs on a timer and must never queue behind
    # another writer when there is nothing to notify. Reads do not wait on a writer's lock;
    # the transaction below does, so it is entered only when there is work.
    probe = db.execute(
        f"SELECT 1 FROM tenant_tasks t WHERE t.status IN ('open', 'in_progress') "
        f"AND t.assignee_staff_id IS NULL AND t.due_date IS NOT NULL AND {OVERDUE_SQL} LIMIT 1",
        (today, today, now_hhmm),
    ).fetchone()
    if probe is None:
        return 0
    total = 0
    with transaction(db):
        # The selection belongs to the same transaction as the emission: a task completed or
        # assigned after the probe would otherwise still notify as waiting for assignment.
        rows = db.execute(
            f"SELECT t.*, p.name AS patient_name FROM tenant_tasks t "
            f"LEFT JOIN patients p ON p.patient_id=t.patient_id "
            f"WHERE t.status IN ('open', 'in_progress') AND t.assignee_staff_id IS NULL "
            f"AND t.due_date IS NOT NULL AND {OVERDUE_SQL}",
            (today, today, now_hhmm),
        ).fetchall()
        for row in rows:
            targets = list(dict.fromkeys([*fallback, *(
                [row["created_by"]] if row["created_by"] is not None else []
            )]))
            prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
            due_text = f"{row['due_date']}{' ' + row['due_time'] if row['due_time'] else ''}"
            created = notifications.emit_tx(
                db,
                recipients=targets,
                category="task_overdue",
                severity="urgent" if row["priority"] in ("urgent", "high") else "important",
                title=f"期限超過（未割当）: {prefix}{row['title']}",
                summary=f"期限 {due_text} を過ぎています。担当できる職員へ割り当ててください。",
                entity_type="tenant_task",
                entity_id=row["task_id"],
                patient_id=row["patient_id"],
                project_id=row["project_id"],
                mcs_message_id=row["mcs_message_id"],
                dedupe_key=f"task_overdue:{row['task_id']}:{today}",
                created_at=now,
            )
            total += len(created)
    return total


def _source_titles(db, rows, actor, allowed_projects):
    ids = {row["source_message_id"] for row in rows if row["source_message_id"] is not None}
    if not ids:
        return {}
    source, args = notifications.message_reference_sql(db, actor, allowed_projects, ids)
    titles = {}
    for row in db.execute(f"SELECT m.message_id, m.title, m.body {source}", args):
        label = (row["title"] or row["body"] or "").strip()
        titles[row["message_id"]] = label[:50] + ("…" if len(label) > 50 else "")
    return titles


def _hydrate(db, rows, *, actor, today, now_hhmm=None, allowed_projects=None):
    if not rows:
        return []
    today, now_hhmm = site_reference(today, now_hhmm)
    task_ids = [r["task_id"] for r in rows]
    marks, params = in_values(task_ids)
    saved = notifications.bookmarked_ids(db, actor, "task", task_ids)
    comments_map = {}
    for row in db.execute(
        f"SELECT c.*, s.name AS author_name FROM tenant_task_comments c "
        f"JOIN staff s ON s.staff_id=c.author_staff_id "
        f"WHERE c.task_id IN ({marks}) ORDER BY c.comment_id ASC",
        params,
    ):
        comments_map.setdefault(row["task_id"], []).append(dict(row))

    source_titles = _source_titles(db, rows, actor, allowed_projects)
    out = []
    for r in rows:
        tid = r["task_id"]
        active = r["status"] in ("open", "in_progress")
        overdue = _is_overdue(r["status"], r["due_date"], r["due_time"], today, now_hhmm)
        due_today = bool(active and r["due_date"] and r["due_date"] == today and not overdue)
        checklist = _parse_checklist(r["checklist_json"])
        done_checks = sum(item["done"] for item in checklist) if checklist is not None else None
        src_mid = r["source_message_id"] if r["source_message_id"] in source_titles else None
        comments = comments_map.get(tid, [])
        item = {
            **dict(r),
            "source_message_id": src_mid,
            "overdue": overdue,
            "due_today": due_today,
            "bookmarked": tid in saved,
            "checklist": checklist or [],
            "checklist_done": done_checks,
            "checklist_total": len(checklist) if checklist is not None else None,
            "source_message_label": source_titles.get(src_mid) if src_mid else None,
            "comment_count": len(comments),
            "comments": comments,
        }
        item.pop("checklist_json", None)
        out.append(item)
    notifications.attach_task_visits(db, out)
    return out


def _fetch_row(db, task_id):
    return db.execute(
        "SELECT t.*, a.name AS assignee_name, c.name AS creator_name, "
        "d.name AS completed_by_name, p.name AS patient_name "
        "FROM tenant_tasks t "
        "LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        "JOIN staff c ON c.staff_id=t.created_by "
        "LEFT JOIN staff d ON d.staff_id=t.completed_by "
        "LEFT JOIN patients p ON p.patient_id=t.patient_id "
        "WHERE t.task_id=?",
        (task_id,),
    ).fetchone()


def _require_visible_task(db, row, allowed_projects):
    """Require both non-null references to be visible, as in ``project_scope_sql`` (#1206)."""
    if row is None:
        raise ValueError("not_found")
    if allowed_projects is not None:
        if row["project_id"] is not None and row["project_id"] not in allowed_projects:
            raise ValueError("not_found")
        if row["patient_id"] is not None and not homecare_links.patient_in_scope(db, row["patient_id"], allowed_projects):
            raise ValueError("not_found")
    return row


def _task_for_update(db, task_id, allowed_projects, version):
    row = db.execute("SELECT * FROM tenant_tasks WHERE task_id=?", (task_id,)).fetchone()
    _require_visible_task(db, row, allowed_projects)
    records.require_version(row, version)
    return row


def _task_heading(row):
    prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
    return f"{prefix}{row['title']}"


def _emit_task_tx(db, row, actor, now, *, recipients, category, severity, title, summary, dedupe_key):
    """Use the saved task's links and the time of the write for every notification in this transaction."""
    return notifications.emit_tx(
        db, recipients=recipients, category=category, severity=severity, title=title, summary=summary,
        entity_type="tenant_task", entity_id=row["task_id"], patient_id=row["patient_id"],
        project_id=row["project_id"], mcs_message_id=row["mcs_message_id"], actor_staff_id=actor,
        dedupe_key=dedupe_key, created_at=now,
    )


def create_tx(db, values, *, actor, allowed_projects=None):
    """Create a task assignment, cross-fill patient/MCS links, and notify recipients."""
    if not db.in_transaction:
        raise RuntimeError("task write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict) or records.unknown_fields(values, CREATE_FIELDS):
        raise records.InvalidFields(["values"])

    bad = []
    title = records.text_field(values, bad, "title", 160, required=True)
    detail = records.text_field(values, bad, "detail", 2000)
    priority = values.get("priority", "normal")
    if priority not in PRIORITIES:
        bad.append("priority")
    assignee = records.optional_positive_id(values, bad, "assignee_staff_id")
    patient_id = records.optional_positive_id(values, bad, "patient_id")
    project_id = records.optional_positive_id(values, bad, "project_id")
    mcs_message_id = records.optional_positive_id(values, bad, "mcs_message_id")
    visit_id = records.optional_positive_id(values, bad, "visit_id")
    source_message_id = records.optional_positive_id(values, bad, "source_message_id")
    checklist = _clean_checklist(values.get("checklist"), bad)
    due_date, due_time = _check_due(values, bad)

    if mcs_message_id is not None and project_id is None:
        bad.append("project_id")
    if assignee is not None and db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone() is None:
        bad.append("assignee_staff_id")
    if patient_id is not None and db.execute(
            "SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        bad.append("patient_id")
    visit_row = None
    if visit_id is not None:
        visit_row = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
        if visit_row is None:
            bad.append("visit_id")
    if source_message_id is not None:
        source, args = notifications.message_reference_sql(db, actor, allowed_projects, (source_message_id,))
        src = db.execute(f"SELECT m.patient_id, m.project_id, m.mcs_message_id {source}", args).fetchone()
        if src is None:
            bad.append("source_message_id")
        else:
            if ((visit_row is not None and src["patient_id"] not in (None, visit_row["patient_id"]))
                    or (patient_id is not None and src["patient_id"] not in (None, patient_id))
                    or (project_id is not None and src["project_id"] not in (None, project_id))
                    or (mcs_message_id is not None and src["mcs_message_id"] not in (None, mcs_message_id))):
                bad.append("source_message_id")
            if patient_id is None:
                patient_id = src["patient_id"]
            if project_id is None:
                project_id = src["project_id"]
            if mcs_message_id is None:
                mcs_message_id = src["mcs_message_id"]

    if visit_row is not None and patient_id is None and "patient_id" not in bad:
        patient_id = visit_row["patient_id"]
    if "patient_id" not in bad and "project_id" not in bad:
        patient_id, project_id = notifications.resolve_patient_and_project(
            db, patient_id, project_id, allowed_projects=allowed_projects)
    if visit_row is not None and "visit_id" not in bad and patient_id is not None:
        if visit_row["patient_id"] != patient_id:
            bad.append("visit_id")
    if bad:
        raise records.InvalidFields(bad)

    now = time.time()
    checklist_json = json.dumps(checklist, ensure_ascii=False)
    cursor = db.execute(
        "INSERT INTO tenant_tasks("
        "title, detail, status, priority, assignee_staff_id, created_by, "
        "patient_id, project_id, mcs_message_id, visit_id, source_message_id, "
        "checklist_json, due_date, due_time, version, created_at, updated_at) "
        "VALUES(?,?,'open',?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
        (title, detail, priority, assignee, actor,
         patient_id, project_id, mcs_message_id, visit_id, source_message_id,
         checklist_json, due_date, due_time, now, now),
    )
    task_id = cursor.lastrowid
    audit(db, actor, "tenant_task.create", task_id, None, {
        "title": title, "priority": priority, "assignee_staff_id": assignee,
        "patient_id": patient_id, "project_id": project_id, "source_message_id": source_message_id,
        **({"visit_id": visit_id} if visit_id is not None else {}),
        "checklist_count": len(checklist), "due_date": due_date,
    })

    row = _fetch_row(db, task_id)
    prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
    due_note = f"期限: {due_date}{' ' + due_time if due_time else ''} / " if due_date else ""
    severity = "urgent" if priority == "urgent" else ("important" if priority == "high" else "normal")
    assign_nids = []
    if assignee is not None and assignee != actor:
        assign_nids = notifications.emit_tx(
            db,
            recipients=[assignee],
            category="task_assigned",
            severity=severity,
            title=f"タスク割当: {prefix}{title}",
            summary=f"{due_note}依頼者: {row['creator_name']}（優先度: {PRIORITY_LABELS[priority]}）",
            entity_type="tenant_task",
            entity_id=task_id,
            patient_id=patient_id,
            project_id=project_id,
            mcs_message_id=mcs_message_id,
            actor_staff_id=actor,
            dedupe_key=f"task_assign:{task_id}:v1:{assignee}",
            created_at=now,
        )
    elif assignee is None and priority in ("urgent", "high"):
        others = [sid for sid in notifications.active_staff_ids(db) if sid != actor]
        if others:
            assign_nids = notifications.emit_tx(
                db,
                recipients=others,
                category="task_assigned",
                severity=severity,
                title=f"未割当タスク（{PRIORITY_LABELS[priority]}）: {prefix}{title}",
                summary=f"{due_note}依頼者: {row['creator_name']}。担当できる職員が引き受けてください。",
                entity_type="tenant_task",
                entity_id=task_id,
                patient_id=patient_id,
                project_id=project_id,
                mcs_message_id=mcs_message_id,
                actor_staff_id=actor,
                dedupe_key=f"task_unassigned:{task_id}:v1",
                created_at=now,
            )
    assigned_recipients = notifications.delivered_recipients(db, assign_nids)
    if detail:
        detail_mentions = [
            sid for sid in notifications.resolve_text_mentions(db, detail, now=now)
            if sid != actor and sid not in assigned_recipients
        ]
        if detail_mentions:
            notifications.emit_tx(
                db,
                recipients=detail_mentions,
                category="mention",
                severity="urgent" if priority == "urgent" else "important",
                title=f"タスクでメンション: {prefix}{title}",
                summary=f"{row['creator_name']}: {detail}",
                entity_type="tenant_task",
                entity_id=task_id,
                patient_id=patient_id,
                project_id=project_id,
                mcs_message_id=mcs_message_id,
                actor_staff_id=actor,
                dedupe_key=f"task_detail:{task_id}:v1:mention",
                created_at=now,
            )
    today, now_hhmm = _site_observation()
    if assignee is None and _is_overdue("open", due_date, due_time, today, now_hhmm):
        _emit_unassigned_overdue_tx(db, row, actor=actor, today=today, now=now)
    return _hydrate(
        db, [row], actor=actor, today=today, now_hhmm=now_hhmm, allowed_projects=allowed_projects)[0]


def create(db, values, *, actor, allowed_projects=None):
    """Create a task assignment."""
    with transaction(db):
        return create_tx(db, values, actor=actor, allowed_projects=allowed_projects)


def update_tx(db, task_id, values, *, actor, allowed_projects=None, notification_id=None):
    """Update a task's status, assignee, priority, checklist, due date, or details with version check."""
    records.require_write_target(db, actor, "task", task_id)
    if not isinstance(values, dict) or records.unknown_fields(values, UPDATE_FIELDS):
        raise records.InvalidFields(["values"])
    version = values.get("version")
    before = _task_for_update(db, task_id, allowed_projects, version)

    if notification_id is not None:
        if "status" not in values or values.keys() - {"version", "status", "assignee_staff_id"}:
            raise records.InvalidFields(["values"])
        if ("assignee_staff_id" in values
                and values["assignee_staff_id"] != (before["assignee_staff_id"] or actor)):
            raise Conflict("version_conflict")

    bad = []
    title = records.text_field(values, bad, "title", 160, required=True) if "title" in values else before["title"]
    detail = records.text_field(values, bad, "detail", 2000) if "detail" in values else before["detail"]
    status = values.get("status", before["status"])
    steps = _parse_checklist(before["checklist_json"])
    if notification_id is not None:
        if (before["status"] not in ("open", "in_progress") or status not in ("in_progress", "done")
                or status == "done" and steps != []):
            raise Conflict("version_conflict")
    if steps is None and ("checklist" in values or status == "done" and before["status"] != "done"):
        raise records.InvalidFields(["checklist"])
    if status not in STATUSES:
        bad.append("status")
    priority = values.get("priority", before["priority"])
    if priority not in PRIORITIES:
        bad.append("priority")
    if "assignee_staff_id" in values:
        assignee = records.optional_positive_id(values, bad, "assignee_staff_id")
        if assignee is not None and assignee != before["assignee_staff_id"] and db.execute(
                "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone() is None:
            bad.append("assignee_staff_id")
    else:
        assignee = before["assignee_staff_id"]

    if "checklist" in values:
        checklist_json = json.dumps(_clean_checklist(values["checklist"], bad), ensure_ascii=False)
    else:
        checklist_json = before["checklist_json"]

    if "due_date" in values or "due_time" in values:
        merged_due = {
            "due_date": values["due_date"] if "due_date" in values else before["due_date"],
            "due_time": values["due_time"] if "due_time" in values else before["due_time"],
        }
        due_date, due_time = _check_due(merged_due, bad)
    else:
        due_date, due_time = before["due_date"], before["due_time"]

    completion_note = (records.text_field(values, bad, "completion_note", 500)
                       if "completion_note" in values else before["completion_note"])
    if bad:
        raise records.InvalidFields(bad)

    now = time.time()
    completed_at = before["completed_at"]
    completed_by = before["completed_by"]
    if status == "done" and before["status"] != "done":
        completed_at = now
        completed_by = actor
    elif status in ("open", "in_progress"):
        completed_at = None
        completed_by = None

    next_version = before["version"] + 1
    # Leave the stored steps untouched for unrelated changes, even if they are unreadable.
    checklist_field = "checklist_json=?, " if "checklist" in values else ""
    checklist_args = (checklist_json,) if checklist_field else ()
    db.execute(
        "UPDATE tenant_tasks SET title=?, detail=?, status=?, priority=?, assignee_staff_id=?, "
        f"{checklist_field}due_date=?, due_time=?, completed_at=?, completed_by=?, completion_note=?, "
        "version=?, updated_at=? WHERE task_id=?",
        (title, detail, status, priority, assignee, *checklist_args, due_date, due_time,
         completed_at, completed_by, completion_note, next_version, now, task_id),
    )
    before_audit = {
        "status": before["status"], "priority": before["priority"],
        "assignee_staff_id": before["assignee_staff_id"], "due_date": before["due_date"],
    }
    after_audit = {
        "status": status, "priority": priority,
        "assignee_staff_id": assignee, "due_date": due_date,
    }
    if due_time != before["due_time"]:
        before_audit["due_time"] = before["due_time"]
        after_audit["due_time"] = due_time
    if title != before["title"]:
        before_audit["title"] = before["title"]
        after_audit["title"] = title
    if detail != before["detail"]:
        before_audit["detail"] = before["detail"]
        after_audit["detail"] = detail
    if checklist_json != before["checklist_json"]:
        before_audit["checklist"] = steps
        after_audit["checklist"] = _parse_checklist(checklist_json)
    audit(db, actor, "tenant_task.update", task_id, before_audit, after_audit)

    notifications.mark_entity_read_tx(
        db, actor=actor, entity_type="tenant_task", entity_id=task_id,
        record=before, now=now, notification_id=notification_id)

    row = _fetch_row(db, task_id)
    actor_name = db.execute("SELECT name FROM staff WHERE staff_id=?", (actor,)).fetchone()["name"]
    prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
    severity = "urgent" if priority == "urgent" else ("important" if priority == "high" else "normal")

    reassign_nids = []
    if assignee is not None and assignee != before["assignee_staff_id"] and assignee != actor:
        reassign_nids = notifications.emit_tx(
            db,
            recipients=[assignee],
            category="task_assigned",
            severity=severity,
            title=f"タスク担当割当: {prefix}{title}",
            summary=f"{actor_name}が担当に設定しました（状態: {STATUS_LABELS[status]}）",
            entity_type="tenant_task",
            entity_id=task_id,
            patient_id=row["patient_id"],
            project_id=row["project_id"],
            mcs_message_id=row["mcs_message_id"],
            actor_staff_id=actor,
            dedupe_key=f"task_assign:{task_id}:v{next_version}:{assignee}",
            created_at=now,
        )
    delivered_reassign = notifications.delivered_recipients(db, reassign_nids)

    prev_assignee = before["assignee_staff_id"]
    unassigned_notified = set()
    if prev_assignee is not None and assignee != prev_assignee and prev_assignee != actor:
        next_label = row["assignee_name"] or "未割当"
        unassign_nids = notifications.emit_tx(
            db,
            recipients=[prev_assignee],
            category="task_updated",
            severity="normal",
            title=f"タスク担当変更: {prefix}{title}",
            summary=f"{actor_name}が担当を{next_label}へ変更しました（状態: {STATUS_LABELS[status]}）",
            entity_type="tenant_task",
            entity_id=task_id,
            patient_id=row["patient_id"],
            project_id=row["project_id"],
            mcs_message_id=row["mcs_message_id"],
            actor_staff_id=actor,
            dedupe_key=f"task_unassign:{task_id}:v{next_version}:{prev_assignee}",
            created_at=now,
        )
        unassigned_notified = notifications.delivered_recipients(db, unassign_nids)

    added_mentions_set = set()
    if detail and detail != (before["detail"] or ""):
        old_mentions = set(notifications.resolve_text_mentions(db, before["detail"] or "", now=now, previous=True))
        added_mentions = [
            sid for sid in notifications.resolve_text_mentions(db, detail, now=now)
            if sid != actor and sid not in old_mentions and sid not in delivered_reassign
        ]
        if added_mentions:
            added_mentions_set.update(added_mentions)
            notifications.emit_tx(
                db,
                recipients=added_mentions,
                category="mention",
                severity="urgent" if priority == "urgent" else "important",
                title=f"タスクでメンション: {prefix}{title}",
                summary=f"{actor_name}: {detail}",
                entity_type="tenant_task",
                entity_id=task_id,
                patient_id=row["patient_id"],
                project_id=row["project_id"],
                mcs_message_id=row["mcs_message_id"],
                actor_staff_id=actor,
                dedupe_key=f"task_detail:{task_id}:v{next_version}:mention",
                created_at=now,
            )

    if status == "done" and before["status"] != "done":
        done_recipients = list(dict.fromkeys(
            sid for sid in (row["created_by"], assignee)
            if sid is not None and sid != actor
        ))
        if done_recipients:
            note_part = f" / メモ: {completion_note}" if completion_note else ""
            notifications.emit_tx(
                db,
                recipients=done_recipients,
                category="task_completed",
                severity="info",
                title=f"タスク完了: {prefix}{title}",
                summary=f"{actor_name}が完了にしました{note_part}",
                entity_type="tenant_task",
                entity_id=task_id,
                patient_id=row["patient_id"],
                project_id=row["project_id"],
                mcs_message_id=row["mcs_message_id"],
                actor_staff_id=actor,
                dedupe_key=f"task_done:{task_id}:v{next_version}",
                created_at=now,
            )
    elif (status != before["status"] or priority != before["priority"]
          or due_date != before["due_date"] or due_time != before["due_time"]):
        stakeholders = [
            sid for sid in (assignee, row["created_by"])
            if sid is not None and sid != actor and sid not in added_mentions_set
            and sid not in unassigned_notified
            and not (sid == assignee and assignee != before["assignee_staff_id"])
        ]
        if stakeholders:
            notifications.emit_tx(
                db,
                recipients=stakeholders,
                category="task_updated",
                severity=severity,
                title=f"タスク更新: {prefix}{title}",
                summary=f"{actor_name}が更新（状態: {STATUS_LABELS[status]} / 優先度: {PRIORITY_LABELS[priority]}）",
                entity_type="tenant_task",
                entity_id=task_id,
                patient_id=row["patient_id"],
                project_id=row["project_id"],
                mcs_message_id=row["mcs_message_id"],
                actor_staff_id=actor,
                dedupe_key=f"task_update:{task_id}:v{next_version}",
                created_at=now,
            )

    today, now_hhmm = _site_observation()
    if assignee is None and _is_overdue(status, due_date, due_time, today, now_hhmm):
        _emit_unassigned_overdue_tx(db, row, actor=actor, today=today, now=now)

    return _hydrate(
        db, [row], actor=actor, today=today, now_hhmm=now_hhmm, allowed_projects=allowed_projects)[0]


def update(db, task_id, values, *, actor, allowed_projects=None):
    """Update a task."""
    with transaction(db):
        return update_tx(db, task_id, values, actor=actor, allowed_projects=allowed_projects)


def bulk_update_tx(db, items, values, *, actor, allowed_projects=None):
    """Update assignee, due date/time, or completion status for multiple tasks in one transaction."""
    if not db.in_transaction:
        raise RuntimeError("task write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(items, list) or not items or len(items) > MAX_BULK_ITEMS:
        raise records.InvalidFields(["items"])
    if not isinstance(values, dict) or not values or records.unknown_fields(values, BULK_UPDATE_FIELDS):
        raise records.InvalidFields(["values"])
    seen_ids = set()
    parsed = []
    for entry in items:
        if not isinstance(entry, dict):
            raise records.InvalidFields(["items"])
        tid = entry.get("task_id")
        ver = entry.get("version")
        if type(tid) is not int or tid <= 0 or type(ver) is not int or tid in seen_ids:
            raise records.InvalidFields(["items"])
        seen_ids.add(tid)
        parsed.append((tid, ver))
    updated = []
    for tid, ver in parsed:
        updated.append(update_tx(
            db, tid, {**values, "version": ver},
            actor=actor, allowed_projects=allowed_projects,
        ))
    audit(db, actor, "tenant_task.bulk_update", parsed[0][0], None, {
        "task_ids": [tid for tid, _ in parsed],
        "count": len(updated),
        "fields": sorted(values.keys()),
    })
    return {"records": updated, "updated": len(updated)}


def bulk_update(db, items, values, *, actor, allowed_projects=None):
    """Bulk update multiple tasks atomically."""
    with transaction(db):
        return bulk_update_tx(db, items, values, actor=actor, allowed_projects=allowed_projects)


def toggle_check_tx(db, task_id, item_id, done, *, actor, version, allowed_projects=None):
    """Toggle one checklist item of a task with optimistic version check."""
    records.require_write_target(db, actor, "task", task_id)
    if not positive(item_id) or type(done) is not bool or type(version) is not int:
        raise records.InvalidFields(["task_id"])
    before = _task_for_update(db, task_id, allowed_projects, version)
    checklist = _parse_checklist(before["checklist_json"])
    if checklist is None:
        raise records.InvalidFields(["checklist"])
    matched = False
    for entry in checklist:
        if entry.get("id") == item_id:
            entry["done"] = done
            matched = True
            break
    if not matched:
        raise ValueError("not_found")
    now = time.time()
    next_version = version + 1
    db.execute(
        "UPDATE tenant_tasks SET checklist_json=?, version=?, updated_at=? WHERE task_id=?",
        (json.dumps(checklist, ensure_ascii=False), next_version, now, task_id),
    )
    audit(db, actor, "tenant_task.checklist", task_id, None, {"item_id": item_id, "done": done})
    row = _fetch_row(db, task_id)
    return _hydrate(
        db, [row], actor=actor, today=site_today(), allowed_projects=allowed_projects)[0]


def toggle_check(db, task_id, item_id, done, *, actor, version, allowed_projects=None):
    """Toggle one checklist item on a task."""
    with transaction(db):
        return toggle_check_tx(db, task_id, item_id, done, actor=actor, version=version,
                               allowed_projects=allowed_projects)


def comment_tx(db, task_id, body, *, actor, allowed_projects=None):
    """Add a progress comment to a task, resolve @mentions, and notify stakeholders."""
    records.require_write_target(db, actor, "task", task_id)
    bad = []
    clean_body = records.text_field({"body": body}, bad, "body", 1000, required=True)
    if bad:
        raise records.InvalidFields(bad)
    row = _require_visible_task(db, _fetch_row(db, task_id), allowed_projects)
    now = time.time()
    cursor = db.execute(
        "INSERT INTO tenant_task_comments(task_id, author_staff_id, body, created_at) VALUES(?,?,?,?)",
        (task_id, actor, clean_body, now),
    )
    comment_id = cursor.lastrowid
    db.execute("UPDATE tenant_tasks SET updated_at=? WHERE task_id=?", (now, task_id))
    audit(db, actor, "tenant_task.comment", task_id, None, {"comment_id": comment_id})

    actor_name = db.execute("SELECT name FROM staff WHERE staff_id=?", (actor,)).fetchone()["name"]
    mentioned = [sid for sid in notifications.resolve_text_mentions(db, clean_body, now=now) if sid != actor]
    heading = _task_heading(row)
    summary = f"{actor_name}: {clean_body}"
    key = f"task_comment:{task_id}:{comment_id}"
    if mentioned:
        _emit_task_tx(db, row, actor, now, recipients=mentioned, category="mention", severity="important",
                      title=f"タスクでメンション: {heading}", summary=summary, dedupe_key=f"{key}:mention")

    prior_commenters = [r["author_staff_id"] for r in db.execute(
        "SELECT DISTINCT author_staff_id FROM tenant_task_comments WHERE task_id=?", (task_id,))]
    stakeholders = [sid for sid in [row["assignee_staff_id"], row["created_by"], *prior_commenters]
                    if sid is not None and sid != actor and sid not in mentioned]
    if stakeholders:
        _emit_task_tx(db, row, actor, now, recipients=stakeholders, category="task_updated", severity="normal",
                      title=f"タスクコメント: {heading}", summary=summary, dedupe_key=key)
    return {"comment_id": comment_id, "task_id": task_id, "author_staff_id": actor,
            "author_name": actor_name, "body": clean_body, "created_at": now}


def comment(db, task_id, body, *, actor, allowed_projects=None):
    """Add a comment to a task."""
    with transaction(db):
        return comment_tx(db, task_id, body, actor=actor, allowed_projects=allowed_projects)


def detail(db, task_id, *, actor, allowed_projects=None):
    """Fetch one task with all comments."""
    records.require_actor(db, actor)
    row = _require_visible_task(db, _fetch_row(db, task_id), allowed_projects)
    return _hydrate(
        db, [row], actor=actor, today=site_today(), allowed_projects=allowed_projects)[0]


def _valid_cursor_due(ad, sort):
    if sort == "due":
        if len(ad) != 15 or ad[10] != "-" or not ad[11:].isdigit():
            return False
        day = ad[:10]
        return day == "9999-12-31" or records.calendar_date(day)
    return ad == "9999-12-31" or records.calendar_date(ad)


def open_counts(db, *, actor, today, now_hhmm, scope_sql, scope_args):
    """Count all open tasks in the supplied visibility scope before applying view or page filters."""
    return dict(db.execute(
        f"SELECT COUNT(*) FILTER (WHERE t.assignee_staff_id=?) AS mine_open, "
        f"COUNT(*) FILTER (WHERE t.assignee_staff_id IS NULL) AS unassigned_open, "
        f"COUNT(*) FILTER (WHERE t.due_date IS NOT NULL AND {OVERDUE_SQL}) AS overdue, "
        f"COUNT(*) FILTER (WHERE t.due_date=? AND NOT (t.due_time != '' AND t.due_time < ?)) AS due_today, "
        f"COUNT(*) AS total_open "
        f"FROM tenant_tasks t WHERE t.status IN ('open','in_progress') AND {scope_sql}",
        (actor, today, today, now_hhmm, today, now_hhmm, *scope_args),
    ).fetchone())


def default_rank_sql(today, now_hhmm):
    """Order overdue and remaining same-day tasks first in lists and summaries (ranks 0 and 1)."""
    return (
        f"CASE WHEN t.status IN ('open','in_progress') AND t.due_date IS NOT NULL AND {OVERDUE_SQL} THEN 0 "
        f"     WHEN t.status IN ('open','in_progress') AND t.due_date=? THEN 1 "
        f"     WHEN t.status IN ('open','in_progress') AND t.priority='urgent' THEN 2 "
        f"     WHEN t.status IN ('open','in_progress') AND t.priority='high' THEN 3 "
        f"     WHEN t.status IN ('open','in_progress') THEN 4 ELSE 5 END"
    ), (today, today, now_hhmm, today)


def listing(
    db,
    *,
    actor,
    view="mine",
    status="active",
    patient_id=None,
    project_id=None,
    assignee_staff_id=None,
    priority=None,
    due_bucket=None,
    sort="default",
    scoped_patients=None,
    scoped_projects=None,
    bookmarked_only=False,
    query="",
    limit=60,
    before=None,
    today=None,
    now_hhmm=None,
    allowed_projects=None,
    overview=False,
):
    """List tenant tasks matching filters along with summary counts and keyset continuation cursor."""
    records.require_actor(db, actor)
    # The overdue rank depends on the clock: without carrying the first page's reference,
    # a minute boundary between pages reshuffles rows across the cursor boundary. The cursor
    # embeds that reference; it wins over the clock so the whole scan keeps one ranking.
    ref_today = ref_hhmm = None
    if isinstance(before, str) and ":" in before:
        reference = re.fullmatch(
            r"(?:\d+):(?:[^:]*):(?:[^:]*):(?:\d+):(\d{4}-\d{2}-\d{2})t(\d{4})", before)
        if reference:
            ref_today = reference.group(1)
            ref_hhmm = f"{reference.group(2)[:2]}:{reference.group(2)[2:]}"
    today, now_hhmm = site_reference(
        today if today is not None else ref_today,
        now_hhmm if now_hhmm is not None else ref_hhmm)
    limit = max(1, min(int(limit or 60), 100))
    if view not in ("mine", "created", "unassigned", "overdue", "due_today", "all"):
        raise ValueError("bad_request")
    if status not in ("active", "open", "in_progress", "done", "cancelled", "all"):
        raise ValueError("bad_request")
    if priority in (None, ""):
        priority = None
    elif priority not in PRIORITIES:
        raise ValueError("bad_request")
    if due_bucket in (None, ""):
        due_bucket = None
    elif due_bucket not in DUE_BUCKETS:
        raise ValueError("bad_request")
    sort = sort or "default"
    if sort not in SORT_MODES:
        raise ValueError("bad_request")
    assignee_filter = None
    if assignee_staff_id not in (None, ""):
        if assignee_staff_id == "unassigned":
            assignee_filter = "unassigned"
        else:
            try:
                assignee_filter = int(assignee_staff_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("bad_request") from exc
            if type(assignee_staff_id) is bool or assignee_filter <= 0:
                raise ValueError("bad_request")

    scope_sql, scope_args = notifications.project_scope_sql(db, "t.project_id", allowed_projects)
    if patient_id is not None:
        scope_sql += " AND t.patient_id=?"
        scope_args += (int(patient_id),)
    if project_id is not None:
        if allowed_projects is not None and int(project_id) not in allowed_projects:
            raise ValueError("project_not_allowed")
        scope_sql += " AND t.project_id=?"
        scope_args += (int(project_id),)
    if scoped_patients is not None or scoped_projects is not None:
        parts = []
        p_ids = sorted(int(pid) for pid in (scoped_patients or ()))
        pr_ids = sorted(int(pid) for pid in (scoped_projects or ()))
        if p_ids:
            marks = ",".join("?" for _ in p_ids)
            parts.append(f"t.patient_id IN ({marks})")
            scope_args += tuple(p_ids)
        if pr_ids:
            marks = ",".join("?" for _ in pr_ids)
            parts.append(f"(t.patient_id IS NULL AND t.project_id IN ({marks}))")
            scope_args += tuple(pr_ids)
        scope_sql += f" AND ({' OR '.join(parts)})" if parts else " AND 1=0"

    counts = open_counts(db, actor=actor, today=today, now_hhmm=now_hhmm,
                         scope_sql=scope_sql, scope_args=scope_args)
    if overview:
        return {"counts": counts}

    clauses = [scope_sql]
    args = list(scope_args)
    if status == "active":
        clauses.append("t.status IN ('open', 'in_progress')")
    elif status != "all":
        clauses.append("t.status=?")
        args.append(status)

    if view == "mine":
        clauses.append("t.assignee_staff_id=?")
        args.append(actor)
    elif view == "created":
        clauses.append("t.created_by=?")
        args.append(actor)
    elif view == "unassigned":
        clauses.append("t.assignee_staff_id IS NULL")
    elif view == "overdue":
        clauses.append(f"t.status IN ('open', 'in_progress') AND t.due_date IS NOT NULL AND {OVERDUE_SQL}")
        args.extend([today, today, now_hhmm])
    elif view == "due_today":
        clauses.append("t.status IN ('open', 'in_progress') AND t.due_date=? AND NOT (t.due_time != '' AND t.due_time < ?)")
        args.extend([today, now_hhmm])

    if assignee_filter == "unassigned":
        clauses.append("t.assignee_staff_id IS NULL")
    elif assignee_filter is not None:
        clauses.append("t.assignee_staff_id=?")
        args.append(assignee_filter)
    if priority is not None:
        clauses.append("t.priority=?")
        args.append(priority)
    if due_bucket == "overdue":
        clauses.append(f"t.status IN ('open', 'in_progress') AND t.due_date IS NOT NULL AND {OVERDUE_SQL}")
        args.extend([today, today, now_hhmm])
    elif due_bucket == "today":
        clauses.append("t.status IN ('open', 'in_progress') AND t.due_date=? AND NOT (t.due_time != '' AND t.due_time < ?)")
        args.extend([today, now_hhmm])
    elif due_bucket == "this_week":
        week_end = (datetime.date.fromisoformat(today) + datetime.timedelta(days=6)).isoformat()
        clauses.append("t.status IN ('open', 'in_progress') AND t.due_date IS NOT NULL AND t.due_date>=? AND t.due_date<=?")
        args.extend([today, week_end])
    elif due_bucket == "none":
        clauses.append("t.due_date IS NULL")

    if bookmarked_only:
        clauses.append(
            "EXISTS(SELECT 1 FROM staff_bookmarks bm WHERE bm.staff_id=? "
            "AND bm.item_type='task' AND bm.item_id=t.task_id)")
        args.append(actor)
    q = str(query or "").strip()
    if q:
        like = f"%{escape_like(q)}%"
        clauses.append(
            "(t.title LIKE ? ESCAPE '\\' OR t.detail LIKE ? ESCAPE '\\' "
            "OR COALESCE(p.name, '') LIKE ? ESCAPE '\\' "
            "OR COALESCE(a.name, '') LIKE ? ESCAPE '\\' "
            "OR EXISTS(SELECT 1 FROM json_each(CASE WHEN json_valid(t.checklist_json) THEN t.checklist_json END) je "
            "          WHERE CASE WHEN je.type='object' THEN json_extract(je.value, '$.text') END LIKE ? ESCAPE '\\'))"
        )
        args.extend([like, like, like, like, like])

    if sort == "due":
        rank_expr = "CASE WHEN t.status IN ('open','in_progress') THEN 0 ELSE 1 END"
        rank_args = ()
        sort_due_expr = (
            "COALESCE(t.due_date, '9999-12-31') || '-' || "
            "CASE WHEN t.due_time != '' THEN REPLACE(t.due_time, ':', '') ELSE '9999' END"
        )
    elif sort == "priority":
        rank_expr = (
            "CASE WHEN t.status NOT IN ('open','in_progress') THEN 4 "
            "     WHEN t.priority='urgent' THEN 0 "
            "     WHEN t.priority='high' THEN 1 "
            "     WHEN t.priority='normal' THEN 2 ELSE 3 END"
        )
        rank_args = ()
        sort_due_expr = "COALESCE(t.due_date, '9999-12-31')"
    elif sort == "updated":
        rank_expr = "0"
        rank_args = ()
        sort_due_expr = "'9999-12-31'"
    else:
        rank_expr, rank_args = default_rank_sql(today, now_hhmm)
        sort_due_expr = "COALESCE(t.due_date, '9999-12-31')"

    cursor_where = ""
    cursor_args = []
    if before is not None:
        cursor_tuple = None
        if isinstance(before, str) and ":" in before:
            parts = before.split(":")
            if len(parts) not in (4, 5):
                raise ValueError("bad_request")
            try:
                ar, ad, au, atid = int(parts[0]), parts[1], float(parts[2]), int(parts[3])
            except ValueError as exc:
                raise ValueError("bad_request") from exc
            if ar not in range(6) or not math.isfinite(au) or not _valid_cursor_due(ad, sort) or not positive(atid):
                raise ValueError("bad_request")
            cursor_tuple = (ar, ad, au, atid)
        else:
            try:
                btid = int(before)
            except (TypeError, ValueError) as exc:
                raise ValueError("bad_request") from exc
            if type(before) is bool or not positive(btid):
                raise ValueError("bad_request")
            anchor = db.execute(
                f"SELECT t.task_id, ({rank_expr}) AS sort_rank, "
                f"{sort_due_expr} AS sort_due, t.updated_at "
                f"FROM tenant_tasks t WHERE t.task_id=? AND {scope_sql}",
                (*rank_args, btid, *scope_args),
            ).fetchone()
            if anchor is not None:
                cursor_tuple = (
                    int(anchor["sort_rank"]),
                    str(anchor["sort_due"]),
                    float(anchor["updated_at"]),
                    int(anchor["task_id"]),
                )
            else:
                cursor_where = " WHERE task_id<?"
                cursor_args = [btid]
        if cursor_tuple is not None:
            ar, ad, au, atid = cursor_tuple
            cursor_where = (
                " WHERE (sort_rank > ? "
                "OR (sort_rank = ? AND sort_due > ?) "
                "OR (sort_rank = ? AND sort_due = ? AND updated_at < ?) "
                "OR (sort_rank = ? AND sort_due = ? AND updated_at = ? AND task_id < ?))"
            )
            cursor_args = [ar, ar, ad, ar, ad, au, ar, ad, au, atid]

    where = " WHERE " + " AND ".join(clauses)
    raw_rows = db.execute(
        f"WITH ranked AS ("
        f"  SELECT t.*, a.name AS assignee_name, c.name AS creator_name, "
        f"  d.name AS completed_by_name, p.name AS patient_name, "
        f"  ({rank_expr}) AS sort_rank, {sort_due_expr} AS sort_due "
        f"  FROM tenant_tasks t "
        f"  LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        f"  JOIN staff c ON c.staff_id=t.created_by "
        f"  LEFT JOIN staff d ON d.staff_id=t.completed_by "
        f"  LEFT JOIN patients p ON p.patient_id=t.patient_id "
        f"  {where}"
        f") SELECT * FROM ranked{cursor_where} "
        f"ORDER BY sort_rank ASC, sort_due ASC, updated_at DESC, task_id DESC LIMIT ?",
        (*rank_args, *args, *cursor_args, limit + 1),
    ).fetchall()
    has_more = len(raw_rows) > limit
    page_raw = raw_rows[:limit]
    next_cursor = None
    if has_more and page_raw:
        last_r = page_raw[-1]
        next_cursor = (
            f"{int(last_r['sort_rank'])}:{last_r['sort_due']}:"
            f"{repr(float(last_r['updated_at']))}:{int(last_r['task_id'])}:"
            f"{today}t{now_hhmm.replace(':', '')}"
        )
    clean_rows = [
        {k: r[k] for k in r.keys() if k not in ("sort_rank", "sort_due")}
        for r in page_raw
    ]

    return {
        "today": today,
        "counts": counts,
        "bulk_limit": MAX_BULK_ITEMS,
        "next_before": next_cursor,
        "items": _hydrate(
            db, clean_rows, actor=actor, today=today, now_hhmm=now_hhmm, allowed_projects=allowed_projects),
    }
