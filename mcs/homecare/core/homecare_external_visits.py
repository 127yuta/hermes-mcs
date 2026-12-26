"""他の事業所の訪問の予定（#643）。種類は KINDS の4つと、モジュールの宣言（#1179）。

変更の候補は #652 が出す。このモジュールは持ち方と人の入力まで。読取りは入居者に施設の行を既定で載せる。
"""
import time

import homecare_facilities
import homecare_records as records
import homecare_visits as visits
import homecare_series as series
from homecare_store import Conflict, audit

KINDS = {"house_call": "往診", "nursing": "訪問看護", "daycare": "デイサービス・ショートステイ", "helper": "ヘルパー"}
RULES = {"": "1回だけ", "weekly": "毎週", "biweekly": "隔週", "monthly": "月1"}
SOURCES = {"manual": "人の入力", "candidate": "候補の採用"}


def kinds(registry):
    """The kinds a new row may have: the core's four, then those of the enabled modules."""
    return {**KINDS, **registry.external_visit_kinds}


def labels(registry):
    """The name of every kind a stored row may have, including those of a disabled module."""
    return {**KINDS, **registry.external_visit_labels}


def get(db, external_id):
    row = db.execute("SELECT * FROM external_visits WHERE external_id=?", (external_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _clean(registry, values, *, held=None):
    """``held`` is the row's stored kind: it stays valid unchanged after its module is disabled."""
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = []
    patient_id, facility_id = values.get("patient_id"), values.get("facility_id")
    if (patient_id is None) == (facility_id is None):
        bad.append("patient_id")
    kind = values.get("kind")
    if not isinstance(kind, str) or kind != held and kind not in kinds(registry):
        bad.append("kind")
    rule = values.get("rule") or ""
    if not isinstance(rule, str) or rule not in RULES:
        bad.append("rule")
    weekday = values.get("weekday")
    if rule and (type(weekday) is not int or not 0 <= weekday <= 6):
        bad.append("weekday")
    if not rule and weekday is not None:
        bad.append("weekday")
    start_date = values.get("start_date") or ""
    end_date = values.get("end_date") or ""
    if not records.calendar_date(start_date):
        bad.append("start_date")
    if end_date and (not records.calendar_date(end_date) or (records.calendar_date(start_date) and end_date < start_date)):
        bad.append("end_date")
    start_time, end_time = values.get("start_time") or "", values.get("end_time") or ""
    for value, field in ((start_time, "start_time"), (end_time, "end_time")):
        if value and not records.clock_time(value):
            bad.append(field)
    if records.clock_time(start_time) and records.clock_time(end_time) and end_time <= start_time:
        bad.append("end_time")
    note = records.text_field(values, bad, "note", 200)
    source = values.get("source") or "manual"
    if not isinstance(source, str) or source not in SOURCES:
        bad.append("source")
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return {"patient_id": patient_id, "facility_id": facility_id,
            "organization_id": values.get("organization_id"), "kind": kind, "rule": rule,
            "weekday": weekday if rule else None, "start_date": start_date, "end_date": end_date,
            "start_time": start_time, "end_time": end_time, "note": note, "source": source}


def create_tx(db, registry, values, *, actor):
    if not db.in_transaction:
        raise RuntimeError("external visit write outside transaction")
    records.require_actor(db, actor)
    row = _clean(registry, values)
    db.execute(
        "INSERT INTO external_visits(patient_id,facility_id,organization_id,kind,rule,weekday,start_date,end_date,"
        "start_time,end_time,note,source,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (row["patient_id"], row["facility_id"], row["organization_id"], row["kind"], row["rule"], row["weekday"],
         row["start_date"], row["end_date"], row["start_time"], row["end_time"], row["note"], row["source"],
         time.time()))
    created = db.execute("SELECT * FROM external_visits WHERE external_id=last_insert_rowid()").fetchone()
    audit(db, actor, "external_visit.create", created["external_id"], None,
          {"kind": row["kind"], "start_date": row["start_date"], "rule": row["rule"]})
    return dict(created)


def update_tx(db, registry, external_id, values, *, expected_version, actor, context_patient=None):
    if not db.in_transaction:
        raise RuntimeError("external visit write outside transaction")
    records.require_actor(db, actor)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    before = get(db, external_id)
    if type(expected_version) is not int or expected_version != before["version"]:
        raise Conflict("version_conflict")
    if context_patient is not None:
        if not any(r["external_id"] == external_id for r in of_patient(db, context_patient)):
            raise Conflict("version_conflict")
        if any(key in values and values[key] != before[key] for key in ("patient_id", "facility_id")):
            raise records.InvalidFields(["values"])
    row = _clean(registry, {**before, **values}, held=before["kind"])
    active = int(values.get("active", before["active"]))
    # Reopening an ended row is a new plan, so its kind must be one a new row may have.
    if active and not before["active"] and row["kind"] not in kinds(registry):
        raise records.InvalidFields(["active"])
    db.execute(
        "UPDATE external_visits SET patient_id=?,facility_id=?,organization_id=?,kind=?,rule=?,weekday=?,start_date=?,"
        "end_date=?,start_time=?,end_time=?,note=?,source=?,active=?,version=version+1 WHERE external_id=?",
        (row["patient_id"], row["facility_id"], row["organization_id"], row["kind"], row["rule"], row["weekday"],
         row["start_date"], row["end_date"], row["start_time"], row["end_time"], row["note"], row["source"],
         active, external_id))
    # 実施済みの訪問はこの行を変えても書き換わらない。変わるのは先の予定の展開だけ。
    audit(db, actor, "external_visit.update", external_id, None,
          {"kind": row["kind"], "start_date": row["start_date"], "rule": row["rule"]})
    return dict(db.execute("SELECT * FROM external_visits WHERE external_id=?", (external_id,)).fetchone())


def occurrences(row, horizon_days=60, *, today=None):
    """The dates one external visit lands on inside the horizon — the same expansion as the visit series."""
    if not row["active"]:
        return []
    if not row["rule"]:
        return [row["start_date"]]
    return series.expand(row["rule"], row["weekday"], row["start_date"], row["end_date"],
                         horizon_days=horizon_days, today=today)


def preview(db, row, patient_id, *, day=None):
    """Offer upcoming dates or check an explicit date, using the same rule and patient as the write."""
    if not row["active"] or row["patient_id"] != patient_id or patient_id is None:
        raise ValueError("not_found")
    if day is not None and not records.calendar_date(day):
        raise records.InvalidFields(["date"])
    if not records.calendar_date(row["start_date"]) or row["end_date"] and not records.calendar_date(row["end_date"]):
        raise records.InvalidFields(["start_date", "end_date"])
    today = visits.site_today()
    dates = occurrences(row, horizon_days=0 if day else 60, today=day or today)
    if day:
        dates = [day] if day in dates else []
    else:
        dates = [d for d in dates if d >= today]
    return {"dates": dates, "version": row["version"], "today": today,
            "days": series.review_days(db, patient_id, dates)}


def of_patient(db, patient_id, *, include_facility=True):
    """The patient's own rows plus, while they live in a facility, that facility's rows (individual rows win).

    A patient's own row of the same kind and organisation is an individual exception and hides the facility's
    row, so the two never double-count."""
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM external_visits WHERE patient_id=? AND active=1 ORDER BY start_date", (patient_id,))]
    own_keys = {(row["kind"], row["organization_id"]) for row in rows}
    if include_facility:
        resident = homecare_facilities.residencies_on(db, [patient_id], visits.site_today()).get(patient_id)
        if resident:
            for row in db.execute("SELECT * FROM external_visits WHERE facility_id=? AND active=1 ORDER BY start_date",
                                  (resident["facility_id"],)):
                key = (row["kind"], row["organization_id"])
                if key not in own_keys:
                    rows.append({**dict(row), "from_facility": True, "facility_name": resident["facility_name"]})
    return rows


def list_all(db, *, active_only=True):
    rows = db.execute("SELECT * FROM external_visits ORDER BY start_date").fetchall()
    return [dict(row) for row in rows if not active_only or row["active"]]
