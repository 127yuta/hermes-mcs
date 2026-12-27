"""MCSの部屋と在宅台帳の患者を、人ごとに1行へ射影する。"""
import homecare_links
import homecare_outlook
import homecare_tags
import homecare_visits
import local_chat_view
from patient_name_search import matches_patient, patient_name_key
import patient_channels

# Orders of the ledger's own dates. A room has none of them, so the MCS list does not take these.
DATE_SORTS = ("outlook", "next_visit", "no_visit")


def _sort_by_date(rows, sort, visible):
    """Order by one of the ledger's dates; everyone without it stays, in name order, at the end."""
    if sort == "no_visit":
        # A visit is only missing where it was looked for: not in a room alone, nor outside the launch scope.
        rows.sort(key=lambda row: not (row["patient_id"] in visible and row["status"] == "active"
                                       and "next_visit" not in row))
        return
    def day(row):
        return (homecare_outlook.nearest(row.get("outlook")) if sort == "outlook"
                else row.get("next_visit", {}).get("visit_date"))
    rows.sort(key=lambda row: day(row) or "9999-99-99")


def people(view, allowed, hc, *, query="", patient_ids=None, schedule_patients=None, partial_id=False,
           sort="name", filters=(), station="", registry=None, chat_links=False):
    """Unified patient rows without joining the two databases.

    ``hc`` is a read-only home-care ledger connection. Rows carry no contact or clinical details;
    a linked MCS room outside the launch scope keeps the person visible but is not exposed as a room.
    The dates of ``registry``'s modules join the next visit (homecare_outlook), for ``schedule_patients`` only.
    """
    if not isinstance(query, str) or len(query) > 200:
        raise ValueError("bad_query")
    filters = set(filters)
    date_sort = sort if sort in DATE_SORTS else None
    if date_sort:
        sort = "name"  # the rooms' own order has no part in it; the dates are applied last
    local_chat_view.validate_patient_filters(sort, filters, station)
    if "mine" in filters and patient_ids is None:
        raise ValueError("bad_scope")
    rooms = patient_channels.rooms(view.db, allowed)
    rooms_by_id = {row["project_id"]: row for row in rooms}
    links, paused, pairs = homecare_links.snapshot_pairs(hc, rooms, allowed=allowed)
    by_patient = {}
    for link in links:
        pid = link["patient_id"]
        if pid not in by_patient or by_patient[pid]["project_id"] not in rooms_by_id:
            by_patient[pid] = link

    def channel(sources):
        if not sources:
            return {"project_id": None, "fetch_state": None}
        states = [rooms_by_id[pid].get("fetch_state") for pid in sources]
        return {"project_id": sources[0], "fetch_state": next((s for s in states if s != "complete"), "complete"),
                **({"project_ids": list(sources)} if len(sources) > 1 else {})}
    # Chat needs the same decisions over all visible rooms, but no names, ranking or visit dates.
    patients = hc.execute("SELECT patient_id FROM patients" if chat_links else
                          "SELECT patient_id,name,kana,status FROM patients ORDER BY name,patient_id")
    rows = []
    used_projects = set()
    for patient in patients:
        if patient_ids is not None and patient["patient_id"] not in patient_ids:
            continue
        link = by_patient.get(patient["patient_id"])
        project_id = link["project_id"] if link is not None else None
        room = rooms_by_id.get(project_id) if project_id is not None else None
        # A link outside the scope says only that one exists, never which room or how.
        sources = pairs.get(project_id, (project_id,)) if room is not None else ()
        kind = link["kind"] if room is not None else None
        state = ("in_scope" if room is not None else "on_hold" if patient["patient_id"] in paused
                 else "out_of_scope" if project_id is not None else "missing")
        if chat_links:
            rows.append({"patient_id": patient["patient_id"], "project_id": sources[0] if sources else None,
                         "link_kind": kind, "mcs_state": state})
            continue
        used_projects.update(sources)
        rows.append({"key": f"hc:{patient['patient_id']}", "patient_id": patient["patient_id"],
                     "linked_project_id": project_id if room is not None else None, "link_kind": kind,
                     "name": patient["name"], "kana": patient["kana"], "status": patient["status"],
                     "ledger": True, "mcs": room is not None, "mcs_state": state,
                     **channel(sources)})
    if chat_links:
        return {"snapshot": view.meta, "items": rows}
    for room in rooms:
        # Only the all-patients view can include rooms without a ledger patient.
        project_id = room["project_id"]
        if (patient_ids is not None or project_id in used_projects
                or project_id in pairs and project_id != pairs[project_id][0]):
            continue
        sources = pairs.get(project_id, (project_id,))
        name = homecare_links.channel_name(rooms_by_id, sources)
        rows.append({"key": f"mcs:{room['project_id']}", "patient_id": None,
                     "linked_project_id": None, "link_kind": None,
                     "name": name, "kana": "", "status": None,
                     "ledger": False, "mcs": True, "mcs_state": "in_scope",
                     **channel(sources)})
    if "unlinked" in filters:
        rows = [row for row in rows if not row["ledger"]]
    # A linked person can have a different name in either room. Never index a link
    # whose name or ID is outside this request's authorized rooms.
    for row in rows:
        if row["mcs"]:
            names = (rooms_by_id[pid]["patient_name"] for pid in row.get("project_ids", [row["project_id"]]))
            aliases = list(dict.fromkeys(name for name in names if name and name != row["name"]))
            if aliases:
                row["mcs_names"] = aliases
    terms = [patient_name_key(term) for term in query.split()]
    if terms:
        rows = [row for row in rows if matches_patient(
            row, terms, project_id=row["project_id"], project_ids=row.get("project_ids", ()),
            aliases=row.get("mcs_names", ()), partial_id=partial_id)]
    # The display label must not make an ID searchable as part of a name, here or in the browser.
    for row in rows:
        if not row["ledger"] and not row["name"]:
            row["name"] = f"MCS ID {row['project_id']}"
            row["name_is_id"] = True
    rows.sort(key=lambda row: (row["name"], row["patient_id"] or 0, row["project_id"] or 0))
    needs_room = bool(station or filters - {"unlinked", "mine"})
    if rows and (sort != "name" or needs_room):
        matched = None
        if terms or patient_ids is not None or "unlinked" in filters:
            # Rank both sources even when only the ledger name or the secondary room matched.
            matched = sorted({pid for row in rows if row["mcs"]
                              for pid in row.get("project_ids", (row["project_id"],))})
            pairs = {pid: pairs[pid] for pid in matched if pid in pairs}
        activity = local_chat_view.directory_activity(
            view, allowed, rooms, pairs, sort=sort, filters=filters, station=station,
            matched=matched) if matched != [] else ()
        ranks = {}
        for info in activity:
            ranks[info["project_id"]] = (len(ranks), info)
        if needs_room:
            rows = [row for row in rows if row["project_id"] in ranks]
        if sort != "name":
            # People without an MCS room stay reachable after the ordered channels.
            rows.sort(key=lambda row: ranks[row["project_id"]][0] if row["project_id"] in ranks else len(ranks))
        for row in rows:
            if row["project_id"] in ranks:
                info = ranks[row["project_id"]][1]
                row["activity"] = {"latest_at": info["latest_at"], "message_count": info["message_count"]}
                if sort == "waiting" or "waiting" in filters:
                    row["activity"]["waiting"] = info["_waiting"] if info["_waiting_known"] else None
    # The schedule belongs to the care-board record, never to a room. Several
    # residents can share one room and a held link can be reassigned later.
    visible = [row["patient_id"] for row in rows if row["ledger"]
               and (schedule_patients is None or row["patient_id"] in schedule_patients)]
    unavailable = []
    if visible:
        dates, unavailable = homecare_outlook.for_patients(hc, registry, visible, homecare_visits.site_today())
        tags = homecare_tags.for_patients(hc, visible, "list")
        for row in rows:
            row.update(dates.get(row["patient_id"], {}))
            if row["patient_id"] in tags:
                row["tags"] = tags[row["patient_id"]]
    if date_sort:
        _sort_by_date(rows, date_sort, set(visible))
    return {"snapshot": view.meta, "items": rows, **({"outlook_unavailable": unavailable} if unavailable else {}),
            "counts": {"total": len(rows), "both": sum(row["ledger"] and row["mcs"] for row in rows),
                       "ledger_only": sum(row["ledger"] and not row["mcs"] for row in rows),
                       "mcs_only": sum(not row["ledger"] and row["mcs"] for row in rows)}}
