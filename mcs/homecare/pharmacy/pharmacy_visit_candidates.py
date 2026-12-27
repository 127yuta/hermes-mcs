"""届いた処方から、次の訪問・配達の予定の候補を規則で出す（#690）。

決まった規則だけ: 服用が始まる日までに、担当の薬剤師の空き（#694 の読取り）がある最初の日。
記録された入院・外泊などの不在日は外す。推論は使わない。採用は人が確かめてから行う。"""
import datetime

from homecare_records import require_same_version
import homecare_schedule as schedule
import homecare_visits as visits
import pharmacy_expected

_UNREVIEWED = object()


def _need(width, readings):
    """The first possible gap of one patient, over every source whose supply still counts.

    A live pharmacist's correction answers for its own source; lines left uncounted elsewhere are still disclosed.
    Without a basis of its own the newest prescription was not counted, so the need is never complete."""
    dates = pharmacy_expected.standing_dates(readings, "runout")
    if not dates:
        return None
    lead = min(dates, key=lambda item: (item["date"], not item["corrected"]))
    first = lead["reading"]["first_runout"]
    bases = [item["reading"]["basis"] for item in dates if not item["corrected"]]
    newest = width and width["basis"]
    if newest and not width["first_runout"].get("human_adjustment"):
        bases.append(newest)  # it also counts the lines of a source that has no date of its own
    return {"runout": first["date"], "source": "adjusted" if lead["corrected"] else first["derivation"],
            "basis": first["human_adjustment"]["adjustment_id"] if lead["corrected"] else first["prescription_id"],
            "partial": not newest or any(basis.get("interval_without_end") or basis["counted_without_days"]
                                        for basis in bases)}


def route_needs(db, patients):
    """Project only the first possible gap and its origin. No drug, dose or adjustment note leaves the module."""
    needs = {}
    ids = sorted(patients)
    for offset in range(0, len(ids), 500):
        for pid, (width, readings) in pharmacy_expected.reception_many(db, ids[offset:offset + 500]).items():
            if need := _need(width, readings):
                needs[pid] = need
    return needs


def candidates(db, registry, prescription_id, *, days=7, minutes=None, expected_version=_UNREVIEWED):
    """Date candidates for the next visit or delivery after a prescription arrived.

    Look from the day after issue through the first start, never in the past. Without a
    recorded start the day after issue is only a search bound, not a recorded dosing day."""
    row = db.execute("SELECT * FROM pharmacy_prescriptions WHERE prescription_id=?", (prescription_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    if row["voided_at"] is not None:
        raise ValueError("prescription_voided")
    if expected_version is not _UNREVIEWED:
        require_same_version(row, expected_version)
    patient_id = row["patient_id"]
    start = db.execute(
        "SELECT MIN(started_on) FROM pharmacy_prescription_lines WHERE prescription_id=? AND started_on<>''",
        (prescription_id,)).fetchone()[0]
    issued = datetime.date.fromisoformat(row["issued_on"])
    following = issued + datetime.timedelta(days=1) if issued < datetime.date.max else None
    first_day = datetime.date.fromisoformat(start) if start else following
    result = {"prescription_id": prescription_id, "patient_id": patient_id, "version": row["version"],
              "first_dosing_day": first_day.isoformat() if first_day else None,
              "derived_from_issue": not start and following is not None,
              "candidates": [], "patient_absent": False, "note": "規則の候補。採用は人が確かめる"}
    if following is None:
        return result
    now = visits.site_now()
    first = max(following, now.date())
    # free_slots covers up to seven days including the first. Bound before adding near date.max.
    horizon = min(days, 7, (first_day - first).days + 1)
    if horizon <= 0:
        return result
    until = first + datetime.timedelta(days=horizon - 1)
    absences = db.execute(
        "SELECT started_on,ended_on FROM patient_absences WHERE patient_id=? AND started_on<=? "
        "AND (ended_on IS NULL OR ended_on>=?)", (patient_id, until.isoformat(), first.isoformat())).fetchall()
    result["patient_absent"] = bool(absences)
    # 担当の薬剤師（ケアチーム）の空きを調べる。担当がいなければ全員から。
    team = {r[0] for r in db.execute(
        "SELECT staff_id FROM care_team WHERE patient_id=? AND role='pharmacy.primary_pharmacist' AND ended_at IS NULL",
        (patient_id,))}
    # Windows use whole minutes. The last minute cannot fit a visit before the latest closing time.
    if (now.second or now.microsecond) and now.time() < datetime.time(23, 59):
        now += datetime.timedelta(minutes=1)
    if minutes is None:
        minutes = schedule.separate_minutes(db, {"patient_id": patient_id}, first.isoformat()).value
    slots = schedule.free_slots(db, registry, first.isoformat(), minutes, kind="pharmacy.home_visit",
                                staff_ids=team or None, horizon_days=horizon,
                                not_before=now.strftime("%H:%M") if first == now.date() else None)
    available = ((window["date"], window["start"], staff_id)
                 for staff_id, windows in slots["staff"].items() for window in windows
                 if not any(begin <= window["date"] and (end is None or window["date"] <= end)
                            for begin, end in absences))
    earliest = min(available, default=None)
    if earliest:
        day, clock, staff_id = earliest
        result["candidates"].append({"date": day, "start": clock, "staff_id": staff_id})
    return result
