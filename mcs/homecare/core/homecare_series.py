"""繰り返しの訪問の系列: 規則の展開・生成・例外日・停止。過去の実績は書き換えない。"""
import datetime
import time

import homecare_absences
import homecare_links as links
import homecare_records as records
import homecare_settings
import homecare_visit_batches as batches
import homecare_visits as visits
from homecare_store import Conflict, audit, in_values, transaction
from mcs_util import positive

RULES = {"weekly": "毎週", "biweekly": "隔週", "monthly": "月1"}
_RULE_FIELDS = ("rule", "weekday", "start_date", "end_date", "start_time", "note", "staff_id", "kind")


def expand(rule, weekday, start_date, end_date, *, horizon_days, today=None):
    """The dates a series rule lands on from its start up to ``horizon_days`` after today (or after the start,
    whichever is later), never past ``end_date``.

    Shared shape for #639/#640/#643/#576: rules are weekly (same weekday), biweekly (same weekday
    of alternating weeks, anchored at start_date) or monthly (same day-of-month, moved back to the
    month's last day when the month is shorter — the day never slides into the next month).
    ``today`` is the site's date (Japan) unless given.
    """
    start = datetime.date.fromisoformat(start_date)
    today = datetime.date.fromisoformat(today or visits.site_today())
    anchor = max(start, today)
    horizon_end = anchor + datetime.timedelta(days=min(horizon_days, (datetime.date.max - anchor).days))
    if end_date:
        horizon_end = min(horizon_end, datetime.date.fromisoformat(end_date))
    days = []
    if rule in ("weekly", "biweekly"):
        step = 7 if rule == "weekly" else 14
        first = (weekday - start.weekday()) % 7
        days = [(start + datetime.timedelta(days=offset)).isoformat()
                for offset in range(first, (horizon_end - start).days + 1, step)]
    elif rule == "monthly":
        day = start
        while day <= horizon_end:
            days.append(day.isoformat())
            month, year = day.month + 1, day.year
            if month > 12:
                month, year = 1, year + 1
            try:
                day = datetime.date(year, month, min(day.day, 28))
                day = day.replace(day=min(start.day, _days_in(year, month)))
            except ValueError:
                break
    return [d for d in days if d >= start_date]


def expand_window(rule, weekday, start_date, end_date, first, last):
    """The dates a series rule lands on inside the arbitrary window [first, last], regardless of today.

    Same stepping as ``expand`` — weekly and biweekly anchor at start_date, monthly keeps the day-of-month
    and moves back to the month's last day. ``end_date`` (or an empty string for none) bounds the series
    itself. Used for looking back at what a plan agreed to, where ``expand`` only looks forward (#2008).
    """
    start = datetime.date.fromisoformat(start_date)
    limit = datetime.date.fromisoformat(end_date) if end_date else datetime.date.max
    first_d, last_d = datetime.date.fromisoformat(first), datetime.date.fromisoformat(last)
    if limit < first_d or start > last_d:
        return []
    lo, hi = max(start, first_d), min(limit, last_d)
    days = []
    if rule in ("weekly", "biweekly"):
        step = 7 if rule == "weekly" else 14
        offset = (weekday - start.weekday()) % 7
        day = start + datetime.timedelta(days=offset)
        while day < lo:
            day += datetime.timedelta(days=step)
        while day <= hi:
            days.append(day.isoformat())
            day += datetime.timedelta(days=step)
    elif rule == "monthly":
        day = start
        while day <= hi:
            if day >= lo:
                days.append(day.isoformat())
            month, year = day.month + 1, day.year
            if month > 12:
                month, year = 1, year + 1
            if year > datetime.date.max.year:
                break
            try:
                day = datetime.date(year, month, 28)
                day = day.replace(day=min(start.day, _days_in(year, month)))
            except ValueError:
                break
    return days


def _days_in(year, month):
    if month == 12:
        return 31
    return (datetime.date(year, month + 1, 1) - datetime.date(year, month, 1)).days


def _clean(values):
    if not isinstance(values, dict) or records.unknown_fields(values, (*_RULE_FIELDS, "patient_id", "exceptions")):
        raise records.InvalidFields(["values"])
    rule = values.get("rule")
    weekday = values.get("weekday")
    start = values.get("start_date")
    if not isinstance(rule, str) or rule not in RULES or type(weekday) is not int or not 0 <= weekday <= 6:
        raise records.InvalidFields(["rule", "weekday"])
    if not records.calendar_date(start):
        raise records.InvalidFields(["start_date"])
    end = values.get("end_date")
    if end not in (None, "") and (not records.calendar_date(end) or end < start):
        raise records.InvalidFields(["end_date"])
    start_time = values.get("start_time")
    if start_time not in (None, "") and not records.clock_time(start_time):
        raise records.InvalidFields(["start_time"])
    bad = []
    note = records.text_field(values, bad, "note", 200)
    if bad:
        raise records.InvalidFields(bad)
    exceptions = values.get("exceptions", [])
    if not isinstance(exceptions, list) or not all(records.calendar_date(d) for d in exceptions):
        raise records.InvalidFields(["exceptions"])
    return {"rule": rule, "weekday": weekday, "start_date": start, "end_date": end or "",
            "start_time": start_time or "", "note": note, "exceptions": sorted(set(exceptions))}


def _check_references(db, registry, patient_id, kind, staff_id):
    """The patient, visit kind and (optional) staff member a series names must exist."""
    if (not positive(patient_id) or not isinstance(kind, str) or kind not in registry.visit_kinds
            or kind in registry.manual_destinations):
        raise records.InvalidFields(["patient_id", "kind"])
    if staff_id is not None and not positive(staff_id):
        raise records.InvalidFields(["staff_id"])
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")
    _require_available_staff(db, staff_id)


def _require_available_staff(db, staff_id):
    if not visits.staff_allowed(db, staff_id, None):
        if db.execute("SELECT 1 FROM staff WHERE staff_id=?", (staff_id,)).fetchone() is None:
            raise ValueError("not_found")
        raise records.InvalidFields(["staff_id"])


def of_patient(db, patient_id):
    rows = [dict(row) for row in db.execute(
        "SELECT r.*, s.active AS staff_active FROM visit_series r LEFT JOIN staff s USING(staff_id) "
        "WHERE r.patient_id=? ORDER BY r.start_date DESC", (patient_id,))]
    for row in rows:
        row["staff_active"] = row["staff_id"] is None or bool(row["staff_active"])
        row["exceptions"] = [r[0] for r in db.execute(
            "SELECT exception_date FROM visit_series_exceptions WHERE series_id=? ORDER BY exception_date", (row["series_id"],))]
    return rows


def of_patients(db, patient_ids):
    """Read series rows (with ``staff_active`` and ``exceptions``) for multiple patients in two queries."""
    ids = sorted(set(patient_ids))
    if not ids:
        return {}
    marks, params = in_values(ids)
    rows = [dict(row) for row in db.execute(
        "SELECT r.*, s.active AS staff_active FROM visit_series r LEFT JOIN staff s USING(staff_id) "
        f"WHERE r.patient_id IN ({marks}) ORDER BY r.start_date DESC", params)]
    if not rows:
        return {}
    s_marks, s_params = in_values([row["series_id"] for row in rows])
    exceptions = {}
    for series_id, day in db.execute(
            f"SELECT series_id, exception_date FROM visit_series_exceptions WHERE series_id IN ({s_marks}) "
            "ORDER BY exception_date", s_params):
        exceptions.setdefault(series_id, []).append(day)
    by_patient = {}
    for row in rows:
        row["staff_active"] = row["staff_id"] is None or bool(row["staff_active"])
        row["exceptions"] = exceptions.get(row["series_id"], [])
        by_patient.setdefault(row["patient_id"], []).append(row)
    return by_patient


def create_tx(db, registry, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("series write outside transaction")
    records.require_actor(db, actor)
    cleaned = _clean(values)
    patient_id, kind, staff_id = values.get("patient_id"), values.get("kind"), values.get("staff_id")
    _check_references(db, registry, patient_id, kind, staff_id)
    cur = db.execute(
        "INSERT INTO visit_series(patient_id,kind,staff_id,rule,weekday,start_date,end_date,start_time,note,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (patient_id, kind, staff_id, cleaned["rule"], cleaned["weekday"], cleaned["start_date"],
         cleaned["end_date"], cleaned["start_time"], cleaned["note"], time.time()))
    series_id = cur.lastrowid
    for day in cleaned["exceptions"]:
        db.execute("INSERT INTO visit_series_exceptions(series_id,exception_date) VALUES(?,?)", (series_id, day))
    audit(db, actor, "series.create", series_id, None,
          {"patient_id": patient_id, "kind": kind, **{k: cleaned[k] for k in ("rule", "weekday", "start_date", "end_date")}})
    return series_id


def update_tx(db, registry, series_id, values, *, expected_version, actor):
    """Move untouched future plans with the rule. Only a cancellation by this rule edit path can be
    undone here. Past, done, hand-edited or independently cancelled visits never change (#441).
    Visits already under way stay as they are; ``under_way`` names those the new rule would have changed."""
    if not db.in_transaction:
        raise RuntimeError("series write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    row = db.execute("SELECT * FROM visit_series WHERE series_id=?", (series_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    records.require_same_version(row, expected_version)
    if "new_visits_only" in values:
        if values["new_visits_only"] is not True or set(values) != {"staff_id", "new_visits_only"}:
            raise records.InvalidFields(["values"])
        if row["stopped_at"] is not None or visits.staff_allowed(db, row["staff_id"], None):
            raise Conflict("batch_stale")
    elif records.unknown_fields(values, (*_RULE_FIELDS, "exceptions")):
        raise records.InvalidFields(["values"])
    before = {key: row[key] for key in _RULE_FIELDS}
    before["exceptions"] = [r[0] for r in db.execute(
        "SELECT exception_date FROM visit_series_exceptions WHERE series_id=? ORDER BY exception_date", (series_id,))]
    merged = {key: values[key] if values.get(key) is not None else old for key, old in before.items()}
    cleaned = _clean({**merged, "exceptions": values.get("exceptions", before["exceptions"])})
    kind, staff_id = values.get("kind", row["kind"]), values.get("staff_id", row["staff_id"])
    _check_references(db, registry, row["patient_id"], kind, staff_id)
    db.execute("UPDATE visit_series SET rule=?,weekday=?,start_date=?,end_date=?,start_time=?,note=?,staff_id=?,"
               "kind=?,version=version+1 WHERE series_id=?",
               (cleaned["rule"], cleaned["weekday"], cleaned["start_date"], cleaned["end_date"],
                cleaned["start_time"], cleaned["note"], staff_id, kind, series_id))
    if "exceptions" in values:
        db.execute("DELETE FROM visit_series_exceptions WHERE series_id=?", (series_id,))
        for day in cleaned["exceptions"]:
            db.execute("INSERT INTO visit_series_exceptions(series_id,exception_date) VALUES(?,?)", (series_id, day))
    audit(db, actor, "series.update", series_id, before, {**cleaned, "staff_id": staff_id, "kind": kind})
    if values.get("new_visits_only"):
        return {"moved": 0, "under_way": []}
    # move the untouched future planned visits onto the new rule's shape
    today = visits.site_today()
    operations = []
    future = _future(db, row, today, untouched=True)
    if not future:
        return {"moved": 0, "under_way": []}
    # Include previously generated visits even if the generation horizon has since shrunk.
    last = future[-1]["visit_date"]
    valid = set(expand(cleaned["rule"], cleaned["weekday"], cleaned["start_date"],
                       min(cleaned["end_date"] or last, last), horizon_days=0, today=last))
    valid.difference_update(cleaned["exceptions"])
    for visit_row in future:
        # Only a previous rule edit can release a date and then put it back. Never
        # revive manual/absence cancellations or duplicate a moved occurrence.
        if visit_row["visit_date"] in valid:
            # A handover for new visits can leave earlier visits with their original assignee.
            fields = {"start_time": cleaned["start_time"] or None, "kind": kind, "status": "planned"}
            if "staff_id" in values or visit_row["status"] == "cancelled":
                fields["staff_id"] = staff_id
            if all(visit_row[key] == value for key, value in fields.items()):
                continue
        elif visit_row["status"] == "planned":
            fields = {"status": "cancelled"}
        else:
            continue
        operations.append({"op": "update", "visit_id": visit_row["visit_id"], "expected_version": visit_row["version"],
                           "values": fields})
    planned = {v["visit_id"] for v in future if v["status"] == "planned"}
    # Resolve the full edit before splitting it into batches. All batches share this write transaction.
    affected = [op["visit_id"] for op in operations]
    checked = dict.fromkeys(affected)  # no module tracks some visit kinds
    checked.update(visits.progress(db, registry, affected))
    held = {vid for vid in planned if visits.under_way(checked.get(vid))}
    operations = [operation for operation in operations if operation["visit_id"] not in held]
    for start in range(0, len(operations), batches.MAX_OPERATIONS):
        batches.apply_tx(db, registry, "core.series", operations[start:start + batches.MAX_OPERATIONS],
                         actor=actor, source={"series_id": series_id, "rule_edit": True}, checked_progress=checked)
    return {"moved": len(operations), "under_way": sorted(held)}


def _future(db, rule, today, *, untouched=False):
    """Only visits owned by this rule's patient, even if old rows have an incorrect series link."""
    # The previous automatic edit also raised the version. Follow it only if this same series wrote
    # the exact version still on the visit: a later hand edit, reassignment or undo stays independent.
    fields = "visit_id,version,visit_date,start_time,kind,staff_id"
    eligible = "status='planned'"
    if untouched:
        fields += ",status"
        eligible = """(v.status='planned' AND v.version=1) OR EXISTS (
            SELECT 1 FROM visit_batch_items i JOIN visit_batches b USING(batch_id)
            WHERE i.visit_id=v.visit_id AND i.after_version=v.version AND i.operation='update'
            AND b.kind='core.series' AND b.status='confirmed' AND json_extract(b.source_json,'$.series_id')=v.series_id
            AND (v.status='planned' OR (
                v.status='cancelled' AND json_extract(b.source_json,'$.rule_edit')=1 AND NOT EXISTS (
                    SELECT 1 FROM visits other WHERE other.series_id=v.series_id AND other.patient_id=v.patient_id
                    AND other.visit_date=v.visit_date AND other.visit_id!=v.visit_id
                )
            ))
        )"""
    return [dict(row) for row in db.execute(
        f"SELECT {fields} FROM visits v WHERE series_id=? AND patient_id=? AND visit_date>=? AND ({eligible}) "
        "ORDER BY visit_date,start_time,visit_id", (rule["series_id"], rule["patient_id"], today))]


def _stoppable(db, registry, rule, today):
    """The future planned visits that end with the rule, and those already under way, which stay."""
    future = _future(db, rule, today)
    held = visits.under_way_ids(db, registry, [v["visit_id"] for v in future])
    return [v for v in future if v["visit_id"] not in held], [v for v in future if v["visit_id"] in held]


def _generation_dates(db, registry, rule, today, *, series_id=None, horizon_days=None):
    if series_id is not None:
        _require_available_staff(db, rule["staff_id"])
    if horizon_days is None:
        horizon_days = homecare_settings.value(db, registry, "core.schedule.generation_horizon_days")
        if horizon_days is None:
            raise ValueError("invalid_fields")
    return pending_dates(db, rule, today, horizon_days=horizon_days, series_id=series_id)


def excluded_dates_for(db, series_rows, today):
    """Prefetch the exact excluded-date set per series, matching ``pending_dates``."""
    by_series = {row["series_id"]: set(row.get("exceptions") or ()) for row in series_rows}
    if not by_series:
        return by_series
    owner = {row["series_id"]: row["patient_id"] for row in series_rows}
    marks, params = in_values(sorted(by_series))
    # Even a cancelled visit has already been generated. Never silently recreate one.
    for series_id, patient_id, visit_date in db.execute(
            f"SELECT series_id, patient_id, visit_date FROM visits WHERE series_id IN ({marks}) AND visit_date>=?",
            (*params, today)):
        if owner.get(series_id) == patient_id:
            by_series[series_id].add(visit_date)
    # A moved occurrence still accounts for the date on which this series created it.
    # Keep SQLite on these series first, then look up the indexed creation event for each visit.
    for series_id, patient_id, visit_date in db.execute(
            "SELECT v.series_id, v.patient_id, json_extract(a.after_json,'$.visit_date') "
            "FROM visits v CROSS JOIN audit_events a "
            f"WHERE v.series_id IN ({marks}) AND v.version>1 "
            "AND a.kind='visit.create' AND a.entity_id=v.visit_id "
            "AND json_extract(a.after_json,'$.series_id')=v.series_id "
            "AND json_extract(a.after_json,'$.patient_id')=v.patient_id", params):
        if owner.get(series_id) == patient_id:
            by_series[series_id].add(visit_date)
    return by_series


def pending_dates(db, rule, today, *, horizon_days, series_id, excluded=None):
    """Return rule dates still available for generation in the requested window."""
    if excluded is None:
        excluded = set()
        if series_id is not None:
            excluded.update(r[0] for r in db.execute(
                "SELECT exception_date FROM visit_series_exceptions WHERE series_id=?", (series_id,)))
            # Even a cancelled visit has already been generated. Never silently recreate one.
            excluded.update(r[0] for r in db.execute(
                "SELECT visit_date FROM visits WHERE series_id=? AND patient_id=? AND visit_date>=?",
                (series_id, rule["patient_id"], today)))
            # A moved occurrence still accounts for the date on which this series created it.
            # The new date may be in the past, and a later reassignment to another series is not a move.
            # Keep SQLite on this series first, then look up the indexed creation event for each visit.
            excluded.update(r[0] for r in db.execute(
                "SELECT json_extract(a.after_json,'$.visit_date') FROM visits v CROSS JOIN audit_events a "
                "WHERE v.series_id=? AND v.patient_id=? AND v.version>1 "
                "AND a.kind='visit.create' AND a.entity_id=v.visit_id "
                "AND json_extract(a.after_json,'$.series_id')=v.series_id "
                "AND json_extract(a.after_json,'$.patient_id')=v.patient_id",
                (series_id, rule["patient_id"])))
    dates = expand(rule["rule"], rule["weekday"], rule["start_date"], rule["end_date"],
                   horizon_days=horizon_days, today=today)
    return [d for d in dates if d >= today and d not in excluded]


def review_days(db, patient_id, dates):
    """Show and pin same-day visits and absence periods for proposed additions to a patient's schedule."""
    existing = visits.for_dates(db, patient_id, dates)
    absences = homecare_absences.for_patient(db, patient_id)

    def absence(day):
        return next((a for a in absences if a["started_on"] <= day and (not a["ended_on"] or a["ended_on"] >= day)), {})

    rows = []
    for day in dates:
        period = absence(day)
        rows.append({"date": day, "existing": len(existing[day]), "digest": batches.review_digest(existing[day]),
                     "absence_kind": period.get("kind"), "absence_id": period.get("absence_id"), "version": period.get("version")})
    return rows


def preview(db, registry, patient_id, params):
    """Read the actual planned dates. A new rule sends no note, staff name or exception list in the query."""
    today = visits.site_today()
    series_id = None
    if "id" in params:
        series_id = records.record_id(params.get("id"))
        rule = db.execute("SELECT * FROM visit_series WHERE series_id=? AND patient_id=?",
                          (series_id, patient_id)).fetchone()
        if rule is None or rule["stopped_at"] is not None:
            raise ValueError("not_found")
        if params.get("action") == "stop":
            future, under_way = _stoppable(db, registry, rule, today)
            return {"today": today, "version": rule["version"], "future": future, "under_way": under_way,
                    "digest": batches.review_digest(future)}
        if params.get("action") != "generate":
            raise ValueError("bad_request")
    else:
        weekday = params.get("weekday")
        if str(weekday) not in ("0", "1", "2", "3", "4", "5", "6"):
            raise records.InvalidFields(["weekday"])
        rule = _clean({"rule": params.get("rule"), "weekday": int(weekday), "start_date": params.get("start_date"),
                       "end_date": params.get("end_date")})
    dates = _generation_dates(db, registry, rule, today, series_id=series_id)
    return {"today": today, "version": rule["version"] if series_id is not None else None,
            "days": review_days(db, patient_id, dates)}


def stop_tx(db, registry, series_id, *, expected_version, actor, cancel_future=True, expected_digest=None):
    """Stop the series; the past stays exactly as it happened. Future planned visits are cancelled
    in one transaction by default, even when more than one batch is needed. Visits already under way stay."""
    if not db.in_transaction:
        raise RuntimeError("series write outside transaction")
    records.require_actor(db, actor)
    row = db.execute("SELECT * FROM visit_series WHERE series_id=?", (series_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    records.require_same_version(row, expected_version)
    if row["stopped_at"] is not None:
        raise Conflict("already_ended")
    future, under_way = _stoppable(db, registry, row, visits.site_today()) if cancel_future else ([], [])
    if expected_digest is not None and expected_digest != batches.review_digest(future):
        raise Conflict("batch_stale")
    stopped = time.time()
    db.execute("UPDATE visit_series SET stopped_at=?,version=version+1 WHERE series_id=?", (stopped, series_id))
    audit(db, actor, "series.stop", series_id, {"stopped_at": None}, {"stopped_at": stopped})
    for start in range(0, len(future), batches.MAX_OPERATIONS):
        operations = [{"op": "update", "visit_id": v["visit_id"], "expected_version": v["version"],
                       "values": {"status": "cancelled"}} for v in future[start:start + batches.MAX_OPERATIONS]]
        batches.apply_tx(db, registry, "core.series", operations, actor=actor,
                         source={"series_id": series_id, "stopped": True})
    return {"cancelled": len(future), "under_way": [v["visit_id"] for v in under_way]}


def generate_tx(db, registry, series_id, *, actor, horizon_days=None, expected_version=None, expected_days=None):
    """Write the series' dates into visits through the batch, skipping exception days and dates already written.

    Absence periods are NOT silently skipped: generation writes every ruled date, and the absence
    feature's own cancel path is what closes them — a skipped generation would leave the absence
    invisible in the day board (owner decision recorded in #441).
    """
    if not db.in_transaction:
        raise RuntimeError("series write outside transaction")
    records.require_actor(db, actor)
    row = db.execute("SELECT * FROM visit_series WHERE series_id=?", (series_id,)).fetchone()
    if row is None or row["stopped_at"] is not None:
        raise ValueError("not_found")
    records.require_same_version(row, expected_version, optional=True)
    days = _generation_dates(db, registry, row, visits.site_today(), series_id=series_id, horizon_days=horizon_days)
    if expected_days is not None and expected_days != review_days(db, row["patient_id"], days):
        raise Conflict("batch_stale")
    operations = [{"op": "create", "values": {"patient_id": row["patient_id"], "kind": row["kind"],
                                              "staff_id": row["staff_id"], "visit_date": day,
                                              "start_time": row["start_time"], "status": "planned",
                                              "series_id": series_id}}
                  for day in days]
    if not operations:
        return {"created": 0, "batch_id": None}
    result = batches.apply_tx(db, registry, "core.series", operations, actor=actor,
                              source={"series_id": series_id},
                              request_key=None)
    return {"created": len(result["visits"]), "batch_id": result["batch"]["batch_id"]}


def create(db, registry, values, *, actor, expected_days=None, allowed=None):
    with transaction(db):
        links.require_params_in_scope(db, allowed, values)
        series_id = create_tx(db, registry, values, actor=actor)
        generation = generate_tx(db, registry, series_id, actor=actor, expected_days=expected_days)
    return {"series_id": series_id, **generation}


def update(db, registry, series_id, values, *, expected_version, actor, allowed=None):
    with transaction(db):
        links.require_row_patient_scope(db, "visit_series", "series_id", series_id, allowed)
        result = update_tx(db, registry, series_id, values, expected_version=expected_version, actor=actor)
        if values.get("new_visits_only"):
            return {**result, "created": 0, "batch_id": None}
        generation = generate_tx(db, registry, series_id, actor=actor)
    return {**result, **generation}


def stop(db, registry, series_id, *, expected_version, actor, expected_digest=None, allowed=None):
    with transaction(db):
        links.require_row_patient_scope(db, "visit_series", "series_id", series_id, allowed)
        return stop_tx(db, registry, series_id, expected_version=expected_version, actor=actor, expected_digest=expected_digest)


def generate(db, registry, series_id, *, actor, expected_version=None, expected_days=None, allowed=None):
    with transaction(db):
        links.require_row_patient_scope(db, "visit_series", "series_id", series_id, allowed)
        return generate_tx(db, registry, series_id, actor=actor, expected_version=expected_version, expected_days=expected_days)
