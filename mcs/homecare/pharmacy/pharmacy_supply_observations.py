"""訪問で確かめた残りの日数（処方元ごと）と、そこから数えた見込み日（#638）。

残りの日数は同じ訪問・処方元で1件だけ持ち、保存し直すと置き換える。過去の実測は足し合わせない。
見込み日を数えるのは、実施済みの訪問で薬剤師が確かめた最新の1件だけ。結果は計算した見込み日を書き換えず、
薬剤師が pharmacy_supply の補正で確定するまで、お知らせ・一覧・カレンダー・ルート提案には渡さない。
実際に受け取った量は分からないため、処方の日数で数える。"""
from __future__ import annotations

from collections import Counter
import datetime
import time

from homecare_records import (InvalidFields, get, record_id, require_actor, require_same_version,
                              unknown_fields)
from homecare_store import audit, transaction
import pharmacy_directions
import pharmacy_expected as expected
from pharmacy_receipts import active_prescription, active_visit
from pharmacy_sources import group_key, key_of
from pharmacy_staff import require_pharmacist

COVERS = ("previous", "all")
MAX_DAYS = 365
FIELDS = ("patient_id", "visit_id", "basis_prescription_id", "remaining_days", "includes_visit_day", "covers")


def _row(db, observation_id):
    return dict(db.execute("SELECT * FROM pharmacy_supply_observations WHERE observation_id=?",
                           (observation_id,)).fetchone())


def _held(db, visit_id, key, basis_id):
    """This visit's row of the same live source. After a source merge the one on this basis comes first."""
    rows = []
    for row in db.execute(
            "SELECT o.*,p.institution,p.department,COALESCE(s.merged_into,p.source_id) AS live_source "
            "FROM pharmacy_supply_observations o "
            "JOIN pharmacy_prescriptions p ON p.prescription_id=o.basis_prescription_id "
            "LEFT JOIN pharmacy_rx_sources s ON s.source_id=p.source_id WHERE o.visit_id=?", (visit_id,)):
        if group_key(row["live_source"], row["institution"], row["department"]) == key:
            rows.append(row)
    found = max(rows, key=lambda row: (row["basis_prescription_id"] == basis_id, row["observation_id"]), default=None)
    return _row(db, found["observation_id"]) if found else None


def _clean(values, confirm):
    bad = unknown_fields(values, FIELDS)
    days, includes, covers = (values.get(key) for key in FIELDS[3:])
    if days is None:
        bad += [key for key, value in (("includes_visit_day", includes), ("covers", covers)) if value is not None]
        if confirm:
            bad.append("remaining_days")
    else:
        if type(days) is not int or not 0 <= days <= MAX_DAYS:
            bad.append("remaining_days")
        if type(includes) is not bool:
            bad.append("includes_visit_day")
        if covers not in COVERS:
            bad.append("covers")
    if bad:
        raise InvalidFields(bad)
    return {"remaining_days": days, "includes_visit_day": None if includes is None else int(includes), "covers": covers}


def save_tx(db, body, *, actor, registry):
    """Save one source's remaining days at one visit, planned or done. Anyone may record; ``confirm`` is a
    pharmacist's own act, and saving again without it leaves the new count unconfirmed."""
    if not db.in_transaction:
        raise RuntimeError("supply observation outside transaction")
    require_actor(db, actor)
    values, confirm = body.get("values"), body.get("confirm", False)
    if (not isinstance(values, dict) or type(confirm) is not bool
            or unknown_fields(body, ("actor", "values", "expected_version", "expected_basis_version", "confirm"))):
        raise InvalidFields(["values"])
    if confirm:
        require_pharmacist(db, actor, registry)
    patient = record_id(values.get("patient_id"))
    get(db, "patient", patient)
    fields = _clean(values, confirm)
    visit = active_visit(db, patient, record_id(values.get("visit_id")))
    basis = active_prescription(db, patient, values.get("basis_prescription_id"))
    require_same_version(basis, body.get("expected_basis_version"))
    ident, source_id = basis["prescription_id"], key_of(db, basis)
    key = group_key(source_id, basis["institution"], basis.get("department"))
    # Only the source's newest prescription can carry a count that is read later, as with a correction.
    series = expected.series_many(db, [patient])[patient].get(key)
    if not series or series[-1]["prescription_id"] != ident:
        raise InvalidFields(["basis_prescription_id"])
    before = _held(db, visit, key, ident)
    require_same_version(before or {"version": 0}, body.get("expected_version"))
    now = time.time()
    # Confirming an unchanged count adds the pharmacist and keeps who counted it.
    count = {**fields, "basis_prescription_id": ident}
    kept = confirm and before and all(before[name] == value for name, value in count.items())
    fields.update(basis_prescription_id=ident, basis_version=basis["version"], source_id=source_id,
                  recorded_by=before["recorded_by"] if kept else actor,
                  confirmed_by=actor if confirm else None, confirmed_at=now if confirm else None, updated_at=now)
    if before:
        saved = before["observation_id"]
        db.execute(f"UPDATE pharmacy_supply_observations SET {','.join(f'{name}=?' for name in fields)},version=version+1 "
                   "WHERE observation_id=?", (*fields.values(), saved))
    else:
        fields.update(patient_id=patient, visit_id=visit, created_at=now)
        saved = db.execute(f"INSERT INTO pharmacy_supply_observations({','.join(fields)}) "
                           f"VALUES({','.join('?' * len(fields))})", tuple(fields.values())).lastrowid
    after = _row(db, saved)
    audit(db, actor, "pharmacy.supply-observation.save", saved, before, after)
    return after


def save(db, body, *, actor, registry):
    with transaction(db):
        return save_tx(db, body, actor=actor, registry=registry)


def done_many(db, patient_ids):
    """Every count taken at a done visit, for all the patients in one read. ``reading`` chooses among them."""
    ids = sorted({int(patient_id) for patient_id in patient_ids})
    out = {}
    if ids:
        for row in db.execute(
                "SELECT o.*,v.visit_date,COALESCE(NULLIF(v.actual_start_time,''),NULLIF(v.start_time,'')) AS visit_time "
                "FROM pharmacy_supply_observations o JOIN visits v ON v.visit_id=o.visit_id "
                f"WHERE o.patient_id IN ({','.join('?' * len(ids))}) AND v.status='done' "
                "AND o.remaining_days IS NOT NULL", ids):
            out.setdefault(row["patient_id"], []).append(dict(row))
    return out


def _latest(rows):
    """The last visit; on one day the later start, or the later entry when a start time is missing."""
    if not rows:
        return None
    day = max(row["visit_date"] for row in rows)
    rows = [row for row in rows if row["visit_date"] == day]
    timed = all(row["visit_time"] for row in rows)
    return max(rows, key=lambda row: (row["visit_time"] if timed else "", row["observation_id"]))


def _countable(lines, issued_on):
    """The daily lines with an entered start, how many lines of each kind cannot be counted, and the skipped lines
    the calculation still has an end for, as the start and end that give their earliest possible runout.

    None instead of the lines when one of them makes its whole prescription uncountable."""
    counted, skipped, uncertain = [], Counter(), []
    for line in lines:
        period = expected.supply_period(line, issued_on)
        if period["mark"] == "point":
            skipped["not_daily"] += 1
        elif period["mark"] == "unknown" or period.get("mixed_schedule_first_end"):
            skipped[period.get("reason", "schedule_uncertain")] += 1
            if end := period.get("mixed_schedule_first_end") or period.get("recorded_end"):
                uncertain.append((end, end))
        elif period.get("non_daily") or any(pharmacy_directions.spacing(line)):
            skipped["spacing"] += 1
            uncertain.append((period["end"], period["end"]))
        elif period.get("start_substituted"):
            skipped["no_start"] += 1
            # An entered end stays where it is however late the course starts; days run on from the issue day at the earliest.
            earliest = period["end"] if period["derivation"] == "entered_end" else datetime.date.fromisoformat(period["start"])
            uncertain.append((earliest, period["end"]))
        else:
            counted.append((datetime.date.fromisoformat(period["start"]), period["end"]))
    return None if expected.WHOLE_UNKNOWN & skipped.keys() else counted, dict(skipped), uncertain


def _dates(observation, counted, uncertain):
    """``next`` and ``runout`` after the remaining days, by the same longest and shortest rule as the calculation.

    The remainder is used first: a course that would start meanwhile starts the day after it ends. When
    everything at hand was counted, the prescribed days are already in it and are not added again.
    ``runout`` is None when a line that could not be counted may run out before the counted ones: leaving a line
    out can only make the first runout later. It can only make ``next`` earlier, so that date stays."""
    left_until = (datetime.date.fromisoformat(observation["visit_date"])
                  + datetime.timedelta(days=observation["remaining_days"] + (not observation["includes_visit_day"])))
    if observation["covers"] == "all":
        return {"next": left_until.isoformat(), "runout": left_until.isoformat()}
    after, earliest = ([end + max(datetime.timedelta(0), left_until - start) + datetime.timedelta(days=1)
                        for start, end in lines] for lines in (counted, uncertain))
    runout = min(after)
    return {"next": max(after).isoformat(),
            "runout": None if any(day < runout for day in earliest) else runout.isoformat()}


def reading(prescriptions, observations):
    """One source's forecast from its remaining days, or {} without a usable count.

    ``prescriptions`` is that source's series, oldest first. A count stays with the prescription it was entered
    for, so a newer one ends it. ``observed`` is the latest confirmed count, ``waiting`` a later unconfirmed one."""
    newest = prescriptions[-1]
    usable = [row for row in observations if row["basis_prescription_id"] == newest["prescription_id"]
              and row["visit_date"] >= newest["issued_on"]]
    confirmed = _latest([row for row in usable if row["confirmed_by"] is not None])
    latest = _latest(usable)
    out = {}
    if confirmed:
        issued = newest["issued_on"]
        lines = [line for row in prescriptions if row["issued_on"] == issued for line in row["lines"]]
        counted, skipped, uncertain = _countable(lines, issued)
        dates = None
        if counted:
            try:
                dates = _dates(confirmed, counted, uncertain)
            except OverflowError:
                skipped = {**skipped, "out_of_range": len(counted)}
        out["observed"] = {**_shown(confirmed), "derivation": "remaining", "dates": dates, "skipped": skipped,
                           "over_days": _over(confirmed["remaining_days"], counted)}
    if latest and latest["confirmed_by"] is None:
        out["waiting"] = _shown(latest)
    return out


def _shown(row):
    return {**{key: row[key] for key in ("observation_id", "version", "visit_id", "visit_date", "remaining_days", "covers")},
            "includes_visit_day": bool(row["includes_visit_day"])}


def _longest(counted):
    return max(((end - start).days + 1 for start, end in counted or ()), default=None)


def _over(days, counted):
    longest = _longest(counted)
    return longest is not None and days > longest


def of_visit(db, patient_id, visit_id):
    """Each source issued by the visit day, with the count this visit holds for it."""
    day = db.execute("SELECT visit_date FROM visits WHERE visit_id=? AND patient_id=?",
                     (visit_id, patient_id)).fetchone()
    if day is None:
        raise ValueError("not_found")
    out = []
    for key, rows in sorted(expected.series_many(db, [patient_id])[patient_id].items()):
        newest = rows[-1]
        if newest["issued_on"] > day["visit_date"]:
            continue
        counted, skipped, _uncertain = _countable([line for row in rows if row["issued_on"] == newest["issued_on"]
                                                   for line in row["lines"]], newest["issued_on"])
        out.append({**{field: newest[field] for field in
                       ("prescription_id", "version", "issued_on", "institution", "department")},
                    "countable": bool(counted), "skipped": skipped, "longest_days": _longest(counted),
                    "observation": _held(db, visit_id, key, newest["prescription_id"])})
    return out
