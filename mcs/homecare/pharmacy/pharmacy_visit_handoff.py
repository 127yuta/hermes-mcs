"""A temporary, allow-listed handoff for the verified pharmacist and appointment. No private notes or edit history."""
import sqlite3

import homecare_conditions
import homecare_records as records
from mcs_util import payload_hash
import pharmacy_goals
import pharmacy_life_timeline
import pharmacy_problems
import pharmacy_wishes


def _take(row, *fields):
    return {key: row[key] for key in fields if key in row}


def _caution_date(db, patient, note):
    """An edit time is not a confirmation date. An ordinary profile edit cannot refresh the caution."""
    if not note:
        return None
    row = db.execute("""
        SELECT at FROM audit_events WHERE entity_id=? AND kind IN ('patient.create','patient.update')
            AND json_valid(after_json) AND json_extract(after_json,'$.caution_note')=?
            AND (before_json IS NULL OR (json_valid(before_json) AND json_extract(before_json,'$.caution_note') IS NOT ?))
        ORDER BY at DESC,event_id DESC LIMIT 1""", (patient, note, note)).fetchone()
    return row["at"] if row else None


def _safety(db, patient):
    info = homecare_conditions.allergies_of(db, [patient])[patient]
    return {"items": [_take(row, "allergy_id", "version", "kind", "cause", "symptom", "confirmed_on", "source")
                      for row in info["items"]],
            "none": {kind: _take(row, "confirmed_on", "version") for kind, row in info["none"].items()}}


def _support(db, patient, day, ctx):
    data = pharmacy_life_timeline.compare(db, patient, day, ctx)
    rules = [_take(rule, "rule_id", "version", "scene", "time_band", "role", "place", "supporter",
                   "unconfirmed", "at_time") for rule in data["rules"]]
    items = []
    for item in data["items"]:
        timing = _take(item, "prescription_id", "prescription_version", "position", "drug_name", "timing", "needs_check")
        timing["carried"] = sum(event["kind"] == "carry" for event in item["events"])
        timing["used"] = len(item["uses"])
        items.append(timing)
    return dict(rules=rules, items=items, unmatched=len(data["unmatched"]), revision=data["revision"])


def _wishes(db, patient, ctx, day):
    return [_take(row, "wish_id", "version", "subject", "subject_name", "speaker", "speaker_name", "certainty",
                  "observed_on", "quote", "summary", "starts_on", "ends_on")
            for row in pharmacy_wishes.current(db, patient, ctx, purpose="profile", on_day=day)]


def _goals(db, patient, ctx, wishes, day):
    visible = {(row["wish_id"], row["version"]) for row in wishes}
    if not visible:
        return []
    return [_take(row, "goal_id", "version", "wish_id", "goal", "review_on")
            for row in pharmacy_goals.current(db, patient, ctx, on_day=day)
            if (row["wish_id"], row["wish_version"]) in visible]


def read(db, visit, ctx, support):
    """Called only after the full onsite read has authorized the original session, current assignee and visit edition."""
    patient = visit["patient_id"]
    person = records.get(db, "patient", patient)
    body = _take(person, "patient_id", "name", "version", "caution_note")
    body["caution_at"] = _caution_date(db, patient, person["caution_note"])
    body["state_status"] = support["status"]
    body["changes"] = [_take(row, "key", "version", "label", "day", "comparison", "delta", "reason")
                       for row in support["changes"] if not row.get("day") or row["day"] <= visit["visit_date"]]
    unavailable = []

    def collect(field, reader):
        try:
            body[field] = reader()
        except (sqlite3.OperationalError, OSError):
            unavailable.append(field)

    collect("allergies", lambda: _safety(db, patient))
    collect("wishes", lambda: _wishes(db, patient, ctx, visit["visit_date"]))
    collect("goals", lambda: _goals(db, patient, ctx, body.get("wishes", []), visit["visit_date"]))
    collect("problems", lambda: pharmacy_problems.list_problems(db, {"patient": patient, "status": "tracking"}, ctx))
    collect("support", lambda: _support(db, patient, visit["visit_date"], ctx))
    body["unavailable"] = unavailable
    body["revision"] = payload_hash([visit, body])
    return body
