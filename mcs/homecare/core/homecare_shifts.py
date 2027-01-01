"""職員の勤務の表（#656）: 職員×日の割当を直した日だけ行として持ち、月の表と予定チェックに使う。

日ごとの読取りの優先順は「日ごとの割当 ＞ 休みの予定（core.leave）＞ 曜日の既定（#441）」の1つだけ。
勤怠・給与・労務の計算はしない。当番（#695、時間外の連絡を受ける人）とは別の台帳。"""
import datetime
import re
import time

import homecare_availability as availability
import homecare_records as records
import homecare_store
import homecare_visits
from homecare_store import Conflict, audit, in_values

DEFAULT_KINDS = (
    {"code": "day", "label": "日勤", "start_time": "", "end_time": "", "on_visit": 1, "sort": 1},
    {"code": "am", "label": "午前", "start_time": "", "end_time": "", "on_visit": 1, "sort": 2},
    {"code": "pm", "label": "午後", "start_time": "", "end_time": "", "on_visit": 1, "sort": 3},
    {"code": "off", "label": "休み", "start_time": "", "end_time": "", "on_visit": 0, "sort": 4},
)
_KIND = re.compile(r"[a-z][a-z0-9_]*")
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")


def _date(value):
    if type(value) is not str:
        raise ValueError("bad date")
    return datetime.date.fromisoformat(value)


def kinds(db, *, active_only=True):
    """The office's shift kinds in display order. Ended kinds stay readable for past rows."""
    sql = "SELECT * FROM shift_kinds"
    if active_only:
        sql += " WHERE ended_at IS NULL"
    return [dict(row) for row in db.execute(sql + " ORDER BY sort,code")]


def _clean_kind(values, *, row=None):
    bad = []
    label = values.get("label", row["label"] if row else None)
    start = values.get("start_time", row["start_time"] if row else "")
    end = values.get("end_time", row["end_time"] if row else "")
    on_visit = values.get("on_visit", row["on_visit"] if row else 1)
    sort = values.get("sort", row["sort"] if row else None)
    if type(label) is not str or not 1 <= len(label.strip()) <= 40:
        bad.append("label")
    for key, value in (("start_time", start), ("end_time", end)):
        if type(value) is not str or (value != "" and not _CLOCK.match(value)):
            bad.append(key)
    if (start == "") != (end == ""):
        bad.append("end_time")
    elif start and end and start == end:
        bad.append("end_time")
    if type(on_visit) is not int or on_visit not in (0, 1):
        bad.append("on_visit")
    if type(sort) is not int or not 1 <= sort <= 99:
        bad.append("sort")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return label.strip(), start, end, on_visit, sort


def create_kind(db, values, *, actor):
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        code = values.get("code")
        if type(code) is not str or not _KIND.fullmatch(code or "") or len(code) > 30:
            raise records.InvalidFields(["code"])
        label, start, end, on_visit, sort = _clean_kind(values)
        if db.execute("SELECT 1 FROM shift_kinds WHERE code=?", (code,)).fetchone():
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("INSERT INTO shift_kinds(code,label,start_time,end_time,on_visit,sort,created_by,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?)", (code, label, start, end, on_visit, sort, actor, now, now))
        row = db.execute("SELECT * FROM shift_kinds WHERE code=?", (code,)).fetchone()
        audit(db, actor, "shift_kind.create", code, None, dict(row))
        return dict(row)


def seed_default_kinds(db, *, actor):
    """Materialize the four standard kinds once, explicitly. Existing codes are kept as they are."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        made = []
        for values in DEFAULT_KINDS:
            if db.execute("SELECT 1 FROM shift_kinds WHERE code=?", (values["code"],)).fetchone():
                continue
            made.append(create_kind(db, values, actor=actor))
        return made


def update_kind(db, code, values, *, expected_version, actor):
    """Rename or change the band of a kind. Past assignments keep the code and never change."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        row = db.execute("SELECT * FROM shift_kinds WHERE code=? AND ended_at IS NULL", (code,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if expected_version != row["version"]:
            raise Conflict("version_conflict")
        label, start, end, on_visit, sort = _clean_kind(values, row=row)
        db.execute("UPDATE shift_kinds SET label=?,start_time=?,end_time=?,on_visit=?,sort=?,version=version+1,updated_at=? "
                   "WHERE code=?", (label, start, end, on_visit, sort, time.time(), code))
        after = db.execute("SELECT * FROM shift_kinds WHERE code=?", (code,)).fetchone()
        audit(db, actor, "shift_kind.update", code, dict(row), dict(after))
        return dict(after)


def end_kind(db, code, *, expected_version, actor):
    """End a kind no longer used. Rows of the kind stay readable; new assignments are refused."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        row = db.execute("SELECT * FROM shift_kinds WHERE code=? AND ended_at IS NULL", (code,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if expected_version != row["version"]:
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("UPDATE shift_kinds SET ended_at=?,ended_by=?,version=version+1,updated_at=? WHERE code=?",
                   (now, actor, now, code))
        after = db.execute("SELECT * FROM shift_kinds WHERE code=?", (code,)).fetchone()
        audit(db, actor, "shift_kind.end", code, dict(row), dict(after))
        return dict(after)


def set_tx(db, staff_id, day, values, *, expected_version, actor):
    """Write one member's correction for one day. Only corrected days are rows; clearing returns to the default."""
    if not db.in_transaction:
        raise RuntimeError("shift write outside transaction")
    records.require_actor(db, actor, admin=True)
    try:
        day = _date(day).isoformat()
    except (ValueError, TypeError):
        raise records.InvalidFields(["shift_date"])
    if not db.execute("SELECT 1 FROM staff WHERE staff_id=?", (staff_id,)).fetchone():
        raise ValueError("not_found")
    kind = values.get("kind")
    note = values.get("note", "")
    bad = []
    if type(kind) is not str or not db.execute(
            "SELECT 1 FROM shift_kinds WHERE code=? AND ended_at IS NULL", (kind or "",)).fetchone():
        bad.append("kind")
    if type(note) is not str or len(note) > 200:
        bad.append("note")
    if bad:
        raise records.InvalidFields(bad)
    row = db.execute("SELECT * FROM staff_shifts WHERE staff_id=? AND shift_date=?", (staff_id, day)).fetchone()
    stored = row["version"] if row else 0
    if expected_version != stored:
        raise Conflict("version_conflict")
    now = time.time()
    if row:
        db.execute("UPDATE staff_shifts SET kind=?,note=?,version=version+1,updated_at=? WHERE staff_id=? AND shift_date=?",
                   (kind, note, now, staff_id, day))
    else:
        db.execute("INSERT INTO staff_shifts(staff_id,shift_date,kind,note,created_by,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?)", (staff_id, day, kind, note, actor, now, now))
    after = db.execute("SELECT * FROM staff_shifts WHERE staff_id=? AND shift_date=?", (staff_id, day)).fetchone()
    audit(db, actor, "shift.update", f"{staff_id}:{day}", dict(row) if row else None, dict(after))
    return dict(after)


def clear_tx(db, staff_id, day, *, expected_version, actor):
    """Remove a correction; the day is read from the leave plans and the weekday default again."""
    if not db.in_transaction:
        raise RuntimeError("shift write outside transaction")
    records.require_actor(db, actor, admin=True)
    try:
        day = _date(day).isoformat()
    except (ValueError, TypeError):
        raise records.InvalidFields(["shift_date"])
    row = db.execute("SELECT * FROM staff_shifts WHERE staff_id=? AND shift_date=?", (staff_id, day)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if expected_version != row["version"]:
        raise Conflict("version_conflict")
    db.execute("DELETE FROM staff_shifts WHERE staff_id=? AND shift_date=?", (staff_id, day))
    audit(db, actor, "shift.clear", f"{staff_id}:{day}", dict(row), None)


def _leaves(db, staff_ids, start, end):
    """All-day core.leave events overlapping [start, end], keyed by (staff_id, day) for every covered day."""
    if not staff_ids:
        return {}
    marks, params = in_values(staff_ids)
    out = {}
    for row in db.execute(
            f"SELECT staff_id,event_date,kind FROM staff_events WHERE kind='core.leave' AND staff_id IN ({marks}) "
            "AND event_date<=? AND event_date>=?", (*params, end, start)):
        out[(row["staff_id"], row["event_date"])] = row["kind"]
    return out


def _resolve_pure(staff_id, day, *, kinds, shifts, leaves, availabilities):
    row = shifts.get((staff_id, day))
    if row is not None:
        kind = kinds.get(row["kind"])
        return {"kind": row["kind"], "source": "explicit", "working": bool(kind and kind["on_visit"]),
                "version": row["version"]}
    if (staff_id, day) in leaves:
        return {"kind": None, "source": "leave", "working": False, "version": 0}
    avail = availabilities.get(staff_id) or {"weekdays": availability.DEFAULTS["weekdays"]}
    days = {int(d) for d in str(avail["weekdays"]).split(",") if d != ""}
    working = datetime.date.fromisoformat(day).weekday() in days
    return {"kind": None, "source": "default", "working": working, "version": 0}


def _batch(db, staff_ids, start, end):
    """One read sweep for resolution: kinds, corrections, leave plans and availability, no per-day queries."""
    kinds = {row["code"]: dict(row) for row in db.execute("SELECT * FROM shift_kinds")}
    corrections = {}
    if staff_ids:
        marks, params = in_values(staff_ids)
        for row in db.execute(
                f"SELECT * FROM staff_shifts WHERE staff_id IN ({marks}) AND shift_date BETWEEN ? AND ?",
                (*params, start, end)):
            corrections[(row["staff_id"], row["shift_date"])] = dict(row)
    return kinds, corrections, _leaves(db, staff_ids, start, end), availability.all_staff(db)


def resolve(db, staff_id, day, *, shifts=None, leaves=None, availabilities=None, kinds=None):
    """One member's effective kind on one day: the day's correction, then a leave plan, then the weekday default.

    Returns a dict with ``kind`` (the correction's code or None), ``source`` (explicit/leave/default),
    and ``working`` (visits can be assigned). ``working`` is False for a correction whose kind is not
    on_visit, for a leave day, and for a weekday outside the member's availability."""
    day = _date(day).isoformat()
    if shifts is None or leaves is None or availabilities is None or kinds is None:
        all_kinds, corrections, all_leaves, all_avail = _batch(db, [staff_id], day, day)
        kinds = all_kinds if kinds is None else kinds
        shifts = corrections if shifts is None else shifts
        leaves = all_leaves if leaves is None else leaves
        availabilities = all_avail if availabilities is None else availabilities
    return _resolve_pure(staff_id, day, kinds=kinds, shifts=shifts, leaves=leaves, availabilities=availabilities)

def month(db, year, month_no):
    """The month's grid: kinds, corrections, per-member derived state, visit tallies and qualification cover.

    Rows of the grid hold only corrections; ``cells`` carries the resolved state of every member's every day,
    so a later change of the availability weekdays never leaves an old default stuck in the table."""
    start = datetime.date(year, month_no, 1)
    end = records.month_bounds(f"{year:04d}-{month_no:02d}")[1]
    members = [dict(row) for row in db.execute("SELECT staff_id,name FROM staff WHERE active=1 ORDER BY staff_id")]
    ids = [row["staff_id"] for row in members]
    kind_rows, corrections_by_key, leaves, availabilities = _batch(db, ids, start.isoformat(), end)
    shifts = corrections_by_key
    corrections = sorted(corrections_by_key.values(), key=lambda row: (row["shift_date"], row["staff_id"]))
    days = []
    day = start
    while day.isoformat() <= end:
        days.append(day.isoformat())
        day += datetime.timedelta(days=1)
    visits = {}
    if ids:
        marks, params = in_values(ids)
        for row in db.execute(
                f"SELECT staff_id,visit_date,COUNT(*) - COUNT(round_id) + COUNT(DISTINCT round_id) AS n FROM {homecare_visits.STAFF_VISITS} "
                f"WHERE staff_id IN ({marks}) AND visit_date BETWEEN ? AND ? AND status='planned' "
                "GROUP BY staff_id,visit_date", (*params, start.isoformat(), end)):
            visits[(row["staff_id"], row["visit_date"])] = row["n"]
    qualifications = {}
    for row in db.execute("SELECT staff_id,code FROM staff_qualifications"):
        qualifications.setdefault(row["code"], set()).add(row["staff_id"])
    cells = {}
    cover = {}
    for member in ids:
        for one in days:
            state = _resolve_pure(member, one, kinds=kind_rows, shifts=shifts, leaves=leaves, availabilities=availabilities)
            cells[f"{member}:{one}"] = {**state, "visits": visits.get((member, one), 0)}
            if state["working"]:
                for code, holders in qualifications.items():
                    if member in holders:
                        key = f"{one}:{code}"
                        cover[key] = cover.get(key, 0) + 1
    return {"kinds": [dict(row) for row in sorted(kind_rows.values(), key=lambda row: (row["sort"], row["code"]))],
            "members": members, "days": days, "cells": cells, "cover": cover,
            "corrections": corrections}


def off_days(db, staff_ids, start, end, *, batch=None):
    """The (staff_id, day) pairs inside [start, end] whose resolved state is not working, in one read sweep.

    The plan check uses it so a visit on an off day is found without one query per visit."""
    if not staff_ids:
        return {}
    kinds, corrections, leaves, availabilities = batch or _batch(db, staff_ids, start, end)
    out = {}
    first, last = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end)
    for staff_id in staff_ids:
        day = first
        while day <= last:
            key = (staff_id, day.isoformat())
            state = _resolve_pure(staff_id, day.isoformat(), kinds=kinds, shifts=corrections,
                                  leaves=leaves, availabilities=availabilities)
            if not state["working"]:
                out[key] = state
            day += datetime.timedelta(days=1)
    return out

def findings(db, registry, start_date, end_date, *, rows=None):
    """予定チェック（#646）への勤務の表の項目: 休みの割当の日の訪問と、要る資格の出勤者が0人の日の訪問。

    休みの予定（core.leave）との重なりは既存の staff_event_overlap が出すので、ここでは日ごとの割当と
    資格の出勤だけを扱う。Returns rows of ``{"rule", "target_key", "visits", "detail"}``."""
    out = []
    needs = {kind: codes for kind, codes in registry.done_requires.items() if codes}
    # Without corrections in the period the off-day finding cannot fire, and without declared
    # requirements there is no cover to check: one probe keeps an office that never uses the
    # shift table inside the plan check's query budget.
    if not needs and not db.execute(
            "SELECT 1 FROM staff_shifts WHERE shift_date BETWEEN ? AND ? LIMIT 1", (start_date, end_date)).fetchone():
        return out
    if rows is None:
        rows = db.execute(
            "SELECT visit_id,staff_id,visit_date,kind FROM visits WHERE visit_date BETWEEN ? AND ? "
            "AND status='planned' AND staff_id IS NOT NULL ORDER BY visit_date,visit_id",
            (start_date, end_date)).fetchall()
    rows = [row for row in rows if row["staff_id"] is not None]
    if not rows:
        return out
    staff_ids = sorted({row["staff_id"] for row in rows})
    all_staff = [row["staff_id"] for row in db.execute("SELECT staff_id FROM staff WHERE active=1")]
    batch = _batch(db, sorted(set(staff_ids) | set(all_staff)), start_date, end_date)
    offs = off_days(db, staff_ids, start_date, end_date, batch=batch)
    coverage = {}
    if needs:
        holders = {}
        for row in db.execute("SELECT staff_id,code FROM staff_qualifications"):
            holders.setdefault(row["staff_id"], set()).add(row["code"])
        all_offs = off_days(db, all_staff, start_date, end_date, batch=batch)
        first, last = datetime.date.fromisoformat(start_date), datetime.date.fromisoformat(end_date)
        day = first
        while day <= last:
            one = day.isoformat()
            cover = set()
            for staff_id in all_staff:
                if (staff_id, one) not in all_offs:
                    cover.update(holders.get(staff_id, ()))
            coverage[one] = cover
            day += datetime.timedelta(days=1)
    for row in rows:
        key = (row["staff_id"], row["visit_date"])
        state = offs.get(key)
        if state is not None and state["source"] == "explicit":
            out.append({"rule": "shift_off_visit", "target_key": f"shift_off:{row['visit_id']}",
                        "visits": [row["visit_id"]],
                        "detail": {"staff_id": row["staff_id"], "date": row["visit_date"], "kind": state["kind"]}})
        required = needs.get(row["kind"])
        if required and needs:
            missing = [code for code in required if code not in coverage.get(row["visit_date"], set())]
            if missing:
                out.append({"rule": "shift_no_cover", "target_key": f"shift_cover:{row['visit_id']}",
                            "visits": [row["visit_id"]],
                            "detail": {"date": row["visit_date"], "kind": row["kind"], "codes": sorted(missing)}})
    for item in out:
        item.setdefault("dependencies", None)
        item.setdefault("legacy_key", None)
    return out
