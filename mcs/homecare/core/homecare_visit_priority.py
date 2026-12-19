"""近い訪問予定がある患者の MCS の部屋を、在宅台帳から読取り専用で集める（患者コンテキストの更新順と診断が使う）。

The reader never migrates or writes: a missing ledger is ``"missing"`` and a locked, foreign or older one
(a query that fails) is ``"unreadable"``, so a caller keeps its order unchanged instead of failing. Only
project IDs leave this module, never patients' names or visit details.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import sqlite3

import homecare_links
import homecare_store
from homecare_visits import SITE_TIME

# A planned visit today or on the next two site days.
VISIT_DAYS = 2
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


def read_visit_projects(root, now, *, days=VISIT_DAYS, prepare=None):
    """``(projects, "ok")`` from the site's ledger under ``root``, or ``(None, "missing")`` /
    ``(None, "unreadable")``. ``prepare(db)`` runs on the read-only connection first (a caller's deadline)."""
    path = homecare_store.default_path(root)
    if path.is_symlink() or not path.is_file():
        return None, "missing"
    try:
        db = homecare_store.connect_readonly(path)
    except READ_ERRORS:
        return None, "unreadable"
    try:
        if prepare is not None:
            prepare(db)
        return visit_projects(db, now, days=days), "ok"
    except READ_ERRORS:
        return None, "unreadable"
    finally:
        db.close()
