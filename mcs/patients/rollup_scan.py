"""作り直しが必要な患者ロールアップを走査し、公平な順で選ぶ。"""
import json
import math
import sqlite3
from dataclasses import dataclass, replace

import inference_version as inference
import rollup_builder
import rollup_source_pages
from drug_map import KIND as REF_KIND, generation_signature
from mcs_util import loads_dict, strict_json
from rollup_coverage import config_generation, content_fingerprint
from rollup_source_signature import _REF_SIG_SQL, _message_source_signature
from semantic_projection import PROJECTION_VERSION


_EXPIRY_BATCH = 64


def dirty_projects(ledger, *, now=None) -> list:
    """Patients whose rollup is missing or older than its newest source
    (message/artifact). Rolls forward artifact-only changes too — an LLM
    pass landing after the last message must still refresh (Oracle B23).
    med_ref rewrites/removals show as a changed signature, not via art_ts:
    derive rewrites every row on a dictionary change, and a rollup whose
    content is unchanged never advances generated_at (M5)."""
    scan = scan_dirty_projects(ledger, now=now)
    if scan.incomplete:
        raise sqlite3.OperationalError("rollup_scan_unknown")
    return list(scan.dirty)


@dataclass(frozen=True)
class RollupScan:
    """Marker checks of one snapshot, with patient-specific uncertainty.

    ``scanned`` counts the patients judged and ``hashed`` those whose full sources
    were read; ``rechecked`` stays 0 for readers of earlier run records."""
    dirty: tuple[int, ...]
    unknown: tuple[int, ...]
    incomplete: bool
    unknown_reasons: tuple[tuple[str, int], ...] = ()
    rechecked: int = 0
    next_project_id: int | None = None
    unknown_deadline: tuple[int, ...] = ()
    interrupted: int | None = None
    deadline_streak: int = 0
    scanned: int = 0
    hashed: int = 0


def scan_dirty_projects(ledger, *, now=None, cfg=None, deadline=None, start_id=None,
                        stalled=(), expiry_first=False) -> RollupScan:
    """Judge every patient once, all at one read snapshot.

    Clean is valid at the observed snapshot, not after its release: a commit made
    meanwhile is judged at the patient's next check. That is the next scan, or a later
    one while the deadline cuts scans short and the cursor reaches other patients first.
    A scan that completes also marks a rollup removed or expired meanwhile dirty at once,
    so no patient waits without one. Rebuild's independent source validation remains
    mandatory before publishing results.
    """
    db = ledger.db
    version = db.execute("PRAGMA data_version").fetchone()[0]
    changes = db.total_changes
    dirty, unknown = set(), set()
    reasons = {}
    shared = {}
    next_project_id = None
    interrupted = None

    def hold(project_ids, reason):
        for pid in project_ids:
            unknown.add(pid)
            reasons.setdefault(pid, reason)

    def check(project_id, check_now):
        try:
            with rollup_source_pages._freshness_snapshot(db):
                if (_dirty_project_snapshot(db, project_id, check_now, shared=shared,
                                            **({"deadline": deadline} if deadline is not None else {}))
                        or (isinstance(cfg, dict) and not _config_current(db, project_id, cfg, shared=shared))):
                    dirty.add(project_id)
        except sqlite3.OperationalError as error:
            if not rollup_builder._invalid_sqlite_text(error):
                raise
            hold((project_id,), "invalid_sqlite_text")
        except rollup_builder.RollupSourceUnverified:
            hold((project_id,), "source_unverified")

    def expired(project_ids, check_now):
        try:
            return _expired_rollup_projects(db, project_ids, check_now)
        except sqlite3.OperationalError as error:
            if not rollup_builder._invalid_sqlite_text(error):
                raise
            return set()  # Skip this batch; the per-patient check, now or next scan, isolates the row.

    def hold_moved_patients():
        """Hold patients added or removed since the snapshot; return every id seen."""
        latest_ids = set(_rollup_patient_ids(db))
        hold(initial - latest_ids, "patient_removed")
        hold(latest_ids - initial, "new_patient")
        return [*ids, *sorted(latest_ids - initial)]

    def result(candidates):
        dirty.difference_update(unknown)
        counts = tuple((reason, sum(reasons.get(pid) == reason for pid in unknown))
                       for reason in sorted(set(reasons.values())))
        return RollupScan(tuple(pid for pid in candidates if pid in dirty),
                          tuple(pid for pid in candidates if pid in unknown), bool(unknown), counts,
                          next_project_id=next_project_id,
                          unknown_deadline=tuple(pid for pid in candidates
                                                 if pid in unknown and reasons.get(pid) == "deadline"),
                          interrupted=interrupted, scanned=len(checked), hashed=shared.get("hashed", 0))

    observed_now = rollup_source_pages.time.time() if now is None else now
    checked = set()
    expiry_dirty = set()
    current = None
    try:
        with rollup_source_pages._freshness_snapshot(db):
            ids = _rollup_patient_ids(db)
            if ids and type(start_id) is int:
                offset = next((i for i, pid in enumerate(ids) if pid >= start_id), 0)
                ids = ids[offset:] + ids[:offset]
            initial = set(ids)
            if expiry_first:
                for offset in range(0, len(ids), _EXPIRY_BATCH):
                    rollup_source_pages._check_deadline(deadline)
                    found = expired(ids[offset:offset + _EXPIRY_BATCH], observed_now)
                    rollup_source_pages._check_deadline(deadline)
                    expiry_dirty.update(found)
                    checked.update(found)
                    dirty.update(found)
            for index, project_id in enumerate(ids):
                if project_id in expiry_dirty:
                    continue
                rollup_source_pages._check_deadline(deadline)
                current = index
                check(project_id, observed_now)
                rollup_source_pages._check_deadline(deadline)
                checked.add(project_id)
                current = None
                next_project_id = ids[(index + 1) % len(ids)]
    except rollup_source_pages.RollupDeadlineExceeded:
        if current is not None:
            # Resume at the interrupted patient; step past it only when it alone
            # consumed the slice or was already cut off, so one slow input cannot pin the cursor.
            interrupted = ids[current]
            step = checked == expiry_dirty or interrupted in stalled
            next_project_id = ids[(current + 1) % len(ids)] if step else interrupted
        hold(set(ids) - checked, "deadline")
        if expiry_dirty and db.execute("PRAGMA data_version").fetchone()[0] != version:
            return result(hold_moved_patients())
        return result(ids)
    if ids:
        next_project_id = ids[1 % len(ids)]
    if db.total_changes != changes:
        candidates = list(dict.fromkeys([*ids, *_rollup_patient_ids(db)]))
        hold(set(candidates) - dirty, "same_connection_changed")
        return result(candidates)
    if db.execute("PRAGMA data_version").fetchone()[0] == version:
        return result(ids)

    candidates = hold_moved_patients()
    clean = [pid for pid in ids if pid not in dirty and pid not in unknown]
    released_now = rollup_source_pages.time.time() if now is None else now
    for offset in range(0, len(clean), _EXPIRY_BATCH):
        dirty.update(expired(clean[offset:offset + _EXPIRY_BATCH], released_now))
    return result(candidates)


def _rebuild_order(scan, stored):
    """Keep a place for unknown patients, but offer only freshly confirmed candidates."""
    dirty = scan.dirty
    waiting = stored.get("rebuild_waiting")
    if not isinstance(waiting, list):
        after = stored.get("rebuild_after")
        if type(after) is int:
            dirty = tuple(sorted(dirty, key=lambda pid: (pid <= after, pid)))
        waiting = ()
    current = set(dirty)
    still_waiting = current.union(scan.unknown)
    order = dict.fromkeys(pid for pid in waiting if type(pid) is int and pid in still_waiting)
    order.update(dict.fromkeys(dirty))
    offered = tuple(pid for pid in order if pid in current)
    if offered:
        # Yield after the first offer even if it consumes the whole rebuild slice.
        del order[offered[0]]
    return offered, list(order)


def scan_fair_dirty_projects(ledger, *, now=None, cfg=None, deadline=None, commit_deadline=None):
    """Save the detailed scan position and an independent rebuild queue in the v1 cursor.

    Legacy cursors seed the queue from scan order (rotated by rebuild_after
    when present). Older readers still read next/stalled and ignore the queue.
    """
    import collection_stages
    db = ledger.db
    if db.in_transaction:
        raise RuntimeError("rollup_cursor_requires_closed_transaction")
    row = db.execute(
        "SELECT content FROM artifacts WHERE kind=? AND json_valid(content) "
        "AND json_valid(meta) AND json_extract(meta,'$.stage')=? "
        "ORDER BY artifact_id DESC LIMIT 1", (collection_stages.WALK_CURSOR_KIND, "rollup")).fetchone()
    stored = (loads_dict(row[0]) or {}) if row else {}
    # Consecutive deadline cut-offs per patient, kept until that patient completes a check.
    raw = stored.get("stalled") if isinstance(stored.get("stalled"), list) else []
    prior = {item[0]: item[1] for item in raw
             if isinstance(item, list) and len(item) == 2 and all(type(v) is int for v in item) and item[1] > 0}
    scan_start = stored.get("next")
    scan = scan_dirty_projects(ledger, now=now, cfg=cfg, deadline=deadline, start_id=scan_start,
                               stalled=prior, expiry_first=deadline is not None)
    stalled = {pid: n for pid, n in prior.items() if pid in scan.unknown_deadline}
    if scan.interrupted is not None:
        stalled[scan.interrupted] = prior.get(scan.interrupted, 0) + 1
    scan = replace(scan, deadline_streak=max(stalled.values(), default=0))
    has_waiting = isinstance(stored.get("rebuild_waiting"), list)
    if scan.next_project_id is None and not scan.dirty and not has_waiting:
        return scan
    next_scan = scan.next_project_id
    if next_scan is None and type(scan_start) is int:
        next_scan = scan_start
    cursor = {"next": next_scan, "stalled": sorted([pid, n] for pid, n in stalled.items())}
    if scan.dirty or has_waiting:
        offered, waiting = _rebuild_order(scan, stored)
        scan = replace(scan, dirty=offered)
        cursor["rebuild_waiting"] = waiting
    elif type(stored.get("rebuild_after")) is int:
        cursor["rebuild_after"] = stored["rebuild_after"]
    content = json.dumps(cursor)
    previous_wait = None
    try:
        rollup_source_pages._check_deadline(commit_deadline)
        if commit_deadline is not None:
            previous_wait = db.execute("PRAGMA busy_timeout").fetchone()[0]
            wait_ms = min(previous_wait, max(0, int((commit_deadline - rollup_source_pages.time.monotonic()) * 1000)))
            db.execute(f"PRAGMA busy_timeout={wait_ms}")
        with db:
            row = db.execute(
                "SELECT artifact_id,content FROM artifacts WHERE kind=? AND json_valid(meta) "
                "AND json_extract(meta,'$.stage')=? ORDER BY artifact_id DESC LIMIT 1",
                (collection_stages.WALK_CURSOR_KIND, "rollup")).fetchone()
            if row and row[1] != content:
                db.execute("UPDATE artifacts SET content=?, created_at=? WHERE artifact_id=?",
                           (content, rollup_source_pages.time.time(), row[0]))
            elif row is None:
                ledger.artifact_add_tx(collection_stages.WALK_CURSOR_KIND, content, meta={"stage": "rollup"})
            rollup_source_pages._check_deadline(commit_deadline)
    except rollup_source_pages.RollupDeadlineExceeded:
        pass
    except sqlite3.OperationalError as error:
        code = getattr(error, "sqlite_errorcode", None)
        if code is None:  # Python 3.10 does not expose SQLite result codes.
            busy = str(error) in ("database is locked", "database table is locked")
        else:
            busy = code & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        if not busy:
            raise
    finally:
        if previous_wait is not None:
            db.execute(f"PRAGMA busy_timeout={previous_wait}")
    return scan


def _config_current(db, project_id, cfg, *, shared=None):
    rows = db.execute('SELECT content,meta FROM artifacts WHERE kind=? AND project_id=? AND '
                      + inference.current_meta_pred('meta'), (rollup_builder.KIND, project_id)).fetchall()
    if len(rows) != 1:
        return False
    try:
        meta = strict_json(rows[0]['meta'])
        if not isinstance(meta, dict):
            return False
        stamp = meta.get('generated_at')
        if (type(stamp) not in (int, float) or not math.isfinite(stamp)
                or not isinstance(meta.get('content_fingerprint'), str)):
            return False
        if shared is None:
            expected_config = config_generation(cfg)
        elif 'config_generation' not in shared:
            expected_config = shared['config_generation'] = config_generation(cfg)
        else:
            expected_config = shared['config_generation']
        if meta.get('config_generation') != expected_config:
            return False
        content = strict_json(rows[0]['content'])
        if not isinstance(content, dict):
            return False
        generated = content.get('generated_at')
        return (inference.is_current(content)
                and type(generated) in (int, float) and 0 <= generated <= stamp
                and meta.get('next_med_period_check') == content.get('_next_med_period_check')
                and meta.get('content_fingerprint') == content_fingerprint(content, parsed=True))
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        return False


def _rollup_patient_ids(db):
    return [row[0] for row in db.execute(
        "SELECT project_id FROM patients ORDER BY project_id")]


def _expiry_dirty(valid_until, now):
    return type(valid_until) not in (int, float) or not now < valid_until < 1e12


def _expired_rollup_projects(db, project_ids, now):
    """Find only provably dirty markers before reading any source signatures."""
    rows = db.execute(
        "SELECT p.project_id, (SELECT MAX(json_extract(meta,'$.valid_until')) "
        "FROM artifacts INDEXED BY idx_artifacts_lookup WHERE kind=? AND project_id=p.project_id "
        "AND " + inference.current_meta_pred("meta") + ") AS valid_until "
        "FROM json_each(?) AS ids CROSS JOIN patients AS p ON p.project_id=ids.value",
        (rollup_builder.KIND, json.dumps(project_ids)))
    return {pid for pid, valid_until in rows if _expiry_dirty(valid_until, now)}


def _dirty_project_snapshot(db, project_id, now, *, deadline=None, shared=None):
    """Judge one patient; ``shared`` keeps the values one snapshot gives every patient."""
    shared = {} if shared is None else shared
    # art_ts names the (kind, project_id) index: the planner otherwise read
    # every patient's rows of those kinds through the (kind, created_at) one.
    x = db.execute("""
      SELECT p.project_id, r.g AS gen, r.period_version, r.next_check,
        r.projection_version, r.message_sig, r.valid_until,
        EXISTS(SELECT 1 FROM artifacts a WHERE a.project_id=p.project_id
          AND a.kind IN ('canonical_projection','semantic_facts_v4')) AS has_projection,
        r.ref_sig, r.ref_generation, ({sig}) AS cur_ref_sig,
        (SELECT MAX(a.created_at) FROM artifacts a INDEXED BY idx_artifacts_lookup
          WHERE a.project_id=p.project_id
            AND a.kind IN ('extract_v1','extract_llm',
                           'canonical_projection',
                           'semantic_facts_v4','karte_summary','project_metadata_v1')) AS art_ts
      FROM patients p
        LEFT JOIN (SELECT project_id,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.message_sig') END) message_sig,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.generated_at') END) g,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.valid_until') END) valid_until,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.period_check_version')
                            END) period_version,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.next_med_period_check')
                            END) next_check,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.med_ref_sig')
                            END) ref_sig,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.med_ref_generation')
                            END) ref_generation,
                   MAX(CASE WHEN json_valid(meta)
                            THEN json_extract(meta,'$.projection_version')
                            END) projection_version
                 FROM artifacts WHERE kind=? AND project_id=? AND {inference_current}
                 GROUP BY project_id) r ON r.project_id=p.project_id
      WHERE p.project_id=?
    """.replace("{sig}", _REF_SIG_SQL.format(pid="p.project_id"))
       .replace("{inference_current}", inference.current_meta_pred("meta")),
        (REF_KIND, rollup_builder.KIND, project_id, project_id)).fetchone()
    if x is None:
        return False
    if "generation" not in shared:
        shared["generation"] = generation_signature(db)
    if (type(x["gen"]) not in (int, float)
            or not 0 <= x["gen"] <= now < 1e12
            or x["period_version"] != rollup_builder.PERIOD_CHECK_VERSION
            or _expiry_dirty(x["valid_until"], now)
            or (x["has_projection"] and x["projection_version"] != PROJECTION_VERSION)
            or x["ref_sig"] != x["cur_ref_sig"]
            or x["ref_generation"] != shared["generation"]
            or (x["next_check"] is not None and (
                type(x["next_check"]) not in (int, float)
                or not 0 <= x["next_check"] < 1e12
                or x["next_check"] <= now))
            or (x["art_ts"] or 0) > x["gen"]
            or not isinstance(x["message_sig"], str)):
        return True
    shared["hashed"] = shared.get("hashed", 0) + 1
    return x["message_sig"] != _message_source_signature(db, project_id, now, deadline=deadline, shared=shared)
