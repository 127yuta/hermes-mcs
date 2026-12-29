"""Share health freshness, collection-stall and automatic recovery policy."""
import os

from stats_math import finite_number as _finite_number

HEALTH_REL = os.path.join("data", "health.json")
WATCH_STATUS_REL = os.path.join("data", "health_watch_status.json")
STATUS_MAX_BYTES = 1024 * 1024

DEFAULT_TICK_S = 600        # deployed cron cadence: */10 * * * *
DEFAULT_MAX_MISSED = 2      # miss two whole ticks before 'stale'
# These limits also appear in the settings reader, without the service host.
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_WINDOW_S = 24 * 3600
RUN_GRACE_S = 480           # run_check's whole-run deadline
# A pinned timeline certifies only on a full rescan; lag alone is normal.
COVERAGE_STALL_S = 24 * 3600
# A queued render this old on the live transport is stalled. A complete
# notification measurement older than this cannot vouch for renders queued
# since, so a carried measurement expires at the same age.
CARD_STALL_S = 1800
# A data/cmd_int command is normally taken within seconds by the commands-only
# run launchd starts on each change. One drain that runs out of time
# (cmd_int_drain_deadline, a deferral) leaves it for the next pass, at worst
# one tick plus a whole run later (DEFAULT_TICK_S + RUN_GRACE_S = 1080 s).
# The oldest queued command older than three ticks has been missed by repeated
# drains, not by one deferral: intake is stalled.
CMD_INT_STALL_S = 3 * DEFAULT_TICK_S
# Full extraction-coverage and patient-context COUNTs run at most this often.
COVERAGE_COUNT_S = 3600
# A recorded patient-context count is carried, marked stale, while refreshes
# keep failing for at most three refresh periods; older is unknown.
PATIENT_CONTEXT_CARRY_S = 3 * COVERAGE_COUNT_S
# An original still awaiting its OCR result is never pruned; past this many
# days since download it is reported by count and oldest age only.
DEFAULT_OCR_RETAINED_WARN_DAYS = 30
# Why an unfinished run stopped, as runs.error of a 'crashed' row. Only a
# reason its evidence proves is written; anything else reads as 'unknown'.
INTERRUPT_REASONS = ("watchdog_exit", "update_preempted", "run_lock_lost", "host_restart", "unknown")
# Notification work only a person can settle (an approved part resolution, a
# held send) that has waited this long was already reported as new for a day
# of health alerts: health keeps showing it by count and oldest age under
# notify.human_wait, but it alone no longer degrades the verdict.
HUMAN_WAIT_S = 24 * 3600


def _tick_settings(cfg: dict) -> tuple[float, float]:
    """(tick_interval_s, max_missed_runs) with defaults applied to
    missing or invalid values."""
    h = cfg.get("health") if isinstance(cfg, dict) else None
    h = h if isinstance(h, dict) else {}
    tick = h.get("tick_interval_s", DEFAULT_TICK_S)
    missed = h.get("max_missed_runs", DEFAULT_MAX_MISSED)
    if not (_finite_number(tick) and tick > 0):
        tick = DEFAULT_TICK_S
    if not (_finite_number(missed) and missed >= 0):
        missed = DEFAULT_MAX_MISSED
    return tick, missed


def ocr_retained_warn_days(cfg: dict) -> int:
    """Return health.attachment_ocr_retained_warn_days, or the default for a missing or invalid value."""
    h = cfg.get("health") if isinstance(cfg, dict) else None
    value = h.get("attachment_ocr_retained_warn_days") if isinstance(h, dict) else None
    return value if type(value) is int and 1 <= value <= 3650 else DEFAULT_OCR_RETAINED_WARN_DAYS


def freshness_deadline(cfg: dict) -> int:
    """tick_interval_s * (max_missed_runs + 1) from config — a reader
    must not assume 'healthy' while the producer could legitimately be
    inside its allowed missed-run window."""
    tick, missed = _tick_settings(cfg)
    deadline = tick * (int(missed) + 1)
    return max(1, int(deadline)) if _finite_number(deadline) \
        else DEFAULT_TICK_S * (DEFAULT_MAX_MISSED + 1)


def human_wait_counts(parts) -> tuple[int, int]:
    """(active, unknown) unfinished parts that only wait for a person, checked against their totals.

    Anything missing or inconsistent reads as (0, 0), so the parts count as new work."""
    wait = parts.get("human_wait") if isinstance(parts, dict) else None
    if not isinstance(wait, dict):
        return 0, 0
    active, unknown = wait.get("active_total"), wait.get("unknown_parts_total")
    totals = parts.get("active_total"), parts.get("unknown_parts_total")
    if (not all(type(n) is int and n >= 0 for n in (active, unknown, *totals))
            or active > totals[0] or unknown > totals[1]):
        return 0, 0
    return active, unknown
