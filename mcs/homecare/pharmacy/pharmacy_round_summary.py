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
import pharmacy_change_reasons
import pharmacy_goals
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


def _mine(db, patients, actor, period, focus, record):
    table = "pharmacy_record_intervention_rounds" if record else "pharmacy_intervention_rounds"
    anchor = "record_id" if record else "inquiry_id"
    start, end, cutoff = period
    clause, args = homecare_links.patients_clause(patients, "r.patient_id")
    if focus:
        clause += " AND r.round_id=? AND r.patient_id=?"
        args = (*args, *focus)
    # Select the revision in force first. Filtering the performer before this point could
    # bring back an assignment that was explicitly handed to another pharmacist.
    result = {}
    for row in db.execute(f"""
        SELECT r.*,p.name,EXISTS (
            SELECT 1 FROM {table} a
            WHERE a.patient_id=r.patient_id AND a.{anchor}=r.{anchor} AND a.round_id<r.round_id
            AND a.effective_on<=? AND a.state IN ('done','partial')
            AND NOT EXISTS (SELECT 1 FROM {table} n WHERE n.supersedes=a.round_id AND n.effective_on<=?)
            AND EXISTS (SELECT 1 FROM json_each(a.use_ids) u JOIN json_each(r.use_ids) v ON u.value=v.value)
        ) AS overlapping FROM {table} r JOIN patients p USING(patient_id)
        WHERE r.effective_on<=? AND NOT EXISTS (SELECT 1 FROM {table} n
            WHERE n.supersedes=r.round_id AND n.effective_on<=?)
        AND coalesce(nullif(r.implemented_on,''),r.effective_on) BETWEEN ? AND ?
        AND ? IN (SELECT value FROM json_each(r.performers)) {clause}
        ORDER BY r.implemented_on DESC,r.round_id DESC""", (cutoff, cutoff, cutoff, cutoff, start, end, actor, *args)):
        result[row["round_id"]] = rounds.decode(row)
    return result


def _events(db, rows, cutoff, record):
    if record:
        table = "pharmacy_record_intervention"
        anchor = "record"
        sources = f"records AS ({outcomes._RECORD_ROWS} AND r.record_id IN (SELECT record_id FROM mine))"
        bound = outcomes._RECORD_BOUND_ROWS
    else:
        table = "pharmacy_intervention"
        anchor = "inquiry"
        sources = f"proposals AS ({outcomes._PROPOSAL_ROWS} AND i.inquiry_id IN (SELECT inquiry_id FROM mine))"
        bound = outcomes._BOUND_ROWS
    grouped = defaultdict(list)
    if rows:
        # A later assessment correction cannot suppress the version visible at cutoff.
        # Walk back through intermediate corrections, even when dates were moved backwards.
        for event in db.execute(f"""
            WITH RECURSIVE mine AS (SELECT * FROM {table}_rounds WHERE round_id IN (SELECT value FROM json_each(?))),
            {sources},
            visible AS ({bound} AND substr(o.observed_at,1,10)<=?),
            replaced(id) AS (
                SELECT supersedes FROM visible WHERE supersedes IS NOT NULL
                UNION
                SELECT o.supersedes FROM replaced r JOIN {table}_outcomes o ON o.outcome_id=r.id
                WHERE o.supersedes IS NOT NULL)
            SELECT m.round_id,x.* FROM mine m JOIN visible x ON x.{anchor}_id=m.{anchor}_id AND x.patient_id=m.patient_id
            AND x.{anchor}_version=m.{anchor}_version WHERE (x.outcome_id IN (SELECT value FROM json_each(m.use_ids))
                OR (x.kind='assessment' AND x.use_id IN (SELECT value FROM json_each(m.use_ids))
                    AND x.outcome_id NOT IN (SELECT value FROM json_each(m.excluded_assessments))))
            AND x.outcome_id NOT IN replaced ORDER BY x.observed_at,x.outcome_id""", (json.dumps(list(rows)), cutoff)):
            grouped[event["round_id"]].append(dict(event))
    return grouped


def _classify(row, events, end, cutoff):
    if row["state"] in ("unused", "cancelled", "proposal"):
        return row["state"]
    # Old data can contain a second, backdated claim. Keep it outside the denominator.
    if row["overlapping"]:
        return "stale"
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
    row["closed_after"] = bool(row["closed_on"] and any(e["observed_at"][:10] <= row["closed_on"] for e in assessed))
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
            counts["closed_after"] += row["closed_after"]
            counts["after_period"] += row["after_period"]
            items.append(row)
    return {k: counts[k] for k in (*CATEGORIES, *DUE, *OUTSIDE, "partial", "planned", "closed_after", "after_period")}, items


def _page(items, params):
    category, reason = params.get("filter", ""), params.get("closure", "")
    if category not in ("", *CATEGORIES, *DUE) or reason not in ("", *rounds.CLOSURES):
        raise ValueError("bad_request")
    selected = [r for r in items if (not category or category in (r["category"], r["due"]))
                and (not reason or r["closure"] == reason)]
    offset = 0 if "detail" in params else records.page_offset(params)
    return selected[offset:offset + PAGE], len(selected), offset


def _brief(row):
    anchor = ("record_id", "record_version") if "record_id" in row else ("inquiry_id", "inquiry_version")
    return {k: row[k] for k in ("round_id", "version", *anchor, "patient_id", "name", "state",
                                 "purpose", "implemented_on", "next_day", "closed_on", "closure", "category", "due", "after_period")}


def _detail(db, ctx, row, events, cutoff):
    if "record_id" in row:
        # _RECORD_BOUND_ROWS already checks the confirmed record and its current visit.
        # Goals and change reasons refer to proposal IDs in a separate namespace.
        return dict(_brief(row), history=events, goals=[], reasons=[], reason=row["reason"], effective_on=row["effective_on"])
    patient = row["patient_id"]
    source = db.execute("SELECT content,rationale,prescription_id,reflected_prescription_id FROM pharmacy_inquiries "
                        "WHERE patient_id=? AND inquiry_id=? AND version=?",
                        (patient, row["inquiry_id"], row["inquiry_version"])).fetchone()
    if not source:
        raise Conflict("version_conflict")
    goals = []
    for goal in pharmacy_goals.for_intervention(db, patient, ctx, row["use_ids"]):
        if goal["wish"]["observed_on"] > cutoff:
            continue
        reports = [{k: r[k] for k in ("observed_on", "respondent", "respondent_name", "words", "author")}
                   for r in goal["reports"] if r["observed_on"] <= cutoff]
        previous = bool(goal["replaced_by"] or goal["stale"])
        if previous and not reports:
            continue
        goals.append(dict(use_id=goal["use_id"], goal_id=goal["goal_id"], version=goal["version"], previous=previous,
                          wish_id=goal["wish_id"], goal=goal["goal"], quote=goal["wish"]["quote"],
                          stated_on=goal["wish"]["observed_on"], reports=reports))
    history, targets = [], set()
    for event in events:
        rx = event["prescription_id"]
        version = event["target_version"] if rx == source["prescription_id"] else event["reflection_version"]
        if rx and event["kind"] == "use":
            targets.add((rx, version, event["position"]))
        history.append(dict(event, prescription_version=version))
    reasons = pharmacy_change_reasons.for_intervention(db, patient, row["inquiry_id"], targets)
    reasons = [r for r in reasons if not r["stated_on"] or r["stated_on"] <= cutoff]
    return dict(_brief(row), goals=goals, history=history, reasons=reasons, rationale=source["rationale"], proposal=source["content"],
                reason=row["reason"], effective_on=row["effective_on"])


def read(db, params, ctx):
    session = ctx.actor_context or {}
    actor = records.record_id(params.get("actor"))
    if session.get("auth_method") != "session" or type(session.get("staff_id")) is not int or actor != session["staff_id"]:
        raise ValueError("auth_required")
    period = _period(params)
    with nullcontext() if db.in_transaction else read_snapshot(db):
        require_pharmacist(db, actor, ctx.registry)
        anonymous = params.get("aggregate") == "1" or not session.get("resident")
        revision = None if anonymous else homecare_scope.ledger_version(db)
        focus = None
        if not anonymous:
            if "revision" in params and str(params["revision"]) != str(revision):
                raise Conflict("version_conflict")
            if "detail" in params:
                focus = records.record_id(params["detail"]), records.record_id(params.get("patient"))
            if (focus or records.page_offset(params)) and "revision" not in params:
                raise Conflict("version_conflict")
        scope = params.get("scope", "all")
        patients = homecare_links.in_scope_patient_ids(db, ctx.allowed)
        if scope != "all":
            selected = homecare_scope.scope_patients(db, scope, actor=actor)
            patients = selected if patients is None else patients & selected
        source = params.get("source", "inquiry")
        if source not in ("inquiry", "record"):
            raise ValueError("bad_request")
        # Round and event IDs are local to each source. Merge only classified rows.
        counts, items = Counter(), []
        sources = (source,) if focus else ("inquiry", "record")
        for kind in sources:
            record = kind == "record"
            rows = _mine(db, patients, actor, period, focus, record)
            grouped = _events(db, rows, period[-1], record)
            totals, batch = _summary(rows, grouped, period)
            counts.update(totals)
            items.extend(batch)
        items.sort(key=lambda r: (r["implemented_on"], r["round_id"]), reverse=True)
        dates = dict(start=period[0], end=period[1], as_of=period[2])
        if anonymous:
            return dict(dates, total=len(items), counts=counts)
        page, count, offset = _page(items, params)
        if focus:
            if not page:
                raise Conflict("version_conflict")
            detail = _detail(db, ctx, page[0], grouped[focus[0]], period[-1])
            return dict(dates, actor=actor, revision=revision, detail=detail)
        return dict(dates, actor=actor, revision=revision, count=count, offset=offset, more=count > offset + len(page),
                    items=[_brief(r) for r in page], total=len(items), counts=counts)
