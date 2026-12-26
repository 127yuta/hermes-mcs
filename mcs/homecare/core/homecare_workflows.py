"""Workflows: how far a course of steps has come for each patient, and what its deadlines call for (#1190).

The steps, their names, the changes allowed and the deadlines are a module's declaration (``Module.workflows``); the
core stores the state, asks ``homecare_states`` before every change and counts deadlines with ``homecare_calendar``.
A deadline is fixed when its state is entered; a later change of the office's calendar does not move it.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import time

import homecare_calendar as office
import homecare_records as records
import homecare_states as states
from homecare_auth import require_level
from homecare_store import Conflict, audit, in_values
from homecare_visits import CARE_VISITS, SITE_TIME, site_today

REASON_LIMIT = 200
SHOWN_ROUNDS = 12  # ended rounds of one workflow on the patient's screen; open ones are always shown
# How far beyond a day the calendar is read: longer than any run of closed days plus 60 business days.
_REACH = timedelta(days=366)


# ---- months and deadlines ----

def _month(period, shift):
    """The ``YYYY-MM`` month ``shift`` months after ``period``."""
    months = int(period[:4]) * 12 + int(period[5:]) - 1 + shift
    return f"{months // 12:04d}-{months % 12 + 1:02d}"


def _months(flow, today):
    """The months of a monthly workflow a record is waited for on ``today``, this month first.

    A month is kept until the end of the month after the one its deadline is declared in, so that it is told as
    overdue before it leaves the lists. Without a deadline to wait for, only this month is."""
    rule = flow.due.get(flow.initial)
    back = rule.months_after + 1 if rule and rule.month_day is not None else 0
    return [_month(today[:7], -shift) for shift in range(back + 1)]


def _registered(created_at):
    """The month a patient was registered in: no record is waited for in an earlier one."""
    return datetime.fromtimestamp(created_at, SITE_TIME).date().isoformat()[:7]


def _deadline(db, flow, state, period, entered):
    """The deadline of ``state``, or None: without a rule, or counted from a day (``entered``) that is not known."""
    rule = flow.due.get(state)
    if rule is None or rule.days is not None and entered is None:
        return None
    if rule.days is not None:
        day = entered + timedelta(days=rule.days)
    else:
        last = date.fromisoformat(records.month_bounds(_month(period, rule.months_after))[1])
        day = last.replace(day=min(rule.month_day, last.day))
    if rule.closed == "keep":
        return office.Deadline(day, False)
    return office.on_business_day(day, rule.closed, office.load(db, day - _REACH, day + _REACH))


def _calendar(db, days, today):
    """One calendar for the warnings of all these deadlines."""
    return office.load(db, today - _REACH, max((today, *days)))


def _standing(due, unconfirmed, flow, today, calendar):
    """``overdue``, ``soon`` or empty, and whether an unconfirmed year took part in telling them apart."""
    if today > due:
        return "overdue", unconfirmed
    warn = office.business_days_before(due, flow.warn_days, calendar) if flow.warn_days else office.Deadline(due, False)
    return "soon" if today >= warn.day else "", unconfirmed or warn.unconfirmed


# ---- writes ----

def _enabled(registry, kind):
    """The declaration of a workflow that may be written now."""
    if kind not in registry.workflows:
        raise ValueError("module_disabled" if kind in registry.known_workflows else "bad_request")
    return registry.workflows[kind]


def _require_qualified(db, flow, state, actor):
    """A state with ``requires`` is a clinical confirmation: a signed-in session and one of the qualifications."""
    needed = flow.requires.get(state)
    if needed:
        require_level("clinical_confirm")
        if not set(needed) & set(records.qualifications(db, actor)):
            raise ValueError("not_qualified")


def _audited(row):
    return {"patient_id": row["patient_id"], "workflow": row["kind"], "period": row["period"], "round": row["round"],
            "status": row["state"], "deadline": row["due_on"], "version": row["version"]}


def _row(db, workflow_id):
    row = db.execute("SELECT * FROM patient_workflows WHERE workflow_id=?", (workflow_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _record(db, before, workflow_id, reason, now, *, actor):
    """The event and the audit of a change already written; returns the row as it is now."""
    after = _row(db, workflow_id)
    db.execute("INSERT INTO patient_workflow_events(workflow_id,from_state,to_state,reason,actor,created_at) "
               "VALUES(?,?,?,?,?,?)", (workflow_id, before and before["state"], after["state"], reason, actor, now))
    # The reason stays on the patient's record: the audit log is read across the office.
    audit(db, actor, "workflow.advance" if before else "workflow.start", workflow_id,
          before and _audited(before), _audited(after))
    return after


def start_tx(db, registry, patient_id, values, *, expected_round, actor, today=None):
    """Start the next round of a workflow; ``expected_round`` is the last round the screen showed, 0 for none."""
    records.require_write_target(db, actor, "patient", patient_id)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, ("kind", "period", "reason"))
    if not isinstance(values.get("kind"), str):
        raise records.InvalidFields([*bad, "kind"])
    today = today or site_today()
    kind, period = values["kind"], values.get("period", "")
    flow = _enabled(registry, kind)
    # Only a month that is waited for: neither a coming one nor one that has left the lists.
    if period not in (_months(flow, today) if flow.period == "month" else [""]):
        bad.append("period")
    reason = records.text_field(values, bad, "reason", REASON_LIMIT)
    if bad:
        raise records.InvalidFields(bad)
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")
    _require_qualified(db, flow, flow.initial, actor)
    last = db.execute("SELECT round,state FROM patient_workflows WHERE patient_id=? AND kind=? AND period=? "
                      "ORDER BY round DESC LIMIT 1", (patient_id, kind, period)).fetchone()
    if type(expected_round) is not int or expected_round != (last["round"] if last else 0):
        raise Conflict("version_conflict")
    if last and flow.transitions.get(last["state"]):
        raise records.InvalidFields(["kind"])  # the round is still open
    now, due = time.time(), _deadline(db, flow, flow.initial, period, date.fromisoformat(today))
    workflow_id = db.execute(
        "INSERT INTO patient_workflows(patient_id,kind,period,round,state,due_on,due_unconfirmed,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (patient_id, kind, period, expected_round + 1, flow.initial, *_stored(due), now, now)).lastrowid
    return _record(db, None, workflow_id, reason, now, actor=actor)


def advance_tx(db, registry, workflow_id, values, *, expected_version, actor, today=None):
    """Move a workflow to a state its declaration allows from the present one."""
    records.require_write_target(db, actor, "workflow", workflow_id)
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, ("state", "reason"))
    state = values.get("state")
    if not isinstance(state, str):
        bad.append("state")
    reason = records.text_field(values, bad, "reason", REASON_LIMIT)
    if bad:
        raise records.InvalidFields(bad)
    before = _row(db, workflow_id)
    flow = _enabled(registry, before["kind"])
    _require_qualified(db, flow, state, actor)
    records.require_same_version(before, expected_version)
    if not states.allows(flow.transitions, before["state"], state):
        raise records.InvalidFields(["state"])
    now = time.time()
    due = _deadline(db, flow, state, before["period"], date.fromisoformat(today or site_today()))
    db.execute("UPDATE patient_workflows SET state=?,due_on=?,due_unconfirmed=?,version=version+1,updated_at=? "
               "WHERE workflow_id=?", (state, *_stored(due), now, workflow_id))
    return _record(db, before, workflow_id, reason, now, actor=actor)


def _state_label(flow, state):
    """A stored state's name; one the declaration has dropped never shows its internal code."""
    return flow.states.get(state, "今は使っていない状態") if state else None


def _stored(due):
    return (due.day.isoformat(), int(due.unconfirmed)) if due else (None, 0)


# ---- the patient's screen ----

def of_patient(db, registry, patient_id, *, today=None):
    """Every declared workflow of one patient, named by its declaration, with its rounds and what may be done next.

    A disabled module's workflow is listed only when it has a record, and offers nothing. ``omitted`` counts the
    older ended rounds left out. ``starts`` are the rounds that can be started; ``round`` there is the last one stored."""
    if not registry.known_workflows:
        return []
    today = date.fromisoformat(today or site_today())
    stored = {}
    for row in db.execute("SELECT * FROM patient_workflows WHERE patient_id=? ORDER BY period DESC,round DESC",
                          (patient_id,)):
        stored.setdefault(row["kind"], []).append(dict(row))
    patient = db.execute("SELECT created_at FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if patient is None:
        raise ValueError("not_found")
    registered, items = _registered(patient["created_at"]), []
    for kind, flow in registry.known_workflows.items():
        enabled, rows = kind in registry.workflows, stored.get(kind, [])
        if not enabled and not rows:
            continue
        still_open = [bool(flow.transitions.get(row["state"])) for row in rows]
        shown = [row for index, row in enumerate(rows) if still_open[index] or index < SHOWN_ROUNDS]
        starts = _startable(db, flow, rows, today, registered) if enabled else []
        items.append({"kind": kind, "label": flow.label, "enabled": enabled, "starts": starts,
                      "rows": shown, "omitted": len(rows) - len(shown)})
    calendar = _calendar(db, [date.fromisoformat(row["due_on"]) for item in items
                              for row in (*item["rows"], *item["starts"]) if row["due_on"]], today)
    history = _events(db, [row["workflow_id"] for item in items for row in item["rows"]])
    for item in items:
        flow = registry.known_workflows[item["kind"]]
        item["rows"] = [_shown(row, flow, item["enabled"], history.get(row["workflow_id"], []), today, calendar)
                        for row in item["rows"]]
        for start in item["starts"]:
            start.update(_due_fields(start, flow, today, calendar))
    return items


def _startable(db, flow, rows, today, registered):
    """The rounds that may start now: the waited months without a record, and the next one after the last has ended."""
    current, *earlier = _months(flow, today.isoformat()) if flow.period == "month" else [""]
    found = []
    for period in (current, *(month for month in earlier if month >= registered)):
        last = next((row for row in rows if row["period"] == period), None)
        if last and (period != current or flow.transitions.get(last["state"])):
            continue
        # Only a month without any record is waited for, so only its deadline is told.
        due_on, unconfirmed = _stored(_deadline(db, flow, flow.initial, period, None) if period and not last else None)
        found.append({"period": period, "round": last["round"] if last else 0, "state_label": flow.states[flow.initial],
                      "requires": list(flow.requires.get(flow.initial, ())), "due_on": due_on,
                      "due_unconfirmed": unconfirmed})
    return found


def _due_fields(row, flow, today, calendar):
    standing, unconfirmed = (_standing(date.fromisoformat(row["due_on"]), bool(row["due_unconfirmed"]), flow, today,
                                       calendar) if row["due_on"] else ("", False))
    return {"standing": standing, "due_unconfirmed": unconfirmed}


def _shown(row, flow, enabled, events, today, calendar):
    return {**{key: row[key] for key in ("workflow_id", "period", "round", "version", "due_on")},
            "state_label": _state_label(flow, row["state"]), **_due_fields(row, flow, today, calendar),
            "next": [{"state": state, "label": flow.states[state], "requires": list(flow.requires.get(state, ()))}
                     for state in flow.states
                     if enabled and states.allows(flow.transitions, row["state"], state)],
            "events": [{"from_label": _state_label(flow, event["from_state"]),
                        "to_label": _state_label(flow, event["to_state"]), "reason": event["reason"], "staff_name": event["name"],
                        "at": event["created_at"]}
                       for event in events]}


def _events(db, ids):
    if not ids:
        return {}
    marks, params = in_values(ids)
    found = {}
    for row in db.execute("SELECT e.*,s.name FROM patient_workflow_events e JOIN staff s ON s.staff_id=e.actor "
                          f"WHERE e.workflow_id IN ({marks}) ORDER BY e.event_id DESC", params):
        found.setdefault(row["workflow_id"], []).append(row)
    return found


# ---- what the notices and the schedule checks list ----

def _concerned(db, registry, actives):
    """``{module name: patients}`` whose monthly workflows are waited for. With one occupation that is every active
    patient; with several, those who have a visit, a present care-team role or a workflow of that occupation."""
    names = [module.name for module in registry.modules if module.name != "core"]
    if len(names) <= 1:
        return dict.fromkeys(names, set(actives))
    found = {name: set() for name in names}
    for row in db.execute(f"SELECT patient_id,kind FROM {CARE_VISITS} UNION "
                          "SELECT patient_id,role FROM care_team WHERE ended_at IS NULL UNION "
                          "SELECT patient_id,kind FROM patient_workflows"):
        name = row["kind"].partition(".")[0]
        if name in found and row["patient_id"] in actives:
            found[name].add(row["patient_id"])
    return found


def _text(flow, alert):
    """The one sentence the notices and the schedule checks show. It says what was not found, never what was not done."""
    month = f"（{int(alert['period'][:4])}年{int(alert['period'][5:])}月分）" if alert["period"] else ""
    due = date.fromisoformat(alert["due_on"]) if alert["due_on"] else None
    if alert["state"] is None:
        said = f"{flow.label}{month}の記録が見つかりません。"
    elif alert["standing"] == "overdue":
        said = f"{flow.label}{month}は「{alert['state_label']}」の後の記録が見つかりません。"
    else:
        said = f"{flow.label}{month}は「{alert['state_label']}」の期限が近づいています。"
    if due:
        said += f"期限は{due.year}年{due.month}月{due.day}日です。"
    return said + ("休業日・祝日の登録が未確認の年を含みます。" if due and alert["due_unconfirmed"] else "")


def alerts(db, registry, today):
    """Open workflows of active patients whose deadline has passed or is near, and the waited months that have no record.

    Each is ``standing`` ``overdue``, ``soon`` or ``missing``; a missing one past its deadline is ``overdue``
    until ``_months`` lets it go. A record in a state the declaration no longer has a step from is left out: nobody could
    end its notice. The number of queries does not depend on the number of patients, and nothing is read
    when no workflow is declared."""
    flows = getattr(registry, "workflows", None)
    if not flows:
        return []
    waited = {kind: _months(flow, today) for kind, flow in flows.items() if flow.period == "month"}
    today = date.fromisoformat(today)
    actives = {row["patient_id"]: row for row in db.execute(
        "SELECT patient_id,name,created_at FROM patients WHERE status='active' ORDER BY patient_id")}
    found = [dict(row) for row in db.execute(
        "SELECT * FROM patient_workflows WHERE due_on IS NOT NULL ORDER BY due_on,workflow_id")
        if row["patient_id"] in actives and row["kind"] in flows and flows[row["kind"]].transitions.get(row["state"])]
    if waited:
        registered = {patient_id: _registered(row["created_at"]) for patient_id, row in actives.items()}
        concerned = _concerned(db, registry, actives)
        started = {tuple(row) for row in db.execute(
            "SELECT DISTINCT patient_id,kind,period FROM patient_workflows WHERE period>=?",
            (min(months[-1] for months in waited.values()),))}
        for kind, months in waited.items():
            for month in months:
                due_on, unconfirmed = _stored(_deadline(db, flows[kind], flows[kind].initial, month, None))
                found.extend({"workflow_id": None, "patient_id": patient_id, "kind": kind, "period": month, "round": 0,
                              "state": None, "version": 0, "due_on": due_on, "due_unconfirmed": unconfirmed}
                             for patient_id in sorted(concerned[kind.partition(".")[0]])
                             if (month == months[0] or month >= registered[patient_id])
                             and (patient_id, kind, month) not in started)
    calendar = _calendar(db, [date.fromisoformat(row["due_on"]) for row in found if row["due_on"]], today)
    out = []
    for row in found:
        flow = flows[row["kind"]]
        alert = {**row, **_due_fields(row, flow, today, calendar), "patient_name": actives[row["patient_id"]]["name"],
                 "state_label": _state_label(flow, row["state"])}
        if alert["state"] is None and alert["standing"] != "overdue":
            alert["standing"] = "missing"
        if alert["standing"]:
            out.append({**alert, "text": _text(flow, alert)})
    return out
