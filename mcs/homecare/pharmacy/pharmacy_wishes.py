"""本人と家族の希望。発言は聞き取りの原文を参照し、共有先はその都度絞り直す。"""
from __future__ import annotations

import json
import time

import homecare_links
import homecare_records as records
from homecare_store import Conflict, audit, transaction
from homecare_visits import site_today
from pharmacy_staff import require_pharmacist

_PURPOSES = ("record", "plan", "doctor", "care_manager", "carryover", "schedule", "dispensing", "organize")
_EXTERNAL = {"doctor", "care_manager"}
_LATEST = "NOT EXISTS (SELECT 1 FROM pharmacy_wishes n WHERE n.supersedes=w.wish_id)"
_SOURCE = ("speaker", "speaker_name", "certainty", "observed_on", "starts_on", "ends_on", "quote",
           "source_kind", "source_id", "source_version", "field", "start", "end", "visit_id")


def reader(db, patient, ctx):
    """The session, not a requested actor, determines access to these clinical notes."""
    session = ctx.actor_context or {}
    actor = session.get("staff_id")
    if session.get("auth_method") != "session" or type(actor) is not int:
        raise ValueError("auth_required")
    require_pharmacist(db, actor, ctx.registry)
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    records.get(db, "patient", patient)
    return actor


def writer(db, body, ctx):
    patient = records.record_id(body.get("patient"))
    if type(ctx.staff_id) is not int or ctx.actor != ctx.staff_id or body.get("actor") != ctx.actor:
        raise ValueError("actor_required")
    require_pharmacist(db, ctx.actor, ctx.registry)
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    records.get(db, "patient", patient)
    return patient


def _active(fact, today):
    return not (fact["starts_on"] and fact["starts_on"] > today or fact["ends_on"] and fact["ends_on"] < today)


def _grants(db, patient, purpose, facts):
    """Further narrow U1's checked candidates. A replaced statement needs a fresh decision, even after reimport."""
    from pharmacy_hearings import same_fact_sql

    by_id = {f["fact_id"]: f for f in facts if f["patient_id"] == patient and purpose in f["purposes"]}
    if not by_id:
        return {}
    result = dict.fromkeys(by_id, 0)
    today = site_today()
    # A change to the speaker must not restore permission for the old or replacement quote.
    # Earlier clients could have created a new root for a retired correction. Do not treat
    # a disconnected duplicate as a statement without sharing restrictions.
    same = same_fact_sql("old", "f")
    rows = db.execute(f"""
        WITH RECURSIVE lineage(id,root) AS (
            SELECT value,value FROM json_each(?)
            UNION ALL SELECT f.supersedes,l.root FROM lineage l JOIN pharmacy_hearing_facts f ON f.fact_id=l.id
            WHERE f.patient_id=? AND f.supersedes IS NOT NULL),
        blocked AS (
            SELECT l.root FROM lineage l JOIN pharmacy_hearing_facts f ON f.fact_id=l.id
            WHERE f.supersedes IS NULL AND EXISTS (
                SELECT 1 FROM pharmacy_hearing_facts old WHERE old.fact_id<f.fact_id AND {same}))
        SELECT l.root,w.*,n.wish_id AS replaced,b.root AS blocked FROM lineage l
        LEFT JOIN pharmacy_wishes w ON w.fact_id=l.id AND w.patient_id=?
        LEFT JOIN pharmacy_wishes n ON n.supersedes=w.wish_id LEFT JOIN blocked b ON b.root=l.root
        WHERE w.wish_id IS NOT NULL OR b.root IS NOT NULL ORDER BY w.wish_id""",
        (json.dumps(list(by_id)), patient, patient))
    for row in rows:
        key = row["root"]
        fact = by_id[key]
        if (row["blocked"] or row["replaced"] or row["response"] != "stated" or row["fact_id"] != key
                or row["fact_version"] != fact["version"] or not _active(fact, today)
                or purpose not in json.loads(row["purposes"])
                or purpose in _EXTERNAL and row["sharing"] != "selected"):
            result.pop(key, None)
        else:
            result[key] = row["wish_id"]
    return result


def _remaining(fact, blocked):
    offset, end = fact["start"], fact["end"]
    cursor = offset
    for first, last in blocked:
        if first > cursor:
            yield [cursor - offset, first - offset]
        cursor = max(cursor, last)
    if cursor < end:
        yield [cursor - offset, end - offset]


def permissions(db, patient, purpose, facts, *, portions=None):
    """Whole-quote permission by default. U3 also accepts demonstrably disjoint subranges."""
    from pharmacy_hearings import overlapping_facts

    if purpose not in _EXTERNAL:
        return _grants(db, patient, purpose, facts)
    selected = {f["fact_id"]: f for f in facts if f["patient_id"] == patient and purpose in f["purposes"]}
    if not selected:
        return {}
    overlaps = list(overlapping_facts(db, patient, selected))
    grants = _grants(db, patient, purpose, [*overlaps, *selected.values()])
    blocked = {}
    for other in overlaps:
        if other["withdrawn"] or other["fact_id"] not in grants or not _active(other, other["visit_date"]):
            blocked.setdefault(other["original"], []).append((other["start"], other["end"]))
    allowed = {}
    for key, fact in selected.items():
        if key not in grants or (key in blocked and portions is None):
            continue
        if portions is not None:
            ranges = list(_remaining(fact, blocked.get(key, ())))
            if not ranges:
                continue
            portions[purpose, key] = ranges
        allowed[key] = grants[key]
    return allowed


def allowed_facts(db, patient, purpose, facts):
    return set(permissions(db, patient, purpose, facts))


def _hearing_rows(db, patient, ctx, ids=None):
    import pharmacy_hearings

    return {f["fact_id"]: f for f in pharmacy_hearings.available(db, patient, "profile", ids=ids, ctx=ctx)}


def _snapshot(row, facts, today):
    item = dict(row)
    item["purposes"] = json.loads(item["purposes"])
    fact = facts.get(item["fact_id"])
    available = fact and fact["version"] == item["fact_version"]
    item["stale"] = bool(item["fact_id"] and not available)
    item["active"] = bool(available and item["response"] == "stated" and _active(fact, today))
    if item["stale"]:
        # A reference must never act as a cache of a source whose permission was lost.
        for field in ("summary", "reason", "subject_name"):
            item[field] = ""
    elif available:
        item["available_purposes"] = fact["purposes"]
        item.update({key: fact[key] for key in _SOURCE})
    return item


def _entries(db, patient, ctx, offset=0, ident=None):
    today = site_today()
    where = _LATEST
    args = [patient]
    if ident is not None:
        where = """w.wish_id IN (WITH RECURSIVE chain(id) AS (
            SELECT ? UNION ALL SELECT prev.supersedes FROM pharmacy_wishes prev JOIN chain ON prev.wish_id=chain.id
            WHERE prev.patient_id=? AND prev.supersedes IS NOT NULL) SELECT id FROM chain)"""
        args.extend([ident, patient])
    raw = list(db.execute(
        f"SELECT w.*,s.name AS author FROM pharmacy_wishes w JOIN staff s ON s.staff_id=w.actor "
        f"WHERE w.patient_id=? AND {where} ORDER BY w.wish_id DESC LIMIT 26 OFFSET ?", (*args, offset)))
    ids = [r["fact_id"] for r in raw[:25] if r["fact_id"]]
    facts = _hearing_rows(db, patient, ctx, ids) if ids else {}
    return {"items": [_snapshot(row, facts, today) for row in raw[:25]], "more": len(raw) > 25}


def current(db, patient, ctx, *, purpose="profile", on_day=None):
    """Active wishes only. The caller still owns any subsequent delivery, export or document decision."""
    reader(db, patient, ctx)
    return applicable(db, patient, purpose, on_day=on_day, ctx=ctx)


def applicable(db, patient, purpose, *, on_day=None, ctx=None):
    """Apply dates to current, authorized statements only. An earlier visit cannot revive a withdrawal."""
    rows = db.execute(f"SELECT w.* FROM pharmacy_wishes w WHERE w.patient_id=? AND {_LATEST} "
                      "AND w.response='stated' ORDER BY w.wish_id DESC", (patient,)).fetchall()
    facts = _hearing_rows(db, patient, ctx, [row["fact_id"] for row in rows]) if rows else {}
    if purpose != "profile":
        facts = {k: f for k, f in facts.items() if purpose in f["purposes"]}
    if purpose in _EXTERNAL:
        permitted = permissions(db, patient, purpose, facts.values())
        facts = {k: f for k, f in facts.items() if k in permitted}
    day = site_today() if on_day is None else on_day
    active = []
    for row in rows:
        entry = _snapshot(row, facts, day)
        if entry["active"] and (purpose == "profile" or purpose in entry["purposes"]):
            active.append(entry)
    return active


def _current_wish(db, patient, ident):
    row = db.execute(f"SELECT w.* FROM pharmacy_wishes w WHERE patient_id=? AND wish_id=? AND {_LATEST}",
                     (patient, records.record_id(ident))).fetchone()
    if not row or row["response"] == "withdrawn":
        raise Conflict("version_conflict")
    return row


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    reader(db, patient, ctx)
    revision = _revision(db, patient)
    offset = records.page_offset(params)
    if offset or "revision" in params:
        records.require_same_version({"version": revision}, records.record_id(params.get("revision")))
    if params.get("select") == "1":
        current = _current_wish(db, patient, params["id"]) if "id" in params else None
        linked = {row[0] for row in db.execute(
            "SELECT DISTINCT fact_id FROM pharmacy_wishes WHERE patient_id=? AND fact_id IS NOT NULL", (patient,))}
        facts = _hearing_rows(db, patient, ctx)
        result = {"patient_id": patient, "revision": revision, "items": [
            {key: f[key] for key in (*_SOURCE, "fact_id", "patient_id", "version", "subject", "subject_name", "purposes")}
            for f in facts.values() if f["fact_id"] not in linked and _eligible(f)]}
        if current is not None:
            # Editing the hearing can retire its source without creating a new wish revision.
            result["current"] = _snapshot(current, facts, site_today())
        return result
    ident = records.record_id(params["id"]) if "id" in params else None
    return dict(_entries(db, patient, ctx, offset, ident), patient_id=patient, revision=revision)


def _eligible(fact):
    return (fact["kind"] == "statement" and fact["subject"] in ("patient", "family")
            and (fact["subject"] != "family" or bool(fact["subject_name"].strip()))
            and (fact["speaker"] != "family" or bool(fact["speaker_name"].strip())))


def _revision(db, patient):
    return db.execute("SELECT COALESCE(MAX(wish_id),0) FROM pharmacy_wishes WHERE patient_id=?", (patient,)).fetchone()[0]


def _fields(db, patient, values, old):
    import pharmacy_hearings

    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    bad = records.unknown_fields(values, ("response", "summary", "subject", "subject_name", "fact_id", "fact_version",
                                           "sharing", "purposes", "reason"))
    response = values.get("response")
    reason = records.text_field(values, bad, "reason", 200, required=bool(old))
    if not old and reason:
        bad.append("reason")
    if response == "withdrawn" and old and not bad and values.keys() <= {"response", "reason"}:
        return {k: old[k] for k in ("subject", "subject_name", "fact_id", "fact_version")} | dict(
            response=response, summary="", sharing="unknown", purposes="[]", reason=reason)
    if response not in ("stated", "deferred", "unspecified", "unasked"):
        raise records.InvalidFields(["response"])
    sharing = values.get("sharing", "unknown")
    purposes = values.get("purposes", [])
    if (sharing not in ("unknown", "internal", "selected") or not isinstance(purposes, list)
            or any(k not in _PURPOSES for k in purposes) or len(set(purposes)) != len(purposes)
            or sharing != "selected" and _EXTERNAL.intersection(purposes)
            or response != "stated" and purposes):
        raise records.InvalidFields(["purposes"])
    summary = records.text_field(values, bad, "summary", 500)
    ident = version = None
    if response == "unasked":
        if values.get("fact_id") is not None or values.get("fact_version") is not None or summary:
            bad.append("fact_id")
        subject = values.get("subject")
        name = records.text_field(values, bad, "subject_name", 80, required=subject == "family")
        if subject not in ("patient", "family") or subject == "patient" and name:
            bad.append("subject")
    else:
        ident, version = records.record_id(values.get("fact_id")), records.record_id(values.get("fact_version"))
        fact = pharmacy_hearings.current(db, patient, ident, version, "profile")
        if not _eligible(fact) or not set(purposes).issubset(fact["purposes"]):
            bad.append("fact_id")
        subject, name = fact["subject"], fact["subject_name"]
        if (not old or old["fact_id"] != ident) and db.execute(
                "SELECT 1 FROM pharmacy_wishes WHERE patient_id=? AND fact_id=?", (patient, ident)).fetchone():
            raise Conflict("version_conflict")
    if bad:
        raise records.InvalidFields(bad)
    return dict(fact_id=ident, fact_version=version, subject=subject, subject_name=name, response=response,
                summary=summary, sharing=sharing, purposes=json.dumps(["profile", *sorted(purposes)]), reason=reason)


def write(db, body, op, ctx):
    with transaction(db):
        patient = writer(db, body, ctx)
        if records.unknown_fields(body, ("actor", "patient", "expected_version", "supersedes", "values")):
            raise records.InvalidFields(["values"])
        records.require_same_version({"version": _revision(db, patient)}, body.get("expected_version"))
        prior = body.get("supersedes")
        old = _current_wish(db, patient, prior) if prior is not None else None
        fields = _fields(db, patient, body.get("values"), old)
        fields.update(patient_id=patient, actor=ctx.actor, created_at=time.time(), supersedes=old["wish_id"] if old else None,
                      version=old["version"] + 1 if old else 1)
        ident = db.execute(f"INSERT INTO pharmacy_wishes({','.join(fields)}) "
                           f"VALUES({','.join('?' for _ in fields)})", tuple(fields.values())).lastrowid
        audit(db, ctx.actor, "pharmacy.wish.record", ident, None, fields)
        return {"record": dict(wish_id=ident, patient_id=patient, actor=ctx.actor, version=fields["version"])}
