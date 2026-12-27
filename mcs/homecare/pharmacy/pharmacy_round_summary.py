"""薬剤師本人の介入を実施回単位で数える。評価・薬・目標の行数を分母にしない。"""
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import date
import json

import homecare_links
import homecare_records as records
import homecare_scope
import homecare_stats
from homecare_store import Conflict, read_snapshot
from homecare_visits import site_today
import pharmacy_outcomes as outcomes
import pharmacy_rounds as rounds
from pharmacy_staff import require_pharmacist

CATEGORIES = ("assessed", "difficult", "closed", "pending")
DUE = ("overdue", "upcoming", "unknown")
OUTSIDE = ("undated", "unused", "proposal", "cancelled", "stale")
PAGE = 20


def _period(params):
    cutoff = params.get("as_of", site_today())
    if not records.calendar_date(cutoff) or cutoff > site_today():
        raise ValueError("bad_request")
    start = params.get("from") if "from" in params else homecare_stats._month_bounds(date.fromisoformat(cutoff))[0]
    end = params.get("to", cutoff)
    if not records.calendar_date(start) or not records.calendar_date(end) or start > end or end > cutoff:
        raise ValueError("bad_request")
    return start, end, cutoff


def _mine(db, allowed, actor, period):
    start, end, cutoff = period
    clause, args = homecare_links.scope_clause(db, allowed, "r.patient_id")
    # Select the revision in force first. Filtering the performer before this point could
    # bring back an assignment that was explicitly handed to another pharmacist.
    result = {}
    for row in db.execute(f"""
        SELECT r.*,p.name FROM pharmacy_intervention_rounds r JOIN patients p USING(patient_id)
        WHERE r.effective_on<=? AND NOT EXISTS (SELECT 1 FROM pharmacy_intervention_rounds n
            WHERE n.supersedes=r.round_id AND n.effective_on<=?)
        AND coalesce(nullif(r.implemented_on,''),r.effective_on) BETWEEN ? AND ?
        AND ? IN (SELECT value FROM json_each(r.performers)) {clause}
        ORDER BY r.implemented_on DESC,r.round_id DESC""", (cutoff, cutoff, start, end, actor, *args)):
        result[row["round_id"]] = rounds.decode(row)
    return result


def _events(db, rows, cutoff):
    grouped = defaultdict(list)
    if rows:
        for event in db.execute(f"""
            WITH mine AS (SELECT * FROM pharmacy_intervention_rounds WHERE round_id IN (SELECT value FROM json_each(?))),
            proposals AS ({outcomes._PROPOSAL_ROWS} AND i.inquiry_id IN (SELECT inquiry_id FROM mine)), {outcomes._LIVE}
            SELECT m.round_id,x.* FROM mine m JOIN live x ON x.inquiry_id=m.inquiry_id AND x.patient_id=m.patient_id
            AND x.inquiry_version=m.inquiry_version WHERE (x.outcome_id IN (SELECT value FROM json_each(m.use_ids))
                OR (x.kind='assessment' AND x.use_id IN (SELECT value FROM json_each(m.use_ids))
                    AND x.outcome_id NOT IN (SELECT value FROM json_each(m.excluded_assessments))))
            AND substr(x.observed_at,1,10)<=? ORDER BY x.observed_at,x.outcome_id""", (json.dumps(list(rows)), cutoff)):
            grouped[event["round_id"]].append(dict(event))
    return grouped


def _classify(row, events, end, cutoff):
    if row["state"] in ("unused", "cancelled", "proposal"):
        return row["state"]
    if len(row["use_ids"]) != sum(e["kind"] == "use" and e["source_kind"] == "direct" and e["result"] == "used" for e in events):
        return "stale"
    if not row["implemented_on"]:
        return "undated"
    assessed = [e for e in events if e["kind"] == "assessment"]
    if any(e["result"] != "uncertain" for e in assessed):
        category = "assessed"
    elif assessed:
        category = "difficult"
    elif row["closed_on"]:
        category = "closed"
    else:
        category = "pending"
    day = row["review_on"] or min((e["review_on"] for e in events if e["review_on"]), default="")
    row.update(category=category, next_day=day, after_period=any(a["observed_at"][:10] > end for a in assessed),
               due=("unknown" if not day else "overdue" if day < cutoff else "upcoming") if category == "pending" else "")
    return category


def _summary(rows, grouped, period):
    counts = Counter()
    items = []
    for ident, row in rows.items():
        category = _classify(row, grouped[ident], *period[1:])
        counts[category] += 1
        if category in CATEGORIES:
            if row["due"]:
                counts[row["due"]] += 1
            counts["partial"] += row["state"] == "partial"
            counts["planned"] += bool(row["next_day"] and not row["closed_on"])
            counts["closed_after"] += bool(row["closed_on"] and category in ("assessed", "difficult"))
            counts["after_period"] += row["after_period"]
            items.append(row)
    return {k: counts[k] for k in (*CATEGORIES, *DUE, *OUTSIDE, "partial", "planned", "closed_after", "after_period")}, items


def read(db, params, ctx):
    session = ctx.actor_context or {}
    actor = records.record_id(params.get("actor"))
    if session.get("auth_method") != "session" or type(session.get("staff_id")) is not int or actor != session["staff_id"]:
        raise ValueError("auth_required")
    period = _period(params)
    with nullcontext() if db.in_transaction else read_snapshot(db):
        require_pharmacist(db, actor, ctx.registry)
        rows = _mine(db, ctx.allowed, actor, period)
        grouped = _events(db, rows, period[-1])
        counts, items = _summary(rows, grouped, period)
        result = dict(start=period[0], end=period[1], as_of=period[2], total=len(items), counts=counts)
        if params.get("aggregate") == "1" or not session.get("resident"):
            return result
        revision = homecare_scope.ledger_version(db)
        if "revision" in params and str(params["revision"]) != str(revision):
            raise Conflict("version_conflict")
        return dict(result, actor=actor, revision=revision)
