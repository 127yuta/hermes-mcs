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
from pharmacy_receipts import local_minute

_RULES = "pharmacy_life_rules"
_FIELDS = ("weekdays", "starts_on", "ends_on", "scene", "time_band", "at_time", "place", "role", "supporter_kind",
           "supporter_id", "supporter", "external_id", "external_version", "fact_id", "fact_version", "source")
_CHOICES = {"scene": ("breakfast", "lunch", "dinner", "bedtime", "waking", "daycare", "other"),
            "time_band": ("morning", "noon", "evening", "night", "irregular", "unknown", "clock"),
            "role": ("prepare", "carry", "remind", "assist", "check", "unknown", "none")}


def _supporters(db, patient):
    return [{"supporter_kind": r["kind"], "supporter_id": r["id"], "supporter": r["name"]}
            for r in homecare_contacts.recipients(db, patient)]


def _resolve_facts(db, patient, rows, *, choices=False, ctx=None, internal_check=False):
    # Only editors offer unrelated facts as new choices. Recheck the originals on every read.
    ids = None if choices else {row["fact_id"] for row in rows if row["fact_id"]}
    available = pharmacy_hearings.available(
        db, patient, "profile", ids=ids, ctx=ctx, internal_check=internal_check,
    ) if choices or ids else []
    facts = {(f["fact_id"], f["version"]): {k: f[k] for k in ("fact_id", "version", "quote", "observed_on", "speaker")}
             for f in available}
    for row in rows:
        row["fact"] = facts.get((row["fact_id"], row["fact_version"]))
        row["stale"] = bool(row.get("stale") or row["fact_id"] and not row["fact"])
    return list(facts.values())


def _calendar(db, patient):
    return {(r["external_id"], r["version"]): r for r in external.of_patient(db, patient, include_facility=False)}


def _matches(rule, day, calendar):
    if not rule["starts_on"] <= day <= (rule["ends_on"] or "9999-12-31"):
        return False
    if rule["weekdays"] and date.fromisoformat(day).weekday() not in rule["weekdays"]:
        return False
    if rule["external_id"]:
        linked = calendar.get((rule["external_id"], rule["external_version"]))
        if not linked:
            # An older revision without a saved pattern belongs in history only.
            if not rule["external_pattern"]:
                return False
            linked = dict(json.loads(rule["external_pattern"]), active=True)
        return day in external.occurrences(linked, horizon_days=0, today=day)
    return True


def _rules(db, patient, *, day=None, changes=()):
    selection, join, args = "", "", []
    if day:
        # The original may be outside this period (including an overnight change).
        # Keep its successors so _period_versions can check each intervening edit.
        selection = """WITH RECURSIVE selected(id) AS (
            SELECT c.rule_id FROM pharmacy_life_rules c
            WHERE c.patient_id=? AND c.starts_on<=? AND (c.ends_on='' OR c.ends_on>=?)
              AND NOT EXISTS (SELECT 1 FROM pharmacy_life_rules n WHERE n.supersedes=c.rule_id)
            UNION SELECT value FROM json_each(?)
            UNION SELECT t.rule_id FROM pharmacy_life_rules t JOIN selected a ON t.supersedes=a.id
            WHERE t.patient_id=?)"""
        join = "JOIN selected ON selected.id=r.rule_id"
        args.extend((patient, day, day, json.dumps([c["rule_id"] for c in changes]), patient))
    return [dict(r) for r in db.execute(f"""{selection}
        SELECT r.*,n.rule_id IS NULL AS current,s.name AS actor_name
        FROM pharmacy_life_rules r {join} LEFT JOIN pharmacy_life_rules n ON n.supersedes=r.rule_id
        JOIN staff s ON s.staff_id=r.actor_staff_id WHERE r.patient_id=? ORDER BY r.rule_id DESC""", (*args, patient))]


def _exceptions(db, patient, *, day=None):
    where, args = "", [patient]
    if day:
        where = """AND e.day IN (?,date(?,'-1 day')) AND n.exception_id IS NULL AND e.status<>'cancelled'"""
        args.extend((day, day))
    return [dict(row) for row in db.execute(f"""SELECT e.*,r.role,r.scene,r.place,n.exception_id IS NULL AS current,
        newer.rule_id IS NOT NULL AS stale,s.name AS actor_name FROM pharmacy_life_exceptions e
        JOIN pharmacy_life_rules r USING(rule_id,patient_id) JOIN staff s ON s.staff_id=e.actor_staff_id
        LEFT JOIN pharmacy_life_rules newer ON newer.supersedes=r.rule_id
        LEFT JOIN pharmacy_life_exceptions n ON n.supersedes=e.exception_id
        WHERE e.patient_id=? {where} ORDER BY e.exception_id DESC""", args) if not day or _on_day(row, day)]


def exceptions(db, patient):
    """適用日と実時刻を保持する。患者の閲覧範囲は呼出元で確認する。"""
    patient = records.record_id(patient)
    rows = _exceptions(db, patient)
    _resolve_facts(db, patient, rows, internal_check=True)
    return rows


def _on_day(row, day):
    # Midnight is the end of the previous day, not an extra day off.
    return row["day"] == day or row["ends_at"][:10] == day and row["ends_at"][11:] > "00:00"


def _period_versions(rule, by_id):
    """Closing the period keeps exceptions within it. Never transfer them to a different assignment."""
    yield rule["rule_id"]
    while (prior := by_id.get(rule["supersedes"])) is not None:
        if not rule["ends_on"] or rule["ends_on"] >= (prior["ends_on"] or "9999-12-31"):
            break
        if any(rule[k] != prior[k] for k in _FIELDS if k != "ends_on"):
            break
        yield prior["rule_id"]
        rule = prior


def _apply(items, changes, day, rules):
    active = [c for c in changes if c["current"] and c["status"] != "cancelled" and _on_day(c, day)]
    by_id = {r["rule_id"]: r for r in rules}
    for row in items:
        # An overnight exception remains visible on the following date, but it cannot replace that day's duty.
        versions = set(_period_versions(row, by_id))
        own = [c for c in active if c["rule_id"] in versions and c["day"] == day]
        row["exceptions"] = own
        row["conflict"] = any(sum(c["status"] == state for c in own) > 1 for state in ("planned", "confirmed"))
        row["changed"] = any(c["status"] == "confirmed" for c in own)
        if row["stale"] or row["changed"] or any(c["stale"] for c in own):
            row["unconfirmed"] = True
            row["supporter"] = ""
            row["supporter_id"] = None
            row["supporter_kind"] = "unknown"
    return active


def _exception(db, patient, body, ctx, op):
    values, previous, expected = body["values"], body.get("supersedes"), body.get("expected_version")
    fields = ("rule_id", "rule_version", "day", "starts_at", "ends_at", "kind", "status", "reason", "fact_id", "fact_version")
    bad = records.unknown_fields(values, ("patient_id", *fields))
    data = {key: values.get(key) for key in fields}
    data["reason"] = records.text_field(values, bad, "reason", 200, required=True)
    day, start, end = data["day"], values.get("starts_at", ""), values.get("ends_at", "")
    if not records.calendar_date(day):
        raise records.InvalidFields(["day"])
    if not (start == end == "" or local_minute(start) and local_minute(end) and start[:10] == day and start < end
            and (date.fromisoformat(end[:10]) - date.fromisoformat(day)).days <= 1):
        bad.append("starts_at")
    data.update(starts_at=start, ends_at=end)
    if data["status"] not in ("confirmed", "planned", "cancelled") or (data["status"] == "cancelled" and previous is None):
        bad.append("status")
    if data["kind"] not in ("closed", "away", "absent", "discharge", "move", "change", "other"):
        bad.append("kind")
    if bad:
        raise records.InvalidFields(bad)
    rule = records.record_id(data["rule_id"])
    view = schedule(db, patient, day, choices=True, ctx=ctx)
    existing = [c for c in view["changes"] if c["current"] and c["day"] == day
                and c["rule_id"] == rule and c["status"] != "cancelled"]
    if previous is not None:
        old = next((c for c in existing if c["exception_id"] == records.record_id(previous)), None)
        if not old:
            raise Conflict("version_conflict")
        records.require_same_version(old, expected)
    else:
        records.require_same_version({"version": 0}, expected)
    source = next((r for r in view["items"] if r["rule_id"] == rule), None)
    if data["status"] == "cancelled":
        # Even after the base rule changed, cancellation is possible from refreshed history.
        source = next((r for r in view["rules"] if r["rule_id"] == rule), None)
        data.update(kind=old["kind"], starts_at=old["starts_at"], ends_at=old["ends_at"])
    elif not source or source["stale"]:
        raise Conflict("version_conflict")
    if not source:
        raise Conflict("version_conflict")
    records.require_same_version(source, data["rule_version"])
    if any(all(c[k] == v for k, v in data.items()) for c in existing):
        raise Conflict("version_conflict")
    _fact(db, patient, values)
    return _append(db, "pharmacy_life_exceptions", "exception_id", patient, data, previous, expected, ctx.actor, op)


def _revision(db, patient):
    return db.execute("""SELECT (SELECT coalesce(max(rule_id),0) FROM pharmacy_life_rules WHERE patient_id=?)
        + (SELECT coalesce(max(exception_id),0) FROM pharmacy_life_exceptions WHERE patient_id=?)""",
                      (patient, patient)).fetchone()[0]


def schedule(db, patient, day, *, choices=False, history=True, ctx=None):
    """Resolve the selected day, without reassigning a former supporter or expanding uncertain times."""
    if not records.calendar_date(day):
        raise records.InvalidFields(["day"])
    selected = None if choices and history else day
    changes = _exceptions(db, patient, day=selected)
    rules = _rules(db, patient, day=selected, changes=changes)
    facts = _resolve_facts(db, patient, rules + changes, choices=choices, ctx=ctx)
    calendar = _calendar(db, patient) if not selected or any(r["external_id"] for r in rules) else {}
    for row in rules:
        row["weekdays"] = json.loads(row["weekdays"])
        if row["external_id"] and (row["external_id"], row["external_version"]) not in calendar:
            row["stale"] = True
        row["unconfirmed"] = row["stale"] or row["supporter_kind"] == "unknown" or row["role"] == "unknown"
    items = [dict(r) for r in rules if r["current"] and _matches(r, day, calendar)]
    for r in rules + items:
        r.pop("external_pattern")
    result = dict(patient_id=patient, day=day, items=items, exceptions=_apply(items, changes, day, rules))
    if choices and not history:
        # Daily editors need the unmodified rule and the same whole-patient revision as a write.
        used = {r["rule_id"] for r in items + result["exceptions"]}
        result.update(day_only=True, rules=[r for r in rules if r["rule_id"] in used],
                      facts=facts, revision=_revision(db, patient))
    elif choices:
        result.update(rules=rules, supporters=_supporters(db, patient), facts=facts,
                      changes=changes, revision=(rules[0]["rule_id"] if rules else 0) + (changes[0]["exception_id"] if changes else 0),
                      external=[{k: e[k] for k in ("external_id", "version", "kind", "rule", "weekday", "start_date",
                                                   "end_date", "start_time", "end_time")} for e in calendar.values()])
    return result


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    records.get(db, "patient", patient)
    return schedule(db, patient, params.get("day", homecare_visits.site_today()),
                    choices=True, history=params.get("view") != "day", ctx=ctx)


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
        if type(data["external_id"]) is not int or type(data["external_version"]) is not int:
            raise Conflict("version_conflict")
        linked = _calendar(db, patient).get((data["external_id"], data["external_version"]))
        if not linked:
            raise Conflict("version_conflict")
        data["external_pattern"] = json.dumps({k: linked[k] for k in ("rule", "weekday", "start_date", "end_date")},
                                              separators=(",", ":"))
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
    records.require_same_version({"version": _revision(db, patient)}, body.get("revision"))
    if op == "life-exception.save":
        return _exception(db, patient, body, ctx, op)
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
        data = {k: old[k] for k in (*_FIELDS, "external_pattern")}
        data["ends_on"] = end
    else:
        data = _rule(db, patient, values)
    if any(all(r[k] == v for k, v in data.items()) for r in current):
        raise Conflict("version_conflict")
    return _append(db, _RULES, "rule_id", patient, data, previous, version, ctx.actor, op)


def write(db, body, op, ctx):
    return write_once(db, body, op, ctx, _store)


def write_once(db, body, op, ctx, store):
    """分担、個別日の変更、履行記録の患者・職員・再送を同じ手順で確認する。"""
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
        return homecare_write_requests.once(db, "pharmacy/" + op, body, lambda clean: store(db, patient, clean, ctx, op),
                                            staff_id=ctx.staff_id, allowed=ctx.allowed, registry=ctx.registry)
