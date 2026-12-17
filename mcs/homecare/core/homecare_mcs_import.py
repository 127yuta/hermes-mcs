"""Import in-scope MCS charts and their source channels into the care-board register."""

from collections import defaultdict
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


def sync(db, rows, *, registry, generation):
    """Persist one source mapping per room, never reassign a room or restore a dismissed link.

    Existing people can be identified only by a prior link. A matching name on a manually
    entered patient is a reason to wait for staff confirmation, never to merge records.
    """
    charts, deferred = patient_channels.charts(rows)
    result = {"created": 0, "rooms": 0, "deferred": deferred}
    if not charts:
        return result
    with homecare_store.transaction(db):
        known = {}
        by_chart = defaultdict(dict)
        for row in db.execute("SELECT project_id,karte_id,project_type FROM mcs_patient_channels"):
            known[row["project_id"]] = (row["karte_id"], row["project_type"])
            by_chart[row["karte_id"]][row["project_type"]] = row["project_id"]
        history = {row[0] for row in db.execute("SELECT DISTINCT project_id FROM patient_mcs_links")}
        active = defaultdict(list)
        for row in homecare_links.current_rows(db):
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
            linked = [row for project in ids for row in active.get(project, ())]
            needs_patient = not linked and ids.isdisjoint(history)
            if not new and not needs_patient:
                continue
            if (len({row["patient_id"] for row in linked}) > 1
                    or any(row["kind"] != "patient_room" for row in linked)):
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
