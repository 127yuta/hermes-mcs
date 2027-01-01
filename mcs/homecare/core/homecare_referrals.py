"""Referral intake ledger (#669): inquiries and their acceptance course, monthly office numbers.

An inquiry lives in this table — never in the patient table — until it is explicitly started and bound
to a patient. Declined inquiries keep the name indefinitely so a later re-referral can be matched; a
re-referral is always a new row (別の回), never a reopening. The stage on the row is a fold of the
append-only stage history. Monthly numbers are counted from the ledger's current records and say so."""
from __future__ import annotations

import re
import time
from datetime import date

import homecare_records as records
import homecare_store
from homecare_store import audit, transaction

STAGES = ("consultation", "preparation", "started", "declined")
STAGE_LABELS = {"consultation": "相談", "preparation": "訪問前の調整", "started": "開始", "declined": "見送り"}
DECLINE_REASONS = {"out_of_scope": "対象外", "other_office": "ほかの事業所へ", "capacity": "受け入れ不能",
                   "withdrawn": "依頼の取り下げ", "other": "その他"}
FIELDS = ("name", "kana", "birth_date", "source_org", "source_contact", "referral_date", "note",
         "preferred_timeframe", "preferred_frequency", "contact_condition", "discharge_on")
# consultation may start directly or after preparation; both may be declined. started/declined are final.
_FORWARD = {"consultation": frozenset({"preparation", "started", "declined"}),
            "preparation": frozenset({"started", "declined"}), "started": frozenset(), "declined": frozenset()}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def referral_row(db, referral_id):
    row = db.execute("SELECT * FROM referrals WHERE referral_id=?", (referral_id,)).fetchone()
    return None if row is None else dict(row)


def _clean(values, bad, partial=False):
    row = {}
    for field in FIELDS:
        if field not in values:
            continue
        value = values[field]
        if field in ("name", "kana", "source_org", "source_contact", "note",
                     "preferred_timeframe", "preferred_frequency", "contact_condition"):
            if value is None and field != "name":
                row[field] = None
            elif type(value) is str:
                row[field] = value
            else:
                bad.append(field)
        elif field in ("birth_date", "referral_date", "discharge_on"):
            if value is None and field != "referral_date":
                row[field] = None
            elif type(value) is str and _DATE.match(value):
                row[field] = value
            else:
                bad.append(field)
    if not partial:
        for field in ("name", "referral_date"):
            if field not in row:
                bad.append(field)
    return row


def _append_stage(db, referral_id, stage, on_date, actor):
    db.execute("INSERT INTO referral_stages(referral_id,stage,on_date,actor_staff_id,at) VALUES(?,?,?,?,?)",
               (referral_id, stage, on_date, actor, time.time()))


def create(db, values, *, actor):
    """Open an inquiry in the consultation stage. Creates no patient, no visit, no contact."""
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, FIELDS)
    row = _clean(values, bad)
    if bad:
        raise records.InvalidFields(bad)
    with transaction(db):
        records.require_actor(db, actor)
        now = time.time()
        cursor = db.execute(
            "INSERT INTO referrals(name,kana,birth_date,source_org,source_contact,referral_date,note,"
            "preferred_timeframe,preferred_frequency,contact_condition,discharge_on,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row["name"].strip(), row.get("kana", ""), row.get("birth_date"), row.get("source_org", ""),
             row.get("source_contact", ""), row["referral_date"], row.get("note", ""),
             row.get("preferred_timeframe"), row.get("preferred_frequency"), row.get("contact_condition"),
             row.get("discharge_on"), now, now))
        referral_id = cursor.lastrowid
        _append_stage(db, referral_id, "consultation", row["referral_date"], actor)
        audit(db, actor, "referral.create", referral_id, None, referral_row(db, referral_id))
    return referral_row(db, referral_id)


def _held(db, referral_id, expected_version):
    row = referral_row(db, referral_id)
    if row is None:
        raise ValueError("not_found")
    if type(expected_version) is not int or row["version"] != expected_version:
        raise homecare_store.Conflict("version_conflict")
    return row


def transition(db, referral_id, to_stage, *, on_date, expected_version, actor, patient_id=None, decline_reason=None):
    """Move an inquiry forward. ``started`` binds the explicitly chosen patient — never a name match;
    ``declined`` needs its reason category. Both are final; a re-referral is a new inquiry row."""
    if to_stage not in ("preparation", "started", "declined"):
        raise ValueError("bad_request")
    if type(on_date) is not str or not _DATE.match(on_date):
        raise records.InvalidFields(["on_date"])
    if to_stage == "declined" and decline_reason not in DECLINE_REASONS:
        raise records.InvalidFields(["decline_reason"])
    with transaction(db):
        records.require_actor(db, actor)
        before = _held(db, referral_id, expected_version)
        if to_stage not in _FORWARD[before["stage"]]:
            raise homecare_store.Conflict("referral_stage_final")
        if to_stage == "started":
            patient = records.record_id(patient_id) if patient_id is not None else None
            if patient is None or db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient,)).fetchone() is None:
                raise records.InvalidFields(["patient_id"])
            # One patient may collect several inquiries over the years; one inquiry never binds two patients,
            # and a bound inquiry never re-binds (this row is final once started).
            db.execute("UPDATE referrals SET stage='started',patient_id=?,version=version+1,updated_at=? "
                       "WHERE referral_id=?", (patient, time.time(), referral_id))
        elif to_stage == "declined":
            db.execute("UPDATE referrals SET stage='declined',decline_reason=?,version=version+1,updated_at=? "
                       "WHERE referral_id=?", (decline_reason, time.time(), referral_id))
        else:
            db.execute("UPDATE referrals SET stage='preparation',version=version+1,updated_at=? WHERE referral_id=?",
                       (time.time(), referral_id))
        _append_stage(db, referral_id, to_stage, on_date, actor)
        after = referral_row(db, referral_id)
        audit(db, actor, f"referral.{to_stage}", referral_id, before, after)
    return after


def update(db, referral_id, values, *, expected_version, actor):
    """Correct an inquiry's mutable fields. Stage, patient binding and decline reason move only through transition."""
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, FIELDS)
    row = _clean(values, bad, partial=True)
    if not row:
        bad.append("values")
    if bad:
        raise records.InvalidFields(bad)
    with transaction(db):
        records.require_actor(db, actor)
        before = _held(db, referral_id, expected_version)
        sets = ",".join(f"{field}=?" for field in row)
        db.execute(f"UPDATE referrals SET {sets},version=version+1,updated_at=? WHERE referral_id=?",
                   (*row.values(), time.time(), referral_id))
        after = referral_row(db, referral_id)
        audit(db, actor, "referral.update", referral_id, before, after)
    return after


def history(db, referral_id):
    """The dated course of one inquiry, oldest first."""
    return [dict(row) for row in db.execute(
        "SELECT row_id,stage,on_date,actor_staff_id,at FROM referral_stages WHERE referral_id=? ORDER BY row_id",
        (referral_id,))]


def listed(db, *, stage=None):
    """Inquiries for the office list, newest referral first. Declined keep their names — that is their point."""
    sql, args = "SELECT * FROM referrals", []
    if stage in STAGES:
        sql, args = sql + " WHERE stage=?", [stage]
    return [dict(row) for row in db.execute(
        sql + " ORDER BY stage IN ('started','declined'),referral_date DESC,referral_id DESC", args)]


def match_declined(db, name, birth_date=None):
    """Declined inquiries of the same name, for a human to compare a re-referral against. Never auto-binds."""
    rows = [dict(row) for row in db.execute(
        "SELECT referral_id,name,kana,birth_date,source_org,referral_date,decline_reason FROM referrals "
        "WHERE stage='declined' AND name=? ORDER BY referral_date DESC", (name,))]
    if birth_date is not None:
        rows = [row for row in rows if row["birth_date"] in (None, birth_date)] + \
               [row for row in rows if row["birth_date"] not in (None, birth_date)]
    return rows


def handoff(db, referral_id):
    """The confirmed request conditions a started inquiry hands to the first-visit form (#1950).

    Every item carries its provenance (the inquiry and its referral date); unconfirmed items are absent,
    never invented. ``contradictions`` compares with the patient's registered values so the form can put
    what disagrees first — the human picks, nothing is copied over the patient's record."""
    row = referral_row(db, referral_id)
    if row is None:
        raise ValueError("not_found")
    if row["stage"] != "started" or row["patient_id"] is None:
        raise homecare_store.Conflict("referral_not_started")
    items = {}
    for field, label in (("source_org", "依頼元"), ("preferred_timeframe", "希望の時間帯"),
                         ("preferred_frequency", "希望の頻度"), ("contact_condition", "連絡の条件"),
                         ("discharge_on", "退院日")):
        if row.get(field):
            items[field] = {"value": row[field], "label": label, "source": "referral",
                            "referral_id": referral_id, "referral_date": row["referral_date"]}
    patient = db.execute("SELECT name,phone,contact_phone,contact_note,preferred_contact FROM patients WHERE patient_id=?",
                         (row["patient_id"],)).fetchone()
    contradictions = []
    if patient is not None and row.get("contact_condition") and patient["contact_note"] \
            and row["contact_condition"] != patient["contact_note"]:
        contradictions.append({"field": "contact_condition", "referral_value": row["contact_condition"],
                               "patient_value": patient["contact_note"]})
    # The timeframe was heard together with the discharge day. The ledger does not infer that a corrected
    # discharge voids it — the form re-confirms the timeframe whenever the discharge differs from what the
    # inquiry first said, so nothing stale is silently kept (the correction path is referral.update).
    return {"referral_id": referral_id, "patient_id": row["patient_id"], "items": items,
            "contradictions": contradictions, "version": row["version"]}


def _months_between(start, end):
    year, month = int(start[:4]), int(start[5:7])
    while (year, month) <= (int(end[:4]), int(end[5:7])):
        yield f"{year:04d}-{month:02d}"
        month, year = (month % 12) + 1, year + (month == 12)


def monthly(db, start_month, end_month, *, registry=None):
    """The office's monthly numbers, counted from the ledger's current records — say so when showing them.

    Per month: new patients (care_started_on in the month), ended (care_ended_on), active at month end,
    visits by kind and by home/facility, referrals received per source org, inquiries started and their
    days from referral to start. Inquiries are never patient counts; the unnamed-source patients count
    as 「未入力」 of their own, never 「依頼元なし」. No per-staff numbers exist here by design."""
    if type(start_month) is not str or type(end_month) is not str or start_month > end_month:
        raise ValueError("bad_request")
    months = list(_months_between(start_month + "-01", end_month + "-01"))
    out = []
    for month in months:
        first, last = month + "-01", month + "-31"  # sqlite date() comparisons are lexical-safe for ISO dates
        new = db.execute("SELECT count(*) FROM patients WHERE care_started_on IS NOT NULL "
                         "AND care_started_on>=? AND care_started_on<=?", (first, last)).fetchone()[0]
        ended = db.execute("SELECT count(*) FROM patients WHERE care_ended_on IS NOT NULL "
                           "AND care_ended_on>=? AND care_ended_on<=?", (first, last)).fetchone()[0]
        active = db.execute(
            "SELECT count(*) FROM patients WHERE care_started_on IS NOT NULL AND care_started_on<=? "
            "AND (care_ended_on IS NULL OR care_ended_on>=?)", (last, first)).fetchone()[0]
        visits = {row["kind"]: row["n"] for row in db.execute(
            "SELECT kind,count(*) AS n FROM visits WHERE visit_date>=? AND visit_date<=? AND status='done' "
            "GROUP BY kind", (first, last))}
        facility = db.execute(
            "SELECT count(*) FROM visits v WHERE v.visit_date>=? AND v.visit_date<=? AND v.status='done' "
            "AND EXISTS(SELECT 1 FROM patient_residencies r WHERE r.patient_id=v.patient_id "
            "AND r.started_on<=v.visit_date AND (r.ended_on IS NULL OR r.ended_on>=v.visit_date))",
            (first, last)).fetchone()[0]
        done_total = sum(visits.values())
        referrals = db.execute("SELECT count(*) FROM referrals WHERE referral_date>=? AND referral_date<=?",
                               (first, last)).fetchone()[0]
        by_source = {row["source_org"] or "": row["n"] for row in db.execute(
            "SELECT source_org,count(*) AS n FROM referrals WHERE referral_date>=? AND referral_date<=? "
            "GROUP BY source_org", (first, last))}
        started_rows = db.execute(
            "SELECT r.referral_id,r.referral_date,s.on_date FROM referrals r "
            "JOIN referral_stages s ON s.referral_id=r.referral_id AND s.stage='started' "
            "WHERE s.on_date>=? AND s.on_date<=?", (first, last)).fetchall()
        days = sorted((date.fromisoformat(row["on_date"]) - date.fromisoformat(row["referral_date"])).days
                      for row in started_rows)
        out.append({"month": month, "new_patients": new, "ended_patients": ended, "active_patients": active,
                    "visits_done": done_total, "visits_by_kind": visits,
                    "visits_home": done_total - facility, "visits_facility": facility,
                    "referrals_received": referrals, "referrals_by_source": by_source,
                    "started": len(started_rows),
                    "days_to_start": {"median": days[len(days) // 2] if days else None, "count": len(days)}})
    missing = db.execute("SELECT count(*) FROM patients p WHERE p.care_started_on IS NOT NULL AND NOT EXISTS"
                         "(SELECT 1 FROM referrals r WHERE r.patient_id=p.patient_id)").fetchone()[0]
    return {"months": out, "basis": "台帳の今の記録から数えた数", "missing_source": missing}
