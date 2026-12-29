"""Read-only lists of home-care patients whose MCS participation is missing or narrow."""
from __future__ import annotations

import homecare_links as links
import homecare_visits as visits


def _project_ids(rows):
    return sorted({row["project_id"] for row in rows
                   if row["kind"] == "patient_room" and type(row["project_id"]) is int})


def measured_project_ids(db):
    """Own-room MCS projects whose metadata the participation read needs."""
    return _project_ids(links.current_rows(db))


def read(db, mcs_activity, *, allowed):
    """Share reservations only within the caller's read transaction. MCS rechecks its own snapshot."""
    reserved = links.reserved_rows(db)
    held, unavailable = links.ledger_holds(db)
    projects = _project_ids(links.usable_rows(reserved, unavailable))
    activity = mcs_activity(project_ids=projects) if projects else []
    today = visits.site_today()
    return _participation(db, list(activity), reserved, held, today=today, allowed=allowed)


def participation(db, mcs_rows, *, today, allowed=None):
    """Patients without an MCS link and linked patients whose recent posts have one recorded profession.

    Only metadata is read. A shared facility group room cannot attribute posts to one resident,
    so it is counted as unmeasurable rather than treated as that resident's participation."""
    mcs_rows = list(mcs_rows)
    held = set(links.holds(db))
    return _participation(db, mcs_rows, links.reserved_rows(db), held, today=today, allowed=allowed)


def _participation(db, mcs_rows, reserved, held, *, today, allowed):
    activities = {row["project_id"]: row for row in mcs_rows if type(row.get("project_id")) is int}
    patients = [dict(row) for row in db.execute(
        "SELECT patient_id,name,kana FROM patients WHERE status='active' ORDER BY kana,name,patient_id")]
    current = {}
    held.update(pid for pid, row in activities.items() if row.get("on_hold"))
    for row in reserved:
        current.setdefault(row["patient_id"], []).append(row)

    # Unlinked patients are outside any restricted launch. Never read or sort by their visits there.
    unlinked = [patient for patient in patients if patient["patient_id"] not in current]
    upcoming = visits.next_planned(db, today) if unlinked and allowed is None else {}
    for patient in unlinked:
        patient["next_visit"] = upcoming.get(patient["patient_id"])
    unlinked.sort(key=lambda row: (
        row["next_visit"] is None,
        (row["next_visit"] or {}).get("visit_date") or "9999-12-31",
        (row["next_visit"] or {}).get("start_time") or "99:99",
        row["kana"], row["name"], row["patient_id"]))

    narrow = []
    measured = set()
    unmeasured = {"out_of_scope": 0, "incomplete": 0, "no_posts": 0,
                  "profession_unknown": 0, "shared_room": 0}
    for patient in patients:
        channel = current.get(patient["patient_id"])
        if not channel:
            continue
        if channel[0]["kind"] != "patient_room":
            unmeasured["shared_room"] += 1
            continue
        visible = [activities[row["project_id"]] for row in channel
                   if row["project_id"] in activities and row["project_id"] not in held
                   and (allowed is None or row["project_id"] in allowed)]
        measured.update(item["project_id"] for item in visible)
        if any(row["project_id"] in held and (allowed is None or row["project_id"] in allowed) for row in channel):
            unmeasured["incomplete"] += 1
            continue
        if len(visible) != len(channel):
            unmeasured["out_of_scope"] += 1
            continue
        if any(item.get("fetch_state") != "complete" or item.get("history_floor") != -1 for item in visible):
            unmeasured["incomplete"] += 1
            continue
        posts = sum(item["posts"] for item in visible if type(item.get("posts")) is int)
        professions = sorted({profession for item in visible for profession in item.get("professions") or []
                              if isinstance(profession, str) and profession})
        if posts == 0:
            unmeasured["no_posts"] += 1
        elif len(professions) > 1:
            continue
        elif not professions or any(item.get("profession_unknown_posts") for item in visible):
            # A single known profession beside posts of unknown profession is not one-sided.
            unmeasured["profession_unknown"] += 1
        else:
            narrow.append({**patient, "project_id": visible[0]["project_id"], "profession": professions[0],
                           "posts": posts, "window_days": visible[0].get("window_days")})
    return {"unlinked": unlinked, "narrow": narrow, "unmeasured": unmeasured,
            "projects": sorted(measured),
            "window_days": next((row.get("window_days") for row in mcs_rows
                                 if type(row.get("window_days")) is int), 30)}
