"""Staff decisions and initial imports linking patients to MCS channels or shared facility rooms.

The links are kept as an append-only history and shared by every profession module."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import time

import patient_channels
from homecare_records import get, record_id, require_actor
from patient_name_search import patient_name_key
from homecare_store import Conflict, audit, transaction
from mcs_util import positive


KINDS = ("patient_room", "facility_group")
_ALL_PATIENTS = object()


def _has_channels(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='patient_mcs_actions'").fetchone() is not None


def _active(db, *, projects=(), patient_id=_ALL_PATIENTS):
    """One active decision per patient. A read-only job may see a pre-import ledger."""
    source = "patient_mcs_actions" if _has_channels(db) else "patient_mcs_links"
    filters, params = [], []
    if patient_id is not _ALL_PATIENTS:
        filters.append("patient_id=?")
        params.append(patient_id)
    if projects:
        filters.append("project_id IN (" + ",".join("?" for _ in projects) + ")")
        params.extend(projects)
    where = "WHERE " + " AND ".join(filters) if filters else ""
    rows = db.execute(f"""WITH decisions AS (
        SELECT link_id,patient_id,project_id,action,kind FROM {source} {where})
        SELECT l.patient_id,l.project_id,l.action,l.kind FROM decisions l
        JOIN (SELECT patient_id,project_id,max(link_id) AS link_id FROM decisions
              GROUP BY patient_id,project_id) latest USING(link_id)
        WHERE l.action='link'""", params)
    return source, [dict(row) for row in rows]


def _channels(db, *, projects=()):
    channels = {}
    where = "WHERE a.project_id IN (" + ",".join("?" for _ in projects) + ")" if projects else ""
    for row in db.execute(f"""SELECT a.project_id,b.project_id FROM mcs_patient_channels a
                              JOIN mcs_patient_channels b USING(karte_id) {where} ORDER BY b.project_type""", projects):
        channels.setdefault(row[0], []).append(row[1])
    return channels


def holds(db):
    """Unavailable source rooms, retaining compatibility with older read-only ledgers."""
    if not any(row[1] == "hold_reason" for row in db.execute("PRAGMA table_info(mcs_patient_channels)")):
        return {}
    return dict(db.execute("SELECT project_id,hold_reason FROM mcs_patient_channels WHERE hold_reason IS NOT NULL"))


def review_projects(db, rooms=()):
    """Return disputed project IDs, including visible peers of a disputed chart."""
    if not db.execute("PRAGMA table_info(mcs_chart_reviews)").fetchone():
        return set()
    charts = set()
    projects = set()
    for chart, project in db.execute("SELECT karte_id,project_id FROM mcs_chart_reviews"):
        charts.add(chart)
        projects.add(project)
    projects.update(row["project_id"] for row in rooms if row.get("karte_id") in charts)
    return projects


def require_available(db, projects, *, rooms=None):
    """Neither a preview nor a staff decision may attach an unresolved source."""
    if rooms is not None:
        # A disputed chart may have no saved channel yet. Check the same visible
        # peers as import before accepting even a single-room confirmation.
        identified, _ = patient_channels.charts(rooms)
        for chart, peers in patient_channels.chart_index(rooms).items():
            if chart not in identified and any(
                    row["project_id"] in projects and patient_channels.eligible(row) for row in peers):
                raise Conflict("version_conflict")
    if not unavailable_sources(db, rooms=rooms, allowed=projects).isdisjoint(projects):
        raise Conflict("version_conflict")


def _channel_decisions(db, projects=()):
    source, decisions = _active(db, projects=projects)
    channels = None if source == "patient_mcs_links" else _channels(db, projects=projects)
    return decisions, channels


def separate_projects(db, *, unavailable=None, projects=()):
    """Keep disputed sources and independent staff decisions out of inferred MCS pairs."""
    decisions, channels = _channel_decisions(db, projects)
    return _separate(decisions, channels, holds(db) if unavailable is None else unavailable)


def standalone_rooms(db):
    """Rooms staff linked on their own, outside any registered channel.

    Unlike ``separate_projects``, neither a hold nor a sibling not imported yet counts: no one decided those."""
    return _standalone(*_channel_decisions(db))


def _standalone(decisions, channels):
    return {row["project_id"] for row in decisions if channels is None or row["project_id"] not in channels}


def _separate(decisions, channels, unavailable):
    if channels is None:
        return _standalone(decisions, channels)
    separate = set(unavailable) | _standalone(decisions, channels)
    for project, ids in channels.items():
        if len(ids) == 1 or not separate.isdisjoint(ids):
            separate.add(project)
    return separate


def reserved_rows(db, *, project=None, patient_id=_ALL_PATIENTS):
    """A hold suspends access. The original staff decision still reserves the channel."""
    if project is not None:
        # Either side may be the historical anchor. Expand only the requested source.
        _, active = _active(db, projects=channel_projects(db, project), patient_id=patient_id)
        return [{**row, "project_id": project} for row in active]
    source, active = _active(db, patient_id=patient_id)
    if source == "patient_mcs_links" or not active:
        return active
    if patient_id is not _ALL_PATIENTS:
        return [{**row, "project_id": pid}
                for row in active for pid in channel_projects(db, row["project_id"])]
    return _expanded(active, _channels(db))


def _expanded(active, channels):
    return [{**row, "project_id": project}
            for row in active for project in channels.get(row["project_id"], [row["project_id"]])]


def ledger_holds(db, rooms=()):
    """Return saved holds and all ledger exclusions. A pending review alone is not a saved hold."""
    saved = set(holds(db))
    return saved, saved | review_projects(db, rooms)


def unavailable_sources(db, *, mcs_db=None, rooms=None, project=None, allowed=None, identified=None, decisions=None):
    """Check registered identities without treating out-of-scope rooms as absent."""
    if rooms is None and mcs_db is not None:
        rooms = patient_channels.rooms(mcs_db, allowed, project=project)
    held = ledger_holds(db, rooms or ())[1]
    if rooms is not None and _has_channels(db):
        sql = "SELECT project_id,karte_id,project_type FROM mcs_patient_channels"
        if project is not None:
            saved = db.execute(sql + " WHERE project_id=?", (project,))
        elif allowed is not None and len(allowed) <= 2:
            saved = db.execute(sql + " WHERE project_id IN (" + ",".join("?" for _ in allowed) + ")", tuple(allowed))
        else:
            saved = db.execute(sql)
        known = {pid: (chart, kind) for pid, chart, kind in saved if allowed is None or pid in allowed}
        if known:
            held.update(patient_channels.discrepancies(known, rooms, identified=identified))
    if rooms is not None:
        held.update(row["project_id"] for row in rooms if patient_channels.inactive(row))
        # Facility groups and manually linked rooms without a chart have no channel row to compare above.
        # Check only observed kinds. Older snapshots can lack project_type altogether.
        shared = {row["project_id"]: row["project_type"] == "group" for row in rooms
                  if row.get("project_type") and (allowed is None or row["project_id"] in allowed)}
        if shared:
            if decisions is None:
                _, decisions = _active(db, projects=tuple(shared) if len(shared) <= 2 else ())
            held.update(row["project_id"] for row in decisions if row["project_id"] in shared
                        and shared[row["project_id"]] != (row["kind"] == "facility_group"))
    return held


def usable_rows(rows, unavailable):
    """Keep the reserved rows in their original order, excluding unavailable rooms."""
    return [row for row in rows if row["project_id"] not in unavailable]


def current_rows(db, *, mcs_db=None, rooms=None, project=None, patient_id=_ALL_PATIENTS, allowed=None):
    """Usable sources, optionally checked against an MCS read newer than the last import."""
    rows = reserved_rows(db, project=project, patient_id=patient_id)
    held = unavailable_sources(db, mcs_db=mcs_db, rooms=rooms, project=project, allowed=allowed, decisions=rows)
    return usable_rows(rows, held)


def confirmed_sources(db, *, patient_id=None, rooms=()):
    """The exact patient / source pairs seen in the latest active staff confirmation."""
    clause = "" if patient_id is None else "WHERE patient_id=?"
    params = () if patient_id is None else (patient_id,)
    extra = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='patient_mcs_link_sources'").fetchone()
    join = "LEFT JOIN patient_mcs_link_sources s USING(link_id)" if extra else ""
    rows = db.execute(f"""SELECT l.patient_id,l.project_id,{"s.project_id" if extra else "NULL"} FROM patient_mcs_links l
        JOIN (SELECT max(link_id) AS link_id FROM patient_mcs_links {clause} GROUP BY patient_id) latest USING(link_id)
        {join}
        WHERE l.action='link' AND l.kind='patient_room'""", params)
    pairs = {(patient, project) for patient, original, extra in rows
             for project in (original, extra) if project is not None}
    # A decision made before chart IDs were available proves the room, not a later chart.
    # Keep the historic decision intact. A new confirmation pins a currently observed identity.
    charted = {row["project_id"] for row in rooms if patient_channels.valid_id(row.get("karte_id"))}
    if not charted or not pairs:
        return pairs
    pinned = set()
    if _has_channels(db):
        pinned = {row[0] for row in db.execute("SELECT project_id FROM mcs_patient_channels")}
    return {(patient, project) for patient, project in pairs if project not in charted or project in pinned}


def current(db, *, allowed=None):
    """One preferred visible project per patient. A hidden link is still a link."""
    return directory_links(db, allowed=allowed)[0]


def directory_links(db, *, allowed, rooms=None):
    """Preferred visible room and review status from the same set of reserved links."""
    result = {}
    rows = reserved_rows(db)
    held = unavailable_sources(db, rooms=rooms, allowed=allowed, decisions=rows)
    for row in rows:
        patient, project = row["patient_id"], row["project_id"]
        if result.setdefault(patient, None) is None and project not in held and (allowed is None or project in allowed):
            result[patient] = project
    return result, _paused(rows, held, allowed)


def _paused(rows, held, allowed):
    return {row["patient_id"] for row in rows
            if row["project_id"] in held and (allowed is None or row["project_id"] in allowed)}


def snapshot_channels(db, rooms, *, allowed, identified=None):
    """Usable links, patients on hold and non-pairable rooms for a single published view."""
    decisions, channels = _channel_decisions(db)
    rows = decisions if channels is None else _expanded(decisions, channels)
    held = unavailable_sources(db, rooms=rooms, allowed=allowed, identified=identified, decisions=rows)
    return ([row for row in rows if row["project_id"] not in held], _paused(rows, held, allowed),
            _separate(decisions, channels, held))


def snapshot_pairs(db, rooms, *, allowed):
    """Resolve patient links and MCS pairs from one set of scoped witnesses and decisions."""
    identified, _ = patient_channels.charts(rooms)
    links, paused, separate = snapshot_channels(db, rooms, allowed=allowed, identified=identified)
    return links, paused, patient_channels.pairs_from_charts(identified, separate=separate)


def personal_channels(rows, *, allowed=None):
    """Visible individual source rooms per patient, excluding shared facilities."""
    channels = {}
    for row in rows:
        if row["kind"] == "patient_room" and (allowed is None or row["project_id"] in allowed):
            channels.setdefault(row["patient_id"], []).append(row["project_id"])
    return channels


def sole_channels(channels):
    """``personal_channels`` without a room linked to two patients: its posts cannot say whom they are about."""
    owners = Counter(project for projects in channels.values() for project in set(projects))
    return {pid: own for pid, projects in channels.items() if (own := [p for p in projects if owners[p] == 1])}


def projects_of(db, patient_id):
    """All source rooms currently linked to a patient, medical first."""
    return [row["project_id"] for row in current_rows(db, patient_id=patient_id)]


def channel_projects(db, project):
    """The registered source IDs even when a channel has been manually disconnected."""
    if not _has_channels(db):
        return [project]
    return [row[0] for row in db.execute(
        "SELECT project_id FROM mcs_patient_channels WHERE karte_id="
        "(SELECT karte_id FROM mcs_patient_channels WHERE project_id=?) ORDER BY project_type",
        (project,))] or [project]


def patients_of(db, project_id, *, kind=None, mcs_db=None):
    """Ledger patients currently linked to one MCS room; a facility group room may have several."""
    if type(project_id) is not int or project_id <= 0:
        return []
    return sorted(row["patient_id"] for row in current_rows(db, project=project_id, mcs_db=mcs_db)
                  if kind is None or row["kind"] == kind)


def residents_of(db, project_id):
    """Residents linked to a facility group room."""
    return patients_of(db, project_id, kind="facility_group")


def patient_of(db, project_id):
    """The one patient whose own room this is; a facility group room never names a person, even with one resident."""
    patients = patients_of(db, project_id, kind="patient_room")
    return patients[0] if len(patients) == 1 else None


def _remember_channel(db, project_id, rooms):
    """Pin only the selected room from this decision's snapshot, never a later import."""
    if db.execute("SELECT 1 FROM mcs_patient_channels WHERE project_id=?", (project_id,)).fetchone():
        return
    charts, _ = patient_channels.charts(rooms)
    for chart, members in charts.items():
        for row in members:
            if row["project_id"] != project_id:
                continue
            # Joining a saved sibling would silently expand the reviewed scope.
            if db.execute("SELECT 1 FROM mcs_patient_channels WHERE karte_id=?", (chart,)).fetchone():
                raise Conflict("version_conflict")
            db.execute("""INSERT INTO mcs_patient_channels
                          (project_id,karte_id,project_type,created_at) VALUES(?,?,?,?)""",
                       (project_id, chart, row["project_type"], time.time()))
            return


def link_tx(db, patient_id, project_id, *, actor, reason="", kind="patient_room",
            reviewed=(), confirm_current=False, rooms=()):
    """The checked patient-MCS link inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("link write outside transaction")
    _check(project_id, reason)
    require_actor(db, actor)
    get(db, "patient", patient_id)
    if kind not in KINDS:
        raise ValueError("bad_request")
    projects = channel_projects(db, project_id)
    require_available(db, projects)
    if reviewed and list(reviewed) != projects:
        raise Conflict("version_conflict")
    if confirm_current:
        # Keep the original anchor even if the medical side arrived second.
        current = next(iter(_active(db, patient_id=patient_id)[1]), None)
        checked = confirmed_sources(db, patient_id=patient_id, rooms=rooms)
        if (not reviewed or kind != "patient_room" or not current or current["kind"] != kind
                or current["project_id"] not in projects or all((patient_id, pid) in checked for pid in projects)):
            raise Conflict("version_conflict")
        if rooms and _has_channels(db):
            _remember_channel(db, project_id, rooms)
        _record(db, patient_id, current["project_id"], "link", actor, "MCSの対応付けを確認", kind, reviewed)
        return
    if _active(db, patient_id=patient_id)[1]:
        raise Conflict("already_linked")
    _, same_project = _active(db, projects=projects)
    if kind == "patient_room" and same_project or kind == "facility_group" and any(row["kind"] != "facility_group" for row in same_project):
        raise Conflict("already_linked")
    if kind == "patient_room" and rooms and _has_channels(db):
        _remember_channel(db, project_id, rooms)
    _record(db, patient_id, project_id, "link", actor, reason, kind, reviewed)


def link(db, patient_id, project_id, *, actor, reason="", kind="patient_room"):
    """Link a patient to their own room, or a resident to a facility group room after a person confirms it."""
    with transaction(db):
        link_tx(db, patient_id, project_id, actor=actor, reason=reason, kind=kind)


def unlink_tx(db, patient_id, project_id, *, actor, reason=""):
    """The checked patient-MCS unlink inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("link write outside transaction")
    _check(project_id, reason)
    require_actor(db, actor)
    active = next(iter(_active(db, patient_id=patient_id)[1]), None)
    if not active or project_id not in channel_projects(db, active["project_id"]):
        raise Conflict("not_linked")
    # Undo the original decision even if the other side of the channel was selected.
    _record(db, patient_id, active["project_id"], "unlink", actor, reason, active["kind"])


def unlink(db, patient_id, project_id, *, actor, reason=""):
    with transaction(db):
        unlink_tx(db, patient_id, project_id, actor=actor, reason=reason)


def room_history_heads(db, *, projects=None):
    """Last staff action per room, so a temporary link cannot restore an old preview."""
    where = "" if projects is None else " WHERE project_id IN (SELECT value FROM json_each(?))"
    args = () if projects is None else (json.dumps(list(projects)),)
    return dict(db.execute("SELECT project_id,max(link_id) FROM patient_mcs_links" + where +
                           " GROUP BY project_id", args))


def channel_history_heads(db, projects):
    """For each visible room, include link decisions made on the other side of its chart."""
    projects = tuple(projects)
    if not projects:
        return {}
    peers = _channels(db, projects=projects) if _has_channels(db) else {}
    rooms = set(projects).union(*peers.values())
    heads = room_history_heads(db, projects=rooms)
    # The action IDs increase across rooms. Never return a hidden peer's room ID.
    result = {}
    for project in projects:
        latest = max((heads.get(room, 0) for room in peers.get(project, (project,))), default=0)
        if latest:
            result[project] = latest
    return result


def history_heads(db, *, patient_id=None):
    """Latest link or unlink (including initial imports) for each patient with a decision."""
    where = "" if patient_id is None else " WHERE patient_id=?"
    args = () if patient_id is None else (patient_id,)
    return dict(db.execute("SELECT patient_id,max(link_id) FROM patient_mcs_actions" + where +
                           " GROUP BY patient_id", args))


def check_history(db, patient_id, last_link_id):
    """Reject a stale decision even if the same patient and room were unlinked and linked again."""
    latest = history_heads(db, patient_id=patient_id).get(patient_id, 0)
    if type(last_link_id) is not int or last_link_id != latest:
        raise Conflict("version_conflict")


def history(db, patient_id):
    return [dict(row) for row in db.execute(
        "SELECT link_id,project_id,kind,action,reason,actor_staff_id,at FROM patient_mcs_actions "
        "WHERE patient_id=? ORDER BY link_id DESC", (patient_id,))]


def channel_name(scope, ids):
    """Use the first nonblank visible name, including charts with a nameless medical room."""
    for project in ids:
        name = scope[project].get("patient_name")
        if isinstance(name, str) and name.strip():
            return name
    return ""


def available_rooms(db, mcs_patients, taken):
    """Offer each free, fully visible personal channel once for staff confirmation."""
    scope = {row["project_id"]: row for row in mcs_patients if row.get("project_type") != "group"}
    channels = _channels(db)
    held = unavailable_sources(db, rooms=scope.values(), allowed=scope)
    rooms = []
    for project, row in scope.items():
        ids = channels.get(project, [project])
        if project != ids[0] or any(pid not in scope or pid in taken or pid in held for pid in ids):
            continue
        if len(ids) > 1:
            row = {**row, "project_ids": ids, "patient_name": channel_name(scope, ids)}
        rooms.append(row)
    return rooms


def attach_reasons(rooms, scope, deferrals, taken):
    """Put each deferral's reason on the room it concerns. Those that cannot be linked now are returned apart.

    A missing chart number is read from MCS alone, so it outlives the staff's link. Once linked, nothing is left to decide."""
    offered = {project: room for room in rooms for project in room.get("project_ids", [room["project_id"]])}
    waiting = []
    for row in deferrals:
        ids = row["project_ids"]
        free = {id(offered[project]): offered[project] for project in ids if project in offered}
        for room in free.values():
            room["reason"] = row["reason"]
        settled = row["reason"] == "no_chart" and taken.issuperset(ids)
        if ids and not free and not settled:
            waiting.append({**row, "patient_name": channel_name(scope, ids)})
    return waiting


def intake_teams(db, patients):
    """Read only the current assignments of selectable people in an unrestricted intake list."""
    if not patients:
        return
    teams = {person["patient_id"]: [] for person in patients}
    for row in db.execute(
            "SELECT t.patient_id,t.assignment_id,t.role,t.staff_id,s.name AS staff_name "
            "FROM care_team t JOIN staff s USING(staff_id) WHERE t.ended_at IS NULL "
            "AND t.patient_id IN (SELECT value FROM json_each(?)) ORDER BY t.patient_id,t.role,t.started_at,t.assignment_id",
            (json.dumps(list(teams)),)):
        member = dict(row)
        patient_id = member.pop("patient_id")
        teams[patient_id].append(member)
    for person in patients:
        person["team"] = teams[person["patient_id"]]


def candidate_index(rooms, taken):
    """Fold each free room name once, retaining source order and all same-name candidates."""
    result = defaultdict(list)
    for position, row in enumerate(rooms):
        if row["project_id"] in taken or not row.get("patient_name") or row.get("project_type") == "group":
            continue
        fields = {key: row[key] for key in ("project_id", "patient_name", "project_ids", "revision") if key in row}
        result[patient_name_key(row["patient_name"])].append((position, fields))
    return result


def matching_rooms(patient, index):
    """Name and kana can match different rooms or the same room. Keep the original order."""
    names = {key for key in (patient_name_key(patient["name"]), patient_name_key(patient["kana"])) if key}
    matches = (entry for name in names for entry in index.get(name, ()))
    return [row for _, row in sorted(matches)]


def candidates(db, patient_id, mcs_patients, *, taken=None):
    """MCS patient rooms whose patient name matches after folding; suggestions for a person to confirm.

    A facility group room is never suggested: linking one is a deliberate choice by its ID."""
    patient = get(db, "patient", patient_id)
    if taken is None:
        taken = {row["project_id"] for row in current_rows(db)}
        mcs_patients = available_rooms(db, mcs_patients, taken)
    return matching_rooms(patient, candidate_index(mcs_patients, taken))


def _check(project_id, reason):
    if not positive(project_id):
        raise ValueError("bad_project")
    if not isinstance(reason, str) or len(reason) > 200:
        raise ValueError("bad_reason")


def _record(db, patient_id, project_id, action, actor, reason, kind, reviewed=()):
    cursor = db.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,kind,reason,actor_staff_id,at) "
                        "VALUES(?,?,?,?,?,?,?)", (patient_id, project_id, action, kind, reason.strip(), actor, time.time()))
    event = {"link_id": cursor.lastrowid, "project_id": project_id, "kind": kind, "reason": reason.strip()}
    if len(reviewed) > 1:
        db.executemany("INSERT INTO patient_mcs_link_sources(link_id,project_id) VALUES(?,?)",
                       [(cursor.lastrowid, pid) for pid in reviewed if pid != project_id])
        event["projects"] = list(reviewed)
    audit(db, actor, f"patient.{action}_mcs", patient_id, None, event)


def patient_in_scope(db, patient_id, allowed):
    """A restricted launch reaches a patient only when one of their linked rooms is inside its scope.

    ``allowed`` None is the whole office and reaches everyone. An unlinked patient is outside every
    restricted scope, matching the filtering rule of office-wide lists (#1206)."""
    if allowed is None:
        return True
    return any(row["project_id"] in allowed for row in current_rows(db, patient_id=patient_id))


def in_scope_patient_ids(db, allowed):
    """The ids of every patient a launch scope reaches; None when the launch is the whole office.

    Office-wide list routes filter their rows by this set (#1206): a restricted launch never reads
    a row of a patient outside its scope, however the row is shaped."""
    if allowed is None:
        return None
    return {row["patient_id"] for row in current_rows(db) if row["project_id"] in allowed}


def require_patient_scope(db, patient_id, allowed):
    """Refuse a patient outside the launch scope with the fixed ``project_not_allowed``."""
    if positive(patient_id) and not patient_in_scope(db, patient_id, allowed):
        raise ValueError("project_not_allowed")


def patients_clause(patients, column):
    """SQL fragment and its values limiting ``column`` to the given patient set (#1206).

    The fragment starts with AND and is empty when ``patients`` is None (no filter); an empty set
    matches nothing. ``column`` is a fixed literal at the call sites, never request input.
    Scopes beyond 500 patients switch to a single json bind — the only shape that actually stays
    below SQLite's per-statement variable limit on any build."""
    if patients is None:
        return "", ()
    if not patients:
        return " AND 0 ", ()
    ids = sorted(patients)
    if len(ids) <= 500:
        return " AND " + column + " IN (" + ",".join("?" for _ in ids) + ") ", tuple(ids)
    # SQLite's variable limit counts every bind of the whole statement, so splitting IN clauses could
    # never dodge it; one json array is a single bind however large the scope (the suggestions board
    # already filters the same way). Small scopes keep the plain IN clause above.
    return " AND " + column + " IN (SELECT value FROM json_each(?)) ", (json.dumps(ids),)


def scope_clause(db, allowed, column):
    """SQL fragment and its values limiting ``column`` to the launch scope's patients (#1206)."""
    return patients_clause(in_scope_patient_ids(db, allowed), column)


def drop_out_of_scope(db, allowed, *row_lists):
    """Remove every row of a patient outside the launch scope; the whole office keeps all rows."""
    inside = in_scope_patient_ids(db, allowed)
    if inside is None:
        return
    for rows in row_lists:
        rows[:] = [row for row in rows if row["patient_id"] in inside]


def compose_scope(inside, selected):
    """Compose the launch scope with a user-selectable patient filter; None means unfiltered on either axis."""
    if inside is None:
        return selected
    if selected is None:
        return inside
    return inside & selected


def require_params_in_scope(db, allowed, mapping):
    """Refuse every direct patient reference outside the launch scope in one request's params or body (#1147).

    The central guard the read dispatches apply by the route's declared subject: an out-of-scope
    ``patient``/``patient_id`` answers ``project_not_allowed`` before the handler's own validation runs,
    however the rest of the request is shaped. Ids that are absent or malformed are skipped — the
    endpoint's own validation answers those. Endpoints that name their patient indirectly (a prescription
    or visit id) resolve and check in their handler with ``require_row_patient_scope``."""
    if allowed is None or not isinstance(mapping, dict):
        return
    for key in ("patient", "patient_id"):
        try:
            patient_id = record_id(mapping.get(key))
        except ValueError:
            continue
        require_patient_scope(db, patient_id, allowed)


def require_row_patient_scope(db, table, key, row_id, allowed):
    """The scope guard for an endpoint that names its patient indirectly (#1147): resolve the row's patient
    and refuse it when out of scope. A missing row gets the same refusal, so a restricted launch cannot tell
    which ids exist outside its scope (#1206); the whole office keeps the endpoint's own ``not_found``.
    ``table`` and ``key`` are fixed literals at the call sites, never request input."""
    if allowed is None or not positive(row_id):
        return
    # Every matching row: a key that groups rows (a round's visits) is in scope only when all of them are.
    rows = db.execute(f"SELECT patient_id FROM {table} WHERE {key}=?", (row_id,)).fetchall()
    if not rows:
        raise ValueError("project_not_allowed")
    for row in rows:
        require_patient_scope(db, row["patient_id"], allowed)


def _lenient_id(value):
    """The id if it parses as a record id, else None; malformed ids are the endpoint's own validation answer."""
    try:
        return record_id(value)
    except (ValueError, TypeError):
        return None


def require_write_scope(db, allowed, body, row_refs=()):
    """The write mirror of the reads' central guard (#1206): refuse with ``project_not_allowed`` a write
    whose target patient is outside the launch scope, however the rest of the request is shaped.

    Direct keys (``patient``/``patient_id`` and a ``patient_ids`` list, in the body or its ``values``)
    are checked in one scan; ``row_refs`` are the op's record-id references ``(key, table, column,
    nested)`` — ``nested`` reads the key from ``values`` — resolved through ``require_row_patient_scope``.
    Ids that are absent or malformed are skipped; the endpoint's own validation answers those. Call it
    inside the write's own transaction so an unlink cannot slip between the check and the write. The
    whole office (``allowed`` None) is never refused."""
    if allowed is None or not isinstance(body, dict):
        return
    values = body.get("values")
    for mapping in (body, values):
        if not isinstance(mapping, dict):
            continue
        require_params_in_scope(db, allowed, mapping)
        ids = mapping.get("patient_ids")
        if isinstance(ids, list):
            for value in ids:
                require_patient_scope(db, _lenient_id(value), allowed)
    require_references_in_scope(db, allowed, body, row_refs)


def require_references_in_scope(db, allowed, body, row_refs):
    """Resolve declared indirect references with the same missing-row policy on GET and POST."""
    if allowed is None or not row_refs or not isinstance(body, dict):
        return
    values = body.get("values")
    for key, table, column, nested in row_refs:
        source = values if nested else body
        if isinstance(source, dict):
            require_row_patient_scope(db, table, column, _lenient_id(source.get(key)), allowed)
