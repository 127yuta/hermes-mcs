"""Comparable completed intervals for visible appointments. Never forecast, reschedule, or use planned minutes."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median

from homecare_records import calendar_date, clock_minutes, clock_time
from homecare_store import in_values
import homecare_visits
from site_time import JST, observation_timestamp

# Descriptive history only. This is not the scheduling rules' estimate or a production forecasting threshold.
HISTORY_DAYS = 365


def _midnight(day):
    return datetime.fromisoformat(day).replace(tzinfo=JST).timestamp()


def _actual(row, before):
    start, end = row["actual_start_time"], row["actual_end_time"]
    if not start or not end:
        return None, "missing"
    tomorrow = row["actual_end_next_day"]
    if not clock_time(start) or not clock_time(end) or tomorrow not in (0, 1):
        return None, "invalid"
    finish = clock_minutes(end) + 1440 * tomorrow
    duration = finish - clock_minutes(start)
    if not 0 < duration < 1440:
        return None, "invalid"
    if _midnight(row["visit_date"]) + 60 * finish > before:
        return None, "later"
    return duration, None


def _onsite(row, before):
    start, end = map(observation_timestamp, (row["onsite_at"], row["visit_finished_at"]))
    if row["phase"] != "visit_finished" or not start or not end:
        return None, "missing"
    if datetime.fromtimestamp(start, JST).date().isoformat() != row["visit_date"]:
        return None, "date"
    if not 0 < end - start < 86400:
        return None, "invalid"
    if end > before:
        return None, "later"
    return (end - start) / 60, None


def _excluded(row, target):
    if row["status"] != "done":
        return row["status"]
    if row["phase"] == "cancelled":
        return "cancelled"
    if row["round_id"] is not None:
        return "round"
    for field in ("kind", "joined", "physician", "facility"):
        if row[field] != target[field]:
            return field
    if not calendar_date(row["visit_date"]):
        return "date"
    return None


def _summary(target, history, as_of, minimum):
    day = target["visit_date"]
    cutoff = _midnight(day) + (clock_minutes(target["start_time"]) * 60 if clock_time(target["start_time"]) else 0)
    before = min(cutoff, as_of)
    start = (datetime.fromtimestamp(before, JST).date() - timedelta(days=HISTORY_DAYS)).isoformat()
    base = {"from": start, "before": datetime.fromtimestamp(before, JST).isoformat(timespec="seconds"),
            "facility": bool(target["facility"]), "joined": bool(target["joined"]),
            "physician": bool(target["physician"])}
    if target["round_id"] is not None:
        return {**base, "status": "round"}
    excluded = Counter()
    actual, onsite = [], []
    comparable = 0
    for row in history:
        if row["visit_id"] == target["visit_id"] or not start <= row["visit_date"] <= day:
            continue
        reason = _excluded(row, target)
        if reason:
            excluded[reason] += 1
            continue
        minutes, why = _actual(row, before)
        elapsed, other = _onsite(row, before)
        if minutes is None and elapsed is None:
            excluded[why if why != "missing" else other] += 1
            continue
        comparable += 1
        if minutes is not None:
            actual.append(minutes)
        if elapsed is not None:
            onsite.append(elapsed)
    # Pick one complete series, preferring explicitly recorded visit times for equal coverage.
    source, values = ("actual", actual) if len(actual) >= len(onsite) else ("onsite", onsite)
    count = len(values)
    if comparable > count:
        excluded["other_series"] += comparable - count
    result = {**base, "source": source if count else None, "count": count,
              "excluded": dict(excluded), "status": "history" if count else "empty"}
    if minimum is not None and count < minimum:
        result["status"] = "insufficient"
    elif values:
        result.update(median=round(median(values), 2), low=round(min(values), 2), high=round(max(values), 2))
    return result


def reference(db, items, *, as_of=None, minimum=None):
    """Summarize in a single data read. The optional minimum is for evaluating synthetic cohorts."""
    if not items:
        return {}
    if as_of is None:
        as_of = homecare_visits.site_now().timestamp()
    as_of = int(as_of)
    requested = {row["visit_id"]: row for row in items}
    marks, args = in_values(requested)
    rows = db.execute(f"""
        WITH bounds AS (
          SELECT patient_id,date(min(min(visit_date),?),'-{HISTORY_DAYS} days') AS lo,max(visit_date) AS hi
          FROM visits WHERE visit_id IN ({marks}) GROUP BY patient_id
        )
        SELECT v.visit_id,v.patient_id,v.visit_date,v.start_time,v.version,v.kind,v.status,v.round_id,
               v.actual_start_time,v.actual_end_time,v.actual_end_next_day,
               e.phase,e.onsite_at,e.visit_finished_at,
               (e.accompanying IS 'yes' OR v.kind IN ('pharmacy.physician_joint','pharmacy.emergency_joint')) AS physician,
               EXISTS(SELECT 1 FROM visit_staff c WHERE c.visit_id=v.visit_id) AS joined,
               EXISTS(SELECT 1 FROM patient_residencies r WHERE r.patient_id=v.patient_id
                 AND r.started_on<=v.visit_date AND (r.ended_on IS NULL OR r.ended_on>=v.visit_date)) AS facility
        FROM bounds b CROSS JOIN visits v ON v.patient_id=b.patient_id AND v.visit_date BETWEEN b.lo AND b.hi
        LEFT JOIN pharmacy_visit_episodes e ON e.visit_id=v.visit_id AND e.patient_id=v.patient_id
        WHERE v.kind LIKE 'pharmacy.%' AND v.{homecare_visits.CARE_KIND}""",
                      (datetime.fromtimestamp(as_of, JST).date().isoformat(), *args))
    history = defaultdict(list)
    targets = {}
    for row in rows:
        history[row["patient_id"]].append(row)
        item = requested.get(row["visit_id"])
        if (item and row["status"] == "planned" and row["patient_id"] == item["patient_id"]
                and row["version"] == item["version"] and calendar_date(row["visit_date"])):
            targets[row["visit_id"]] = row
    # Multiple appointments of one patient with the same boundaries share a cohort. Each target
    # excludes just itself (one planned visit), so changing its ID does not change the distribution.
    summaries, result = {}, {}
    for key, row in targets.items():
        cohort = tuple(row[k] for k in ("patient_id", "kind", "visit_date", "start_time", "joined", "physician",
                                        "facility", "round_id"))
        if cohort not in summaries:
            summaries[cohort] = _summary(row, history[row["patient_id"]], as_of, minimum)
        result[key] = summaries[cohort].copy()
    return result
