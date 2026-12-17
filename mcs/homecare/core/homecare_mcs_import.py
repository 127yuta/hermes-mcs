"""Import in-scope MCS charts and their source channels into the care-board register."""

from collections import defaultdict
import json
import time

import homecare_links
import homecare_records
import homecare_store
import patient_channels
from patient_name_search import patient_name_key


def _usable_name(members):
    for row in members:
        name = row.get("patient_name")
        if isinstance(name, str) and name.strip():
            name = name.strip()
            if len(name) <= homecare_records.PATIENT_FIELDS["name"] and not any(ord(c) < 32 for c in name):
                return name
    return None


def _review_channels(db, rows, charts, *, registry, generation, allowed):
    """Suspend only observations in this launch's scope, without erasing the original registration."""
    known, by_chart = {}, defaultdict(dict)
    observed = {row["project_id"]: row for row in rows}
    valid = {row["project_id"] for members in charts.values() for row in members}
    ambiguous = defaultdict(set)
    for row in rows:
        if patient_channels.eligible(row) and row["project_id"] not in valid:
            ambiguous[row.get("karte_id")].add(row["project_id"])
    saved_rooms = db.execute(
        "SELECT project_id,karte_id,project_type,hold_reason,review_projects FROM mcs_patient_channels").fetchall()
    for project, chart, kind, before, review in saved_rooms:
        known[project] = (chart, kind)
        by_chart[chart][kind] = project
        row = observed.get(project)
        if allowed is not None and project not in allowed:
            continue
        witnesses = set(json.loads(review)) if review else set()
        if allowed is not None and not witnesses.issubset(allowed):
            # A narrower view cannot clear a dispute by omitting one of its sources.
            reason = "ambiguous"
            witnesses.update(ambiguous[chart])
        elif row is None or not patient_channels.eligible(row):
            reason = "inactive"
        elif (row.get("karte_id"), row.get("project_type")) != (chart, kind):
            reason = "identity_changed"
        elif project not in valid:
            reason = "ambiguous"
            witnesses = ambiguous[chart]
        else:
            reason = None
        pending = json.dumps(sorted(witnesses)) if reason == "ambiguous" else None
        if before == reason and review == pending:
            continue
        db.execute("UPDATE mcs_patient_channels SET hold_reason=?,review_projects=? WHERE project_id=?",
                   (reason, pending, project))
        homecare_store.system_audit(db, registry, "core.import", "import.mcs_channel.review", project,
                                    {"hold": before}, {"hold": reason}, source={"generation": generation})
    return known, by_chart


def sync(db, rows, *, registry, generation, allowed=None):
    """Apply a complete published snapshot within the launch scope, without reassigning a room.

    Existing people can be identified only by a prior link. A matching name on a manually
    entered patient is a reason to wait for staff confirmation, never to merge records.
    """
    rows = list(rows) if allowed is None else [row for row in rows if row["project_id"] in allowed]
    charts, deferred = patient_channels.charts(rows)
    result = {"created": 0, "rooms": 0, "deferred": deferred}
    with homecare_store.transaction(db):
        known, by_chart = _review_channels(db, rows, charts, registry=registry, generation=generation, allowed=allowed)
        if not charts:
            return result
        held = homecare_links.holds(db)
        history = {row[0] for row in db.execute("SELECT DISTINCT project_id FROM patient_mcs_links")}
        active = defaultdict(list)
        for row in homecare_links.reserved_rows(db):
            active[row["project_id"]].append(row)
        manual_names = {patient_name_key(value) for row in db.execute(
            """SELECT p.name,p.kana FROM patients p
               WHERE NOT EXISTS (SELECT 1 FROM mcs_patient_channels c WHERE c.registered_patient_id=p.patient_id)
                 AND NOT EXISTS (SELECT 1 FROM patient_mcs_links l WHERE l.patient_id=p.patient_id AND l.action='link')""")
                        for value in row if value}
        for karte_id, members in charts.items():
            previous = by_chart[karte_id]
            if any((row["project_id"] in known and known[row["project_id"]] != (karte_id, row["project_type"]))
                   or previous.get(row["project_type"], row["project_id"]) != row["project_id"] for row in members):
                result["deferred"] += 1
                continue
            new = [row for row in members if row["project_id"] not in known]
            ids = set(previous.values()) | {row["project_id"] for row in members}
            if (any(row["project_id"] in held for row in members)
                    or new and (not held.keys().isdisjoint(ids) or allowed is not None and not ids.issubset(allowed))):
                # A new sibling cannot be validated against a hidden or disputed room.
                result["deferred"] += 1
                continue
            linked = [row for project in ids for row in active.get(project, ())]
            needs_patient = not linked and ids.isdisjoint(history)
            if not new and not needs_patient:
                continue
            if (len({row["patient_id"] for row in linked}) > 1
                    or linked and any(project in history and not active.get(project) for project in ids)
                    or any(row["kind"] != "patient_room" for row in linked)):
                # Older ledgers may have an independent unlink for the other side.
                result["deferred"] += 1
                continue
            source = {"generation": generation, "karte_id": karte_id, "projects": sorted(ids)}
            patient_id = None
            if needs_patient:
                name = _usable_name(members)
                if not name or patient_name_key(name) in manual_names:
                    # Defer the person, not the chart. A staff decision for either room
                    # must immediately reserve both, including within one bulk request.
                    result["deferred"] += 1
                else:
                    patient_id = homecare_records.register_mcs_patient_tx(db, name, registry=registry, source=source)
                    result["created"] += 1
                    if not new:
                        # A later snapshot disambiguated a previously deferred chart.
                        db.execute("""UPDATE mcs_patient_channels SET registered_patient_id=?,created_at=?
                                      WHERE project_id=? AND registered_patient_id IS NULL""",
                                   (patient_id, time.time(), members[0]["project_id"]))
            for row in new:
                project = row["project_id"]
                db.execute("""INSERT INTO mcs_patient_channels
                    (project_id,karte_id,project_type,registered_patient_id,created_at) VALUES(?,?,?,?,?)""",
                           (project, karte_id, row["project_type"], patient_id, time.time()))
                homecare_store.system_audit(db, registry, "core.import", "import.mcs_channel", project, None,
                                            {"type": row["project_type"], "registered_patient_id": patient_id},
                                            source=source)
                result["rooms"] += 1
                patient_id = None
    return result
