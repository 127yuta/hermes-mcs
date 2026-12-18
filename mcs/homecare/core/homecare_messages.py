"""テナント内メッセージ: 全体・患者・個別連絡、@氏名/@当番/@全員メンション、リアクションスタンプ、編集、解決状態、しおり。"""
from __future__ import annotations

import math
import time

import homecare_notifications as notifications
import homecare_records as records
from homecare_store import Conflict, audit, transaction

CHANNELS = ("general", "patient", "direct")
PRIORITIES = ("normal", "important", "urgent")
REACTIONS = ("understood", "checked", "thanks", "working", "consult")
REACTION_LABELS = {
    "understood": "承知",
    "checked": "確認",
    "thanks": "感謝",
    "working": "対応中",
    "consult": "要相談",
}

CREATE_FIELDS = (
    "channel", "patient_id", "project_id", "mcs_message_id",
    "parent_id", "title", "body", "priority", "pinned",
    "needs_resolution", "mentions",
)
UPDATE_FIELDS = ("title", "body", "priority", "needs_resolution", "version")


def _positive_or_none(values, bad, field):
    val = values.get(field)
    if val in (None, ""):
        return None
    if type(val) is not int or val <= 0:
        bad.append(field)
        return None
    return val


def _clean_mentions(db, raw, bad):
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or len(raw) > 50:
        bad.append("mentions")
        return []
    ids = []
    for item in raw:
        if type(item) is not int or item <= 0:
            bad.append("mentions")
            return []
        if item not in ids:
            ids.append(item)
    if ids:
        marks = ",".join("?" for _ in ids)
        found = {row["staff_id"] for row in db.execute(
            f"SELECT staff_id FROM staff WHERE active=1 AND staff_id IN ({marks})", tuple(ids))}
        if len(found) != len(ids):
            bad.append("mentions")
            return []
    return ids


def _can_see_message(db, row, actor, allowed_projects=None):
    if "archived_at" in row.keys() and row["archived_at"] is not None:
        return False
    if row["project_id"] is not None and allowed_projects is not None and row["project_id"] not in allowed_projects:
        return False
    parent_row = None
    if row["parent_id"] is not None:
        parent_row = db.execute(
            "SELECT author_staff_id, archived_at, project_id FROM tenant_messages WHERE message_id=?",
            (row["parent_id"],),
        ).fetchone()
        if parent_row is None or parent_row["archived_at"] is not None:
            return False
        if (parent_row["project_id"] is not None and allowed_projects is not None
                and parent_row["project_id"] not in allowed_projects):
            return False
    if row["channel"] != "direct":
        return True
    if row["parent_id"] is None:
        if row["author_staff_id"] == actor:
            return True
        target_id = row["message_id"]
    else:
        if parent_row is not None and parent_row["author_staff_id"] == actor:
            return True
        target_id = row["parent_id"]
    return db.execute(
        "SELECT 1 FROM tenant_message_mentions WHERE message_id=? AND staff_id=?",
        (target_id, actor),
    ).fetchone() is not None


def _reaction_summaries(db, msg_ids, actor):
    """Read only reactions for already visibility-checked messages, in catalog order."""
    marks = ",".join("?" for _ in msg_ids)
    grouped = {}
    for row in db.execute(
        "SELECT mr.message_id, mr.reaction, mr.staff_id, s.name FROM tenant_message_reactions mr "
        f"JOIN staff s ON s.staff_id=mr.staff_id WHERE mr.message_id IN ({marks}) ORDER BY mr.created_at ASC",
        tuple(msg_ids),
    ):
        grouped.setdefault(row["message_id"], {}).setdefault(row["reaction"], []).append(
            (row["staff_id"], row["name"]))
    result = {}
    for mid, reactions in grouped.items():
        result[mid] = []
        for kind in REACTIONS:
            entries = reactions.get(kind)
            if entries:
                result[mid].append({
                    "kind": kind,
                    "label": REACTION_LABELS[kind],
                    "count": len(entries),
                    "mine": any(sid == actor for sid, _ in entries),
                    "actors": [name for _, name in entries],
                })
    return result


def _hydrate(db, rows, *, actor, include_replies=False, allowed_projects=None):
    if not rows:
        return []
    msg_ids = [r["message_id"] for r in rows]
    marks = ",".join("?" for _ in msg_ids)

    mentions_map = {}
    for row in db.execute(
        f"SELECT mm.message_id, mm.staff_id, s.name FROM tenant_message_mentions mm "
        f"JOIN staff s ON s.staff_id=mm.staff_id WHERE mm.message_id IN ({marks}) ORDER BY mm.staff_id",
        tuple(msg_ids),
    ):
        mentions_map.setdefault(row["message_id"], []).append(
            {"staff_id": row["staff_id"], "name": row["name"]})

    acks_map = {}
    for row in db.execute(
        f"SELECT a.message_id, a.staff_id, a.acked_at, a.note, s.name FROM tenant_message_acks a "
        f"JOIN staff s ON s.staff_id=a.staff_id WHERE a.message_id IN ({marks}) ORDER BY a.acked_at DESC",
        tuple(msg_ids),
    ):
        acks_map.setdefault(row["message_id"], []).append(
            {"staff_id": row["staff_id"], "name": row["name"],
             "acked_at": row["acked_at"], "note": row["note"]})

    reactions = _reaction_summaries(db, msg_ids, actor)

    # Tasks linked from these messages (filtered by project scope)
    linked_tasks_map = {}
    t_scope_sql, t_scope_args = notifications.project_scope_sql("t.project_id", allowed_projects)
    for row in db.execute(
        f"SELECT t.task_id, t.source_message_id, t.title, t.status, a.name AS assignee_name "
        f"FROM tenant_tasks t LEFT JOIN staff a ON a.staff_id=t.assignee_staff_id "
        f"WHERE t.source_message_id IN ({marks}) AND {t_scope_sql} ORDER BY t.task_id ASC",
        (*msg_ids, *t_scope_args),
    ):
        linked_tasks_map.setdefault(row["source_message_id"], []).append({
            "task_id": row["task_id"],
            "title": row["title"],
            "status": row["status"],
            "assignee_name": row["assignee_name"],
        })

    reply_counts = dict(db.execute(
        f"SELECT parent_id, COUNT(*) FROM tenant_messages "
        f"WHERE archived_at IS NULL AND parent_id IN ({marks}) GROUP BY parent_id",
        tuple(msg_ids),
    ))
    reply_mentioned_roots = {
        row[0] for row in db.execute(
            f"SELECT DISTINCT rm.parent_id FROM tenant_messages rm "
            f"JOIN tenant_message_mentions rmm ON rmm.message_id=rm.message_id "
            f"WHERE rm.archived_at IS NULL AND rm.parent_id IN ({marks}) AND rmm.staff_id=?",
            (*msg_ids, actor),
        )
    }

    saved = notifications.bookmarked_ids(db, actor, "message", msg_ids)

    resolver_ids = {r["resolved_by"] for r in rows if r["resolved_by"] is not None}
    resolver_names = {}
    if resolver_ids:
        rmarks = ",".join("?" for _ in resolver_ids)
        resolver_names = dict(db.execute(
            f"SELECT staff_id, name FROM staff WHERE staff_id IN ({rmarks})", tuple(resolver_ids)))

    replies_map = {}
    if include_replies:
        reply_rows = db.execute(
            f"SELECT m.*, s.name AS author_name, p.name AS patient_name "
            f"FROM tenant_messages m "
            f"JOIN staff s ON s.staff_id=m.author_staff_id "
            f"LEFT JOIN patients p ON p.patient_id=m.patient_id "
            f"WHERE m.archived_at IS NULL AND m.parent_id IN ({marks}) "
            f"ORDER BY m.created_at ASC, m.message_id ASC",
            tuple(msg_ids),
        ).fetchall()
        hydrated_replies = _hydrate(
            db, reply_rows, actor=actor, include_replies=False, allowed_projects=allowed_projects)
        for rep in hydrated_replies:
            replies_map.setdefault(rep["parent_id"], []).append(rep)

    out = []
    for r in rows:
        mid = r["message_id"]
        acks = acks_map.get(mid, [])
        mentions = mentions_map.get(mid, [])
        item = {
            **dict(r),
            "pinned": bool(r["pinned"]),
            "needs_resolution": bool(r["needs_resolution"]),
            "resolved": r["resolved_at"] is not None,
            "resolved_by_name": resolver_names.get(r["resolved_by"]) if r["resolved_by"] else None,
            "bookmarked": mid in saved,
            "mentions": mentions,
            "acks": acks,
            "ack_count": len(acks),
            "acked_by_me": any(a["staff_id"] == actor for a in acks),
            "mentioned_me": any(m["staff_id"] == actor for m in mentions) or mid in reply_mentioned_roots,
            "reactions": reactions.get(mid, []),
            "linked_tasks": linked_tasks_map.get(mid, []),
            "reply_count": int(reply_counts.get(mid, 0)),
        }
        if include_replies:
            item["replies"] = replies_map.get(mid, [])
        out.append(item)
    return out


def create_tx(db, values, *, actor, allowed_projects=None):
    """Create a tenant message (or thread reply), parse @mentions, cross-fill patient links, and notify."""
    if not db.in_transaction:
        raise RuntimeError("message write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict) or records.unknown_fields(values, CREATE_FIELDS):
        raise records.InvalidFields(["values"])

    bad = []
    parent_id = _positive_or_none(values, bad, "parent_id")
    parent = None
    if parent_id is not None:
        parent = db.execute(
            "SELECT * FROM tenant_messages WHERE message_id=? AND archived_at IS NULL",
            (parent_id,),
        ).fetchone()
        if parent is None:
            raise ValueError("not_found")
        if parent["parent_id"] is not None:
            bad.append("parent_id")
        elif not _can_see_message(db, parent, actor, allowed_projects=allowed_projects):
            raise ValueError("not_found")

    if parent is not None:
        channel = parent["channel"]
        patient_id = parent["patient_id"]
        project_id = parent["project_id"]
        mcs_message_id = parent["mcs_message_id"]
        title = ""
        priority = "normal"
        pinned = False
        needs_resolution = False
    else:
        channel = values.get("channel", "general")
        if channel not in CHANNELS:
            bad.append("channel")
        patient_id = _positive_or_none(values, bad, "patient_id")
        project_id = _positive_or_none(values, bad, "project_id")
        mcs_message_id = _positive_or_none(values, bad, "mcs_message_id")
        if mcs_message_id is not None and project_id is None:
            bad.append("project_id")
        if patient_id is not None and db.execute(
                "SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
            bad.append("patient_id")
        if "patient_id" not in bad and "project_id" not in bad:
            patient_id, project_id = notifications.resolve_patient_and_project(
                db, patient_id, project_id, allowed_projects=allowed_projects)
        if channel == "patient" and patient_id is None and project_id is None:
            bad.append("patient_id")
        title = records.text_field(values, bad, "title", 120)
        priority = values.get("priority", "normal")
        if priority not in PRIORITIES:
            bad.append("priority")
        pinned = values.get("pinned", False)
        if type(pinned) is not bool:
            bad.append("pinned")
        needs_resolution = values.get("needs_resolution", False)
        if type(needs_resolution) is not bool:
            bad.append("needs_resolution")

    body = records.text_field(values, bad, "body", 2000, required=True)
    explicit_mentions = _clean_mentions(db, values.get("mentions"), bad)
    explicit_set = set(explicit_mentions)
    now = time.time()
    src = notifications.resolve_text_mention_sources(db, body, now=now) if body else {
        "ordered": [], "via_name": set(), "via_duty": set(), "via_all": set(),
    }
    via_name_set = set(src["via_name"])
    via_duty_set = set(src["via_duty"])
    via_all_set = set(src["via_all"])
    mentions = list(dict.fromkeys([*explicit_mentions, *src["ordered"]]))
    if parent is not None and channel == "direct":
        # Direct replies cannot silently pull non-participants (e.g. a newly rotated @当番) into a private thread.
        allowed_participants = {parent["author_staff_id"]} | {
            r["staff_id"] for r in db.execute(
                "SELECT staff_id FROM tenant_message_mentions WHERE message_id=?", (parent_id,))
        }
        mentions = [sid for sid in mentions if sid in allowed_participants]
        explicit_set &= allowed_participants
        via_name_set &= allowed_participants
        via_duty_set &= allowed_participants
        via_all_set &= allowed_participants

    if parent is None and channel == "direct":
        other_mentions = [sid for sid in mentions if sid != actor]
        if not other_mentions:
            bad.append("mentions")
    if bad:
        raise records.InvalidFields(bad)

    cursor = db.execute(
        "INSERT INTO tenant_messages("
        "channel, patient_id, project_id, mcs_message_id, parent_id, title, body, "
        "priority, pinned, needs_resolution, author_staff_id, version, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
        (channel, patient_id, project_id, mcs_message_id, parent_id, title, body,
         priority, int(pinned), int(needs_resolution), actor, now, now),
    )
    message_id = cursor.lastrowid
    for sid in mentions:
        db.execute(
            "INSERT OR IGNORE INTO tenant_message_mentions("
            "message_id, staff_id, explicit, via_name, via_duty, via_all) VALUES(?,?,?,?,?,?)",
            (
                message_id,
                sid,
                1 if sid in explicit_set else 0,
                1 if sid in via_name_set else 0,
                1 if sid in via_duty_set else 0,
                1 if sid in via_all_set else 0,
            ),
        )
    if parent_id is not None:
        db.execute("UPDATE tenant_messages SET updated_at=? WHERE message_id=?", (now, parent_id))

    audit(db, actor, "tenant_message.create", message_id, None, {
        "channel": channel, "patient_id": patient_id, "project_id": project_id,
        "parent_id": parent_id, "priority": priority, "pinned": bool(pinned),
        "needs_resolution": bool(needs_resolution), "mentions": mentions,
    })

    author_name = db.execute("SELECT name FROM staff WHERE staff_id=?", (actor,)).fetchone()["name"]
    patient_name = None
    if patient_id is not None:
        prow = db.execute("SELECT name FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
        patient_name = prow["name"] if prow else None
    heading = title or (parent["title"] if parent is not None and parent["title"] else "")
    notif_title, notif_summary = notifications.message_preview(
        heading, body, author_name=author_name, patient_name=patient_name,
        channel=channel, needs_resolution=needs_resolution)
    if parent_id is not None:
        notif_title = f"返信: {notif_title}"
    severity = "urgent" if priority == "urgent" else ("important" if (priority == "important" or needs_resolution) else "normal")
    target_entity_id = parent_id if parent_id is not None else message_id

    if parent is not None:
        parent_mentions = [r["staff_id"] for r in db.execute(
            "SELECT staff_id FROM tenant_message_mentions WHERE message_id=?", (parent_id,))]
        thread_authors = [r["author_staff_id"] for r in db.execute(
            "SELECT DISTINCT author_staff_id FROM tenant_messages WHERE parent_id=? AND archived_at IS NULL",
            (parent_id,))]
        allowed_direct = {parent["author_staff_id"], *parent_mentions} if channel == "direct" else None
        direct_targets = [
            sid for sid in mentions
            if sid != actor and (allowed_direct is None or sid in allowed_direct)
        ]
        thread_targets = [
            sid for sid in dict.fromkeys([parent["author_staff_id"], *parent_mentions, *thread_authors])
            if sid != actor and sid not in direct_targets
            and (allowed_direct is None or sid in allowed_direct)
        ]
        if direct_targets:
            notifications.emit_tx(
                db,
                recipients=direct_targets,
                category="mention",
                severity="important" if severity == "normal" else severity,
                title=notif_title,
                summary=notif_summary,
                entity_type="tenant_message",
                entity_id=target_entity_id,
                patient_id=patient_id,
                project_id=project_id,
                mcs_message_id=mcs_message_id,
                actor_staff_id=actor,
                dedupe_key=f"tmsg_reply:{message_id}:mention",
                created_at=now,
            )
        if thread_targets:
            notifications.emit_tx(
                db,
                recipients=thread_targets,
                category="mention" if channel == "direct" else "message",
                severity=severity,
                title=notif_title,
                summary=notif_summary,
                entity_type="tenant_message",
                entity_id=target_entity_id,
                patient_id=patient_id,
                project_id=project_id,
                mcs_message_id=mcs_message_id,
                actor_staff_id=actor,
                dedupe_key=f"tmsg_reply:{message_id}:thread",
                created_at=now,
            )
    else:
        mention_targets = [sid for sid in mentions if sid != actor]
        if mention_targets:
            notifications.emit_tx(
                db,
                recipients=mention_targets,
                category="mention",
                severity="urgent" if priority == "urgent" else "important",
                title=notif_title,
                summary=notif_summary,
                entity_type="tenant_message",
                entity_id=message_id,
                patient_id=patient_id,
                project_id=project_id,
                mcs_message_id=mcs_message_id,
                actor_staff_id=actor,
                dedupe_key=f"tmsg:{message_id}:mention",
                created_at=now,
            )
        if channel != "direct":
            others = [sid for sid in notifications.active_staff_ids(db)
                      if sid != actor and sid not in mention_targets]
            if others:
                notifications.emit_tx(
                    db,
                    recipients=others,
                    category="message",
                    severity=severity,
                    title=notif_title,
                    summary=notif_summary,
                    entity_type="tenant_message",
                    entity_id=message_id,
                    patient_id=patient_id,
                    project_id=project_id,
                    mcs_message_id=mcs_message_id,
                    actor_staff_id=actor,
                    dedupe_key=f"tmsg:{message_id}:broadcast",
                    created_at=now,
                )

    row = db.execute(
        "SELECT m.*, s.name AS author_name, p.name AS patient_name "
        "FROM tenant_messages m JOIN staff s ON s.staff_id=m.author_staff_id "
        "LEFT JOIN patients p ON p.patient_id=m.patient_id WHERE m.message_id=?",
        (message_id,),
    ).fetchone()
    return _hydrate(db, [row], actor=actor, include_replies=False, allowed_projects=allowed_projects)[0]


def create(db, values, *, actor, allowed_projects=None):
    """Create a tenant message inside a transaction."""
    with transaction(db):
        return create_tx(db, values, actor=actor, allowed_projects=allowed_projects)


def update_tx(db, message_id, values, *, actor, allowed_projects=None):
    """Edit an existing message (author only) with optimistic version check and new-@mention detection."""
    if not db.in_transaction:
        raise RuntimeError("message write outside transaction")
    records.require_actor(db, actor)
    if type(message_id) is not int or message_id <= 0:
        raise records.InvalidFields(["message_id"])
    if not isinstance(values, dict) or records.unknown_fields(values, UPDATE_FIELDS):
        raise records.InvalidFields(["values"])
    before = db.execute(
        "SELECT * FROM tenant_messages WHERE message_id=? AND archived_at IS NULL",
        (message_id,),
    ).fetchone()
    if before is None or not _can_see_message(db, before, actor, allowed_projects=allowed_projects):
        raise ValueError("not_found")
    if before["author_staff_id"] != actor:
        raise ValueError("admin_required")
    version = values.get("version")
    if type(version) is not int:
        raise records.InvalidFields(["version"])
    if before["version"] != version:
        raise Conflict("version_conflict")

    bad = []
    body = records.text_field(values, bad, "body", 2000, required=True) if "body" in values else before["body"]
    if before["parent_id"] is not None:
        title = ""
        priority = "normal"
        needs_resolution = False
    else:
        title = records.text_field(values, bad, "title", 120) if "title" in values else before["title"]
        priority = values.get("priority", before["priority"])
        if priority not in PRIORITIES:
            bad.append("priority")
        needs_resolution = (values["needs_resolution"] if "needs_resolution" in values
                            else bool(before["needs_resolution"]))
        if type(needs_resolution) is not bool:
            bad.append("needs_resolution")
    if bad:
        raise records.InvalidFields(bad)

    now = time.time()
    next_version = version + 1
    existing_rows = {
        r["staff_id"]: {
            "explicit": bool(r["explicit"]),
            "via_name": bool(r["via_name"]),
            "via_duty": bool(r["via_duty"]),
            "via_all": bool(r["via_all"]),
        }
        for r in db.execute(
            "SELECT staff_id, explicit, via_name, via_duty, via_all "
            "FROM tenant_message_mentions WHERE message_id=?",
            (message_id,),
        )
    }
    existing_mentions = set(existing_rows)
    body_changed = body != before["body"]
    if not body_changed:
        desired = set(existing_mentions)
        newly_added = []
        next_explicit = {sid for sid, info in existing_rows.items() if info["explicit"]}
        next_name = {sid for sid, info in existing_rows.items() if info["via_name"]}
        next_duty = {sid for sid, info in existing_rows.items() if info["via_duty"]}
        next_all = {sid for sid, info in existing_rows.items() if info["via_all"]}
    else:
        old_tokens = set(notifications.parse_text_mention_tokens(db, before["body"] or "", previous=True))
        # Explicit migration/fallback handling for legacy rows that lack per-source flags (all 0):
        # reconstruct sources conservatively from the previous body so @全員 removal never leaves non-duty viewers.
        created_duty_cache = None
        for sid, info in existing_rows.items():
            if not (info["explicit"] or info["via_name"] or info["via_duty"] or info["via_all"]):
                if ("staff", sid) in old_tokens:
                    info["via_name"] = True
                if ("all", None) in old_tokens:
                    info["via_all"] = True
                if ("duty", None) in old_tokens:
                    if ("all", None) not in old_tokens and not info["via_name"]:
                        info["via_duty"] = True
                    else:
                        if created_duty_cache is None:
                            created_duty_cache = set(
                                notifications.current_duty_staff_ids(db, now=before["created_at"]))
                        if sid in created_duty_cache:
                            info["via_duty"] = True

        new_src = notifications.resolve_text_mention_sources(db, body, now=now)
        next_explicit = {sid for sid, info in existing_rows.items() if info["explicit"]}
        next_name = set(new_src["via_name"])
        if not new_src["has_duty"]:
            next_duty = set()
        elif ("duty", None) in old_tokens:
            next_duty = {sid for sid, info in existing_rows.items() if info["via_duty"]}
        else:
            next_duty = set(new_src["via_duty"])

        if not new_src["has_all"]:
            next_all = set()
        elif ("all", None) in old_tokens:
            next_all = {sid for sid, info in existing_rows.items() if info["via_all"]} | set(new_src["via_all"])
        else:
            next_all = set(new_src["via_all"])

        if before["parent_id"] is not None and before["channel"] == "direct":
            parent_row = db.execute(
                "SELECT author_staff_id FROM tenant_messages WHERE message_id=?", (before["parent_id"],)).fetchone()
            allowed_participants = ({parent_row["author_staff_id"]} if parent_row else set()) | {
                r["staff_id"] for r in db.execute(
                    "SELECT staff_id FROM tenant_message_mentions WHERE message_id=?", (before["parent_id"],))
            }
            next_explicit &= allowed_participants
            next_name &= allowed_participants
            next_duty &= allowed_participants
            next_all &= allowed_participants

        desired = next_explicit | next_name | next_duty | next_all
        newly_added = [sid for sid in new_src["ordered"] if sid in desired and sid not in existing_mentions]

    removed_direct = set()
    stale_body_mentions = set()
    if before["channel"] == "direct" and before["parent_id"] is None:
        if not [sid for sid in desired if sid != actor]:
            raise records.InvalidFields(["mentions"])
        removed_direct = existing_mentions - desired
    else:
        stale_body_mentions = existing_mentions - desired

    db.execute(
        "UPDATE tenant_messages SET title=?, body=?, priority=?, needs_resolution=?, "
        "edited_at=?, version=?, updated_at=? WHERE message_id=?",
        (title, body, priority, int(needs_resolution), now, next_version, now, message_id),
    )
    audit(
        db, actor, "tenant_message.update", message_id,
        {"priority": before["priority"], "needs_resolution": bool(before["needs_resolution"]), "version": version},
        {"priority": priority, "needs_resolution": bool(needs_resolution), "version": next_version,
         "title_changed": title != before["title"], "body_changed": body_changed},
    )

    if removed_direct:
        for sid in removed_direct:
            db.execute(
                "DELETE FROM tenant_message_mentions WHERE staff_id=? AND message_id IN ("
                "SELECT message_id FROM tenant_messages WHERE message_id=? OR parent_id=?)",
                (sid, message_id, message_id),
            )
            db.execute(
                "UPDATE staff_notifications SET dismissed_at=COALESCE(dismissed_at, ?) "
                "WHERE recipient_staff_id=? AND entity_type='tenant_message' AND entity_id=?",
                (now, sid, message_id),
            )
    elif stale_body_mentions:
        for sid in stale_body_mentions:
            db.execute(
                "DELETE FROM tenant_message_mentions WHERE message_id=? AND explicit=0 AND staff_id=?",
                (message_id, sid),
            )

    if body_changed:
        for sid in desired:
            db.execute(
                "INSERT INTO tenant_message_mentions("
                "message_id, staff_id, explicit, via_name, via_duty, via_all) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(message_id, staff_id) DO UPDATE SET "
                "explicit=excluded.explicit, via_name=excluded.via_name, "
                "via_duty=excluded.via_duty, via_all=excluded.via_all",
                (
                    message_id,
                    sid,
                    1 if sid in next_explicit else 0,
                    1 if sid in next_name else 0,
                    1 if sid in next_duty else 0,
                    1 if sid in next_all else 0,
                ),
            )

    notify_new = [sid for sid in newly_added if sid != actor]
    if notify_new:
        author_name = db.execute("SELECT name FROM staff WHERE staff_id=?", (actor,)).fetchone()["name"]
        notifications.emit_tx(
            db,
            recipients=notify_new,
            category="mention",
            severity="urgent" if priority == "urgent" else "important",
            title=f"メンション追加: {title or author_name + 'からの連絡'}",
            summary=f"{author_name}: {body}",
            entity_type="tenant_message",
            entity_id=before["parent_id"] or message_id,
            patient_id=before["patient_id"],
            project_id=before["project_id"],
            mcs_message_id=before["mcs_message_id"],
            actor_staff_id=actor,
            dedupe_key=f"tmsg_edit:{message_id}:v{next_version}:mention",
            created_at=now,
        )

    row = db.execute(
        "SELECT m.*, s.name AS author_name, p.name AS patient_name "
        "FROM tenant_messages m JOIN staff s ON s.staff_id=m.author_staff_id "
        "LEFT JOIN patients p ON p.patient_id=m.patient_id WHERE m.message_id=?",
        (message_id,),
    ).fetchone()
    return _hydrate(
        db, [row], actor=actor, include_replies=before["parent_id"] is None, allowed_projects=allowed_projects)[0]


def update(db, message_id, values, *, actor, allowed_projects=None):
    """Edit an existing message."""
    with transaction(db):
        return update_tx(db, message_id, values, actor=actor, allowed_projects=allowed_projects)


_TOGGLE = object()


def react_tx(db, message_id, reaction, *, actor, allowed_projects=None, active=_TOGGLE, version=None):
    """Set the desired stamp on the version seen. Legacy calls without either field toggle it."""
    if not db.in_transaction:
        raise RuntimeError("message write outside transaction")
    records.require_actor(db, actor)
    if type(message_id) is not int or message_id <= 0:
        raise records.InvalidFields(["message_id"])
    if reaction not in REACTIONS:
        raise records.InvalidFields(["reaction"])
    if active is not _TOGGLE or version is not None:
        if type(active) is not bool:
            raise records.InvalidFields(["active"])
        if type(version) is not int or version <= 0:
            raise records.InvalidFields(["version"])
    row = db.execute(
        "SELECT message_id, project_id, channel, parent_id, author_staff_id, version "
        "FROM tenant_messages WHERE message_id=? AND archived_at IS NULL",
        (message_id,),
    ).fetchone()
    if row is None or not _can_see_message(db, row, actor, allowed_projects=allowed_projects):
        raise ValueError("not_found")
    if version is not None and row["version"] != version:
        raise Conflict("version_conflict")
    existing = db.execute(
        "SELECT 1 FROM tenant_message_reactions WHERE message_id=? AND staff_id=? AND reaction=?",
        (message_id, actor, reaction),
    ).fetchone() is not None
    added = not existing if active is _TOGGLE else active
    if existing and not added:
        db.execute(
            "DELETE FROM tenant_message_reactions WHERE message_id=? AND staff_id=? AND reaction=?",
            (message_id, actor, reaction),
        )
        audit(db, actor, "tenant_message.unreact", message_id, {"reaction": reaction}, None)
    elif added and not existing:
        db.execute(
            "INSERT INTO tenant_message_reactions(message_id, staff_id, reaction, created_at) VALUES(?,?,?,?)",
            (message_id, actor, reaction, time.time()),
        )
        audit(db, actor, "tenant_message.react", message_id, None, {"reaction": reaction})
    reactions = _reaction_summaries(db, [message_id], actor)
    result = {"message_id": message_id, "reaction": reaction, "added": added, "reactions": reactions.get(message_id, [])}
    if active is not _TOGGLE:
        result.update(staff_id=actor, version=version)
    return result


def react(db, message_id, reaction, *, actor, allowed_projects=None):
    """Toggle a reaction stamp on a message."""
    with transaction(db):
        return react_tx(db, message_id, reaction, actor=actor, allowed_projects=allowed_projects)


def resolve_tx(db, message_id, resolved, *, actor, version, allowed_projects=None):
    """Mark a top-level discussion/question message as resolved or reopen it."""
    if not db.in_transaction:
        raise RuntimeError("message write outside transaction")
    records.require_actor(db, actor)
    if type(message_id) is not int or message_id <= 0 or type(resolved) is not bool or type(version) is not int:
        raise records.InvalidFields(["message_id"])
    row = db.execute(
        "SELECT * FROM tenant_messages WHERE message_id=? AND archived_at IS NULL",
        (message_id,),
    ).fetchone()
    if row is None or row["parent_id"] is not None or not _can_see_message(db, row, actor, allowed_projects=allowed_projects):
        raise ValueError("not_found")
    if row["version"] != version:
        raise Conflict("version_conflict")
    now = time.time()
    resolved_at = now if resolved else None
    resolved_by = actor if resolved else None
    needs_res = 1 if resolved else row["needs_resolution"]
    db.execute(
        "UPDATE tenant_messages SET needs_resolution=?, resolved_at=?, resolved_by=?, "
        "version=version+1, updated_at=? WHERE message_id=?",
        (needs_res, resolved_at, resolved_by, now, message_id),
    )
    audit(db, actor, "tenant_message.resolve", message_id,
          {"resolved": row["resolved_at"] is not None}, {"resolved": resolved})
    return {"message_id": message_id, "resolved": resolved, "resolved_at": resolved_at,
            "resolved_by": resolved_by, "version": version + 1}


def resolve(db, message_id, resolved, *, actor, version, allowed_projects=None):
    """Toggle resolved state of a top-level message."""
    with transaction(db):
        return resolve_tx(db, message_id, resolved, actor=actor, version=version, allowed_projects=allowed_projects)


def ack_tx(db, message_id, *, actor, note="", allowed_projects=None, notification_id=None):
    """Record explicit staff acknowledgement of a tenant message."""
    if not db.in_transaction:
        raise RuntimeError("message write outside transaction")
    records.require_actor(db, actor)
    if type(message_id) is not int or message_id <= 0:
        raise records.InvalidFields(["message_id"])
    bad = []
    clean_note = records.text_field({"note": note}, bad, "note", 200)
    if bad:
        raise records.InvalidFields(bad)
    row = db.execute(
        "SELECT * FROM tenant_messages WHERE message_id=? AND archived_at IS NULL",
        (message_id,),
    ).fetchone()
    if row is None or not _can_see_message(db, row, actor, allowed_projects=allowed_projects):
        raise ValueError("not_found")
    if notification_id is not None and row["parent_id"] is not None:
        raise Conflict("version_conflict")
    now = time.time()
    notifications.mark_entity_read_tx(
        db, actor=actor, entity_type="tenant_message", entity_id=row["parent_id"] or message_id,
        record=row, now=now, notification_id=notification_id)
    db.execute(
        "INSERT INTO tenant_message_acks(message_id, staff_id, acked_at, note) VALUES(?,?,?,?) "
        "ON CONFLICT(message_id, staff_id) DO UPDATE SET acked_at=excluded.acked_at, note=excluded.note",
        (message_id, actor, now, clean_note),
    )
    audit(db, actor, "tenant_message.ack", message_id, None, {"note": clean_note})
    return {"message_id": message_id, "staff_id": actor, "acked_at": now, "note": clean_note}


def ack(db, message_id, *, actor, note="", allowed_projects=None):
    """Record explicit acknowledgement of a message."""
    with transaction(db):
        return ack_tx(db, message_id, actor=actor, note=note, allowed_projects=allowed_projects)


def pin_tx(db, message_id, pinned, *, actor, version, allowed_projects=None):
    """Toggle pinned state of a top-level message with optimistic version check."""
    if not db.in_transaction:
        raise RuntimeError("message write outside transaction")
    records.require_actor(db, actor)
    if type(message_id) is not int or message_id <= 0 or type(pinned) is not bool or type(version) is not int:
        raise records.InvalidFields(["message_id"])
    row = db.execute(
        "SELECT * FROM tenant_messages WHERE message_id=? AND archived_at IS NULL",
        (message_id,),
    ).fetchone()
    if row is None or row["parent_id"] is not None or not _can_see_message(db, row, actor, allowed_projects=allowed_projects):
        raise ValueError("not_found")
    if row["version"] != version:
        raise Conflict("version_conflict")
    now = time.time()
    db.execute(
        "UPDATE tenant_messages SET pinned=?, version=version+1, updated_at=? WHERE message_id=?",
        (int(pinned), now, message_id),
    )
    audit(db, actor, "tenant_message.pin", message_id, {"pinned": bool(row["pinned"])}, {"pinned": pinned})
    return {"message_id": message_id, "pinned": pinned, "version": version + 1}


def pin(db, message_id, pinned, *, actor, version, allowed_projects=None):
    """Toggle pinned state of a top-level message."""
    with transaction(db):
        return pin_tx(db, message_id, pinned, actor=actor, version=version, allowed_projects=allowed_projects)


def archive_tx(db, message_id, *, actor, version, allowed_projects=None):
    """Archive a message (author or admin only); rows remain for audit."""
    if not db.in_transaction:
        raise RuntimeError("message write outside transaction")
    staff = db.execute("SELECT staff_id, admin FROM staff WHERE staff_id=? AND active=1", (actor,)).fetchone()
    if staff is None:
        raise ValueError("actor_required")
    if type(message_id) is not int or message_id <= 0 or type(version) is not int:
        raise records.InvalidFields(["message_id"])
    row = db.execute(
        "SELECT * FROM tenant_messages WHERE message_id=? AND archived_at IS NULL",
        (message_id,),
    ).fetchone()
    if row is None or not _can_see_message(db, row, actor, allowed_projects=allowed_projects):
        raise ValueError("not_found")
    if row["author_staff_id"] != actor and not staff["admin"]:
        raise ValueError("admin_required")
    if row["version"] != version:
        raise Conflict("version_conflict")
    now = time.time()
    db.execute(
        "UPDATE tenant_messages SET archived_at=?, archived_by=?, version=version+1, updated_at=? "
        "WHERE message_id=?",
        (now, actor, now, message_id),
    )
    if row["parent_id"] is None:
        db.execute(
            "UPDATE staff_notifications SET dismissed_at=?, snoozed_until=NULL "
            "WHERE entity_type='tenant_message' AND entity_id=? AND dismissed_at IS NULL AND read_at IS NULL",
            (now, message_id),
        )
    else:
        db.execute(
            "UPDATE staff_notifications SET dismissed_at=?, snoozed_until=NULL "
            "WHERE entity_type='tenant_message' AND entity_id=? "
            "AND (dedupe_key LIKE ? OR dedupe_key LIKE ?) "
            "AND dismissed_at IS NULL AND read_at IS NULL",
            (now, row["parent_id"], f"tmsg_reply:{message_id}:%", f"tmsg_edit:{message_id}:%"),
        )
    audit(db, actor, "tenant_message.archive", message_id, {"archived_at": None}, {"archived_at": now})
    return {"message_id": message_id, "archived_at": now, "version": version + 1}


def archive(db, message_id, *, actor, version, allowed_projects=None):
    """Archive a message."""
    with transaction(db):
        return archive_tx(db, message_id, actor=actor, version=version, allowed_projects=allowed_projects)


def detail(db, message_id, *, actor, allowed_projects=None):
    """Fetch a single top-level message and all its replies."""
    records.require_actor(db, actor)
    row = db.execute(
        "SELECT m.*, s.name AS author_name, p.name AS patient_name "
        "FROM tenant_messages m JOIN staff s ON s.staff_id=m.author_staff_id "
        "LEFT JOIN patients p ON p.patient_id=m.patient_id "
        "WHERE m.message_id=? AND m.archived_at IS NULL",
        (message_id,),
    ).fetchone()
    if row is None or not _can_see_message(db, row, actor, allowed_projects=allowed_projects):
        raise ValueError("not_found")
    if row["parent_id"] is not None:
        return detail(db, row["parent_id"], actor=actor, allowed_projects=allowed_projects)
    return _hydrate(db, [row], actor=actor, include_replies=True, allowed_projects=allowed_projects)[0]


def listing(
    db,
    *,
    actor,
    channel=None,
    patient_id=None,
    project_id=None,
    only_mentions=False,
    unacked_only=False,
    unresolved_only=False,
    bookmarked_only=False,
    query="",
    limit=40,
    before=None,
    allowed_projects=None,
):
    """List visible top-level tenant messages with replies, reactions, linked tasks, and counts."""
    records.require_actor(db, actor)
    limit = max(1, min(int(limit or 40), 100))
    visible, visible_args = notifications.visible_threads_sql(actor, allowed_projects)
    clauses = [visible]
    args = list(visible_args)
    if channel:
        if channel not in CHANNELS:
            raise ValueError("bad_request")
        clauses.append("m.channel=?")
        args.append(channel)
    if patient_id is not None:
        clauses.append("m.patient_id=?")
        args.append(int(patient_id))
    if project_id is not None:
        if allowed_projects is not None and int(project_id) not in allowed_projects:
            raise ValueError("project_not_allowed")
        clauses.append("m.project_id=?")
        args.append(int(project_id))
    if only_mentions:
        # Start with this staff member's mentions. The outer thread filter still
        # enforces direct recipients, project scope, archives and pagination.
        clauses.append(
            "m.message_id IN (SELECT COALESCE(r.parent_id, r.message_id) FROM tenant_message_mentions mm "
            "JOIN tenant_messages r ON r.message_id=mm.message_id "
            "WHERE mm.staff_id=? AND r.archived_at IS NULL)"
        )
        args.append(actor)
    if unacked_only:
        clauses.append(notifications.UNACKED_MESSAGE_SQL)
        args.extend([actor, actor])
    if unresolved_only:
        clauses.append("m.needs_resolution=1 AND m.resolved_at IS NULL")
    if bookmarked_only:
        clauses.append(
            "EXISTS(SELECT 1 FROM staff_bookmarks bm WHERE bm.staff_id=? "
            "AND bm.item_type='message' AND bm.item_id=m.message_id)")
        args.append(actor)
    q = str(query or "").strip()
    if q:
        like = f"%{q}%"
        clauses.append("(m.title LIKE ? OR m.body LIKE ? OR COALESCE(p.name, '') LIKE ?)")
        args.extend([like, like, like])
    if before is not None:
        cursor_tuple = None
        if isinstance(before, str) and ":" in before:
            parts = before.split(":")
            if len(parts) != 4:
                raise ValueError("bad_request")
            try:
                ap, au, at, am = int(parts[0]), int(parts[1]), float(parts[2]), int(parts[3])
            except ValueError as exc:
                raise ValueError("bad_request") from exc
            if ap not in (0, 1) or au not in (0, 1) or not math.isfinite(at) or am <= 0:
                raise ValueError("bad_request")
            cursor_tuple = (ap, au, at, am)
        else:
            try:
                bid = int(before)
            except (TypeError, ValueError) as exc:
                raise ValueError("bad_request") from exc
            if type(before) is bool or bid <= 0:
                raise ValueError("bad_request")
            anchor = db.execute(
                f"SELECT m.message_id, m.pinned, (m.needs_resolution=1 AND m.resolved_at IS NULL) AS unres, m.updated_at "
                f"FROM tenant_messages m "
                f"WHERE m.message_id=? AND {visible}",
                (bid, *visible_args),
            ).fetchone()
            if anchor is not None:
                cursor_tuple = (
                    int(bool(anchor["pinned"])),
                    int(bool(anchor["unres"])),
                    float(anchor["updated_at"]),
                    int(anchor["message_id"]),
                )
            else:
                clauses.append("m.message_id<?")
                args.append(bid)
        if cursor_tuple is not None:
            ap, au, at, am = cursor_tuple
            unres_expr = "(m.needs_resolution=1 AND m.resolved_at IS NULL)"
            clauses.append(
                f"(m.pinned < ? "
                f"OR (m.pinned = ? AND {unres_expr} < ?) "
                f"OR (m.pinned = ? AND {unres_expr} = ? AND m.updated_at < ?) "
                f"OR (m.pinned = ? AND {unres_expr} = ? AND m.updated_at = ? AND m.message_id < ?))"
            )
            args.extend([ap, ap, au, ap, au, at, ap, au, at, am])
    where = " AND ".join(clauses)
    rows = db.execute(
        f"SELECT m.*, s.name AS author_name, p.name AS patient_name "
        f"FROM tenant_messages m "
        f"JOIN staff s ON s.staff_id=m.author_staff_id "
        f"LEFT JOIN patients p ON p.patient_id=m.patient_id "
        f"WHERE {where} "
        f"ORDER BY m.pinned DESC, (m.needs_resolution=1 AND m.resolved_at IS NULL) DESC, "
        f"m.updated_at DESC, m.message_id DESC LIMIT ?",
        (*args, limit + 1),
    ).fetchall()
    has_more = len(rows) > limit
    items = _hydrate(db, rows[:limit], actor=actor, include_replies=True, allowed_projects=allowed_projects)
    active_staff = len(notifications.active_staff_ids(db))
    next_cursor = None
    if has_more and items:
        last = items[-1]
        next_cursor = (
            f"{int(bool(last['pinned']))}:"
            f"{int(bool(last['needs_resolution'] and not last['resolved']))}:"
            f"{repr(float(last['updated_at']))}:{int(last['message_id'])}"
        )
    return {
        "items": items,
        "next_before": next_cursor,
        "active_staff_count": active_staff,
        "reaction_catalog": [{"kind": k, "label": REACTION_LABELS[k]} for k in REACTIONS],
    }
