"""MCS通知の同期位置、新着と後追い緊急の判別、再通知の対象と履歴を扱う。"""
from __future__ import annotations

import json
import re


def sync_state(db, key):
    row = db.execute("SELECT value FROM notification_sync_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row is not None else None


def set_sync_state_tx(db, key, value, now):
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
    raw = sync_state(db, f"mcs_urgent_cursor:{scope_tag}")
    if not raw:
        baseline = sync_state(db, "mcs_urgent_baseline_ts")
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


def save_project_cursor_tx(db, pid, first_seen, message_id, now):
    """Keep the sync cursor format shared by startup, scope expansion and subsequent pages."""
    set_sync_state_tx(db, f"mcs_proj_cursor:{int(pid)}",
                      json.dumps({"first_seen": float(first_seen or 0.0), "message_id": int(message_id or 0)}), now)


def save_urgent_cursor_tx(db, scope_tag, cursor, now):
    """Record how far this scope has scanned late urgent promotions."""
    ts, item_id = cursor
    set_sync_state_tx(db, f"mcs_urgent_cursor:{scope_tag}", json.dumps({"ts": ts, "item_id": item_id}), now)


def select_page(mcs_events, urgent_followups, *, existing_proj_cursors, project_baselines, last_id,
                urgent_baseline, cur_urgent):
    """Separate fresh posts from later promotions without counting one post twice."""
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
    return fresh, late_urgents


def staff_mcs_sender_map(db):
    """Map external mcs_sender IDs to staff_id so staff aren't notified of their own MCS posts."""
    rows = db.execute(
        "SELECT staff_id, external_id FROM staff_identities WHERE kind='mcs_sender' AND ended_at IS NULL"
    ).fetchall()
    return {str(row["external_id"]).strip(): row["staff_id"] for row in rows if row["external_id"]}


def care_team_state(db):
    """Return ``(active_by_staff, ever_assigned_patients)`` honoring the office-default rule (#546)."""
    active_by_staff = {}
    ever_assigned = set()
    for row in db.execute("SELECT staff_id, patient_id, ended_at FROM care_team"):
        ever_assigned.add(row["patient_id"])
        if row["ended_at"] is None:
            active_by_staff.setdefault(row["staff_id"], set()).add(row["patient_id"])
    return active_by_staff, ever_assigned


def late_urgent_key(project_id, message_id):
    return f"mcs_urgent_late:{project_id}:{message_id}"


def remember_urgent_tx(db, project_id, message_id, recipients, now):
    """Keep the first alert time for every candidate, including staff who muted this category."""
    for sid in recipients:
        db.execute(
            "INSERT OR IGNORE INTO notification_sync_state(key, value, updated_at) VALUES(?,?,?)",
            (f"mcs_urgent_sent:{project_id}:{message_id}:{sid}", "1", now),
        )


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


def repeat_notice(db, post, round_no, *, now, urgent):
    """Recheck recipients under the delivery lock and build the notice without overwriting prior evidence."""
    if not db.in_transaction:
        raise RuntimeError("notification emit outside transaction")
    category = "mcs_urgent" if urgent else "mcs_post"
    recipients = _repeat_eligible_recipients(db, post, category, sorted(post["recipients"]), now)
    if not recipients:
        return None
    heading = re.sub(r"^【[^】]*】", "", post["title"] or "") or f"MCS ID {post['project_id']}"
    prefix = "【緊急MCS・再通知】" if urgent else "【MCS依頼・再通知】"
    note = URGENT_REPEAT_NOTE if urgent else REQUEST_REPEAT_NOTE
    repeat_key = _repeat_urgent_key if urgent else _repeat_request_key
    return {
        "recipients": recipients,
        "category": category,
        "severity": "urgent" if urgent else "important",
        "title": prefix + heading,
        "summary": note + (post["summary"] or "").removeprefix(note),
        "entity_type": "mcs_message",
        "entity_id": post["message_id"],
        "patient_id": post["patient_id"],
        "project_id": post["project_id"],
        "mcs_message_id": post["message_id"],
        "dedupe_key": repeat_key(post["project_id"], post["message_id"], round_no),
        "created_at": now,
    }
