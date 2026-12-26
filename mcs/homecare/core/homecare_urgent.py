"""緊急の訪問の人員の提案（#665）。空きと今日の負担から候補を並べる読取り。判断は人が行う。"""
import datetime

import homecare_schedule as schedule
from homecare_store import in_values
import homecare_visits as visits


def staffing(db, registry, day, minutes=None, *, not_before=None, kind=None):
    """Active staff who can take an urgent visit on ``day``, earliest free window first.

    The proposal is a read only — it does not order anyone and records nothing. Load is the count
    of that member's visits on the day, going along included; the pharmacy module's weekly tally stays the check of #646."""
    minutes, source = schedule.requested_minutes(db, minutes)
    windows = schedule.free_slots(db, registry, day, minutes, not_before=not_before, kind=kind)["staff"]
    free = [staff_id for staff_id, days in windows.items() if days]
    counts, names = {}, {}
    if free:
        # One read each for the day's load and the names of every free member.
        marks, args = in_values(free)
        counts = {row["staff_id"]: row["c"] for row in db.execute(
            f"SELECT staff_id,COUNT(*) AS c FROM {visits.STAFF_VISITS} WHERE visit_date=? AND status!='cancelled' "
            f"AND staff_id IN ({marks}) GROUP BY staff_id", (day, *args))}
        names = {row["staff_id"]: row["name"] for row in db.execute(
            f"SELECT staff_id,name FROM staff WHERE staff_id IN ({marks})", args)}
    proposals = []
    for staff_id in free:
        first_window = windows[staff_id][0]
        count = counts.get(staff_id, 0)
        proposals.append({
            "staff_id": staff_id,
            "name": names.get(staff_id, ""),
            "free_from": first_window["start"],
            "free_until": first_window["end"],
            "date": first_window.get("date", day),
            "visits_that_day": count,
        })
    proposals.sort(key=lambda p: (p["date"], p["free_from"] or "99:99", p["visits_that_day"]))
    return {"day": day, "minutes": minutes, "minutes_source": source, "proposals": proposals,
            "generated_at": datetime.datetime.now(visits.SITE_TIME).isoformat(timespec="seconds")}
