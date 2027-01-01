"""夜間・休日の当番（#695）: 勤務の表とは別に、時間外の連絡を受ける人を日時の範囲で持つ。

当番は日をまたぐので日付ではなく日時の範囲で持ち、同じ種類・同じ順番の行は時間を重ねない。
当番のない時刻は「当番なし」で、誰かに丸めない。連絡先は事業所の当番用番号だけで、
職員個人の番号は台帳に持たない。当番だけで患者閲覧・訪問完了・自動送信の権限は増えない。
"""
from __future__ import annotations

import datetime
import re
import time

import homecare_records as records
import homecare_settings
import homecare_store
from homecare_store import Conflict

STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T[0-2]\d:[0-5]\d")
CLOCK = re.compile(r"[0-2]\d:[0-5]\d")
DEFAULT_KINDS = (("night", "夜間", "17:00", "08:30", 1), ("holiday", "休日", "08:30", "17:00", 2))
PHONE_SETTING = "core.duty.phone"
CONSECUTIVE_SETTING = "core.duty.consecutive_limit"


def _stamp(value):
    if type(value) is not str or not STAMP.fullmatch(value):
        raise ValueError("invalid_fields")
    try:
        datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValueError("invalid_fields") from None
    return value


def _clock(value):
    if type(value) is not str or not CLOCK.fullmatch(value):
        raise ValueError("invalid_fields")
    hours, minutes = (int(part) for part in value.split(":"))
    if hours > 23:
        raise ValueError("invalid_fields")
    return value


def phone(db, registry):
    """The office's duty phone number; never a staff member's own number."""
    value = homecare_settings.value(db, registry, PHONE_SETTING)
    return value if type(value) is str else ""


def consecutive_limit(db, registry):
    value = homecare_settings.value(db, registry, CONSECUTIVE_SETTING)
    return value if type(value) is int else 0


def kinds(db, *, active_only=True):
    """The office's duty kinds in display order. Ended kinds stay readable for past rows."""
    sql = "SELECT * FROM duty_kinds"
    if active_only:
        sql += " WHERE ended_at IS NULL"
    return [dict(row) for row in db.execute(sql + " ORDER BY sort,code")]


def create_kind(db, values, *, actor):
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        code, label = values.get("code"), values.get("label")
        start, end = values.get("start_time"), values.get("end_time")
        sort = values.get("sort", 1)
        bad = []
        if type(code) is not str or not re.fullmatch(r"[a-z][a-z0-9_]*", code or "") or len(code) > 30:
            bad.append("code")
        if type(label) is not str or not 1 <= len(label) <= 40:
            bad.append("label")
        for key, value in (("start_time", start), ("end_time", end)):
            try:
                _clock(value)
            except ValueError:
                bad.append(key)
        if not bad and start == end:
            bad.append("end_time")
        if type(sort) is not int or not 1 <= sort <= 99:
            bad.append("sort")
        if bad:
            raise records.InvalidFields(bad)
        if db.execute("SELECT 1 FROM duty_kinds WHERE code=?", (code,)).fetchone():
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("INSERT INTO duty_kinds(code,label,start_time,end_time,sort,created_by,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?,?)", (code, label.strip(), start, end, sort, actor, now, now))
        row = db.execute("SELECT * FROM duty_kinds WHERE code=?", (code,)).fetchone()
        homecare_store.audit(db, actor, "duty_kind.create", code, None, dict(row))
        return dict(row)


def update_kind(db, code, values, *, expected_version, actor):
    """Rename or change the default band of a kind. Past assignments keep the code and never change."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        row = db.execute("SELECT * FROM duty_kinds WHERE code=? AND ended_at IS NULL", (code,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if expected_version != row["version"]:
            raise Conflict("version_conflict")
        label = values.get("label", row["label"])
        start = values.get("start_time", row["start_time"])
        end = values.get("end_time", row["end_time"])
        sort = values.get("sort", row["sort"])
        bad = []
        if type(label) is not str or not 1 <= len(label) <= 40:
            bad.append("label")
        for key, value in (("start_time", start), ("end_time", end)):
            try:
                _clock(value)
            except ValueError:
                bad.append(key)
        if not bad and start == end:
            bad.append("end_time")
        if type(sort) is not int or not 1 <= sort <= 99:
            bad.append("sort")
        if bad:
            raise records.InvalidFields(bad)
        db.execute("UPDATE duty_kinds SET label=?,start_time=?,end_time=?,sort=?,version=version+1,updated_at=? WHERE code=?",
                   (label.strip(), start, end, sort, time.time(), code))
        after = db.execute("SELECT * FROM duty_kinds WHERE code=?", (code,)).fetchone()
        homecare_store.audit(db, actor, "duty_kind.update", code, dict(row), dict(after))
        return dict(after)


def end_kind(db, code, *, expected_version, actor):
    """End a kind no longer used. Rows of the kind stay readable; new assignments are refused."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        row = db.execute("SELECT * FROM duty_kinds WHERE code=? AND ended_at IS NULL", (code,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if expected_version != row["version"]:
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("UPDATE duty_kinds SET ended_at=?,ended_by=?,updated_at=? WHERE code=?", (now, actor, now, code))
        after = db.execute("SELECT * FROM duty_kinds WHERE code=?", (code,)).fetchone()
        homecare_store.audit(db, actor, "duty_kind.end", code, dict(row), dict(after))
        return dict(after)


def _active_kind(db, kind):
    return db.execute("SELECT * FROM duty_kinds WHERE code=? AND ended_at IS NULL", (kind,)).fetchone()


def _overlapping(db, kind, seq, start, end, *, exclude=None):
    """Active rows of the same kind and order whose span overlaps ``start``-``end``."""
    sql = ("SELECT duty_id FROM duty_assignments WHERE kind=? AND seq=? AND ended_at IS NULL "
           "AND start_at < ? AND end_at > ?")
    params = [kind, seq, end, start]
    if exclude is not None:
        sql += " AND duty_id IS NOT ?"
        params.append(exclude)
    return db.execute(sql, params).fetchall()


def _clean_assignment(db, values, *, row=None):
    bad = []
    kind = values.get("kind", row["kind"] if row else None)
    staff_id = values.get("staff_id", row["staff_id"] if row else None)
    seq = values.get("seq", row["seq"] if row else 1)
    start = values.get("start_at", row["start_at"] if row else None)
    end = values.get("end_at", row["end_at"] if row else None)
    note = values.get("note", row["note"] if row else "")
    if type(kind) is not str or _active_kind(db, kind) is None:
        bad.append("kind")
    if type(staff_id) is not int or not db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (staff_id,)).fetchone():
        bad.append("staff_id")
    if type(seq) is not int or not 1 <= seq <= 9:
        bad.append("seq")
    for key, value in (("start_at", start), ("end_at", end)):
        try:
            _stamp(value)
        except (ValueError, TypeError):
            bad.append(key)
    if not bad and end <= start:
        bad.append("end_at")
    if type(note) is not str or len(note) > 200:
        bad.append("note")
    if bad:
        raise records.InvalidFields(bad)
    return {"kind": kind, "staff_id": staff_id, "seq": seq, "start_at": start, "end_at": end, "note": note}


def create(db, values, *, actor):
    """Register one duty span as an administrator; same kind and order never overlap in time."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        clean = _clean_assignment(db, values)
        if _overlapping(db, clean["kind"], clean["seq"], clean["start_at"], clean["end_at"]):
            raise Conflict("duty_overlap")
        now = time.time()
        cur = db.execute(
            "INSERT INTO duty_assignments(kind,staff_id,seq,start_at,end_at,note,created_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (clean["kind"], clean["staff_id"], clean["seq"], clean["start_at"], clean["end_at"],
             clean["note"], actor, now, now))
        row = db.execute("SELECT * FROM duty_assignments WHERE duty_id=?", (cur.lastrowid,)).fetchone()
        homecare_store.audit(db, actor, "duty.create", row["duty_id"], None, dict(row))
        return dict(row)


def create_repeat(db, values, *, actor):
    """Weekly repetition: one row per matching day in ``start_date``..``end_date`` on ``weekdays`` (#441の表現).

    The band comes from the kind's default times; a band whose start is after its end spans midnight.
    All rows are written in one transaction, or none when any would overlap.
    """
    weekdays = values.get("weekdays")
    start_date, end_date = values.get("start_date"), values.get("end_date")
    if type(weekdays) is not str or not records.weekday_list(weekdays) or \
            not records.calendar_date(start_date or "") or not records.calendar_date(end_date or "") \
            or end_date < start_date:
        raise records.InvalidFields(["weekdays"])
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        kind_row = _active_kind(db, values.get("kind"))
        if kind_row is None:
            raise records.InvalidFields(["kind"])
        wanted = {int(day) for day in weekdays.split(",")}
        rows = []
        day = datetime.date.fromisoformat(start_date)
        last = datetime.date.fromisoformat(end_date)
        while day <= last:
            if day.weekday() in wanted:
                start_at = f"{day.isoformat()}T{kind_row['start_time']}"
                end_day = day
                if kind_row["end_time"] <= kind_row["start_time"]:
                    end_day = day + datetime.timedelta(days=1)
                rows.append({**values, "start_at": start_at, "end_at": f"{end_day.isoformat()}T{kind_row['end_time']}"})
            day += datetime.timedelta(days=1)
        if not rows:
            raise records.InvalidFields(["start_date"])
        made = []
        for one in rows:
            clean = _clean_assignment(db, one)
            if _overlapping(db, clean["kind"], clean["seq"], clean["start_at"], clean["end_at"]):
                raise Conflict("duty_overlap")
            now = time.time()
            cur = db.execute(
                "INSERT INTO duty_assignments(kind,staff_id,seq,start_at,end_at,note,created_by,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (clean["kind"], clean["staff_id"], clean["seq"], clean["start_at"], clean["end_at"],
                 clean["note"], actor, now, now))
            row = db.execute("SELECT * FROM duty_assignments WHERE duty_id=?", (cur.lastrowid,)).fetchone()
            homecare_store.audit(db, actor, "duty.create", row["duty_id"], None, dict(row))
            made.append(dict(row))
        return made


def update(db, duty_id, values, *, expected_version, actor):
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        row = db.execute("SELECT * FROM duty_assignments WHERE duty_id=? AND ended_at IS NULL", (duty_id,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if expected_version != row["version"]:
            raise Conflict("version_conflict")
        clean = _clean_assignment(db, values, row=row)
        if _overlapping(db, clean["kind"], clean["seq"], clean["start_at"], clean["end_at"], exclude=duty_id):
            raise Conflict("duty_overlap")
        db.execute("UPDATE duty_assignments SET kind=?,staff_id=?,seq=?,start_at=?,end_at=?,note=?,version=version+1,updated_at=? "
                   "WHERE duty_id=?",
                   (clean["kind"], clean["staff_id"], clean["seq"], clean["start_at"], clean["end_at"],
                    clean["note"], time.time(), duty_id))
        after = db.execute("SELECT * FROM duty_assignments WHERE duty_id=?", (duty_id,)).fetchone()
        homecare_store.audit(db, actor, "duty.update", duty_id, dict(row), dict(after))
        return dict(after)


def end(db, duty_id, *, expected_version, actor):
    """End one active duty row as an administrator; ended rows never resolve again."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        row = db.execute("SELECT * FROM duty_assignments WHERE duty_id=? AND ended_at IS NULL", (duty_id,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if expected_version != row["version"]:
            raise Conflict("version_conflict")
        now = time.time()
        db.execute("UPDATE duty_assignments SET ended_at=?,ended_by=?,updated_at=? WHERE duty_id=?", (now, actor, now, duty_id))
        after = db.execute("SELECT * FROM duty_assignments WHERE duty_id=?", (duty_id,)).fetchone()
        homecare_store.audit(db, actor, "duty.end", duty_id, dict(row), dict(after))
        for swap in db.execute("SELECT * FROM duty_swaps WHERE duty_id=? AND state='pending'", (duty_id,)):
            db.execute("UPDATE duty_swaps SET state='refused',decided_by=?,decided_at=?,updated_at=?,version=version+1 WHERE swap_id=?",
                       (actor, now, now, swap["swap_id"]))
            homecare_store.audit(db, actor, "duty_swap.refused", swap["swap_id"], dict(swap),
                                 dict(db.execute("SELECT * FROM duty_swaps WHERE swap_id=?",
                                                 (swap["swap_id"],)).fetchone()))
        return dict(after)


def _named(db, rows):
    names = {row["staff_id"]: row["name"] for row in db.execute("SELECT staff_id,name FROM staff")}
    kind_labels = {row["code"]: row["label"] for row in db.execute("SELECT code,label FROM duty_kinds")}
    out = []
    for row in rows:
        item = dict(row)
        item["staff_name"] = names.get(row["staff_id"], "")
        if "kind" in item:
            item["kind_label"] = kind_labels.get(item["kind"], item["kind"])
        out.append(item)
    return out


def on_duty(db, at):
    """The duty rows covering ``at`` (a local ``YYYY-MM-DDTHH:MM``), kind order then seq; empty when none.

    Rows are never rounded to anyone: a time without a registered duty answers an empty list,
    which the screens show as 「当番が決まっていません」.
    """
    rows = db.execute(
        "SELECT * FROM duty_assignments WHERE ended_at IS NULL AND start_at<=? AND end_at>? ORDER BY kind,seq",
        (at, at)).fetchall()
    order = {row["code"]: row["sort"] for row in db.execute("SELECT code,sort FROM duty_kinds")}
    rows = sorted(rows, key=lambda row: (order.get(row["kind"], 99), row["kind"], row["seq"]))
    return _named(db, rows)


def next_duty(db, at, *, limit=5):
    """The next duty rows starting after ``at``, for the 'next duty' line of the screens."""
    rows = db.execute(
        "SELECT * FROM duty_assignments WHERE ended_at IS NULL AND start_at>? ORDER BY start_at,seq LIMIT ?",
        (at, limit * 4)).fetchall()
    by_start = {}
    for row in rows:
        by_start.setdefault(row["start_at"], []).append(row)
    out = []
    for start in sorted(by_start)[:limit]:
        out.extend(sorted(by_start[start], key=lambda row: row["seq"]))
    return _named(db, out[:limit])


def month(db, year, month_no):
    """All active rows overlapping the month, for the staff x day entry grid."""
    first = datetime.date(year, month_no, 1)
    last = (first.replace(day=28) + datetime.timedelta(days=8)).replace(day=1)
    rows = db.execute(
        "SELECT * FROM duty_assignments WHERE ended_at IS NULL AND start_at<? AND end_at>? ORDER BY start_at,seq",
        (f"{last.isoformat()}T00:00", f"{first.isoformat()}T00:00")).fetchall()
    return _named(db, rows)


def pending_swaps(db):
    rows = db.execute(
        "SELECT w.*,a.kind,a.start_at,a.end_at FROM duty_swaps w "
        "JOIN duty_assignments a ON a.duty_id=w.duty_id WHERE w.state='pending' ORDER BY w.swap_id").fetchall()
    return _named(db, [dict(row, staff_id=row["proposer_id"]) for row in rows])


def request_swap(db, duty_id, replacement_id, *, note="", actor):
    """The duty's own staff (or an admin) asks for a replacement; nothing changes until an admin approves."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor)
        row = db.execute("SELECT * FROM duty_assignments WHERE duty_id=? AND ended_at IS NULL", (duty_id,)).fetchone()
        if row is None:
            raise ValueError("not_found")
        if row["staff_id"] != actor:
            records.require_actor(db, actor, admin=True)
        bad = []
        if type(replacement_id) is not int or replacement_id == row["staff_id"] or not db.execute(
                "SELECT 1 FROM staff WHERE staff_id=? AND active=1", (replacement_id,)).fetchone():
            bad.append("replacement_id")
        if type(note) is not str or len(note) > 200:
            bad.append("note")
        if bad:
            raise records.InvalidFields(bad)
        if db.execute("SELECT 1 FROM duty_swaps WHERE duty_id=? AND state='pending'", (duty_id,)).fetchone():
            raise Conflict("version_conflict")
        now = time.time()
        cur = db.execute("INSERT INTO duty_swaps(duty_id,proposer_id,replacement_id,note,created_at,updated_at) "
                         "VALUES(?,?,?,?,?,?)", (duty_id, actor, replacement_id, note, now, now))
        swap = db.execute("SELECT * FROM duty_swaps WHERE swap_id=?", (cur.lastrowid,)).fetchone()
        homecare_store.audit(db, actor, "duty_swap.request", swap["swap_id"], None, dict(swap))
        return dict(swap)


def decide_swap(db, swap_id, approve, *, actor):
    """Approve or refuse a swap as an administrator. Approval moves the duty to the replacement once."""
    with homecare_store.transaction(db):
        records.require_actor(db, actor, admin=True)
        swap = db.execute("SELECT * FROM duty_swaps WHERE swap_id=? AND state='pending'", (swap_id,)).fetchone()
        if swap is None:
            raise ValueError("not_found")
        now = time.time()
        state = "approved" if approve else "refused"
        db.execute("UPDATE duty_swaps SET state=?,decided_by=?,decided_at=?,updated_at=?,version=version+1 WHERE swap_id=?",
                   (state, actor, now, now, swap_id))
        after = db.execute("SELECT * FROM duty_swaps WHERE swap_id=?", (swap_id,)).fetchone()
        homecare_store.audit(db, actor, f"duty_swap.{state}", swap_id, dict(swap), dict(after))
        if approve:
            duty = db.execute("SELECT * FROM duty_assignments WHERE duty_id=? AND ended_at IS NULL",
                              (swap["duty_id"],)).fetchone()
            if duty is None:
                raise ValueError("not_found")
            if not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1",
                              (swap["replacement_id"],)).fetchone():
                raise records.InvalidFields(["replacement_id"])
            db.execute("UPDATE duty_assignments SET staff_id=?,version=version+1,updated_at=? WHERE duty_id=?",
                       (swap["replacement_id"], now, swap["duty_id"]))
            moved = db.execute("SELECT * FROM duty_assignments WHERE duty_id=?", (swap["duty_id"],)).fetchone()
            homecare_store.audit(db, actor, "duty.update", swap["duty_id"], dict(duty), dict(moved))
        return dict(after)


def findings(db, registry, start_date, end_date):
    """予定チェック（#646）への当番の項目: 当番のない種類の帯・続きすぎ・休みとの重なり。

    Returns rows of ``{"rule", "target_key", "detail"}``; the caller decides their display.
    """
    out = []
    active = kinds(db)
    limit = consecutive_limit(db, registry)
    first = datetime.date.fromisoformat(start_date)
    last = datetime.date.fromisoformat(end_date)
    day = first
    rows = db.execute(
        "SELECT * FROM duty_assignments WHERE ended_at IS NULL AND start_at<? AND end_at>?",
        (f"{(last + datetime.timedelta(days=2)).isoformat()}T00:00", f"{first.isoformat()}T00:00")).fetchall()
    covered = set()
    for row in rows:
        at = datetime.datetime.strptime(row["start_at"], "%Y-%m-%dT%H:%M").date()
        covered.add((row["kind"], at.isoformat()))
    while day <= last:
        for kind in active:
            if (kind["code"], day.isoformat()) not in covered:
                out.append({"rule": "duty_gap", "target_key": f"{kind['code']}:{day.isoformat()}",
                            "detail": {"kind": kind["code"], "label": kind["label"], "day": day.isoformat()}})
        day += datetime.timedelta(days=1)
    if limit:
        spans = {}
        for row in rows:
            at = datetime.datetime.strptime(row["start_at"], "%Y-%m-%dT%H:%M").date().isoformat()
            spans.setdefault(row["staff_id"], set()).add(at)
        for staff_id, days in spans.items():
            ordered = sorted(days)
            run = [ordered[0]]
            for one in ordered[1:] + [None]:
                if one and (datetime.date.fromisoformat(one) -
                            datetime.date.fromisoformat(run[-1])).days == 1:
                    run.append(one)
                    continue
                if len(run) > limit:
                    out.append({"rule": "duty_consecutive", "target_key": f"{staff_id}:{run[0]}",
                                "detail": {"staff_id": staff_id, "days": len(run), "first": run[0], "limit": limit}})
                run = [one] if one else []
    unavailable = db.execute(
        "SELECT e.staff_id,e.event_date,e.kind FROM staff_events e WHERE e.event_date BETWEEN ? AND ? "
        "AND e.all_day=1", (start_date, end_date)).fetchall()
    kinds_off = set()
    for module in registry.modules:
        kinds_off.update(module.unavailable_events)
    off_days = {}
    for row in unavailable:
        if row["kind"] in kinds_off:
            off_days.setdefault(row["staff_id"], set()).add(row["event_date"])
    for row in rows:
        at = datetime.datetime.strptime(row["start_at"], "%Y-%m-%dT%H:%M").date().isoformat()
        if at in off_days.get(row["staff_id"], set()):
            out.append({"rule": "duty_overlaps_leave", "target_key": f"{row['duty_id']}",
                        "detail": {"staff_id": row["staff_id"], "day": at, "duty_id": row["duty_id"]}})
    for item in out:
        item["visits"] = []
        item.setdefault("dependencies", None)
        item.setdefault("legacy_key", None)
    return out
