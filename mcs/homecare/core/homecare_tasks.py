"""テナント内タスク割り当て: 担当・期限・優先度・状態管理・経過コメント・通知自動発火。"""
from __future__ import annotations

import time

import homecare_notifications as notifications
import homecare_records as records
from homecare_store import Conflict, audit, transaction
from homecare_visits import site_today

STATUSES = ("open", "in_progress", "done", "cancelled")
PRIORITIES = ("low", "normal", "high", "urgent")
CREATE_FIELDS = (
    "title", "detail", "priority", "assignee_staff_id",
    "patient_id", "project_id", "mcs_message_id", "visit_id",
    "due_date", "due_time",
)
UPDATE_FIELDS = (
    "title", "detail", "status", "priority", "assignee_staff_id",
    "due_date", "due_time", "completion_note", "version",
)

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


def _positive_or_none(values, bad, field):
    val = values.get(field)
    if val in (None, ""):
        return None
    if type(val) is not int or val <= 0:
        bad.append(field)
        return None
    return val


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


def _hydrate(db, rows, *, today, include_comments=False):
    if not rows:
        return []
    task_ids = [r["task_id"] for r in rows]
    marks = ",".join("?" for _ in task_ids)
    comment_counts = dict(db.execute(
        f"SELECT task_id, COUNT(*) FROM tenant_task_comments WHERE task_id IN ({marks}) GROUP BY task_id",
        tuple(task_ids),
    ))
    comments_map = {}
    if include_comments:
        for row in db.execute(
            f"SELECT c.*, s.name AS author_name FROM tenant_task_comments c "
            f"JOIN staff s ON s.staff_id=c.author_staff_id "
            f"WHERE c.task_id IN ({marks}) ORDER BY c.comment_id ASC",
            tuple(task_ids),
        ):
            comments_map.setdefault(row["task_id"], []).append(dict(row))

    out = []
    for r in rows:
        tid = r["task_id"]
        active = r["status"] in ("open", "in_progress")
        overdue = bool(active and r["due_date"] and r["due_date"] < today)
        due_today = bool(active and r["due_date"] and r["due_date"] == today)
        item = {
            **dict(r),
            "overdue": overdue,
            "due_today": due_today,
            "comment_count": int(comment_counts.get(tid, 0)),
        }
        if include_comments:
            item["comments"] = comments_map.get(tid, [])
        out.append(item)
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


def create_tx(db, values, *, actor, allowed_projects=None):
    """Create a task assignment and notify the assignee (or tenant for urgent unassigned tasks)."""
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
    assignee = _positive_or_none(values, bad, "assignee_staff_id")
    patient_id = _positive_or_none(values, bad, "patient_id")
    project_id = _positive_or_none(values, bad, "project_id")
    mcs_message_id = _positive_or_none(values, bad, "mcs_message_id")
    visit_id = _positive_or_none(values, bad, "visit_id")
    due_date, due_time = _check_due(values, bad)

    if mcs_message_id is not None and project_id is None:
        bad.append("project_id")
    if assignee is not None and db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone() is None:
        bad.append("assignee_staff_id")
    if patient_id is not None and db.execute(
            "SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        bad.append("patient_id")
    if visit_id is not None and db.execute(
            "SELECT 1 FROM visits WHERE visit_id=?", (visit_id,)).fetchone() is None:
        bad.append("visit_id")
    if project_id is not None and allowed_projects is not None and project_id not in allowed_projects:
        raise ValueError("project_not_allowed")
    if bad:
        raise records.InvalidFields(bad)

    now = time.time()
    cursor = db.execute(
        "INSERT INTO tenant_tasks("
        "title, detail, status, priority, assignee_staff_id, created_by, "
        "patient_id, project_id, mcs_message_id, visit_id, due_date, due_time, "
        "version, created_at, updated_at) "
        "VALUES(?,?,'open',?,?,?,?,?,?,?,?,?,1,?,?)",
        (title, detail, priority, assignee, actor,
         patient_id, project_id, mcs_message_id, visit_id, due_date, due_time, now, now),
    )
    task_id = cursor.lastrowid
    audit(db, actor, "tenant_task.create", task_id, None, {
        "title": title, "priority": priority, "assignee_staff_id": assignee,
        "patient_id": patient_id, "project_id": project_id, "due_date": due_date,
    })

    row = _fetch_row(db, task_id)
    prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
    due_note = f"期限: {due_date}{' ' + due_time if due_time else ''} / " if due_date else ""
    severity = "urgent" if priority == "urgent" else ("important" if priority == "high" else "normal")
    if assignee is not None and assignee != actor:
        notifications.emit_tx(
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
            notifications.emit_tx(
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
    return _hydrate(db, [row], today=site_today(), include_comments=True)[0]


def create(db, values, *, actor, allowed_projects=None):
    """Create a task assignment."""
    with transaction(db):
        return create_tx(db, values, actor=actor, allowed_projects=allowed_projects)


def update_tx(db, task_id, values, *, actor):
    """Update a task's status, assignee, priority, due date, or details with version check."""
    if not db.in_transaction:
        raise RuntimeError("task write outside transaction")
    records.require_actor(db, actor)
    if type(task_id) is not int or task_id <= 0:
        raise records.InvalidFields(["task_id"])
    if not isinstance(values, dict) or records.unknown_fields(values, UPDATE_FIELDS):
        raise records.InvalidFields(["values"])
    before = db.execute("SELECT * FROM tenant_tasks WHERE task_id=?", (task_id,)).fetchone()
    if before is None:
        raise ValueError("not_found")
    version = values.get("version")
    if type(version) is not int:
        raise records.InvalidFields(["version"])
    if before["version"] != version:
        raise Conflict("version_conflict")

    bad = []
    title = records.text_field(values, bad, "title", 160, required=True) if "title" in values else before["title"]
    detail = records.text_field(values, bad, "detail", 2000) if "detail" in values else before["detail"]
    status = values.get("status", before["status"])
    if status not in STATUSES:
        bad.append("status")
    priority = values.get("priority", before["priority"])
    if priority not in PRIORITIES:
        bad.append("priority")
    if "assignee_staff_id" in values:
        assignee = _positive_or_none(values, bad, "assignee_staff_id")
        if assignee is not None and assignee != before["assignee_staff_id"] and db.execute(
                "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (assignee,)).fetchone() is None:
            bad.append("assignee_staff_id")
    else:
        assignee = before["assignee_staff_id"]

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
    db.execute(
        "UPDATE tenant_tasks SET title=?, detail=?, status=?, priority=?, assignee_staff_id=?, "
        "due_date=?, due_time=?, completed_at=?, completed_by=?, completion_note=?, "
        "version=?, updated_at=? WHERE task_id=?",
        (title, detail, status, priority, assignee, due_date, due_time,
         completed_at, completed_by, completion_note, next_version, now, task_id),
    )
    audit(db, actor, "tenant_task.update", task_id,
          {"status": before["status"], "priority": before["priority"],
           "assignee_staff_id": before["assignee_staff_id"], "due_date": before["due_date"]},
          {"status": status, "priority": priority,
           "assignee_staff_id": assignee, "due_date": due_date})

    # Mark actor's own task notifications read when actor updates the task
    db.execute(
        "UPDATE staff_notifications SET read_at=COALESCE(read_at, ?) "
        "WHERE recipient_staff_id=? AND entity_type='tenant_task' AND entity_id=?",
        (now, actor, task_id),
    )

    row = _fetch_row(db, task_id)
    actor_name = db.execute("SELECT name FROM staff WHERE staff_id=?", (actor,)).fetchone()["name"]
    prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
    severity = "urgent" if priority == "urgent" else ("important" if priority == "high" else "normal")

    # 1. Reassigned to a different active staff member
    if assignee is not None and assignee != before["assignee_staff_id"] and assignee != actor:
        notifications.emit_tx(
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

    # 2. Completed -> notify creator
    if status == "done" and before["status"] != "done" and row["created_by"] != actor:
        note_part = f" / メモ: {completion_note}" if completion_note else ""
        notifications.emit_tx(
            db,
            recipients=[row["created_by"]],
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
    # 3. Other status/priority/due changes -> notify stakeholders (excluding actor and already-notified new assignee)
    elif (status != before["status"] or priority != before["priority"] or due_date != before["due_date"]):
        stakeholders = [
            sid for sid in (assignee, row["created_by"])
            if sid is not None and sid != actor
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

    return _hydrate(db, [row], today=site_today(), include_comments=True)[0]


def update(db, task_id, values, *, actor):
    """Update a task."""
    with transaction(db):
        return update_tx(db, task_id, values, actor=actor)


def comment_tx(db, task_id, body, *, actor):
    """Add a progress comment to a task and notify stakeholders."""
    if not db.in_transaction:
        raise RuntimeError("task write outside transaction")
    records.require_actor(db, actor)
    if type(task_id) is not int or task_id <= 0:
        raise records.InvalidFields(["task_id"])
    bad = []
    clean_body = records.text_field({"body": body}, bad, "body", 1000, required=True)
    if bad:
        raise records.InvalidFields(bad)
    row = _fetch_row(db, task_id)
    if row is None:
        raise ValueError("not_found")
    now = time.time()
    cursor = db.execute(
        "INSERT INTO tenant_task_comments(task_id, author_staff_id, body, created_at) VALUES(?,?,?,?)",
        (task_id, actor, clean_body, now),
    )
    comment_id = cursor.lastrowid
    db.execute("UPDATE tenant_tasks SET updated_at=? WHERE task_id=?", (now, task_id))
    audit(db, actor, "tenant_task.comment", task_id, None, {"comment_id": comment_id})

    prior_commenters = [r["author_staff_id"] for r in db.execute(
        "SELECT DISTINCT author_staff_id FROM tenant_task_comments WHERE task_id=?", (task_id,))]
    stakeholders = [sid for sid in [row["assignee_staff_id"], row["created_by"], *prior_commenters]
                    if sid is not None and sid != actor]
    if stakeholders:
        actor_name = db.execute("SELECT name FROM staff WHERE staff_id=?", (actor,)).fetchone()["name"]
        prefix = f"【{row['patient_name']}】" if row["patient_name"] else ""
        notifications.emit_tx(
            db,
            recipients=stakeholders,
            category="task_updated",
            severity="normal",
            title=f"タスクコメント: {prefix}{row['title']}",
            summary=f"{actor_name}: {clean_body}",
            entity_type="tenant_task",
            entity_id=task_id,
            patient_id=row["patient_id"],
            project_id=row["project_id"],
            mcs_message_id=row["mcs_message_id"],
            actor_staff_id=actor,
            dedupe_key=f"task_comment:{task_id}:{comment_id}",
            created_at=now,
        )
    author_name = db.execute("SELECT name FROM staff WHERE staff_id=?", (actor,)).fetchone()["name"]
    return {"comment_id": comment_id, "task_id": task_id, "author_staff_id": actor,
            "author_name": author_name, "body": clean_body, "created_at": now}


def comment(db, task_id, body, *, actor):
    """Add a comment to a task."""
    with transaction(db):
        return comment_tx(db, task_id, body, actor=actor)


def detail(db, task_id, *, actor):
    """Fetch one task with all comments."""
    records.require_actor(db, actor)
    row = _fetch_row(db, task_id)
    if row is None:
        raise ValueError("not_found")
    return _hydrate(db, [row], today=site_today(), include_comments=True)[0]


def listing(
    db,
    *,
    actor,
    view="mine",
    status="active",
    patient_id=None,
    project_id=None,
    query="",
    limit=60,
    today=None,
):
    """List tenant tasks matching filters along with summary counts."""
    records.require_actor(db, actor)
    today = today or site_today()
    limit = max(1, min(int(limit or 60), 100))
    if view not in ("mine", "created", "unassigned", "overdue", "all"):
        raise ValueError("bad_request")
    if status not in ("active", "open", "in_progress", "done", "cancelled", "all"):
        raise ValueError("bad_request")

    clauses = []
    args = []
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
        clauses.append("t.status IN ('open', 'in_progress') AND t.due_date IS NOT NULL AND t.due_date<?")
        args.append(today)

    if patient_id is not None:
        clauses.append("t.patient_id=?")
        args.append(int(patient_id))
    if project_id is not None:
        clauses.append("t.project_id=?")
        args.append(int(project_id))
    q = str(query or "").strip()
    if q:
        like = f"%{q}%"
        clauses.append("(t.title LIKE ? OR t.detail LIKE ? OR COALESCE(p.name, '') LIKE ?)")
        args.extend([like, like, like])

    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = db.execute(
        f"SELECT t.*, a.name AS assignee_name, c.name AS creator_name, "
        f"d.name AS completed_by_name, p.name AS patient_name "
        f"FROM tenant_tasks t "
        f"LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        f"JOIN staff c ON c.staff_id=t.created_by "
        f"LEFT JOIN staff d ON d.staff_id=t.completed_by "
        f"LEFT JOIN patients p ON p.patient_id=t.patient_id "
        f"{where} "
        f"ORDER BY CASE WHEN t.status IN ('open','in_progress') AND t.due_date IS NOT NULL AND t.due_date<? THEN 0 "
        f"              WHEN t.status IN ('open','in_progress') AND t.due_date=? THEN 1 "
        f"              WHEN t.status IN ('open','in_progress') AND t.priority='urgent' THEN 2 "
        f"              WHEN t.status IN ('open','in_progress') AND t.priority='high' THEN 3 "
        f"              WHEN t.status IN ('open','in_progress') THEN 4 ELSE 5 END, "
        f"COALESCE(t.due_date, '9999-12-31'), t.updated_at DESC, t.task_id DESC LIMIT ?",
        (*args, today, today, limit),
    ).fetchall()

    counts = {
        "mine_open": db.execute(
            "SELECT COUNT(*) FROM tenant_tasks WHERE status IN ('open','in_progress') AND assignee_staff_id=?",
            (actor,)).fetchone()[0],
        "unassigned_open": db.execute(
            "SELECT COUNT(*) FROM tenant_tasks WHERE status IN ('open','in_progress') AND assignee_staff_id IS NULL"
        ).fetchone()[0],
        "overdue": db.execute(
            "SELECT COUNT(*) FROM tenant_tasks WHERE status IN ('open','in_progress') AND due_date IS NOT NULL AND due_date<?",
            (today,)).fetchone()[0],
        "due_today": db.execute(
            "SELECT COUNT(*) FROM tenant_tasks WHERE status IN ('open','in_progress') AND due_date=?",
            (today,)).fetchone()[0],
        "total_open": db.execute(
            "SELECT COUNT(*) FROM tenant_tasks WHERE status IN ('open','in_progress')"
        ).fetchone()[0],
    }
    return {
        "today": today,
        "counts": counts,
        "items": _hydrate(db, rows, today=today, include_comments=True),
    }
