"""Visit-scoped, pharmacist-selected checking methods. Re-read every source before recording a decision."""
import json
import sqlite3
import time

import homecare_carryovers
import homecare_links
import homecare_records as records
import homecare_scope
from homecare_store import Conflict, audit, transaction
import homecare_visits
import homecare_write_requests
from mcs_util import payload_hash
from pharmacy_episodes import EPISODE_KINDS
import pharmacy_onsite_answers as answers
import pharmacy_onsite_sources as sources
from pharmacy_staff import require_pharmacist
import pharmacy_visit_handoff


def reader(db, ctx):
    """Only the signed-in pharmacist may see their own visit-specific instructions."""
    session = ctx.actor_context or {}
    actor = session.get("staff_id")
    if session.get("auth_method") != "session" or type(actor) is not int:
        raise ValueError("auth_required")
    require_pharmacist(db, actor, ctx.registry)
    return actor


def _visit(db, params, ctx, *, writing=False):
    if writing:
        actor = ctx.staff_id
        if type(actor) is not int or type(params.get("actor")) is not int or actor != ctx.actor or actor != params["actor"]:
            raise ValueError("actor_required")
        require_pharmacist(db, actor, ctx.registry)
    else:
        actor = reader(db, ctx)
        if records.record_id(params.get("actor")) != actor:
            raise ValueError("actor_required")
    patient = records.record_id(params.get("patient"))
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    visit = homecare_visits.visit(db, records.record_id(params.get("visit")))
    if (visit["patient_id"] != patient or visit["staff_id"] != actor or visit["status"] == "cancelled"
            or visit["kind"] not in (*EPISODE_KINDS, "pharmacy.delivery")):
        raise ValueError("project_not_allowed")
    scope = homecare_scope.visit_filter(db, params.get("scope", "all"), actor=actor, day=visit["visit_date"])
    if scope is not None and patient not in scope:
        raise ValueError("bad_scope")
    expected = params.get("expected_visit_version") if writing else records.record_id(params.get("version"))
    records.require_same_version(visit, expected)
    return {key: visit[key] for key in ("patient_id", "visit_id", "visit_date", "start_time", "kind", "staff_id", "status", "version")}


# Every increment must be proven: a task-only touch or the first completion of the same visit.
# A gap (including an old task save with no visit version), a correction or a move breaks the chain.
_SAME_VISIT = """(v.version=c.visit_version OR (v.version>c.visit_version AND v.version-c.visit_version=(
    SELECT COUNT(DISTINCT json_extract(a.after_json,'$.version')) FROM audit_events a
    WHERE a.entity_id=c.visit_id AND a.kind IN ('pharmacy.visit-tasks.save','visit.update')
      AND json_extract(a.after_json,'$.version') BETWEEN c.visit_version+1 AND v.version
      AND json_extract(a.before_json,'$.version')+1=json_extract(a.after_json,'$.version')
      AND ((a.kind='pharmacy.visit-tasks.save' AND json_extract(a.after_json,'$.patient_id')=v.patient_id)
          OR (a.kind='visit.update' AND v.status='done'
          AND json_extract(a.before_json,'$.status')='planned'
          AND json_extract(a.before_json,'$.visit_date')=v.visit_date
          AND json_extract(a.before_json,'$.staff_id')=v.staff_id
          AND json_extract(a.before_json,'$.kind')=v.kind
          AND json_extract(a.after_json,'$.status')='done')))))"""


def _decisions(db, visit):
    rows = db.execute(f"""
        SELECT c.*,s.name AS actor_name, {_SAME_VISIT} AS current_visit,
               (v.status='planned' OR NOT EXISTS (
                   SELECT 1 FROM audit_events a WHERE a.entity_id=c.visit_id AND a.kind='visit.update'
                     AND json_extract(a.after_json,'$.version') BETWEEN c.visit_version+1 AND v.version
               )) AS task_only
        FROM pharmacy_onsite_checks c JOIN staff s ON s.staff_id=c.actor
        JOIN visits v ON v.visit_id=c.visit_id AND v.patient_id=c.patient_id
        WHERE c.patient_id=? AND c.visit_id=? AND NOT EXISTS (
            SELECT 1 FROM pharmacy_onsite_checks n WHERE n.visit_id=c.visit_id
                AND n.scope_key=c.scope_key AND n.version>c.version)
        """, (visit["patient_id"], visit["visit_id"]))
    return {row["scope_key"]: dict(row) for row in rows}


def previous_scopes(db, targets, *, plans_only=False):
    """Newest valid evidence for each requested patient, visit and use, in one read."""
    wanted = {}
    for visit, key in targets:
        wanted.setdefault((visit["patient_id"], key), []).append(visit)
    if not wanted:
        return {}
    # A schedule needs no answer text or name from the earlier visit.
    fields = ("c.patient_id,c.scope_key,c.visit_id,c.action,c.check_id,c.completed,c.reason"
              if plans_only else "c.*,s.name AS actor_name")
    rows = db.execute(f"""
        SELECT {fields},v.visit_date,v.status,v.actual_start_time,
               v.actual_end_time,v.actual_end_next_day FROM pharmacy_onsite_checks c
        JOIN visits v ON v.visit_id=c.visit_id AND v.patient_id=c.patient_id
            AND v.staff_id=c.actor AND v.status!='cancelled'
            AND {_SAME_VISIT}
        JOIN staff s ON s.staff_id=c.actor
        WHERE c.source_kind='carryover' AND (c.patient_id,c.scope_key) IN (
            SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?))
        ORDER BY v.visit_date,v.actual_start_time,c.check_id""", (json.dumps(list(wanted)),))
    prior = {}
    for old in rows:
        for target in wanted[old["patient_id"], old["scope_key"]]:
            if homecare_carryovers.earlier_visit(old, target):
                prior[target["visit_id"], old["scope_key"]] = dict(old)
    return prior


def covers_plan(plan, old, visit):
    """Earlier evidence can satisfy a matching plan, but never a later instruction or an unresolved answer."""
    return (plan["action"] == "plan" and plan["current_visit"] and plan["actor"] == visit["staff_id"]
            and old["action"] == "checked" and plan["check_id"] < old["check_id"]
            and plan["methods"] == old["completed"] and plan["reason"] == old["reason"])


def _material(db, visit, ctx):
    proofs = {}
    patient = visit["patient_id"]
    questions, missing, support = sources.material(db, patient, visit, ctx)
    try:
        selected = _decisions(db, visit)
        keys = [key for key, row in questions.items() if row.get("multiple") and row["order"] == "earlier"]
        earlier = {}
        if keys:
            target = homecare_visits.visit(db, visit["visit_id"])
            earlier = previous_scopes(db, ((target, key) for key in keys))
    except sqlite3.OperationalError:
        missing.append("methods")
        selected, earlier = {}, {}
    inherited = sources.task_decisions(questions, selected, visit)
    answers.candidates(db, visit, questions, ctx)
    phones = answers.phone_answers(db, patient, questions, missing)
    for key, row in questions.items():
        previous = selected.get(key)
        row["version"] = previous["version"] if previous else 0
        row["reason"] = "現物の場所と状態を確認するため" if row["physical"] else ""
        legacy = row.pop("legacy_key", None)
        previous = previous or selected.get(legacy) or inherited.get(key)
        prior = selected.get(row.pop("prior_key", None))
        if not previous and not row.get("reviews") and prior and prior["action"] in ("missed", "other"):
            previous = prior
        old = earlier.get((visit["visit_id"], key))
        if old and (not previous and old["action"] in ("checked", "missed", "other")
                    or previous and covers_plan(previous, old, visit)):
            row["previous_day"] = old["visit_date"]
            previous = old
        if previous:
            same_version = previous["visit_version"] == visit["version"]
            task_only = row["source"] in ("carryover", "outcome") and previous.get("task_only")
            usable = same_version or (previous.get("current_visit") and (row.get("multiple") or task_only))
            if "previous_day" in row or (usable and previous["actor"] == visit["staff_id"]):
                if row.get("multiple") and previous["action"] == "checked":
                    row["recheck"] = False
                    proofs[key] = previous["check_id"]
                row.update(methods=json.loads(previous["methods"]), reason=previous["reason"],
                           action=previous["action"], carryover_id=previous["carryover_id"],
                           note=previous["note"], recorded_by=previous["actor_name"], recorded_at=previous["created_at"])
            else:
                row["recheck"] = True
        answers.attach(row, phones, missing)
        row["revision"] = payload_hash([visit, row])
    answers.offer_completion(questions, proofs, missing)
    return questions, missing, support, proofs


def read(db, params, ctx):
    """Read a single authorized appointment. Return neither another worker's drafts nor unrelated contacts."""
    visit = _visit(db, params, ctx)
    questions, missing, support, _ = _material(db, visit, ctx)
    data = {"visit": visit, "items": list(questions.values()), "missing": missing}
    if params.get("handoff") == "1":
        data["handoff"] = pharmacy_visit_handoff.read(db, visit, ctx, support)
    return data


def _methods(values, field="methods"):
    chosen = values.get(field)
    if (not isinstance(chosen, list) or not chosen or any(key not in sources.METHODS for key in chosen)
            or len(set(chosen)) != len(chosen) or ("undecided" in chosen and len(chosen) != 1)):
        raise records.InvalidFields([field])
    return [method for method in sources.METHODS if method in chosen]


def _choice(row, values):
    if not isinstance(values, dict) or records.unknown_fields(values, ("action", "methods", "reason")):
        raise records.InvalidFields(["values"])
    methods = _methods(values)
    if values.get("action") != "plan" or row["physical"] and "physical" not in methods:
        raise records.InvalidFields(["methods"])
    bad = []
    reason = records.text_field(values, bad, "reason", 200, required=bool({"physical", "present"} & set(methods)))
    if bad:
        raise records.InvalidFields(bad)
    return dict(action="plan", methods=methods, reason=reason, completed=[], note="", carryover_id=None)


def _link_checks(db, mark_id, row, current, proofs):
    db.executemany("INSERT INTO pharmacy_onsite_mark_checks(mark_id,check_id) VALUES(?,?)",
                   ((mark_id, proofs[item["key"]]) for item in answers.siblings(row, current)))


def _append(db, body, ctx, visit):
    current, missing, _, proofs = _material(db, visit, ctx)
    mark_id = None
    key = body.get("key")
    row = current.get(key) if isinstance(key, str) else None
    if not row or "methods" in missing or body.get("revision") != row["revision"]:
        raise Conflict("version_conflict")
    records.require_same_version(row, body.get("expected_version"))
    values = body.get("values")
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    if values.get("action") == "plan":
        if row.get("action") == "checked":
            raise Conflict("version_conflict")
        decision = _choice(row, values)
        decision["carryover_id"] = row.get("carryover_id")
    else:
        if row["source"] == "carryover" and "outcome" in missing:
            raise Conflict("version_conflict")
        decision, mark_id = answers.decide(db, visit, row, values, current)
    if decision["action"] == "complete":
        # The mark has its own audit and receipt. Do not overwrite or repeat individual answers.
        _link_checks(db, mark_id, row, current, proofs)
        return {"record": dict(check_id=proofs[key], patient_id=visit["patient_id"], visit_id=visit["visit_id"],
                               version=row["version"], action="complete", carryover_id=int(row["id"]), mark_id=mark_id)}
    fields = dict(patient_id=visit["patient_id"], visit_id=visit["visit_id"], visit_version=visit["version"],
                  actor=ctx.actor, scope_key=key, source_kind=row["source"], source_id=row["id"],
                  source_version=row["source_version"], version=row["version"] + 1, created_at=time.time(), **decision)
    for name in ("methods", "completed"):
        fields[name] = json.dumps(fields[name])
    ident = db.execute(f"INSERT INTO pharmacy_onsite_checks({','.join(fields)}) VALUES({','.join('?' * len(fields))})",
                       tuple(fields.values())).lastrowid
    if mark_id is not None:
        proofs[key] = ident
        _link_checks(db, mark_id, row, current, proofs)
    result = dict(check_id=ident, patient_id=visit["patient_id"], visit_id=visit["visit_id"], version=fields["version"],
                  action=fields["action"], carryover_id=fields["carryover_id"])
    audit(db, ctx.actor, "pharmacy.onsite.save", ident, None, result)
    return {"record": result}


def write(db, body, op, ctx):
    """The receipt protects retries. Scope, operator and visit are checked even on replay."""
    if records.unknown_fields(body, ("patient", "visit", "actor", "scope", "expected_visit_version", "key",
                                     "revision", "expected_version", "values", "request_key")):
        raise records.InvalidFields(["values"])
    with transaction(db):
        visit = _visit(db, body, ctx, writing=True)
        return homecare_write_requests.once(db, "pharmacy/" + op, body, lambda clean: _append(db, clean, ctx, visit),
                                            staff_id=ctx.staff_id, allowed=ctx.allowed, registry=ctx.registry)
