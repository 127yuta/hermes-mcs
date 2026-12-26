"""Import in-scope MCS charts and their source channels into the care-board register."""

from collections import defaultdict
import json
import time
from typing import NamedTuple

import homecare_links
import homecare_records
import homecare_store
import patient_channels
from mcs_contract import valid_id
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
    by_chart = defaultdict(dict)
    saved_rooms = db.execute(
        "SELECT project_id,karte_id,project_type,hold_reason,review_projects FROM mcs_patient_channels").fetchall()
    known = {project: (chart, kind) for project, chart, kind, _, _ in saved_rooms}
    issues = patient_channels.discrepancies(known, rows, identified=charts)
    for project, chart, kind, before, review in saved_rooms:
        by_chart[chart][kind] = project
        if allowed is not None and project not in allowed:
            continue
        reason, witnesses = issues.get(project, (None, ()))
        required = set(json.loads(review)) if review else set()
        if allowed is not None and not required.issubset(allowed):
            # A narrower view cannot clear a dispute by omitting one of its sources.
            reason = "ambiguous"
            witnesses = required.union(witnesses)
        pending = json.dumps(sorted(witnesses)) if reason == "ambiguous" else None
        if before == reason and review == pending:
            continue
        db.execute("UPDATE mcs_patient_channels SET hold_reason=?,review_projects=? WHERE project_id=?",
                   (reason, pending, project))
        homecare_store.system_audit(db, registry, "core.import", "import.mcs_channel.review", project,
                                    {"hold": before}, {"hold": reason}, source={"generation": generation})
    return known, by_chart


def _review_charts(db, rows, charts, allowed):
    """Only a complete scope for the witnesses can replace an earlier observation."""
    saved = defaultdict(set)
    for chart, project in db.execute("SELECT karte_id,project_id FROM mcs_chart_reviews"):
        saved[chart].add(project)
    disputes = defaultdict(set)
    for chart, members in patient_channels.chart_index(rows).items():
        if chart not in charts:
            for row in members:
                if patient_channels.eligible(row) and valid_id(row["project_id"]):
                    disputes[chart].add(row["project_id"])
    for chart, witnesses in saved.items():
        if allowed is not None and not witnesses.issubset(allowed):
            disputes[chart].update(witnesses)
        elif witnesses != disputes.get(chart):
            db.execute("DELETE FROM mcs_chart_reviews WHERE karte_id=?", (chart,))
            witnesses.clear()
    for chart, witnesses in disputes.items():
        db.executemany("INSERT INTO mcs_chart_reviews(karte_id,project_id) VALUES(?,?)",
                       ((chart, project) for project in witnesses - saved[chart]))
    return homecare_links.review_projects(db, rows)


def _registered(db):
    """The saved rooms as ``{project: (chart, kind)}`` and ``{chart: {kind: project}}``."""
    known, by_chart = {}, defaultdict(dict)
    for project, chart, kind in db.execute("SELECT project_id,karte_id,project_type FROM mcs_patient_channels"):
        known[project] = (chart, kind)
        by_chart[chart][kind] = project
    return known, by_chart


class _Ledger:
    """What the ledger already holds about rooms and people, read once before any chart is decided."""

    def __init__(self, db, known, by_chart, pending, allowed):
        self.known, self.by_chart, self.pending, self.allowed = known, by_chart, pending, allowed
        self.held = homecare_links.holds(db)
        self.history = {row[0] for row in db.execute("SELECT DISTINCT project_id FROM patient_mcs_links")}
        self.active = defaultdict(list)
        reserved = set()
        for row in homecare_links.reserved_rows(db):
            self.active[row["project_id"]].append(row)
            reserved.add(row["patient_id"])
        # History protects the disconnected room. The manual patient is again a candidate for other rooms.
        self.manual_names = {patient_name_key(value) for patient_id, name, kana in db.execute(
            """SELECT p.patient_id,p.name,p.kana FROM patients p
               WHERE NOT EXISTS (SELECT 1 FROM mcs_patient_channels c WHERE c.registered_patient_id=p.patient_id)""")
                             if patient_id not in reserved for value in (name, kana) if value}


class _Decision(NamedTuple):
    """One chart: its rooms, those still to register, the person to register, and why a person must look at it."""
    projects: frozenset
    rooms: tuple = ()
    name: str | None = None
    reason: str | None = None


def _decide(karte_id, members, ledger):
    """The single rule for registering or deferring one chart, for the import and the staff's list alike."""
    known, active, allowed = ledger.known, ledger.active, ledger.allowed
    visible = {row["project_id"] for row in members}
    previous = ledger.by_chart.get(karte_id, {})
    if any((row["project_id"] in known and known[row["project_id"]] != (karte_id, row["project_type"]))
           or previous.get(row["project_type"], row["project_id"]) != row["project_id"] for row in members):
        return _Decision(frozenset(visible), reason="room_changed")
    new = tuple(row for row in members if row["project_id"] not in known)
    ids = frozenset(previous.values()) | visible
    linked = [row for project in ids for row in active.get(project, ())]
    needs_patient = not linked and ids.isdisjoint(ledger.history)
    # A new sibling cannot be validated against a hidden or disputed room.
    if (not ledger.pending.isdisjoint(ids) or not ledger.held.keys().isdisjoint(visible)
            or new and not ledger.held.keys().isdisjoint(ids)):
        return _Decision(ids, reason="under_review")
    if new and allowed is not None and not ids.issubset(allowed) or needs_patient and not ids.issubset(visible):
        return _Decision(ids, reason="sibling_unavailable")
    # A standalone staff link confirms a room, not its current chart.
    # Even adopting it alone could silently widen it on a later sync.
    if any(active.get(row["project_id"]) for row in new):
        return _Decision(ids, reason="room_linked")
    if not new and not needs_patient:
        return _Decision(ids)
    # Older ledgers may have an independent unlink for the other side.
    if len({row["patient_id"] for row in linked}) > 1:
        return _Decision(ids, reason="patients_differ")
    if any(row["kind"] != "patient_room" for row in linked):
        return _Decision(ids, reason="shared_room")
    if linked and any(project in ledger.history and not active.get(project) for project in ids):
        return _Decision(ids, reason="room_unlinked")
    if not needs_patient:
        return _Decision(ids, new)
    # Defer the person, not the chart. A staff decision for either room
    # must immediately reserve both, including within one bulk request.
    name = _usable_name(members)
    if not name:
        return _Decision(ids, new, reason="no_name")
    if patient_name_key(name) in ledger.manual_names:
        return _Decision(ids, new, reason="same_name")
    return _Decision(ids, new, name)


def _in_scope(rows, allowed):
    return list(rows) if allowed is None else [row for row in rows if row["project_id"] in allowed]


def deferrals(db, rows, *, allowed=None):
    """``{project_ids, reason}`` of every chart the import leaves to staff, from the ledger as it is now. Reads only."""
    rows = _in_scope(rows, allowed)
    charts, waiting = patient_channels.identify(rows)
    result = [{"project_ids": projects, "reason": reason} for projects, reason in waiting]
    if charts:
        ledger = _Ledger(db, *_registered(db), homecare_links.review_projects(db, rows), allowed)
        for karte_id, members in charts.items():
            decision = _decide(karte_id, members, ledger)
            if decision.reason:
                # Name only the rooms this launch may see. A hidden sibling is a reason, not an ID.
                result.append({"project_ids": [row["project_id"] for row in members], "reason": decision.reason})
    return result


def sync(db, rows, *, registry, generation, allowed=None):
    """Apply a complete published snapshot within the launch scope, without reassigning a room.

    Existing people can be identified only by a prior link. A matching name on a manually
    entered patient is a reason to wait for staff confirmation, never to merge records.
    """
    rows = _in_scope(rows, allowed)
    charts, deferred = patient_channels.charts(rows)
    result = {"created": 0, "rooms": 0, "deferred": deferred}
    with homecare_store.transaction(db):
        known, by_chart = _review_channels(db, rows, charts, registry=registry, generation=generation, allowed=allowed)
        pending = _review_charts(db, rows, charts, allowed)
        if not charts:
            return result
        ledger = _Ledger(db, known, by_chart, pending, allowed)
        for karte_id, members in charts.items():
            decision = _decide(karte_id, members, ledger)
            result["deferred"] += decision.reason is not None
            source = {"generation": generation, "karte_id": karte_id, "projects": sorted(decision.projects)}
            patient_id = None
            if decision.name:
                patient_id = homecare_records.register_mcs_patient_tx(db, decision.name, registry=registry, source=source)
                result["created"] += 1
                if not decision.rooms:
                    # A later snapshot disambiguated a previously deferred chart.
                    db.execute("""UPDATE mcs_patient_channels SET registered_patient_id=?,created_at=?
                                  WHERE project_id=? AND registered_patient_id IS NULL""",
                               (patient_id, time.time(), members[0]["project_id"]))
            for row in decision.rooms:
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
