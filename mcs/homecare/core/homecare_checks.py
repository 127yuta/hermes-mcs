"""期間をまとめて確かめる予定チェック: 重なり・入れ忘れ・回数の超過を規則ごとに並べる（#646）。

#441 の警告と同じ読取り（稼働・不在・訪問以外の予定）を使い、1件のときの警告と期間のときの一覧で判定を
2か所に分けない。判定できない予定（時刻の決まっていないもの）は該当なしに入れず、件数を別に出す。
「このままでよい」は規則と対象の指紋つきで記録し、対象が変われば再び出る。"""
import datetime
from collections import Counter
import itertools
import re
import time

import homecare_availability as availability
import homecare_duty
import homecare_check_results
import homecare_contacts
import homecare_counting
import homecare_facilities as facilities
import homecare_preferences as preferences
import homecare_records as records
import homecare_series as series
import homecare_shifts
import homecare_schedule as schedule
import homecare_store
import homecare_visits
import homecare_workflows

_RULE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_TARGET = re.compile(r"[a-z][a-z_-]{0,31}(:[A-Za-z0-9_.-]{1,32}){1,3}")
_PRINT = re.compile(r"([0-9a-f]{16})?")


def _load(db, start, end):
    """The period's visits once per person: under its own staff member, then under each who goes along."""
    rows = db.execute(
        "SELECT v.visit_id,v.patient_id,v.staff_id,v.kind,v.visit_date,v.start_time,v.status,v.version,v.created_at,v.round_id,v.planned_minutes,"
        "v.companion,p.name AS patient_name,s.name AS staff_name,r.facility_id "
        f"FROM {homecare_visits.STAFF_VISITS} v JOIN patients p USING(patient_id) "
        "LEFT JOIN patient_residencies r ON r.patient_id=v.patient_id AND " + facilities.RESIDENT_ON_VISIT + " "
        "LEFT JOIN staff s USING(staff_id) WHERE visit_date>=? AND visit_date<=? AND v.status IN ('planned','done') "
        "ORDER BY visit_date,start_time,visit_id,v.companion,v.staff_id", (start, end))
    return [dict(row) for row in rows]


def _finding(out, rule, target_key, rows, detail, *, dependencies=None, legacy_key=None):
    out.append({"rule": rule, "target_key": target_key, "visits": [row["visit_id"] for row in rows],
                "detail": detail, "dependencies": dependencies, "legacy_key": legacy_key})


def _staff_overlaps(findings, timed, rules):
    """Find overlaps and return the same grouped stops for event and conference checks."""
    by_staff = {}
    for row in timed:
        if row["staff_id"] is not None:
            by_staff.setdefault(row["staff_id"], []).append(row)
    stops = []
    for staff_id, rows in sorted(by_staff.items()):
        # Group residents within a day, but compare adjacent stops on one timeline.
        # _load orders by date, time and visit id.
        groups = []
        end = 0
        for day, daily in itertools.groupby(rows, key=lambda row: row["visit_date"]):
            offset = datetime.date.fromisoformat(day).toordinal() * 1440
            for minute, finish, stop in schedule.timed_stops(daily, rules):
                stops.append((minute, finish, stop))
                if offset + minute >= end:
                    groups.append([])
                groups[-1].append(stop)
                end = max(end, offset + finish)
        for cluster in groups:
            if len(cluster) < 2:
                continue
            group = sorted((row for stop in cluster for row in stop), key=lambda r: (r["visit_date"], r["start_time"], r["visit_id"]))
            day = group[0]["visit_date"]
            key = f"staff:{staff_id}:{day}"
            _finding(findings, "staff_time_overlap", f"{key}:{group[0]['visit_id']}", group,
                     {"staff_id": staff_id, "date": day}, legacy_key=key)
    return stops


def _untimed_stops(visits):
    """Assigned visits without a start time, grouped like the timed stops of a round or a facility."""
    stops = {}
    for row in visits:
        if not row["start_time"] and row["staff_id"] is not None:
            key = row["staff_id"], row["visit_date"], schedule.stop_key(row, row["facility_id"])
            stops.setdefault(key, []).append(row)
    return stops.values()


def _commitment_times(rows, field, day):
    times = {"times": [[row["start_time"], row["end_time"]] for row in rows]}
    if any(row[field] != day for row in rows):
        times["dates"] = [row[field] for row in rows]
    return times


def _next_day(day):
    date = datetime.date.fromisoformat(day)
    return (date + datetime.timedelta(days=1)).isoformat() if date < datetime.date.max else day


def _prefetch_commitments(db, staff_ids, start, end):
    """Batch-read staff events and meetings across [start, end + 1 day] so overnight stops stay exact."""
    ids = sorted(staff_ids)
    if not ids:
        return {}, {}
    through = _next_day(end)
    marks, params = homecare_store.in_values(ids)
    events = {}
    for row in db.execute(
            f"SELECT * FROM staff_events WHERE staff_id IN ({marks}) AND event_date BETWEEN ? AND ? "
            "ORDER BY all_day DESC,start_time,event_id", (*params, start, through)):
        item = dict(row)
        events.setdefault((item["staff_id"], item["event_date"]), []).append(item)
    meetings = {}
    for row in db.execute(
            "SELECT ms.staff_id AS _staff_id, m.* FROM patient_meetings m "
            "JOIN patient_meeting_staff ms ON ms.meeting_id=m.meeting_id "
            f"WHERE ms.staff_id IN ({marks}) AND m.meeting_date BETWEEN ? AND ?",
            (*params, start, through)):
        item = dict(row)
        staff_id = item.pop("_staff_id")
        meetings.setdefault((staff_id, item["meeting_date"]), []).append(item)
    return events, meetings


def _prefetch_absences(db, patient_ids, start, end):
    """Batch-read patient absences overlapping [start, end], preserving table scan order per patient."""
    ids = sorted(patient_ids)
    if not ids:
        return {}
    marks, params = homecare_store.in_values(ids)
    absences = {}
    for row in db.execute(
            f"SELECT patient_id,absence_id,kind,version,started_on,coalesce(ended_on,'9999-12-31') AS ended_on "
            f"FROM patient_absences WHERE patient_id IN ({marks}) AND started_on<=? "
            "AND coalesce(ended_on,'9999-12-31')>=?", (*params, end, start)):
        absences.setdefault(row["patient_id"], []).append(dict(row))
    return absences


def _planned_counts(visits):
    """Count planned stops per (staff_id, visit_date) across all patients, matching availability.planned_count."""
    solo = Counter()
    rounds = {}
    for row in visits:
        staff_id = row["staff_id"]
        if staff_id is None:
            continue
        key = (staff_id, row["visit_date"])
        if row["round_id"] is None:
            solo[key] += 1
        else:
            rounds.setdefault(key, set()).add(row["round_id"])
    counts = dict(solo)
    for key, round_ids in rounds.items():
        counts[key] = counts.get(key, 0) + len(round_ids)
    return counts


def _stop_findings(db, registry, stop, findings, patient_ids, window=None, *,
                   events_by_staff_day=None, meetings_by_staff_day=None):
    """One conflict per stop, with the versions of every member bound to the acknowledgement.

    ``window`` is the stop's (begin, finish) in minutes, or None while its start time is undecided."""
    row = next((v for v in stop if patient_ids is None or v["patient_id"] in patient_ids), None)
    if not row:
        return
    visit_id, staff, day = row["visit_id"], row["staff_id"], row["visit_date"]
    slot, target = {"visit_id": visit_id}, visit_id
    if row["companion"]:
        # The same visit can collide with the plans of each who goes, so theirs is a finding of its own.
        slot["staff_id"], target = staff, f"{visit_id}:{staff}"
    if window:
        slot["stop_window"] = list(window)
        start, minutes = row["start_time"], window[1] - window[0]
    else:
        start, minutes = "00:00", 24 * 60
    conflicts = schedule.visit_conflicts(db, registry, staff, day, start, minutes,
                                         events_by_staff_day=events_by_staff_day)
    meetings = schedule.meeting_conflicts(db, staff, day, start, minutes,
                                          meetings_by_staff_day=meetings_by_staff_day)
    if not window:
        # Only a commitment that fills the day certainly collides with a visit whose time is open;
        # the schedule already lets a meeting without both times take the whole day.
        conflicts = [c for c in conflicts if c["all_day"]]
        meetings = [m for m in meetings if not (m["start_time"] and m["end_time"])]
    if conflicts:
        _finding(findings, "staff_event_overlap", f"event:{target}", stop,
                 {**slot, "events": [c["event_id"] for c in conflicts], **_commitment_times(conflicts, "event_date", day)},
                 dependencies=[(c["event_id"], c["version"]) for c in conflicts])
    if meetings:
        _finding(findings, "staff_meeting_overlap", f"meeting:{target}", stop,
                 {**slot, **_commitment_times(meetings, "meeting_date", day),
                  "travel": [[m["travel_before"], m["travel_after"]] for m in meetings]},
                 dependencies=[(m["meeting_id"], m["version"]) for m in meetings])


def _patient_duplicates(findings, visits):
    by_patient_day = {}
    for row in visits:
        by_patient_day.setdefault((row["patient_id"], row["visit_date"]), []).append(row)
    for (patient_id, day), rows in sorted(by_patient_day.items()):
        types = Counter(row["kind"] for row in rows)
        dup = [row for row in rows if types[row["kind"]] > 1]
        if dup:
            _finding(findings, "patient_same_day", f"patient:{patient_id}:{day}", dup,
                     {"patient_id": patient_id, "date": day})


def _visit_findings(db, row, findings, *, absences_by_patient=None, staff_availabilities=None,
                    planned_counts=None, prefs_by_patient=None):
    pid, day, visit_id = row["patient_id"], row["visit_date"], row["visit_id"]
    if absences_by_patient is None:
        absence_row = db.execute(
            "SELECT absence_id,kind,version FROM patient_absences WHERE patient_id=? AND started_on<=? "
            "AND coalesce(ended_on,'9999-12-31')>=?", (pid, day, day)).fetchone()
        absence = dict(absence_row) if absence_row else None
    else:
        absence = next(({"absence_id": a["absence_id"], "kind": a["kind"], "version": a["version"]}
                        for a in absences_by_patient.get(pid, ()) if a["started_on"] <= day <= a["ended_on"]), None)
    if absence:
        _finding(findings, "during_absence", f"absence:{visit_id}", [row],
                 {"patient_id": pid, "date": day, "kind": absence["kind"]}, dependencies=absence)

    staff_id = row["staff_id"]
    if staff_id is None:
        _finding(findings, "unassigned", f"unassigned:{visit_id}", [row], {"visit_id": visit_id, "date": day})

    staff_avail = None
    if staff_availabilities is not None and staff_id is not None:
        staff_avail = staff_availabilities.get(staff_id) or {"staff_id": staff_id, **availability.DEFAULTS, "version": 0}
    day_count = planned_counts.get((staff_id, day), 0) if planned_counts is not None and staff_id is not None else None
    avail_warnings = availability.warnings_for_visit(
        db, row, staff_availability=staff_avail, day_planned_count=day_count)
    if prefs_by_patient is None:
        pref_warnings = preferences.warnings_for_visit(db, row)
    else:
        pref = prefs_by_patient.get(pid)
        pref_warnings = preferences.warnings_for_visit(db, row, preference=pref)

    for warning in avail_warnings + pref_warnings:
        code = warning["code"]
        detail = {"visit_id": visit_id, **{k: v for k, v in warning.items() if k != "code"}}
        if "preferred" in code:
            source = preferences.of_patient(db, pid) if prefs_by_patient is None else prefs_by_patient[pid]
        else:
            source = availability.of_staff(db, staff_id) if staff_avail is None else staff_avail
        _finding(findings, f"availability_{code}", f"availability:{visit_id}:{code}", [row], detail,
                 dependencies=[source["version"], detail.get("count"), detail.get("target")])


def _series_in_period(row, start, end):
    return not (homecare_visits.is_errand(row["kind"]) or row.get("stopped_at")
                or row["start_date"] > end or row["end_date"] and row["end_date"] < start)


def _without_plans(db, start, end, visits, findings, patient_ids):
    # Do not suggest a missing visit if an active series already covers this exact period.
    horizon = (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days
    # An errand such as a collection is not a planned visit, whether booked once or as a series.
    have_visit = {row["patient_id"] for row in visits if not homecare_visits.is_errand(row["kind"])}
    targets = [dict(patient) for patient in db.execute(
        "SELECT patient_id,name,version FROM patients WHERE status='active' ORDER BY patient_id")
        if patient["patient_id"] not in have_visit and (patient_ids is None or patient["patient_id"] in patient_ids)]
    if not targets:
        return
    series_by_patient = series.of_patients(db, [p["patient_id"] for p in targets])
    candidates = [row for patient in targets
                  for row in series_by_patient.get(patient["patient_id"], ())
                  if _series_in_period(row, start, end)]
    excluded_by_series = series.excluded_dates_for(db, candidates, start)
    for patient in targets:
        pid = patient["patient_id"]
        blocked = []
        for row in series_by_patient.get(pid, ()):
            if not _series_in_period(row, start, end):
                continue
            days = series.pending_dates(db, row, start, horizon_days=horizon, series_id=row["series_id"],
                                        excluded=excluded_by_series[row["series_id"]])
            pending = [day for day in days if day <= end]
            if not pending:
                continue
            if row["staff_active"]:
                break
            blocked.append((row["series_id"], row["staff_id"], pending))
        else:
            _finding(findings, "no_visits_in_period", f"no-visit:{pid}:{start}:{end}", [],
                     {"patient_id": pid, "patient_name": patient["name"]},
                     dependencies=[pid, patient["version"], *sorted(blocked)])


def _limit_findings(registry, rows, findings):
    """The tallies over a limit the modules declare; like the module checks, a week or month at the edge of the
    selected period is counted within the period only."""
    for module in registry.modules:
        for code, rule in module.visit_limits.items():
            if rule.limit is None:
                continue
            for (subject, first), counted in homecare_counting.by_period(rule, rows, module.week_first_day).items():
                count = homecare_counting.tally(rule, counted, merge_rounds=False)
                if count > rule.limit:
                    _finding(findings, code.replace(".", "_"), f"{rule.period}:{subject}:{first}", counted,
                             {f"{rule.subject}_id": subject, "period": rule.period, "from": first, "count": count,
                              "limit": rule.limit, "unit": rule.unit, "label": rule.label},
                             dependencies=[rule.unit, rule.limit])


def _workflow_findings(db, registry, start, end, findings):
    """Workflow deadlines as they stand today: listed for a period that has today or the deadline in it."""
    today = homecare_visits.site_today()
    for row in homecare_workflows.alerts(db, registry, today):
        due = row["due_on"]
        if start <= today <= end or due and start <= due <= end:
            target = (f"workflow:{row['workflow_id']}" if row["workflow_id"]
                      else f"workflow-missing:{row['patient_id']}:{row['kind']}:{row['period']}")
            _finding(findings, f"workflow_{row['standing']}", target, [],
                     {"patient_id": row["patient_id"], "patient_name": row["patient_name"], "text": row["text"]},
                     dependencies=[row["version"], due])


def _contact_findings(db, start, end, findings):
    """The same visits the notice names: those whose contact deadline has passed without a confirmation."""
    for row in homecare_contacts.overdue_visits(db, homecare_visits.site_today()):
        if start <= row["visit_date"] <= end:
            _finding(findings, "visit_contact", f"contact:{row['visit_id']}", [row],
                     {"patient_id": row["patient_id"], "patient_name": row["patient_name"],
                      "text": homecare_contacts.PENDING_TEXTS[row["contact"]["state"]]},
                     dependencies=[row["contact"]["state"]])


def run(db, registry, start, end, *, patient_ids=None):
    """選択期間の予定と職種別の判定を、同じ表示範囲・確認記録で照合する。"""
    attended = _load(db, start, end)
    booked = [row for row in attended if row["status"] == "planned"]
    # Only the time and load of each person use the rows of those who go along. Everything else counts a visit once.
    rows, visits = ([row for row in part if not row["companion"]] for part in (attended, booked))
    findings = []
    timed = _staff_overlaps(findings, [row for row in booked if row["start_time"]], schedule.VisitRules(db))
    untimed = list(_untimed_stops(booked))
    stop_staff = {v["staff_id"] for _, _, stop in timed for v in stop
                  if patient_ids is None or v["patient_id"] in patient_ids}
    stop_staff.update(v["staff_id"] for stop in untimed for v in stop
                      if patient_ids is None or v["patient_id"] in patient_ids)
    events_by_staff_day, meetings_by_staff_day = _prefetch_commitments(db, stop_staff, start, end)
    for begin, finish, stop in timed:
        _stop_findings(db, registry, stop, findings, patient_ids, (begin, finish),
                       events_by_staff_day=events_by_staff_day, meetings_by_staff_day=meetings_by_staff_day)
    for stop in untimed:
        _stop_findings(db, registry, stop, findings, patient_ids,
                       events_by_staff_day=events_by_staff_day, meetings_by_staff_day=meetings_by_staff_day)
    _patient_duplicates(findings, visits)
    target_visits = [row for row in visits if patient_ids is None or row["patient_id"] in patient_ids]
    if target_visits:
        target_patients = {row["patient_id"] for row in target_visits}
        absences_by_patient = _prefetch_absences(db, target_patients, start, end)
        staff_availabilities = availability.all_staff(db)
        # Count across all patients' planned visits, independent of patient_ids scope.
        planned_counts = _planned_counts(booked)
        prefs_by_patient = preferences.for_patients(db, target_patients)
        for row in target_visits:
            _visit_findings(db, row, findings, absences_by_patient=absences_by_patient,
                            staff_availabilities=staff_availabilities, planned_counts=planned_counts,
                            prefs_by_patient=prefs_by_patient)
    _without_plans(db, start, end, visits, findings, patient_ids)
    findings.extend(homecare_duty.findings(db, registry, start, end))
    findings.extend(homecare_shifts.findings(db, registry, start, end,
                                                rows=[row for row in rows if row["status"] == "planned"]))
    for module in registry.modules:
        module_checks = getattr(getattr(module, "api", None), "schedule_checks", None)
        if module_checks is not None:
            findings.extend(module_checks(db, registry, start, end))
    _limit_findings(registry, rows, findings)
    _workflow_findings(db, registry, start, end, findings)
    _contact_findings(db, start, end, findings)
    return homecare_check_results.report(db, start, end, rows, findings, patient_ids)


def _clean_target(rule, target_key, fingerprint=""):
    """A finding's rule, target key and fingerprint as ``run`` (or a module's checks) writes them."""
    bad = [field for field, ok in (("rule", isinstance(rule, str) and _RULE.fullmatch(rule)),
                                   ("target_key", isinstance(target_key, str) and _TARGET.fullmatch(target_key)),
                                   # Previous clients could send an empty module fingerprint.
                                   ("fingerprint", isinstance(fingerprint, str) and _PRINT.fullmatch(fingerprint)))
           if not ok]
    if bad:
        raise records.InvalidFields(bad)


def _entity(target_key):
    last = target_key.rsplit(":", 1)[-1]
    return int(last) if last.isdigit() else 0


def dismiss(db, rule, target_key, fingerprint, *, note, actor):
    """Record 「このままでよい」 for one finding at the fingerprint the member saw."""
    records.require_actor(db, actor)
    _clean_target(rule, target_key, fingerprint)
    bad = []
    note = records.text_field({"note": note}, bad, "note", 200)
    if bad:
        raise records.InvalidFields(bad)
    db.execute(
        "INSERT INTO schedule_check_dismissals(rule,target_key,fingerprint,note,actor,created_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(rule,target_key) DO UPDATE SET fingerprint=excluded.fingerprint,note=excluded.note,"
        "actor=excluded.actor,created_at=excluded.created_at",
        (rule, target_key, fingerprint, note, actor, time.time()))
    homecare_store.audit(db, actor, "check.dismiss", _entity(target_key), None, {"rule": rule, "target_key": target_key})


def restore(db, rule, target_key, *, actor):
    """Take back a 「このままでよい」 so the finding is listed again."""
    records.require_actor(db, actor)
    _clean_target(rule, target_key)
    if not db.execute("DELETE FROM schedule_check_dismissals WHERE rule=? AND target_key=?",
                      (rule, target_key)).rowcount:
        raise ValueError("not_found")
    homecare_store.audit(db, actor, "check.restore", _entity(target_key), None, {"rule": rule, "target_key": target_key})
