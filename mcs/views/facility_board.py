"""Facility board: the ledger's residents of one facility, unit by unit, with each one's patient-board row.

The ledger and the MCS snapshot are separate databases. Residents come from the ledger in round order,
their individual MCS rooms from the staff link decisions, and the open items, seven-day changes and
fetch state from ``patient_board.board_and_visits`` over the same rooms. Shared facility rooms are never joined to
a resident, so one group room's items are not multiplied over everyone living there.

A resident whose MCS room lies outside the session's rooms is only counted (``outside``); one with rooms both inside
and outside is shown from the inside ones, never as complete. A count that
could not be read (no link, room on hold, room not in the snapshot, no item table) is ``None``, never 0.
"""
import re

import homecare_facilities
import homecare_links
import patient_board

_SPACE = re.compile(r"[\s\u3000]+")


def _surname(name):
    parts = _SPACE.split((name or "").strip(), maxsplit=1)
    return parts[0] if len(parts) == 2 and parts[1] else None


def _merge_days(boards):
    days = []
    for cells in zip(*(row["days"] for row in boards)):
        states = {cell["state"] for cell in cells}
        state = next((name for name in ("incomplete", "unverified") if name in states), cells[0]["state"])
        marks, visits = [], set()
        for board, cell in zip(boards, cells):
            for mark in cell["marks"]:
                if mark["kind"] == "visit":
                    # The same ledger visit can occur in every personal room.
                    for ref in mark["refs"]:
                        visit = ref.get("visit_id") if isinstance(ref, dict) else None
                        if type(visit) is int and visit > 0 and visit not in visits:
                            visits.add(visit)
                            patient_board.add_mark(marks, "visit", 1, [ref])
                    continue
                refs = mark["refs"]
                if "project_ids" not in board:
                    refs = [{**ref, "project_id": board["project_id"]} if isinstance(ref, dict) else ref for ref in refs]
                patient_board.add_mark(marks, mark["kind"], mark["count"], refs, ref_count=mark["ref_count"])
        days.append({"date": cells[0]["date"], "state": state, "marks": marks})
    return days


def _resident_rows(view, hc_db, allowed, *, now, patient_ids, launch_patients, facility_id=None, include_details=True):
    """Residents on the board's day with their MCS state, plus the per-facility outside and unselected counts."""
    found, upcoming, current = patient_board.board_and_visits(
        view, allowed, homecare_db=hc_db, now=now, patient_ids=None if patient_ids is None else set(patient_ids),
        include_details=include_details)
    today = found["days"][-1]
    residents = homecare_facilities.resident_rows(hc_db, today=today, facility_id=facility_id)
    hidden, outside = {}, {}
    if launch_patients is not None or patient_ids is not None:
        selected = []
        for row in residents:
            facility = row["facility_id"]
            if launch_patients is not None and row["patient_id"] not in launch_patients:
                outside[facility] = outside.get(facility, 0) + 1
            elif patient_ids is not None and row["patient_id"] not in patient_ids:
                hidden[facility] = hidden.get(facility, 0) + 1
            else:
                selected.append(row)
        residents = selected
    ids = sorted({row["patient_id"] for row in residents})
    absences, personal = {}, {}
    if ids:
        marks = ",".join("?" for _ in ids)
        for row in hc_db.execute(
                f"SELECT patient_id,kind FROM patient_absences WHERE patient_id IN ({marks}) AND started_on<=? "
                "AND (ended_on IS NULL OR ended_on>=?) ORDER BY started_on", [*ids, today, today]):
            absences[row["patient_id"]] = row["kind"]
        wanted = set(ids)
        for row in homecare_links.reserved_rows(hc_db):
            if row["patient_id"] in wanted and row["kind"] == "patient_room":
                personal.setdefault(row["patient_id"], []).append(row["project_id"])
    # The same rooms the patient directory pauses: staff holds, chart discrepancies and inactive rooms.
    active = homecare_links.personal_channels(current, allowed=allowed)
    by_room = {}
    for item in found["items"]:
        for project_id in item.get("project_ids", [item["project_id"]]):
            by_room[project_id] = item
    rows = []
    for resident in residents:
        rooms = personal.get(resident["patient_id"], [])
        visible = [room for room in rooms if allowed is None or room in allowed]
        if rooms and not visible:
            outside[resident["facility_id"]] = outside.get(resident["facility_id"], 0) + 1
            continue
        usable = active.get(resident["patient_id"], [])
        boards = list({id(by_room[room]): by_room[room] for room in usable if room in by_room}.values())
        state = ("unlinked" if not rooms else "on_hold" if not usable else "missing" if not boards else "ok")
        next_visit = upcoming.get(resident["patient_id"])
        row = {"patient_id": resident["patient_id"], "name": resident["name"], "kana": resident["kana"],
               "facility_id": resident["facility_id"], "unit_id": resident["unit_id"],
               "room_label": resident["room_label"], "round_order": resident["round_order"],
               "patient_status": resident["patient_status"], "absence_kind": absences.get(resident["patient_id"]),
               "state": state, "project_id": None, "waiting": None, "open": None, "complete": False,
               "status": patient_board.status_text({}, next_visit), "next_visit": next_visit, "days": []}
        if boards:
            sources = [pid for item in boards for pid in item.get("project_ids", [item["project_id"]])]
            opened = None
            if found["open_computed"]:
                opened = {}
                for item in boards:
                    for kind, count in (item["open"] or {}).items():
                        opened[kind] = opened.get(kind, 0) + count
            row.update(project_id=boards[0]["project_id"], open=opened,
                       waiting=None if opened is None else sum(opened.values()),
                       # A held or missing room stays out of the count, but it was not read: no known zero. A room
                       # outside the session is not read either (nor named), so it also leaves the count incomplete.
                       complete=(len(visible) == len(rooms) and len(usable) == len(visible)
                                 and all(room in by_room for room in usable)
                                 and all(item["fetch_state"] == "complete" for item in boards)),
                       status=patient_board.status_text(opened or {}, next_visit))
            if include_details:
                row["days"] = boards[0]["days"] if len(boards) == 1 else _merge_days(boards)
            if len(boards) > 1:
                row["multiple_channels"] = True
            if len(sources) > 1:
                row["project_ids"] = sources
        rows.append(row)
    return found, rows, outside, hidden


def _known(row):
    """A positive count is a lower bound even on an incomplete fetch. Only a complete fetch can establish zero."""
    return row["waiting"] is not None and (row["complete"] or row["waiting"] > 0)


def _tally(rows):
    return {"residents": len(rows),
            "waiting": sum(row["waiting"] or 0 for row in rows),
            "waiting_people": sum(1 for row in rows if row["waiting"]),
            "uncounted": sum(1 for row in rows if not _known(row)),
            # Counts from an incomplete fetch are only a lower bound.
            "incomplete": sum(1 for row in rows if row["waiting"] and not row["complete"]),
            "absent": sum(1 for row in rows if row["absence_kind"])}


def facility_board(view, hc_db, facility_id, allowed, *, now=None, patient_ids=None, launch_patients=None):
    """One facility's residents grouped by unit (unit order, then round order, room and name)."""
    facility = hc_db.execute("SELECT facility_id,name,active FROM facilities WHERE facility_id=?",
                             (facility_id,)).fetchone()
    if facility is None:
        raise ValueError("bad_request")
    found, rows, outside, hidden = _resident_rows(view, hc_db, allowed, now=now, patient_ids=patient_ids,
                                                  launch_patients=launch_patients, facility_id=facility_id)
    surnames = {}
    for row in rows:
        key = _surname(row["name"]) or row["name"]
        surnames[key] = surnames.get(key, 0) + 1
    for row in rows:
        # Residents who share a family name always carry their room beside the name.
        same = surnames[_surname(row["name"]) or row["name"]] > 1
        row["display_name"] = f"{row['name']}（{row['room_label'] or '居室未登録'}）" if same else row["name"]
    units = [dict(unit) for unit in hc_db.execute(
        "SELECT unit_id,name,sort_order,active FROM facility_units WHERE facility_id=? "
        "ORDER BY sort_order IS NULL,sort_order,name,unit_id", (facility_id,))]
    known = {unit["unit_id"] for unit in units}
    grouped = []
    for unit in [*units, {"unit_id": None, "name": "ユニット未設定", "sort_order": None, "active": 1}]:
        members = [row for row in rows if row["unit_id"] == unit["unit_id"]
                   or unit["unit_id"] is None and row["unit_id"] not in known]
        if members or unit["unit_id"] is not None and unit["active"]:
            grouped.append({"unit_id": unit["unit_id"], "name": unit["name"], **_tally(members),
                            "patient_ids": [row["patient_id"] for row in members]})
    order = {unit["unit_id"]: index for index, unit in enumerate(grouped)}
    rows.sort(key=lambda row: order.get(row["unit_id"] if row["unit_id"] in known else None, len(order)))
    return {"snapshot": found["snapshot"], "days": found["days"], "today": found["days"][-1],
            "facility": {"facility_id": facility["facility_id"], "name": facility["name"]},
            "units": grouped, "items": rows, "totals": _tally(rows),
            "outside": outside.get(facility_id, 0), "not_selected": hidden.get(facility_id, 0),
            "computed": found["computed"], "open_computed": found["open_computed"]}


def facility_summaries(view, hc_db, allowed, *, now=None, patient_ids=None, launch_patients=None):
    """Per-facility waiting counts for the facility directory, from the same rows as the board."""
    found, rows, outside, hidden = _resident_rows(view, hc_db, allowed, now=now, patient_ids=patient_ids,
                                                  launch_patients=launch_patients, include_details=False)
    by_facility = {}
    for row in rows:
        by_facility.setdefault(row["facility_id"], []).append(row)
    items = []
    for facility_id in sorted(set(by_facility) | set(outside) | set(hidden)):
        members = by_facility.get(facility_id, [])
        sources = [pid for row in members for pid in row.get("project_ids", [row["project_id"]]) if pid is not None]
        items.append({"facility_id": facility_id, **_tally(members), "outside": outside.get(facility_id, 0),
                      "not_selected": hidden.get(facility_id, 0), "project_id": None, "project_ids": sources})
    return {"snapshot": found["snapshot"], "today": found["days"][-1], "items": items,
            "open_computed": found["open_computed"]}
