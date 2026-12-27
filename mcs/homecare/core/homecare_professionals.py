"""Observed MCS professionals and the contacts explicitly selected for each patient."""
from datetime import datetime
import time

import homecare_links as links
import homecare_records as records
import patient_channels
from homecare_store import Conflict, audit, transaction
from mcs_util import payload_hash, positive, valid_hash
from self_identity import normalize_sender_id
from site_time import JST


def active(db, patient_id, *, allowed, mcs_patients):
    """Show a registration only while its own room and patient link are still verified."""
    from homecare_team_view import room_owners

    rows = db.execute("""
        SELECT professional_id,project_id,name,profession,organization,CAST(sender_id AS TEXT) AS sender_id
        FROM patient_professionals WHERE patient_id=? AND ended_at IS NULL
          AND linked_at >= (SELECT at FROM patient_mcs_actions WHERE patient_id=? ORDER BY link_id DESC LIMIT 1)
        ORDER BY organization,name,professional_id""", (patient_id, patient_id))
    contacts = [row for row in rows if allowed is None or row["project_id"] in allowed]
    if not contacts:
        return []
    requested = {row["project_id"] for row in contacts}
    scope = {r["project_id"]: r for r in mcs_patients() if allowed is None or r["project_id"] in allowed}
    # Check siblings for ambiguous charts before narrowing the result to the source of each contact.
    rooms = patient_channels.related(scope, requested)
    charts, _ = patient_channels.charts(rooms)
    identified = {room["project_id"] for chart in charts.values() for room in chart}
    owners = room_owners(db, {patient_id}, requested & identified, rooms=rooms)
    return [dict(row) for row in contacts if row["project_id"] in owners]


def _text(value):
    return " ".join(value.split()) if isinstance(value, str) and "\x00" not in value else ""


def _latest_senders(posts, excluded):
    """Use the latest post with an affiliation for each sender, across both rooms."""
    latest = {}
    for row in posts:
        sender, kind = row["sender_id"], _text(row["sender_type"])
        if (not positive(sender) or sender in excluded
                or kind.casefold() in {"patient", "family", "relative", "system", "bot", "患者", "家族"}
                or not _text(row["sender_name"]) or not _text(row["organization"])):
            continue
        previous = latest.get((sender, kind))
        if previous is None or (row["posted_at_ts"] or 0, row["message_id"]) > (
                previous["posted_at_ts"] or 0, previous["message_id"]):
            latest[sender, kind] = row
    return latest


def _staff_ids(db):
    return {normalize_sender_id(row[0]) for row in db.execute(
        "SELECT external_id FROM staff_identities WHERE kind='mcs_sender' AND ended_at IS NULL")}


def _organizations(row):
    # mcs_payload.organization joins stations with a comma and a space.
    return dict.fromkeys(filter(None, (_text(value) for value in row["organization"].split(", "))))


def _directory_projects(db, patients, allowed):
    if patients is None:
        return None
    channels = links.personal_channels(links.current_rows(db), allowed=allowed)
    return {pid for patient in patients for pid in channels.get(patient, ())}


def directory(db, patients, *, allowed, observe):
    """Read observed affiliations independently of staff selections. None includes unlinked personal rooms."""
    if observe is None:
        raise ValueError("not_available")
    projects = _directory_projects(db, patients, allowed)
    evidence = set()

    def observations(posts):
        for row in posts:
            sender, kind = row["sender_id"], row["sender_type"]
            if kind.casefold() == "staff" or row["has_title"]:
                evidence.add((sender, kind))
            yield row

    with observe(projects, directory="posts") as (visible, posts, own):
        excluded = _staff_ids(db).union(own)
        latest = _latest_senders(observations(posts), set())
    # The stored comma-separated string does not preserve station boundaries.
    items = [{"name": _text(row["sender_name"]), "profession": _text(row["profession"]),
              "organization": _text(row["organization"]), "sender_id": str(sender),
              "sender_type": kind, "observed_at": row["posted_at_ts"]}
             for (sender, kind), row in latest.items() if (sender, kind) in evidence and sender not in excluded]
    items.sort(key=lambda item: (item["organization"], item["name"], item["sender_id"], item["sender_type"]))
    # Own identifiers have no type. A single visible sender can still be a different account.
    uncertain = any(sender in excluded for sender, kind in latest.keys() & evidence)
    return {"projects": visible, "items": items, "identity_uncertain": uncertain}


def _role_summary(rosters, excluded, profile):
    """Aggregate pairs, not people. Never fill a missing job or station from another observation."""
    stations = {_text(name) for name in profile.get("organizations") or ()}
    stations.update(_text(station.get("name")) for station in profile.get("stations") or () if isinstance(station, dict))
    stations.discard("")
    by_sender = {}
    counts = dict.fromkeys(("complete", "empty", "unknown", "stale", "failed"), 0)
    earliest = latest = None
    for state, fetched, rows in rosters:
        counts[state] += 1
        if fetched is None:
            continue
        earliest = fetched if earliest is None else min(earliest, fetched)
        latest = fetched if latest is None else max(latest, fetched)
        for row in rows:
            sender, kind = row["id"], _text(row["type"])
            if row["is_self"] is True:
                excluded.add(sender)
                continue
            org = _text(row["facility"])
            jobs = {_text(job) for job in row["professions"] or ()} - {""}
            if (org in stations or not (org or jobs)
                    or not (kind.casefold() in {"medical", "staff"} or kind.casefold() == "user" and jobs)):
                continue
            by_sender.setdefault(sender, set()).update((org, job) for job in jobs or {""})
    # A later room can identify the same numeric ID as ours. Only now discard IDs.
    pairs = {pair for sender, values in by_sender.items() if sender not in excluded for pair in values}
    return {"items": [{"organization": org, "profession": job} for org, job in sorted(pairs)],
            "rooms": counts, "identity_uncertain": not excluded.isdisjoint(by_sender),
            "valid_for_seconds": max(0, earliest + 86400 - time.time()) if earliest is not None else None,
            "latest_date": datetime.fromtimestamp(latest, JST).date().isoformat() if latest is not None else None}


def roles(db, patients, *, allowed, observe):
    """Anonymous roles from the daily directory only, without reading chat posts or manual rosters."""
    if observe is None:
        raise ValueError("not_available")
    projects = _directory_projects(db, patients, allowed)
    with observe(projects, directory="roles") as (visible, rosters, own, profile):
        result = _role_summary(rosters, _staff_ids(db).union(own), profile)
    result["rooms"]["unknown"] = len(visible) - sum(result["rooms"].values())
    return {**result, "projects": visible}


def _visible_sources(projects, allowed, observe):
    """Verify source rooms without consuming any posts or returning former room labels."""
    requested = projects if allowed is None else projects.intersection(allowed)
    if not requested or observe is None:
        return requested
    with observe(sorted(requested)) as (visible, _, _):
        return requested.intersection(visible)


def _candidate_registrations(db, patient_id, visible, linked_at, *, allowed, observe, latest):
    """Separate current selections from old ones that can be replaced with explicit consent."""
    existing, previous, rooms = set(), {}, {}
    rows = db.execute("""
        SELECT p.professional_id,p.project_id,p.sender_id,p.sender_type,p.organization,p.linked_at,
               s.source_id,s.project_id,s.organization,s.linked_at
        FROM patient_professionals p LEFT JOIN patient_professional_sources s
          ON s.professional_id=p.professional_id AND s.ended_at IS NULL
        WHERE p.patient_id=? AND p.ended_at IS NULL ORDER BY p.professional_id,s.source_id""", (patient_id,))
    for key, project, sender, kind, org, at, source_id, room, affiliation, confirmed in rows:
        identity = (sender, kind, org)
        if at >= linked_at:
            if project in visible:
                existing.add(identity)
            if room in visible and confirmed >= linked_at:
                existing.add((sender, kind, affiliation))
        elif (sender, kind) in latest and org in _organizations(latest[sender, kind]):
            proof = previous.setdefault(identity, [key, project, at])
            sources = rooms.setdefault(identity, {project})
            if source_id is not None:
                proof.append([source_id, room, confirmed])
                sources.add(room)
    # A former room may no longer be linked to this patient. Verify access separately
    # from the current patient observations and bind every affected source to consent.
    former = {project for sources in rooms.values() for project in sources} - visible
    permitted = visible | _visible_sources(former, allowed, observe)
    previous = {identity: proof for identity, proof in previous.items() if rooms[identity] <= permitted}
    return existing, previous


def candidates(db, patient_id, *, allowed, observe):
    """Offer one choice per observed sender and station within the patient's visible rooms."""
    patient = records.get(db, "patient", patient_id)
    current = links.current_rows(db, patient_id=patient_id)
    projects = links.personal_channels(current, allowed=allowed).get(patient_id, [])
    if not projects or observe is None:
        return {"projects": [], "items": []}
    staff = _staff_ids(db)
    with observe(projects) as (visible, posts, own):
        latest = _latest_senders(posts, staff.union(own))
    # A registration from an inaccessible room cannot hide a visible observation.
    # Recheck uniqueness at insertion without disclosing the other source.
    decision = links.history(db, patient_id)[0]
    existing, previous = _candidate_registrations(db, patient_id, set(visible), decision["at"],
                                                  allowed=allowed, observe=observe, latest=latest)
    # Pin the patient, room decision and history of contact changes. An old dialog cannot
    # restore a removed contact or confirm a different person after a re-link.
    revision = db.execute("SELECT max(professional_id),count(ended_at) FROM patient_professionals "
                          "WHERE patient_id=?", (patient_id,)).fetchone()
    state = [patient_id, patient["version"], decision["link_id"], visible, list(revision)]
    choices = []
    for (sender, kind), row in latest.items():
        name = _text(row["sender_name"])
        if row["project_id"] not in visible:
            continue
        for org in _organizations(row):
            if (sender, kind, org) in existing:
                continue
            item = {"name": name, "profession": _text(row["profession"]), "organization": org,
                    "sender_id": str(sender), "project_id": row["project_id"], "observed_at": row["posted_at_ts"]}
            proof = previous.get((sender, kind, org))
            if proof:
                item["replace_previous"] = True
            choices.append({**item, "sender_type": kind, "revision": payload_hash([state, kind, item, proof])})
    choices.sort(key=lambda item: (-(item["observed_at"] or 0), item["organization"], item["name"], item["sender_id"]))
    return {"projects": visible, "items": choices, "patient_version": patient["version"]}


def link(db, patient_id, revision, *, actor, allowed, observe, replace_previous=False):
    """Re-resolve the selected contact. No client-supplied name or station becomes a record."""
    if not valid_hash(revision) or type(replace_previous) is not bool:
        raise ValueError("bad_request")
    with transaction(db):
        records.require_actor(db, actor)
        options = candidates(db, patient_id, allowed=allowed, observe=observe)
        choice = next((item for item in options["items"] if item["revision"] == revision), None)
        if choice is None or choice.get("replace_previous", False) != replace_previous:
            raise Conflict("version_conflict")
        old = db.execute(
            "SELECT professional_id FROM patient_professionals WHERE patient_id=? AND sender_id=? "
            "AND sender_type=? AND organization=? AND ended_at IS NULL",
            (patient_id, int(choice["sender_id"]), choice["sender_type"], choice["organization"])).fetchone()
        if (old is not None) != replace_previous:
            raise Conflict("version_conflict")
        if replace_previous:
            end(db, patient_id, old[0], actor=actor, allowed=allowed)
        key = db.execute(
            "INSERT INTO patient_professionals(patient_id,project_id,sender_id,sender_type,name,profession,"
            "organization,linked_by,linked_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (patient_id, choice["project_id"], int(choice["sender_id"]), choice["sender_type"], choice["name"],
             choice["profession"], choice["organization"], actor, time.time())).lastrowid
        audit(db, actor, "patient_professional.link", key, None,
              {"patient_id": patient_id, "project_id": choice["project_id"]})
        return {"professional_id": key, "patient_id": patient_id}


def end(db, patient_id, professional_id, *, actor, allowed, observe=None):
    """End only this selected relationship and retain its audit history."""
    with transaction(db):
        records.require_actor(db, actor)
        row = db.execute("SELECT project_id FROM patient_professionals "
                         "WHERE patient_id=? AND professional_id=? AND ended_at IS NULL",
                         (patient_id, professional_id)).fetchone()
        if row is None:
            raise Conflict("version_conflict")
        sources = [dict(r) for r in db.execute(
            "SELECT source_id,project_id FROM patient_professional_sources "
            "WHERE professional_id=? AND ended_at IS NULL ORDER BY source_id", (professional_id,))]
        projects = {row[0], *(source["project_id"] for source in sources)}
        if projects != _visible_sources(projects, allowed, observe):
            raise Conflict("version_conflict")
        ended = time.time()
        db.execute("UPDATE patient_professionals SET ended_at=?,ended_by=? WHERE professional_id=?",
                   (ended, actor, professional_id))
        db.execute("UPDATE patient_professional_sources SET ended_at=?,ended_by=? "
                   "WHERE professional_id=? AND ended_at IS NULL", (ended, actor, professional_id))
        audit(db, actor, "patient_professional.end", professional_id,
              {"patient_id": patient_id, "project_id": row[0], "sources": sources}, None)
