"""患者ごとに原資料の版を読み直し、人が対象を指定した確認だけを記録する。"""
from datetime import datetime
import json
import sqlite3
import time

import homecare_links
import homecare_records as records
import homecare_scope
import homecare_visits
from homecare_store import Conflict, audit, transaction
from mcs_util import payload_hash
import patient_state_sources
import pharmacy_state_baselines as baselines
import pharmacy_state_changes
import pharmacy_state_comparisons as comparisons
import pharmacy_state_rechecks as rechecks
import pharmacy_state_witnesses as witnesses
from pharmacy_staff import require_pharmacist
from site_time import JST
from snapshot_access import table_exists

_METHODS = {"direct": "現認", "family": "家族申告", "self": "本人申告", "staff": "職員申告", "record": "記録照合"}
_ROLE = ("prepare", "carry", "remind", "assist", "check", "unknown", "none")
_SCENE = ("breakfast", "lunch", "dinner", "bedtime", "waking", "daycare", "daytime", "other", "unknown")
_FIELDS = {"target": 100, "place": 80, "scene": 20, "role": 20, "informant": 80, "observed_at": 16,
           "starts_on": 10, "ends_on": 10, "value": 100, "unit": 30, "denominator": 80,
           "scale": 80, "condition": 100}
_REQUIRED = ("target", "place", "scene", "role", "informant")


def _event(row, *, current):
    event = dict(row)
    for key in ("sources", "scope"):
        event[key] = json.loads(event[key])
    if event["kind"] == "confirm":
        single = event["scope"].pop("_single_fact", False)
        if current:
            event["single_fact"] = single
    elif event["kind"] == "resolve":
        rows = event["scope"].pop("_single_rows", ())
        if current:
            event["single_rows"] = rows
    return event


def _events(db, patient, *, history=None):
    sql = ("SELECT r.*,s.name AS actor_name FROM pharmacy_state_reviews r JOIN staff s ON s.staff_id=r.actor "
           "WHERE r.patient_id=?")
    if history is None:
        sql += (" AND NOT EXISTS(SELECT 1 FROM pharmacy_state_reviews n WHERE n.patient_id=r.patient_id "
                "AND n.kind=r.kind AND n.subject_key=r.subject_key AND n.version>r.version)")
        args = (patient,)
    else:
        sql += " AND r.item=?"
        args = (patient, history)
    return [_event(r, current=history is None) for r in db.execute(sql + " ORDER BY r.review_id DESC", args)]


def _publication(db, patient, ctx, *, limit=None, detail=None, events=()):
    read = getattr(ctx.care_events, "patient_read", None)
    if read:
        references = {(source["row_key"], source["link"], source["kind"], source["source_id"], event["item"])
                      for event in events for source in event["sources"] if source["kind"] != "observation"}
        confirmed = {event["subject_key"] for event in events if event["kind"] == "confirm"}
        try:
            found = read(patient, patient_state_sources.reports, ledger_patient=patient, limit=limit, detail=detail,
                         references=references, confirmed=confirmed,
                         link_heads=lambda projects: homecare_links.channel_history_heads(db, projects))
        except (OSError, sqlite3.Error):
            found = None
        if found is not None:
            return found
    return dict(items=[], rooms={}, status="unavailable")


def _observed(value):
    if not value or records.calendar_date(value):
        return True
    try:
        return len(value) == 16 and datetime.strptime(value, "%Y-%m-%dT%H:%M").isoformat(timespec="minutes") == value
    except ValueError:
        return False


def _confirmation(row, values, method):
    bad = records.unknown_fields(values, _FIELDS)
    scope = {key: records.text_field(values, bad, key, limit, required=key in _REQUIRED) for key, limit in _FIELDS.items()}
    if method not in _METHODS:
        bad.append("decision")
    if scope["scene"] not in _SCENE or scope["role"] not in _ROLE:
        bad.append("scene")
    start, end, when = (scope[key] for key in ("starts_on", "ends_on", "observed_at"))
    if (start or end) and not (records.calendar_date(start) and records.calendar_date(end) and start <= end):
        bad.append("starts_on")
    if (not _observed(when) or when > datetime.now(JST).isoformat(timespec="minutes")
            or row["observed_day"] and when[:10] != row["observed_day"]):
        bad.append("observed_at")
    if bad:
        raise records.InvalidFields(bad)
    return dict(scope, precision="minute" if "T" in when else "day" if when else "unknown")


def _identify(row, patient, link, *, indexed):
    source = row["source"]
    # No text, observation or judgement survives a change of the patient's room association.
    # The publication index already binds its key to this patient, source and link.
    if not indexed or source.get("link") != link:
        source["link"] = link
        row["key"] = payload_hash([patient, source])
    row["version"] = 1
    row["confirmation"] = None
    row["needs_review"] = False


def _sources(db, patient, ctx, *, observations=None, reference=False, first=False, detail=None):
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    records.get(db, "patient", patient)
    available = table_exists(db, "pharmacy_state_reviews")
    # Reviews are append-only. A detail lookup needs the current edition, not every past decision.
    events = _events(db, patient) if available and not reference else []
    head = events[0]["review_id"] if events else None
    if available and reference:
        head = db.execute("SELECT MAX(review_id) FROM pharmacy_state_reviews WHERE patient_id=?", (patient,)).fetchone()[0]
    physical = list(witnesses.observations(db, patient, observations))
    data = _publication(db, patient, ctx, limit=20 if first else None, detail=detail, events=events if first else ())
    links = data.pop("links", None)
    if links is None:
        links = homecare_links.channel_history_heads(db, data["rooms"])
    editions = data.pop("editions", {})
    if "total" in data:
        data["total"] += len(physical)
    data["items"].extend(physical)
    for row in data["items"]:
        project = row["source"]["row_key"]
        _identify(row, patient, links.get(project, 0), indexed=project in editions and "witness" not in row)
    # Include all currently accessible citations, even when the first page omits some. Changes to
    # another source, the care period or the effective day must invalidate the open comparison.
    periods = baselines.periods(db, patient) if head and data["items"] else []
    data.update(patient_id=patient, available=available, periods=periods)
    data["view_key"] = payload_hash([patient, data["status"], (data.get("snapshot") or {}).get("generation_id"),
                                     sorted(links.items()), head, periods, homecare_visits.site_today(),
                                     sorted(editions.items()), sorted(row["key"] for row in
                                                                     (physical if editions else data["items"]))])
    return data, events, links


def _material(db, patient, ctx, *, observations=None, first=False):
    data, events, links = _sources(db, patient, ctx, observations=observations, first=first)
    confirmed = {event["subject_key"]: event for event in events if event["kind"] == "confirm"}
    prior = rechecks.prior_scopes(data["items"], confirmed.values())
    for row in data["items"]:
        source = row["source"]
        event = confirmed.get(row["key"])
        if event and event["sources"] == [source]:
            row["confirmation"] = dict(event["scope"], method=event["decision"], method_label=_METHODS[event["decision"]],
                                       actor=event["actor"], actor_name=event["actor_name"], at=event["created_at"])
            row["version"] = event["version"] + 1
        elif row["key"] in prior:
            row["needs_review"] = True
    data["items"].sort(key=lambda row: (row["observed_day"] or "", row["recorded_at"] or 0, row["key"]), reverse=True)
    successors = witnesses.cancelled_pairs(db, patient, data["items"], events, rooms=data["rooms"],
                                            links=links, status=data["status"])
    # Keep adjacency over the full sequence. Without any human decisions only witnessed
    # observations can conflict. Never cut off a past decision or a pending comparison.
    visible = None
    if first and not events and len(data["items"]) > 20:
        visible = {row["key"] for row in data["items"][:20]}
        visible.update(row["key"] for row in data["items"] if "witness" in row)
    pairs = comparisons.comparisons(data["items"], events, visible=visible, successors=successors,
                                    adjacent=data.pop("adjacent", None))
    data.update(pairs=pairs, conflicts=[pair for pair in pairs if pair["pending"]])
    data["reviews"] = rechecks.pending(data["items"], data["periods"], events, prior)
    disputed = {key for pair in data["conflicts"] for key in pair["rows"]}
    for row in data["items"]:
        row["disputed"] = row["key"] in disputed
    data["baselines"] = baselines.groups(patient, data["items"], events, data["periods"], links)
    data["changes"] = pharmacy_state_changes.changes(data)
    return data, events


def _selected(rows, key):
    if not isinstance(key, str) or len(key) != 64:
        raise records.InvalidFields(["key"])
    row = next((row for row in rows if row["key"] == key), None)
    if row is None:
        raise Conflict("version_conflict")
    return row


def summary(db, patient, ctx, *, observations=None):
    """Only current, scoped references for visit preparation and problem candidates."""
    data, _ = _material(db, patient, ctx, observations=observations, first=True)
    return {k: data[k] for k in ("status", "conflicts", "reviews", "changes")}


def _patient(db, params, signed_in):
    patient = records.record_id(params.get("patient"))
    actor = records.record_id(params["actor"]) if params.get("actor") is not None else signed_in
    if signed_in is not None and actor != signed_in:
        raise ValueError("actor_required")
    visible = homecare_scope.visit_filter(db, params.get("scope", "all"), actor=actor)
    if visible is not None and patient not in visible:
        raise ValueError("bad_scope")
    return patient


def read(db, params, ctx):
    patient = _patient(db, params, (getattr(ctx, "actor_context", None) or {}).get("staff_id"))
    if "detail" in params or "history" in params:
        detail = params.get("detail")
        if "detail" in params and (not isinstance(detail, str) or len(detail) != 64):
            raise records.InvalidFields(["key"])
        data, _, _ = _sources(db, patient, ctx, reference=True, detail=detail)
    else:
        data, _ = _material(db, patient, ctx, first="archive" not in params)
    identity = {"patient_id": patient, "view_key": data["view_key"]}
    if data.get("snapshot"):
        identity["snapshot"] = data["snapshot"]
    if "detail" in params:
        row = _selected(data["items"], params["detail"])
        if "witness" in row:
            return dict(identity, key=row["key"], original=witnesses.original(db, patient, row["source"]))
        post = ctx.care_events.patient_read(patient, patient_state_sources.original, source=row["source"])
        if not post or row["text"] not in post["body_text"]:
            raise Conflict("version_conflict")
        return dict(identity, key=row["key"], original=post)
    if "history" in params:
        rows = [row for row in data["items"] if row["item"] == params["history"]]
        if not rows or not data["available"]:
            raise Conflict("version_conflict")
        visible = [row["source"] for row in rows]
        history = [event for event in _events(db, patient, history=params["history"])
                   if all(source in visible for source in event["sources"])]
        return dict(identity, item=params["history"], history=history)
    # The screen already has these source rows, including their citations. Do not send them twice.
    if "archive" in params and params["archive"] != "1":
        raise ValueError("bad_request")
    result = _screen(data)
    result.update(identity)
    if "archive" not in params and len(result["items"]) > 20:
        _first(result)
    patient_state_sources.expand(result["items"])
    return result


def _first(data):
    """Keep every live comparison and outstanding reason, plus the latest twenty observations."""
    used = {row["key"] for row in data["items"][:20]}
    used.update(_references(data))
    data["items"] = [row for row in data["items"] if row["key"] in used]
    data["pairs"] = [pair for pair in data["pairs"] if all(key in used for key in pair["rows"])]
    for group in data["baselines"]:
        group["candidates"] = [key for key in group["candidates"] if key in used]


def _screen(data):
    data.setdefault("total", len(data["items"]))
    data.pop("snapshot", None)
    data.pop("conflicts")
    data.pop("periods")
    for group in data["baselines"]:
        group["candidates"] = [row["key"] for row in group["candidates"]]
        group.pop("members")
    for review in data["reviews"] + data["changes"]:
        review.pop("sources")
    for pair in data["pairs"]:
        pair.pop("sources")
    return data


def supplement(db, ctx, patient, channel, data):
    """Add only the current patient's comparison to an already authorized visit brief."""
    if not getattr(ctx.care_events, "patient_read", None) or not data.get("snapshot"):
        return
    try:
        material, _ = _material(db, patient, ctx, first=True)
    except (sqlite3.OperationalError, OSError):
        data["state_comparison"] = {"patient_id": patient, "status": "unavailable"}
        return
    projects = channel.get("project_ids") or [channel["project_id"]]
    if material.get("snapshot") != data["snapshot"] or set(material["rooms"]) != set(projects):
        data["state_comparison"] = {"patient_id": patient, "status": "unavailable"}
        return
    data["state_comparison"] = _brief(_screen(material))


def _references(data):
    used = {key for pair in data["pairs"] if pair["pending"] for key in pair["rows"]}
    used.update(row["key"] for row in data["items"] if row.get("needs_review")
                or row.get("counterpart_cancelled") or row.get("counterpart_missing"))
    used.update(key for check in data["reviews"] for key in check["rows"])
    for group in data["baselines"]:
        if group["active"]:
            used.update(r["key"] for r in group["active"]["scope"]["observations"])
    used.update(c["current"] for c in data["changes"])
    used.update(key for c in data["changes"] for key in c.get("undated", ()))
    return used


def _brief(data):
    used = _references(data)
    data.pop("total")
    for group in data["baselines"]:
        group["candidates"] = []
    data["pairs"] = [pair for pair in data["pairs"] if pair["pending"]]
    data["items"] = [row for row in data["items"] if row["key"] in used]
    patient_state_sources.expand(data["items"])
    return data


def _single_rows(data):
    # Only a complete publication at decision time establishes the original cardinality.
    if data["status"] != "ok":
        return set()
    return {r["key"] for r in comparisons.post_replacements(data["items"]).values()}


def _decision(data, body, kind):
    values, decision = body.get("values"), body.get("decision")
    if not isinstance(values, dict) or not isinstance(decision, str):
        raise records.InvalidFields(["values"])
    if kind == "resolve":
        pair = _selected(data["pairs"], body.get("key"))
        records.require_same_version(pair, body.get("expected_version"))
        item, sources, scope = comparisons.resolve(pair, decision, values)
        scope["_single_rows"] = sorted(_single_rows(data).intersection(pair["rows"]))
        return item, sources, scope
    if kind == "review":
        row = _selected(data["reviews"], body.get("key"))
        records.require_same_version(row, body.get("expected_version"))
        return rechecks.recheck(row, decision, values)
    if kind == "baseline":
        group = _selected(data["baselines"], body.get("key"))
        records.require_same_version(group, body.get("expected_version"))
        return baselines.choose(group, values, decision, data["periods"])
    if kind != "confirm":
        raise ValueError("bad_request")
    row = _selected(data["items"], body.get("key"))
    records.require_same_version(row, body.get("expected_version"))
    if "witness" in row:
        raise records.InvalidFields(["key"])
    scope = _confirmation(row, values, decision)
    scope["_single_fact"] = row["key"] in _single_rows(data)
    return row["item"], [row["source"]], scope


def write(db, body, op, ctx):
    """One optimistic stream per decision. A resend with the old version cannot append again."""
    with transaction(db):
        if (type(body.get("actor")) is not int or body["actor"] != ctx.actor
                or ctx.staff_id is not None and (type(ctx.staff_id) is not int or ctx.staff_id != ctx.actor)):
            raise ValueError("actor_required")
        require_pharmacist(db, ctx.actor, ctx.registry)
        bad = records.unknown_fields(body, ("patient", "actor", "scope", "key", "expected_version", "decision", "reason", "values"))
        kind = op.removeprefix("state.")
        reason = records.text_field(body, bad, "reason", 500, required=kind != "confirm")
        if bad:
            raise records.InvalidFields(bad)
        patient = _patient(db, body, ctx.actor)
        data, _ = _material(db, patient, ctx)
        if not data["available"]:
            raise Conflict("version_conflict")
        item, sources, scope = _decision(data, body, kind)
        version = body["expected_version"]
        stamp = time.time()
        key = db.execute(
            "INSERT INTO pharmacy_state_reviews(patient_id,kind,subject_key,version,item,sources,scope,decision,reason,actor,"
            "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (patient, kind, body["key"], version, item, json.dumps(sources, ensure_ascii=False),
             json.dumps(scope, ensure_ascii=False), body["decision"], reason, ctx.actor, stamp)).lastrowid
        receipt = dict(patient_id=patient, review_id=key, key=body["key"], version=version, item=item, created_at=stamp)
        audit(db, ctx.actor, "pharmacy." + op, key, None, receipt)
        return receipt
