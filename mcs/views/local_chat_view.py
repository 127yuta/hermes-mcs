"""Project authorized patient timelines from an existing published local snapshot."""
import base64
import binascii
from collections import Counter
from contextlib import closing
from functools import cached_property
import hashlib
import hmac
from itertools import islice
import json
import math
import os
import re
import secrets
import sqlite3
import time

from care_search import (QUERY_LIMIT, SEARCH_ALL_LIMIT, contains_terms as _contains_search_terms,
                         excerpt as _excerpt)
from mcs_contract import project_url, valid_id
import generation_store
from mcs_queries import UNKNOWN_TIME, message_extraction_candidates, register_search_fold
from mcs_util import search_fold
from message_metadata import flags, mentions_own_station
from notify_preview import extraction_failures
from notify_render import (PROCESSING_STATUS_LABELS, SUMMARY_EMPTY_LABELS, URGENCY_PLAIN,
                           project_identity, summary_empty_reason)
from notify_render_ocr import original_post_text
from notify_signal_text import _patient_heading_and_group
import patient_channels
import patient_channel_view
import search_text_index
from self_identity import is_self_message, own_station_ids
from snapshot_access import table_exists
from stamp_contract import STAMP_EMOJI, own_observation
from stamp_format import self_stamps, stamp_counts, thread_stamp_line
from stamp_read import reaction_actor_summaries
from structured_view import URGENCY_REVIEW_LINE, URGENT_REQUEST_LINE, source_rows, tiered_summary
from patient_context_view import SECTION_LABELS, observed_revisions
from patient_brief import BOARD_SECTIONS
from patient_context import extract_context
import notify_views
import original_source_keys

# The patient views the chat cards open, including the source-bound measurement view.
PANEL_LABELS = {"summary": "記録のまとめ", "background": notify_views.CONTEXT_SECTIONS["background"],
                **BOARD_SECTIONS, **notify_views.CONTEXT_SECTIONS,
                "signals": "未解消のシグナル"}
CONTEXT_PANELS = frozenset(PANEL_LABELS) - {"summary", "signals"}


def require_project(project, allowed):
    if type(project) is not int or project <= 0 or allowed is not None and project not in allowed:
        raise ValueError("project_not_allowed")


# A chats row's unit kind, from its room's MCS type: a facility room is shared, a patient's room is not.
_UNIT_KINDS = {"group": "shared", "medical": "patient", "patient": "patient"}


def unit_kind(row):
    """``shared``, ``patient`` or None (no type column, a NULL type or any other value) for a ``patients`` row."""
    return _UNIT_KINDS.get((row or {}).get("project_type"))


def _channel(view, allowed, project):
    """One patient channel as a column reads it: its rooms in unit order and the ``patients`` rows they came
    from. The same single read and pairing as ``patient_channels.view_projects``."""
    rows = patient_channels.rooms(view.db, allowed, project=project)
    projects = patient_channels.pairs(rows, separate=getattr(view, "separate_projects", ())).get(project, (project,))
    return projects, rows


# A collector reason code as stored; anything else is not shown verbatim.
_REASON_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
# The patient-list item shape: these columns plus identity, freshness and open-signal counts.
_PATIENT_COLUMNS = ("project_id", "patient_name", "fetch_state", "history_floor", "is_archived",
                    "message_count", "latest_at")


def _current_reply_rows(view, project_ids, digest):
    """Stored rows, empty when reading a snapshot from before this table existed."""
    import patient_list_stats
    try:
        return patient_list_stats.current_reply_rows(view.db, project_ids, digest)
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error):
            raise
        return {}


_MISSING = object()
_MAX_IDENTITY_ENTRIES = 512
_MAX_REPLY_STATS_ENTRIES = 512
_MAX_REPLIES_ENTRIES = 512


def _preload_reply_rows(view, project_ids, cfg):
    """Read one page's valid reply-count rows with one query."""
    if cfg is None:
        return
    gen = _generation_id(view)
    import patient_list_stats
    digest = patient_list_stats.settings_digest(cfg)
    ids = [pid for pid in project_ids
           if generation_store.get(gen, ("reply-stats", pid, digest), _MISSING) is _MISSING]
    if not ids:
        return
    rows = _current_reply_rows(view, ids, digest)

    def _put_all(bucket):
        for pid in ids:
            key = ("reply-stats", pid, digest)
            value = rows.get(pid)
            if key in bucket:
                bucket.pop(key)
            bucket[key] = value
        group_keys = [k for k in bucket if type(k) is tuple and k[:1] == ("reply-stats",)]
        for old in group_keys[:max(0, len(group_keys) - _MAX_REPLY_STATS_ENTRIES)]:
            bucket.pop(old, None)

    generation_store.update(gen, _put_all)


class ReadDeadline(Exception):
    """A read stopped at its deadline; nothing it read so far is answered."""


def validate_patient_filters(sort, filters, station):
    """Both patient lists use the same MCS ordering and filters."""
    if sort not in ("activity", "waiting", "name") or len(station) > 120:
        raise ValueError("bad_arguments")
    if not set(filters) <= {"waiting", "mine", "unlinked", "summary_missing", "summary_stale"}:
        raise ValueError("bad_arguments")


def _patient_query(view, scope, rooms, pairs, settings, sort, filters, station, matched=None):
    columns = {row[1] for row in view.db.execute("PRAGMA table_info(patients)")}
    optional = ", ".join(f"p.{name}" if name in columns else f"NULL AS {name}" for name in (
        "fetch_reason", "last_complete_fetch", "project_type", "station_name", "disease", "initial_import"))
    has_message_stats = table_exists(view.db, "patient_message_stats")
    count_sql = ("COALESCE(ms.message_count,0)" if has_message_stats else
                 "(SELECT count(*) FROM messages m WHERE m.project_id=p.project_id)")
    latest_sql = ("ms.latest_at" if has_message_stats else
                  "(SELECT max(posted_at_ts) FROM messages m WHERE m.project_id=p.project_id)")
    message_join = (" LEFT JOIN patient_message_stats ms ON ms.project_id=p.project_id"
                    if has_message_stats else "")
    params = []
    has_reply_stats_table = generation_store.get_or_set(
        _generation_id(view), "reply-stats-table", lambda: table_exists(view.db, "patient_list_stats"))
    stats_joins = ""
    summary_seen_sql = "0"
    summary_current_sql = "0"
    # A count is known only from a row the patient's own heading counts would also read (``_replies``
    # and ``_signal_counts``); anything else stays NULL, so it never sorts as a confirmed 0.
    reply_sources = []
    now = time.time()
    needs_waiting = sort == "waiting" or "waiting" in filters
    scope_ids = matched
    if needs_waiting and scope_ids is None:
        scope_ids = [row["project_id"] for row in rooms]
    if needs_waiting and settings[0] is not None and _live_waiting_reply_table(view, scope_ids, settings, now):
        stats_joins += " LEFT JOIN live_reply_waiting lw ON lw.project_id=p.project_id"
        reply_sources.append("WHEN lw.project_id IS NOT NULL THEN lw.waiting")
    if settings[0] is not None and has_reply_stats_table:
        import patient_list_stats
        params.extend([patient_list_stats.SCHEMA_VERSION, patient_list_stats.settings_digest(settings[0]), now])
        proof = patient_list_stats.current_proof_sql("proof")
        count_sql = ("COALESCE(CASE WHEN proof.artifact_id IS NOT NULL THEN ls.message_count END,"
                     + count_sql + ")")
        latest_sql = ("COALESCE(CASE WHEN proof.artifact_id IS NOT NULL THEN ls.latest_at END,"
                      + latest_sql + ")")
        stats_joins += f"""
        LEFT JOIN patient_list_stats ls ON ls.project_id=p.project_id
          AND ls.schema_version=? AND ls.settings_digest=?
        LEFT JOIN artifacts proof ON proof.artifact_id=ls.rollup_artifact_id
          AND proof.project_id=p.project_id AND {proof}"""
        reply_sources.append("WHEN proof.artifact_id IS NOT NULL THEN ls.not_found+ls.unknown")
        summary_current_sql = "CASE WHEN proof.artifact_id IS NOT NULL THEN 1 ELSE 0 END"
    if needs_waiting and _reply_counts_expire(view):
        params.append(now)
        stats_joins += """
        LEFT JOIN patient_reply_counts rc ON rc.project_id=p.project_id AND rc.valid_until>?"""
        reply_sources.append("WHEN rc.project_id IS NOT NULL THEN rc.not_found+rc.unknown")
    reply_waiting = f"CASE {' '.join(reply_sources)} END" if reply_sources else "NULL"
    # A stats row is deleted when new posts arrive, but that means the saved rollup is stale,
    # not absent.  Existence of any rollup artifact distinguishes the two filters.
    summary_seen_sql = ("EXISTS(SELECT 1 FROM artifacts summary_any "
                        "WHERE summary_any.project_id=p.project_id AND summary_any.kind='patient_rollup')")
    signal_count = "NULL"
    if needs_waiting and settings[0] is not None and table_exists(view.db, "patient_signal_stats"):
        import signal_list_stats
        import mcs_signals
        try:
            complete_eval_at = mcs_signals.complete_eval_at(view.db)
            signal_digest = signal_list_stats.settings_digest(view.db, settings[0])
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            complete_eval_at = None
        if complete_eval_at is not None:
            params.extend([signal_list_stats.SCHEMA_VERSION, complete_eval_at, signal_digest])
            stats_joins += """
        LEFT JOIN patient_signal_stats ss ON ss.project_id=p.project_id
          AND ss.schema_version=? AND ss.complete_eval_at=? AND ss.settings_digest=?"""
            signal_count = "ss.open_count"
    # Patients with both counts known sort first by their total; the rest follow by what is known of it.
    waiting_sql = (f"({reply_waiting}+{signal_count}) IS NOT NULL AS _waiting_known,"
                   f"COALESCE({reply_waiting},0)+COALESCE({signal_count},0)")
    sql = f"""SELECT p.project_id,p.patient_name,p.fetch_state,
        p.history_floor,p.is_archived,{optional},
        {count_sql} AS message_count,
        {latest_sql} AS latest_at,
        {waiting_sql} AS _waiting,
        {summary_seen_sql} AS _summary_seen,
        {summary_current_sql} AS _summary_current,
        COALESCE(mcs_fold(p.patient_name),'') AS _name_key
        FROM patients p{message_join}{stats_joins}
        WHERE 1=1"""
    register_search_fold(view.db)
    if scope is not None:
        import scope_temp
        sql += " AND p.project_id IN (SELECT project_id FROM " + scope_temp.project_table(view.db, scope) + ")"
    if matched is not None:
        sql += " AND p.project_id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(matched))
    if pairs:
        sql = patient_channel_view.paired_list(view.db, sql, pairs)
    # A patient with no dated post sorts after every dated one.
    sql = (f"SELECT * FROM (SELECT *,COALESCE(latest_at,{UNKNOWN_TIME}) AS _activity,project_id AS _key "
           f"FROM ({sql})) WHERE 1=1")
    if "waiting" in filters:
        sql += " AND _waiting_known=1 AND _waiting>0"
    if "summary_missing" in filters:
        sql += " AND _summary_seen=0"
    if "summary_stale" in filters:
        sql += " AND _summary_seen=1 AND _summary_current=0"
    if station:
        sql += " AND instr(COALESCE(station_name,''),?)>0"
        params.append(station)
    return sql, params, has_message_stats


def _patient_order(sort):
    if sort == "name":
        return ("_name_key", "_key"), True
    if sort == "waiting":
        return ("_waiting_known", "_waiting", "_activity", "_key"), False
    return ("_activity", "_key"), False


def directory_activity(view, allowed, rooms, pairs, *, sort, filters, station, matched=None):
    """Rank authorized channels once for the directory, without opening or paging their full records."""
    scope = None if allowed is None else sorted(allowed)
    sql, params, _ = _patient_query(view, scope, rooms, pairs, _settings(), sort, filters, station, matched)
    fields, ascending = _patient_order(sort)
    order = ",".join(key + (" ASC" if ascending else " DESC") for key in fields)
    columns = "project_id,latest_at,message_count,_waiting_known,_waiting"
    return view.db.execute(f"SELECT {columns} FROM ({sql}) ORDER BY {order}", params)


def patients(view, allowed, *, query="", cursor=None, sort="activity", filters=None, station="", focus=None,
             homecare_db=None, partial_id=False, deadline=None, pipeline_scope=_MISSING):
    """The launch scope's patients, sorted before paging by activity, waiting work, or name.

    With a monotonic ``deadline`` the read's statements are interrupted once it passes and the whole read
    raises ReadDeadline: an interrupted row may have degraded to a failed state, so no part of it is answered.
    Failed reads are never kept for the generation, so a later read starts again."""
    if pipeline_scope is _MISSING:
        pipeline_scope = allowed
    if deadline is None:
        return _patients(view, allowed, query=query, cursor=cursor, sort=sort, filters=filters, station=station,
                         focus=focus, homecare_db=homecare_db, partial_id=partial_id, pipeline_scope=pipeline_scope)
    import sql_deadline
    sql_deadline.stop_at(view.db, deadline, clock=time.monotonic)
    try:
        result = _patients(view, allowed, query=query, cursor=cursor, sort=sort, filters=filters, station=station,
                           focus=focus, homecare_db=homecare_db, partial_id=partial_id, pipeline_scope=pipeline_scope)
    except sqlite3.OperationalError:
        if time.monotonic() >= deadline:
            raise ReadDeadline() from None
        raise
    finally:
        sql_deadline.release(view.db)
    if time.monotonic() >= deadline:
        raise ReadDeadline()
    return result


def _patients(view, allowed, *, query, cursor, sort, filters, station, focus, homecare_db, partial_id, pipeline_scope):
    if not isinstance(query, str) or len(query) > 200:
        raise ValueError("bad_query")
    filters = set(filters or ())
    if focus is not None:
        require_project(focus, allowed)
        if query or cursor or filters or station or partial_id:
            raise ValueError("bad_arguments")
    validate_patient_filters(sort, filters, station)
    settings = _settings()
    rooms = patient_channels.rooms(view.db, allowed)
    if homecare_db is not None:
        import homecare_links
        _, _, pairs = homecare_links.snapshot_pairs(homecare_db, rooms, allowed=allowed)
    else:
        pairs = patient_channels.pairs(rooms, separate=getattr(view, "separate_projects", ()))
    # Decide pairs on the entire authorized scope, then narrow both the waiting counts and list
    # to matching channels. Two terms can match different sides of the same channel.
    matched = None
    if query.strip():
        matched = patient_channel_view.matching_projects(rooms, pairs, query, partial_id=partial_id)
        pairs = {pid: pairs[pid] for pid in matched if pid in pairs}
    scope = None if allowed is None else sorted(allowed)
    sql, params, has_message_stats = _patient_query(view, scope, rooms, pairs, settings, sort, filters, station, matched)
    key_fields, ascending = _patient_order(sort)
    binding = ["local-chat-patients", sort, scope, query, sorted(filters), station]
    if partial_id:
        binding.append("partial_id")
    page = view._page(sql, params, list(key_fields), binding,
                      60, cursor, key_fields=key_fields, ascending=ascending)
    # A direct jump can target a room beyond page one. Reuse this scope and projection without
    # inserting a row into the sorted result or changing its cursor.
    rows, pinned = page["items"], None
    if focus is not None and page["next_cursor"]:
        key = pairs.get(focus, (focus,))[0]
        if all(row["project_id"] != key for row in rows):
            extra = view.db.execute(sql + " AND _key=?", [*params, key]).fetchone()
            if extra is not None:
                pinned = dict(extra)
                rows = [*rows, pinned]
    ids = [pid for row in rows for pid in pairs.get(row["project_id"], (row["project_id"],))]
    if not has_message_stats:
        counts = dict(view.db.execute(
            "SELECT project_id,count(*) FROM messages WHERE project_id IN ("
            + ",".join("?" for _ in ids) + ") GROUP BY project_id", ids)) if ids else {}
        for row in rows:
            row["message_count"] = sum(counts.get(pid, 0) for pid in pairs.get(row["project_id"], (row["project_id"],)))
    signals = _signal_counts(view)
    _preload_reply_rows(view, ids, settings[0])
    page["items"] = [_patient(view, row, signals, settings, pairs) for row in page["items"]]
    if focus is not None:
        page["focused"] = _patient(view, pinned, signals, settings, pairs) if pinned is not None else None
    return {"snapshot": view.meta, "pipeline": _pipeline_status(view, pipeline_scope), **page}


def _reply_counts_expire(view):
    """Whether this snapshot's publish-time reply counts carry their expiry (older ones are not used)."""
    return generation_store.get_or_set(
        _generation_id(view), "reply-counts-expire",
        lambda: any(row[1] == "valid_until" for row in view.db.execute("PRAGMA table_info(patient_reply_counts)")))


def _chunked(ids, size=500):
    for start in range(0, len(ids), size):
        yield ids[start:start + size]


def _valid_waiting_reply_projects(view, ids, digest, now):
    """Projects whose reply waiting count the waiting sort can already read from stored rows."""
    valid = set()
    if table_exists(view.db, "patient_list_stats"):
        import patient_list_stats
        for chunk in _chunked(ids):
            valid.update(patient_list_stats.current_reply_rows(view.db, chunk, digest))
    if _reply_counts_expire(view):
        for chunk in _chunked(ids):
            marks = ",".join("?" for _ in chunk)
            valid.update(row[0] for row in view.db.execute(
                f"SELECT project_id FROM patient_reply_counts WHERE project_id IN ({marks}) AND valid_until>?",
                (*chunk, now)))
    return valid


def _fresh_reply_entry(generation, key, now):
    entry = generation_store.get(generation, key)
    return entry if entry is not None and now < entry[1] else None


def _live_waiting_reply_table(view, ids, settings, now):
    """One-call temp table of live reply waiting counts for patients without usable stored rows.

    The waiting sort is wrong when a row is displayed with a live count but ordered as unknown.
    Building only the missing rows keeps the derived-row path cheap, while the transitional
    fallback still orders by the same number the row is about to show."""
    if not ids:
        return False
    import patient_list_stats
    digest = patient_list_stats.settings_digest(settings[0])
    missing = sorted(set(ids) - _valid_waiting_reply_projects(view, ids, digest, now))
    if not missing:
        return False
    # Read hits before inserting misses. In project order a list slightly larger
    # than the cache can evict every next hit, rebuilding the whole list on each page.
    generation = _generation_id(view)
    missing.sort(key=lambda pid: _fresh_reply_entry(generation, ("reply-counts", pid, settings[1]), now) is None)
    rows = []
    for project in missing:
        replies = _replies(view, project, settings, judge_analysis=False)
        if type(replies.get("not_found")) is int and type(replies.get("unknown")) is int:
            rows.append((project, replies["not_found"] + replies["unknown"]))
    view.db.execute("DROP TABLE IF EXISTS temp.live_reply_waiting")
    view.db.execute("CREATE TEMP TABLE live_reply_waiting(project_id INTEGER PRIMARY KEY,waiting INTEGER NOT NULL)")
    view.db.executemany("INSERT INTO live_reply_waiting(project_id,waiting) VALUES(?,?)", rows)
    return True


def _fetch_reason(reason):
    """``(code, label)`` of a stored fetch reason; a spelling this version does not know is shown as undetermined."""
    code = None if reason is None else reason if isinstance(reason, str) and _REASON_CODE.fullmatch(reason) else "other"
    return code, None if code is None else "理由を判別できません" if code == "other" else notify_views.fetch_reason_ja(code)


def followups(view, allowed, *, cursor=None, kinds=None):
    """One page of open machine-computed follow-up rows in the caller's scope, with the uncounted patients.

    The first page also lists the in-scope patients whose fetch is not complete, labelled like the patient
    list, because their follow-ups may simply not have been read yet, and the rooms the status band only
    counts as gone from MCS's list. ``computed`` is False on a snapshot
    published before the follow-up table existed, so the screen says "not computed yet" rather than "none"."""
    import followup_items
    page = followup_items.page(view, allowed, cursor=cursor, kinds=kinds)
    uncounted = []
    if not cursor:
        unlisted = _unlisted_rooms(view, allowed)
        for row in followup_items.not_counted(view, allowed, unlisted=unlisted):
            label = _fetch_reason(row.pop("fetch_reason"))[1]  # the stored spelling itself is not returned
            if row["project_id"] in unlisted:
                label = unlisted[row["project_id"]]
                if row["fetch_state"] == "complete":
                    # The collector's record counts this room as unread; the copy still holds its last full read.
                    row["fetch_state"] = "incomplete"
            uncounted.append({**row, "fetch_reason_label": label})
    return {"snapshot": view.meta, **page, "counts": followup_items.counts(view, allowed),
            "not_counted": uncounted}


def _patient(view, row, signals, settings, pairs):
    import initial_import_state

    db, pid = view.db, row["project_id"]
    result = {key: row[key] for key in _PATIENT_COLUMNS}
    heading, identity = _identity(view, pid)
    code, label = _fetch_reason(row["fetch_reason"])
    try:
        capture = initial_import_state.load(db, pid) if row["initial_import"] is not None else None
        phase = None if capture is None else capture["capture_phase"]
    except ValueError:
        phase = "unknown"
    result.update(
        heading=heading, project_type=_text(row["project_type"], 32),
        is_group=identity["group"], group_name=identity["group_name"] or None,
        station_name=_text(row["station_name"], 200), disease=_text(row["disease"], 500),
        # The medical-room page only: a group room's address is not derived from its ID.
        mcs_url=None if identity["group"] else project_url(pid),
        fetch_reason=code, fetch_reason_label=label,
        last_complete_fetch=row["last_complete_fetch"] if type(row["last_complete_fetch"]) in (int, float) else None,
        initial_import=phase,
        **_channel_counts(view, pairs.get(pid, (pid,)), signals, settings, judge_analysis=False))
    return result


def _snapshot_table_exists(view, name):
    """Table existence on an immutable snapshot, read once per generation instead of per patient."""
    return generation_store.get_or_set(
        _generation_id(view), ("table_exists", name), lambda: table_exists(view.db, name))


def _identity(view, pid):
    """Room heading and group fields cached by snapshot generation."""
    gen = _generation_id(view)
    key = ("identity", pid)
    cached = generation_store.get(gen, key, _MISSING)
    if cached is not _MISSING:
        return cached
    row = (view.db.execute("SELECT heading,is_group,group_name FROM patient_list_identity WHERE project_id=?",
                           (pid,)).fetchone()
           if _snapshot_table_exists(view, "patient_list_identity") else None)
    if row is None:
        row = _patient_heading_and_group(view.db, pid)
    heading, is_group, group_name = row
    value = (heading, {"group": bool(is_group), "group_name": group_name})
    return generation_store.set_bounded(gen, key, value, group="identity", limit=_MAX_IDENTITY_ENTRIES)


def _text(value, cap):
    return value.strip() if isinstance(value, str) and value.strip() and len(value) <= cap else None


# Values derived from one published snapshot alone (open signals, reply checks, room headings), kept for the
# latest generations read only: a new snapshot starts empty. Failed reads are not kept. The store is shared
# with the patient-context evidence read (generation_store), so one reset clears both.
_CACHE = generation_store._CACHE


def _generation_id(view):
    return view.meta["generation_id"]


def _finite_time(value):
    """A finite non-negative epoch, else None. Recorded times outside the valid shape never reach the screen."""
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


_RUN_FAILED = ("crashed", "error", "failed", "session_expired")


def _health_path():
    from health_policy import HEALTH_REL
    from mcs_util import HOME
    return os.path.join(HOME, HEALTH_REL)


def _live_snapshot(path):
    """Whether ``path`` is this root's own published copy (data/snapshots/ledger-snapshot.db under
    MCS_ROOT, the copy the resident workspace opens). The collector's health record describes that copy
    only; a copy named from elsewhere (another root, a synthetic demo) keeps its own observations."""
    from mcs_util import HOME
    if not path:
        return False
    try:
        return os.path.realpath(path) == os.path.realpath(
            os.path.join(HOME, "data", "snapshots", "ledger-snapshot.db"))
    except (OSError, ValueError):
        return False


def _health_signature(live=True):
    """Changes whenever the collector rewrites data/health.json; None when it is absent or does not
    belong to the shown copy."""
    if not live:
        return None
    try:
        st = os.stat(_health_path(), follow_symlinks=False)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def _collector_health(allowed=None):
    """The collector's own verdict of its last run from data/health.json, or None when absent or unreadable.

    Every tick writes it, a failed one too (a lapsed MCS login, a collection error), while a failed tick
    publishes no snapshot. ``collection`` is the collector's own verdict ("ok"/"incomplete"), apart from
    the run status, which also turns "partial" on notification or command trouble."""
    import safe_io
    from health_policy import STATUS_MAX_BYTES
    try:
        health = safe_io.read_json_nofollow(_health_path(), STATUS_MAX_BYTES)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(health, dict):
        return None
    status = health.get("run_status")
    collection = health.get("collection")

    def rooms(value):
        if not isinstance(value, list):
            return None
        return frozenset(pid for pid in value if valid_id(pid) and (allowed is None or pid in allowed))

    incomplete = health.get("incomplete_projects")
    missing = rooms(incomplete)
    rechecking = health.get("collection_detail") == "missing_rooms_rechecking"
    # Only this specific verdict proves the gap consists entirely of
    # missing rooms. Other gaps can be global and must stay visible.
    if (allowed is not None and collection == "incomplete" and rechecking and missing == frozenset()
            and incomplete and all(valid_id(pid) for pid in incomplete) and not health.get("coverage_stalled")):
        collection = "ok"
    reasons = health.get("frontier_review_reasons")
    review_reasons = {}
    if isinstance(reasons, dict):
        for key, kind in reasons.items():
            try:
                pid = int(key)
            except (TypeError, ValueError):
                continue
            if kind in ("forbidden", "http_error") and valid_id(pid) and (allowed is None or pid in allowed):
                review_reasons[pid] = kind
    return {"run_state": status if type(status) is str and len(status) <= 32 else "unknown",
            "run_at": _finite_time(health.get("at")),
            "collection": collection if collection in ("ok", "incomplete") else None,
            # Room ids inside the scope: the status line shows only how many there are.
            # These rooms are no longer retried, even with an otherwise healthy collection.
            "review_rooms": rooms(health.get("frontier_review")) or frozenset(),
            # The paired failure each review hold last observed: a removal from the room
            # (forbidden) asks for a re-invitation, the room's deletion (http_error) does not.
            "review_reasons": review_reasons,
            # Every unread room is one being re-checked when the collector says so; its waiting
            # count (frontier_waiting) misses a room whose re-check is due but not read this run.
            "missing_rechecking": missing if rechecking else None}


def _health_is_current(health, snapshot_run_at):
    """Whether the collector's record is at least as new as the last run the shown copy recorded."""
    return health is not None and (snapshot_run_at is None or (health["run_at"] or 0) >= snapshot_run_at)


# Shown inside the brackets of the fetch-state chip.
_REVIEW_LABEL = "MCSの一覧になし・参加状況の確認が必要"
_REVIEW_LABELS = {
    # forbidden (403): the session is valid, so the account was removed from this room.
    "forbidden": "MCSが部屋から外された可能性・再招待の確認を",
    # http_error (404): the room itself no longer exists.
    "http_error": "部屋が削除された可能性・参加状況の確認を",
}
_RECHECK_LABEL = "MCSの一覧から外れ、再確認中"


def _unlisted_rooms(view, allowed):
    """``{project_id: label}`` of the in-scope rooms the status band counts as gone from MCS's list.

    Read from the collector's health record on every call, so a record rewritten within one generation is
    followed. Empty when the record does not describe this copy or cannot be read: nothing is claimed then."""
    health = _collector_health(allowed) if _live_snapshot(getattr(view, "path", None)) else None
    try:
        if not _health_is_current(health, _last_run(view)[1]):
            return {}
    except sqlite3.Error:
        return {}
    reasons = health.get("review_reasons") or {}
    return {**dict.fromkeys(health["missing_rechecking"] or (), _RECHECK_LABEL),
            **{pid: _REVIEW_LABELS.get(reasons.get(pid), _REVIEW_LABEL) for pid in health["review_rooms"]}}


# The kept snapshot parts are bounded by the first item of their key, so both sides use this one name.
_PIPELINE_SNAPSHOT = "pipeline-snapshot"
_PIPELINE_STATUS = "pipeline-status"


def _pipeline_status(view, allowed=None):
    """Collection and analysis freshness for the compact status line.

    Times, counts and state labels only — never a post's or a patient's content. The data times and
    the analysis queues come from this immutable snapshot and are cached per generation. The
    collection state comes from the collector's health record, which a failed run still updates
    without publishing a snapshot, so it is cached per generation and health record. That record is
    overlaid only on this root's own published copy; a copy opened from elsewhere keeps its own
    observations. Anything
    unreadable degrades to "unknown", which the screen treats as no information rather than as a fault;
    a failed or deadline-interrupted read is never kept, so a later request reads again.
    """
    gen = _generation_id(view)
    cfg, settings_sig = _settings()
    scope = None if allowed is None else frozenset(allowed)
    key = _pipeline_key(getattr(view, "path", None), settings_sig, scope)
    cached = generation_store.get(gen, key, _MISSING)
    if cached is not _MISSING:
        return cached
    health = _collector_health(scope) if key[1] is not None else None
    # The analysis half depends on the settings (processing and its result readers on or off), so a
    # changed setting reads the queues again within the same generation.
    base_key = (_PIPELINE_SNAPSHOT, settings_sig, scope)
    base = generation_store.get(gen, base_key, _MISSING)
    if base is _MISSING:
        base, complete = _snapshot_pipeline(view, cfg, scope)
        if not complete:
            # An interrupted (deadline) or failed read is answered as unknown but never kept,
            # so a later request of the same generation reads again.
            return _collection_state(dict(base), health)
        base = generation_store.set_bounded(gen, base_key, base, group=_PIPELINE_SNAPSHOT, limit=4)
    result = _collection_state(dict(base), health)
    return generation_store.set_bounded(gen, key, result, group=_PIPELINE_STATUS, limit=4)


def probe_pipeline_status(generation_id, open_view, snapshot_path, *, allowed=None):
    """The status line for the periodic generation probe, which carries no patient data.

    A failed run changes only the collector's health record, not the published generation, so a screen
    left open learns of it here. The cached answer of this generation and health record is returned
    without opening the snapshot; ``open_view()`` runs only when it is missing. None when the snapshot
    opened is no longer ``generation_id``."""
    scope = None if allowed is None else frozenset(allowed)
    cached = generation_store.get(generation_id, _pipeline_key(snapshot_path, _settings()[1], scope), _MISSING)
    if cached is not _MISSING:
        return cached
    view = open_view()
    try:
        return _pipeline_status(view, scope) if _generation_id(view) == generation_id else None
    finally:
        view.close()


def _pipeline_key(snapshot_path, settings_sig, scope):
    """The status line's cache key within a generation: the collector's health record and the settings reading."""
    return (_PIPELINE_STATUS, _health_signature(_live_snapshot(snapshot_path)), settings_sig, scope)


def _collection_state(result, health):
    """Overlay the collector's newer health record on the snapshot's part and decide the collection state."""
    snapshot_run_at = result["run_at"]
    if _health_is_current(health, snapshot_run_at):
        # The newer record of the same collector decides; the data times stay those of the snapshot.
        result["run_state"], result["run_at"] = health["run_state"], health["run_at"]
        result["review_rooms"] = len(health["review_rooms"])
        collection = health["collection"]
    else:
        collection = None
    missing = health.get("missing_rechecking") if collection == "incomplete" else None
    if result["run_state"] in _RUN_FAILED:
        result["collection_state"] = "failed"
    elif missing and not result["incomplete_rooms"]:
        # The collector observed in this run that every room it counts as unread is one gone from
        # MCS's list and still being re-checked: the other rooms were read, so no fetch failure.
        result["collection_state"] = "rechecking"
        result["missing_rooms"] = len(missing)
    elif collection == "incomplete" or result["incomplete_rooms"]:
        result["collection_state"] = "partial"
    elif collection == "ok" or result["collected_at"] is not None:
        result["collection_state"] = "ok"
    return result


def _last_run(view):
    """``(state, finished_at)`` of the last collection run recorded in this copy.

    Collection runs are the tick/init/deep rows. A row still open in the static copy died with the writer,
    which the next open already records as crashed. A "partial" run may be notification trouble alone, so the
    run status does not mark a partial collection: the rooms' fetch states and the collector's own verdict
    (_collection_state) do."""
    run = view.db.execute(
        "SELECT status, finished_at FROM runs WHERE status IS NOT NULL AND status != 'running'"
        " ORDER BY run_id DESC LIMIT 1").fetchone()
    if run is None:
        return "unknown", None
    return run[0] if type(run[0]) is str and len(run[0]) <= 32 else "unknown", _finite_time(run[1])


def _snapshot_pipeline(view, cfg, allowed=None):
    """``(status, complete)``: the snapshot's own part of the status (data times, room fetch states, last
    recorded run, analysis queues); ``complete`` is False when a read failed or was interrupted."""
    complete = True
    now = view.meta["generated_at"]
    result = {"observed_at": now, "collected_at": None, "collection_state": "unknown",
              "incomplete_rooms": 0, "run_at": None, "run_state": "unknown",
              "analysis_state": "unknown", "analysis_pending": 0, "analysis_failed": 0,
              "analysis_oldest_age_s": None, "analysis_reprocess": 0, "missing_rooms": 0, "review_rooms": 0}
    try:
        row = view.db.execute(
            "SELECT MAX(last_complete_fetch),"
            " SUM(CASE WHEN fetch_state='incomplete' THEN 1 ELSE 0 END)"
            " FROM patients WHERE COALESCE(is_archived,0)=0"
            " AND (:rooms IS NULL OR project_id IN (SELECT value FROM json_each(:rooms)))",
            {"rooms": None if allowed is None else json.dumps(sorted(allowed))}).fetchone()
        if row is not None:
            result["collected_at"] = _finite_time(row[0])
            result["incomplete_rooms"] = int(row[1] or 0)
        result["run_state"], result["run_at"] = _last_run(view)
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        complete = False
    try:
        if cfg is not None:
            import operational_progress
            # The status line shows unfinished work only, and finished jobs are most of the table.
            progress = operational_progress.pipeline_progress(view.db, cfg, now=now, allowed=allowed,
                                                              count_done=False)
            if progress.get("status") == "recorded":
                queues = progress["queues"]
                # A reprocess of an analysed post refines a result the reader already has: counted
                # apart, never a stall. Its rows keep the age of the post, often months.
                reprocess = sum(queues[stage].get("reprocess", 0) for stage in ("arrival", "backfill"))
                backlog = sum(queues[stage]["pending"] for stage in ("arrival", "backfill")) - reprocess
                # Jobs retired by a person's approval stay failed rows but need no action: not a fault.
                failed = sum(operational_progress.attention_count(queues[stage])
                             for stage in ("arrival", "backfill"))
                # A malformed semantic job has no known cohort, but the
                # reader still needs to know if it cannot be processed.
                if unclassified := queues.get("unclassified"):
                    failed += operational_progress.attention_count(unclassified) + unclassified["pending"]
                ages = [queues[stage].get("oldest_new_acquired_age_s")
                        for stage in ("arrival", "backfill")
                        if type(queues[stage].get("oldest_new_acquired_age_s")) in (int, float)]
                result["analysis_pending"] = backlog
                result["analysis_reprocess"] = reprocess
                result["analysis_failed"] = failed
                result["analysis_oldest_age_s"] = max(ages) if ages else None
                # Processing switched off, or kept on with no reader of its results (summary and loop
                # off): the held jobs are not run on purpose, so they are neither a stall nor a fault.
                if not progress.get("enabled", True) or progress.get("semantic_results_consumed") is False:
                    result["analysis_state"] = "disabled"
                elif failed:
                    result["analysis_state"] = "attention"
                elif backlog:
                    result["analysis_state"] = "busy"
                else:
                    result["analysis_state"] = "ok"
    except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError):
        complete = False
    return result, complete


def _signal_counts(view):
    """``({project_id: open signals}, reason)`` of this snapshot, reason None when every detector finished a
    run and every stored state is readable, else "unreadable" or "pending"; ``(None, None)`` when unreadable."""
    import mcs_signals
    gen = _generation_id(view)
    cfg = _settings()[0]
    table = _snapshot_table_exists(view, "patient_signal_stats")
    complete = None
    digest = "unreadable"
    if cfg is not None and table:
        import signal_list_stats
        try:
            digest = signal_list_stats.settings_digest(view.db, cfg)
            complete = mcs_signals.complete_eval_at(view.db)
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            return None, None      # not kept: a later request may read it
    key = ("signals", table, digest, complete)
    cached = generation_store.get(gen, key, _MISSING)
    if cached is not _MISSING:
        return cached
    stored = None
    if cfg is not None and table:
        try:
            stored = signal_list_stats.current_open_counts(view.db, cfg, complete)
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            return None, None      # not kept: a later request may read it
    if stored is not None:
        return generation_store.set(gen, key, (stored, None))
    try:
        found = mcs_signals.current_open(view.db, limit=2**31)
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return None, None      # not kept: a later request may read it
    counts = {}
    for signal in found["items"]:
        counts[signal["project_id"]] = counts.get(signal["project_id"], 0) + 1
    reason = "unreadable" if found["errors"] else "pending" if found["pipeline_last_run_at"] is None else None
    return generation_store.set(gen, key, (counts, reason))


def _open_signals(signals, project):
    """One patient's open-signal count: confirmed only after a complete readable run of every detector."""
    counts, reason = signals
    if counts is None:
        return {"count": None, "state": "failed", "reason": None}
    return {"count": counts.get(project, 0), "state": "partial" if reason else "confirmed", "reason": reason}


def patient_names(view, allowed):
    """Scoped room identities for matching. Only the reviewed display fields go to the browser."""
    return patient_channels.rooms(view.db, allowed)


def review_posts(view, allowed, project, messages):
    """Original text for a single-room round. A sibling room cannot supply a missing post."""
    require_project(project, allowed)
    parts = messages.split(",")
    if not 1 <= len(parts) <= 100 or any(not value.isascii() or not value.isdigit() or len(value) > 19
                                        or value.startswith("0") for value in parts):
        raise ValueError("bad_arguments")
    ids = [int(value) for value in parts]
    if len(set(ids)) != len(ids) or any(mid >= 2**63 for mid in ids):
        raise ValueError("bad_arguments")
    marks = ",".join("?" for _ in ids)
    rows = view.db.execute(
        "SELECT project_id,message_id,posted_at_ts,sender_name,body_text,body_state,content_hash AS source_hash FROM messages "
        f"WHERE project_id=? AND message_id IN ({marks}) AND body_state='full'", (project, *ids))
    found = {row["message_id"]: dict(row) for row in rows}
    if len(found) != len(ids):
        raise ValueError("item_not_found")
    return {"snapshot": view.meta, "project_id": project,
            "items": [{**found[mid], "body_complete": True, "body_text": _post_text(view.db, found[mid])}
                      for mid in ids]}


def _latest_posts(view, project, options):
    """Match patient_sheet.js: chronological(first timeline page).slice(-3).reverse()."""
    page = view.read("timeline", project=project, query="", limit=3, **options)
    # SQL ties NULL with INT64_MIN. The browser puts NULL last and compares numbers as doubles.
    # Only a page crossing an ambiguous boundary needs the original 50 candidates from this same view.
    if page["next_cursor"] and any(
            type(row["posted_at_ts"]) not in (int, float) or abs(row["posted_at_ts"]) >= 2**53
            or abs(row["message_id"]) >= 2**53 for row in page["items"]):
        page = view.read("timeline", project=project, query="", limit=50, **options)
        rows = page["items"]
        # Preserve the existing browser comparison for malformed, non-numeric legacy timestamps.
        if all(row["posted_at_ts"] is None or type(row["posted_at_ts"]) in (int, float) for row in rows):
            def chronological(row):
                at = row["posted_at_ts"]
                return (float(at) if at is not None else -math.inf, float(row["message_id"]))
            # Retain source order for stable browser ties (distinct IDs can round to one number).
            selected = {row["message_id"] for row in sorted(rows, key=chronological)[-3:]}
            page["items"] = [row for row in rows if row["message_id"] in selected]
    page["next_cursor"] = None
    return page


def read(view, allowed, kind, project, *, query="", cursor=None, message_id=None, side=False, latest=False):
    require_project(project, allowed)
    if latest and (kind != "timeline" or cursor is not None or query or message_id is not None):
        raise ValueError("bad_arguments")
    if side and kind != "context":
        raise ValueError("bad_arguments")
    if kind == "context":
        if query or cursor or message_id is not None:
            raise ValueError("bad_arguments")
        from mcs_util import load_config
        import mcs_view
        import patient_context_view as pcv

        projects = patient_channels.view_projects(view, allowed, project)
        view_read = getattr(type(view), "read", None)
        direct_background = (
            "read" not in getattr(view, "__dict__", {})
            and view_read is mcs_view.View.read
            and getattr(view_read, "__module__", None) == mcs_view.__name__
            and getattr(view_read, "__qualname__", None) == "View.read"
        )
        cfg = load_config() if direct_background else None
        records, statuses = [], {}
        for pid in projects:
            if direct_background:
                ev = pcv.evidence(view.db, pid, cfg=cfg)
                background = pcv.role_order(pcv.background(ev, care=None), None)
            else:
                background = view.read("patient_context", project=pid, view="background")
            records.append(_context(view, pid, background))
            if side:
                statuses[pid] = {key: background[key] for key in ("coverage", "as_of")}
        result = records[0] if len(projects) == 1 else patient_channel_view.combined_context(projects, records)
        if side:
            result["side"] = _side_panels(view, projects, statuses)
        return result
    if kind not in ("timeline", "search", "thread", "senders", "attachments", "evidence"):
        raise ValueError("unknown_view")
    projects, rooms = _channel(view, allowed, project)
    if kind in ("attachments", "evidence", "thread"):
        project = patient_channels.message_project(view.db, projects, project, message_id)
    if kind == "attachments" and view._require_message(project, message_id)["body_state"] == "deleted":
        return {"snapshot": view.meta, "project_id": project, "items": [], "next_cursor": None}
    combined = len(projects) > 1 and kind in ("timeline", "search", "senders")
    options = {"channel_projects": projects} if combined else {}
    if kind in ("timeline", "search", "senders", "thread"):
        options["chat_page"] = True
    if latest:
        result = _latest_posts(view, project, options)
    else:
        result = view.read(kind, project=project, query=query, cursor=cursor, message_id=message_id, limit=50, **options)
    if kind in ("timeline", "search", "thread", "senders", "evidence"):
        rows = [result["message"]] if kind == "evidence" else result["items"]
        reads = _PageReads(view, rows)
        messages = []
        for row in rows:
            pid = row["project_id"]
            message = _message(view, row, reads)
            if len(projects) > 1:
                message["room_kind"] = patient_channels.ROOM_TYPES[projects.index(pid)]
            messages.append(message)
        if kind == "evidence":
            # A post read again names its unit as the room's column does now (a separation included), so a
            # comparison of saved posts is decided by the pairing of this read, not the one they were saved in.
            message, = messages
            if message.get("source_hash") and table_exists(view.db, "message_revisions"):
                # Same snapshot and revision numbering as patient_context_view.state_items.
                message["source_revision"] = view.db.execute(
                    "SELECT COALESCE(MAX(seq),1) FROM message_revisions WHERE message_id=?",
                    (message["message_id"],)).fetchone()[0]
            message["unit_id"] = projects[0]
            # Every room of the unit at this read: two posts read apart compare only when each read holds both.
            message["unit_project_ids"] = list(projects)
            message["unit_kind"] = unit_kind(next((row for row in rooms if row["project_id"] == message["project_id"]), None))
            result["message"] = message
        else:
            result["items"] = messages
    elif kind == "attachments":
        # Every attachment points back to its MCS room so an original that is missing here (not fetched,
        # failed, past retention) can still be checked there. A group room's address is not derived from its ID.
        room = None if _identity(view, project)[1]["group"] else project_url(project)
        for item in result["items"]:
            item["ocr"] = _ocr(item["ocr"])
            if room is None:
                # The OCR exclusion record builds its link from the ID too; a group room shows none.
                item["ocr"].pop("original_project_url", None)
            item["mcs_url"] = room
    return result


def _context(view, project, data):
    # Allergies lead the strip: the header shows only its first groups, and a long record must not
    # push them out of sight (the rest keep the fixed category order).
    ordered = sorted(data["sections"], key=lambda section: section["category"] != "allergies")
    return {"snapshot": view.meta, "sections": [
        {"key": section["category"],
         "label": SECTION_LABELS.get(section["category"], (section["category"],))[0],
         "items": [_context_item(item, section["category"]) for item in section["items"]]}
        for section in ordered],
        "summary": [{"text": sentence["text"]} for sentence in data.get("summary") or []
                    if isinstance(sentence, dict) and isinstance(sentence.get("text"), str)],
        "as_of": data.get("as_of") if type(data.get("as_of")) in (int, float) else None,
        "analysis_incomplete": notify_views.analysis_incomplete(data),
        "status": notify_views.context_status_lines(view.db, project, data, now=view.meta["generated_at"],
                                                    next_run=True),
        "karte_summary": notify_views.karte_summary_status(view.db, project)}


def _side_panels(view, projects, statuses):
    """First five rows of each rail card. A failed card never becomes a confirmed empty result."""
    from mcs_util import load_config
    cfg, now = load_config(), view.meta["generated_at"]
    result = {}
    for section in ("signals", "replies"):
        try:
            panels = [_panel(view, pid, section, 0, "", None, None, cfg, now,
                             reply_statuses=statuses if section == "replies" else None)
                      for pid in projects]
            card = _combined_panel(projects, panels, section, 0)
            items = card.get("items") or []
            result[section] = {"items": items[:5], "notes": card.get("notes"), "empty": card.get("empty"),
                               "more": len(items) > 5 or bool(card.get("more")) or (card.get("pages") or 1) > 1}
        except (sqlite3.Error, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            result[section] = None
    return result


# A policy-rejected OCR result names its proof and policy binding; the workspace needs the state and the room.
_OCR_KEYS = ("state", "page_count", "artifact_id", "original_available", "pages", "medical",
             "reason", "original_project_url", "tables_unrecovered")


def _ocr(ocr):
    return {key: ocr[key] for key in _OCR_KEYS if key in ocr}


def _context_item(item, category):
    result = {key: item.get(key) for key in (
        "message_id", "subject", "reported_subject", "text", "posted_at_ts", "details")}
    evidence = item.get("evidence") or item.get("quote") or ""
    quote = item.get("quote") or evidence
    text = item.get("text") or ""
    result["evidence"] = evidence
    if quote != evidence:
        result.update(source_evidence=quote, scope_note="周辺文を含む原文あり")
    if len(text.splitlines()) > 1:
        result.update(text="複数行の記録（分類範囲は未確認）", details=[],
                      source_evidence=quote, scope_note="原文の分類範囲は未確認")
    lines = evidence.strip().splitlines()
    if len(lines) > 1:
        section = extract_context(evidence)
        # Only an unchanged, unassigned whole section may use its own heading as a display boundary.
        whole_section = (len(section) == 1 and section[0]["category"] == category
                         and section[0]["text"] == item.get("text")
                         and section[0]["subject"] == item.get("subject")
                         and section[0]["evidence"] == evidence.strip()
                         and item.get("reported_subject") in (None, "unspecified") and quote == evidence)
        heading = extract_context(lines[0]) if whole_section else []
        bounded = len(heading) == 1 and heading[0]["category"] == category
        if whole_section:
            result.update(text=lines[0] if bounded else "複数行の記録（分類範囲は未確認）", details=[])
        result.update(evidence=lines[0] if bounded else None, source_evidence=quote, details=[],
                      scope_note="続きあり・分類範囲は未確認" if bounded else "原文の分類範囲は未確認")
    if result["text"] != text and text not in quote:
        result["record_text"] = text
    return result


# summary_state when the rule cannot be evaluated (the settings it reads are unreadable)
SUMMARY_UNKNOWN_LABEL = "要約 " + PROCESSING_STATUS_LABELS["unknown"]


# How many of a post's attachments its card shows as tiles; the rest are counted.
ATTACHMENT_TILES = 4


class _PageReads:
    """The per-post reads of one page done once for all its posts, whichever rooms they come from: senders,
    parents present, newest replies, observed edits, who pressed each stamp, attachment OCR states and the
    settings the summary state reads. Parents and replies stay bound to the post's own room."""

    def __init__(self, view, rows, *, parent_cards=None):
        db = view.db
        ids = [row["message_id"] for row in rows]
        marks = ",".join("?" * len(ids))
        projects = sorted({row["project_id"] for row in rows})
        room_marks = ",".join("?" * len(projects))
        self.posts = {r["message_id"]: r for r in db.execute(
            "SELECT m.message_id,m.profession,m.organization,m.sender_id,m.content_hash,p.is_archived "
            f"FROM messages m LEFT JOIN patients p USING(project_id) WHERE m.message_id IN ({marks})", ids)}
        if parent_cards is not None:
            # The feed already selects each stored parent in its own room, including deleted roots.
            self.parents = parent_cards.keys()
        else:
            parents = sorted({row["parent_id"] for row in rows if row.get("parent_id")})
            self.parents = {(r[0], r[1]) for r in db.execute(
                f"SELECT project_id,message_id FROM messages WHERE project_id IN ({room_marks}) "
                f"AND message_id IN ({','.join('?' * len(parents))})", [*projects, *parents])} if parents else set()
        roots = [row["message_id"] for row in rows if not row.get("parent_id")]
        root_marks = ",".join("?" * len(roots))
        # (room, root) -> the root's newest stored reply in the same room
        self.replies = {(r["project_id"], r["parent_id"]): r for r in db.execute(
            "SELECT * FROM (SELECT project_id,parent_id,sender_id,sender_name,profession,organization,posted_at,"
            "posted_at_ts,body_state,substr(COALESCE(body_text,''),1,120) AS snippet,ROW_NUMBER() OVER (PARTITION BY parent_id,project_id ORDER BY posted_at_ts IS NULL,"
            f"posted_at_ts DESC,message_id DESC) AS _n FROM messages WHERE project_id IN ({room_marks}) "
            f"AND parent_id IN ({root_marks}) AND body_state IS NOT 'deleted') WHERE _n=1",
            [*projects, *roots])} if roots else {}
        self.undated = {(r[0], r[1]) for r in db.execute(
            f"SELECT DISTINCT project_id,parent_id FROM messages WHERE project_id IN ({room_marks}) "
            f"AND parent_id IN ({root_marks}) AND posted_at_ts IS NULL", [*projects, *roots])} if roots else set()
        self.revisions = (observed_revisions(db, tuple(projects), message_ids=ids)
                          if ids and table_exists(db, "message_revisions") else {})
        # The same batched actor read supplies both the stamp display and confirmation evidence.
        self.actors = reaction_actor_summaries(db, ids, now=view.meta["generated_at"])
        import confirmation_view
        self.confirmations = confirmation_view.confirmation_states(
            db, ids, as_of=view.meta["generated_at"],
            stamp_states={mid: self.actors[mid]["state"] for mid in ids})
        # message -> its attachment ids, and the first few files a post card shows as tiles
        self.files, self.file_tiles = {}, {}
        for r in db.execute(f"SELECT attachment_id,message_id,name,state,bytes FROM attachments "
                            f"WHERE message_id IN ({marks}) ORDER BY attachment_id", ids):
            self.files.setdefault(r[1], []).append(r[0])
            tiles = self.file_tiles.setdefault(r[1], [])
            if len(tiles) < ATTACHMENT_TILES:
                tiles.append({"attachment_id": r[0], "name": r[2], "state": r[3], "bytes": r[4]})
        self._cfg = None
        self._db = db
        # The own office's station IDs (empty when unknown), for the 自事業所宛て condition.
        self.stations = own_station_ids(db)
        # Check every available summary through the normal proof path. Only rows without
        # displayable lines need the much more expensive progress checks.
        visible = [row["message_id"] for row in rows if row.get("body_state") != "deleted"]
        candidates = message_extraction_candidates(db, visible) if len(visible) > 1 else set(visible)
        self._extraction_candidates = candidates
        sources = source_rows(db, [mid for mid in visible if mid in candidates])
        self.summaries = {}
        self._progress_ids = []
        for row in rows:
            mid = row["message_id"]
            if row.get("body_state") == "deleted":
                continue
            lines, urgency, zones = (tiered_summary(db, mid, drug_candidates=False, clarity=True, concise=True,
                                                     source=sources[mid], chat_post=row)
                                     if mid in candidates else ([], None, ()))
            parts = [part for line in lines for part in line.splitlines()]
            self.summaries[mid] = parts, urgency, zones
            if not parts:
                self._progress_ids.append(mid)
        self._progresses = None

    def cfg(self):
        """The settings the chat cards read (None when unreadable), loaded on first need."""
        if self._cfg is None:
            self._cfg = _settings()
        return self._cfg[0]

    @cached_property
    def failures(self):
        """Current-body failures for visible posts without summary lines."""
        return extraction_failures(self._db, self._progress_ids)

    def progress_state(self, mid):
        """The post's extraction progress, evaluated for the page at once on first use."""
        if self._progresses is None:
            import extraction_progress
            marks = ",".join("?" * len(self._progress_ids))
            found = {r["message_id"]: r for r in self._db.execute(
                f"SELECT * FROM messages WHERE message_id IN ({marks})", self._progress_ids)}
            rows = [found[mid] for mid in self._progress_ids if mid in found]
            self._progresses = extraction_progress.message_progresses(
                self._db, rows, cfg=self.cfg(), extraction_candidates=self._extraction_candidates)
        return self._progresses.get(mid)


def _summary_zones(zones, body):
    """The tiered summary's zones for the screen. Each item lists where the shown body words it,
    as UTF-16 offsets (the unit of a JavaScript string); a quote the body does not hold at that place is left out."""
    def spans(item):
        merged = []
        for start, end in sorted({(ref.start, ref.end) for row in item.rows for ref in row.evidence_refs
                                  if ref.start is not None and body[ref.start:ref.end] == ref.quote}):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        return [[len(body[:start].encode("utf-16-le")) // 2, len(body[:end].encode("utf-16-le")) // 2]
                for start, end in merged]
    def supporting(zone):
        # Keep carried warnings, flagged lab results, requests, medication and
        # uncertain subjects visible. Do not infer a row's role from its Japanese text.
        return zone.key in {"measurements", "condition", "services", "life"} and all(
            item.rows and all(row.subject == "patient" and not row.fields.get("flag") for row in item.rows)
            for item in zone.items)

    return [{"key": zone.key, "label": zone.label, "more": zone.more, "supporting": supporting(zone),
             "is_summary": zone.is_summary,
             "total": zone.total if zone.total is not None else len(zone.items) + zone.more,
             "items": [{"text": item.text, "inline": item.inline, "spans": spans(item)} for item in zone.items]}
            for zone in zones]


def _post_text(db, row):
    """Keep the exact chat text, including missing and empty states. Attachments require a separate read."""
    body = None if row.get("body_state") == "deleted" else row.get("body_text")
    return original_post_text(db, row["message_id"], row, include_attachments=False) if body else body


def _message(view, row, reads):
    keys = ("message_id", "project_id", "parent_id", "sender_name", "posted_at",
            "posted_at_ts", "body_state", "body_complete", "reply_count", "stored_replies",
            "attachments", "metadata_flags", "reaction_actors", "physician_viewed",
            "patient_context")
    db, mid, deleted = view.db, row["message_id"], row.get("body_state") == "deleted"
    result = {key: row.get(key) for key in keys}
    result["patient_context"] = [_context_item(item, item["category"])
                                 for item in row.get("patient_context") or []]
    result["parent_available"] = not row.get("parent_id") or (row["project_id"], row["parent_id"]) in reads.parents
    result["body_text"] = _post_text(db, row)
    result["summary_lines"], urgency, zones = reads.summaries.pop(mid, ([], None, ()))
    result["summary_zones"] = _summary_zones(zones, result["body_text"] or "")
    post = reads.posts[mid]
    if row.get("body_state") == "full":
        result["source_hash"] = post["content_hash"]
    result.update(profession=post["profession"], organization=post["organization"], sender_key=_sender_key(post["sender_id"]),
                  sender_self=row["is_self_sender"], sender_own_station=row["is_own_station_sender"])
    own = row["is_self_sender"]
    metadata = {**row["message_metadata"], "own_post": own}
    # Who pressed each stamp, for every post as on the chat thread (one's own post counts others only).
    actors = row.get("reaction_actors") or reads.actors[mid]
    stamps = _stamps(metadata, actors)
    result["stamps"] = stamps
    # A later actor fetch can reflect a different count. Keep the captured totals and the separately
    # dated list, without attaching those names to the capture's observation time.
    mismatch = stamps["actors"].get("count_mismatch")
    result["stamp_line"] = (thread_stamp_line(metadata, {**actors, "actors": []} if mismatch else actors)
                            if stamps["counts"] != [] or metadata["last_error"] or mismatch else "")
    # The stamp approval must refer to this read, even if a newer snapshot is adopted before the click.
    result["generation_id"] = _generation_id(view)
    if post["is_archived"]:
        result["stamps"]["archived"] = True
    result["flags"] = flags(metadata, view._identity()[0])
    # True / False only on observed mentions and known own stations; None is "cannot tell", never "no".
    result["mention_own_station"] = mentions_own_station(metadata, reads.stations)
    result["summary_state"] = None if deleted else "done" if result["summary_lines"] else _summary_state(mid, reads)
    confirmation_state = reads.confirmations.get(mid, {})
    result["confirmations"] = confirmation_state.get("confirmations", [])
    result["confirmation_indeterminate"] = confirmation_state.get("indeterminate", False)
    result["urgency"] = _urgency(urgency)
    result["last_reply"] = None if row.get("parent_id") else _last_reply(view, row, reads)
    result["attachments_ocr"] = _attachments_ocr(db, row["project_id"], [] if deleted else reads.files.get(mid, []),
                                                 reads)
    # Each answer gets its own rows: the server marks the images this reader may see inline.
    result["attachment_files"] = [] if deleted else [dict(file) for file in reads.file_tiles.get(mid, [])]
    revision = reads.revisions.get(mid)
    result["change_observed_at"] = revision[1] if revision and revision[0] == "full" else None
    result["deleted_observed_at"] = revision[1] if revision and revision[0] == "deleted" else None
    if deleted:
        result.update(summary_lines=[], summary_zones=[], stamp_line="", patient_context=[], attachments=[],
                      attachments_ocr=[], stamps=None, flags=None, summary_state=None, urgency=None,
                      mention_own_station=None)
    result["summary_state_label"] = (None if result["summary_state"] in (None, "done") else
                                     SUMMARY_UNKNOWN_LABEL if result["summary_state"] == "unknown"
                                     else "要約 " + SUMMARY_EMPTY_LABELS[result["summary_state"]])
    return result


# Keyed per server process: a poster's key cannot be recomputed from the staff ID outside it.
_SENDER_KEY_SECRET = secrets.token_bytes(32)


def _sender_key(sender_id):
    """An opaque key that is equal for the same poster within this process (for grouping consecutive
    posts), or None when the poster is unknown; never the staff ID or name."""
    if sender_id is None:
        return None
    return hmac.new(_SENDER_KEY_SECRET, str(sender_id).encode(), hashlib.sha256).hexdigest()[:16]


def _summary_state(mid, reads):
    """An extraction may be complete without a statement suitable for the summary."""
    cfg = reads.cfg()
    if cfg is None:
        return "unknown"
    progress = reads.progress_state(mid)
    failed = mid in reads.failures
    if not failed and progress and progress["state"] == "complete":
        return "done"
    return summary_empty_reason(progress, failed=failed)


def _attachments_ocr(db, project, attachment_ids, reads):
    """``[{state, count}]`` of the post's attachments' OCR states, or None when the settings that decide a
    policy exclusion cannot be read. A state whose documents left tables unrecovered also carries
    ``tables_unrecovered``."""
    from attachment_ocr import view as ocr_view

    if not attachment_ids:
        return []
    cfg = reads.cfg()
    if cfg is None:
        return None
    groups = {}
    for attachment_id in attachment_ids:
        status = ocr_view(db, attachment_id, project_id=project, cfg=cfg)
        group = groups.setdefault(status["state"], {"state": status["state"], "count": 0})
        group["count"] += 1
        if status.get("tables_unrecovered"):
            group["tables_unrecovered"] = group.get("tables_unrecovered", 0) + status["tables_unrecovered"]
    return list(groups.values())


def _stamps(metadata, actors):
    """Stamp counts (others only on one's own post), one's own presses and who pressed, each with its state."""
    counts = stamp_counts(metadata)
    observed = metadata["reactions_status"] == "observed"
    actors = actors or {}
    complete_at = actors.get("complete_at")
    names = {"state": actors.get("state") or "not_fetched",
             "observed_at": complete_at if type(complete_at) in (int, float) else None,
             "items": []}
    if names["observed_at"] is not None:
        names["items"] = [{"emoji": STAMP_EMOJI.get(actor.get("reaction_type"), "❔"),
                           "name": actor.get("name") if isinstance(actor.get("name"), str) else None,
                           "profession": actor.get("profession") if isinstance(actor.get("profession"), str) else None,
                           "self": actor.get("self") is True}
                          for actor in actors.get("actors") or []]
        if observed and names["state"] != "not_fetched":
            # Match the scope of stamp_counts: your own reaction is shown separately on your posts.
            listed = Counter(item["emoji"] for item in names["items"]
                             if not (metadata.get("own_post") and item["self"]))
            if listed != counts:
                names["count_mismatch"] = True
    return {"state": metadata["reactions_status"], "refresh_failed": bool(metadata["last_error"]),
            "observed_at": metadata["reactions_observed_at"],
            "counts": None if counts is None else [{"emoji": emoji, "count": n} for emoji, n in counts.items()],
            "self": self_stamps(metadata) if observed else None,
            "own_state": own_observation(metadata)["state"], "actors": names}


def _urgency(details):
    """The urgency the post's summary words (tiered_summary's reading), as fields."""
    if details is None:
        return None
    level = {"llm": "high", "rule": "flag"}.get(details["source"])
    review = ("urgent_request" if details["kind"] == "request" else
              "subject_unconfirmed" if details["held"] else None)
    if level is None and review is None:
        return None
    return {"level": level, "label": URGENCY_PLAIN.get(details["source"]),
            "reasons": list(details["reasons"]) if level else [],
            "qc_note": details["qc_note"] if level == "high" else "",
            "review": review, "review_label": {"urgent_request": URGENT_REQUEST_LINE,
                                               "subject_unconfirmed": URGENCY_REVIEW_LINE}.get(review)}


def _last_reply(view, row, reads):
    """The newest stored reply of a root post with its opening text, and whether every reply is stored and dated."""
    key = (row["project_id"], row["message_id"])
    reply = reads.replies.get(key)
    if reply is None:
        return None
    undated = key in reads.undated
    total = row.get("reply_count")
    return {"sender_name": reply["sender_name"], "profession": reply["profession"],
            "organization": reply["organization"], "posted_at": reply["posted_at"],
            "posted_at_ts": reply["posted_at_ts"], "snippet": reply["snippet"], "body_state": reply["body_state"],
            "self": is_self_message(view.db, reply["sender_id"], self_id=view._identity()[0]),
            "complete": type(total) is int and row.get("stored_replies", 0) >= total and not undated}


DRUG_FIELDS = ("code", "code_system", "name", "generic_name", "unit")


def _catalog_products(cfg, query):
    """Project catalog results without ledger-specific marks, keeping the count past the cut."""
    import drug_catalog

    page = drug_catalog.search_page(cfg, query, limit=20, include_status=True)
    return {"status": page["status"], "more": page["more"],
            "items": [{key: item[key] for key in DRUG_FIELDS} for item in page["items"]]}


def drugs(query):
    """Products in the approved medicine dictionary for a prescription line, and why there may be none."""
    from mcs_util import load_config

    page = _catalog_products(load_config(), query)
    return {"status": page["status"], "items": page["items"]}


def sections():
    return {"items": [{"key": key, "label": label} for key, label in PANEL_LABELS.items()]}


def panel(view, allowed, project, section, *, page=0, role="", message_id=None, since=None, state_item=None,
          since_label="前回の訪問"):
    """One patient view rendered by the same notify_views projection the chat cards use.

    ``since`` (a visit sheet's last visit) is for the patient-context sections only."""
    from mcs_util import load_config

    require_project(project, allowed)
    if type(page) is not int or not 0 <= page <= 100000 or role not in notify_views.CONTEXT_ROLES:
        raise ValueError("bad_arguments")
    if (section == "meds") != (message_id is not None) or since is not None and section not in CONTEXT_PANELS:
        raise ValueError("bad_arguments")
    cfg, now = load_config(), view.meta["generated_at"]
    projects, rows = _channel(view, allowed, project)
    extra = {}
    if state_item is not None:
        if section != "states":
            raise ValueError("bad_arguments")
        extra.update(state_item=state_item, project_id=project)
    if section == "changes":
        extra["unit_kind"] = unit_kind(next((row for row in rows if row["project_id"] == projects[0]), None))
    if section == "meds":
        project = patient_channels.message_project(view.db, projects, project, message_id)
        projects = (project,)
        extra["project_id"] = project
    panels = [_panel(view, pid, section, page, role, message_id, since, cfg, now, state_item=state_item,
                     since_label=since_label) for pid in projects]
    if len(panels) > 1:
        extra["project_ids"] = list(projects)
    if section == "states":
        extra["freshness"] = [{"project_id": pid, **panel["freshness"]} for pid, panel in zip(projects, panels, strict=True)]
    data = _combined_panel(projects, panels, section, page)
    return {"snapshot": view.meta, "section": section, "panel": data, **extra}


def _combined_panel(projects, panels, section, page):
    if len(panels) == 1:
        return panels[0]
    return patient_channel_view.combined_panel(projects, panels, PANEL_LABELS[section], page)


def _panel(view, project, section, page, role, message_id, since, cfg, now, *, reply_statuses=None, state_item=None,
           since_label="前回の訪問"):
    import patient_brief

    if section == "meds":
        view._require_message(project, message_id)
        result = notify_views.meds_view(view.db, project, message_id, page=page, cfg=cfg)
    elif section == "summary":
        result = patient_brief.section(view.db, project, "background", cfg=cfg, now=now, since=None,
                                       role=role, page=page, since_label=since_label)
    elif section == "signals":
        result = _signals(view, project, page=page)
    elif section == "measurements":
        result = _measurements_panel(view, project, page, cfg)
    elif section in CONTEXT_PANELS:
        # Without a visit to count from, changes compare against the first-view baseline.
        result = patient_brief.section(view.db, project, section, cfg=cfg, now=now, since=since, role=role, page=page,
                                       reply_statuses=reply_statuses, state_item=state_item, since_label=since_label)
    else:
        raise ValueError("unknown_view")
    items = [{key: item.get(key) for key in patient_brief.ITEM_KEYS}
             for item in result.get("items") or [] if item.get("project_id", project) == project]
    return {
        **{key: result.get(key) for key in ("title", "body", "head", "empty", "more", "notes", "page", "pages")},
        **{key: result[key] for key in ("freshness", *patient_channel_view.ROW_FIELDS, *patient_brief.COUNT_KEYS) if key in result},
        "items": items}


def brief(view, allowed, project, *, since=None, since_label="前回の訪問"):
    """The MCS part of a visit sheet: the patient's visit-time views and open signals since the last visit."""
    from mcs_util import load_config
    import patient_brief

    require_project(project, allowed)
    projects = patient_channels.view_projects(view, allowed, project)
    cfg = load_config()
    records = [patient_brief.visit_brief(view, pid, cfg=cfg, since=since, since_label=since_label) for pid in projects]
    sections = [[*record["sections"], record["signals"]] for record in records]
    if len(projects) == 1:
        return {"snapshot": view.meta, "since": since, "sections": sections[0]}
    return {"snapshot": view.meta, "since": since, "project_ids": list(projects),
            "sections": [{"key": a["key"], "label": a["label"],
                          **patient_channel_view.combined_panel(projects, (a, b), a["label"])}
                         for a, b in zip(*sections, strict=True)]}


def _signals(view, project, *, page=0):
    import patient_brief

    return patient_brief.open_signals(view.db, project, page=page)


def care_review(view, allowed, project):
    """The patient review queues of one linked channel, merged across its integrated rooms."""
    require_project(project, allowed)
    import patient_review_view

    from mcs_util import load_config

    projects = patient_channels.view_projects(view, allowed, project)
    cfg = load_config()
    records = [patient_review_view.review(view.db, pid, cfg=cfg) for pid in projects]
    if len(records) == 1:
        return {"snapshot": view.meta, "review": records[0]}
    sections = []
    for index, (key, label) in enumerate(patient_review_view.REVIEW_SECTIONS):
        rows = []
        total = 0
        for record in records:
            part = record["sections"][index]
            rows.extend(part["items"])
            total += part["total"]
        rows.sort(key=lambda row: (row.get("posted_at_ts") or 0, row.get("message_id") or 0), reverse=True)
        rows = rows[:patient_review_view.REVIEW_LIMIT]
        sections.append({"key": key, "label": label, "items": rows, "total": total,
                         "truncated": total > len(rows), "limit": patient_review_view.REVIEW_LIMIT})
    status = []
    for pid, record in zip(projects, records, strict=True):
        status.extend(f"MCS ID {pid}: {line}" for line in record["status"])
    as_of = [record.get("as_of") for record in records if record.get("as_of") is not None]
    review = {"project_id": projects[0], "as_of": max(as_of) if as_of else None,
              "analysis_incomplete": any(record["analysis_incomplete"] for record in records),
              "measurements": patient_review_view.merge_measurements([r["measurements"] for r in records]),
              "status": status, "sections": sections}
    return {"snapshot": view.meta, "project_ids": list(projects), "review": review}


def counts(view, allowed, project):
    """Heading counts of one patient: open signals and request replies, each with whether it is confirmed."""
    require_project(project, allowed)
    projects = patient_channels.view_projects(view, allowed, project)
    return {"snapshot": view.meta, **_channel_counts(view, projects, _signal_counts(view), _settings())}


def _channel_counts(view, projects, signals, settings, *, judge_analysis=True):
    if len(projects) == 1:
        return {"open_signals": _open_signals(signals, projects[0]),
                "replies": _replies(view, projects[0], settings, judge_analysis=judge_analysis)}
    combined = patient_channel_view.combined_counts(
        [_open_signals(signals, pid) for pid in projects],
        [_replies(view, pid, settings, judge_analysis=judge_analysis) for pid in projects])
    return {"project_ids": list(projects), **combined}


def _settings():
    """``(settings, signature)`` the chat cards read: the defaults when config.json is missing, ``None`` when
    it is unreadable; the signature tells one reading of the settings from another."""
    from mcs_util import config_read_state

    cfg, state = config_read_state()
    if state == "unreadable":
        return None, "unreadable"
    from mcs_util import coverage_cfg_fingerprint
    return cfg, coverage_cfg_fingerprint(cfg)


def _stored_reply_row(view, project, cfg):
    """The valid stored count row for this settings reading, once per snapshot generation."""
    if cfg is None:
        return None
    import patient_list_stats
    digest = patient_list_stats.settings_digest(cfg)
    gen = _generation_id(view)
    key = ("reply-stats", project, digest)
    row = generation_store.get(gen, key, _MISSING)
    if row is _MISSING:
        row = _current_reply_rows(view, [project], digest).get(project)
        generation_store.set_bounded(gen, key, row, group="reply-stats", limit=_MAX_REPLY_STATS_ENTRIES)
    # The generation can outlive the row's expiry; an expired row is not a count.
    return row if row is not None and time.time() < row["valid_until"] else None


def _replies(view, project, settings, *, judge_analysis=True):
    """One patient's request-reply counts, read from the derived rows when current and otherwise
    built once per snapshot generation and reading of the settings.

    The patient list passes ``judge_analysis=False``: proving the analysis complete is a per-patient
    scan of the room's sources that no derived row carries, so a list row keeps its counts as a lower
    bound (``partial``) until the room is opened in this generation, then shows the opened reading."""
    gen = _generation_id(view)
    key = ("replies", project, settings[1])
    # Reply matching depends on the clock, so a kept result lasts until its evaluation expires.
    now = time.time()
    cached_replies = _fresh_reply_entry(gen, key, now)
    if cached_replies is not None:
        return cached_replies[0]
    counted = ("reply-counts", project, settings[1])
    cached_counts = _fresh_reply_entry(gen, counted, now)
    if cached_counts is not None:
        counts, valid_until = cached_counts
    else:
        counts, kept, valid_until = _count_replies(view, project, settings[0])
        if not kept:
            return counts
        generation_store.set_bounded(gen, counted, (counts, valid_until),
                                     group="reply-counts", limit=_MAX_REPLIES_ENTRIES)
    if counts["state"] == "failed" or not judge_analysis:
        return counts
    pending, kept = _analysis_pending(view, project, settings[0])
    replies = {**counts, "state": "partial" if pending else "observed"}
    if kept:
        generation_store.set_bounded(gen, key, (replies, valid_until),
                                     group="replies", limit=_MAX_REPLIES_ENTRIES)
    return replies


def _stored_reply_counts(view, project, cfg):
    """``(requests, not_found, unknown, valid_until)`` built ahead of the request, or None: the derive
    step's proof-bound row first, then the snapshot's publish-time row (unused when it has no expiry)."""
    stored = _stored_reply_row(view, project, cfg)
    if stored is not None:
        return stored["requests"], stored["not_found"], stored["unknown"], stored["valid_until"]
    if not _reply_counts_expire(view):
        return None
    row = view.db.execute("SELECT requests,not_found,unknown,valid_until FROM patient_reply_counts "
                          "WHERE project_id=? AND valid_until>?", (project, time.time())).fetchone()
    return tuple(row) if row is not None else None


def _count_replies(view, project, cfg):
    """``(counts, whether every read succeeded, when the evaluation expires)`` of the 連絡・返答の確認
    card's requests, ``state`` ``partial`` (a lower bound until the analysis is judged) or ``failed``."""
    import patient_context_view as pcv

    counts = _stored_reply_counts(view, project, cfg)
    if counts is not None:
        requests_total, not_found, unknown, valid_until = counts
    else:
        try:
            talk = pcv.replies(view.db, project)
        except sqlite3.OperationalError:
            # Possibly transient (busy/locked): retry on the next read instead of caching.
            return {"requests": None, "not_found": None, "unknown": None, "state": "failed"}, False, None
        except (sqlite3.Error, ValueError, TypeError, KeyError, RecursionError):
            # Deterministic on one immutable snapshot: cache the failure instead of
            # rescanning every message of a broken patient on every list redraw.
            return {"requests": None, "not_found": None, "unknown": None, "state": "failed"}, True, math.inf
        waiting = pcv._open_requests(talk)
        requests_total, not_found, unknown = len(talk["items"]), len(waiting["unanswered"]), len(waiting["reply_unknown"])
        valid_until = talk.get("valid_until")
        if type(valid_until) not in (int, float):
            valid_until = -math.inf      # an evaluation without a known expiry is not kept
    return ({"requests": requests_total, "not_found": not_found, "unknown": unknown, "state": "partial"},
            True, valid_until)


def _analysis_pending(view, project, cfg):
    """``(whether the analysis is unfinished, whether that judgment can be kept)``: while it is unfinished a
    request may not be recognised yet, so the counts are a lower bound, as the 連絡・返答の確認 card says.
    Without readable settings (``cfg`` None) completeness cannot be judged."""
    try:
        if cfg is None:
            return True, True
        import patient_context_refresh
        inference = patient_context_refresh.inference_coverage(view.db, project, cfg)
        return notify_views.analysis_incomplete({"coverage": {"inference": inference}}), True
    except sqlite3.OperationalError:
        return True, False
    except (sqlite3.Error, ValueError, TypeError, KeyError, RecursionError):
        # Deterministic on one immutable snapshot: cache the lower-bound state.
        return True, True


# Rows shown per registered dataset; rows_total says how many the record holds.
REGISTERED_ROWS = 200


def registered(view, allowed, project, *, position=None):
    """MCS registered clinical data (medication periods, observation items and values), a record kept
    apart from chat: every dataset with its acquisition state; the care team is not included."""
    from mcs_util import config_read_state
    from project_metadata_contract import REFERENCE_FIELDS
    from registered_data import registered_data

    require_project(project, allowed)
    # The collector runs without a config.json on the defaults (collection off); an unreadable one says nothing.
    cfg, config_state = config_read_state()
    config = {"collection_enabled": (cfg.get("clinical_metadata") is True if config_state == "read" else
                                     False if config_state == "missing" else None),
              "collection_reason": "config_missing" if config_state == "missing" else None,
              "config_state": config_state}
    # Only the authorized medical room has chart-level datasets.
    projects = patient_channels.view_projects(view, allowed, project)
    if len(projects) > 1:
        config["project_id"] = projects[0]
    data = registered_data(view.db, "detail", projects[0], None, unfetched_items=True)
    if data is None:
        return {"snapshot": view.meta, "state": "unavailable", **config, "datasets": []}
    records = data["records"]
    start = 0
    if position is not None:
        # Ordinals only address the rows the authorized reader has already validated.
        # Never fall back to a neighbouring item if the target has disappeared.
        index, row = position
        if (type(index) is not int or not 0 <= index < len(records) or type(row) is not int
                or not 0 <= row < len(records[index].get("rows") or [])):
            raise ValueError("cursor_scope_or_generation_changed")
        records = [records[index]]
        start = row // REGISTERED_ROWS * REGISTERED_ROWS
        config.update(dataset_index=index, row_start=start)
    datasets = []
    for record in records:
        definition = record.get("definition") or {}
        lab = definition.get("lab_test_item") or {}
        rows = record.get("rows") or []
        datasets.append({
            "dataset": record["dataset"], "label": notify_views.REGISTERED_NAMES[record["dataset"]],
            "state": record["state"], "state_label": notify_views.REGISTERED_STATES.get(record["state"], "未確認"),
            "reason": record.get("reason"), "last_complete_at": record.get("last_complete_at"),
            "attempted_at": record.get("attempted_at"), "historical": record.get("historical") is True,
            "item": ({"name": lab.get("name"), "unit": lab.get("unit"),
                      "reference": {key: definition[key] for key in REFERENCE_FIELDS
                                    if definition.get(key) is not None}}
                     if record["dataset"] == "observation_values" else None),
            "rows_total": len(rows), "rows": [_registered_row(record["dataset"], row)
                                              for row in rows[start:start + REGISTERED_ROWS]]})
    return {"snapshot": view.meta, "state": "listed" if datasets else "not_linked", **config,
            "datasets": datasets}


def _registered_row(dataset, row):
    """A registered row without MCS internal IDs."""
    from project_metadata_contract import REFERENCE_FIELDS

    if dataset == "medication_periods":
        return {"begin_date": row.get("begin_date"), "end_date": row.get("end_date"),
                "medicines": [m.get("name") for m in row.get("medicine_informations") or []]}
    if dataset == "observation_items":
        lab = row.get("lab_test_item") or {}
        return {"name": lab.get("name"), "unit": lab.get("unit"),
                "reference": {key: row[key] for key in REFERENCE_FIELDS if row.get(key) is not None}}
    return {"issued_at": row.get("observation_issued_at"),
            **{key: row.get(key) for key in ("scalar", "max", "min", "left", "right")}}


# What one search range leaves unsearched: attachments without finished OCR, sources without a readable body,
# and matches whose category cannot be judged before analysis.
SKIPPED_KEYS = ("ocr_pending", "body_unavailable", "unclassified")


def _search_hit(item, projects=()):
    """Keep the display range and the same OCR record id exposed by the scoped attachments view."""
    hit = {key: item[key] for key in ("text", "message_id", "source", "page", "byline",
                                      "original_available", "excerpt")}
    if len(projects) > 1:
        hit.update(project_id=item["project_id"], room_kind=patient_channels.ROOM_TYPES[projects.index(item["project_id"])])
    if item.get("source_span"):
        hit["source_span"] = item["source_span"]
    # Different files on the same post often share a name and page number.
    # Never forward the internal reference, source binding or document text here.
    if item["source"] == "attachment_ocr":
        kind, artifact, page = original_source_keys.parse(item["source_ref"]["key"])
        if kind == "attachment_ocr" and page == item["page"]:
            hit["artifact_id"] = artifact
    return hit


def source_search(view, allowed, project, query, *, cursor=None):
    """Search the patient's stored posts and attachment OCR text with the chat cards' 🔎 projection,
    saying what was not searched (unscanned range, pending OCR, unavailable bodies, OCR disabled)."""
    require_project(project, allowed)
    position = None
    if cursor:
        try:
            position = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")))
        except (ValueError, UnicodeError, binascii.Error, RecursionError):
            raise ValueError("search_cursor_invalid") from None
    projects = patient_channels.view_projects(view, allowed, project)
    channel = {"project_ids": list(projects)} if len(projects) > 1 else {}
    group = (project_identity(view.db, project) or {}).get("group") is True
    try:
        # A group room's MCS address is not derived from its ID, so its head line carries no link.
        cfg = _settings()[0]
        result = notify_views.patient_search_view(view.db, project, query, cfg=cfg or {}, cursor=position,
                                                  keep_message_id=True, room_link=not group,
                                                  settings_unreadable=cfg is None,
                                                  **({"channel_projects": projects} if channel else {}))
    except ValueError as exc:
        # parse_query's bad_query is a query that is not text, is too long, or has no search word left:
        # only the last (blank, punctuation, filters only) is an empty search.
        if str(exc) == "bad_query" and isinstance(query, str) and len(query) <= QUERY_LIMIT:
            raise ValueError("search_query_empty") from None
        if str(exc) != "patient_scope_unavailable":
            raise
        # Original sources of an archived or no-longer-permitted room are not read for search.
        return {"snapshot": view.meta, **channel, "state": "unavailable", "title": None, "head": [], "items": [], "notes": [],
                "empty": notify_views.SEARCH_SCOPE_UNAVAILABLE,
                "range_complete": False, "next_cursor": None}
    next_cursor = result["next_cursor"]
    return {"snapshot": view.meta, **channel, "state": "searched", "title": result["title"], "head": result["head"],
            "query_note": result["query_note"],
            "items": [_search_hit(item, projects) for item in result["items"]],
            # this range's unsearched material by kind, for adding up across 「続きを検索」 ranges
            "skipped": {key: result["skipped"][key] for key in SKIPPED_KEYS},
            "notes": result["notes"], "empty": result["empty"], "range_complete": result["range_complete"],
            "next_cursor": None if next_cursor is None else base64.urlsafe_b64encode(
                json.dumps(next_cursor, separators=(",", ":")).encode()).decode()}


_MEASUREMENT_PAGE_SIZE = 20
_MEASUREMENTS_REUSE_S = generation_store.PROJECTION_REUSE_S
_MEASUREMENTS_KEPT = generation_store.PROJECTION_KEPT
SEARCH_ALL_SECONDS = 2.0
SEARCH_ALL_COVERAGE_SECONDS = 0.5


def verified_measurements(view, project, cfg, *, checkpoint=None):
    """The measurement card and search use the same source, subject and correction checks.

    Without a checkpoint, a completed read on one published snapshot may be reused briefly;
    checkpointed or witnessed reads keep their caller's bounds and are never stored."""
    cfg = cfg or {}
    if checkpoint is not None:
        return _verified_measurements(view, project, cfg, checkpoint=checkpoint)
    return generation_store.reuse_projection(
        view.db, "local_chat_measurements", project, cfg,
        lambda: _verified_measurements(view, project, cfg),
        ttl_s=_MEASUREMENTS_REUSE_S, limit=_MEASUREMENTS_KEPT,
        now=lambda: time.monotonic())


def _verified_measurements(view, project, cfg, *, checkpoint=None):
    import measurement_reader

    if not measurement_reader.patient_scope_valid(view.db, project):
        return {}
    raw = measurement_reader.read_measurements(view.db, project, cfg=cfg, checkpoint=checkpoint)
    coverage = raw.get("coverage") or {}
    proj_cov = raw.get("projection_coverage") or {}
    if coverage.get("reader_state") != "bounded" or coverage.get("scope_state") != "observed":
        reason = coverage.get("reader_state")
        measurement = {"project_id": project, "items": [], "reason": reason}
    elif (coverage.get("deleted") or coverage.get("incomplete") or coverage.get("truncated")
          or coverage.get("correction_candidates") or coverage.get("invalid_items")
          or proj_cov.get("invalid_count")):
        measurement = {"project_id": project, "items": [], "reason": "source_relation_unconfirmed"}
    else:
        verified = [
            {key: item.get(key) for key in (
                "project_id", "message_id", "state", "kind", "key", "name", "value", "unit", "condition",
                "measured_on", "posted_at")}
            for item in raw.get("records") or []
            if (item.get("project_id") == project and item.get("state") in ("observed", "history")
                and item.get("subject") == "patient"
                and item.get("verification") == "quote_supported")
        ]
        measurement = ({"project_id": project, "items": verified}
                       if verified else {"project_id": project, "items": [], "reason": "observations_unavailable"})
    return measurement


def _measurements_panel(view, project, page, cfg):
    """Source-bound measurement view for one authorized patient."""
    measurement = verified_measurements(view, project, cfg)
    rendered = notify_views.patient_context_list(
        view.db, project, "measurements", cfg=cfg or {}, since=None, now=view.meta["generated_at"],
        measurement=measurement)
    if not measurement:
        return rendered
    all_items = rendered.get("items") or []
    src_items = measurement.get("items") or []
    for rendered_row, src_row in zip(all_items, src_items):
        src_row["name"] = notify_views.measurement_name(src_row)
        if src_row.get("message_id") is not None:
            rendered_row["message_id"] = src_row["message_id"]
    total = len(all_items)
    pages = max(1, (total + _MEASUREMENT_PAGE_SIZE - 1) // _MEASUREMENT_PAGE_SIZE)
    cur = min(page, pages - 1)
    start = cur * _MEASUREMENT_PAGE_SIZE
    end = start + _MEASUREMENT_PAGE_SIZE
    return {**rendered, "items": all_items[start:end], "measurements": src_items[start:end],
            "page": cur, "pages": pages, "more": max(0, total - end)}


def _ocr_match_page(pages, terms):
    """Return (page_number, text) of the first validated OCR page holding every term."""

    for entry in pages:
        if _contains_search_terms(entry["text"], terms):
            return entry["page"], entry["text"]
    return None, ""


def _search_hit_fields(row):
    return {field: row[field] for field in (
        "project_id", "patient_name", "message_id", "sender_name", "posted_at", "posted_at_ts")}


def _rank_post(results, row, pages=None):
    """One result per authorized source. Only original post text or a validated page supplies its offsets."""
    names = (row["patient_name"], row["sender_name"])
    if pages is None:
        text = row["body_text"]
        match = results.query.match("", text, names=names)
        if match:
            results.keep("chat", match, text=text, at=row["posted_at_ts"], page=None, artifact_id=None,
                         load_fields=lambda: _search_hit_fields(row))
        return
    best = None
    for entry in pages:
        if not entry["text"]:
            continue
        match = results.query.match("", entry["text"], names=names)
        # A room or sender name alone does not identify a particular OCR page.
        if match and match[1] != "name" and (best is None or match[0] > best[0][0]):
            best = match, entry
    if best:
        match, entry = best
        results.keep("attachment_ocr", match, text=entry["text"], at=row["posted_at_ts"],
                     page=entry["page"], artifact_id=row["artifact_id"], load_fields=lambda: _search_hit_fields(row))


def search_all(view, allowed, query, *, limit=50, ranked=None):
    """Search across the authorized scope within one bounded statement time.

    A scan that reaches its deadline is not a zero-match answer: it returns no unverified
    rows and marks the scan interrupted so the screen can say the search did not finish.
    The grouped search retains its already verified hits. Older readers still get one newest-first page."""
    if ranked is not None:
        ranked.include("chat", "attachment_ocr")
    deadline = time.monotonic() + SEARCH_ALL_SECONDS
    import sql_deadline
    sql_deadline.stop_at(view.db, deadline, steps=1000, clock=time.monotonic)
    try:
        return _search_all(view, allowed, query, limit=limit, deadline=deadline, ranked=ranked)
    except sqlite3.OperationalError as error:
        if "interrupted" not in str(error).lower() or time.monotonic() < deadline:
            raise
    finally:
        sql_deadline.release(view.db)
    trimmed = query.strip() if isinstance(query, str) and len(query) <= QUERY_LIMIT else ""
    answered_limit = limit if type(limit) is int and 1 <= limit <= SEARCH_ALL_LIMIT else SEARCH_ALL_LIMIT
    coverage = {"range_complete": False, "rooms_incomplete": 0, "body_unavailable": 0,
                "ocr_pending": 0, "scan_interrupted": True}
    return {"snapshot": view.meta, "query": trimmed, "limit": answered_limit, "truncated": True,
            "scan_interrupted": True, "items": [], "coverage": coverage}


def incomplete_room_count(view, patient_sql, scope_sql):
    """Use the same history boundary for post text, OCR and original file names."""
    patient_columns = {row[1] for row in view.db.execute("PRAGMA table_info(patients)")}
    history_sql = " OR COALESCE(p.history_floor, 0) != -1" if "history_floor" in patient_columns else ""
    return view.db.execute(
        f"SELECT count(*) FROM patients p WHERE {patient_sql}"
        f" AND (COALESCE(p.fetch_state, '') != 'complete'{history_sql}){scope_sql}").fetchone()[0]


def _search_all_coverage(view, patient_sql, scope_sql, ocr_pending):
    """Best-effort counts of material the cross-patient search could not inspect."""
    rooms_incomplete = incomplete_room_count(view, patient_sql, scope_sql)
    body_unavailable = view.db.execute(
        "SELECT count(*) FROM messages m JOIN patients p ON p.project_id = m.project_id "
        f"WHERE {search_text_index.UNAVAILABLE_BODY_SQL} AND {patient_sql}{scope_sql}").fetchone()[0]
    return {"range_complete": not (rooms_incomplete or body_unavailable or ocr_pending),
            "rooms_incomplete": rooms_incomplete, "body_unavailable": body_unavailable,
            "ocr_pending": ocr_pending}


def _search_all(view, allowed, query, *, limit=50, deadline=None, ranked=None):
    """Uncapped cross-patient search body; ``search_all`` owns its statement deadline."""
    from mcs_view import needs_time_tiebreak

    if not isinstance(query, str) or len(query) > QUERY_LIMIT:
        raise ValueError("bad_query")
    if type(limit) is not int or not 1 <= limit <= SEARCH_ALL_LIMIT:
        raise ValueError("bad_arguments")
    trimmed = query.strip()
    terms = ranked.query.terms if ranked is not None else list(dict.fromkeys(filter(None, map(search_fold, trimmed.split()))))
    if not terms:
        raise ValueError("search_query_empty")
    empty_coverage = {"range_complete": True, "rooms_incomplete": 0, "body_unavailable": 0, "ocr_pending": 0}
    if allowed is not None and not allowed:
        return {"snapshot": view.meta, "query": trimmed, "limit": limit, "truncated": False, "items": [],
                "coverage": empty_coverage}
    from patient_read_scope import patient_available_sql
    patient_sql = patient_available_sql("p")
    import attachment_ocr
    cfg = _settings()[0]
    ocr_skipped = None
    if cfg is None or attachment_ocr.config_error(cfg):
        ocr_skipped = "settings"
    elif cfg.get("attachment_ocr", {}).get("enabled") is not True:
        ocr_skipped = "disabled"
    elif not table_exists(view.db, "artifacts") or not table_exists(view.db, "attachments"):
        ocr_skipped = "unavailable"
    scope_sql = chat_scope = ""
    if allowed is not None:
        import scope_temp
        scope = "p.project_id IN (SELECT project_id FROM " + scope_temp.project_table(view.db, sorted(allowed)) + ")"
        scope_sql = " AND " + scope
        # Do not turn a multi-room scope into a per-room scan followed by a
        # temporary sort of every body. Both sides of this test are integer IDs.
        chat_scope = " AND +" + scope
    # SQLite orders NULL timestamps last on a descending scan. Keep the native
    # (timestamp, rowid) order so the existing time index can stop at limit + 1.
    # Only authorized rows reach Python, and each body is folded once for all terms.
    # The snapshot's optional index may instead name the only posts worth reading (None: read them all).
    candidates = None
    if ranked is None:
        candidates = search_text_index.candidate_ids(view.db, terms)
    elif ranked.wants("chat") and ranked.query.prepare is None:
        candidates = search_text_index.candidate_ids(view.db, terms, names=True, name_scope=allowed)
    source, body_params = "messages m", ()
    if candidates is not None:
        # CROSS JOIN keeps SQLite on the listed posts instead of walking the whole time index.
        source = "json_each(?) c CROSS JOIN messages m ON m.message_id = c.value"
        body_params = (json.dumps(candidates),)
    body_sql = (
        "SELECT m.project_id, m.message_id, m.sender_name, m.posted_at, m.posted_at_ts, "
        "m.body_text, p.patient_name "
        f"FROM {source} JOIN patients p ON p.project_id = m.project_id "
        f"WHERE {search_text_index.SEARCHABLE_POST_SQL} "
        f"AND {patient_sql}{chat_scope} ")

    def matches(order):
        with closing(view.db.execute(body_sql + f"ORDER BY {order} DESC, m.message_id DESC", body_params)) as cursor:
            return list(islice((row for row in cursor if _contains_search_terms(row["body_text"], terms)), limit + 1))

    chat_rows = []
    if ranked is None:
        chat_rows = matches("m.posted_at_ts")
        if needs_time_tiebreak(chat_rows, limit):
            chat_rows = matches(f"COALESCE(m.posted_at_ts, {UNKNOWN_TIME})")
    elif ranked.wants("chat"):
        # A recent substring must not hide a stronger match older than the first page.
        with closing(view.db.execute(body_sql + "ORDER BY m.posted_at_ts DESC, m.message_id DESC", body_params)) as cursor:
            for row in cursor:
                if deadline is not None and time.monotonic() >= deadline:
                    raise sqlite3.OperationalError("interrupted")
                _rank_post(ranked, row)
    if deadline is not None and time.monotonic() >= deadline:
        raise sqlite3.OperationalError("interrupted")
    chat_truncated = len(chat_rows) > limit
    hits = []
    for row in chat_rows[:limit]:
        hits.append({
            "source": "chat",
            **_search_hit_fields(row),
            **_excerpt(row["body_text"], terms),
            "page": None,
            "artifact_id": None,
        })
    ocr_truncated = False
    ocr_pending = 0
    include_ocr = ranked is None or ranked.wants("attachment_ocr")
    if include_ocr and not ocr_skipped:
        # Sort by the newest artifact's id without reading its untrusted content in SQL.
        # Even a failed or malformed result supersedes all earlier text for that attachment.
        ocr_rows = view.db.execute(
            "SELECT att.attachment_id, m.project_id, m.message_id, m.sender_name, "
            "m.posted_at, m.posted_at_ts, p.patient_name, "
            "(SELECT a.artifact_id FROM artifacts a WHERE a.kind=? AND a.project_id=m.project_id "
            "AND a.message_id=m.message_id AND CASE WHEN json_valid(a.meta) "
            # Unary + removes column affinity, matching the reader's integer parameter.
            "THEN json_extract(a.meta,'$.attachment_id') END = +att.attachment_id "
            "ORDER BY a.artifact_id DESC LIMIT 1) AS artifact_id "
            "FROM attachments att JOIN messages m ON m.message_id=att.message_id "
            "JOIN patients p ON p.project_id=m.project_id "
            "WHERE att.state IN ('downloaded', 'pruned') AND m.body_state IS NOT 'deleted' "
            f"AND {patient_sql}{scope_sql} "
            f"ORDER BY COALESCE(m.posted_at_ts, {UNKNOWN_TIME}) DESC, m.message_id DESC, artifact_id DESC",
            (attachment_ocr.KIND,),
        )
        ocr_hits = 0
        for row in ocr_rows:
            if deadline is not None and time.monotonic() >= deadline:
                raise sqlite3.OperationalError("interrupted")
            # Use the reader's validation for both coverage and hits, before applying the limit.
            document = None
            if row["artifact_id"] is not None:
                try:
                    document = attachment_ocr.current(view.db, row["attachment_id"], row["project_id"])
                except (TypeError, ValueError, RecursionError, OverflowError):
                    pass  # Unreadable stored fields do not invalidate other attachments or chat hits.
            if document is None or document["artifact_id"] != row["artifact_id"]:
                ocr_pending += 1
                continue
            if ranked is not None:
                _rank_post(ranked, row, document["pages"])
                continue
            if ocr_truncated:
                continue
            page_num, page_text = _ocr_match_page(document["pages"], terms)
            if not page_text:
                continue
            if ocr_hits == limit:
                ocr_truncated = True
                continue
            ocr_hits += 1
            hits.append({
                "source": "attachment_ocr",
                **_search_hit_fields(row),
                **_excerpt(page_text, terms),
                "page": page_num,
                "artifact_id": row["artifact_id"],
            })
        if deadline is not None and time.monotonic() >= deadline:
            raise sqlite3.OperationalError("interrupted")
    hits.sort(key=lambda item: (item["posted_at_ts"] if type(item["posted_at_ts"]) in (int, float)
                                and math.isfinite(item["posted_at_ts"]) else UNKNOWN_TIME,
                                item["message_id"] or 0), reverse=True)
    truncated = chat_truncated or ocr_truncated or len(hits) > limit
    coverage_deadline = time.monotonic() + SEARCH_ALL_COVERAGE_SECONDS
    if deadline is not None:
        coverage_deadline = min(coverage_deadline, deadline)
    import sql_deadline
    sql_deadline.stop_at(view.db, coverage_deadline, steps=1000, clock=time.monotonic)
    try:
        coverage = _search_all_coverage(view, patient_sql, scope_sql, ocr_pending)
    except sqlite3.OperationalError as error:
        if "interrupted" not in str(error).lower():
            raise
        coverage = {"range_complete": False, "rooms_incomplete": 0, "body_unavailable": 0,
                    "ocr_pending": ocr_pending, "scan_interrupted": True}
    if include_ocr and ocr_skipped:
        coverage.update(range_complete=False, ocr_pending=None, ocr_skipped=ocr_skipped)
    return {"snapshot": view.meta, "query": trimmed, "limit": limit, "truncated": truncated,
            "items": hits[:limit], "coverage": coverage}


CHATS_LIMIT = 50
CHATS_REPLIES_LIMIT = 30


def chats(view, allowed, *, project=None, cursor=None, replies_cursor=None, pipeline_scope=_MISSING):
    """Newest-first feed of processed posts across the caller's scope, or one patient's rooms.

    The same per-post processing as the room timeline applies (summaries, stamps, urgency), so the
    workspace renders these rows with the unchanged post cards. Roots and replies page separately:
    ``cursor`` continues the roots only, ``replies_cursor`` the replies only (bound to the same scope,
    room set and generation as the first page)."""
    if cursor is not None and replies_cursor is not None:
        raise ValueError("bad_arguments")
    if pipeline_scope is _MISSING:
        pipeline_scope = allowed
    column = {}
    if project is not None:
        require_project(project, allowed)
        projects, rooms = _channel(view, allowed, project)
        # A directly opened column retains archived history, but never revoked rooms.
        revoked = {row["project_id"] for row in rooms
                   if patient_channels.inactive({**row, "is_archived": False})}
        projects = [pid for pid in projects if pid not in revoked]
        # Preserve the requested ID for the unknown-room state, without reading orphaned posts.
        column = {"project_ids": list(projects),
                  "column_state": "unknown_room" if not rooms else "ok" if projects else "no_access"}
    else:
        # A launch list can outlive a room. Use the same snapshot rows for
        # admission, names and pairing in the scoped and unscoped feed.
        rooms = patient_channels.rooms(view.db, allowed)
        projects = [row["project_id"] for row in rooms
                    if row.get("is_archived") == 0 and not patient_channels.inactive(row)]
    if not rooms or not projects:
        empty = {"pipeline": _pipeline_status(view, pipeline_scope)} if cursor is None and replies_cursor is None else {}
        return {"snapshot": view.meta, **empty, "items": [], "next_cursor": None,
                "replies": [], "replies_truncated": False,
                "replies_next_cursor": None, **column}
    # A linked pair may have only old posts. For a launch scope, _chat_time_index
    # already compares the visible count with the snapshot's room count.
    selective = len(projects) > 1 and project is not None
    rows, next_cursor = [], None
    if replies_cursor is None:
        page = view._messages("timeline", projects[0], CHATS_LIMIT, cursor, None, None, None, None,
                              projects=tuple(projects), chat_page=True, selective=selective)
        rows, next_cursor = page["items"], page["next_cursor"]
    # Late answers to old roots never enter the roots-only feed, so the first page carries
    # the scope's newest replies independently and ``replies_next_cursor`` continues them.
    # They merge into the column by their own posted time; paging older roots does not re-read them.
    reply_rows, replies_next_cursor = [], None
    if cursor is None:
        reply_page = view._messages("replies", projects[0], CHATS_REPLIES_LIMIT, replies_cursor, None, None, None,
                                    None, projects=tuple(projects), chat_page=True, selective=selective)
        reply_rows, replies_next_cursor = reply_page["items"], reply_page["next_cursor"]
    both = rows + reply_rows
    # One read of the page's per-post details for every room on it, not one per room.
    excerpts = _reply_parent_excerpts(view.db, reply_rows)
    reads = _PageReads(view, both, parent_cards=excerpts)
    # Names, units and kinds come from the rooms read once: the column's own rooms, or for the feed the
    # scope's rooms paired once per page, so a feed row's unit is the first room of its own column.
    if project is not None:
        units = dict.fromkeys(projects, (projects[0],))
    elif both:
        units = patient_channels.pairs(rooms, separate=getattr(view, "separate_projects", ()))
    else:
        rooms, units = [], {}
    by_room = {row["project_id"]: row for row in rooms or ()}

    def build(row):
        pid = row["project_id"]
        message = _message(view, row, reads)
        room = by_room.get(pid)
        message["patient_name"] = room and room["patient_name"]
        message["unit_id"] = units.get(pid, (pid,))[0]
        message["unit_kind"] = unit_kind(room)
        if project is not None and len(projects) > 1:
            message["room_kind"] = patient_channels.ROOM_TYPES[projects.index(pid)]
        return message

    messages = [build(row) for row in rows]
    replies = [build(row) for row in reply_rows]
    for row, message in zip(reply_rows, replies):
        message["reply_card"] = excerpts.get((row["project_id"], row["parent_id"]))
    first_page = cursor is None and replies_cursor is None
    pipeline = {"pipeline": _pipeline_status(view, pipeline_scope)} if first_page else {}
    return {"snapshot": view.meta, **pipeline, "items": messages,
            "next_cursor": next_cursor,
            "replies": replies, "replies_truncated": replies_next_cursor is not None,
            "replies_next_cursor": replies_next_cursor, **column}


def _reply_parent_excerpts(db, reply_rows):
    """One quoted line of context for a feed reply card: the root's author, time, opening text and
    ``body_state``. A deleted root keeps its state but never quotes its retained text; a root the
    collection never stored has no card (the reply's ``parent_available`` is false)."""
    # (room, root) of each reply; one read for every room on the page, bound back to each reply's own room.
    pairs = {(row["project_id"], row["parent_id"]) for row in reply_rows if row.get("parent_id") is not None}
    if not pairs:
        return {}
    projects, ids = sorted({pid for pid, _ in pairs}), sorted({mid for _, mid in pairs})
    excerpts = {}
    for r in db.execute(
            "SELECT project_id,message_id,sender_name,posted_at,posted_at_ts,substr(COALESCE(body_text,''),1,120),"
            f"body_state FROM messages WHERE project_id IN ({','.join('?' * len(projects))}) "
            f"AND message_id IN ({','.join('?' * len(ids))})", [*projects, *ids]):
        if (r[0], r[1]) in pairs:
            excerpts[(r[0], r[1])] = {
                "parent_id": r[1], "sender_name": r[2], "posted_at": r[3], "posted_at_ts": r[4],
                "snippet": None if r[6] == "deleted" else r[5], "body_state": r[6]}
    return excerpts


def digest(view, allowed, *, days=1, actor=None):
    """Cross-patient digest over 1-7 days within the caller's authorized scope (/mcs-summary equivalent)."""
    import notify_digest

    if type(days) is not int or not 1 <= days <= notify_digest.MAX_DAYS:
        raise ValueError("bad_arguments")
    cfg = _settings()[0] or {}
    result = notify_digest.view(view.db, cfg, f"days:{days}", allowed=allowed,
                                now=view.meta["generated_at"], names=True, actor=actor)
    if "error" in result:
        raise ValueError("bad_arguments")
    return {"snapshot": view.meta, "days": days,
            "parts": result["parts"], "project_ids": result["project_ids"]}


def drug_search(view, query):
    """Search the active approved drug dictionary, falling back to approved products from the same settings."""
    import notify_drug_views

    if not isinstance(query, str) or len(query) > QUERY_LIMIT:
        raise ValueError("bad_query")
    trimmed = query.strip()
    if not trimmed:
        return {"query": "", "source": "none", "head": [], "items": [], "more": 0,
                "empty": "検索する薬名を入力してください。"}
    cfg = _settings()[0]
    if cfg is None:
        return {"query": trimmed, "source": "none", "head": [], "items": [], "more": 0,
                "empty": "設定を読み取れないため、薬剤辞書を検索できません。"}
    res = notify_drug_views.drug_search_view(view.db, cfg, 0, trimmed)
    if res.get("head"):
        return {
            "query": trimmed,
            "source": "dictionary",
            "title": res.get("title"),
            "head": res.get("head") or [],
            "items": [{"text": item["text"]} for item in res.get("items") or []],
            "more": res.get("more", 0),
            "empty": res.get("empty"),
        }
    try:
        cat = _catalog_products(cfg, trimmed)
    except ValueError:
        return {"query": trimmed, "source": "none", "head": [], "items": [], "more": 0,
                "empty": "検索する薬名を入力してください。"}
    head = []
    if res.get("empty"):
        suffix = "この検索は医薬品マスター側を使いました。" if cat["status"] == "active" else ""
        head.append(f"薬剤辞書の状態: {res['empty']}{suffix}")
    catalog_state = {
        "active": "医薬品マスター: 承認済み辞書を使用しています。",
        "unconfigured": "医薬品マスター: 設定されていないため、候補はありません。",
        "unapproved": "医薬品マスター: 未承認のため、候補は表示できません。",
        "invalid": "医薬品マスター: 読み込めないため、候補は表示できません。",
    }.get(cat["status"])
    if catalog_state:
        head.append(catalog_state)
    return {
        "query": trimmed,
        "source": "catalog",
        "status": cat["status"],
        "head": head,
        "items": cat["items"],
        "more": cat["more"],
        "empty": ("一致する候補はありません。一般名・製品名など別の表記でも試してください。"
                  if cat["status"] == "active" else "利用できる辞書がないため検索していません。"),
    }
