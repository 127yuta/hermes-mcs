"""Comparable completed intervals for visible appointments. Never forecast, reschedule, or use planned minutes."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import sqlite3
from statistics import median

import homecare_carryovers
import homecare_links
from homecare_records import calendar_date, clock_minutes, clock_time
from homecare_store import in_values
import homecare_visits
import pharmacy_discharge
import pharmacy_home_observations
import pharmacy_onsite_checks
import pharmacy_onsite_sources
import pharmacy_outcomes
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
    end = datetime.fromtimestamp(before, JST).date()
    start = (end - timedelta(days=HISTORY_DAYS)).isoformat()
    through = end.isoformat()
    base = {"from": start, "before": datetime.fromtimestamp(before, JST).isoformat(timespec="seconds"),
            "facility": bool(target["facility"]), "joined": bool(target["joined"]),
            "physician": bool(target["physician"])}
    if target["round_id"] is not None:
        return {**base, "status": "round"}
    excluded = Counter()
    actual, onsite = [], []
    comparable = 0
    for row in history:
        if row["visit_id"] == target["visit_id"] or not start <= row["visit_date"] <= through:
            continue
        # A plan on the boundary day must be known to precede the cutoff. Completed visits
        # are compared by their actual intervals even when scheduled for later that day.
        if row["status"] != "done" and row["visit_date"] == through:
            if not clock_time(row["start_time"]) or _midnight(through) + clock_minutes(row["start_time"]) * 60 >= before:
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


def episode_rows(db, requested, as_of, *, visible=()):
    """Read history and any extra day-board rows together. Only historical rows enter the comparison."""
    marks, args = in_values(requested)
    progress_marks, extra = in_values(visible)
    return db.execute(f"""
        WITH bounds AS (
          SELECT patient_id,date(min(min(visit_date),?),'-{HISTORY_DAYS} days') AS lo,max(visit_date) AS hi
          FROM visits WHERE visit_id IN ({marks}) GROUP BY patient_id
        ), history AS (
          SELECT v.visit_id FROM bounds b CROSS JOIN visits v
          ON v.patient_id=b.patient_id AND v.visit_date BETWEEN b.lo AND b.hi
          WHERE v.kind LIKE 'pharmacy.%' AND v.{homecare_visits.CARE_KIND}
        ), selected AS (
          SELECT visit_id,1 AS historical FROM history
          UNION ALL
          SELECT visit_id,0 FROM visits WHERE visit_id IN ({progress_marks})
              AND visit_id NOT IN (SELECT visit_id FROM history)
        )
        SELECT selected.historical,v.visit_id,v.patient_id,v.visit_date,v.start_time,v.version,v.kind,v.status,v.round_id,
               v.actual_start_time,v.actual_end_time,v.actual_end_next_day,
               e.episode_id,e.version AS episode_version,e.phase,e.departed_at,e.onsite_at,e.visit_finished_at,
               (e.accompanying IS 'yes' OR v.kind IN ('pharmacy.physician_joint','pharmacy.emergency_joint')) AS physician,
               EXISTS(SELECT 1 FROM visit_staff c WHERE c.visit_id=v.visit_id) AS joined,
               EXISTS(SELECT 1 FROM patient_residencies r WHERE r.patient_id=v.patient_id
                 AND r.started_on<=v.visit_date AND (r.ended_on IS NULL OR r.ended_on>=v.visit_date)) AS facility
        FROM selected CROSS JOIN visits v ON v.visit_id=selected.visit_id
        LEFT JOIN pharmacy_visit_episodes e ON e.visit_id=v.visit_id AND e.patient_id=v.patient_id""",
        (datetime.fromtimestamp(as_of, JST).date().isoformat(), *args, *extra))


def reference(db, items, *, as_of=None, minimum=None, rows=None):
    """Summarize in a single data read. The optional minimum is for evaluating synthetic cohorts."""
    if not items:
        return {}
    if as_of is None:
        as_of = homecare_visits.site_now().timestamp()
    as_of = int(as_of)
    requested = {row["visit_id"]: row for row in items}
    if rows is None:
        rows = episode_rows(db, requested, as_of)
    history = defaultdict(list)
    targets = {}
    for row in rows:
        if not row["historical"]:
            continue
        history[row["patient_id"]].append(row)
        item = requested.get(row["visit_id"])
        if (item and row["status"] == "planned" and row["patient_id"] == item["patient_id"]
                and row["version"] == item["version"] and calendar_date(row["visit_date"])):
            targets[row["visit_id"]] = row
    # Multiple appointments of one patient with the same boundaries share a cohort. Each target
    # starts on or after the cutoff and cannot change the distribution.
    summaries, result = {}, {}
    for key, row in targets.items():
        cohort = tuple(row[k] for k in ("patient_id", "kind", "visit_date", "start_time", "joined", "physician",
                                        "facility", "round_id"))
        if cohort not in summaries:
            summaries[cohort] = _summary(row, history[row["patient_id"]], as_of, minimum)
        result[key] = summaries[cohort].copy()
    return result


def _reviews(db, rows):
    """Batch the same live uses as the onsite list. Never read the original text into the schedule."""
    patients = {r["patient_id"] for r in rows if r["source_kind"] in ("carryover", "outcome")}
    linked, dated = defaultdict(list), {}
    if not patients:
        return linked, dated
    clause, args = homecare_links.patients_clause(patients, "i.patient_id")
    handovers = {int(r["source_id"]) for r in rows if r["source_kind"] == "carryover" and r["visit_id"]}
    uses = {int(r["source_id"]) for r in rows if r["source_kind"] == "outcome"}
    for event in db.execute(f"""
        WITH proposals AS ({pharmacy_outcomes._PROPOSAL_ROWS}{clause} AND i.status!='rejected'),
             {pharmacy_outcomes._PENDING}
        SELECT patient_id,carryover_id,outcome_id,version,inquiry_id,prescription_id,position,kind,use_id,review_on
        FROM reviewable WHERE carryover_id IN (SELECT value FROM json_each(?))
           OR (review_on!='' AND outcome_id IN (SELECT value FROM json_each(?)))
        ORDER BY inquiry_id DESC,outcome_id""", (*args, json.dumps(sorted(handovers)), json.dumps(sorted(uses)))):
        if event["carryover_id"]:
            linked[event["patient_id"], event["carryover_id"]].append(dict(event, reply=None))
        if event["review_on"]:
            dated[event["patient_id"], str(event["outcome_id"]), str(event["version"])] = event["review_on"]
    return linked, dated


def _present_handovers(choices, visit, linked):
    row = next(iter(choices.values()))
    if not row["visit_id"]:
        return
    order = "earlier" if homecare_carryovers.earlier_visit(row, visit) else "unknown"
    version = pharmacy_onsite_sources.carryover_version(row["origin_version"], row["version"],
        row["mark_id"] or 0, row["marks"] + 1, order, row["recheck"])
    ident = int(row["source_id"])
    question = pharmacy_onsite_sources._question("carryover", ident, version, "", "", "",
        from_version=row["origin_version"], order=order, _recheck_id=row["epoch"] or 0,
        latest_mark=row["mark_id"] or 0, mark_version=row["marks"] + 1, recheck=bool(row["recheck"]),
        reviews=linked.get((row["patient_id"], ident), []))
    questions = {question["key"]: question}
    pharmacy_onsite_sources._split_scopes(questions, {str(ident): question})
    inherited = pharmacy_onsite_sources.task_decisions(questions, choices, visit)
    for key, item in questions.items():
        choice = choices.get(key) or choices.get(item.get("legacy_key")) or inherited.get(key)
        if choice and choice["present"]:
            yield key, choice, item.get("multiple") and order == "earlier" and choice["action"] == "plan"


def _present(db, visits, actor, observations):
    """Only an assigned, authenticated reader can distinguish no instruction from unavailable."""
    marks, args = in_values(visits)
    rows = db.execute(f"""
        SELECT v.visit_id AS target_id,v.patient_id,v.version,v.visit_date AS target_day,
               c.source_kind,c.source_id,c.source_version,c.scope_key,c.visit_version,c.check_id,c.actor,
               c.action,c.methods,CASE WHEN c.source_kind='carryover' THEN c.reason END AS reason,
               c.action!='checked' AND EXISTS (SELECT 1 FROM json_each(c.methods) WHERE value='present') AS present,
               CASE WHEN c.source_kind='state' THEN (
                   SELECT r.decision FROM pharmacy_state_reviews r
                   WHERE r.patient_id=c.patient_id AND r.subject_key=c.source_id AND r.kind IN ('review','resolve')
                   ORDER BY r.review_id DESC LIMIT 1) END AS resolution,
               (SELECT max(a.mark_id) FROM visit_carryover_marks a JOIN visit_carryover_rechecks r USING(mark_id)
                WHERE a.carryover_id=h.carryover_id AND a.action!='carried'
                  AND NOT EXISTS (SELECT 1 FROM pharmacy_onsite_mark_checks t WHERE t.mark_id=a.mark_id)) AS epoch,
               f.version AS origin_version,f.visit_id,f.visit_date,f.status,f.actual_start_time,
               f.actual_end_time,f.actual_end_next_day,
               m.mark_id,m.recheck,
               (SELECT count(*) FROM visit_carryover_marks a WHERE a.carryover_id=h.carryover_id) AS marks
        FROM visits v LEFT JOIN pharmacy_onsite_checks c
          ON v.visit_id=c.visit_id AND v.patient_id=c.patient_id AND v.staff_id=c.actor
          AND (v.version=c.visit_version OR (c.source_kind IN ('carryover','outcome','state') AND {pharmacy_onsite_checks._SAME_VISIT}))
          AND NOT EXISTS (SELECT 1 FROM pharmacy_onsite_checks n WHERE n.visit_id=c.visit_id
                          AND n.scope_key=c.scope_key AND n.version>c.version)
        LEFT JOIN visit_carryovers h ON c.source_kind='carryover' AND h.carryover_id=c.source_id
          AND h.patient_id=c.patient_id AND NOT EXISTS (
              SELECT 1 FROM visit_carryover_results a WHERE a.carryover_id=h.carryover_id
                AND a.action IN ('checked','withdrawn'))
        LEFT JOIN visits f ON f.visit_id=h.from_visit_id AND f.patient_id=v.patient_id AND f.status!='cancelled'
          AND f.visit_id!=v.visit_id AND f.visit_date<=v.visit_date
        LEFT JOIN visit_carryover_results m ON m.mark_id=(
            SELECT max(a.mark_id) FROM visit_carryover_marks a WHERE a.carryover_id=h.carryover_id)
        WHERE v.visit_id IN ({marks}) AND v.status='planned' AND v.staff_id=?""", (*args, actor)).fetchall()
    # Include newer remote/self choices: a paperwork-only touch changes a single handover's key.
    linked, dated = _reviews(db, [r for r in rows if r["present"]])
    handovers = defaultdict(dict)
    result = {}
    for row in rows:
        key = row["target_id"]
        visit = visits[key]
        if visit["version"] != row["version"] or visit["patient_id"] != row["patient_id"]:
            continue
        result.setdefault(key, False)
        if row["source_kind"] == "carryover":
            # The SQL above proves every version increment. A planned visit cannot have a first completion.
            handovers[key, row["source_id"]][row["scope_key"]] = dict(row, task_only=True, current_visit=True)
            continue
        if not row["present"]:
            continue
        if row["source_kind"] == "state":
            # Support keys bind to a publication and may already have disappeared. Only the visit
            # detail reads the publication. A matching final recheck can be ruled out locally.
            if row["resolution"] in (None, "unresolved") and not result[key]:
                result[key] = None
            continue
        if row["source_kind"] == "observation":
            if (row["patient_id"], row["source_id"], row["source_version"]) not in observations[row["target_day"]]:
                continue
        if row["source_kind"] == "outcome":
            day = dated.get((row["patient_id"], row["source_id"], row["source_version"]))
            if not day or day > row["target_day"]:
                continue
        result[key] = True
    plans = {}
    for (key, _), choices in handovers.items():
        if not any(r["present"] for r in choices.values()):
            continue
        for scope, choice, check_prior in _present_handovers(choices, visits[key], linked):
            if check_prior:
                plans[key, scope] = choice
            else:
                result[key] = True
    targets = ((visits[key], scope) for key, scope in plans)
    prior = pharmacy_onsite_checks.previous_scopes(db, targets, plans_only=True)
    for (key, scope), plan in plans.items():
        old = prior.get((key, scope))
        if not old or not pharmacy_onsite_checks.covers_plan(plan, old, visits[key]):
            result[key] = True
    return result


def work(db, appointments, *, ctx=None):
    """Read only the visible patients. A missing source is distinct from an observed zero."""
    by_day = defaultdict(set)
    for visit in appointments.values():
        by_day[visit["visit_date"]].add(visit["patient_id"])
    observations = defaultdict(set)
    try:
        pending = {day: pharmacy_home_observations.pending_counts(db, ids, day=day, current=observations[day])
                   for day, ids in by_day.items()}
    except sqlite3.OperationalError:
        pending = {}
    try:
        discharge = pharmacy_discharge.counts_many(db, set().union(*by_day.values()))
    except sqlite3.OperationalError:
        discharge = {}
    presence = {}
    try:
        actor = pharmacy_onsite_checks.reader(db, ctx) if ctx is not None else None
    except ValueError:
        actor = None
    except sqlite3.OperationalError:
        actor = (ctx.actor_context or {}).get("staff_id")
    else:
        if actor is not None and pending:
            try:
                presence = _present(db, appointments, actor, observations)
            except sqlite3.OperationalError:
                pass
    result = {}
    for key, visit in appointments.items():
        day, pid = visit["visit_date"], visit["patient_id"]
        result[key] = {"initial": visit["kind"] == "pharmacy.transition_initial",
                       "physical": pending[day].get(pid, 0) if day in pending else None,
                       "discharge": discharge.get(pid, {}).get("pending"),
                       "present": presence.get(key)}
        if key in presence and presence[key] is None:
            result[key]["verify_presence"] = True
        if verify := discharge.get(pid, {}).get("verify_posts"):
            result[key]["verify_posts"] = verify
        failed = [name for name in ("physical", "discharge") if result[key][name] is None]
        if actor is not None and visit["staff_id"] == actor and key not in presence:
            failed.append("present")
        if failed:
            result[key]["failed"] = failed
    return result
