"""患者ごとに原資料の版を読み直し、人が対象を指定した確認だけを記録する。"""
from datetime import datetime
import json
import sqlite3
import time

import homecare_links
import homecare_records as records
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


def _event(row):
    event = dict(row)
    for key in ("sources", "scope"):
        event[key] = json.loads(event[key])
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
    return [_event(r) for r in db.execute(sql + " ORDER BY r.review_id DESC", args)]


def _publication(patient, ctx):
    read = getattr(ctx.care_events, "patient_read", None)
    if read:
        try:
            found = read(patient, patient_state_sources.reports)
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


def _identify(row, patient, link):
    source = row["source"]
    # No text, observation or judgement survives a change of the patient's room association.
    source["link"] = link
    row["key"] = payload_hash([patient, source])
    row["version"] = 1
    row["confirmation"] = None
    row["needs_review"] = False


def _material(db, patient, ctx, *, observations=None):
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    records.get(db, "patient", patient)
    data = _publication(patient, ctx)
    available = table_exists(db, "pharmacy_state_reviews")
    events = _events(db, patient) if available else []
    links = homecare_links.room_history_heads(db, projects=data["rooms"])
    confirmed = {event["subject_key"]: event for event in events if event["kind"] == "confirm"}
    prior = {(r["kind"], r["row_key"], r["source_id"], r["link"], e["item"]) for e in confirmed.values()
             for r in e["sources"]}
    data["items"].extend(witnesses.observations(db, patient, observations))
    for row in data["items"]:
        source = row["source"]
        _identify(row, patient, links.get(source["row_key"], 0))
        event = confirmed.get(row["key"])
        if event and event["sources"] == [source]:
            row["confirmation"] = dict(event["scope"], method=event["decision"], method_label=_METHODS[event["decision"]],
                                       actor=event["actor"], actor_name=event["actor_name"], at=event["created_at"])
            row["version"] = event["version"] + 1
        elif (source["kind"], source["row_key"], source["source_id"], source["link"], row["item"]) in prior:
            row["needs_review"] = True
    data["items"].sort(key=lambda row: (row["observed_day"] or "", row["recorded_at"] or 0, row["key"]), reverse=True)
    witnesses.cancelled_pairs(db, patient, data["items"], events)
    pairs = comparisons.comparisons(data["items"], events)
    data.update(patient_id=patient, available=available, pairs=pairs, reviews=[], changes=[],
                conflicts=[pair for pair in pairs if pair["pending"]])
    data["periods"] = baselines.periods(db, patient) if data["items"] else []
    data["reviews"] = rechecks.pending(data["items"], data["periods"], events)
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
    data, _ = _material(db, patient, ctx, observations=observations)
    return {k: data[k] for k in ("status", "conflicts", "reviews", "changes")}


def _view_key(data):
    # A still-visible citation must not leave a withdrawn second citation or comparison on screen.
    return payload_hash([data["patient_id"], data["status"], (data.get("snapshot") or {}).get("generation_id"),
                         [(row["key"], row["version"]) for row in data["items"]],
                         [(pair["key"], pair["version"]) for pair in data["pairs"] if pair.get("resolution")],
                         [(check["key"], check["status"]) for check in data["reviews"]],
                         [change["key"] for change in data["changes"]]])


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    data, _ = _material(db, patient, ctx)
    identity = {"patient_id": patient, "view_key": _view_key(data)}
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
    return result


def _first(data):
    """Keep every live comparison and outstanding reason, plus the latest twenty observations."""
    used = {row["key"] for row in data["items"][:20]}
    used.update(row["key"] for row in data["items"] if row.get("needs_review") or row.get("counterpart_cancelled"))
    used.update(_references(data))
    data["items"] = [row for row in data["items"] if row["key"] in used]
    data["pairs"] = [pair for pair in data["pairs"] if all(key in used for key in pair["rows"])]
    for group in data["baselines"]:
        group["candidates"] = [key for key in group["candidates"] if key in used]


def _screen(data):
    data["total"] = len(data["items"])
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
        material, _ = _material(db, patient, ctx)
    except (sqlite3.OperationalError, OSError):
        data["state_comparison"] = {"patient_id": patient, "status": "unavailable"}
        return
    projects = channel.get("project_ids") or [channel["project_id"]]
    if material.get("snapshot") != data["snapshot"] or set(material["rooms"]) != set(projects):
        data["state_comparison"] = {"patient_id": patient, "status": "unavailable"}
        return
    material["view_key"] = _view_key(material)
    data["state_comparison"] = _brief(_screen(material))


def _references(data):
    used = {key for pair in data["pairs"] if pair["pending"] for key in pair["rows"]}
    used.update(key for check in data["reviews"] for key in check["rows"])
    for group in data["baselines"]:
        if group["active"]:
            used.update(r["key"] for r in group["active"]["scope"]["observations"])
    used.update(c["current"] for c in data["changes"])
    return used


def _brief(data):
    used = _references(data)
    data.pop("total")
    for group in data["baselines"]:
        group["candidates"] = []
    data["pairs"] = [pair for pair in data["pairs"] if pair["pending"]]
    data["items"] = [row for row in data["items"] if row["key"] in used]
    return data


def _decision(data, body, kind):
    values, decision = body.get("values"), body.get("decision")
    if not isinstance(values, dict) or not isinstance(decision, str):
        raise records.InvalidFields(["values"])
    if kind == "resolve":
        pair = _selected(data["pairs"], body.get("key"))
        records.require_same_version(pair, body.get("expected_version"))
        return comparisons.resolve(pair, decision, values)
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
    return row["item"], [row["source"]], _confirmation(row, values, decision)


def write(db, body, op, ctx):
    """One optimistic stream per decision. A resend with the old version cannot append again."""
    with transaction(db):
        if (type(body.get("actor")) is not int or body["actor"] != ctx.actor
                or ctx.staff_id is not None and (type(ctx.staff_id) is not int or ctx.staff_id != ctx.actor)):
            raise ValueError("actor_required")
        require_pharmacist(db, ctx.actor, ctx.registry)
        bad = records.unknown_fields(body, ("patient", "actor", "key", "expected_version", "decision", "reason", "values"))
        kind = op.removeprefix("state.")
        reason = records.text_field(body, bad, "reason", 500, required=kind != "confirm")
        if bad:
            raise records.InvalidFields(bad)
        patient = records.record_id(body.get("patient"))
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
