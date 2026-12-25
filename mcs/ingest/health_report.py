"""Observe subsystem health from a borrowed connection and previously published reports."""
from __future__ import annotations
import llm_availability

import math
import os
import re
import shutil
import sqlite3
import stat
import time
from contextlib import suppress

from health_policy import (CARD_STALL_S, CMD_INT_STALL_S, COVERAGE_COUNT_S, HEALTH_REL, HUMAN_WAIT_S,
                           PATIENT_CONTEXT_CARRY_S, STATUS_MAX_BYTES, RUN_GRACE_S, WATCH_STATUS_REL,
                           freshness_deadline, human_wait_counts)
from stats_math import finite_number
import safe_io
import fetch_job_kinds
from mcs_queries import ELIGIBLE_MESSAGE
from mcs_util import HOME, ATTACH_DIR
from llm_availability import disk_floor_mb
import local_backup
import maintenance
import backlog_health
import ocr_health
from health_observation import _observation_failure
import health_heartbeat
import semantic_reprocess_limits
import semantic_intake_unstored   # top-level: keep first-import compile out of the deadline-bound tail

HEALTH_FILE = os.path.join(HOME, HEALTH_REL)
ATTACH_DISK_MARGIN_MB = 2048
DISK_WARN_MARGIN_MB = 2 * ATTACH_DISK_MARGIN_MB   # warn before disk_low
WAL_WARN_BYTES = 256 * 1024 * 1024
PREUPDATE_BACKUP_WARN_BYTES = 512 * 1024 * 1024
SNAPSHOT_VERIFY_WARN_RATIO = 0.6
# the hourly forced republish plus two ticks of slack: an older published
# copy means publishing is failing, not merely waiting out the interval
SNAPSHOT_STALE_WARN_S = maintenance.SNAPSHOT_MAX_AGE_S + 1200
DB_MAINT_OVERDUE_FACTOR = 2        # two missed daily runs, not one late tick
DB_MAINT_STATE_MAX_BYTES = 65536


def prev_health() -> dict:
    """The previously published health block ({} when unreadable)."""
    try:
        prev = safe_io.read_json_nofollow(HEALTH_FILE, STATUS_MAX_BYTES)
    except (OSError, ValueError, RecursionError):
        return {}
    return prev if isinstance(prev, dict) else {}


def _fetch_deferred(result: dict) -> bool:
    """The run exhausted its budget before entering the fetch stage at all."""
    return "fetch" in (result.get("deferred_stages") or ())


def _unread_failed(result: dict, status: str) -> bool:
    """An unsuccessful run or an account gate invalidates the last successful verdict."""
    return status in ("failed", "session_expired") or bool(result.get("collection_skipped"))


def unread_collected(result: dict, status: str) -> bool:
    """Whether this tick ran the unread collection at all. A --jobs-only
    deep run, a failed tick and a tick that skipped collection (e.g. a
    signed-in account other than the configured one) did not."""
    return (not _unread_failed(result, status)
            and not result.get("jobs_only")
            and not _fetch_deferred(result))


def unread_at(result: dict, status: str, now: float) -> float | None:
    """When unread collection last completed. A tick that did not collect
    unread carries the previous value forward — deep runs or skipped
    collection must never keep health 'fresh' (nor hide an outage from
    session_recovery.outage_since) while the unread check has stopped."""
    if unread_collected(result, status):
        return now
    prev = prev_health().get("unread_at")
    return prev if finite_number(prev) else None


def attachment_free_mb(path=None) -> float | None:
    """Free MiB on the volume attachments (and the db) live on;
    None when unmeasurable."""
    try:
        return shutil.disk_usage(ATTACH_DIR if path is None else path).free / (1024 * 1024)
    except OSError:
        return None


def attachment_disk_low(free_mb: float | None) -> bool:
    """Free space under the attachment guard (floor + margin); an
    unmeasurable volume or a disabled floor (0) never reads as low."""
    floor = disk_floor_mb()
    return bool(floor) and free_mb is not None \
        and free_mb < floor + ATTACH_DISK_MARGIN_MB


QUARANTINE_SCAN_MAX = 2048        # directory entries per health read
QUARANTINE_SCAN_S = 0.5


def quarantined_commands(data: str) -> int | None:
    """*.json.invalid files in the two command queues (data/cmd and
    data/cmd_int), each opened no-follow; None (unknown) once the scan
    passes its entry or time bound, or a queue cannot be read."""
    count, seen = 0, 0
    stop = time.monotonic() + QUARANTINE_SCAN_S
    for queue in ("cmd", "cmd_int"):
        try:
            fd = os.open(os.path.join(data, queue),
                         os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        except OSError:
            return None
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    seen += 1
                    if seen > QUARANTINE_SCAN_MAX or time.monotonic() > stop:
                        return None
                    count += entry.name.endswith(".json.invalid")
        except OSError:
            return None
        finally:
            os.close(fd)
    return count


def command_intake_backlog(directory: str, now: float, seconds: float) -> dict:
    """Age of the oldest queued data/cmd_int command, from file names and mtimes only.

    A command is never opened (its body may name a patient) and no name is
    reported. One drain deadline leaves commands for the next pass, so only an
    oldest command past CMD_INT_STALL_S is 'stalled'. The scan shares the
    health window; cut short by it or by its entry bound, it still proves a
    stall when the oldest command it saw is past the bound, else 'unknown'."""
    block = {"state": "unknown", "oldest_age_s": None, "count": None,
             "stall_after_s": CMD_INT_STALL_S, "observed_at": now}
    stop = time.monotonic() + min(QUARANTINE_SCAN_S, max(0.0, seconds))
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {**block, "state": "ok", "count": 0}
    except OSError:
        return block
    count, seen, oldest, complete = 0, 0, None, True
    try:
        with os.scandir(fd) as entries:
            for entry in entries:
                seen += 1
                if seen > QUARANTINE_SCAN_MAX or time.monotonic() > stop:
                    complete = False
                    break
                if not entry.name.endswith(".json"):     # the drain's own selection
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue                             # consumed meanwhile
                if stat.S_ISREG(st.st_mode):
                    count += 1
                    oldest = st.st_mtime if oldest is None else min(oldest, st.st_mtime)
    except OSError:
        return block
    finally:
        os.close(fd)
    age = None if oldest is None else max(0.0, now - oldest)
    stalled = age is not None and age > CMD_INT_STALL_S
    return {**block, "state": "stalled" if stalled else "ok" if complete else "unknown",
            # a cut-short scan's oldest is only a lower bound: shown once it proves the stall
            "oldest_age_s": None if age is None or not (complete or stalled) else round(age),
            "count": count if complete else None}


def early_warnings(db, result: dict, free_mb: float | None, *, command_intake: dict | None = None) -> dict:
    """Fixed warning codes plus counts and byte sizes only — no paths,
    names or message text. Informational: overall and state_reasons keep
    their own rules, so a warning never pages by itself. ``command_intake``
    is the build's command_intake_backlog block; it is not scanned again."""
    data = os.path.join(HOME, "data")
    out: dict = {"warnings": []}
    out["cmd_quarantined"] = quarantined_commands(data)
    if out["cmd_quarantined"] is None:
        out["warnings"].append("cmd_quarantined_unknown")
    elif out["cmd_quarantined"]:
        out["warnings"].append("cmd_quarantined")
    if command_intake is not None and command_intake["state"] == "unknown":
        out["warnings"].append("cmd_int_backlog_unknown")
    wal = None
    with suppress(sqlite3.Error, OSError, TypeError, IndexError):
        main = next(r for r in db.execute("PRAGMA database_list") if r[1] == "main")[2]
        st = os.lstat(main + "-wal")
        wal = st.st_size if stat.S_ISREG(st.st_mode) else None
    out["ledger_wal_bytes"] = wal
    if wal is not None and wal > WAL_WARN_BYTES:
        out["warnings"].append("ledger_wal_large")
    # two published snapshots in a row spending most of their verify
    # budget: the next growth step fails the snapshot (and its gates)
    timing = result.get("snapshot_timing") or {}
    verify, budget = timing.get("verify_s"), timing.get("budget_s")
    prev = prev_health().get("snapshot_verify_slow_runs")
    prev = prev if type(prev) is int and prev >= 0 else 0
    if finite_number(verify) and finite_number(budget) and budget > 0:
        slow = prev + 1 if verify > SNAPSHOT_VERIFY_WARN_RATIO * budget else 0
    else:
        slow = prev                      # no publish this tick: carry forward
    out["snapshot_verify_slow_runs"] = slow
    if slow >= 2:
        out["warnings"].append("snapshot_verify_near_budget")
    age = maintenance.snapshot_published_age_s()
    out["snapshot_age_s"] = None if age is None else round(age)
    if age is not None and age > SNAPSHOT_STALE_WARN_S:
        out["warnings"].append("snapshot_stale")
    floor = disk_floor_mb()
    if floor and free_mb is not None and not attachment_disk_low(free_mb) \
            and free_mb < floor + DISK_WARN_MARGIN_MB:
        out["warnings"].append("disk_space_low_soon")
    try:
        backups = local_backup.backup_bytes_by_class()
    except Exception:
        backups = None
    out["manual_backup_bytes"] = None if backups is None else backups["manual"]
    out["backup_bytes_by_class"] = backups
    if backups is not None and backups.get("preupdate", 0) > PREUPDATE_BACKUP_WARN_BYTES:
        out["warnings"].append("preupdate_backups_large")
    out.update(ledger_capacity(db))
    try:
        import extract_llm_local_rebuild
        out["local_rebuild"] = extract_llm_local_rebuild.health_counts(db)
    except (sqlite3.Error, ValueError, TypeError, ImportError):
        out["local_rebuild"] = None
        out["warnings"].append("local_rebuild_unknown")
    else:
        if out["local_rebuild"]["exhausted"]:
            out["warnings"].append("local_rebuild_exhausted")   # held after every retry: needs a human
    deferred = db_maintenance_ages(data, time.time())
    out.update(deferred)
    daily = deferred["db_maintenance_daily_age_s"]
    if deferred["db_maintenance_state"] == "unreadable":
        out["warnings"].append("db_maintenance_unknown")
    elif daily is not None and daily > DB_MAINT_OVERDUE_FACTOR * maintenance.DB_MAINT_INTERVAL_S:
        out["warnings"].append("db_maintenance_overdue")
    return out


def ledger_capacity(db) -> dict:
    """SQLite page totals from the header (O(1)); free pages are what a
    VACUUM could return. File allocation size is not this number."""
    out = {"ledger_bytes": None, "ledger_free_bytes": None}
    with suppress(sqlite3.Error, TypeError, IndexError):
        pages, free, size = (db.execute(f"PRAGMA {name}").fetchone()[0]
                             for name in ("page_count", "freelist_count", "page_size"))
        if all(type(v) is int and v >= 0 for v in (pages, free, size)) and free <= pages:
            out.update(ledger_bytes=pages * size, ledger_free_bytes=free * size)
    return out


def db_maintenance_ages(data: str, now: float) -> dict:
    """Seconds since the last completed daily and weekly maintenance. The
    record only moves on success, so a growing age means deferral (a
    deadline or busy reader) that run errors alone would hide."""
    out = {"db_maintenance_state": "missing", "db_maintenance_daily_age_s": None,
           "db_maintenance_fts_age_s": None, "db_checkpoint_pending": None}
    try:
        value = safe_io.read_json_nofollow(os.path.join(data, "db_maintenance.json"),
                                           DB_MAINT_STATE_MAX_BYTES)
    except FileNotFoundError:
        return out
    except (OSError, ValueError, RecursionError):
        out["db_maintenance_state"] = "unreadable"
        return out
    if not isinstance(value, dict):
        out["db_maintenance_state"] = "unreadable"
        return out
    out["db_maintenance_state"] = "present"
    for key, field in (("db_maintenance_daily_age_s", "daily_at"),
                       ("db_maintenance_fts_age_s", "fts_at")):
        at = value.get(field)
        if finite_number(at) and type(at) is not bool and 0 <= at <= now:
            out[key] = round(now - at)
    # The writer drops the flag once a checkpoint succeeds, so absence is
    # False; any value other than a real bool is unknown, never False.
    flag = value.get("checkpoint_pending", False)
    out["db_checkpoint_pending"] = flag if type(flag) is bool else None
    return out


def collection(result: dict, status: str = "ok") -> dict:
    """Collection verdict: a stalled history_head or an incomplete
    unread fetch or a deferred missing room is 'incomplete'; lag alone is information.
    A missing room set aside for a person (frontier_review) stays listed as
    unread but no longer makes the verdict incomplete.
    Runs without an unread check retain the last observations. Only a
    jobs-only or deferred run may carry a previous successful verdict;
    a failure or an account mismatch needs a new successful check.
    collection_detail is 'missing_rooms_rechecking' only when this tick
    collected unread itself (no carry-over, no outage catch-up), recorded no
    error and no stall, and every incomplete room is a missing room whose
    recheck is pending (frontier_rechecking); otherwise None."""
    collected = unread_collected(result, status)
    prev = {} if collected else prev_health()
    may_carry_ok = (not _unread_failed(result, status)
                    and prev.get("collection") == "ok" and finite_number(prev.get("unread_at")))
    gaps = result.get("coverage_gaps") or []
    stalled = [g.get("pid") for g in result.get("coverage_stalled") or []]
    complete = (collected or may_carry_ok) and not result.get("incomplete") and not stalled
    incomplete = set(result.get("incomplete") or ())
    rechecking = (collected and result.get("outage_since") is None and incomplete
                  and incomplete <= set(result.get("frontier_rechecking") or ())
                  and not result.get("coverage_stalled") and not result.get("errors"))
    return {
        "collection": "ok" if complete else "incomplete",
        "collection_detail": "missing_rooms_rechecking" if rechecking else None,
        "incomplete_projects": result.get("incomplete") or prev.get("incomplete_projects") or [],
        "coverage_lagging": (not gaps and prev.get("coverage_lagging")) or {
            "count": len(gaps),
            "max_lag_s": max((g.get("lag_s") or 0 for g in gaps), default=0)},
        "coverage_stalled": stalled or prev.get("coverage_stalled") or [],
        "frontier_waiting": result.get("frontier_waiting", prev.get("frontier_waiting", 0)),
        "frontier_review": result.get("frontier_review", prev.get("frontier_review") or []),
        # pid → the paired failure kind ("forbidden"/"http_error") the hold recorded;
        # lets the board tell a removal from the room apart from the room's deletion.
        "frontier_review_reasons": result.get("frontier_review_reasons",
                                              prev.get("frontier_review_reasons") or {}),
    }


# identity marker: a run that crashed before _config() has no backup evidence
CONFIG_NOT_LOADED: dict = {}


def backup_health(cfg: dict, now: float) -> dict:
    """Read only configured backup evidence; missing proof is never success."""
    from backup_evidence import BackupError, load_policy, status
    from backup_config import validate_backup_config

    setting = cfg.get("backup", {"enabled": False})
    if validate_backup_config(setting):
        return {"state": "invalid", "reasons": ["backup_config_invalid"]}
    if not setting["enabled"]:
        return {"state": "disabled", "reasons": []}
    try:
        policy, scheduled = load_policy(setting["policy"])
        assert policy is not None
        recorded = status(os.path.join(HOME, "data"), policy)
    except (BackupError, OSError, ValueError, TypeError, sqlite3.Error, RecursionError):
        return {"state": "failed", "reasons": ["backup_io_or_policy_failed"]}
    reasons = []
    if not scheduled:
        reasons.append("backup_schedule_disabled")
    if recorded["last_attempt_failed"]:
        reasons.append("backup_failed")
    if recorded.get("last_cloud_upload_status") == "failed":
        reasons.append("backup_cloud_failed")
    methods = recorded.get("methods")
    if isinstance(methods, dict):
        generation_evidence_invalid = False
        generation_short = False
        generation_unknown = False
        for method in ("offsite", "cloud"):
            evidence = methods.get(method)
            if not isinstance(evidence, dict):
                continue
            if evidence.get("evidence_error") is True:
                generation_evidence_invalid = True
                continue
            if evidence.get("required_tier_counts") is None:
                continue
            if evidence.get("meets_required_generations") is False:
                generation_short = True
            elif evidence.get("meets_required_generations") is not True:
                generation_unknown = True
        if generation_evidence_invalid:
            reasons.append("backup_generation_evidence_invalid")
        if generation_short:
            reasons.append("backup_generation_retention_short")
        if generation_unknown:
            reasons.append("backup_generation_retention_unknown")
    if recorded.get("independent_escrow_overdue") is True:
        reasons.append("backup_escrow_drill_overdue")
    source = recorded["source_last_successful_run"]
    if source is None:
        reasons.append("backup_source_unknown")
    elif not 0 <= now - source <= policy.max_rpo_seconds:
        reasons.append("backup_rpo_exceeded")
    for field, interval in (
            ("last_verify_at", setting["verify_interval_s"]),
            ("last_drill_at", setting["drill_interval_s"])):
        at = recorded[field]
        if at is None:
            reasons.append("backup_" + field.removeprefix("last_") + "_unknown")
        elif not 0 <= now - at <= interval:
            reasons.append("backup_" + field.removeprefix("last_") + "_stale")
    periodic_due = recorded.get("periodic_drill_due")
    if "periodic_drill_status" in recorded:
        reason = ("backup_drill_at_stale" if periodic_due is True else
                  "backup_drill_at_unknown" if periodic_due is None else None)
        if reason is not None and reason not in reasons:
            reasons.append(reason)
    return {"state": "degraded" if reasons else "ok", "reasons": reasons,
            **{key: recorded[key] for key in ("periodic_drill_status", "periodic_drill_due")
               if key in recorded},
            # backup_failed stays the reason; the known fixed code says why
            "failure_code": recorded["last_failure_code"],
            **{key: recorded[key] for key in (
                "last_offsite_at", "last_verify_at", "last_drill_at",
                "last_restore_at", "source_last_successful_run", "max_rpo_seconds")},
            **({"methods": recorded["methods"]} if isinstance(recorded.get("methods"), dict) else {}),
            **{key: recorded[key] for key in (
                "last_cloud_upload_at", "last_cloud_upload_status", "last_cloud_error",
                "independent_escrow_interval_seconds", "independent_escrow_overdue")
               if key in recorded}}


def carried_since(key: str, active: bool, now: float) -> float | None:
    """Start of a condition observed on every health write since: the
    previous health block's mark while it held, else now; None when the
    condition is absent (the episode ends)."""
    if not active:
        return None
    marks = prev_health().get("stall_marks")
    at = marks.get(key) if isinstance(marks, dict) else None
    return at if finite_number(at) and 0 <= at <= now else now


def access_log_health(data_dir: str) -> dict:
    """Whether the newest access-log append failed (access_log.failure), without reading the log.

    The adapters withhold patient answers they cannot record; only this
    note, written by the failed append, tells the operator so."""
    import access_log
    note = access_log.failure(data_dir)
    if note is None:
        return {"state": "ok", "code": None, "since": None}
    return {"state": "failing", "code": note["code"], "since": note["since"]}


# The last-day local-LLM call block is counted at most once per this many
# seconds; between counts the previous block of the same ledger is carried.
LLM_CALLS_COUNT_S = 1800
# Wall time one count may spend reading mcs.log and its rotated copies.
LLM_CALLS_READ_S = 5.0


def llm_calls_health(data_dir: str, now: float, source: str, seconds: float) -> dict:
    """Last-day local-LLM call counts, length-stop warnings and the slot-length
    check (llm_call_report.health_block). A warning is reported beside the
    verdict and never degrades it."""
    previous = prev_health().get("llm_calls_24h")
    if (isinstance(previous, dict) and previous.get("source") == source
            and previous.get("status") in ("recorded", "partial")
            and finite_number(previous.get("counted_at"))
            and 0 <= now - previous["counted_at"] < LLM_CALLS_COUNT_S):
        return previous
    budget = min(LLM_CALLS_READ_S, seconds)
    if budget <= 0:
        return {"status": "unknown", "reason": "observation_limit", "counted_at": now, "source": source}
    try:
        import llm_call_report
        block = llm_call_report.health_block(data_dir, now, deadline=time.monotonic() + budget)
    except Exception as exc:
        return {"status": "unknown", "reason": _observation_failure(exc), "counted_at": now,
                "source": source}
    return {**block, "source": source}


def watcher_health(data_dir: str, cfg, now: float) -> dict:
    """Is the independent watcher itself still observing?

    Nothing else reads its status file, so a watcher that never starts, hangs
    or cannot save would leave every later incident unannounced. The bound is
    the watcher's own staleness rule for this producer (freshness_deadline):
    six missed 300 s watcher runs by default. A status that was never written
    or cannot be read is given the same time before it counts as stalled."""
    deadline = freshness_deadline(cfg if isinstance(cfg, dict) else {})
    path = os.path.join(data_dir, os.path.basename(WATCH_STATUS_REL))
    watched = None
    try:
        doc = safe_io.read_json_nofollow(path, STATUS_MAX_BYTES)
        watched = doc.get("watched_at") if isinstance(doc, dict) else None
        state = "unreadable"
        if finite_number(watched) and watched <= now + RUN_GRACE_S:
            state = "ok" if now - watched <= deadline else "stale"
    except FileNotFoundError:
        state = "unreadable" if os.path.lexists(path) else "missing"
    except (OSError, ValueError, RecursionError):
        state = "unreadable"
    since = carried_since("health_watch_bad_since", state != "ok", now)
    block = {"state": state, "deadline_s": deadline, "observed_at": now, "bad_since": since,
             "watched_at": watched if state in ("ok", "stale") else None,
             "stalled": state == "stale" or (since is not None and now - since >= deadline)}
    return block


def backlog_stalls(db, cfg, now: float, *, marks: dict | None = None,
                   observation: dict | None = None, checkpoint=None) -> list:
    """backlog_health.backlog_stalls, carrying episode starts through the published health.json."""
    return backlog_health.backlog_stalls(db, cfg, now, carried_since=carried_since, marks=marks,
                                         observation=observation, checkpoint=checkpoint)


def semantic_stall_detail(db, now: float, *, seconds=None, cfg=None) -> dict:
    """Counts that explain a semantic stall (never part of its verdict):
    pending user-facing and reprocess-only jobs (a job can be neither), the
    pending jobs no lane ever selects with the age of the oldest, and the resident
    lanes' last-24 h semantic turns that found the run lock busy. None = unread
    (``unselectable_oldest_age_s`` is also None when there is no such job)."""
    from semantic_due_selection import _ARRIVAL_FIRST_SQL, selectable_version_sql
    # one window for every read here: a later read gets only what the earlier ones left
    end = time.monotonic() + (HEALTH_OBSERVATION_S if seconds is None else seconds)
    try:
        user_facing, reprocess = bounded_health_read(db, lambda _check: db.execute(
            f"SELECT COALESCE(SUM({_ARRIVAL_FIRST_SQL}=0),0), "
            # CASE order keeps json_extract away from malformed payloads
            "COALESCE(SUM(CASE WHEN NOT json_valid(payload) THEN 0 "
            "WHEN COALESCE(json_extract(payload,'$.reprocess_only'),0)=1 THEN 1 ELSE 0 END),0) "
            "FROM fetch_jobs WHERE kind='semantic' AND state='pending'").fetchone(),
            seconds=end - time.monotonic())
    except Exception:
        user_facing = reprocess = None
    try:
        turns = bounded_health_read(
            db, lambda _check: llm_availability.semantic_turns_24h(db, now=now),
            seconds=end - time.monotonic())
    except Exception:
        turns = None
    try:
        idle = bounded_health_read(db, lambda _check: db.execute(
            # Keep json_extract off malformed payloads. Read both counters in one snapshot.
            "SELECT " + ", ".join(
                f"CASE WHEN json_valid(payload) THEN json_extract(payload,'$.{key}.{field}') END"
                for key, fields in ((semantic_reprocess_limits.IDLE_KEY, ("passes", "since", "status")),
                                    ("inference_reprocess", ("phase", "cap_wait_until", "cap_backlog")))
                for field in fields) +
            ", json_valid(payload)"
            " FROM fetch_jobs WHERE kind='semantic_sched' AND project_id=0 AND message_id=0").fetchone(),
            seconds=end - time.monotonic())
    except Exception:
        idle = False
    try:
        stuck, stuck_since = bounded_health_read(db, lambda _check: db.execute(
            "SELECT COUNT(*),MIN(created_at) FROM fetch_jobs WHERE kind='semantic' "
            f"AND state='pending' AND NOT {selectable_version_sql()}").fetchone(),
            seconds=end - time.monotonic())
    except Exception:
        stuck = stuck_since = None
    return {"user_facing_pending": user_facing, "reprocess_pending": reprocess,
            "unselectable_pending": stuck,
            "unselectable_oldest_age_s": (round(max(0.0, now - stuck_since), 1)
                                          if finite_number(stuck_since) else None),
            "resident_turns_24h": turns, "reprocess_idle": _reprocess_idle(idle),
            "reprocess_scan": _reprocess_scan(idle, now, cfg)}


def _reprocess_idle(row) -> dict | None:
    """Consecutive live reprocess passes that moved nothing; passes 0 = none recorded, None = unread."""
    if row is False:
        return None
    if row is None or row[0] is None:
        return {"passes": 0}
    passes, since, status = row[0], row[1], row[2]
    if (type(passes) is not int or not 0 < passes < 2**31 or not finite_number(since)
            or not isinstance(status, str) or re.fullmatch(r"[a-z0-9_]{1,64}", status) is None):
        return None
    return {"passes": passes, "since": since, "status": status}


def _reprocess_scan(row, now: float, cfg) -> dict | None:
    """Whether the whole-ledger reprocess walk is stopped, or walking with or without progress.

    reprocess_idle counts only unexpected zero-progress passes, so its passes 0
    also covers a walk held by a cap or a full backlog; this names that apart.
    ``reason`` is a code the pass itself stores. None = unread."""
    if cfg is not None:
        import semantic_policy
        try:
            scfg, errors = semantic_policy.runtime_config(cfg)
        except Exception:
            return None
        if errors or scfg["mode"] == "off":   # the pass itself stops on either
            return {"state": "stopped", "reason": "off"}
    if row is None:
        return {"state": "not_started", "reason": None}
    if row is False or not row[6]:
        return None
    phase, wait_until, backlog = row[3], row[4], row[5]
    if phase is None:
        return {"state": "not_started", "reason": None}
    if phase in ("waiting", "complete"):   # finished until new input arrives
        return {"state": "stopped", "reason": phase}
    if phase not in ("seed", "verify", "verify_patients"):
        return None
    if phase != "verify_patients":   # the patient check adopts nothing, so no cap holds it
        if finite_number(wait_until) and now < wait_until:
            return {"state": "stopped", "reason": "reprocess_cap_window"}
        if backlog is not None:
            return {"state": "stopped", "reason": "reprocess_backlog"}
    idle = _reprocess_idle(row)
    if idle is None:
        return None
    if idle["passes"]:
        return {"state": "no_progress", "reason": idle["status"]}
    return {"state": "running", "reason": None}


HEALTH_OBSERVATION_S = 0.25
NOTIFICATION_OBSERVATION_S = 2.0
HEALTH_SQL_BUDGET_S = 30.0  # one shared window for every SQL read build_health owns
HEALTH_OBSERVATION_ITEMS = 10002  # 10,000 rows plus the two boundary checks
HEALTH_OBSERVATION_ROW_BYTES = 2 * 1024 * 1024
COVERAGE_CARRY_S = 3 * COVERAGE_COUNT_S


def bounded_health_read(db, read, seconds=None, *, observation=None):
    """Bound additive reads on the tick-owned connection; preserve its transaction.

    ``observation["phase"]`` records the operation active when a stop is detected.
    """
    seconds = HEALTH_OBSERVATION_S if seconds is None else seconds  # read at call time
    started = time.monotonic()
    deadline = started + seconds

    def sampled(at, stop=None):
        if observation is not None:
            observation.update(elapsed_s=round(max(0.0, at - started), 6),
                               remaining_s=round(max(0.0, deadline - at), 6))
            if stop is not None:
                observation["stop"] = stop

    if observation is not None:
        observation.update(phase="connection_setup", budget_s=max(0.0, seconds),
                           stop="read_unavailable")
    # a depleted window starts no read at all — the callback, the SQL and
    # the savepoint all stay untouched so the tick can finish on time
    at = time.monotonic()
    sampled(at)
    if at >= deadline:
        sampled(at, "budget_exhausted")
        raise RuntimeError("observation_limit")
    items = 0

    def checkpoint():
        nonlocal items
        items += 1
        at = time.monotonic()
        if at >= deadline or items > HEALTH_OBSERVATION_ITEMS:
            sampled(at, "time_limit" if at >= deadline else "item_limit")
            raise RuntimeError("observation_limit")

    def progress():
        at = time.monotonic()
        expired = at >= deadline
        if expired:
            sampled(at, "time_limit")
        return int(expired)

    # This connection has no long-lived progress handler. Backup and detailed
    # observer handlers belong to their own connections, not the tick db.
    previous_limit = db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    previous_wait = db.execute("PRAGMA busy_timeout").fetchone()[0]
    savepoint = False
    try:
        db.execute(f"PRAGMA busy_timeout={min(previous_wait, int(seconds * 1000))}")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,
                    min(previous_limit, HEALTH_OBSERVATION_ROW_BYTES))
        db.execute("SAVEPOINT mcs_health_observation")
        savepoint = True
        db.set_progress_handler(progress, 1000)
        value = read(checkpoint)
        at = time.monotonic()
        sampled(at, "time_limit" if at >= deadline else "complete")
        if at >= deadline:
            raise RuntimeError("observation_limit")
        return value
    except Exception as exc:
        if observation is not None:
            try:
                # SQLite exposes stable numeric codes; never copy exception text.
                code = getattr(exc, "sqlite_errorcode", None)
                code = code & 255 if type(code) is int else None
                stop = {sqlite3.SQLITE_TOOBIG: "row_size_limit",
                        sqlite3.SQLITE_BUSY: "storage_busy",
                        sqlite3.SQLITE_LOCKED: "storage_busy"}.get(code)
                sampled(time.monotonic(), stop)
            except Exception:
                # Optional diagnostics must not replace the read failure or cleanup.
                pass
        raise
    finally:
        try:
            db.set_progress_handler(None, 0)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, previous_limit)
            try:
                if savepoint:
                    db.execute("RELEASE mcs_health_observation")
            finally:
                # A failed RELEASE must not leave the tick connection's short wait behind.
                db.execute(f"PRAGMA busy_timeout={previous_wait}")
        except Exception:
            if observation is not None:
                observation.update(phase="connection_cleanup", stop="read_unavailable")
            raise


def collection_diagnostics_health(db, errors, now, seconds=None):
    """Observe collection details within the existing reader budget without changing the verdict."""
    import collection_diagnostics as diagnostics
    try:
        incomplete = bounded_health_read(
            db, lambda checkpoint: diagnostics.incomplete_counts(db, now, checkpoint),
            seconds=HEALTH_OBSERVATION_S if seconds is None else min(seconds, HEALTH_OBSERVATION_S))
    except (sqlite3.Error, RuntimeError, ValueError, TypeError):
        incomplete = diagnostics.unknown_incomplete()
    return {"observed_at": now, "errors": diagnostics.error_counts(errors), "incomplete": incomplete}


def pending_health(db, now, seconds=None):
    """Use the same streamed population for counts and reasons, or keep the old count."""
    import notify_delivery_health
    try:
        breakdown = bounded_health_read(
            db, lambda check: notify_delivery_health.pending_breakdown(db, now, checkpoint=check),
            seconds=None if seconds is None else min(seconds, HEALTH_OBSERVATION_S))
    except Exception:
        # Optional diagnostics must not hide a real count failure: a real
        # SQLite error still propagates through the existing health path;
        # only a bound stop reports an honest unknown.
        try:
            row = bounded_health_read(
                db, lambda _check: db.execute(
                    "SELECT COUNT(*) c,MIN(created_at) o FROM notify_outbox WHERE "
                    + notify_delivery_health.OUTBOX_PENDING_WHERE, (now,)).fetchone(),
                seconds=seconds)
        except Exception as exc:
            if _observation_failure(exc) != "observation_limit":
                raise
            return {"pending": None, "oldest_age_s": None,
                    "pending_by_reason": {"status": "unavailable", "observed_at": now,
                                          "reason": "observation_limit"}}
        return {"pending": row["c"],
                "oldest_age_s": round(now - row["o"], 1) if row["o"] else 0,
                "pending_by_reason": {"status": "unavailable", "observed_at": now,
                                      "reason": "observation_unavailable"}}
    return {"pending": breakdown["total"],
            "oldest_age_s": (round(breakdown["oldest_age_s"], 1)
                             if breakdown["oldest_age_s"] is not None else
                             0 if breakdown["total"] == 0 else None),
            "pending_by_reason": {**breakdown, "status": "recorded", "observed_at": now}}


PATIENT_CONTEXT_S = 10.0    # one bounded count per COVERAGE_COUNT_S; production-scale correlated counts exceed 2s
_PATIENT_CONTEXT_COUNTS = ("published", "active_patients", "extraction_complete",
                           "focus_eligible", "focus_targets", "invalid_rows")


def patient_context_health(db, checked_cfg, now, source, seconds=None) -> dict:
    """Counts only, never patients: context refresh lane outcomes, extraction-complete
    and patient-focus counts, stored published contexts. Counts are reused for
    COVERAGE_COUNT_S on the same db and extraction generation; publication is
    always read from the current checked config (None when unchecked). When a
    refresh fails, the last recorded counts of the same db and generation are
    carried as 'stale_measurement' with their own observed_at for at most
    PATIENT_CONTEXT_CARRY_S, and every later pass retries; otherwise the block
    is 'unknown', never zero."""
    import extract_llm
    import patient_context_refresh
    publication = patient_context_refresh.options(checked_cfg)["publication"] if checked_cfg is not None else None
    key = {"source": source, "extract_version": extract_llm.EXTRACT_VERSION}
    prev = prev_health().get("patient_context")
    if not (isinstance(prev, dict) and prev.get("status") in ("recorded", "stale_measurement")
            and all(prev.get(k) == v for k, v in key.items())
            and all(type(prev.get(k)) is int and prev[k] >= 0 for k in _PATIENT_CONTEXT_COUNTS)):
        prev = None
    if (prev is not None and prev["status"] == "recorded" and finite_number(prev.get("observed_at"))
            and 0 <= now - prev["observed_at"] < COVERAGE_COUNT_S):
        return {**prev, "publication": publication}
    try:
        counts = bounded_health_read(db, lambda _check: {
            **patient_context_refresh.lane_metrics(db), **extract_llm.patient_progress_counts(db)},
            seconds=min(PATIENT_CONTEXT_S, seconds) if seconds is not None else PATIENT_CONTEXT_S)
    except Exception as exc:
        unknown = {"status": "unknown", "observed_at": now, "reason": _observation_failure(exc)}
        return {**carried_measurement(unknown, prev, now, max_age_s=PATIENT_CONTEXT_CARRY_S,
                                      reasons=("observation_limit", "observation_unavailable")),
                "publication": publication}
    return {**counts, "publication": publication, "status": "recorded",
            "observed_at": now, **key}


def part_holds_health(db, now, seconds=None) -> dict:
    """Held/unknown notification parts by fixed reason and retained specs (counts only)."""
    import notify_recovery_guidance
    observation = {}
    try:
        report = bounded_health_read(db, lambda _check: notify_recovery_guidance.part_hold_report(db),
                                     seconds=NOTIFICATION_OBSERVATION_S if seconds is None
                                     else min(seconds, NOTIFICATION_OBSERVATION_S),
                                     observation=observation)
    except Exception as exc:
        unknown = {"status": "unknown", "observed_at": now,
                   "reason": _observation_failure(exc), "observation": observation}
        previous = prev_health().get("notify")
        previous = previous.get("part_holds") if isinstance(previous, dict) else None
        return carried_measurement(unknown, previous, now)
    return {**report, "status": "recorded", "observed_at": now, "observation": observation}


def incomplete_parts_health(db, now, cfg=None, seconds=None, active_rows=None) -> dict:
    """Observe unfinished notification counts within the existing reader budget.

    ``active_rows``, when a list, is extended only after a complete read with
    the active rows that read counted; a stopped read leaves it untouched.
    On failure ``observation["phase"]`` names the operation active when the
    stop was detected."""
    import notify_delivery_health
    collected = []
    sink = {} if active_rows is None else {"active_rows": collected}
    observation = {}
    try:
        report = bounded_health_read(
            db, lambda check: notify_delivery_health.incomplete_parts_health(
                db, now, cfg, observation=observation, checkpoint=check, **sink),
            seconds=NOTIFICATION_OBSERVATION_S if seconds is None
            else min(seconds, NOTIFICATION_OBSERVATION_S),
            observation=observation)
        if active_rows is not None:
            active_rows.extend(collected)
    except Exception as exc:
        return {"total": None, "cards": None,
                "by_state": dict.fromkeys(("pending", "unknown", "not_sent", "held")),
                "by_plan": dict.fromkeys(("current", "superseded")),
                "oldest_age_s": None, "observed_at": now,
                "status": "unknown", "reason": _observation_failure(exc),
                "observation": observation}
    return {**report, "status": "recorded", "observation": observation}


RECOVERY_BREAKDOWN_S = 1.0


def incomplete_parts_breakdown_health(db, parts, active_rows, cfg, now, seconds=None):
    """Counts only: active unfinished parts by fixed code and applicable recovery plan.

    Classifies ``active_rows``, the rows the verdict's own read counted, so the
    unfinished-part scan and tracking-ack reproof are not repeated here. In
    the health report this runs last, using at most one second of the remaining
    observation budget. It never changes the incomplete-part verdict.
    Omitted when the measured report is not current or has no active
    unknown/not_sent/held part; a stopped read is
    'unknown' with no counts, never zero."""
    import notify_recovery_breakdown
    active = parts.get("active_by_state") if parts.get("status") == "recorded" else None
    if not isinstance(active, dict) or not any(active.get(state) for state in
                                               notify_recovery_breakdown.CLASSIFIED_STATES):
        return None
    try:
        report = bounded_health_read(
            db, lambda check: notify_recovery_breakdown.recovery_breakdown(
                db, cfg, active_rows, checkpoint=check),
            seconds=RECOVERY_BREAKDOWN_S if seconds is None else min(seconds, RECOVERY_BREAKDOWN_S))
    except Exception as exc:
        return {"status": "unknown", "reason": _observation_failure(exc), "observed_at": now}
    # Never publish counts for a population other than the one the verdict
    # measured (e.g. rows that were not handed over with the report).
    if (report["total"] != sum(active.get(state) or 0 for state in notify_recovery_breakdown.CLASSIFIED_STATES)
            or report["pending_not_classified"] != (active.get("pending") or 0)):
        return {"status": "unknown", "reason": "population_mismatch", "observed_at": now}
    return {**report, "observed_at": now}


def delivery_latency_health(db, cfg, now, seconds) -> dict:
    """Sample delivery latency apart from the card verdict, so a slow sample hides no counts."""
    import notify_scope
    import notify_delivery_health
    try:
        return bounded_health_read(db, lambda _check: notify_delivery_health._delivery_latency(
            db, notify_scope.retired_transports(cfg), now), seconds=seconds)
    except Exception as exc:
        return {"status": "unavailable", "observed_at": now, "reason": _observation_failure(exc)}


def carried_measurement(current: dict, previous, now: float, *, max_age_s=CARD_STALL_S,
                        reasons=("observation_limit",)) -> dict:
    """Keep the previous complete measurement, marked stale, when this read failed for one of ``reasons``.

    The carried value expires ``max_age_s`` after its own observation."""
    if current.get("status") != "unknown" or current.get("reason") not in reasons:
        return current
    observed = previous.get("observed_at") if isinstance(previous, dict) else None
    if (previous is None or previous.get("status") not in (None, "recorded", "stale_measurement")
            or not finite_number(observed) or not 0 <= now - observed <= max_age_s
            # every field the unknown block would publish must be carried;
            # observation is this read's own stop diagnostic, not carried data
            or any(k not in previous for k in current
                   if k not in ("status", "reason", "observation"))):
        return current
    # The original observed_at is kept so chained carries still expire.
    return {**previous, **{k: current[k] for k in ("observation",) if k in current},
            "status": "stale_measurement", "reason": current["reason"],
            "age_s": round(now - observed, 1)}


def _notification_section(db, result: dict, cfg, now: float, remaining) -> dict:
    """Cards, undelivered parts, the pending outbox and held sends, and the notify state they add up to."""
    import notify_scope
    import notify_delivery_health
    from mcs_queries import json_or_null
    notify_res = result.get("notify") or {}
    notify_state = ("incomplete"
                    if notify_res.get("failed") or notify_res.get("skipped")
                    else "parked" if notify_res.get("parked") else "ok")
    # a signal digest scheduled interval_h ahead and never attempted is
    # waiting by design, not pending delivery — everything else counts
    # from its creation, including retries with a future next_try
    card_observation = {}
    card_started = time.monotonic()
    try:
        cards_health = bounded_health_read(
            db, lambda _check: notify_delivery_health.health_cards(db, cfg, observation=card_observation),
            seconds=min(NOTIFICATION_OBSERVATION_S, remaining()),
            observation=card_observation)
    except Exception as exc:
        cards_health = dict.fromkeys((
            "pending", "delivered", "update_failed", "delivery_unknown", "message_deleted",
            "revoked", "oldest_pending_age_s", "layout_inventory", "unknown_parts",
            "recovery_parts", "unknown_part_resolution", "renders_queued", "renders_unknown", "attempts_unsettled",
            "retired_unsettled", "retired_items", "oldest_unsettled_age_s", "unsettled",
            "last_delivered_at"))
        cards_health.update(status="unknown", observed_at=now, reason=_observation_failure(exc),
                            completion={"status": "unknown", "observed_at": now,
                                        "reason": _observation_failure(exc)})
        if card_observation.get("stop") == "complete":
            card_observation["stop"] = "read_unavailable"
    else:
        cards_health["observed_at"] = now
        if isinstance(cards_health.get("completion"), dict):
            # Only what is left of the same card window: the sample never adds time.
            cards_health["completion"]["latency"] = delivery_latency_health(
                db, cfg, now, min(remaining(), max(0.0, NOTIFICATION_OBSERVATION_S
                                                   - (time.monotonic() - card_started))))
    cards_health["observation"] = card_observation
    cards_health = carried_measurement(cards_health, prev_health().get("cards"), now)
    cards_unknown = cards_health.get("status") == "unknown"
    previous_notify = prev_health().get("notify")
    active_part_rows = []
    incomplete_parts = carried_measurement(
        incomplete_parts_health(db, now, cfg, seconds=min(NOTIFICATION_OBSERVATION_S, remaining()),
                                active_rows=active_part_rows),
        previous_notify.get("incomplete_parts") if isinstance(previous_notify, dict) else None, now)
    # an unmeasurable read is not unfinished work: it is reported under its
    # own reason, never as a measured count of incomplete parts
    parts_unmeasured = incomplete_parts['status'] == 'unknown'
    # parts that only wait for a person's approved resolution past a day are
    # reported under human_wait, not as newly unfinished work
    parts_waiting, unknown_waiting = human_wait_counts(incomplete_parts)
    parts_incomplete = not parts_unmeasured and (bool(
        incomplete_parts.get('active_total', incomplete_parts['total']) - parts_waiting) or bool(
        incomplete_parts.get('unknown_parts_total', 0) - unknown_waiting))
    part_holds = part_holds_health(db, now, seconds=min(NOTIFICATION_OBSERVATION_S, remaining()))
    outbox = pending_health(db, now, seconds=remaining())
    # an unmeasurable pending count can never read as delivered work
    pending_unknown = outbox["pending"] is None
    if pending_unknown:
        notify_state = "incomplete"
    retired = notify_scope.retired_transports(cfg)
    marks = ",".join("?" * len(retired))
    # Preserve retired receipts while excluding only events whose sealed
    # batches all belong to retired transports from live held work.
    on_retired = (
        "o.route='interactive' AND EXISTS(SELECT 1 FROM "
        "notification_intent_batches b WHERE b.event_id=o.event_id "
        f"AND b.transport IN ({marks})) AND NOT EXISTS(SELECT 1 FROM "
        "notification_intent_batches b WHERE b.event_id=o.event_id "
        f"AND b.transport NOT IN ({marks}))") if retired else "0"
    waited = now - HUMAN_WAIT_S
    try:
        _held_rows = bounded_health_read(db, lambda _check: db.execute(f"""
          SELECT CASE
            WHEN code IN ('send_outcome_unknown','restore_text_unverified',
                          'payload_or_progress_invalid','delivery_changed',
                          'deferred_after_partial','policy_changed','stale_after_partial',
                          'send_usage','pre_send_failure','internal_failure',
                          'payload_invalid','resend_exhausted','dispatch_failed',
                          'restore_hold','restore_unlinked')
              THEN code
            WHEN code IS NULL THEN 'not_recorded'
            ELSE 'unknown'
          END AS reason, retired, COUNT(*) AS count,
          COALESCE(SUM(held_at<=?),0) AS waiting, MIN(CASE WHEN held_at<=? THEN held_at END) AS waiting_since
          FROM (
            SELECT json_extract({json_or_null('o.progress')},'$.hold_reason') AS code,
                   ({on_retired}) AS retired,
                   CASE WHEN typeof(o.updated_at) IN ('integer','real') THEN o.updated_at END AS held_at
            FROM notify_outbox o WHERE state='failed' AND next_try IS NULL
          ) GROUP BY reason, retired ORDER BY reason
        """, (waited, waited, *retired * 2)).fetchall(), seconds=remaining())
    except Exception as exc:
        held = held_waiting = None
        held_waiting_since = None
        retired_held = None
        held_reasons = {"status": "unknown", "observed_at": now,
                        "reason": _observation_failure(exc)}
    else:
        held_reasons = {}
        retired_held = held_waiting = 0
        held_waiting_since = None
        for row in _held_rows:
            if row["retired"]:
                retired_held += row["count"]
            else:
                held_reasons[row["reason"]] = row["count"]
                # a send held past a day waits for a person; it stays counted in held
                held_waiting += row["waiting"]
                since = row["waiting_since"]
                if finite_number(since) and (held_waiting_since is None or since < held_waiting_since):
                    held_waiting_since = since
        held = sum(held_reasons.values())
    # an unmeasurable held queue can never read as delivered work
    if held is None:
        notify_state = "incomplete"
    held_new = held - held_waiting if held is not None else None
    # held sends keep their posts' attachments past retention; old ones
    # are counted so files kept for them never sit on disk unnoticed
    held_pins = {"count": 0, "bytes": 0}
    if held_new:
        notify_state = "incomplete"
    if held:
        try:
            held_pins = bounded_health_read(
                db, lambda _check: maintenance.held_pinned_attachments(db, now),
                seconds=remaining())
        except Exception:
            held_pins = {"count": None, "bytes": None}
    if parts_incomplete or parts_unmeasured or cards_unknown:
        notify_state = "incomplete"
    # the worker's crash-safety witness: an unclean journal stops new sends
    # silently, so its state is observed here even though health never gates them.
    # read_limited is not damage but an unmeasurable read: the byte/row budget is
    # generous, yet a journal left over the cap by an unresolved fault keeps every
    # scan from ever reaching the torn lines behind it — so it is reported the
    # same way as the parts/cards measurements, as a transient unavailability
    import notify_journal
    import notify_spool
    import notify_auto_verify
    journal_state, _attempts = notify_journal.scan_state(
        notify_spool.notify_dirs(notify_spool.data_root(db)), missing_ok=True,
        deadline=time.monotonic() + min(5.0, remaining()),
        max_bytes=notify_auto_verify.JOURNAL_MAX_BYTES,
        max_rows=notify_auto_verify.JOURNAL_MAX_ROWS)
    journal_unhealthy = journal_state in ("incomplete", "unreadable")
    journal_unavailable = journal_state == "read_limited"
    if journal_unhealthy or journal_unavailable:
        notify_state = "incomplete"
    return {"result": notify_res, "state": notify_state, "journal_state": journal_state,
            "journal_unhealthy": journal_unhealthy, "journal_unavailable": journal_unavailable,
            "cards": cards_health,
            "cards_unknown": cards_unknown, "incomplete_parts": incomplete_parts,
            "active_part_rows": active_part_rows, "parts_unmeasured": parts_unmeasured,
            "parts_incomplete": parts_incomplete, "part_holds": part_holds, "outbox": outbox,
            "pending_unknown": pending_unknown, "held": held, "held_new": held_new,
            "retired_held": retired_held,
            "held_reasons": held_reasons, "held_pins": held_pins,
            "human_wait": _human_wait(incomplete_parts, parts_waiting, unknown_waiting,
                                      held_waiting, held_waiting_since, now)}


def _human_wait(parts: dict, parts_waiting: int, unknown_waiting: int, held_waiting,
                held_since, now: float) -> dict:
    """Notification work only a person can settle, waiting past HUMAN_WAIT_S: counts and the oldest age.

    Shown beside the verdict, never hidden: these items alone do not degrade health."""
    ages = [max(0.0, now - held_since)] if held_since is not None else []
    wait = parts.get("human_wait") if isinstance(parts, dict) else None
    if (parts_waiting or unknown_waiting) and isinstance(wait, dict) and finite_number(wait.get("oldest_age_s")):
        ages.append(wait["oldest_age_s"])
    return {"held": held_waiting, "parts": parts_waiting, "unknown_parts": unknown_waiting,
            "oldest_age_s": round(max(ages), 1) if ages else None,
            "after_s": HUMAN_WAIT_S}


def _queue_rows(db, remaining):
    """Pending semantic and extract-QC job counts with their oldest creation; None when unread."""
    try:
        return bounded_health_read(db, lambda _check: (
            db.execute(
                "SELECT COUNT(*) c, MIN(created_at) o FROM fetch_jobs "
                "WHERE kind='semantic' AND state='pending'").fetchone(),
            db.execute(
                "SELECT COUNT(*) c, MIN(created_at) o FROM fetch_jobs "
                "WHERE kind='extract_qc' AND state='pending'").fetchone()),
            seconds=remaining())
    except Exception:
        return None


def _queue_block(row, now: float) -> dict:
    return ({"pending": row["c"], "oldest_age_s": round(now - row["o"], 1) if row["o"] else 0}
            if row is not None else
            {"pending": None, "oldest_age_s": None, "status": "unknown", "observed_at": now})


def _coverage_section(db, now: float, source: str, extract_version: int, remaining) -> dict:
    """Current extraction-generation coverage, reused from the cache while it is still valid."""
    from mcs_queries import current_extract_pred, json_or_null
    coverage = cached_coverage(extract_version, now, source)
    if coverage is None:
        try:
            # join from the rare artifact side: an EXISTS per eligible
            # message scans the whole table on any data shape
            poison, total, current = bounded_health_read(db, lambda _check: (
                db.execute(
                    f"SELECT COUNT(DISTINCT bad.message_id) FROM artifacts bad "
                    "JOIN messages m ON m.message_id=bad.message_id "
                    "WHERE bad.kind='extract_llm' AND NOT json_valid(bad.meta) "
                    f"AND {ELIGIBLE_MESSAGE}").fetchone()[0],
                db.execute(
                    f"SELECT COUNT(*) FROM messages m WHERE {ELIGIBLE_MESSAGE}"
                ).fetchone()[0],
                db.execute(f"""
                  SELECT COUNT(DISTINCT m.message_id) FROM artifacts a
                    JOIN messages m ON m.message_id=a.message_id
                    WHERE a.kind='extract_llm' AND {ELIGIBLE_MESSAGE}
                      {current_extract_pred('a', 'm')}
                      AND json_extract({json_or_null('a.meta')},'$.extract_version')=?
                """, (extract_version,)).fetchone()[0]),
                seconds=remaining())
        except Exception as exc:
            coverage = {
                "extract_version": extract_version,
                "current": None, "eligible": None, "poison_gated": None,
                "ratio": None, "counted_at": None, "source": source,
                "status": "unknown", "reason": _observation_failure(exc)}
            previous = prev_health().get("extract_v2_coverage")
            counted_at = previous.get("counted_at") if isinstance(previous, dict) else None
            if (isinstance(previous, dict)
                    and previous.get("status") in ("recorded", "stale_measurement")
                    and previous.get("extract_version") == extract_version
                    and previous.get("source") == source
                    and finite_number(counted_at)
                    and 0 <= now - counted_at <= COVERAGE_CARRY_S
                    and all(type(previous.get(k)) is int and previous[k] >= 0
                            for k in ("current", "eligible", "poison_gated"))):
                coverage = {**previous, "status": "stale_measurement",
                            "reason": coverage["reason"],
                            "age_s": round(now - counted_at, 1)}
        else:
            coverage = {
                "extract_version": extract_version,
                "current": current, "eligible": total,
                "poison_gated": poison,
                "ratio": round(current / total, 4) if total else None,
                "counted_at": now, "source": source, "status": "recorded"}
    return coverage


def _intake_section(db, result: dict, coll: dict, source: str, remaining) -> tuple[str, bool]:
    """Whether semantic intake left unstored work: (state, diagnostic unpersisted); marks collection incomplete."""
    try:
        unstored_state = 'present' if bounded_health_read(
            db, lambda _check: semantic_intake_unstored.unstored_epoch(db),
            seconds=remaining()) else 'none_observed'
    except Exception:
        unstored_state = 'unverified'
    previous_intake = prev_health()
    diagnostic_unpersisted = (any(
        isinstance(error, str) and ': semantic_intake_diagnostic_unpersisted' in error
        for error in result.get('errors', ()))
        or previous_intake.get('semantic_intake_diagnostic_unpersisted') is True
        and previous_intake.get('semantic_intake_source') == source)
    if diagnostic_unpersisted:
        unstored_state = 'unverified'
    if unstored_state != 'none_observed':
        coll['collection'] = 'incomplete'
        # an unstored or unverified intake is a gap of its own, not a missing room's recheck
        coll['collection_detail'] = None
    return unstored_state, diagnostic_unpersisted


_FAILURE_REASON = re.compile(r"[a-z0-9_]{1,64}")


def _attention_items(db, now: float, cards_health: dict, remaining) -> dict:
    """Itemized attention: fresh job failures, due work never picked up, and old unsettled deliveries."""
    # Itemized attention separates synthetic job and delivery populations;
    # an aggregate status alone cannot identify which saved work needs review.
    # Three separate signals: fresh failures (24h), due-but-never-
    # picked rows (updated_at==created_at — attempts alone cannot tell
    # starvation from healthy rotation jobs like reconcile, which
    # progress by payload page with attempts=0), and old unsettled
    # deliveries. Informational only — 'overall' keeps its own rules.
    lease_marks = ','.join('?' for _ in fetch_job_kinds.LEASE_KINDS)
    try:
        _failed_rows, _unstarted_rows = bounded_health_read(db, lambda _check: (
            db.execute(
                # A semantic failure also names its bounded reason_code.
                "SELECT kind,CASE WHEN kind='semantic' THEN COALESCE(reason_code,'unrecorded') END r,"
                "COUNT(*) c,MAX(updated_at) u FROM fetch_jobs "
                "WHERE state='failed' AND updated_at>=? GROUP BY kind,r",
                (now - 86400,)).fetchall(),
            db.execute(
                "SELECT kind,COUNT(*) c,MIN(created_at) o "
                "FROM fetch_jobs WHERE state='pending' "
                # Lease rows are not work — an expired one is a released claim awaiting sweep.
                f"AND kind NOT IN ({lease_marks}) "
                "AND COALESCE(attempts,0)=0 AND updated_at<=created_at "
                "AND next_try<=? GROUP BY kind", (*fetch_job_kinds.LEASE_KINDS, now)).fetchall()),
            seconds=remaining())
    except Exception as exc:
        return {"status": "unknown", "observed_at": now,
                "reason": _observation_failure(exc)}
    failed_by_kind, semantic_reasons = {}, {}
    for r in _failed_rows:
        failed_by_kind[r["kind"]] = failed_by_kind.get(r["kind"], 0) + r["c"]
        if r["kind"] == "semantic":
            reason = r["r"] if _FAILURE_REASON.fullmatch(r["r"] or "") else "unknown"
            semantic_reasons[reason] = semantic_reasons.get(reason, 0) + r["c"]
    return {
        "failed_jobs_24h": failed_by_kind,
        "failed_semantic_reasons_24h": semantic_reasons,
        "failed_jobs_latest_at": max(
            (r["u"] for r in _failed_rows if r["u"] is not None),
            default=None),
        "pending_unstarted": {
            r["kind"]: {"count": r["c"],
                        "oldest_age_s": round(now - r["o"], 1)}
            for r in _unstarted_rows},
        "delivery_unsettled": {
            "attempts": cards_health["attempts_unsettled"],
            "oldest_age_s": cards_health["oldest_unsettled_age_s"]},
    }


def _stall_marks(db, cfg, now: float, checked: bool, remaining) -> tuple[dict, list, dict]:
    """Run the backlog stall checks within the shared window: (episode marks, reasons, check record)."""
    # an unchecked run (no config) carries the episode marks forward
    prev_marks = prev_health().get("stall_marks") if not checked else None
    stall_marks: dict = dict(prev_marks) if isinstance(prev_marks, dict) else {}
    stall_observation: dict = {}
    try:
        stalls = (bounded_health_read(
                      db, lambda _check: backlog_stalls(
                          db, cfg, now, marks=stall_marks, observation=stall_observation,
                          checkpoint=_check),
                      seconds=remaining(), observation=stall_observation)
                  if checked else [])
    except Exception as e:
        # a plain reason code: health_watch validates codes as snake_case
        # and would otherwise drop every reason in the list. An observation
        # failure is not a run error — it must not echo into result["errors"]
        # and double-report as a postprocess stage error; the bounded
        # observation record carries the fixed diagnosis instead.
        stalls = ["stall_check_failed"]
        stall_check = {"status": "unknown", "observed_at": now,
                       "reason": _observation_failure(e),
                       "observation": stall_observation}
        code = getattr(e, "sqlite_errorcode", None)
        if type(code) is int:
            stall_check["sqlite_code"] = code & 255
    else:
        stall_check = {"status": "recorded" if checked else "unknown",
                       "observed_at": now, "observation": stall_observation}
        if not checked:
            stall_check["reason"] = "config_not_loaded"
    return stall_marks, stalls, stall_check


def _stamp_section(result: dict) -> dict:
    """Only the collection-time proof state and counts. Neither authorizes a send."""
    stamps = result.get("stamps")
    if not isinstance(stamps, dict):
        return {}
    counts = {key: stamps[key] for key in (
        "confirmed", "unknown", "rejected", "held", "account_unverified", "account_mismatch",
        "intent_expired", "publish_pending", "publish_oldest_wait_s", "publish_failed", "publish_retry_repaired")
        if type(stamps.get(key)) is int and stamps[key] >= 0}
    check = result.get("collection_account_check")
    if check in ("matched", "mismatch", "unverified"):
        counts["collection_account_check"] = check
    return {"stamp_delivery": counts}


def _shadow_section(result: dict) -> dict:
    shadow = result.get("metadata_shadow") or {"mode": "off", "reason": "not_run"}
    shadow_health = {key: shadow[key] for key in (
        "mode", "reason", "due", "fetched", "published", "deferred", "budget_s", "elapsed_s",
        "interval_s", "backoff_s", "deferred_reasons") if key in shadow}
    shadow_health["error_count"] = len(shadow.get("errors") or [])
    # Only counts, never the per-post errors or the identities of actors.
    for key in ("reactions_changed", "card_updates", "card_refresh_deferred"):
        if type(shadow.get(key)) is int:
            shadow_health[key] = shadow[key]
    actors = shadow.get("actors")
    if isinstance(actors, dict):
        counts = {key: actors[key] for key in ("due", "fetched", "complete", "deferred", "card_updates")
                  if type(actors.get(key)) is int}
        shadow_health["actors"] = {**counts, "error_count": len(actors.get("errors") or [])}
    return shadow_health


def _run_section(db, result: dict, status: str, now: float, remaining) -> dict:
    """The run block: the producer's own record plus the latest interruption, deferred stages and stop point."""
    run = dict(result.get("run") or {})
    from operational_status import interrupted_runs
    try:
        run["last_interrupt"] = bounded_health_read(
            db, lambda _check: interrupted_runs(db, now=now),
            seconds=min(HEALTH_OBSERVATION_S, remaining()))
    except Exception:
        run["last_interrupt"] = {"status": "unavailable", "observed_at": now,
                                 "reason": "observation_unavailable"}
    if result.get("deferred_stages"):
        run["deferred_stages"] = list(result["deferred_stages"])
    # per-stage elapsed seconds of the latest tick (unlocked model windows
    # included), readable alongside the run log
    stages = result.get("stage_elapsed_s")
    if isinstance(stages, dict):
        run["stage_elapsed_s"] = {
            name: value for name, value in stages.items()
            if type(name) is str and type(value) in (int, float) and math.isfinite(value)}
    from collection_diagnostics import valid_stop
    stop = valid_stop(result.get("stop")) if status in ("failed", "session_expired") else None
    if stop is not None:
        run["stop"] = stop
    return run


def _backup_section(cfg, now: float) -> dict:
    # no loaded config is no backup evidence — never report it 'disabled'
    backup = (backup_health(cfg or {}, now) if cfg is not CONFIG_NOT_LOADED
              else {"state": "unknown", "reasons": ["config_not_loaded"]})
    try:
        backup["local"] = local_backup.local_backup_status(now=now)
    except Exception:
        backup["local"] = {"state": "unknown", "newest_age_s": None,
                           "observed_at": now}
    return backup


def _overall(status: str, *, real_errors: list, collection_ok: bool, notify_state: str,
             stalls: list, degraded: bool) -> str:
    """failed for a failed run; degraded for any real fault; ok only when nothing is wrong."""
    overall = ("failed" if status in ("failed", "session_expired")
               else "degraded"
               if (real_errors or not collection_ok
                   or notify_state == "incomplete" or stalls)
               else "ok")
    if degraded and overall == "ok":
        overall = "degraded"
    return overall


def _last_ok_at(overall: str, now: float) -> float | None:
    previous = prev_health()
    last_ok_at = (now if overall == "ok" else previous.get(
        "last_ok_at", previous.get("at") if previous.get("overall") == "ok" else None))
    if (isinstance(last_ok_at, bool)
            or not isinstance(last_ok_at, (int, float))
            or not 0 <= last_ok_at < float("inf")):
        last_ok_at = None
    return last_ok_at


def _state_reasons(status: str, errors: list, real_errors: list, collection_issue: bool, notify: dict,
                   ocr: dict, stalls: list, *, run_overdue: bool, guard_violations: bool,
                   backup_bad: bool, ocr_bad: bool, disk_low: bool, backup_deferred: bool,
                   backup_local_overdue: bool, access_bad: bool, heartbeat_bad: bool) -> list:
    """Fixed reason codes for every fault present, in their stable order, then the stall reasons."""
    notify_res = notify["result"]
    return [
        code for code, present in (
            ("run_failed", status == "failed"),
            ("session_expired", status == "session_expired"),
            ("stage_errors", bool(real_errors)),
            ("code_changed", "code_changed" in errors),
            ("run_deadline_exceeded", run_overdue),
            ("ledger_relation_violations", guard_violations),
            ("backup_not_verified", backup_bad),
            (ocr.get("reason"), ocr_bad),
            ("collection_incomplete", collection_issue),
            ("notification_failed", bool(notify_res.get("failed"))),
            ("notification_deferred", bool(notify_res.get("skipped"))),
            ("notification_parked", bool(notify_res.get("parked"))),
            ("notification_held", bool(notify["held_new"])),
            ("notification_pending", bool(notify["outbox"]["pending"])),
            ("notification_pending_unavailable", notify["pending_unknown"]),
            ("notification_parts_incomplete", notify["parts_incomplete"]),
            ("notification_parts_unavailable", notify["parts_unmeasured"]),
            ("notification_cards_unavailable", notify["cards_unknown"]),
            ("notification_journal_incomplete", bool(notify.get("journal_unhealthy"))),
            ("notification_journal_unavailable", bool(notify.get("journal_unavailable"))),
            ("disk_low", disk_low),
            ("backup_deferred_deadline", backup_deferred),
            ("backup_local_overdue", backup_local_overdue),
            ("access_log_unwritable", access_bad),
            ("heartbeat_failed", heartbeat_bad),
        ) if present] + stalls


def _recovery_breakdown(db, incomplete_parts: dict, active_part_rows: list, cfg, now: float,
                        remaining) -> None:
    """Diagnostic only and last: it never takes time from the other sections."""
    if incomplete_parts.get("status") == "stale_measurement":
        carried = incomplete_parts.pop("recovery_breakdown", None)
        if isinstance(carried, dict) and carried.get("status") in ("recorded", "partial", "stale_measurement"):
            incomplete_parts["recovery_breakdown"] = {
                **carried, "status": "stale_measurement",
                "age_s": incomplete_parts.get("age_s")}
    else:
        incomplete_parts.pop("recovery_breakdown", None)
        breakdown = incomplete_parts_breakdown_health(
            db, incomplete_parts, active_part_rows, cfg, now, seconds=remaining())
        if breakdown is not None:
            incomplete_parts["recovery_breakdown"] = breakdown


def _heartbeat_evidence(value) -> dict | None:
    """Only the fixed URL-free heartbeat fields may cross into health.json."""
    if type(value) is not dict or not finite_number(value.get("at")):
        return None
    if value.get("state") == "sent":
        return {"state": "sent", "at": value["at"]}
    if (value.get("state") == "failed"
            and value.get("reason") in health_heartbeat.HEARTBEAT_FAILURE_REASONS):
        return {"state": "failed", "reason": value["reason"], "at": value["at"]}
    return None


def build_health(db, result: dict, status: str,
            run_id: int | None = None, *, cfg: dict | None = None,
            deadline: float | None = None) -> dict:
    """Per-subsystem machine-readable state: collection completeness,
    notification completion, extract/QC backlog lag, and current
    extraction-generation coverage. Observations expose only counts,
    fixed reasons and timestamps. Notification freshness checks may read
    bounded source rows; no source body is included in the report.
    `run_id` binds this evidence to the source run that produced it.
    `deadline` (monotonic, e.g. the watchdog's hard deadline) bounds every
    observation together with the shared pool — past it each section must
    report honest unknown, never keep reading while the process is killed."""
    # load what the sections need before the shared window starts, so a first
    # import never spends the SQL budget
    import extract_llm
    import notify_scope  # noqa: F401
    import notify_spool

    extract_version = extract_llm.EXTRACT_VERSION
    now = time.time()
    # Every SQL read this build owns shares one window; a slow table spends
    # the pool and later sections report honest 'unknown' instead of
    # stalling the tick past the watchdog's patience. The caller's hard
    # deadline caps the same window — a read started with ten seconds left
    # never claims a fresh thirty.
    observation_end = time.monotonic() + HEALTH_SQL_BUDGET_S
    if deadline is not None:
        observation_end = min(observation_end, deadline)

    def remaining():
        return max(0.0, observation_end - time.monotonic())

    # first, before the SQL sections can spend the window: a slow ledger is when a
    # drain deadline leaves commands behind. A deadline's leftovers are a
    # deferral; still queued past CMD_INT_STALL_S, repeated drains missed them.
    command_intake = command_intake_backlog(
        notify_spool.notify_dirs(notify_spool.data_root(db))["cmd_int"], now, remaining())
    notify = _notification_section(db, result, cfg, now, remaining)
    incomplete_parts = notify["incomplete_parts"]
    queue_rows = _queue_rows(db, remaining)
    checked = isinstance(cfg, dict) and cfg is not CONFIG_NOT_LOADED
    semantic_detail = semantic_stall_detail(db, now, seconds=remaining(), cfg=cfg if checked else None)
    scan = semantic_detail["reprocess_scan"]
    if not checked and scan is not None and scan["state"] in ("running", "no_progress"):
        # the unread settings may have switched the lane off since the last pass
        semantic_detail["reprocess_scan"] = None
    import semantic_unsent_defers
    semantic_detail.update(semantic_unsent_defers.health_detail(
        db, lambda read: bounded_health_read(db, read, seconds=remaining())))
    source = ledger_key(db)
    coll = collection(result, status)
    unstored_state, diagnostic_unpersisted = _intake_section(db, result, coll, source, remaining)
    free_mb = attachment_free_mb()
    attention = _attention_items(db, now, notify["cards"], remaining)
    stall_marks, stalls, stall_check = _stall_marks(db, cfg, now, checked, remaining)
    errors = result.get("errors") or []
    # A mid-tick mcs/ change is a deploy guard, not a fault: skipped
    # stages rerun next tick on the new code. The run row keeps
    # 'partial' + code_changed for audit, but it must not degrade
    # health or fire a monitoring alert by itself.
    from collection_diagnostics import classify
    recorded_errors = [e for e in errors if e != "code_changed"]
    # A jobs-only or deferred run checked no unread, so its report keeps naming what the last check
    # could not collect, as collection() keeps that check's verdict. A failure reports only itself.
    collected = unread_collected(result, status)
    kept_errors = recorded_errors if collected else prev_health().get("unread_errors")
    unread_errors = list(kept_errors) if isinstance(kept_errors, list) else []
    diagnosed_errors = (recorded_errors if collected or _unread_failed(result, status)
                        else [*unread_errors, *recorded_errors])
    real_errors = [e for e in recorded_errors if classify(e) not in ("deferred", "reevaluate")]
    shadow_health = _shadow_section(result)
    run = _run_section(db, result, status, now, remaining)
    run_overdue = run.get("overshoot_s", 0) > 0
    from ledger_audit import guard_status
    try:
        guards = bounded_health_read(db, lambda _check: guard_status(db),
                                     seconds=remaining())
    except Exception:
        # guard_status already fails to this honest 'unverifiable' shape
        guards = {"state": "unknown", "relations": []}
    coverage = _coverage_section(db, now, source, extract_version, remaining)
    guard_violations = any(
        relation["existing_count"] or relation["shadow_count"]
        for relation in guards["relations"])
    backup = _backup_section(cfg, now)
    backup_bad = backup["state"] not in ("ok", "disabled")
    ocr = ocr_health.attachment_ocr_health(notify_spool.data_root(db), cfg if checked else None, now,
                                           deadline=observation_end)
    watch = watcher_health(notify_spool.data_root(db), cfg if checked else None, now)
    access = access_log_health(notify_spool.data_root(db))
    access_bad = access["state"] != "ok"
    stall_marks["health_watch_bad_since"] = watch["bad_since"]
    if command_intake["state"] == "stalled":
        stalls = [*stalls, "cmd_int_backlog_stalled"]
    ocr_bad = ocr_health.degrades_overall(ocr)
    skipped = result.get("backup_skipped")
    disk_low = attachment_disk_low(free_mb) or skipped == "disk_low"
    # M7: a backup skipped for lack of time is news only once the newest
    # daily copy is older than a day — one late tick is not an incident.
    # A completed staged copy is verification in progress, not a skip; the
    # ordinary overdue threshold below bounds how long it may wait.
    staged_pending = (result.get("backup_staged") is True
                      or backup["local"].get("staged") is True)
    age = local_backup.newest_backup_age_s() if skipped == "deadline" else 0
    backup_deferred = (skipped == "deadline" and not staged_pending
                       and (age is None or age > 86400))
    # whatever the cause (repeated failures, ticks never reaching housekeeping),
    # a newest daily copy past the overdue age is news. A missing copy gets one
    # continuous episode before absence alone is an incident, so a fresh install
    # does not warn before its first backup opportunity.
    local_age = backup["local"].get("newest_age_s")
    missing_since = carried_since("backup_local_missing_since",
                                  backup["local"].get("state") == "missing", now)
    stall_marks["backup_local_missing_since"] = missing_since
    missing_overdue = (missing_since is not None
                       and now - missing_since > local_backup.BACKUP_OVERDUE_S)
    backup_local_overdue = (not backup_deferred and (
        (finite_number(local_age) and local_age > local_backup.BACKUP_OVERDUE_S)
        or missing_overdue))
    heartbeat = _heartbeat_evidence(result.get("heartbeat"))
    heartbeat_bad = heartbeat is not None and heartbeat["state"] == "failed"
    # A postcheck failure is independent of the collection result. Use the
    # same observation for the watcher's verdict, last healthy time and code.
    recovery_bad = False
    with suppress(Exception):
        import recovery_postcheck
        recovery_bad = recovery_postcheck.last_failed() is not None
    overall = _overall(status, real_errors=real_errors, collection_ok=coll["collection"] == "ok",
                       notify_state=notify["state"], stalls=stalls,
                       degraded=bool(run_overdue or guard_violations or backup_bad or ocr_bad
                                     or backup_deferred or backup_local_overdue or access_bad
                                     or heartbeat_bad or recovery_bad))
    last_ok_at = _last_ok_at(overall, now)
    # A failed run already has its own alert. Report a separate gap only
    # when there is evidence beyond the run failure itself.
    collection_issue = coll["collection"] != "ok" and (
        overall != "failed" or bool(coll["incomplete_projects"] or coll["coverage_stalled"])
        or unstored_state != "none_observed")
    state_reasons = _state_reasons(
        status, errors, real_errors, collection_issue, notify, ocr, stalls, run_overdue=run_overdue,
        guard_violations=guard_violations, backup_bad=backup_bad, ocr_bad=ocr_bad,
        disk_low=disk_low, backup_deferred=backup_deferred,
        backup_local_overdue=backup_local_overdue, access_bad=access_bad,
        heartbeat_bad=heartbeat_bad)
    if recovery_bad:
        state_reasons.append("recovery_postcheck_failed")
    report = {
        "overall": overall, "run_status": status,
        "last_ok_at": last_ok_at,
        "state_reasons": state_reasons,
        "run_id": run_id,
        "run": run,
        "ledger_guards": guards,
        "backup": backup,
        **({"heartbeat": heartbeat} if heartbeat is not None else {}),
        "attachment_ocr": ocr,
        "access_log": access,
        "command_intake": command_intake,
        "at": now,
        "unread_at": unread_at(result, status, now),
        "unread_errors": unread_errors,
        **coll,
        "semantic_intake_unstored": unstored_state,
        "semantic_intake_diagnostic_unpersisted": diagnostic_unpersisted,
        "semantic_intake_source": source,
        "collection_diagnostics": collection_diagnostics_health(
            db, diagnosed_errors, now, seconds=remaining()),
        "disk_free_mb": round(free_mb) if free_mb is not None else None,
        "disk_low": disk_low,
        "notify": {"state": notify["state"],
                   "journal_state": notify["journal_state"],
                   **notify["outbox"],
                   "held": notify["held"],
                   "held_reasons": notify["held_reasons"],
                   "retired_held": notify["retired_held"],
                   "held_pinned_attachments": notify["held_pins"],
                   "human_wait": notify["human_wait"],
                   "incomplete_parts": incomplete_parts,
                   "part_holds": notify["part_holds"]},
        "semantic_jobs": {**_queue_block(queue_rows[0] if queue_rows is not None else None, now),
                          **semantic_detail},
        "extract_qc_jobs": _queue_block(queue_rows[1] if queue_rows is not None else None, now),
        # key kept for health.json consumers; the value is the current version
        "extract_v2_coverage": coverage,
        "cards": notify["cards"],
        "metadata_shadow": shadow_health,
        **_stamp_section(result),
        "attention": attention,
        "patient_context": patient_context_health(
            db, cfg if checked else None, now, source, seconds=remaining()),
        "stall_marks": stall_marks,
        "stall_check": stall_check,
        # reported beside the verdict, not in it: a watcher that reads this
        # file again has by that act disproved its own stall
        "health_watch": watch,
        "llm_calls_24h": llm_calls_health(notify_spool.data_root(db), now, source, remaining()),
        **early_warnings(db, result, free_mb, command_intake=command_intake),
        "errors": list(result.get("errors") or []),
    }
    _recovery_breakdown(db, incomplete_parts, notify["active_part_rows"], cfg, now, remaining)
    return report


def ledger_key(db) -> str:
    """Short opaque identity of the db file (no path in health)."""
    import hashlib
    try:
        path = db.execute("PRAGMA database_list").fetchone()[2] or ""
    except (sqlite3.Error, IndexError, TypeError):
        path = ""
    return hashlib.sha256(os.path.realpath(path).encode()).hexdigest()[:12]


def cached_coverage(version, now: float, source: str) -> dict | None:
    """The previous health block's extraction coverage while it is
    younger than COVERAGE_COUNT_S, for the same extract version and the
    same db — three full COUNTs over every eligible message ran on
    every tick and every deep run. None means count now."""
    cov = prev_health().get("extract_v2_coverage")
    if (not isinstance(cov, dict) or cov.get("extract_version") != version
            or cov.get("source") != source):
        return None
    at = cov.get("counted_at")
    if not finite_number(at) or not 0 <= now - at < COVERAGE_COUNT_S:
        return None
    if not all(type(cov.get(k)) is int and cov[k] >= 0
               for k in ("current", "eligible", "poison_gated")):
        return None
    return cov
