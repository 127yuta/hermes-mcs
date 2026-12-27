"""症状の観察・頓用の指示・実使用・再評価を同じ期間で読む。投与や効果を推定しない（#930）。"""
from collections import Counter
from datetime import datetime
import sqlite3

from homecare_records import record_id
from homecare_store import Conflict
import homecare_visits
from mcs_util import payload_hash
import patient_symptom_sources
import pharmacy_drug_timeline
from site_time import JST, observation_timestamp
from snapshot_access import table_exists


def _visit_rows(db, patient, start, end):
    """A visit date locates the record, not necessarily the symptom or dose it describes."""
    for row in db.execute(
            "SELECT r.record_id,r.version,r.updated_at,r.condition_change,r.adherence,"
            "v.visit_id,v.version AS visit_version,v.visit_date FROM visits v "
            "JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id "
            "WHERE v.patient_id=? AND v.visit_date BETWEEN ? AND ? AND v.status!='cancelled' "
            "AND r.status='confirmed' ORDER BY v.visit_date,r.record_id", (patient, start, end)):
        for key in ("condition_change", "adherence"):
            if row[key]:
                yield dict(source="record", record_id=row["record_id"], version=row["version"], visit_id=row["visit_id"],
                           visit_version=row["visit_version"], recorded_at=row["updated_at"], day=row["visit_date"],
                           observed_at=None, precision="unknown", item=key, text=row[key],
                           kind="observation" if key == "condition_change" else "mention",
                           excluded="mention" if key == "adherence" else None)


def _exclude(row):
    if row.get("stale"):
        return "stale"
    if row["kind"] == "assessment":
        return None
    if row["source_kind"] in ("quote", "reported"):
        return row["source_kind"]
    if row["result"] != "used":
        return row["result"]
    if row["source_kind"] != "direct" or row["use_id"]:
        return "unknown"
    if row["precision"] == "unknown":
        return "undated"
    if not row["drug_name"] or not row["line_kind"]:
        return "unidentified"
    if row["line_kind"] != "prn":
        return "not_prn"
    return None


def _interventions(db, patient, start, end, snapshot):
    import pharmacy_outcomes

    for row in pharmacy_outcomes.live_history(db, patient, start, end, include_stale=True, snapshot=snapshot):
        yield {key: row[key] for key in (
            "kind", "result", "source_kind", "observed_at", "precision", "day", "version", "outcome_id",
            "patient_id", "inquiry_id", "inquiry_version", "informant", "item", "scale", "value", "unit", "drug_name", "route", "line_kind", "prescription_id",
            "position", "target_version", "reflection_version", "use_observed_at", "use_precision", "use_version")} | dict(
                source="outcome", recorded_at=row["created_at"], text=row["evidence"],
                drug_key=pharmacy_drug_timeline.drug_key(row) if row["prescription_id"] and not row["stale"] else None,
                use_id=row["use_id"] if row["use_valid"] or row["stale"] else None,
                invalid_use=bool(row["use_id"] and not row["use_valid"]), excluded=_exclude(row))


def _instructions(timeline):
    by_id = {p["prescription_id"]: p for p in timeline["prescriptions"]}
    for course in timeline["rows"]:
        for item in course["items"]:
            if item["line_kind"] != "prn" or not timeline["from"] <= item["issued_on"] <= timeline["to"]:
                continue
            rx = by_id[item["prescription_id"]]
            line = next(line for line in rx["lines"] if line["position"] == item["position"])
            yield dict(kind="instruction", source="prescription", day=item["issued_on"], observed_at=item["issued_on"],
                       precision="day", recorded_at=rx["updated_at"], version=rx["version"],
                       prescription_id=rx["prescription_id"], position=item["position"], drug_name=item["drug_name"],
                       route=line.get("route"), text=None if line.get("unreadable_direction") else line["usage"],
                       excluded="instruction")


def _posts(ctx, patient, start, end):
    read_patient = getattr(ctx.care_events, "patient_read", None)
    if read_patient:
        try:
            result = read_patient(patient, patient_symptom_sources.reports, start=start, end=end)
        except (OSError, sqlite3.Error):
            result = None
        if result is not None:
            return result
    return {"state": "missing", "as_of": None, "pending": None, "attachments": None, "items": []}


def _review_needed(row):
    if row["excluded"] in ("quote", "reported"):
        return not row.get("use_id")
    return row["excluded"] in ("unknown", "unidentified", "undated", "mention", "stale")


def _aggregate(rows):
    used = [r for r in rows if r["kind"] == "use" and not r["excluded"]]
    return {"confirmed": len(used), "days": dict(Counter(r["day"] for r in used)),
            "precision": dict(Counter(r["precision"] for r in used)),
            "reposted": sum(r["excluded"] in ("quote", "reported") and bool(r.get("use_id")) for r in rows),
            "review_needed": sum(_review_needed(r) for r in rows),
            "excluded": dict(Counter(r["excluded"] for r in rows if r["excluded"]))}


def _comparison(timeline, groups):
    """Keep only the lines actually drawn, never the prior comparison or nearby visits."""
    fields = ("position", "dose", "dosage", "total_quantity", "total_unit", "direction", "times")
    courses = []
    for course in timeline["prescriptions"]:
        rid = course["prescription_id"]
        lines = [{k: line.get(k) for k in fields} for line in course["lines"] if (rid, line["position"]) in groups]
        if lines:
            courses.append(dict(prescription_id=rid, institution=course.get("institution"),
                                department=course.get("department"), lines=lines))
    return {k: timeline[k] for k in ("rows", "absences", "today")} | {"prescriptions": courses}


def read(db, params, ctx):
    """One scoped read. A detail request repeats that read and verifies the selected row before redisplay."""
    patient = record_id(params.get("patient"))
    start, end = pharmacy_drug_timeline.window(params, homecare_visits.site_today())
    timeline = pharmacy_drug_timeline.timeline(db, patient, start=start, end=end)
    posts = _posts(ctx, patient, start, end)
    available = table_exists(db, "pharmacy_intervention_outcomes")
    snapshot = {}
    outcomes = _interventions(db, patient, start, end, snapshot) if available else ()
    rows = [*_visit_rows(db, patient, start, end), *_instructions(timeline),
            *outcomes, *posts.pop("items")]
    groups = {(item["prescription_id"], item["position"]): course["key"] for course in timeline["rows"]
              for item in course["items"]}
    for row in rows:
        stamp = observation_timestamp(row.get("recorded_at"))
        row["recorded_day"] = datetime.fromtimestamp(stamp, JST).date().isoformat() if stamp else None
        row["review_needed"] = _review_needed(row)
        # The same source can be viewed across midnight or on one day. Its identity is independent
        # of the visible bars (which may group products together or omit an earlier prescription).
        row["reference"] = payload_hash([patient, row])
        if row["excluded"] != "stale":
            row["drug_key"] = groups.get((row.get("prescription_id"), row.get("position")), row.get("drug_key"))
    if "detail" in params:
        selected = next((r for r in rows if r["reference"] == params["detail"]), None)
        if not selected:
            raise Conflict("version_conflict")
        text = selected["text"]
        if selected["source"] == "post":
            post = ctx.care_events.patient_read(patient, patient_symptom_sources.original, row=selected)
            if not post or selected["text"] not in post["body_text"]:
                raise Conflict("version_conflict")
            text = post["body_text"]
        return {"patient_id": patient, "reference": selected["reference"], "text": text}
    for row in rows:
        row.pop("binding", None)
    rows.sort(key=lambda r: (r["day"], r["observed_at"] or "z", r["recorded_at"] or 0))
    return {**snapshot, "patient_id": patient, "from": start, "to": end, "items": rows, "coverage": posts,
            "uses_available": available, "summary": _aggregate(rows), "timeline": _comparison(timeline, groups)}
