"""患者×日の変化の印を、投稿本文を含まない派生表へ同期する。"""
import hashlib
import json
import time
from datetime import datetime, timedelta

from extraction_predicates import FACT_KINDS_SQL
from local_chat_vocabulary import ITEM_KINDS
from site_time import JST

KEEP_DAYS = 35
EVENT_MARKS = {"admission", "discharge", "transfer", "fall"}
MED_CHANGE_ACTIONS = {"start", "stop", "change", "decrease", "increase"}
# Raise this when the meaning of a stored mark changes: every kept day is then rebuilt once.
MARKS_VERSION = 1
STATE_KEYS = ("message_scan", "revision_scan", "artifact_scan", "rule_artifact_scan")
INPUTS_KEY = "inputs_digest"
FOLLOWUP_ROWS_PREFIX = "followup_rows:"


def _day(ts):
    return datetime.fromtimestamp(ts, JST).date().isoformat()


def _day_start(day):
    return datetime.fromisoformat(day).replace(tzinfo=JST).timestamp()


def _inputs_digest(patients, cursors):
    """The patient attributes the urgency classifier reads, sealed with the marks version and the cursors.

    An earlier release advances the cursors without this seal, so returning from it also rebuilds the
    kept days. The digest is stored as decimal digits because that release reads every state value as
    a number; it is compared as text here."""
    return _decimal_digest([MARKS_VERSION, patients, [cursors[key] for key in STATE_KEYS]])


def _decimal_digest(value):
    document = json.dumps(value, separators=(",", ":"))
    return str(int(hashlib.sha256(document.encode()).hexdigest(), 16))


def _urgent_followup_rows(db, floor_day):
    """Identify the urgent inputs on each day, even when arrivals and expiry cancel out."""
    by_day = {}
    for row in db.execute(
            "SELECT first_seen_at,item_id,project_id,message_id,signal_key FROM followup_items "
            "WHERE kind='urgent' AND first_seen_at>=? ORDER BY item_id", (_day_start(floor_day),)):
        by_day.setdefault(_day(row["first_seen_at"]), []).append(tuple(row)[1:])
    return {day: _decimal_digest(items) for day, items in by_day.items()}


def _kept_days(db, floor_day):
    """Every kept calendar day, plus stored days: a mark whose evidence is gone must be removed too."""
    first = datetime.fromisoformat(floor_day).date()
    days = {(first + timedelta(days=offset)).isoformat() for offset in range(KEEP_DAYS)}
    return days | {row["day"] for row in db.execute(
        "SELECT DISTINCT day FROM patient_day_marks WHERE day>=?", (floor_day,))}


def _write_state(db, state):
    for key, value in state.items():
        db.execute("INSERT INTO patient_day_marks_state(key,value) VALUES(?,?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, value))


def _add(grouped, project_id, day, kind, ref):
    item = grouped.setdefault((project_id, day, kind), {"count": 0, "refs": {}})
    key = json.dumps(ref, sort_keys=True, separators=(",", ":"))
    if kind == "urgent" and "message_id" in ref and key in item["refs"]:
        return  # the post and its follow-up row are one urgent post on this day
    item["count"] += 1
    item["refs"][key] = ref


def _fact_kinds(document):
    if not isinstance(document, dict):
        return set()
    kinds = set()
    requests = document.get("requests")
    if isinstance(requests, list) and any(
            isinstance(request, dict) and request.get("kind") == "request"
            and isinstance(request.get("action"), str) and request["action"].strip()
            for request in requests):
        kinds.add("task")
    meds = document.get("meds")
    if isinstance(meds, list) and any(
            isinstance(med, dict) and med.get("action") in MED_CHANGE_ACTIONS
            and med.get("subject") in (None, "patient") and med.get("status") != "planned"
            and med.get("negated") is not True and not med.get("unverified")
            for med in meds):
        kinds.add("rx_change")
    events = document.get("events")
    if isinstance(events, list):
        kinds.update(kind for kind in events if kind in EVENT_MARKS)
    return kinds


def _refs(item):
    return [item["refs"][key] for key in sorted(item["refs"])]


def _keep_task_history(grouped, key, row):
    # A due follow-up has no message ID. Each extracted request contributes
    # exactly one mark per post. Replace those posts from current facts below.
    try:
        refs = json.loads(row["source_refs"])
    except (TypeError, ValueError, RecursionError):
        return False
    if not isinstance(refs, list) or not all(isinstance(ref, dict) for ref in refs):
        return False
    if {"signal_key": None} in refs:
        recorded = row["count"] - sum("message_id" in ref for ref in refs)
        if recorded > grouped.get(key, {}).get("count", 0):
            _add(grouped, *key, {"signal_key": None})
            grouped[key]["count"] = recorded
    return True


def _rebuild_day(db, day, *, now, urgency_refresh=False):
    start, end = _day_start(day), _day_start(day) + 86400
    grouped = {}
    scope = " AND kind='urgent'" if urgency_refresh else ""
    rows = db.execute(
        "SELECT project_id,kind,message_id,signal_key FROM followup_items "
        "WHERE first_seen_at>=? AND first_seen_at<?" + scope, (start, end)).fetchall()
    for row in rows:
        ref = {"message_id": row["message_id"]} if row["message_id"] is not None else {"signal_key": row["signal_key"]}
        _add(grouped, row["project_id"], day, row["kind"], ref)
    existing = db.execute("SELECT project_id,kind,count,source_refs FROM patient_day_marks WHERE day=?", (day,)).fetchall()
    keep = set()
    for row in existing:
        kind = row["kind"]
        key = (row["project_id"], day, kind)
        if kind == "urgent":
            continue
        if urgency_refresh:
            keep.add(key)
        elif kind == "task":
            if not _keep_task_history(grouped, key, row):
                keep.add(key)
        elif kind in ITEM_KINDS and row["count"] > grouped.get(key, {}).get("count", 0):
            # Closed follow-ups can expire before their day. Keep the recorded
            # snapshot intact: refs alone cannot establish how many overlap.
            keep.add(key)
    messages = db.execute(
        """SELECT message_id,project_id FROM messages
           WHERE posted_at_ts>=? AND posted_at_ts<?""", (start, end)).fetchall()
    import clinical_urgency
    import mcs_queries
    for message in messages:
        _add(grouped, message["project_id"], day, "post", {"message_id": message["message_id"]})
        facts = mcs_queries.current_message_facts(db, message["message_id"])
        kinds = set() if urgency_refresh else _fact_kinds(facts)
        # The follow-up inbox's own reading: a raw "high" alone proves neither the patient nor the present,
        # and a rule reading counts when no model verdict supersedes it.
        if clinical_urgency.message_urgency_details(db, message["message_id"], facts=facts)["source"] is not None:
            kinds.add("urgent")
        for kind in sorted(kinds):
            _add(grouped, message["project_id"], day, kind, {"message_id": message["message_id"]})
    wanted = {}
    for (project_id, mark_day, kind), item in grouped.items():
        refs = _refs(item)
        wanted[(project_id, mark_day, kind)] = (item["count"], json.dumps(refs, separators=(",", ":")))
    for row in existing:
        key = (row["project_id"], day, row["kind"])
        if key in keep:
            wanted.pop(key, None)
        elif key not in wanted:
            db.execute("DELETE FROM patient_day_marks WHERE project_id=? AND day=? AND kind=?", key)
    for key, (count, refs) in sorted(wanted.items()):
        db.execute(
            """INSERT INTO patient_day_marks(project_id,day,kind,count,source_refs,updated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(project_id,day,kind) DO UPDATE SET
                 count=excluded.count,source_refs=excluded.source_refs,updated_at=excluded.updated_at
               WHERE patient_day_marks.count!=excluded.count
                  OR patient_day_marks.source_refs!=excluded.source_refs""",
            (*key, count, refs, now))
    return len(wanted)


def _touched_days(db, state, floor_wall):
    days = set()
    max_message, max_revision = state["message_scan"], state["revision_scan"]
    rows = db.execute(
        "SELECT message_id,posted_at_ts,first_seen FROM messages WHERE first_seen>? AND first_seen>=?",
        (max_message, floor_wall)).fetchall()
    for row in rows:
        max_message = max(max_message, row["first_seen"] or 0)
        if row["posted_at_ts"] is not None:
            days.add(_day(row["posted_at_ts"]))
    rows = db.execute(
        """SELECT r.observed_at,m.posted_at_ts FROM message_revisions r
           JOIN messages m ON m.message_id=r.message_id
           WHERE r.observed_at>? AND r.observed_at>=?""", (max_revision, floor_wall)).fetchall()
    for row in rows:
        max_revision = max(max_revision, row["observed_at"] or 0)
        if row["posted_at_ts"] is not None:
            days.add(_day(row["posted_at_ts"]))
    advanced = {"message_scan": max_message, "revision_scan": max_revision}
    # Rule results have their own cursor, so the fact cursor keeps its meaning.
    urgent_days = set()
    for key, kinds, touched in (("artifact_scan", FACT_KINDS_SQL, days),
                                ("rule_artifact_scan", "'extract_v1'", urgent_days)):
        advanced[key] = state[key]
        rows = db.execute(
            f"""SELECT a.artifact_id,m.posted_at_ts FROM artifacts a
                JOIN messages m ON m.message_id=a.message_id
                WHERE a.artifact_id>? AND a.created_at>=? AND a.kind IN ({kinds})""",
            (state[key], floor_wall)).fetchall()
        for row in rows:
            advanced[key] = max(advanced[key], row["artifact_id"])
            if row["posted_at_ts"] is not None:
                touched.add(_day(row["posted_at_ts"]))
    return days, urgent_days, {key: float(value) for key, value in advanced.items()}


def sync(db, *, now=None):
    """Refresh only days touched by newly stored posts, edits, new extraction artifacts or new urgent follow-ups.

    A changed patient name or project type, or a new marks version, refreshes every kept day.

    Source refs are message/signal ids only. A day whose inputs did not change keeps both
    its row values and ``updated_at``; rebuilding one extraction therefore rewrites only
    the days of the affected posts.
    """
    now = time.time() if now is None else now
    floor_day = (datetime.fromtimestamp(now, JST).date() - timedelta(days=KEEP_DAYS - 1)).isoformat()
    floor_wall = now - KEEP_DAYS * 86400
    stored = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM patient_day_marks_state")}
    # There is no version to seal on an empty first run. Old marks alone
    # still need reclassification, even when their sources have expired.
    if not stored and not db.execute(
            "SELECT EXISTS(SELECT 1 FROM messages) OR EXISTS(SELECT 1 FROM followup_items) "
            "OR EXISTS(SELECT 1 FROM patient_day_marks)").fetchone()[0]:
        return {"days": 0, "rows": 0}
    state = {key: float(stored.get(key, 0.0)) for key in STATE_KEYS}
    # Read the inputs before classifying: a change that lands during the rebuild is found by the next run.
    patients = [tuple(row) for row in db.execute(
        "SELECT project_id,patient_name,project_type FROM patients ORDER BY project_id")]
    followup_rows = _urgent_followup_rows(db, floor_day)
    days, urgent_days, advanced = _touched_days(db, state, floor_wall)
    # Expiry of the last row alone does not rebuild a historical day.
    urgent_days.update(day for day, digest in followup_rows.items()
                       if digest != stored.get(FOLLOWUP_ROWS_PREFIX + day))
    if stored.get(INPUTS_KEY) != _inputs_digest(patients, state):
        urgent_days |= _kept_days(db, floor_day)
    touched = days | urgent_days
    written = 0
    for day in sorted(day for day in touched if day >= floor_day):
        written += _rebuild_day(db, day, now=now, urgency_refresh=day not in days)
    current = {key: str(value) for key, value in advanced.items() if value != state[key]}
    current.update({FOLLOWUP_ROWS_PREFIX + day: digest for day, digest in followup_rows.items()})
    current[INPUTS_KEY] = _inputs_digest(patients, advanced)
    _write_state(db, {key: value for key, value in current.items() if stored.get(key) != value})
    for key in stored:
        if key.startswith(FOLLOWUP_ROWS_PREFIX) and key.removeprefix(FOLLOWUP_ROWS_PREFIX) not in followup_rows:
            db.execute("DELETE FROM patient_day_marks_state WHERE key=?", (key,))
    db.execute("DELETE FROM patient_day_marks WHERE day<?", (floor_day,))
    return {"days": len(touched), "rows": written}
