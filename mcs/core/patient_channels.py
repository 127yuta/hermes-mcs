"""Group the two MCS rooms of a chart without changing the source of any message."""

from collections import defaultdict

from mcs_contract import valid_id
from patient_name_search import patient_name_key

ROOM_TYPES = ("medical", "patient")


def patient_fields(db, names):
    """Select list for ``patients`` that reads a column an older readable snapshot lacks as NULL."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(patients)")}
    return columns, ",".join(name if name in columns else f"NULL AS {name}" for name in names)


def rooms(db, allowed, *, project=None):
    """Only in-scope records. Older snapshots without chart IDs still show individual rooms."""
    columns, fields = patient_fields(db, (
        "project_type", "karte_id", "is_archived", "fetch_state", "fetch_reason"))
    sql = f"SELECT project_id,patient_name,{fields} FROM patients"
    if project is not None:
        if allowed is not None and project not in allowed:
            return []
        sql += " WHERE project_id=:project"
        if "karte_id" in columns:
            sql += " OR karte_id=(SELECT karte_id FROM patients WHERE project_id=:project)"
        rows = db.execute(sql + " ORDER BY project_id", {"project": project})
    elif allowed is not None and len(allowed) <= 2:
        return [dict(row) for row in db.execute(
            sql + " WHERE project_id IN (" + ",".join("?" for _ in allowed) + ") ORDER BY project_id",
            tuple(allowed))]
    else:
        rows = db.execute(sql + " ORDER BY project_id")
    return [dict(row) for row in rows if allowed is None or row["project_id"] in allowed]


def chart_index(rows):
    """Index all candidate siblings, including duplicates that prevent a merge."""
    result = defaultdict(list)
    for row in rows:
        if valid_id(row.get("karte_id")):
            result[row["karte_id"]].append(row)
    return result


def related(scope, projects, *, index=None):
    """Restrict a check to the selected IDs and their full in-scope charts, just like rooms(project=...)."""
    selected = {pid: scope[pid] for pid in projects if pid in scope}
    charts = {row["karte_id"] for row in selected.values() if valid_id(row.get("karte_id"))}
    if charts:
        peers = (row for key in charts for row in index.get(key, ())) if index is not None else (
            row for row in scope.values() if row.get("karte_id") in charts)
        selected.update((row["project_id"], row) for row in peers)
    return selected.values()


def inactive(row):
    """Explicitly archived or inaccessible rooms cannot be offered for a new staff decision."""
    return (bool(row.get("is_archived")) or row.get("fetch_state") == "forbidden"
            or row.get("fetch_reason") in ("forbidden", "permission_denied", "access_revoked"))


def eligible(row):
    """Rooms eligible for automatic registration and shared clinical context."""
    return row.get("project_type") in ROOM_TYPES and row.get("is_archived") == 0 and not inactive(row)


def charts(rows):
    """Return unambiguous current charts (medical first) and the number awaiting identification."""
    identified, waiting = identify(rows)
    return identified, len(waiting)


def identify(rows):
    """The unambiguous current charts, and ``(project_ids, reason)`` for each group awaiting identification."""
    candidates = defaultdict(list)
    waiting = []
    for row in rows:
        if not eligible(row):
            continue
        if not valid_id(row.get("karte_id")) or not valid_id(row.get("project_id")):
            waiting.append(([row["project_id"]] if valid_id(row.get("project_id")) else [], "no_chart"))
            continue
        candidates[row["karte_id"]].append(row)
    identified = {}
    for karte_id, members in candidates.items():
        kinds = {row["project_type"] for row in members}
        names = {patient_name_key(row["patient_name"]) for row in members
                 if isinstance(row.get("patient_name"), str) and row["patient_name"].strip()}
        if len(kinds) != len(members) or len(names) > 1:
            waiting.append(([row["project_id"] for row in members],
                            "duplicate_rooms" if len(kinds) != len(members) else "names_differ"))
            continue
        identified[karte_id] = sorted(members, key=lambda row: ROOM_TYPES.index(row["project_type"]))
    return identified, waiting


def discrepancies(known, rows, *, identified=None):
    """Compare saved (chart, room type) keys with one publication or collection pass."""
    if identified is None:
        identified, _ = charts(rows)
    observed = {row["project_id"]: row for row in rows}
    conflicts = defaultdict(set)
    for row in rows:
        if eligible(row) and row.get("karte_id") not in identified:
            conflicts[row.get("karte_id")].add(row["project_id"])
    issues = {}
    for project, (chart, kind) in known.items():
        row = observed.get(project)
        if row is None or not eligible(row):
            issues[project] = ("inactive", ())
        elif (row.get("karte_id"), row.get("project_type")) != (chart, kind):
            issues[project] = ("identity_changed", ())
        elif chart in conflicts:
            issues[project] = ("ambiguous", conflicts[chart])
    return issues


def pairs(rows, *, separate=()):
    """Map either room ID to the ordered pair. Never include IDs from outside the supplied scope."""
    identified, _ = charts(rows)
    return pairs_from_charts(identified, separate=separate)


def pairs_from_charts(identified, *, separate):
    """Reuse the scoped identification used to check for conflicts in this read."""
    result = {}
    for members in identified.values():
        if len(members) == 2:
            ids = tuple(row["project_id"] for row in members)
            if all(pid not in separate for pid in ids):
                result.update(dict.fromkeys(ids, ids))
    return result


def projects(db, allowed, project, *, separate=()):
    """The visible source rooms of this channel, or just the requested room."""
    return pairs(rooms(db, allowed, project=project), separate=separate).get(project, (project,))


def view_projects(view, allowed, project):
    """Respect care-board holds when opening any part of a patient channel."""
    return projects(view.db, allowed, project, separate=getattr(view, "separate_projects", ()))


def valid_pair(db, project, ids):
    """Only an ordered medical/patient pair of the requested chart can widen a room query."""
    return (isinstance(ids, tuple) and len(ids) == 2 and all(valid_id(pid) for pid in ids)
            and project in ids and ids == projects(db, ids, project))


def message_project(db, projects, project, message_id):
    """Resolve a jump only inside the already authorized channel. The reader still checks the message."""
    if len(projects) > 1 and valid_id(message_id):
        row = db.execute("SELECT project_id FROM messages WHERE message_id=? AND project_id IN (?,?)",
                         (message_id, *projects)).fetchone()
        if row is not None:
            return row[0]
    return project
