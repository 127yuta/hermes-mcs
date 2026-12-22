"""Local AI screen counts from one published MCS snapshot. No patient data on the wire."""
import json
import sqlite3
import time

import generation_store
import patient_channels
import patient_context_status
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
    incomplete = {row["project_id"] for row in rooms if row.get("fetch_state") != "complete"}
    unmatched = sum(patient_channels.eligible(row) for row in rooms) - sum(map(len, charts))
    return charts, incomplete, unmatched


def _posts(db, charts, incomplete):
    # Use the worker's current-version, QC and retry rules. A patient with no eligible
    # source or an incompletely acquired room cannot be counted as processed.
    from extraction_predicates import ELIGIBLE_MESSAGE
    from extract_llm_qc import pending_pred

    incomplete = set(incomplete)
    projects = [pid for chart in charts for pid in chart if pid not in incomplete]
    seen, pending = set(), set()
    if projects:
        rows = db.execute(
            f"""SELECT p.project_id,
                       EXISTS(SELECT 1 FROM messages m WHERE m.project_id=p.project_id
                              AND {ELIGIBLE_MESSAGE}),
                       EXISTS(SELECT 1 FROM messages m WHERE m.project_id=p.project_id
                              AND {pending_pred(db)}),
                       EXISTS(SELECT 1 FROM messages m WHERE m.project_id=p.project_id
                              AND (m.body_state NOT IN ('full','deleted')
                                   OR (COALESCE(m.body_state,'full')='full' AND m.body_text IS NULL)))
                FROM patients p WHERE p.project_id IN (SELECT value FROM json_each(?))""",
            (json.dumps(projects),))
        for pid, has_posts, waiting, missing in rows:
            if missing:
                incomplete.add(pid)
            if has_posts:
                seen.add(pid)
            if waiting:
                pending.add(pid)
    counts = dict.fromkeys(("complete", "pending", "incomplete", "empty"), 0)
    for chart in charts:
        state = ("incomplete" if not incomplete.isdisjoint(chart) else
                 "pending" if not pending.isdisjoint(chart) else
                 "empty" if seen.isdisjoint(chart) else "complete")
        counts[state] += 1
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
    charts, incomplete, unmatched = scope
    context = _read(db, 3, lambda: patient_context_status.chart_state_counts(db, charts))
    posts = _read(db, 6, lambda: _posts(db, charts, incomplete))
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
