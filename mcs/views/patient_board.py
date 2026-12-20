"""患者×直近7日の変化ボードを、派生済みの印だけから読む。"""
import json
import time
from datetime import datetime, timedelta

import patient_channels
from local_chat_vocabulary import ITEM_KINDS
from site_time import JST
from snapshot_access import table_exists

KIND_LABELS = {"mention": "宛", "signal": "シ", "urgent": "緊", "task": "依", "rx_period": "薬",
               "rx_change": "薬", "admission": "入", "discharge": "退", "transfer": "移", "fall": "倒",
               "own_unreacted": "返", "notify_review": "通", "visit": "訪"}
# Each mark carries at most this many jump targets; ``ref_count`` keeps the full number.
MAX_REFS = 20


def _mark(kind, count, refs):
    return {"kind": kind, "label": KIND_LABELS.get(kind, kind), "count": count,
            "refs": refs[:MAX_REFS], "ref_count": len(refs)}


def _add_mark(day_marks, kind, count, refs):
    # same-kind marks of one day stay a single chip; ``ref_count`` keeps the full number
    mark = next((item for item in day_marks if item["kind"] == kind), None)
    if mark is None:
        day_marks.append(_mark(kind, count, refs))
    else:
        mark["count"] += count
        mark["ref_count"] += len(refs)
        mark["refs"].extend(refs[:MAX_REFS - len(mark["refs"])])


def board(view, allowed, *, homecare_db=None, now=None, patient_ids=None):
    """Rows for every patient in scope, seven JST day cells, no post bodies or counts of posts.

    ``open`` holds the open follow-up items by kind, or None when the snapshot has no item table.
    ``next_visit`` is the earliest planned ledger visit from today on (None without one or without a ledger).

    ``state`` is ``incomplete`` whenever the patient's fetch is incomplete, so an empty cell can
    never be read as proof that nothing changed there.
    """
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, JST).date()
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
    params = []
    # Older readable snapshots (v5) lack some of these columns; NULL keeps their days unverified.
    _, fields = patient_channels.patient_fields(view.db, (
        "project_type", "karte_id", "fetch_state", "fetch_reason", "is_archived", "coverage_ts"))
    sql = f"SELECT project_id,patient_name,{fields} FROM patients WHERE 1=1"
    if allowed is not None:
        import scope_temp
        sql += scope_temp.project_filter(view.db, sorted(allowed))
    patients = [dict(row) for row in view.db.execute(sql + " ORDER BY patient_name,project_id", params)]
    if homecare_db is not None:
        import homecare_links
        current, _, pairs = homecare_links.snapshot_pairs(homecare_db, patients, allowed=allowed)
    else:
        pairs = patient_channels.pairs(patients, separate=getattr(view, "separate_projects", ()))

    def primary(project_id):
        return pairs[project_id][0] if project_id in pairs else project_id

    marks = {}
    open_counts = {}
    marks_computed = table_exists(view.db, "patient_day_marks")
    # Without the table the open items are unknown, never zero.
    open_computed = table_exists(view.db, "followup_items")
    if patients and open_computed:
        ids = [row["project_id"] for row in patients]
        rows = view.db.execute(
            "SELECT project_id,kind,count(*) AS count FROM followup_items WHERE closed_at IS NULL"
            " AND project_id IN (" + ",".join("?" for _ in ids) + ") GROUP BY project_id,kind",
            ids).fetchall()
        for row in rows:
            counts = open_counts.setdefault(primary(row["project_id"]), {})
            counts[row["kind"]] = counts.get(row["kind"], 0) + row["count"]
    if patients and marks_computed:
        ids = [row["project_id"] for row in patients]
        rows = view.db.execute(
            "SELECT project_id,day,kind,count,source_refs FROM patient_day_marks WHERE day>=? AND day<=?"
            " AND project_id IN (" + ",".join("?" for _ in ids) + ")",
            [days[0], days[-1], *ids]).fetchall()
        for row in rows:
            if row["kind"] == "post":
                continue  # stored for longer clinical review; this board never turns into a post counter
            try:
                refs = json.loads(row["source_refs"] or "[]")
            except (TypeError, ValueError, RecursionError):
                refs = []
            if not isinstance(refs, list):
                refs = []
            day_marks = marks.setdefault(primary(row["project_id"]), {}).setdefault(row["day"], [])
            if row["project_id"] in pairs:
                refs = [{**ref, "project_id": row["project_id"]} if isinstance(ref, dict) else ref for ref in refs]
            _add_mark(day_marks, row["kind"], row["count"], refs)
    if homecare_db is not None and patients:
        links = {}
        for row in current:
            if patient_ids is not None and row["patient_id"] not in patient_ids:
                continue
            links.setdefault(row["patient_id"], set()).add(primary(row["project_id"]))
        rows = homecare_db.execute(
            """SELECT patient_id,visit_date,visit_id FROM visits
               WHERE visit_date BETWEEN ? AND ? AND status='planned'""", (days[0], days[-1])).fetchall()
        project_ids = {patient["project_id"] for patient in patients}
        for row in rows:
            for project_id in links.get(row["patient_id"], set()) & project_ids:
                _add_mark(marks.setdefault(project_id, {}).setdefault(row["visit_date"], []),
                          "visit", 1, [{"visit_id": row["visit_id"]}])
        # the next planned visit may lie beyond the seven-day window, so it is read on its own
        next_visits = {}
        for row in homecare_db.execute(
                """SELECT patient_id,MIN(visit_date) AS visit_date FROM visits
                   WHERE visit_date>=? AND status='planned' GROUP BY patient_id""", (today.isoformat(),)):
            for project_id in links.get(row["patient_id"], set()) & project_ids:
                next_visits[project_id] = min(row["visit_date"], next_visits.get(project_id, row["visit_date"]))
    else:
        next_visits = {}

    def status_for(project_id):
        parts = []
        counts = open_counts.get(project_id, {})
        for kind, label in ITEM_KINDS.items():
            count = counts.get(kind, 0)
            if count:
                parts.append(f"{label}{count}")
        visit = next_visits.get(project_id)
        if visit:
            month, day = int(visit[5:7]), int(visit[8:10])
            parts.append(f"次回訪問 {month}/{day}")
        return "・".join(parts)

    items = []
    by_id = {patient["project_id"]: patient for patient in patients}
    for patient in patients:
        project_id = patient["project_id"]
        if project_id != primary(project_id):
            continue
        sources = pairs.get(project_id, (project_id,))
        rooms = [by_id[pid] for pid in sources]
        state_row = next((row for row in rooms if row["fetch_state"] != "complete"), patient)
        cells = []
        by_day = marks.get(project_id, {})
        verified_until = min(row["coverage_ts"] or 0 for row in rooms)
        for day in days:
            day_end = (datetime.fromisoformat(day).replace(tzinfo=JST) + timedelta(days=1)).timestamp()
            if state_row["fetch_state"] != "complete":
                state = "incomplete"
            elif day == today.isoformat():
                state = "open"
            elif day_end <= verified_until:
                state = "complete"
            else:
                state = "unverified"
            cells.append({"date": day, "marks": by_day.get(day, []), "state": state})
        items.append({"project_id": patient["project_id"], "patient_name": patient["patient_name"],
                      "is_archived": bool(patient["is_archived"]), "fetch_state": state_row["fetch_state"],
                      "fetch_reason": state_row["fetch_reason"], "status": status_for(project_id),
                      "open": dict(open_counts.get(project_id, {})) if open_computed else None,
                      "next_visit": next_visits.get(project_id),
                      **({"project_ids": list(sources)} if len(sources) > 1 else {}),
                      "days": cells})
    return {"snapshot": view.meta, "days": days, "items": items, "computed": marks_computed,
            "open_computed": open_computed}
