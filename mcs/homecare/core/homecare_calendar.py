"""事業所の暦（休業日・祝日・臨時営業）と、期限を営業日で数える共通の関数（#1178）。

職種モジュールは期限を自分で数えず、``load`` で読んだ暦を ``business_days_before``・``next_business_day`` に渡す。
土日は休みとし、登録した休業日・祝日を足し、臨時営業の日は土日でも営業日とする。
登録を確認済みにしていない年は、祝日がないのか未登録なのか分からない。数えた日にその年が入れば ``unconfirmed`` で知らせる。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import datetime
import time
from typing import NamedTuple

import homecare_records as records
from homecare_store import Conflict, audit, transaction

KINDS = ("closed", "holiday", "open")
NAME_LIMIT = 40
_ONE_DAY = datetime.timedelta(days=1)


@dataclass(frozen=True)
class Calendar:
    """The registered days between ``start`` and ``end`` (both included) and the years a person confirmed."""
    start: datetime.date
    end: datetime.date
    days: Mapping[datetime.date, str]
    confirmed_years: frozenset[int]


class Deadline(NamedTuple):
    """A counted day; ``unconfirmed`` is true when a day of an unconfirmed year was counted on the way."""
    day: datetime.date
    unconfirmed: bool


def load(db, start, end) -> Calendar:
    """Read the calendar for ``start`` to ``end``; it must cover every day a later count can reach."""
    if start > end:
        raise ValueError("invalid_period")
    days = {datetime.date.fromisoformat(row["day"]): row["kind"] for row in db.execute(
        "SELECT day,kind FROM office_calendar WHERE removed_at IS NULL AND day BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()))}
    years = frozenset(row["year"] for row in db.execute(
        "SELECT year FROM office_calendar_years WHERE confirmed=1 AND year BETWEEN ? AND ?", (start.year, end.year)))
    return Calendar(start, end, days, years)


def is_closed(day, calendar) -> bool:
    """Whether the office is closed that day. A day outside the loaded range is refused, never taken as open."""
    if not calendar.start <= day <= calendar.end:
        raise ValueError("day outside the loaded calendar")
    kind = calendar.days.get(day)
    return day.weekday() >= 5 if kind is None else kind != "open"


def _count(day, count, step, calendar) -> Deadline:
    if type(count) is not int or count < 1:
        raise ValueError("a positive number of business days is required")
    unconfirmed = False
    while count:
        if day == (calendar.end if step > 0 else calendar.start):  # also stops before date.min and date.max overflow
            raise ValueError("day outside the loaded calendar")
        day += step * _ONE_DAY
        unconfirmed = unconfirmed or day.year not in calendar.confirmed_years
        if not is_closed(day, calendar):
            count -= 1
    return Deadline(day, unconfirmed)


def business_days_before(day, n, calendar) -> Deadline:
    """The ``n``-th business day before ``day`` (``n`` >= 1); ``day`` itself is never counted."""
    return _count(day, n, -1, calendar)


def next_business_day(day, calendar) -> Deadline:
    """The first business day after ``day``; ``day`` itself is never the answer."""
    return _count(day, 1, 1, calendar)


def on_business_day(day, direction, calendar) -> Deadline:
    """``day`` itself when the office is open, else the nearest business day ``before`` or ``after`` it.

    Unlike the two counts above ``day`` is looked at here, so the year of ``day`` has to be confirmed too."""
    if direction not in ("before", "after"):
        raise ValueError("a direction of before or after is required")
    unconfirmed = day.year not in calendar.confirmed_years
    if not is_closed(day, calendar):
        return Deadline(day, unconfirmed)
    moved = _count(day, 1, -1 if direction == "before" else 1, calendar)
    return Deadline(moved.day, moved.unconfirmed or unconfirmed)


# ---- the office's own registration ----

def _public(row):
    return {key: row[key] for key in ("entry_id", "day", "kind", "name", "version")}


def _revision(db, year):
    """Rises with every write to the year's days, so a confirmation of an older list is refused. Versions only grow
    and removed rows stay, so the sum never returns to an earlier value."""
    return db.execute("SELECT COALESCE(SUM(version),0) FROM office_calendar WHERE day BETWEEN ? AND ?",
                      (f"{year:04d}-01-01", f"{year:04d}-12-31")).fetchone()[0]


def _year_state(db, year):
    row = db.execute("SELECT confirmed,version FROM office_calendar_years WHERE year=?", (year,)).fetchone()
    return {"confirmed": bool(row and row["confirmed"]), "version": row["version"] if row else 0}


def year_page(db, year):
    """One year's registered days in date order, whether a person confirmed the year, and the list's revision."""
    rows = db.execute("SELECT * FROM office_calendar WHERE removed_at IS NULL AND day BETWEEN ? AND ? ORDER BY day",
                      (f"{year:04d}-01-01", f"{year:04d}-12-31"))
    return {"year": year, "entries": [_public(row) for row in rows], "revision": _revision(db, year),
            **_year_state(db, year)}


def _entry(db, day):
    """The stored row of a day and the version a screen can have shown: 0 while the day is not registered."""
    row = db.execute("SELECT * FROM office_calendar WHERE day=?", (day,)).fetchone()
    return row, {"version": 0 if row is None or row["removed_at"] is not None else row["version"]}


def save(db, values, *, actor, expected_version):
    """Register a day, or change a registered one, as an administrator; 0 is the version of an unregistered day."""
    with transaction(db):
        records.require_actor(db, actor, admin=True)
        if not isinstance(values, dict):
            raise ValueError("bad_request")
        bad = records.unknown_fields(values, ("day", "kind", "name"))
        day, kind = values.get("day"), values.get("kind")
        if not records.calendar_date(day):
            bad.append("day")
        if kind not in KINDS:
            bad.append("kind")
        name = records.text_field(values, bad, "name", NAME_LIMIT)
        if bad:
            raise records.InvalidFields(bad)
        before, shown = _entry(db, day)
        records.require_same_version(shown, expected_version)
        now = time.time()
        if before is None:
            db.execute("INSERT INTO office_calendar(day,kind,name,created_at,updated_at) VALUES(?,?,?,?,?)",
                       (day, kind, name, now, now))
        else:
            db.execute("UPDATE office_calendar SET kind=?,name=?,removed_at=NULL,version=version+1,updated_at=? "
                       "WHERE entry_id=?", (kind, name, now, before["entry_id"]))
        after = _public(_entry(db, day)[0])
        audit(db, actor, "office_calendar.save", after["entry_id"],
              _public(before) if shown["version"] else None, after)
        return after


def remove(db, day, *, actor, expected_version):
    """Take a registered day off the calendar as an administrator; the row stays so its version never restarts."""
    with transaction(db):
        records.require_actor(db, actor, admin=True)
        if not records.calendar_date(day):
            raise records.InvalidFields(["day"])
        before, shown = _entry(db, day)
        if not shown["version"]:
            raise ValueError("not_found")
        records.require_same_version(shown, expected_version)
        now = time.time()
        db.execute("UPDATE office_calendar SET removed_at=?,version=version+1,updated_at=? WHERE entry_id=?",
                   (now, now, before["entry_id"]))
        after = _public(_entry(db, day)[0])
        audit(db, actor, "office_calendar.remove", after["entry_id"], _public(before), None)
        return after


def confirm_year(db, year, confirmed, *, actor, expected_version, expected_revision):
    """Record, or take back, that a person checked the year's registration, against the list the screen showed."""
    with transaction(db):
        records.require_actor(db, actor, admin=True)
        bad = ([] if type(year) is int and 1 <= year <= 9999 else ["year"]) + (
            [] if type(confirmed) is bool else ["confirmed"])
        if bad:
            raise records.InvalidFields(bad)
        before = _year_state(db, year)
        records.require_same_version(before, expected_version)
        if type(expected_revision) is not int or expected_revision != _revision(db, year):
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("INSERT INTO office_calendar_years(year,confirmed,created_at,updated_at) VALUES(?,?,?,?) "
                   "ON CONFLICT(year) DO UPDATE SET confirmed=excluded.confirmed,version=version+1,"
                   "updated_at=excluded.updated_at", (year, int(confirmed), now, now))
        after = {"year": year, **_year_state(db, year)}
        audit(db, actor, "office_calendar.confirm_year" if confirmed else "office_calendar.unconfirm_year", year,
              {"year": year, **before}, after)
        return after
