"""Review a patient's observed contacts without changing their manual directory or inferring who is responsible."""
from collections import defaultdict
from datetime import date, timedelta
import json
import time

import homecare_auth
import homecare_links as links
import homecare_professionals as professionals
import homecare_records as records
from homecare_store import Conflict, audit, in_values, transaction
from homecare_visits import site_today
from mcs_util import payload_hash, positive, valid_hash
from snapshot_access import table_exists


_DECISIONS = {"keep", "spelling", "hold", "add"}
_SOURCES = {"source": "link_source", "linked_source": "unlink_source"}
_CONTACTS = {"bind", "unbind", "verify_phone"}


def _contact_digests(key, organization_id, organization, name, role, link_version, org_version, version, phone):
    person = payload_hash([key, organization_id, organization, name, role])
    return person, payload_hash([person, link_version, org_version, version, phone])


def contact_version(row, contact):
    """Bind a rendered phone link to exactly the directory values used to check it."""
    return _contact_digests((row["link_id"], contact and contact["contact_id"]), row["organization_id"],
                            row["organization_name"], contact["name"] if contact else "",
                            contact["role"] if contact else "", row["version"], row["organization_version"],
                            contact and contact["version"], contact["phone"] if contact else row["organization_phone"])[1]


def _choices(db, patients):
    """Only this patient's effective manual links, including their own selected direct contacts."""
    marks, args = in_values(patients)
    today = site_today()
    rows = db.execute(f"""
        SELECT l.patient_id,l.link_id,l.relation,l.version AS lv,l.organization_id,o.name AS organization,
               o.version AS ov,o.phone AS main,c.contact_id,c.name,c.role,c.phone,c.version AS cv
        FROM patient_organizations l JOIN organizations o USING(organization_id)
        LEFT JOIN organization_contacts c ON c.contact_id=l.contact_id AND c.organization_id=l.organization_id
        WHERE l.patient_id IN ({marks}) AND o.active=1 AND l.started_on<=?
          AND (l.ended_on IS NULL OR l.ended_on>=?) ORDER BY l.link_id
    """, (*args, today, today))
    result = defaultdict(dict)
    for row in rows:
        for direct in (False, True):
            if direct and row["contact_id"] is None:
                continue
            contact = row["contact_id"] if direct else None
            key = (row["link_id"], contact)
            item = {"link_id": row["link_id"], "contact_id": contact, "relation": row["relation"],
                    "organization": row["organization"],
                    "name": row["name"] if direct else "", "phone": row["phone"] if direct else row["main"]}
            # A number change invalidates the call check without turning it into a change of person.
            person, number = _contact_digests(key, row["organization_id"], item["organization"], item["name"],
                                              row["role"] if direct else "", row["lv"], row["ov"],
                                              row["cv"] if direct else None, item["phone"])
            result[row["patient_id"]][key] = (item, person, number)
    return result


def _events(db, items, actor, *, counts_only=False):
    """Use bounded indexed lookups for the displayed history and any older still-effective decisions."""
    keys = [[i["professional_id"], i["project_id"], _episode(i)] for i in items]
    result = defaultdict(list)
    if not keys:
        return result
    # Count-only callers need neither names nor phone bindings or the last twelve events.
    extra = "" if counts_only else """
            UNION SELECT w.pid, w.room, id.value FROM wanted w CROSS JOIN json_each((
                SELECT json_group_array(review_id) FROM (
                    SELECT review_id FROM patient_team_reviews
                    WHERE professional_id=w.pid AND project_id=w.room AND (action!='later' OR actor_staff_id=:actor)
                    ORDER BY review_id DESC LIMIT 12
                )
            )) id
            UNION SELECT pid,room,(SELECT max(review_id) FROM patient_team_reviews
                WHERE professional_id=pid AND project_id=room AND action IN ('bind','unbind','verify_phone')) FROM wanted
            UNION SELECT pid,room,(SELECT max(review_id) FROM patient_team_reviews
                WHERE result_professional_id=pid AND project_id=room) FROM wanted
    """
    fields = ("r.project_id,r.change_key,r.review_id,r.action,r.until_day" if counts_only else "r.*,s.name AS actor")
    staff = "" if counts_only else "JOIN staff s ON s.staff_id=r.actor_staff_id"
    rows = db.execute(f"""
        WITH wanted AS (
            SELECT json_extract(value,'$[0]') AS pid,json_extract(value,'$[1]') AS room,
                   json_extract(value,'$[2]') AS episode FROM json_each(:wanted)
        ), ids AS (
            SELECT pid,room,(SELECT max(review_id) FROM patient_team_reviews
                WHERE professional_id=pid AND project_id=room AND change_key=episode
                  AND action IN ('keep','spelling','hold','add')) AS rid FROM wanted
            UNION SELECT pid,room,(SELECT max(review_id) FROM patient_team_reviews
                WHERE professional_id=pid AND project_id=room AND change_key=episode
                  AND action='later' AND actor_staff_id=:actor) FROM wanted
            {extra}
        )
        SELECT ids.pid,{fields} FROM ids JOIN patient_team_reviews r ON r.review_id=ids.rid
        {staff} ORDER BY ids.rid DESC
    """, {"wanted": json.dumps(keys), "actor": actor})
    for row in rows:
        result[row["pid"], row["project_id"]].append(row)
    return result


def _decision(row):
    return {"action": row["action"], "actor": row["actor"], "at": row["created_at"], "until": row["until_day"]}


def _episode(item):
    return payload_hash([item["patient_id"], item["professional_id"], item["project_id"],
                         item["link_id"], item["kind"], item["change_key"]])


def _risk(item):
    return item["kind"] in {"missing", "returned", "facility"} or (
        item["kind"] == "post" and bool({"name", "organization"}.intersection(item.get("fields", ()))))


def _risks(items):
    # All observations about the same registration share the confirmed number. A new
    # episode must invalidate it even on the registration row with no difference.
    keys = defaultdict(list)
    for item in items:
        basis = item.pop("_phone_basis", None)
        if basis:
            keys[item["professional_id"]].append(payload_hash(["basis", basis]))
        if item.get("professional_id") and _risk(item):
            keys[item["professional_id"]].append(_episode(item))
    return {pid: payload_hash(sorted(values)) for pid, values in keys.items()}


def _releases(db, bindings, owners, people):
    """Resolve the old number of a switch or unbind from the preceding assignment, including legacy ends."""
    # Use the authorised rooms from this publication, including rooms without an active
    # registration. Never infer visibility from a past contact or a matching phone number.
    rooms = defaultdict(list)
    for project, patient in owners.items():
        rooms[patient].append(project)
    keys = set()
    for item in people:
        row = bindings.get((item["professional_id"], item["project_id"]))
        if row and row["link_id"] is not None:
            keys.update((item["patient_id"], project, row["link_id"], row["contact_id"],
                         item["link_id"], item["linked_at"]) for project in rooms[item["patient_id"]])
    if not keys:
        return {}
    # Verification does not move the binding. An update passes it to the replacement registration.
    rows = db.execute("""
        WITH wanted AS (
            SELECT json_extract(value,'$[0]') AS patient,json_extract(value,'$[1]') AS room,
                   json_extract(value,'$[2]') AS link,json_extract(value,'$[3]') AS contact,
                   json_extract(value,'$[4]') AS decision,json_extract(value,'$[5]') AS since FROM json_each(?)
        )
        SELECT r.patient_id,r.link_id,r.contact_id,max(n.review_id),
               max(CASE WHEN n.review_id IS NULL THEN p.ended_at END)
        FROM wanted w CROSS JOIN patient_team_reviews r
        JOIN patient_professionals p ON p.professional_id=coalesce(r.result_professional_id,r.professional_id)
        LEFT JOIN patient_team_reviews n ON n.review_id=(
            SELECT min(review_id) FROM patient_team_reviews
            WHERE professional_id=p.professional_id AND project_id=r.project_id AND review_id>r.review_id
              AND action IN ('bind','unbind'))
        WHERE r.patient_id=w.patient AND r.project_id=w.room AND r.link_id=w.link AND r.contact_id IS w.contact
          AND p.patient_id=r.patient_id AND p.project_id=r.project_id AND p.linked_at>=w.since
          AND p.patient_link_id=w.decision AND r.action IN ('bind','update')
          AND (n.review_id IS NULL OR n.link_id IS NOT r.link_id OR n.contact_id IS NOT r.contact_id)
        GROUP BY r.patient_id,r.link_id,r.contact_id
    """, (json.dumps(list(keys)),))
    return {(patient, link, contact): (released, ended) for patient, link, contact, released, ended in rows}


def _phone(row, choices, risk, release):
    if not row:
        return None
    entry = choices.get((row["link_id"], row["contact_id"]))
    if not entry:
        return None
    contact, person, number = entry
    matches = row["person_digest"] == payload_hash([person, risk])
    released, ended = release
    verified = (matches and row["phone_digest"] == number
                and (released is None or row["review_id"] > released)
                and (ended is None or row["created_at"] > ended))
    return {**contact, "person_verified": matches, "verified": verified,
            "verified_at": row["created_at"] if verified else None}


def _apply_decisions(item, key, events, today, *, counts_only):
    """Apply the latest decision before testing its deadline so an older hold cannot return."""
    current = [r for r in events if r["change_key"] == key]
    shared = next((r for r in current if r["action"] in _DECISIONS), None)
    personal = next((r for r in current if r["action"] == "later"), None)
    visit = item.get("next_visit")

    def due(row):
        return min(row["until_day"], visit) if visit else row["until_day"]

    if shared and (shared["action"] != "hold" or due(shared) > today):
        item["review"] = {"action": shared["action"]} if counts_only else _decision(shared)
        if shared["action"] == "hold":
            item["review"]["until"] = due(shared)
    if personal and due(personal) > today and (not shared or personal["review_id"] > shared["review_id"]):
        item.update(deferred=True, deferred_until=due(personal))


def apply_count_decisions(db, actor, items):
    """Apply only decisions relevant to pending counts on patient and visit summaries."""
    if not table_exists(db, "patient_team_reviews"):
        return
    history = _events(db, items, actor, counts_only=True)
    today = site_today()
    for item in items:
        events = history[item["professional_id"], item["project_id"]]
        _apply_decisions(item, _episode(item), events, today, counts_only=True)


def decorate(db, actor, items, *, owners, binding_risks=None):
    """Add decisions in bulk, binding writes to the displayed source, registration and current ledger state."""
    registered = [i for i in items if i.get("professional_id")]
    people = [i for i in registered if i["kind"] not in _SOURCES]
    enabled = table_exists(db, "patient_team_reviews")
    risks = _risks(people)
    if binding_risks is not None:
        binding_risks.update(risks)
    unavailable = {item["professional_id"] for item in people if item.pop("_phone_unavailable", False)}
    history = _events(db, registered, actor) if enabled else {}
    bindings = {key: next((r for r in events if r["action"] in _CONTACTS | {"update"}), None)
                for key, events in history.items() if events}
    releases = _releases(db, bindings, owners, people)
    contacts = _choices(db, {i["patient_id"] for i in people}) if enabled and people else {}
    today = site_today()
    for item in items:
        professional = item.get("professional_id")
        item.update(review=None, deferred=False, deferred_until=None, history=[], contacts=[], phone=None)
        if not enabled or not professional:
            item["actions"] = []
            continue
        key = _episode(item)
        events = history[professional, item["project_id"]]
        last = events[0]["review_id"] if events else None
        if item["kind"] in _SOURCES:
            item["actions"] = [a for a in item["actions"] if positive(actor) and a == _SOURCES[item["kind"]]]
            item["revision"] = payload_hash([item["revision"], key, actor, last])
            continue
        choices = contacts[item["patient_id"]]
        item["history"] = [_decision(row) for row in events[:12]]
        _apply_decisions(item, key, events, today, counts_only=False)
        visit = item.get("next_visit")
        binding = bindings.get((professional, item["project_id"]))
        release = releases.get((item["patient_id"], binding["link_id"], binding["contact_id"])) if binding else None
        phone = _phone(binding, choices, risks.get(professional), release or (None, None))
        if phone and professional in unavailable:
            phone.update(person_verified=False, verified=False, verified_at=None)
        item["phone"] = phone
        if visit and visit <= today:
            item["actions"] = [a for a in item["actions"] if a not in {"hold", "later"}]
        actions = item["actions"]
        if not positive(actor):
            item["actions"] = []
        elif actions:
            item["contacts"] = [entry[0] for entry in choices.values()]
            if choices and professional not in unavailable:
                actions.append("bind")
            if phone:
                actions.append("unbind")
                if phone["person_verified"] and phone["phone"] and not phone["verified"]:
                    actions.append("verify_phone")
        item["revision"] = payload_hash([item["revision"], key, item["patient_version"], actor, today, visit,
                                         last, risks.get(professional), release, list(choices.values())])


def phone_warnings(db, owners, items, *, versions=None):
    """Return only manual contact keys, including contacts left behind by either termination path."""
    if not owners or len(set(owners.values())) != 1 or not table_exists(db, "patient_team_reviews"):
        return []
    patient = next(iter(owners.values()))
    warnings, verified = set(), {}
    for item in items:
        phone = item.get("phone")
        if not phone or owners.get(item["project_id"]) != item["patient_id"] or item["kind"] in _SOURCES:
            continue
        key = (phone["link_id"], phone["contact_id"])
        if not phone["verified"] or (_risk(item) and (item["review"] or {}).get("action")
                                     not in {"keep", "add", "spelling"}):
            warnings.add(key)
        else:
            verified[key] = max(verified.get(key, 0), phone["verified_at"])

    # A removed or superseded binding leaves the manual number intact. Probe only
    # the latest use of each displayed number in each visible room, never the full history.
    choices = _choices(db, {patient})[patient]
    rows = db.execute("""
        WITH numbers AS (
            SELECT json_extract(value,'$[0]') AS link,json_extract(value,'$[1]') AS contact
            FROM json_each(?)
        ), rooms AS (SELECT value AS room FROM json_each(?))
        SELECT r.link_id,r.contact_id,r.created_at,p.ended_at FROM numbers CROSS JOIN rooms
        JOIN patient_team_reviews r ON r.review_id=(
            SELECT max(review_id) FROM patient_team_reviews
            WHERE patient_id=? AND link_id=link AND contact_id IS contact AND project_id=room)
        JOIN patient_professionals p ON p.professional_id=r.professional_id
    """, (json.dumps(list(choices)), json.dumps(sorted(owners)), patient))
    if versions is not None:
        # After a room change the old room may no longer be visible. Give no information
        # about it: leave every unverified number in the ordinary "unchecked" state.
        relinked = db.execute("SELECT 1 FROM patient_mcs_actions WHERE patient_id=? AND action='link' "
                              "ORDER BY link_id DESC LIMIT 1 OFFSET 1", (patient,)).fetchone()
        versions.extend({"link_id": link, "contact_id": contact, "version": number}
                        for (link, contact), (_, _, number) in choices.items()
                        if not relinked or (link, contact) in verified)
    for link, contact, used, ended in rows:
        key = link, contact
        if key not in verified or verified[key] < used or (ended is not None and verified[key] <= ended):
            warnings.add(key)
    return [{"link_id": link, "contact_id": contact}
            for link, contact in sorted(warnings, key=lambda key: (key[0], key[1] or 0))]


def _replace(db, item, old, actor, action, allowed):
    """End and replace in one transaction. Only a new concurrent affiliation keeps the old registration active."""
    patient = old["patient_id"]
    new = item.get("proposal")
    if action in {"update", "add"}:
        if (not isinstance(new, dict) or not all(isinstance(new.get(k), str) and new[k].strip()
                                                for k in ("name", "organization"))
                or not isinstance(new.get("profession"), str)):
            raise Conflict("version_conflict")
        if db.execute("SELECT 1 FROM patient_professionals WHERE patient_id=? AND sender_id=? AND sender_type=? "
                      "AND organization=? AND ended_at IS NULL AND professional_id<>? AND patient_link_id=?",
                      (patient, old["sender_id"], old["sender_type"], new["organization"],
                       old["professional_id"] if action == "update" else 0, item["link_id"])).fetchone():
            raise Conflict("version_conflict")
    if action in {"update", "end"}:
        professionals.end(db, patient, old["professional_id"], actor=actor, allowed=allowed,
                          source_revision=professionals.source_revision(old))
    if action not in {"update", "add"}:
        return None
    replacement = db.execute(
        "INSERT INTO patient_professionals(patient_id,project_id,sender_id,sender_type,name,profession,"
        "organization,linked_by,linked_at,patient_link_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (patient, item["project_id"], old["sender_id"], old["sender_type"], new["name"], new["profession"],
         new["organization"], actor, time.time(), item["link_id"])).lastrowid
    audit(db, actor, "patient_professional.link", replacement, None,
          {"patient_id": patient, "project_id": item["project_id"]})
    return replacement


def _binding(db, item, action, body, risk):
    """Explicit person binding and subsequent number verification are different events."""
    if action not in ("bind", "verify_phone", "update"):
        return None, None, None, None
    if action == "bind":
        link = records.record_id(body.get("link_id"))
        contact = records.record_id(body["contact_id"]) if body.get("contact_id") is not None else None
    elif item["phone"]:
        link, contact = item["phone"]["link_id"], item["phone"]["contact_id"]
    elif action == "update":
        return None, None, None, None
    else:
        raise Conflict("version_conflict")
    choice = _choices(db, {item["patient_id"]})[item["patient_id"]].get((link, contact))
    if not choice:
        raise Conflict("version_conflict")
    _, person, phone = choice
    return (link, contact, payload_hash([person, risk]) if action != "update" else None,
            phone if action == "verify_phone" else None)


def _until(item, action, body):
    if action not in {"hold", "later"}:
        return None
    today = site_today()
    if action == "later" and item["deferred"]:
        return today
    day = body.get("until")
    visit = item.get("next_visit")
    if day is None:
        day = visit or (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    if not records.calendar_date(day) or day <= today:
        raise ValueError("bad_request")
    return min(day, visit) if visit else day


def _source(db, item, action, actor):
    """Attach a secondary room by explicit choice. Never copy the original room's labels to it."""
    person, room = item["professional_id"], item["project_id"]
    if action == "link_source":
        after = item["after"]
        if not after["name"] or not positive(item["message_id"]) or db.execute(
                "SELECT 1 FROM patient_professional_sources WHERE professional_id=? AND project_id=? "
                "AND ended_at IS NULL", (person, room)).fetchone():
            raise Conflict("version_conflict")
        return db.execute("""
            INSERT INTO patient_professional_sources(professional_id,project_id,name,profession,organization,
                message_id,observed_at,linked_at,linked_by) VALUES(?,?,?,?,?,?,?,?,?)
        """, (person, room, after["name"], after["profession"], after["organization"], item["message_id"],
              item["observed_at"], time.time(), actor)).lastrowid
    if action == "unlink_source":
        if db.execute("UPDATE patient_professional_sources SET ended_at=?,ended_by=? WHERE source_id=? "
                      "AND professional_id=? AND project_id=? AND ended_at IS NULL",
                      (time.time(), actor, item["source_id"], person, room)).rowcount != 1:
            raise Conflict("version_conflict")
        return item["source_id"]
    return None


def write(db, body, *, allowed, observe):
    """Resolve a fresh server proposal inside the writer lock; accept only the chosen action and selectors."""
    import homecare_team_view

    homecare_auth.require_level("nonclinical_write")
    actor, action, revision = body.get("actor"), body.get("action"), body.get("revision")
    patient = records.record_id(body.get("patient"))
    if (not valid_hash(revision) or not isinstance(action, str) or observe is None
            or action not in _DECISIONS | _CONTACTS | set(_SOURCES.values()) | {"update", "end", "later"}):
        raise ValueError("bad_request")
    with transaction(db):
        records.require_actor(db, actor)
        links.require_patient_scope(db, patient, allowed)
        risks = {}
        result = homecare_team_view.read(db, {patient}, allowed=allowed, observe=observe, actor=actor, limit=None,
                                         binding_risks=risks)
        matches = [r for r in result["items"] if r.get("revision") == revision and r["patient_id"] == patient]
        if len(matches) != 1 or action not in matches[0]["actions"]:
            raise Conflict("version_conflict")
        item = matches[0]
        old = db.execute(f"""SELECT p.*,{professionals.source_revision_sql("p")} FROM patient_professionals p
                             WHERE professional_id=? AND patient_id=? AND patient_link_id=? AND ended_at IS NULL""",
                         (item["professional_id"], patient, item["link_id"])).fetchone()
        current = links.personal_channels(links.current_rows(db, patient_id=patient), allowed=allowed).get(patient, ())
        secondary = item["kind"] in _SOURCES
        if (old is None or item["project_id"] not in current
                or (action != "unlink_source" and old["project_id"] not in current)
                or secondary != (old["project_id"] != item["project_id"])):
            raise Conflict("version_conflict")
        until = _until(item, action, body)
        source = _source(db, item, action, actor)
        binding = _binding(db, item, action, body, risks.get(old["professional_id"]))
        visible = {item["project_id"], *(room["project_id"] for room in result.get("rooms", ()))}
        replacement = _replace(db, item, old, actor, action, visible.intersection(current))
        review = db.execute("""
            INSERT INTO patient_team_reviews(patient_id,professional_id,project_id,change_key,revision,action,
                actor_staff_id,created_at,until_day,result_professional_id,link_id,contact_id,person_digest,phone_digest)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (patient, old["professional_id"], item["project_id"], _episode(item), revision, action, actor,
              time.time(), until, replacement, *binding)).lastrowid
        audit(db, actor, "patient_professional.review", review, {"professional_id": old["professional_id"]},
              {"patient_id": patient, "project_id": item["project_id"], "action": action,
               "source_id": source, "source": item.get("source"), "fields": item.get("fields"),
               "kind": item["kind"], "message_id": item.get("message_id"), "observed_at": item.get("observed_at"),
               "change_key": item["change_key"], "patient_link_id": item["link_id"], "until": until,
               "result_professional_id": replacement, "link_id": binding[0], "contact_id": binding[1]})
    return {"done": True, "professional_id": replacement or old["professional_id"], "review_id": review}
