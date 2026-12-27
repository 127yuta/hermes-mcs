"""How long each kind of record is to be kept, shown and never acted on: nothing here or elsewhere deletes by it (#1191)."""
from __future__ import annotations

from datetime import MAXYEAR, date

import homecare_records as records
import homecare_settings
import homecare_visits


def retention_until(completed_on, years):
    """The last day of a period of ``years`` years from the day a record was completed, both as ``YYYY-MM-DD``.

    It is the same date ``years`` later, and that day is still inside the period. A period from February 29 ends on
    February 28 in a year without the 29th."""
    done = date.fromisoformat(completed_on)
    year = min(done.year + years, MAXYEAR)
    try:
        return done.replace(year=year).isoformat()
    except ValueError:
        return done.replace(year=year, day=28).isoformat()


def of_patient(db, registry, patient_id, *, today=None):
    """Each declared record of one patient with its completion day and the last day it is to be kept.

    ``completed_on`` is None for a record whose completion day is not registered, ``years`` for a kind whose period is
    not set; either way ``until`` is None, never a guess. A disabled module's records are still answered."""
    today = today or homecare_visits.site_today()
    items = []
    for module in registry.bundled:
        for kind, declared in module.record_retention.items():
            years = homecare_settings.stored_value(db, module.settings, declared.setting)
            for row in declared.completed_on(db, (patient_id,)):
                if row["patient_id"] != patient_id:
                    continue
                done = row["completed_on"] or None
                if done is not None and not records.calendar_date(done):
                    raise RuntimeError(f"{kind} answered a completion day that is not a date")
                until = retention_until(done, years) if done and years else None
                items.append({"kind": kind, "label": declared.label, "record_id": row["record_id"],
                              "completed_on": done, "years": years, "until": until,
                              "past": until is not None and today > until})
    return items
