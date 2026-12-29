"""薬剤師が明示した本人の希望・課題・確定計画の版・使用回と、立場別の経過。"""
from __future__ import annotations

from contextlib import nullcontext
import json
import time

import homecare_records as records
from homecare_store import Conflict, audit, read_snapshot, transaction
import pharmacy_outcomes
import pharmacy_wishes as wishes


def _choices(db, patient, ctx, *, on_day=None):
    goals = {w["wish_id"]: w for w in wishes.applicable(db, patient, "plan", on_day=on_day, ctx=ctx)
             if w["subject"] == w["speaker"] == "patient" and w["certainty"] == "direct"}
    problems = {row["problem_id"]: dict(row) for row in db.execute(
        "SELECT problem_id,version,title,status FROM pharmacy_problems WHERE patient_id=? ORDER BY problem_id DESC", (patient,))}
    revisions = {row["revision_id"]: dict(row) for row in db.execute(
        "SELECT r.revision_id,r.version,r.plan_id,r.created_at,p.version AS current_version,p.status,"
        "json_extract(r.snapshot_json,'$.policy') AS policy FROM pharmacy_care_plan_revisions r "
        "JOIN pharmacy_care_plans p USING(plan_id) WHERE p.patient_id=? ORDER BY r.revision_id DESC", (patient,))}
    uses = {use["outcome_id"]: use for use in pharmacy_outcomes.direct_uses(db, patient)}
    return {"wishes": goals, "problems": problems, "plans": revisions, "uses": uses}


def _latest(db, patient):
    return db.execute("SELECT coalesce(max(goal_id),0) FROM pharmacy_wish_goals WHERE patient_id=?", (patient,)).fetchone()[0]


def _dated_use(use):
    # Keep undated uses in history, but never treat the recording date as the intervention date.
    return records.calendar_date((use["observed_at"] or "")[:10])


def _sources(item, choices):
    wish = choices["wishes"].get(item["wish_id"])
    problem = choices["problems"].get(item["problem_id"])
    plan = choices["plans"].get(item["revision_id"])
    use = choices["uses"].get(item["use_id"])
    if not wish or wish["version"] != item["wish_version"]:
        return None
    fresh = bool(problem and problem["status"] == "tracking" and problem["version"] == item["problem_version"]
                 and plan and plan["status"] == "confirmed" and plan["version"] == item["plan_version"] == plan["current_version"]
                 and (item["use_id"] is None or use and _dated_use(use) and use["version"] == item["use_version"]))
    return {"wish": wish, "problem": problem, "plan": plan, "use": use, "stale": not fresh}


def _rows(db, patient, choices, *, where="", args=(), old=False):
    latest = "" if old else "AND n.goal_id IS NULL AND g.withdrawn=0"
    rows = db.execute(
        f"SELECT g.*,n.goal_id AS replaced_by,s.name AS author FROM pharmacy_wish_goals g "
        f"JOIN staff s ON s.staff_id=g.actor LEFT JOIN pharmacy_wish_goals n ON n.supersedes=g.goal_id "
        f"WHERE g.patient_id=? {latest} {where} ORDER BY g.goal_id DESC", (patient, *args))
    goals = {}
    for row in rows:
        source = _sources(row, choices)
        if source is None:
            if old:
                goals[row["goal_id"]] = dict(goal_id=row["goal_id"], version=row["version"], unavailable=True, patient_id=patient)
            continue
        if not old and source["stale"]:
            continue
        goals[row["goal_id"]] = dict(row, reports=[], **source)
    visible = [k for k, row in goals.items() if not row.get("unavailable")]
    if visible:
        for r in db.execute("SELECT r.*,s.name AS author FROM pharmacy_goal_reports r JOIN staff s ON s.staff_id=r.actor "
                            "WHERE r.patient_id=? AND r.goal_id IN (SELECT value FROM json_each(?)) ORDER BY report_id",
                            (patient, json.dumps(visible))):
            goals[r["goal_id"]]["reports"].append(dict(r))
    return list(goals.values())


def history_for_impact(db, patient, ctx):
    """訂正で再確認が必要な目標も、閲覧可能な元の計画版に限って照合する。"""
    wishes.reader(db, patient, ctx)
    return [row for row in _rows(db, patient, _choices(db, patient, ctx), old=True)
            if not row.get("unavailable") and not row["withdrawn"] and not row["replaced_by"]]


def for_intervention(db, patient, ctx, use_ids):
    """Keep reports on their original goal. Recheck today's permission and the exact live use."""
    wishes.reader(db, patient, ctx)
    rows = _rows(db, patient, _choices(db, patient, ctx), old=True,
                 where="AND g.use_id IN (SELECT value FROM json_each(?)) AND g.withdrawn=0",
                 args=(json.dumps(use_ids),))
    return [g for g in rows if not g.get("unavailable") and g["use"] and g["use"]["version"] == g["use_version"]]


def current(db, patient, ctx, *, on_day=None):
    """Open goals only. No statement or report becomes a plan field."""
    wishes.reader(db, patient, ctx)
    return _rows(db, patient, _choices(db, patient, ctx, on_day=on_day))


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    with nullcontext() if db.in_transaction else read_snapshot(db):
        wishes.reader(db, patient, ctx)
        choices = _choices(db, patient, ctx)
        anchors = [("problem", "problems", "problem_id"), ("revision", "plans", "revision_id"), ("use", "uses", "use_id")]
        selected = [item for item in anchors if item[0] in params]
        if len(selected) != 1:
            raise ValueError("bad_request")
        key, group, field = selected[0]
        ident = records.record_id(params.get(key))
        value = choices[group].get(ident)
        if not value:
            raise Conflict("version_conflict")
        records.require_same_version(value, records.record_id(params.get("version")))
        editable = (key == "problem" and value["status"] == "tracking" or key == "revision"
                    and value["version"] == value["current_version"] and value["status"] == "confirmed")
        result = {"patient_id": patient, "revision": _latest(db, patient), "editable": editable}
        if params.get("select") == "1":
            if not editable:
                raise Conflict("version_conflict")
            result.update(wishes=list(choices["wishes"].values()),
                          uses=[dict(u, use_id=u["outcome_id"]) for u in choices["uses"].values() if _dated_use(u)],
                          problems=[p for p in choices["problems"].values() if p["status"] == "tracking"],
                          plans=[r for r in choices["plans"].values()
                                 if r["status"] == "confirmed" and r["version"] == r["current_version"]])
        else:
            result["items"] = _rows(db, patient, choices, where=f"AND g.{field}=?", args=(ident,), old=True)
        return result


def _goal(db, patient, values, old, ctx):
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, ("wish_id", "wish_version", "problem_id", "problem_version", "revision_id",
                                           "plan_version", "use_id", "use_version", "goal", "review_on", "withdrawn", "reason"))
    reason = records.text_field(values, bad, "reason", 200, required=bool(old))
    if old and values.get("withdrawn") is True and not bad and values.keys() <= {"withdrawn", "reason"}:
        return {**{k: old[k] for k in ("wish_id", "wish_version", "problem_id", "problem_version", "revision_id",
                                        "plan_version", "use_id", "use_version", "goal", "review_on")},
                "withdrawn": 1, "reason": reason}
    if "withdrawn" in values or not old and reason:
        bad.append("reason")
    goal = records.text_field(values, bad, "goal", 300, required=True)
    day = values.get("review_on")
    if not records.calendar_date(day):
        bad.append("review_on")
    if bad:
        raise records.InvalidFields(bad)
    row = {k: records.record_id(values.get(k)) for k in
           ("wish_id", "wish_version", "problem_id", "problem_version", "revision_id", "plan_version")}
    for key in ("use_id", "use_version"):
        row[key] = records.record_id(values[key]) if values.get(key) is not None else None
    source = _sources(row, _choices(db, patient, ctx))
    if not source or source["stale"] or (row["use_id"] is None) != (row["use_version"] is None):
        raise Conflict("version_conflict")
    return dict(row, goal=goal, review_on=day, reason=reason, withdrawn=0)


def _feedback(db, patient, body, ctx):
    ident = records.record_id(body.get("goal_id"))
    selected = _rows(db, patient, _choices(db, patient, ctx), where="AND g.goal_id=?", args=(ident,))
    if not selected:
        raise Conflict("version_conflict")
    item, = selected
    records.require_same_version(item, body.get("goal_version"))
    records.require_same_version({"version": len(item["reports"])}, body.get("expected_version"))
    values = body.get("values")
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, ("respondent", "respondent_name", "observed_on", "words"))
    respondent = values.get("respondent")
    if respondent not in ("patient", "family", "pharmacist"):
        bad.append("respondent")
    name = records.text_field(values, bad, "respondent_name", 80, required=respondent == "family")
    if name and respondent != "family":
        bad.append("respondent_name")
    words = records.text_field(values, bad, "words", 500, required=True)
    day = values.get("observed_on")
    if not records.calendar_date(day) or (item["use"] and day < item["use"]["observed_at"][:10]):
        bad.append("observed_on")
    if bad:
        raise records.InvalidFields(bad)
    return dict(goal_id=ident, respondent=respondent, respondent_name=name, words=words, observed_on=day,
                version=len(item["reports"]) + 1, actor=ctx.actor)


def write(db, body, op, ctx):
    report = op == "goal.report"
    keys = ("goal_id", "goal_version") if report else ("supersedes",)
    if records.unknown_fields(body, ("actor", "patient", "expected_version", "values", *keys)):
        raise records.InvalidFields(["values"])
    with transaction(db):
        patient = wishes.writer(db, body, ctx)
        if report:
            table, key = "pharmacy_goal_reports", "report_id"
            fields = _feedback(db, patient, body, ctx)
        else:
            table, key = "pharmacy_wish_goals", "goal_id"
            records.require_same_version({"version": _latest(db, patient)}, body.get("expected_version"))
            old, prior = None, body.get("supersedes")
            if prior is not None:
                prior = records.record_id(prior)
                old = db.execute("SELECT * FROM pharmacy_wish_goals WHERE patient_id=? AND goal_id=? AND withdrawn=0 "
                                 "AND NOT EXISTS (SELECT 1 FROM pharmacy_wish_goals WHERE supersedes=?)",
                                 (patient, prior, prior)).fetchone()
                if not old:
                    raise Conflict("version_conflict")
            fields = _goal(db, patient, body.get("values"), old, ctx)
            fields.update(supersedes=prior, version=old["version"] + 1 if old else 1, actor=ctx.actor)
        fields.update(patient_id=patient, created_at=time.time())
        ident = db.execute(f"INSERT INTO {table}({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
                           tuple(fields.values())).lastrowid
        audit(db, ctx.actor, "pharmacy." + op, ident, None, fields)
        return {"record": {key: ident, "version": fields["version"], "patient_id": patient, "actor": ctx.actor}}
