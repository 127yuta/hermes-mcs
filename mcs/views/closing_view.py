"""1日の締め対象と状態を、投稿本文を含まない形で計算する。"""
import json
import time
from datetime import date, datetime, time as day_time, timedelta

import confirmation_view
import followup_queue
from mcs_util import payload_hash
from site_time import JST
from snapshot_access import table_exists

CATEGORIES = ("confirmed", "assigned", "deferred", "external_done", "unconfirmed")
# A closing names JST today or one of the few days before it; older or future dates are refused.
MAX_DAYS_BACK = 7
# Closing history returns at most this many rows, newest first.
HISTORY_LIMIT = 100


def valid_close_date(value):
    """The exact ISO date the command and its preview name."""
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def close_date_error(value, now):
    """``None`` for a closable date at ``now``; otherwise the refusal code."""
    if not valid_close_date(value):
        return "bad_close_date"
    day = date.fromisoformat(value)
    today = datetime.fromtimestamp(now, JST).date()
    if day > today:
        return "close_date_in_future"
    if day < today - timedelta(days=MAX_DAYS_BACK):
        return "close_date_too_old"
    return None


def _scope_rows(project_ids):
    if project_ids is None:
        return None
    ids = sorted({pid for pid in project_ids if type(pid) is int and pid > 0})
    return ids, ",".join("?" for _ in ids)


def _day_bounds(close_date):
    day = date.fromisoformat(close_date)
    start = datetime.combine(day, day_time.min, JST).timestamp()
    end = start + 86400
    return start, end


def _category(records):
    states = {row.get("state") for row in records}
    sources = {row.get("source") for row in records}
    if "external_done" in states or "outside" in sources:
        return "external_done"
    if "assigned" in states or "card_assign" in sources:
        return "assigned"
    if "deferred_to_summary" in states or "deferred" in states:
        return "deferred"
    if records:
        return "confirmed"
    return "unconfirmed"


def without_initial_history(db, rows):
    """``rows`` minus initial-import history posts, as the digest and notification sync treat them."""
    history = followup_queue.initial_history_ids(db, rows)
    return [row for row in rows if row["message_id"] not in history] if history else rows


def carryover_ids(db, close_date):
    """Use the newest close covering each room, including closes with no leftovers."""
    if not table_exists(db, "daily_closings"):
        return []
    if table_exists(db, "daily_closing_scopes"):
        sql = ("SELECT unconfirmed_json,project_ids_json FROM daily_closings "
               "LEFT JOIN daily_closing_scopes USING(closing_id) WHERE close_date=? ORDER BY version DESC")
    else:
        sql = ("SELECT unconfirmed_json,NULL FROM daily_closings "
               "WHERE close_date=? ORDER BY version DESC LIMIT 1")
    covered = set()
    carried = set()
    for raw_ids, raw_scope in db.execute(sql, (close_date,)):
        try:
            ids = json.loads(raw_ids)
            scope = json.loads(raw_scope) if raw_scope is not None else None
        except (TypeError, ValueError, RecursionError):
            break
        if not isinstance(ids, list) or not all(type(mid) is int for mid in ids):
            break
        rooms = None
        if scope is not None and scope != "all":
            if not isinstance(scope, list) or not all(type(pid) is int and pid > 0 for pid in scope):
                break
            rooms = set(scope)
        if ids:
            for mid, pid in db.execute(
                    "SELECT message_id,project_id FROM messages WHERE message_id IN (SELECT value FROM json_each(?))",
                    (raw_ids,)):
                if pid not in covered and (rooms is None or pid in rooms):
                    carried.add(mid)
        # A legacy version supplies known leftovers but cannot establish which older rooms survived.
        if rooms is None:
            break
        covered.update(rooms)
    return sorted(carried)


def carryover_rows(db, message_ids, allowed=None):
    """Only visible posts, with the sender's affiliation as recorded on each post and no body."""
    if not message_ids or allowed is not None and not allowed:
        return []
    scope = ""
    args = [json.dumps(sorted(message_ids))]
    if allowed is not None:
        scope = " AND m.project_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(sorted(allowed)))
    # A closing saved before history was excluded may still name initial-import posts.
    return without_initial_history(db, [dict(row) for row in db.execute(
        "SELECT m.message_id,m.project_id,m.posted_at_ts,p.patient_name,"
        "CASE WHEN m.body_state IS NOT 'deleted' AND typeof(m.organization)='text' "
        "AND instr(m.organization,char(0))=0 THEN m.organization END AS organization,"
        "CASE WHEN m.body_state IS NOT 'deleted' AND typeof(m.profession)='text' "
        "AND instr(m.profession,char(0))=0 THEN m.profession END AS profession "
        "FROM messages m LEFT JOIN patients p ON p.project_id=m.project_id "
        "WHERE m.message_id IN (SELECT value FROM json_each(?))" + scope + " ORDER BY m.message_id", args)])


def closing_input(db, close_date, project_ids=None, *, now=None, contacts=None):
    """The close day's fixed input set, counts and uncounted rooms without post bodies.

    Today's input is posts first seen on that JST day plus the previous closing's leftover ids,
    without initial-import history (posts made before the room was first collected).
    The hash binds the date, scope, message ids and uncounted rooms; the counts bind the states at
    the moment this read was taken. It is a snapshot of facts, not a conclusion that care finished.
    ``contacts`` reads the care ledger's contacts without a reply. They stay open there until a reply is
    recorded, so they are shown beside the closing and are never part of its hash or its stored row.
    """
    now = time.time() if now is None else now
    error = close_date_error(close_date, now)
    if error:
        raise ValueError(error)
    scoped = _scope_rows(project_ids)
    params = []
    scope_sql = ""
    if scoped is not None:
        ids, marks = scoped
        if not ids:
            scope_sql = " AND 0"
        else:
            scope_sql = f" AND project_id IN ({marks})"
            params.extend(ids)
    start, end = _day_bounds(close_date)
    rows = [dict(row) for row in db.execute(
        "SELECT message_id,project_id,posted_at_ts FROM messages WHERE first_seen>=? AND first_seen<?" + scope_sql,
        [start, end, *params]).fetchall()]
    previous_day = (date.fromisoformat(close_date) - timedelta(days=1)).isoformat()
    carried = carryover_ids(db, previous_day)
    if carried:
        rows.extend(dict(row) for row in db.execute(
            "SELECT message_id,project_id,posted_at_ts FROM messages "
            "WHERE message_id IN (SELECT value FROM json_each(?))" + scope_sql,
            [json.dumps(carried), *params]).fetchall())
    rows = without_initial_history(db, list({row["message_id"]: row for row in rows}.values()))
    # archived rooms are out of collection, as in the system status counts
    uncounted = [row["project_id"] for row in db.execute(
        "SELECT project_id FROM patients WHERE COALESCE(fetch_state,'')!='complete' AND COALESCE(is_archived,0)=0"
        + scope_sql + " ORDER BY project_id", params).fetchall()]
    message_ids = sorted(row["message_id"] for row in rows)
    records = confirmation_view.confirmations(db, message_ids, as_of=now)
    categories = {mid: _category(records[mid]) for mid in message_ids}
    counts = {name: 0 for name in CATEGORIES}
    for category in categories.values():
        counts[category] += 1
    unconfirmed = sorted(mid for mid, category in categories.items() if category == "unconfirmed")
    normalized_scope = sorted({pid for pid in project_ids if type(pid) is int and pid > 0}) if project_ids is not None else "all"
    material = {"close_date": close_date, "project_ids": normalized_scope,
                "message_ids": message_ids, "uncounted": uncounted}
    result = {"close_date": close_date, "message_ids": message_ids, "counts": counts,
              "unconfirmed": unconfirmed, "uncounted": uncounted,
              "input_hash": payload_hash(material), "computed_at": now}
    if contacts is not None:
        result["contacts"] = followup_queue.unanswered_contacts(contacts)
    return result


def _history_row(row):
    item = dict(row)
    for key, shape in (("counts_json", dict), ("unconfirmed_json", list), ("uncounted_json", list)):
        if key not in item:
            continue
        raw = item.pop(key)
        try:
            value = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            value = None
        item[key.removesuffix("_json")] = value if isinstance(value, shape) else None
    return item


def latest(db, close_date=None, *, limit=HISTORY_LIMIT, before=None):
    """Latest closing rows, newest version first, at most ``limit``; no post bodies or patient names."""
    if not table_exists(db, "daily_closings"):
        return []
    if close_date is None:
        rows = db.execute("SELECT * FROM daily_closings ORDER BY close_date DESC,version DESC LIMIT ?",
                          (limit,)).fetchall()
    else:
        rows = db.execute("SELECT * FROM daily_closings WHERE close_date=? AND (? IS NULL OR version<?) "
                          "ORDER BY version DESC LIMIT ?", (close_date, before, before, limit)).fetchall()
    return [_history_row(row) for row in rows]


def fortnight(db, through, allowed):
    """One latest total per calendar day even when a single day has over 100 revisions. No room or post ids."""
    end = date.fromisoformat(through)
    start = date.fromordinal(max(1, end.toordinal() - 13)).isoformat()
    result = {"items": [], "start": start, "end": through, "restricted": allowed is not None}
    if not table_exists(db, "daily_closings"):
        return result
    rows = db.execute("""
        SELECT close_date,version,at,counts_json,uncounted_json,revisions FROM (
          SELECT close_date,version,at,counts_json,uncounted_json,
                 row_number() OVER (PARTITION BY close_date ORDER BY version DESC,closing_id DESC) AS ranked,
                 count(*) OVER (PARTITION BY close_date) AS revisions
          FROM daily_closings WHERE close_date>=? AND close_date<=?
        ) WHERE ranked=1 ORDER BY close_date DESC""", (start, through))
    for row in rows:
        item = _history_row(row)
        counts = item.get("counts") or {}
        item["counts"] = {key: n for key in CATEGORIES if type(n := counts.get(key)) is int and n >= 0}
        uncounted = item.pop("uncounted")
        item["uncounted_count"] = (sum(1 for pid in uncounted if allowed is None or pid in allowed)
                                   if uncounted is not None and all(type(pid) is int for pid in uncounted) else None)
        result["items"].append(item)
    return result
