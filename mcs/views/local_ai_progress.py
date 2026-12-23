"""Local AI screen counts from one published MCS snapshot. No patient data on the wire."""
import json
import sqlite3
import time

import generation_store
import patient_channels
import patient_context_status
from patient_read_scope import read_snapshot
import sql_deadline


def _read(db, seconds, measure):
    """One slow section must not turn the others into zero or prevent their display."""
    sql_deadline.stop_at(db, time.monotonic() + seconds, clock=time.monotonic)
    try:
        return measure()
    except (sqlite3.Error, ValueError, TypeError, KeyError, RecursionError):
        return None
    finally:
        sql_deadline.release(db)


def _patients(db):
    columns, _ = patient_channels.patient_fields(db, ())
    if not {"project_type", "karte_id", "is_archived", "fetch_state", "fetch_reason"} <= columns:
        raise ValueError("chart_scope_unavailable")
    rooms = patient_channels.rooms(db, None)
    identified, _ = patient_channels.charts(rooms)
    charts = [tuple(room["project_id"] for room in members) for members in identified.values()]
    unmatched = sum(patient_channels.eligible(row) for row in rooms) - sum(map(len, charts))
    return charts, unmatched


def _posts(db, charts):
    """Whole-history evidence, extraction holds and automatic retries are separate checks."""
    from initial_import_state import published_history_check
    from mcs_queries import ELIGIBLE_MESSAGE, current_v4_id
    from extract_llm_qc import UPGRADE_KIND, _hold_sql, pending_pred

    counts = dict.fromkeys(("complete", "pending", "held", "incomplete", "empty"), 0)
    if not charts:
        return counts
    with read_snapshot(db, "ai_post_counts", "ai_progress_read_changed"):
        history_complete = published_history_check(db)
        projects = [pid for chart in charts for pid in chart]
        # Like upgrade_status, count a current hold only if no projection supersedes it.
        held = {row[0] for row in db.execute(
            f"""SELECT DISTINCT m.project_id FROM artifacts a
                JOIN messages m ON a.message_id=m.message_id AND a.project_id=m.project_id
                WHERE a.kind=? AND m.project_id IN (SELECT value FROM json_each(?))
                  AND {ELIGIBLE_MESSAGE} AND {current_v4_id()} IS NULL AND EXISTS ({_hold_sql()})""",
            (UPGRADE_KIND, json.dumps(projects)))}
        # Keep the shared (deep) retry predicate at top level for SQLite's fixed parser stack.
        # Reuse the same statement and stop at the first pending post per room.
        waiting = f"SELECT 1 FROM messages m WHERE m.project_id=? AND {pending_pred(db)} LIMIT 1"
        eligible = f"SELECT 1 FROM messages m WHERE m.project_id=? AND {ELIGIBLE_MESSAGE} LIMIT 1"
        missing = """SELECT 1 FROM messages m WHERE m.project_id=?
                     AND (m.body_state NOT IN ('full','deleted')
                          OR (COALESCE(m.body_state,'full')='full' AND m.body_text IS NULL)) LIMIT 1"""
        for chart in charts:
            if any(not history_complete(pid) or db.execute(missing, (pid,)).fetchone()
                   for pid in chart):
                counts["incomplete"] += 1
            # The retry predicate allows human feedback to bypass an automatic hold.
            elif any(db.execute(waiting, (pid,)).fetchone() for pid in chart):
                counts["pending"] += 1
            elif not held.isdisjoint(chart):
                counts["held"] += 1
            elif any(db.execute(eligible, (pid,)).fetchone() for pid in chart):
                counts["complete"] += 1
            else:
                counts["empty"] += 1
    return counts


def _processing(view):
    """Cache only complete, anonymous observations of the same immutable copy."""
    generation = view.meta["generation_id"]
    key = ("local-ai-progress", view.path)
    cached = generation_store.get(generation, key)
    if cached is not None:
        return cached
    db = view.db
    scope = _read(db, 1, lambda: _patients(db))
    if scope is None:
        return None
    charts, unmatched = scope
    context = _read(db, 3, lambda: patient_context_status.chart_state_counts(db, charts))
    posts = _read(db, 6, lambda: _posts(db, charts))
    result = {"total": len(charts), "paired": sum(len(chart) > 1 for chart in charts),
              "unmatched_rooms": unmatched, "posts": posts, "context": context}
    if context is not None and posts is not None:
        generation_store.set_bounded(generation, key, result, group=key[0], limit=2)
    return result


def report(view, *, now):
    """Keep the refresh worker's overlapping, time-stamped room counts apart from chart outcomes."""
    recorded = _read(view.db, 1, lambda: patient_context_status.recorded_work_counts(view.db, now))
    work = None
    if recorded:
        work = {"state": recorded["state"]}
        counts = recorded["counts"]
        if counts is not None:
            rooms = recorded["patients"]
            if any(count > rooms for count in counts.values()):
                work = {"state": "invalid"}
            else:
                work.update(computed_at=recorded["computed_at"], rooms=rooms, counts=counts)
    return {"snapshot_at": view.meta["generated_at"], "patients": _processing(view), "work": work}
