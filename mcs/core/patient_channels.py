"""Group the two MCS rooms of a chart without changing the source of any message."""

from collections import defaultdict

from mcs_contract import valid_id
from patient_name_search import patient_name_key

ROOM_TYPES = ("medical", "patient")


def rooms(db, allowed):
    """Only in-scope records. Older snapshots without chart IDs still show individual rooms."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(patients)")}
    fields = ",".join(name if name in columns else f"NULL AS {name}" for name in (
        "project_type", "karte_id", "is_archived", "fetch_state"))
    rows = db.execute(f"SELECT project_id,patient_name,{fields} FROM patients ORDER BY project_id")
    return [dict(row) for row in rows if allowed is None or row["project_id"] in allowed]


def charts(rows):
    """Yield unambiguous current charts, medical room first. A name is never a join key."""
    candidates = defaultdict(list)
    for row in rows:
        if (row.get("project_type") in ROOM_TYPES and row.get("is_archived") == 0
                and valid_id(row.get("karte_id")) and valid_id(row.get("project_id"))):
            candidates[row["karte_id"]].append(row)
    for karte_id, members in candidates.items():
        kinds = {row["project_type"] for row in members}
        names = {patient_name_key(row["patient_name"]) for row in members
                 if isinstance(row.get("patient_name"), str) and row["patient_name"].strip()}
        if len(kinds) == len(members) and len(names) <= 1:
            yield karte_id, sorted(members, key=lambda row: ROOM_TYPES.index(row["project_type"]))


def pairs(rows):
    """Map either room ID to the ordered pair. Never include IDs from outside the supplied scope."""
    result = {}
    for _, members in charts(rows):
        if len(members) == 2:
            ids = tuple(row["project_id"] for row in members)
            result.update(dict.fromkeys(ids, ids))
    return result


def projects(db, allowed, project):
    """The visible source rooms of this channel, or just the requested room."""
    return pairs(rooms(db, allowed)).get(project, (project,))
