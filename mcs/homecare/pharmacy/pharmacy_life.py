"""生活場面ごとの分担。曜日と期間は訪問希望・外部予定とは独立して保持する。"""
from datetime import date
import json
import time

import homecare_auth
import homecare_contacts
import homecare_external_visits as external
import homecare_links
import homecare_records as records
from homecare_store import Conflict, audit, transaction
import homecare_visits
import homecare_write_requests
import pharmacy_hearings

_RULES = "pharmacy_life_rules"
_FIELDS = ("weekdays", "starts_on", "ends_on", "scene", "time_band", "at_time", "place", "role", "supporter_kind",
           "supporter_id", "supporter", "external_id", "external_version", "fact_id", "fact_version", "source")
_CHOICES = {"scene": ("breakfast", "lunch", "dinner", "bedtime", "waking", "daycare", "other"),
            "time_band": ("morning", "noon", "evening", "night", "irregular", "unknown", "clock"),
            "role": ("prepare", "carry", "remind", "assist", "check", "unknown", "none")}


def _supporters(db, patient):
    return [{"supporter_kind": r["kind"], "supporter_id": r["id"], "supporter": r["name"]}
            for r in homecare_contacts.recipients(db, patient)]


def _sources(db, patient):
    return {(f["fact_id"], f["version"]): {k: f[k] for k in ("fact_id", "version", "quote", "observed_on", "speaker")}
            for f in pharmacy_hearings.available(db, patient, "profile")}


def _calendar(db, patient):
    return {(r["external_id"], r["version"]): r for r in external.of_patient(db, patient, include_facility=False)}


def _matches(rule, day, calendar):
    if not rule["starts_on"] <= day <= (rule["ends_on"] or "9999-12-31"):
        return False
    if rule["weekdays"] and date.fromisoformat(day).weekday() not in rule["weekdays"]:
        return False
    if rule["external_id"]:
        linked = calendar.get((rule["external_id"], rule["external_version"]))
        # Preserve the original period as a question if the external schedule moved.
        return not linked or day in external.occurrences(linked, horizon_days=0, today=day)
    return True


def _rules(db, patient, facts, calendar):
    rows = [dict(r) for r in db.execute("""SELECT r.*,n.rule_id IS NULL AS current,s.name AS actor_name
        FROM pharmacy_life_rules r LEFT JOIN pharmacy_life_rules n ON n.supersedes=r.rule_id
        JOIN staff s ON s.staff_id=r.actor_staff_id WHERE r.patient_id=? ORDER BY r.rule_id DESC""", (patient,))]
    for row in rows:
        row["weekdays"] = json.loads(row["weekdays"])
        row["fact"] = facts.get((row["fact_id"], row["fact_version"]))
        row["stale"] = bool((row["fact_id"] and not row["fact"]) or (
            row["external_id"] and (row["external_id"], row["external_version"]) not in calendar))
        row["unconfirmed"] = row["stale"] or row["supporter_kind"] == "unknown" or row["role"] == "unknown"
    return rows


def schedule(db, patient, day, *, choices=False):
    """Resolve the selected day, without reassigning a former supporter or expanding uncertain times."""
    if not records.calendar_date(day):
        raise records.InvalidFields(["day"])
    facts, calendar = _sources(db, patient), _calendar(db, patient)
    rules = _rules(db, patient, facts, calendar)
    items = [r for r in rules if r["current"] and _matches(r, day, calendar)]
    result = dict(patient_id=patient, day=day, items=items)
    if choices:
        result.update(rules=rules, supporters=_supporters(db, patient), facts=list(facts.values()),
                      revision=rules[0]["rule_id"] if rules else 0,
                      external=[{k: e[k] for k in ("external_id", "version", "kind", "rule", "weekday", "start_date",
                                                   "end_date", "start_time", "end_time")} for e in calendar.values()])
    return result


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    records.get(db, "patient", patient)
    return schedule(db, patient, params.get("day", homecare_visits.site_today()), choices=True)


def _fact(db, patient, values):
    if values.get("fact_id") is None and values.get("fact_version") is None:
        return
    pharmacy_hearings.current(db, patient, values.get("fact_id"), values.get("fact_version"), "profile")


def _rule(db, patient, values):
    bad = records.unknown_fields(values, ("patient_id", *_FIELDS))
    data = {k: values.get(k) for k in _FIELDS}
    for k in _CHOICES:
        if data[k] not in _CHOICES[k]:
            bad.append(k)
    for key, limit in (("place", 80), ("source", 200), ("at_time", 5), ("ends_on", 10), ("supporter", 400)):
        data[key] = records.text_field(values, bad, key, limit, required=key == "place")
    if not (data["source"] or data["fact_id"] or data["external_id"]):
        bad.append("source")
    start, end, days = data["starts_on"], data["ends_on"], data["weekdays"]
    if not records.calendar_date(start) or end and not (records.calendar_date(end) and start <= end):
        bad.append("starts_on")
    if (not isinstance(days, list) or any(type(i) is not int or not 0 <= i <= 6 for i in days)
            or len(set(days)) != len(days) or not days and not data["external_id"] and start != end):
        bad.append("weekdays")
    if (not records.clock_time(data["at_time"]) if data["time_band"] == "clock" else bool(data["at_time"])):
        bad.append("at_time")
    if (data["role"] == "none") != (data["supporter_kind"] == "none"):
        bad.append("role")
    if data["supporter_kind"] in ("none", "unknown"):
        if data["supporter_id"] is not None or data["supporter"]:
            bad.append("supporter")
    else:
        if type(data["supporter_id"]) is not int or not any(all(data[k] == v for k, v in r.items())
                                                            for r in _supporters(db, patient)):
            raise Conflict("version_conflict")
    if data["external_id"] is not None or data["external_version"] is not None:
        if (type(data["external_id"]) is not int or type(data["external_version"]) is not int
                or (data["external_id"], data["external_version"]) not in _calendar(db, patient)):
            raise Conflict("version_conflict")
    if bad:
        raise records.InvalidFields(bad)
    _fact(db, patient, values)
    data["weekdays"] = json.dumps(sorted(days))
    return data


def _append(db, table, key, patient, data, previous, version, actor, op):
    row = dict(data, patient_id=patient, supersedes=previous, version=version + 1, actor_staff_id=actor, created_at=time.time())
    ident = db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' for _ in row)})",
                       tuple(row.values())).lastrowid
    record = {key: ident, "version": row["version"], "patient_id": patient}
    audit(db, actor, "pharmacy." + op, ident, None, {**record, "patient_id": patient, "supersedes": previous})
    return {"record": record}


def _store(db, patient, body, ctx, op):
    version, previous = body.get("expected_version"), body.get("supersedes")
    last = db.execute("SELECT coalesce(max(rule_id),0) FROM pharmacy_life_rules WHERE patient_id=?", (patient,)).fetchone()[0]
    records.require_same_version({"version": last}, body.get("revision"))
    current = db.execute("""SELECT * FROM pharmacy_life_rules r WHERE patient_id=?
        AND NOT EXISTS(SELECT 1 FROM pharmacy_life_rules n WHERE n.supersedes=r.rule_id)""", (patient,)).fetchall()
    if previous is not None:
        old = next((r for r in current if r["rule_id"] == records.record_id(previous)), None)
        if not old:
            raise Conflict("version_conflict")
        records.require_same_version(old, version)
    else:
        records.require_same_version({"version": 0}, version)
    values = body["values"]
    if previous is not None and set(values) == {"patient_id", "ends_on"}:
        end = values["ends_on"]
        if not records.calendar_date(end) or end < old["starts_on"] or old["ends_on"] and end > old["ends_on"]:
            raise records.InvalidFields(["ends_on"])
        data = {k: old[k] for k in _FIELDS}
        data["ends_on"] = end
    else:
        data = _rule(db, patient, values)
    if any(all(r[k] == v for k, v in data.items()) for r in current):
        raise Conflict("version_conflict")
    return _append(db, _RULES, "rule_id", patient, data, previous, version, ctx.actor, op)


def write(db, body, op, ctx):
    with transaction(db):
        homecare_auth.require_level("nonclinical_write")
        if (type(body.get("actor")) is not int or body["actor"] != ctx.actor
                or ctx.staff_id is not None and ctx.staff_id != ctx.actor):
            raise ValueError("actor_required")
        records.require_actor(db, ctx.actor)
        if not isinstance(body.get("values"), dict) or records.unknown_fields(
                body, ("actor", "request_key", "values", "expected_version", "revision", "supersedes")):
            raise records.InvalidFields(["values"])
        patient = records.record_id(body["values"].get("patient_id"))
        homecare_links.require_patient_scope(db, patient, ctx.allowed)
        records.get(db, "patient", patient)
        return homecare_write_requests.once(db, "pharmacy/" + op, body, lambda clean: _store(db, patient, clean, ctx, op),
                                            staff_id=ctx.staff_id, allowed=ctx.allowed, registry=ctx.registry)
