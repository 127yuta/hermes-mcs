"""患者コンテキストを先に更新する患者（近い訪問予定・対応待ち）の MCS の部屋を、読取り専用で集める。

The set is the patients with a planned visit within VISIT_DAYS site days in the home-care ledger and
the patients with an open follow-up item (the inbox's ``followup_items`` not closed) in the MCS
ledger. Only a site with a readable home-care ledger has it: a missing ledger is ``"missing"`` and a
locked, foreign or older one, or any failed read, is ``"unreadable"``, so a caller keeps its order
unchanged instead of failing. The home-care ledger is opened read-only, never migrated or written.
Only project IDs leave this module, never patients' names or visit details. The context's order
(patient_context_refresh_selection) and its diagnosis (pipeline_doctor) read the same set here.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import sqlite3
import time

import homecare_links
import homecare_store
from homecare_visits import SITE_TIME

# A planned visit today or on the next two site days.
VISIT_DAYS = 2
# The home-care read stops after this many seconds unless the caller sets its own limit.
READ_S = 1.0
# How long a worker reuses the set before reading it again.
REUSE_S = 300
READ_ERRORS = (sqlite3.Error, RuntimeError, OSError, ValueError, KeyError, TypeError)


def site_dates(now, *, days=VISIT_DAYS):
    """The first and last site date, as ISO text, of the visits that count from the epoch second ``now``."""
    today = datetime.fromtimestamp(now, SITE_TIME).date()
    return today.isoformat(), (today + timedelta(days=days)).isoformat()


def visit_projects(db, now, *, days=VISIT_DAYS):
    """The usable MCS rooms (homecare_links.current_rows) of every patient with a planned visit in
    ``site_dates``; a held or unlinked patient adds none."""
    first, last = site_dates(now, days=days)
    patients = {row[0] for row in db.execute(
        "SELECT DISTINCT patient_id FROM visits WHERE status='planned' AND visit_date BETWEEN ? AND ?",
        (first, last))}
    if not patients:
        return frozenset()
    return frozenset(row["project_id"] for row in homecare_links.current_rows(db) if row["patient_id"] in patients)


def followup_projects(ledger_db):
    """The MCS rooms with an open follow-up item of any kind, as the inbox lists them (closed_at NULL)."""
    return frozenset(row[0] for row in ledger_db.execute(
        "SELECT DISTINCT project_id FROM followup_items WHERE closed_at IS NULL AND project_id>0"))


def _read_limit(db):
    stop = time.monotonic() + READ_S
    db.set_progress_handler(lambda: int(time.monotonic() >= stop), 1000)


def read_visit_projects(root, now, *, days=VISIT_DAYS, prepare=None):
    """``(projects, "ok")`` from the site's home-care ledger under ``root``, or ``(None, "missing")`` /
    ``(None, "unreadable")``. ``prepare(db)`` runs on the read-only connection first (a caller's own
    deadline); without it the read stops after READ_S seconds."""
    path = homecare_store.default_path(root)
    if path.is_symlink() or not path.is_file():
        return None, "missing"
    try:
        db = homecare_store.connect_readonly(path)
    except READ_ERRORS:
        return None, "unreadable"
    try:
        (prepare or _read_limit)(db)
        return visit_projects(db, now, days=days), "ok"
    except READ_ERRORS:
        return None, "unreadable"
    finally:
        db.close()


def priority_projects(root, now, ledger_db, *, prepare=None):
    """``(projects, state)``: the near visits' rooms and the open follow-up items' rooms, or None with
    the state of a home-care ledger that is missing or unreadable (a failed follow-up read too)."""
    projects, state = read_visit_projects(root, now, prepare=prepare)
    if projects is None:
        return None, state
    try:
        return projects | followup_projects(ledger_db), "ok"
    except READ_ERRORS:
        return None, "unreadable"
