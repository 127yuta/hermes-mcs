"""The period of a physician's order: how long it may be and how near its end is (#1182).

Nothing here reads or writes the ledger, so the side that receives an order (``homecare_received_documents``) and a
module that issues one check a period by the same rule. Dates are ISO calendar dates, and a period holds both its ends.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

REQUIRED = ("issued_on", "valid_from", "valid_until")


def last_day(valid_from, *, max_days=None, max_months=None):
    """The last day a period from ``valid_from`` may have, or None without a limit.

    ``max_days`` counts the first day: 14 days from the 1st end on the 14th. ``max_months`` counts calendar months and
    ends the day before the same day of the month: 6 months from April 1 end on September 30. Where the last month has
    no such day, the period ends on that month's last day."""
    first = date.fromisoformat(valid_from)
    try:
        if max_days is not None:
            return (first + timedelta(days=max_days - 1)).isoformat()
        if max_months is None:
            return None
        months = first.year * 12 + first.month - 1 + max_months
        year, month = months // 12, months % 12 + 1
        length = calendar.monthrange(year, month)[1]
        if first.day > length:
            return date(year, month, length).isoformat()
        return (date(year, month, first.day) - timedelta(days=1)).isoformat()
    except (OverflowError, ValueError):  # past the last year a date can name
        return date.max.isoformat()


def period_problems(valid_from, valid_until, *, max_days=None, max_months=None):
    """The fields to correct in a period: an end before its start, or one after the last day the limit allows."""
    if not valid_from or not valid_until:
        return []
    limit = last_day(valid_from, max_days=max_days, max_months=max_months)
    return ["valid_until"] if valid_until < valid_from or limit is not None and valid_until > limit else []


def standing(valid_until, warn_days, today):
    """``expired`` from the day after the last valid day, ``soon`` within the warning, otherwise empty."""
    if not valid_until:
        return ""
    if today > valid_until:
        return "expired"
    near = warn_days is not None and date.fromisoformat(valid_until) - date.fromisoformat(today) <= timedelta(days=warn_days)
    return "soon" if near else ""
