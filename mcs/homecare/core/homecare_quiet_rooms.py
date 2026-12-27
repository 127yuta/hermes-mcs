"""Eligibility shared by quiet-room review and the human-approved notification change."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import homecare_links
import homecare_settings
import homecare_visits
import notify_levels
import patient_channels
from mcs_util import payload_hash
from snapshot_access import table_exists


def _main_file(db):
    return next(row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main")


def notify_changes(view, projects):
    """Recorded levels by room; a snapshot from before the levels existed has none."""
    return notify_levels.current_changes(view.db, projects) if table_exists(view.db, "patient_notify_levels") else {}


def quiet_rooms(db, view, allowed, *, days, today=None, selected=None):
    """Personal rooms whose last post is at least ``days`` old, with no planned visit and not yet digest-only.

    Both rooms of one patient's channel must be quiet. A room that is not fully fetched, that has a post without a
    date, or whose sibling is outside the launch scope proves nothing: it is counted apart and never listed. Rooms that
    staff linked on their own are no one's sibling. The age is measured from this snapshot."""
    rooms = {row["project_id"]: row for row in patient_channels.rooms(view.db, allowed)
             if patient_channels.eligible(row)}
    active, paused, pairs = homecare_links.snapshot_pairs(db, list(rooms.values()), allowed=allowed)
    if selected is not None:
        # The ledger writer checks at most 100 selected rooms and their peers.
        group = {pid for project in selected for pid in pairs.get(project, (project,))}
        rooms = {pid: room for pid, room in rooms.items() if pid in group}
    # Only that a chart has a room out of sight is used here. Its number and name are never answered.
    alone = homecare_links.standalone_rooms(db)
    hidden = set() if allowed is None else set(patient_channels.chart_index(
        row for row in patient_channels.rooms(view.db, None)
        if row["project_id"] not in allowed and row["project_id"] not in alone and patient_channels.eligible(row)))
    if selected is None:
        source = ("SELECT project_id,latest_at FROM patient_message_stats" if table_exists(view.db, "patient_message_stats")
                  else "SELECT project_id,max(posted_at_ts) FROM messages GROUP BY project_id")
        latest = dict(view.db.execute(source).fetchall())
        undated = {row[0] for row in view.db.execute("SELECT DISTINCT project_id FROM messages WHERE posted_at_ts IS NULL")}
    else:
        latest, undated = {}, set()
        for project, stamp, missing in view.db.execute(
                "SELECT project_id,max(posted_at_ts),max(posted_at_ts IS NULL) FROM messages "
                "WHERE project_id IN (SELECT value FROM json_each(?)) GROUP BY project_id", (json.dumps(list(rooms)),)):
            latest[project] = stamp
            if missing:
                undated.add(project)
    levels = notify_changes(view, sorted(rooms))
    people = {}
    for row in active:
        if row["kind"] == "patient_room" and row["patient_id"] not in paused:
            people.setdefault(row["project_id"], set()).add(row["patient_id"])
    cutoff = view.meta["generated_at"] - days * 86400
    result = {"days": days, "rooms": [], "unfetched": 0, "undated": 0, "unpaired": 0, "unverified": 0}
    found = []
    for project in rooms:
        ids = list(pairs.get(project, (project,)))
        if ids[0] != project:
            continue
        if any(rooms[pid].get("fetch_state") != "complete" or rooms[pid].get("fetch_reason") for pid in ids):
            result["unfetched"] += 1
        elif any(latest.get(pid) is None or pid in undated for pid in ids):
            result["undated"] += 1
        elif max(latest[pid] for pid in ids) <= cutoff:
            change = [pid for pid in ids if pid not in levels or levels[pid][1] != "digest_only"]
            if change:
                found.append((ids, change, sorted(set().union(*(people.get(pid, ()) for pid in ids)))))
    patients_to_check = sorted({patient for _, _, patients in found for patient in patients})
    try:
        planned = homecare_visits.next_planned_dates(db, today or homecare_visits.site_today(), patients_to_check)
    except sqlite3.Error:
        # Do not discard the intake list if the schedule is unavailable. Never offer a blind change.
        result["unverified"] = len(found)
        return result
    heads = homecare_links.history_heads(db)
    identity = _main_file(db)
    for ids, change, patients in found:
        if not planned.keys().isdisjoint(patients):
            continue
        if any(pid not in alone and rooms[pid].get("karte_id") in hidden for pid in ids):
            result["unpaired"] += 1
        elif len(patients) != 1 or patients[0] not in heads or any(not people.get(pid) for pid in ids):
            result["unverified"] += 1
        else:
            checks = [(pid, rooms[pid].get("karte_id"), rooms[pid].get("project_type"),
                       rooms[pid].get("patient_name"), latest[pid], levels.get(pid)) for pid in ids]
            result["rooms"].append({
                "quiet_check": payload_hash([identity, days, patients[0], heads[patients[0]], checks]),
                "project_id": ids[0], **({"project_ids": ids} if len(ids) > 1 else {}), "change_ids": change,
                "patient_name": homecare_links.channel_name(rooms, ids), "patient_ids": patients,
                "latest_at": max(latest[pid] for pid in ids),
                "notify_levels": {str(pid): levels[pid][1] for pid in change if pid in levels}})
    result["rooms"].sort(key=lambda row: (row["latest_at"], row["project_id"]))
    return result


def matches_locked(ledger, entries, guard, now, stack):
    """Pin the existing office database until the outer ledger receipt commits. Never create or migrate it."""
    main = _main_file(ledger)
    if not main or stack is None:
        return False
    path = Path(main).with_name("homecare.db")
    try:
        db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                                        isolation_level=None, timeout=0.25)))
        db.row_factory = sqlite3.Row
        # A WAL reader alone would allow a visit to be added between this test and the receipt.
        db.execute("BEGIN IMMEDIATE")
        db.execute("PRAGMA query_only=ON")
        days = homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, "core.patients.quiet_days")
        if days is None:
            return False
        ids = [entry["project_id"] for entry in entries]
        view = SimpleNamespace(db=ledger, meta={"generated_at": now})
        candidates = quiet_rooms(db, view, None, days=days, selected=ids)["rooms"]
        checks = {project: room["quiet_check"] for room in candidates for project in room["change_ids"]}
        return all(project in checks for project in ids) and guard == payload_hash([checks[pid] for pid in ids])
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return False
