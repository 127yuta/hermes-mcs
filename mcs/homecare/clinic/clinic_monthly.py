"""訪問診療の月の実績の投影と、合意した繰り返しからのずれの確認（#2008）。

投影は訪問の台帳をその都度読むだけで、実績用の別の台帳は持たない（予定と実績の二重台帳0）。
訂正・取消しのあとは読み直しで再計算になる。月2回などの固定の回数や算定の可否は判定しない。
ずれの確認の対象は合意した計画（有効な clinic.regular の系列）のある患者に限る。"""
import datetime

import homecare_records as records
import homecare_series
import homecare_visits as visits
from homecare_store import in_values

REGULAR = "clinic.regular"
HOUSE_CALL = "clinic.house_call"
_KINDS = (REGULAR, HOUSE_CALL)


def _rows(db, patient_ids, start, end):
    if not patient_ids:
        return []
    marks, params = in_values(sorted(patient_ids))
    return [dict(row) for row in db.execute(
        "SELECT v.visit_id,v.patient_id,v.visit_date,v.kind,v.status,v.staff_id,v.start_time,"
        "v.actual_start_time,v.actual_end_time,v.actual_end_next_day,s.name AS staff_name "
        "FROM visits v LEFT JOIN staff s ON s.staff_id=v.staff_id "
        f"WHERE v.patient_id IN ({marks}) AND v.kind IN (?,?) AND v.visit_date>=? AND v.visit_date<=? "
        "ORDER BY v.visit_date,v.start_time IS NULL,v.start_time,v.visit_id",
        (*params, *_KINDS, start, end))]


def _breakdown(rows, today):
    """One patient's rows of the month in the four buckets the office confirms: done regulars, done
    house calls, planned visits, and the unsettled — planned visits already past or without a performer."""
    out = {"done_regular": 0, "done_house_call": 0, "planned": 0, "unsettled": 0}
    for row in rows:
        if row["status"] == "done":
            out["done_regular" if row["kind"] == REGULAR else "done_house_call"] += 1
        elif row["status"] == "planned":
            if row["visit_date"] < today or row["staff_id"] is None:
                out["unsettled"] += 1
            else:
                out["planned"] += 1
    return out


def projection(db, patient_ids, year_month, *, today=None):
    """The month's clinic visits per patient: the four buckets and the rows behind each number.

    Counts are projections of the visits themselves, so a correction or a cancellation is reflected
    by reading again; the same completion replayed does not add a row and never moves the numbers."""
    if not records.calendar_month(year_month):
        raise records.InvalidFields(["month"])
    today = today or visits.site_today()
    start, end = records.month_bounds(year_month)
    rows = _rows(db, patient_ids, start, end)
    by_patient = {}
    for row in rows:
        entry = by_patient.setdefault(row["patient_id"], [])
        entry.append(row)
    out = []
    for patient_id in sorted(by_patient):
        rows = by_patient[patient_id]
        out.append({"patient_id": patient_id, "month": year_month, **_breakdown(rows, today),
                    "visits": [{"visit_id": row["visit_id"], "date": row["visit_date"], "kind": row["kind"],
                                "status": row["status"], "staff_id": row["staff_id"],
                                "staff_name": row["staff_name"] or "未定",
                                "start_time": row["start_time"], "actual_start_time": row["actual_start_time"],
                                "actual_end_time": row["actual_end_time"],
                                "actual_end_next_day": bool(row["actual_end_next_day"])}
                               for row in rows]})
    return {"month": year_month, "patients": out}


def _rule_dates(row, first, last):
    """The dates an active series rule lands on inside [first, last], minus its exception days.

    The series' own end — the agreed end_date or the day it was stopped — bounds the expansion."""
    end_limit = row["end_date"]
    if row["stopped_on"] and (not end_limit or row["stopped_on"] < end_limit):
        end_limit = row["stopped_on"]
    days = homecare_series.expand_window(row["rule"], row["weekday"], row["start_date"], end_limit, first, last)
    excluded = set(row["exceptions"])
    return [d for d in days if d not in excluded]


def _series_rows(db):
    rows = {}
    for row in db.execute(
            "SELECT * FROM visit_series WHERE kind=? AND stopped_at IS NULL ORDER BY series_id", (REGULAR,)):
        item = dict(row)
        item["exceptions"] = [r[0] for r in db.execute(
            "SELECT exception_date FROM visit_series_exceptions WHERE series_id=?", (row["series_id"],))]
        # 停止した系列は対象から外す（上の WHERE）。停止日は合意の終わりとして期望の展開を止める。
        item["stopped_on"] = ""
        rows[item["series_id"]] = item
    return list(rows.values())


def _period_of(rule, day, week_first_day):
    """The natural cadence period a date belongs to: its week for weekly rules, its month for monthly."""
    if rule == "monthly":
        return day[:7], *records.month_bounds(day[:7])
    first = records.week_start(datetime.date.fromisoformat(day), week_first_day)
    end = (datetime.date.fromisoformat(first) + datetime.timedelta(days=6)).isoformat()
    return first, first, end


def deviations(db, week_first_day, start, end, *, today=None):
    """Finished cadence periods of active regular series whose done regulars fall short of the agreed dates.

    A date slipped inside its own period still counts; only a period that fully passed can deviate, so an
    in-progress week or month never fires. The finding is a fact about the ledger, never a billing judgment.
    """
    today = today or visits.site_today()
    findings = []
    for row in _series_rows(db):
        last_day = (datetime.date.fromisoformat(today) - datetime.timedelta(days=1)).isoformat()
        days = _rule_dates(row, row["start_date"], min(end, last_day))
        periods = {}
        for day in days:
            key, first, last = _period_of(row["rule"], day, week_first_day)
            if last < today and first <= end and last >= start:
                periods[key] = (first, last)
        for key in sorted(periods):
            first, last = periods[key]
            expected = [d for d in _rule_dates(row, first, last)]
            done = [dict(r) for r in db.execute(
                "SELECT visit_id,visit_date FROM visits WHERE patient_id=? AND kind=? AND status='done' "
                "AND visit_date>=? AND visit_date<=?", (row["patient_id"], REGULAR, first, last))]
            if len(done) < len(expected):
                findings.append({
                    "rule": "clinic_monthly_visits",
                    "target_key": f"patient:{row['patient_id']}:{key}",
                    "visits": [r["visit_id"] for r in done],
                    "detail": {"patient_id": row["patient_id"], "series_id": row["series_id"],
                               "period": key, "period_from": first, "period_to": last,
                               "expected": len(expected), "done": len(done),
                               "rule": row["rule"], "rule_label": homecare_series.RULES[row["rule"]]},
                    "dependencies": [row["rule"], len(expected)],
                    "legacy_key": None})
    return findings


def patient_ids_with_activity(db, start, end):
    """Patients with any clinic visit in the window or an active regular series, for the office-wide read."""
    ids = {row[0] for row in db.execute(
        "SELECT DISTINCT patient_id FROM visits WHERE kind IN (?,?) AND visit_date>=? AND visit_date<=?",
        (*_KINDS, start, end))}
    ids.update(row[0] for row in db.execute(
        "SELECT DISTINCT patient_id FROM visit_series WHERE kind=? AND stopped_at IS NULL", (REGULAR,)))
    return sorted(ids)
