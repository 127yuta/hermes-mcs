"""同一患者・同一窓口の未解決用件。相手の名前、代表番号、自由記載からは結合しない。"""
from __future__ import annotations

import hashlib
import json

import homecare_contacts as contacts
from homecare_modules import read_hook
import homecare_notices as notices
import homecare_records as records
from homecare_store import Conflict
import homecare_visits as visits

PAGE = 25
LIMIT = 10


def _stamp(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _recipient_version(db, patient, recipient, today):
    """A rename, reassignment, or change back to an earlier number invalidates a selection."""
    kind, ident = recipient["kind"], recipient["id"]
    if kind == "patient":
        revisions = db.execute("SELECT version FROM patients WHERE patient_id=?", (patient,))
    elif kind == "keyperson":
        revisions = db.execute("SELECT version FROM patient_keypersons WHERE patient_id=? AND keyperson_id=?",
                               (patient, ident))
    elif kind == "organization":
        revisions = db.execute(
            "SELECT c.version,o.version,r.link_id,r.version FROM organization_contacts c "
            "JOIN organizations o USING(organization_id) JOIN patient_organizations r USING(organization_id) "
            "WHERE c.contact_id=? AND r.patient_id=? AND r.started_on<=? AND (r.ended_on IS NULL OR r.ended_on>=?) "
            "ORDER BY r.link_id", (ident, patient, today, today))
    else:
        revisions = db.execute(
            "SELECT c.version,f.version,r.residency_id,r.version FROM facility_contacts c "
            "JOIN facilities f USING(facility_id) JOIN patient_residencies r USING(facility_id) "
            "WHERE c.contact_id=? AND r.patient_id=? AND r.started_on<=? AND (r.ended_on IS NULL OR r.ended_on>=?) "
            "ORDER BY r.residency_id", (ident, patient, today, today))
    return _stamp(patient, recipient, [tuple(row) for row in revisions])


def _person(db, patient, params, today):
    kind, ident = params.get("recipient_kind"), records.record_id(params.get("recipient_id"))
    person = next((r for r in contacts.recipients(db, patient, today=today)
                   if (r["kind"], r["id"]) == (kind, ident)), None)
    if not person:
        raise Conflict("version_conflict")
    return person, _recipient_version(db, patient, person, today)


def _carryovers(db, patient):
    """A handover is never matched by its wording. A new mark or a moved visit changes its version."""
    return {r["carryover_id"]: dict(r) for r in db.execute(
        "SELECT c.carryover_id,c.body,v.visit_date,v.version||':'||COALESCE(m.mark_version,0) AS source_version "
        "FROM visit_carryovers c JOIN visits v ON v.visit_id=c.from_visit_id AND v.patient_id=c.patient_id "
        "LEFT JOIN visit_carryover_results m ON m.mark_id=(SELECT MAX(mark_id) FROM visit_carryover_marks "
        "WHERE carryover_id=c.carryover_id) WHERE c.patient_id=? AND v.status!='cancelled' "
        "AND COALESCE(m.action,'') NOT IN ('checked','withdrawn') ORDER BY c.carryover_id", (patient,))}


def _inquiries(db, registry, patient, rows):
    """Current inquiry rows keyed by their owning module, never first-match by number alone.

    Returns ``(found, unavailable)``. A contact whose owner is unknown, disabled, or whose owning hook fails is
    confirmation-pending: it must not fall through to another module's inquiry with the same number."""
    wanted = {}
    unknown = False
    for row in rows:
        if not row["inquiry_id"]:
            continue
        owner = row["inquiry_module"]
        if owner:
            key = (row["inquiry_kind"], row["inquiry_id"])
            wanted.setdefault(owner, {}).setdefault(
                key, {"kind": row["inquiry_kind"] or None, "id": row["inquiry_id"],
                      "version": row["inquiry_version"]})
        else:
            unknown = True
    if not wanted:
        return {}, unknown
    found, unavailable = {}, unknown
    modules = {module.name: module for module in registry.modules}
    for owner, refs in wanted.items():
        module = modules.get(owner)
        hook = getattr(module.api, "inquiries_for_contacts", None) if module is not None else None
        result = read_hook(hook, db, patient, list(refs.values())) if hook is not None else None
        if result is None:
            unavailable = True
            continue
        for key, inquiry in result.items():
            if (isinstance(key, tuple) and len(key) == 2 and isinstance(key[0], str)
                    and type(key[1]) is int):
                found[(owner, *key)] = dict(inquiry)
            elif type(key) is int and isinstance(inquiry, dict) and isinstance(inquiry.get("kind"), str):
                # Older module hooks keyed their answer by ID alone. The row's kind still decides the match.
                found[(owner, inquiry["kind"], key)] = dict(inquiry)
    return found, unavailable


def _notices(db, registry, patient, rows, today):
    keys = {r["notice_key"] for r in rows if r["notice_key"]}
    if not keys:
        return {}, set(), set()
    failed = []
    active = {key: row for row in notices.compute(db, registry, today, unavailable=failed)
              if row["patient_id"] == patient for key in notices.answered_ids(row) if key in keys}
    # A display window ending is not a reply. Use the same original-day and settings
    # comparison as the contact ledger, without writing a settlement during this read.
    missing = [r for r in rows if r["notice_key"] and r["notice_key"] not in active]
    unavailable = {problem["module"] for problem in failed}
    settled = contacts._settled_by_ledger(db, registry, missing, today, unavailable=unavailable) if missing else set()
    return active, settled, unavailable


def _separate_topics(db, registry, patient, person, waiting, today, offset):
    """Patient-scoped unresolved contacts outside the selected recipient/call; never auto-selected."""
    others = [row for row in waiting
              if row["purpose"] in registry.contact_purposes and (
                  row["purpose"] == "core.previsit"
                  or row["recipient_kind"] != person["kind"]
                  or row["recipient_id"] != person["id"])]
    if not others:
        return [], False
    _live, settled, _unavailable = _notices(db, registry, patient, others, today)
    rows = []
    for row in others:
        if row["thread_id"] in settled:
            continue
        if row["purpose"] == "core.previsit":
            category = "previsit"
        elif row["recipient_kind"] in ("keyperson", "patient"):
            category = "family"
        else:
            category = "other_recipient"
        rows.append({
            "thread_id": row["thread_id"], "after": row["contact_id"], "category": category,
            "recipient_kind": row["recipient_kind"], "recipient_id": row["recipient_id"],
            "recipient_name": row["recipient_name"], "purpose": row["purpose"],
            "purpose_label": registry.contact_purposes[row["purpose"]].label,
            "result_label": contacts.RESULTS[row["result"]],
            "due_date": row["due_date"], "due_time": row["due_time"],
            "state": "undated" if not row["due_date"] else "due" if row["due_date"] <= today else "waiting",
            "visit_id": row["visit_id"], "subject": row["memo"][:60],
        })
    order = {"family": 0, "previsit": 1, "other_recipient": 2}
    rows.sort(key=lambda item: (order[item["category"]], item["due_date"] == "", item["due_date"],
                                item["due_time"], item["after"]))
    return rows[offset:offset + PAGE], len(rows) > offset + PAGE


def _candidates(db, registry, patient, person, today, *, waiting=None):
    waiting = contacts._waiting(db, {patient}) if waiting is None else waiting
    eligible = [row for row in waiting if row["recipient_kind"] == person["kind"] and row["recipient_id"] == person["id"]
                and row["purpose"] != "core.previsit" and row["purpose"] in registry.contact_purposes]
    inquiries, inquiries_unavailable = _inquiries(db, registry, patient, eligible)
    live, settled, unavailable = _notices(db, registry, patient, eligible, today)
    partial = False
    epochs = dict(db.execute("SELECT thread_id,MAX(contact_id) FROM contact_logs WHERE patient_id=? GROUP BY thread_id",
                             (patient,)))
    items = {}
    for row in eligible:
        if row["inquiry_kind"]:
            inquiry = inquiries.get((row["inquiry_module"], row["inquiry_kind"], row["inquiry_id"]))
        else:
            matches = [inquiry for (owner, _kind, ident), inquiry in inquiries.items()
                       if (owner, ident) == (row["inquiry_module"], row["inquiry_id"])]
            inquiry = matches[0] if len(matches) == 1 else None
        notice = live.get(row["notice_key"])
        if row["thread_id"] in settled:
            continue
        if (row["inquiry_id"] and not inquiry) or row["notice_key"].split(":", 1)[0] in unavailable:
            partial = True
            continue
        # The epoch includes a reversal, even if it restores the previously shown tail.
        row["source_stamp"] = _stamp(epochs[row["thread_id"]], row["notice_key"], notice, inquiry)
        row["inquiry"] = {**inquiry, "module": row["inquiry_module"]} if inquiry else None
        row["notice"] = notice
        items[row["thread_id"]] = row
    return items, partial or inquiries_unavailable


def _summary(row, registry, today, names):
    return {"thread_id": row["thread_id"], "after": row["contact_id"], "source_stamp": row["source_stamp"],
            "purpose_label": registry.contact_purposes[row["purpose"]].label, "result_label": contacts.RESULTS[row["result"]],
            "due_date": row["due_date"], "due_time": row["due_time"], "contacted_at": row["contacted_at"],
            "next_staff_id": row["next_staff_id"], "next_staff_name": names.get(row["next_staff_id"], ""),
            "state": "undated" if not row["due_date"] else "due" if row["due_date"] <= today else "waiting",
            "notice_unlisted": bool(row["notice_key"] and not row["notice"]),
            "subject": (row["inquiry"] or {}).get("subject") or (row["notice"] or {}).get("label") or row["memo"][:60]}


def require_operator(db, actor_context, claimed, registry):
    """A selected name alone cannot open a set of topics or recover a receipt."""
    session = actor_context or {}
    signed_in = session.get("staff_id")
    if (session.get("auth_method") != "session" or type(signed_in) is not int
            or type(claimed) is not int or signed_in != claimed):
        raise ValueError("actor_required")
    records.require_actor(db, claimed)
    if not any(code in registry.qualifications for code in records.qualifications(db, claimed)):
        raise ValueError("not_qualified")


def read(db, params, ctx):
    signed_in = (ctx.actor_context or {}).get("staff_id")
    claimed = records.record_id(params["actor"]) if "actor" in params else signed_in
    require_operator(db, ctx.actor_context, claimed, ctx.registry)
    patient = records.record_id(params.get("patient"))
    today = visits.site_today()
    person, version = _person(db, patient, params, today)
    waiting = contacts._waiting(db, {patient})
    rows, partial = _candidates(db, ctx.registry, patient, person, today, waiting=waiting)
    names = contacts._staff_names(db)
    if "thread" in params or "after" in params:
        row = rows.get(records.record_id(params.get("thread")))
        if row is None or row["contact_id"] != records.record_id(params.get("after")):
            raise Conflict("version_conflict")
        notice = row["notice"]
        return {"recipient_version": version, "source_stamp": row["source_stamp"],
                "contact": contacts._shown(row, ctx.registry, names), "inquiry": row["inquiry"],
                "notice": {k: notice[k] for k in ("label", "key", "detail") if k in notice} if notice else None}
    offset = records.page_offset(params)
    selected = params.get("selected", "")
    if not isinstance(selected, str) or len(selected) > LIMIT * 21 or selected.count(",") >= LIMIT:
        raise ValueError("bad_request")
    ids = [records.record_id(item) for item in selected.split(",")] if selected else []
    page = list(rows.values())[offset:offset + PAGE]
    carryovers = _carryovers(db, patient)
    separate_offset = records.page_offset({"offset": params.get("separate_offset", 0)})
    separate, separate_more = _separate_topics(db, ctx.registry, patient, person, waiting, today, separate_offset)
    return {"recipient": person, "recipient_version": version, "state": "partial" if partial else "ok",
            "items": [_summary(row, ctx.registry, today, names) for row in page],
            "selected": [_summary(rows[key], ctx.registry, today, names) for key in ids if key in rows],
            "more": offset + PAGE < len(rows), "carryovers": list(carryovers.values()),
            "separate_offset": separate_offset, "separate_topics": separate, "separate_more": separate_more}


def carryover_answers(db, patient_id, carryover_ids):
    """Latest explicitly linked response for each requested handover. Never infer on-site verification."""
    if not carryover_ids:
        return {}
    rows = db.execute(
        "SELECT l.carryover_id,l.source_version,l.recipient_version,l.answer_kind,c.thread_id,c.contact_id,"
        "c.recipient_kind,c.recipient_id,c.recipient_name,c.contacted_at,c.actor,c.channel,c.result,c.memo,"
        "(SELECT MAX(t.contact_id) FROM contact_logs t WHERE t.thread_id=c.thread_id) AS tail "
        "FROM contact_topic_links l JOIN contact_logs c USING(contact_id) WHERE l.patient_id=? AND c.patient_id=? "
        "AND l.carryover_id IN (SELECT value FROM json_each(?)) ORDER BY l.contact_id DESC",
        (patient_id, patient_id, json.dumps(sorted(set(carryover_ids)))))
    answers = {}
    for row in rows:
        answers.setdefault(row["carryover_id"], dict(row))
    if not answers:
        return {}
    today = visits.site_today()
    people = {(p["kind"], p["id"]): p for p in contacts.recipients(db, patient_id, today=today)}
    active = _carryovers(db, patient_id)
    versions = {}
    for key, row in answers.items():
        recipient = row["recipient_kind"], row["recipient_id"]
        if recipient not in versions:
            person = people.get(recipient)
            versions[recipient] = _recipient_version(db, patient_id, person, today) if person else None
        same = row.pop("recipient_version") == versions[recipient]
        current = row.pop("tail") == row["contact_id"]
        row["valid"] = same and current and active.get(key, {}).get("source_version") == row["source_version"]
        row["confirmed"] = row["valid"] and row["channel"] == "phone" and row["answer_kind"] == "direct" and row["result"] == "replied"
        if not row["valid"]:
            row["memo"] = row["recipient_name"] = ""
    return answers


_COMMON = ("recipient_kind", "recipient_id", "recipient_version", "contacted_at", "direction", "channel")
_VALUES = ("result", "memo", "next_staff_id", "due_date", "due_time")
_TOPIC = ("thread_id", "after", "source_stamp", "carryover_id", "source_version", "answer_kind", *_VALUES)


def _prepare(db, ctx, patient, common, entries):
    """Validate every tail, notice, inquiry, optional handover and assignee before the first insert."""
    if (not isinstance(common, dict) or set(common) != set(_COMMON) or
            not isinstance(entries, list) or not 1 <= len(entries) <= LIMIT):
        raise records.InvalidFields(["topics"])
    if any(not isinstance(entry, dict) or records.unknown_fields(entry, _TOPIC) for entry in entries):
        raise records.InvalidFields(["topics"])
    threads = [records.record_id(entry.get("thread_id")) for entry in entries]
    if len(set(threads)) != len(threads):
        raise records.InvalidFields(["thread_id"])
    today = visits.site_today()
    person, current = _person(db, patient, common, today)
    if current != common["recipient_version"]:
        raise Conflict("version_conflict")
    candidates, _partial = _candidates(db, ctx.registry, patient, person, today)
    carries = _carryovers(db, patient) if any(e.get("carryover_id") for e in entries) else {}
    staff = {r[0] for r in db.execute("SELECT staff_id FROM staff WHERE active=1")}
    base = {k: v for k, v in common.items() if k != "recipient_version"}
    prepared = []
    selected = set()
    for thread, entry in zip(threads, entries):
        row = candidates.get(thread)
        if (not row or row["contact_id"] != records.record_id(entry.get("after"))
                or row["source_stamp"] != entry.get("source_stamp")):
            raise Conflict("version_conflict")
        key = entry.get("carryover_id")
        if key is not None:
            key = records.record_id(key)
            if key in selected:
                raise records.InvalidFields(["carryover_id"])
            selected.add(key)
            if key not in carries or entry.get("source_version") != carries[key]["source_version"]:
                raise Conflict("version_conflict")
        elif "source_version" in entry:
            raise records.InvalidFields(["source_version"])
        kind = entry.get("answer_kind")
        if ((kind == "direct" and entry.get("result") != "replied") or
                (kind in ("hearsay", "partial") and entry.get("result") not in ("waiting", "callback")) or
                (kind == "none" and entry.get("result") == "replied") or
                kind not in ("none", "direct", "hearsay", "partial")):
            raise records.InvalidFields(["answer_kind"])
        values = {**base, **{k: entry[k] for k in _VALUES if k in entry}}
        cleaned = contacts._clean(db, ctx.registry, patient, values, row)
        if cleaned["next_staff_id"] is not None and cleaned["next_staff_id"] not in staff:
            raise records.InvalidFields(["next_staff_id"])
        if kind != "none" and not cleaned["memo"].strip():
            raise records.InvalidFields(["memo"])
        prepared.append((values, row, key, entry.get("source_version", ""), kind))
    return prepared


def write(db, body, op, ctx):
    """The caller's required request receipt and all contacts share one transaction."""
    if not getattr(ctx, "used_receipt", False):
        raise records.InvalidFields(["request_key"])
    actor = body.get("actor")
    if records.unknown_fields(body, ("actor", "patient", "common", "topics")):
        raise records.InvalidFields(["topics"])
    require_operator(db, ctx.actor_context, actor, ctx.registry)
    patient = records.record_id(body.get("patient"))
    common = body.get("common")
    prepared = _prepare(db, ctx, patient, common, body.get("topics"))
    saved = []
    for values, row, key, version, kind in prepared:
        contact = contacts.record_tx(db, ctx.registry, patient, values, actor=actor, after=row["contact_id"])
        if not saved:
            group_id = contact["contact_id"]
        db.execute(
            "INSERT INTO contact_topic_links(contact_id,group_id,patient_id,actor,created_at,recipient_version,"
            "inquiry_version,carryover_id,source_version,answer_kind) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (contact["contact_id"], group_id, patient, actor, contact["created_at"], common["recipient_version"],
             (row["inquiry"] or {}).get("version"), key, version, kind))
        saved.append({k: contact[k] for k in ("thread_id", "contact_id", "result", "next_staff_id", "due_date", "due_time")})
    return {"record": {"patient_id": patient, "group_id": group_id, "items": saved}}
