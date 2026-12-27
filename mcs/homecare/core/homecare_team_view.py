"""Patient-scoped contact observations from one authorised, read-only MCS publication."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import time

import homecare_links as links
import homecare_professionals as professionals
import homecare_records as records
from homecare_store import in_values
import homecare_visits as visits
from mcs_util import payload_hash, positive
from site_time import JST
from snapshot_access import snapshot_meta, table_exists

_DAY = 86400
_FIELDS = ("name", "profession", "organization")
_STATES = ("unknown", "failed", "stale", "held", "baseline", "compared")
_CHANGE_FIELDS = {"facility": ["organization"], "professions": ["profession"]}


def room_owners(db, patients, allowed, *, rooms=None):
    """Exclude shared and ambiguous links before requesting any room from the snapshot."""
    channels = links.personal_channels(links.current_rows(db, rooms=rooms, allowed=allowed), allowed=allowed)
    counts = Counter(p for rooms in channels.values() for p in rooms)
    return {project: pid for pid, rooms in channels.items() if patients is None or pid in patients
            for project in rooms if counts[project] == 1}


def _patients(db, ids, now):
    upcoming = visits.next_planned_dates(db, datetime.fromtimestamp(now, JST).date().isoformat(), sorted(ids))
    rows = db.execute("""
        WITH latest AS (SELECT patient_id,max(link_id) AS link_id FROM patient_mcs_actions
                        WHERE patient_id IN (SELECT value FROM json_each(?)) GROUP BY patient_id)
        SELECT p.patient_id,p.name,p.version,a.link_id,a.at FROM latest
        JOIN patients p USING(patient_id) JOIN patient_mcs_actions a USING(patient_id,link_id)
        WHERE a.action='link' AND a.kind='patient_room'""", (json.dumps(sorted(ids)),))
    return {pid: dict(patient_id=pid, patient_name=name, patient_version=version, link_id=link,
                      linked_at=at, next_visit=upcoming.get(pid)) for pid, name, version, link, at in rows}


def _registrations(db, owners, patients):
    rows = db.execute(f"""
        SELECT professional_id,patient_id,project_id,sender_id,sender_type,name,profession,organization,linked_at,
               patient_link_id,{professionals.source_revision_sql("p")}
        FROM patient_professionals p WHERE patient_id IN (SELECT value FROM json_each(?))
        AND ended_at IS NULL ORDER BY professional_id""", (json.dumps(sorted(set(owners.values()))),))
    result = []
    for row in rows:
        if (owners.get(row["project_id"]) == row["patient_id"]
                and row["patient_link_id"] == patients[row["patient_id"]]["link_id"]
                and row["linked_at"] >= patients[row["patient_id"]]["linked_at"]):
            registration = dict(row, source_revision=professionals.source_revision(row))
            del registration["source_proof"]
            result.append(registration)
    return result


def _linked_sources(db, owners, patients):
    rows = db.execute("""
        SELECT p.patient_id,p.patient_link_id,p.linked_at AS original_at,s.* FROM patient_professional_sources s
        JOIN patient_professionals p USING(professional_id)
        WHERE s.project_id IN (SELECT value FROM json_each(?)) AND s.ended_at IS NULL
          AND p.ended_at IS NULL ORDER BY s.source_id""", (json.dumps(sorted(owners)),))
    return {(r["professional_id"], r["project_id"]): dict(r) for r in rows
            if owners.get(r["project_id"]) == r["patient_id"]
            and r["patient_link_id"] == patients[r["patient_id"]]["link_id"]}


def _posts(db, registrations, owners):
    """One indexed head per sender and visible source; read no message bodies."""
    projects = defaultdict(list)
    for project, pid in owners.items():
        projects[pid].append(project)
    keys = sorted({(p, r["sender_id"], r["sender_type"]) for r in registrations
                   if positive(r["sender_id"]) and r["sender_type"] for p in projects[r["patient_id"]]})
    # A publication from an older writer has no change boundaries or sender index.
    if not keys or not table_exists(db, "team_post_versions"):
        return {}
    # The version survives deletion of the last post. Keep that boundary even
    # when no usable labels remain, without reviving a deleted message.
    rows = db.execute("""
        WITH requested AS (
            SELECT json_extract(value,'$[0]') AS project_id,json_extract(value,'$[1]') AS sender_id,
                   json_extract(value,'$[2]') AS sender_type FROM json_each(?)
        )
        SELECT s.project_id,s.sender_id,s.sender_type,m.message_id,m.posted_at_ts,
               m.sender_name AS name,m.organization,m.profession,COALESCE(v.version,0) AS origin
        FROM requested s LEFT JOIN messages m ON m.message_id=(
            SELECT p.message_id FROM messages p
            WHERE p.project_id=s.project_id AND p.sender_id=s.sender_id AND p.sender_type=s.sender_type
              AND p.body_state IS NOT 'deleted'
              AND typeof(p.posted_at_ts)='integer' AND p.posted_at_ts BETWEEN 1 AND 253402300799
            ORDER BY p.posted_at_ts DESC,p.message_id DESC LIMIT 1)
        LEFT JOIN team_post_versions v ON v.project_id=s.project_id AND v.sender_id=s.sender_id
          AND v.sender_type=s.sender_type
        WHERE m.message_id IS NOT NULL OR v.version IS NOT NULL""", (json.dumps(keys),))
    return {(r["project_id"], r["sender_id"], r["sender_type"]): dict(r) for r in rows}


def _person(row):
    return {k: professionals._text(row[k]) for k in _FIELDS} if row else None


def _member(row):
    if not row:
        return None
    jobs = row.get("professions")
    labels = sorted({professionals._text(job) for job in jobs}) if jobs else []
    return {"name": "", "organization": professionals._text(row.get("facility")),
            "profession": "、".join(labels) if all(labels) else ""}


def _base(patient, project, registration):
    return {**patient, "project_id": project, "professional_id": registration["professional_id"] if registration else None,
            "_source_revision": registration.get("source_revision") if registration else None,
            "registered": _person(registration), "message_id": None, "proposal": None,
            "previous_at": None, "last_seen_at": None, "occurred_at": None, "observed_at": None,
            "historical": False, "gap": False, "continued": False, "fields": [], "actions": []}


def _registration_item(patient, registration, post, eligible):
    """Do not mix an old affiliation with a different observation to infer an update."""
    item = _base(patient, registration["project_id"], registration)
    before = item["registered"]
    item.update(kind="registered", source="registration", before=before, after=None,
                observed_at=registration["linked_at"], actions=["keep", "end"] if eligible else [])
    if not post or not eligible:
        return item
    after = _person(post)
    fields = [key for key in _FIELDS if after[key] and after[key] != before[key]]
    if not fields:
        return item
    item.update(kind="post", source="post", after=after, fields=fields, message_id=post["message_id"],
                observed_at=post["posted_at_ts"], actions=["keep", "spelling", "hold", "later", "end"])
    # A joined string has no unambiguous station or profession mapping.
    if after["name"] and after["organization"] and "," not in after["organization"]:
        item["proposal"] = {**after, "profession": after["profession"] or before["profession"]}
        item["actions"].append("update")
        if "organization" in fields:
            item["actions"].append("add")
    return item


def _roster_item(patient, project, registration, observation, change):
    item = _base(patient, project, registration)
    kind = change["kind"]
    item.update(kind=kind, source="roster", before=_member(change["before"]), after=_member(change["after"]),
                fields=_CHANGE_FIELDS.get(kind, []), gap=observation["gap"], continued=change["continued"],
                occurred_at=change["occurred_at"], last_seen_at=change["last_seen_at"],
                previous_at=change.get("previous_at", observation["previous_at"]),
                observed_at=observation["attempted_at"])
    if registration:
        item["actions"] = ["keep", "hold", "later", "end"]
    return item


def _seal(item, episode, scope, attempt):
    """Keep decision identity stable while binding submissions to the current observation and room set."""
    key = payload_hash([item["patient_id"], item["link_id"], item["project_id"], item["professional_id"],
                        item["kind"], episode])
    item.update(change_key=key, episode=key)
    sources = item.pop("_source_revision", None)
    item["revision"] = payload_hash([item, scope, attempt, sources])
    return item


def _external(row, excluded, stations, *, known=False):
    if not row or row.get("is_self") is True or row["id"] in excluded:
        return False
    role = professionals._text(row.get("type")).casefold()
    if professionals._text(row.get("facility")) in stations:
        return False
    return role in ("medical", "staff") or role == "user" and (known or bool(_member(row)["profession"]))


def _other_sources(people, owners, registrations, posts, sources, eligible, scope, rooms, generation):
    # An explicitly confirmed secondary record may stand alone. Never use hidden primary values
    # for display, filtering, action selection or the revision of that secondary record.
    for (professional, project), source in sources.items():
        pid = owners[project]
        item = _base(people[pid], project, source)
        item.update(kind="linked_source", source="post", before=None, after=_person(source),
                    source_id=source["source_id"], message_id=source["message_id"],
                    observed_at=source["observed_at"], actions=["unlink_source"])
        yield _seal(item, source["source_id"], scope[pid], generation)
    for primary in registrations:
        professional = primary["professional_id"]
        if professional not in eligible:
            continue
        pid = primary["patient_id"]
        for project in scope[pid]:
            if project == primary["project_id"] or (professional, project) in sources:
                continue
            sender, kind = primary["sender_id"], primary["sender_type"]
            other = posts.get((project, sender, kind))
            after = _person(other)
            if not after or not after["name"] or after["organization"] != primary["organization"]:
                continue
            if (rooms[project].get("reason") in {"identity_changed", "identity_unknown"}
                    or any(row["id"] == sender and row["type"] != kind for row in rooms[project]["rows"])):
                continue
            item = _base(people[pid], project, primary)
            item.update(kind="source", source="post", before=item["registered"], after=after,
                        observed_at=other["posted_at_ts"], message_id=other["message_id"], actions=["link_source"])
            yield _seal(item, other["origin"], scope[pid], generation)


def _observations(patients, owners, rooms, registrations, posts, excluded, profile, sources, generation):
    stations = {professionals._text(v) for v in profile.get("organizations") or ()}
    stations.update(professionals._text(v.get("name")) for v in profile.get("stations") or () if isinstance(v, dict))
    stations.discard("")
    by_room = defaultdict(list)
    scope = defaultdict(list)
    eligible_ids = set()
    for project, pid in owners.items():
        scope[pid].append(project)
        excluded.update(r["id"] for r in rooms[project]["rows"] if r["is_self"] is True)
    for r in registrations:
        by_room[r["project_id"]].append(r)
    for project, pid in owners.items():
        observation = rooms[project]
        patient = patients[pid]
        members = {r["id"]: r for r in observation["rows"]}
        bound = defaultdict(list)
        versions = scope[pid]
        attempt = [generation, observation.get("attempt_id")]
        # Missing evidence cannot restore a phone confirmation that was invalidated
        # by a difference. Suspended rows stay out of the browser and proposals.
        uncertain = (profile.get("contact_epoch", "") is None or observation["state"] in {"failed", "held", "stale"}
                     or observation.get("reason") == "unverified_head")
        suspended = {(change["id"], change["type"]) for change in observation.get("suspended_changes", ())
                     if change["kind"] == "facility" and min(change["occurred_at"], change["previous_at"])
                     >= patient["linked_at"]}
        historical = observation["state"] != "compared"
        changes = observation.get("historical_changes", []) if historical else observation["changes"]
        # A returned person has no old facility to disambiguate concurrent
        # registrations. Recheck each number independently, never merge them.
        membership = {(c["id"], c["type"]): c["episode"] for c in changes
                      if c["kind"] in {"missing", "returned"}
                      and min(c["occurred_at"], c.get("previous_at", c["occurred_at"])) >= patient["linked_at"]}
        changed_offices = {(c["id"], c["type"]) for c in changes if c["kind"] == "facility"}
        offices = defaultdict(set)
        for r in by_room[project]:
            offices[r["sender_id"], r["sender_type"]].add(r["organization"])
        for r in by_room[project]:
            sid, kind = r["sender_id"], r["sender_type"]
            member = members.get(sid)
            post = posts.get((project, sid, kind))
            # Match identity first. A missing profession can pause the role comparison
            # without hiding a change of membership for a unique external contact.
            matched = (sid not in excluded and kind.casefold() in ("staff", "medical", "user")
                       and r["organization"] not in stations
                       and (not member or (member["type"] == kind and _external(
                           member, excluded, stations, known=True)))
                       and r["patient_link_id"] == patient["link_id"]
                       and observation.get("reason") not in {"identity_changed", "identity_unknown"})
            if matched:
                bound[sid, kind].append(r)
            # Membership evidence alone does not enable post, source or phone operations.
            eligible = matched and (not member or (sid, kind) in changed_offices
                                    or _external(member, excluded, stations))
            if eligible:
                eligible_ids.add(r["professional_id"])
            version = post["origin"] if post else None
            multiple = len(offices[sid, kind]) > 1
            if post and (not post["message_id"] or post["organization"] in stations or (multiple
                         and post["organization"] != r["organization"])):
                post = None
            item = _registration_item(patient, r, post, eligible)
            item["_phone_basis"] = [profile.get("contact_epoch"), observation.get("basis_id"), version,
                                    membership.get((sid, kind)), observation.get("contact_versions", {}).get(str(sid))]
            item["_phone_unavailable"] = uncertain or (sid, kind) in suspended or not eligible
            origin = post["origin"] if item["kind"] == "post" else None
            yield _seal(item, [origin, item["after"]], versions, attempt)
        if (observation["previous_at"] or 0) < patient["linked_at"]:
            continue
        for change in changes:
            if min(change["occurred_at"], change.get("previous_at", change["occurred_at"])) < patient["linked_at"]:
                continue
            identity = change["id"], change["type"]
            candidates = bound.get(identity, [])
            if len(offices.get(identity, ())) > 1:
                old = _member(change["before"]) or {}
                candidates = [r for r in candidates if r["organization"] == old.get("organization")]
            registration = candidates[0] if len(candidates) == 1 else None
            known = registration is not None and change["kind"] in {"facility", "missing", "returned"}
            if any(row and not _external(row, excluded, stations, known=known)
                   for row in (change["before"], change["after"])):
                continue
            item = _roster_item(patient, project, registration, observation, change)
            if historical:
                item.update(actions=[], historical=True, observed_at=observation["last_success_at"])
            yield _seal(item, change["episode"], versions, attempt)
    if sources is not None:
        yield from _other_sources(patients, owners, registrations, posts, sources, eligible_ids, scope,
                                  rooms, generation)


def _metrics(rooms, now):
    counts = Counter(row["state"] for row in rooms.values())
    result = {key: counts[key] for key in _STATES}
    result["rooms"] = len(rooms)
    for hours in (24, 48):
        result[f"complete_{hours}h"] = sum(1 for row in rooms.values()
            if row.get("last_complete_at") is not None and 0 <= now - row["last_complete_at"] < hours * 3600)
    for key in ("waiting", "carryover"):
        known = sum(row.get(key) is True for row in rooms.values())
        unknown = sum(row.get(key) is None for row in rooms.values())
        result[key] = None if unknown else known
        result[key + "_known"] = known
        result[key + "_unknown"] = unknown
    sweeps = {row.get("sweep_seconds") for row in rooms.values()}
    result["sweep_seconds"] = sweeps.pop() if len(sweeps) == 1 else None
    result["oldest"] = None
    if rooms:
        def freshness(pid):
            last = rooms[pid].get("last_complete_at")
            return last is not None, last or 0, pid

        pid = min(rooms, key=freshness)
        room = rooms[pid]
        if room.get("patient_id"):
            result["oldest"] = dict(project_id=pid, patient_id=room["patient_id"], patient_name=room["patient_name"],
                                    last_complete_at=room.get("last_complete_at"))
    result["attempt_span_seconds"] = None
    if rooms and all(r.get("attempt_finished_at") is not None and r.get("attempted_at") is not None
                     for r in rooms.values()):
        result["attempt_span_seconds"] = (max(r["attempt_finished_at"] for r in rooms.values())
                                          - min(r["attempted_at"] for r in rooms.values()))
    return result


def _ordering(item):
    # Prioritize only an explicit patient relationship, never infer it from a profession.
    rank = (0 if item["pending"] else 1 if not item["registered"] else
            2 if item["kind"] != "registered" else 3)
    relation = (item.get("phone") or {}).get("relation")
    priority = {"physician": 0, "nursing": 1, "caremanager": 2, "other": 3}.get(relation, 4)
    return (rank, item["next_visit"] or "9999-12-31", priority, item["patient_id"], item["project_id"],
            item["professional_id"] or 0, item["kind"], item["change_key"])


def _pending(item):
    return (item["professional_id"] is not None and not item["historical"]
            and item["kind"] not in ("registered", "source", "linked_source")
            and not item.get("deferred")
            and (item.get("review") or {}).get("action") not in {"keep", "add", "spelling", "hold"})


def _expiry(observations, now):
    # Expire the presentation before any source or coverage window can cross its boundary.
    tomorrow = datetime.fromtimestamp(now, JST).date() + timedelta(days=1)
    expiry = min(now + 300, datetime.combine(tomorrow, datetime.min.time(), JST).timestamp())
    for row in observations.values():
        for field, days in (("attempted_at", 1), ("last_complete_at", 1), ("last_complete_at", 2), ("round_at", 1)):
            stamp = row.get(field)
            if stamp is not None and stamp + days * _DAY > now:
                expiry = min(expiry, stamp + days * _DAY)
    return expiry


def _result(db, patients, owners, observations, items, actor, organization, now, limit, offset, binding_risks):
    import homecare_team_review

    homecare_team_review.decorate(db, actor, items, owners=owners, binding_risks=binding_risks)
    choices = set()
    selected = []
    for item in items:
        offices = {value["organization"] for value in (item["registered"], item["before"], item["after"])
                   if value and value["organization"]}
        choices.update(offices)
        if organization and organization not in offices:
            continue
        item["role"] = next((v["profession"] for v in (item["registered"], item["after"], item["before"])
                             if v and v["profession"]), "")
        item["pending"] = _pending(item)
        selected.append(item)
    selected.sort(key=_ordering)
    page = selected[offset:offset+limit] if limit is not None else selected[offset:]
    metrics = _metrics(observations, now)
    metrics.update(patients=len(set(owners.values())), pending=sum(r["pending"] for r in selected))
    expiry = _expiry(observations, now)
    # Only administrators receive the waiting count. A retired attempt must not
    # shorten unrelated users' pages or disclose its timestamp in room details.
    due = min((row.get("_waiting_due", expiry) for row in observations.values()), default=expiry)
    if due < expiry and actor is not None and records.actor_is_admin(db, actor):
        expiry = due
    page_revision = payload_hash([organization, sorted(owners), [item["revision"] for item in selected]])
    result = {"page_revision": page_revision, "projects": sorted(owners), "items": page, "metrics": metrics, "organizations": sorted(choices),
              "total": len(selected), "offset": offset, "limit": limit, "more": offset + len(page) < len(selected),
              "valid_until": expiry, "valid_for_seconds": max(0, expiry - now)}
    if patients is not None and len(patients) == 1:
        fields = ("state", "reason", "attempted_at", "last_complete_at", "last_success_at", "last_failed_at", "gap")
        result["rooms"] = [dict(project_id=project, **{key: row.get(key) for key in fields})
                           for project, row in observations.items()]
        result["phone_versions"] = []
        result["phone_warnings"] = homecare_team_review.phone_warnings(db, owners, items,
                                                                     versions=result["phone_versions"])
    return result


def read(db, patients, *, allowed, observe, organization="", now=None, actor=None, limit=100, offset=0,
         binding_risks=None):
    """Compare only linked personal rooms in the requested patient and staff scope."""
    if observe is None:
        raise ValueError("not_available")
    if ((limit is not None and (not positive(limit) or limit > 200))
            or type(offset) is not int or offset < 0 or not isinstance(organization, str)):
        raise ValueError("bad_request")
    now = time.time() if now is None else now
    owners = room_owners(db, patients, allowed)
    owners, observations, items = _collect(db, owners, observe, now)
    return _result(db, patients, owners, observations, items, actor, organization, now, limit, offset, binding_risks)


def _collect(db, owners, observe, now, *, review_people=None):
    from member_observations import read_team

    if not owners:
        return {}, {}, []
    with observe(sorted(owners), directory="team") as (visible, source, rooms, own, profile):
        visible = set(visible).intersection(rooms, owners)
        people = review_people if review_people is not None else _patients(db, {owners[p] for p in visible}, now)
        owners = {p: owners[p] for p in sorted(visible) if owners[p] in people}
        observations = read_team(source, {p: rooms[p] for p in owners}, now=now,
                                 generation=profile.get("directory_generation"))
        if review_people is None:
            for project, patient in owners.items():
                observations[project].update(patient_id=patient, patient_name=people[patient]["patient_name"])
        registrations = _registrations(db, owners, people)
        # Confirmation of a second source is separate from pending changes on a registration.
        sources = _linked_sources(db, owners, people) if review_people is None else None
        posts = _posts(source, registrations, owners)
        generation = snapshot_meta(source)["generation_id"]
        excluded = professionals._staff_ids(db).union(own)
        items = list(_observations(people, owners, observations, registrations, posts, excluded, profile,
                                   sources, generation))
    return owners, observations, items


def _review_rooms(db, patients, allowed, now):
    """Check active registrations on the requested page before opening any MCS publication."""
    clauses = ["ended_at IS NULL"]
    args = []
    for column, values in (("patient_id", patients), ("project_id", allowed)):
        if values is not None:
            if not values:
                return {}, {}
            marks, bindings = in_values(values)
            clauses.append(f"{column} IN ({marks})")
            args.extend(bindings)
    active = db.execute("SELECT patient_id,project_id,patient_link_id,max(linked_at) FROM patient_professionals WHERE "
                        + " AND ".join(clauses) + " GROUP BY patient_id,project_id,patient_link_id", args).fetchall()
    if not active:
        return {}, {}
    ids = {pid for pid, _, _, _ in active}
    owners = room_owners(db, ids, allowed)
    # A registration made before the latest patient re-link cannot produce a review.
    people = _patients(db, set(owners.values()), now)
    visible = {pid for pid, project, decision, at in active
               if owners.get(project) == pid and pid in people and decision == people[pid]["link_id"]
               and at >= people[pid]["linked_at"]}
    # Keep authorised sibling rooms together for self/staff exclusions.
    return {project: pid for project, pid in owners.items() if pid in visible}, people


def member_review(db, patients, *, allowed, observe, now=None, actor=None):
    """Only counts of unresolved changes to registered contacts, never identities or phone numbers."""
    import homecare_team_review

    now = time.time() if now is None else now
    owners, people = _review_rooms(db, patients, allowed, now)
    if not owners:
        return {}
    if observe is None:
        raise ValueError("not_available")
    _, observations, items = _collect(db, owners, observe, now, review_people=people)
    candidates = [item for item in items if _pending(item)]
    if not candidates:
        return {}
    homecare_team_review.apply_count_decisions(db, actor, candidates)
    counts = Counter(item["patient_id"] for item in candidates if _pending(item))
    expiry = _expiry(observations, now)
    return {pid: {"patient_id": pid, "count": count, "valid_until": expiry,
                  "valid_for_seconds": max(0, expiry - now)} for pid, count in counts.items()}
