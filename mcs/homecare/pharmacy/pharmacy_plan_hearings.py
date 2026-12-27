"""聞き取りを採った計画の欄を照合する。確定履歴は当時のまま扱う。"""
import json
from collections import defaultdict

import pharmacy_hearings as hearings
import pharmacy_wishes as wishes
from homecare_store import Conflict
from homecare_visits import site_today
from pharmacy_hearing_evidence import adopted, applicable


def _uses(db, patient, plans):
    """Read only selected plans. A reviewed removal closes a use, never the underlying fact."""
    if not plans:
        return []
    ids = json.dumps(list(plans))
    uses = db.execute(
        "SELECT u.*,f.visit_date FROM pharmacy_hearing_uses u JOIN pharmacy_hearing_facts f "
        "ON f.fact_id=u.fact_id AND f.patient_id=u.patient_id AND f.visit_id=u.visit_id "
        "WHERE u.patient_id=? AND u.purpose='plan' AND u.status='saved' "
        "AND u.target_id IN (SELECT value FROM json_each(?)) ORDER BY u.use_id", (patient, ids)).fetchall()
    if not uses:
        return []
    removed = removals(db, plans)
    return [u for u in uses if (u["target_id"], u["use_id"]) not in removed]


def removals(db, plans):
    """The plan audit binds explicit removals to a plan and a permanent receipt."""
    return {(r[0], r[1]) for r in db.execute(
        "SELECT a.entity_id,j.value FROM audit_events a JOIN json_each(a.after_json,'$.removed_hearing_uses') j "
        "WHERE a.kind IN ('care_plan.update','care_plan.revise') AND a.entity_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(plans)),))}


def reviewed_removals(db, row, values, changed):
    """Only an explicit field review can retire a reference. A suffix edit keeps the original binding."""
    removed = []
    if set(changed).isdisjoint({"policy", "management", "guidance"}):
        return removed
    for use in _uses(db, row["patient_id"], [row["plan_id"]]):
        field = use["field"]
        if field not in changed:
            continue
        old, new = row[field], values[field]
        start = use["offset"]
        quote = old[start:start + use["end"] - use["start"]]
        if not new or (adopted(use, old) and quote not in new):
            removed.append(use["use_id"])
    return removed


def checks(db, patient, rows):
    """Batch the sources and the current sharing decisions, with no source text in the response."""
    plans = {r["plan_id"]: r for r in rows}
    uses = _uses(db, patient, plans)
    result = defaultdict(list)
    if not uses:
        return result
    facts = {f["fact_id"]: f for f in hearings.adopted_facts(db, patient, {u["fact_id"] for u in uses})}
    permits = wishes.permissions(db, patient, "plan", facts.values())
    today = site_today()
    for use in uses:
        plan = plans[use["target_id"]]
        fact = facts.get(use["fact_id"])
        intact = adopted(use, plan[use["field"]])
        if (intact and fact and fact["version"] == use["fact_version"] and "plan" in fact["purposes"]
                and applicable(fact, plan["valid_from"] or today) and permits.get(fact["fact_id"]) == use["wish_id"]):
            continue
        item = {k: use[k] for k in ("field", "fact_id", "fact_version", "visit_id", "visit_date", "target_version")}
        if intact:
            item.update(offset=use["offset"], length=use["end"] - use["start"])
        result[plan["plan_id"]].append(item)
    return result


def require_current(db, plan, *, printing=False):
    if not plan:
        return
    issues = checks(db, plan["patient_id"], [plan]).get(plan["plan_id"], ())
    if any(not printing or i["field"] in ("management", "guidance") for i in issues):
        raise Conflict("version_conflict")
