"""直近の処方から薬と用法の使用数を数える期間と患者範囲をそろえる。"""
from datetime import date, timedelta
import time

import homecare_links
import pharmacy_prescriptions as prescriptions

RECENT_DAYS = 90
RECENT_SECONDS = 300
_clock = time.monotonic
_RECENT: dict = {}


def _ledger_file(db):
    return next((row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main"), "")


def counts(db, read_counts, *, today, patients):
    """Cache one scope per ledger and tally, never sharing results across a link change."""
    if today is None:
        import homecare_visits
        today = date.fromisoformat(homecare_visits.site_today())
    scope = None if patients is None else frozenset(patients)
    ledger = _ledger_file(db)
    key = (ledger, read_counts)
    stamp = (today, scope)
    kept = _RECENT.get(key)
    if ledger and kept is not None and stamp == kept[0] and _clock() - kept[1] < RECENT_SECONDS:
        return kept[2]
    first_day = today - timedelta(days=RECENT_DAYS - 1)
    clause, args = homecare_links.patients_clause(scope, "p.patient_id")
    where = f"p.{prescriptions.EFFECTIVE} AND p.issued_on BETWEEN ? AND ?" + clause
    result = read_counts(db, where, (first_day.isoformat(), today.isoformat(), *args))
    # Unrelated temporary and in-memory ledgers have the same empty filename.
    if ledger:
        now = _clock()
        for entry, (_, read_at, _) in list(_RECENT.items()):
            if now - read_at >= RECENT_SECONDS:
                _RECENT.pop(entry, None)
        _RECENT[key] = stamp, now, result
    return result
