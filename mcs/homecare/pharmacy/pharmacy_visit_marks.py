"""訪問歴に載せる記録・報告・提供の印と、印の欠けた実施済み訪問の一覧。"""
import json

import homecare_links as links
import homecare_records as records
import homecare_visit_history as history
import homecare_visits as visits
import pharmacy_episodes as episodes
import pharmacy_visit_report as visit_report

# A visit can have reports for several recipients. Each mark says whether a record exists.
_MARKS = """
SELECT v.visit_id, COALESCE(r.status,'none') AS record,
       CASE WHEN MAX(p.status='confirmed') THEN 'confirmed'
            WHEN COUNT(p.record_id)>0 THEN 'draft' ELSE 'none' END AS report,
       CASE WHEN MAX(p.status='confirmed' AND p.provided_on!='') THEN 'recorded'
            WHEN MAX(p.status='confirmed' AND COALESCE(p.recorded_provided_on,'')!='') THEN 'date_check'
            ELSE 'none' END AS provided
FROM visits v
LEFT JOIN pharmacy_visit_records r ON r.visit_id=v.visit_id AND r.patient_id=v.patient_id
LEFT JOIN {reports} p ON p.record_id=r.record_id AND p.patient_id=v.patient_id
WHERE v.patient_id=? {selection}
GROUP BY v.visit_id
"""


def read(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    raw = params.get("visits")
    if not isinstance(raw, str) or not 1 <= len(raw.split(",")) <= 50:
        raise ValueError("bad_request")
    ids = {records.record_id(value) for value in raw.split(",")}
    for key in ids:
        links.require_row_patient_scope(db, "visits", "visit_id", key, ctx.allowed)
    query = _MARKS.format(reports=visit_report.report_rows(db), selection="AND v.visit_id IN (SELECT value FROM json_each(?))")
    items = {}
    for row in db.execute(query, (patient, json.dumps(sorted(ids)))):
        items[str(row["visit_id"])] = {key: row[key] for key in ("record", "report", "provided")}
    if len(items) != len(ids):
        raise ValueError("not_found")
    return {"items": items}


def unrecorded(db, *, through, patient_ids=None, assignee=None, limit, offset=0):
    """Finished visits up to ``through`` without a confirmed drug history or report, newest first.

    Derived from the records at read time and never stored. A step with unfinished work is that work item's to show.
    ``finished`` names the missing steps whose work was marked done: finished work is no proof of a confirmed record,
    and cancelled work is not finished work."""
    clause, args = links.patients_clause(patient_ids, "v.patient_id")
    if assignee == "none":
        clause += " AND v.staff_id IS NULL"
    elif assignee is not None:
        clause += " AND v.staff_id=?"
        args = (*args, assignee)
    work = ("EXISTS (SELECT 1 FROM pharmacy_visit_episodes e JOIN pharmacy_work_items x USING(episode_id) "
            "WHERE e.visit_id=v.visit_id AND x.kind='{}' AND x.status IN ({}))")
    unfinished = ",".join(f"'{status}'" for status in episodes.UNFINISHED)
    done_status = "'done'"
    finished = ",".join(f"{work.format(kind, done_status)} AS {kind}_done" for kind in ("drug_history", "report"))
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM (SELECT v.visit_id,v.patient_id,p.name AS patient_name,v.visit_date,v.start_time,v.kind,v.staff_id,"
        "s.name AS staff_name,"
        "v.visit_id NOT IN (SELECT visit_id FROM pharmacy_visit_records WHERE status='confirmed') AND "
        f"NOT {work.format('drug_history', unfinished)} AS drug_history,"
        f"v.visit_id NOT IN (SELECT r.visit_id FROM {visit_report.report_rows(db)} d "
        "JOIN pharmacy_visit_records r ON r.record_id=d.record_id AND r.patient_id=d.patient_id WHERE d.status='confirmed') AND "
        f"NOT {work.format('report', unfinished)} AS report,{finished} "
        "FROM visits v JOIN patients p USING(patient_id) LEFT JOIN staff s USING(staff_id) "
        f"WHERE v.status='done' AND v.visit_date<=? AND v.kind IN ({','.join('?' * len(episodes.EPISODE_KINDS))}){clause}) "
        "WHERE drug_history OR report ORDER BY visit_date DESC,visit_id DESC LIMIT ? OFFSET ?",
        (through, *episodes.EPISODE_KINDS, *args, limit, offset))]
    for row in rows:
        done = [kind for kind in ("drug_history", "report") if row.pop(f"{kind}_done")]
        row["missing"] = [kind for kind in ("drug_history", "report") if row.pop(kind)]
        row["finished"] = [kind for kind in row["missing"] if kind in done]
    return rows


def missing(db, params, ctx):
    patient = records.record_id(params.get("patient"))
    records.get(db, "patient", patient)
    day = params.get("on") or None
    if day is not None and not records.calendar_date(day):
        raise ValueError("bad_request")
    kinds = [kind for kind in ctx.registry.done_requires if kind.startswith("pharmacy.") and not visits.is_errand(kind)]
    query = _MARKS.format(reports=visit_report.report_rows(db), selection="AND v.status='done' AND v.kind IN (SELECT value FROM json_each(?)) "
                                    "AND (? IS NULL OR v.visit_date=?)")
    args = (patient, json.dumps(kinds), day, day)

    def fetch(limit, offset):
        rows = db.execute(f"WITH marks AS ({query}) SELECT v.*,s.name AS staff_name,m.record,m.report,m.provided "
                          "FROM marks m JOIN visits v USING(visit_id) LEFT JOIN staff s USING(staff_id) "
                          "WHERE m.record!='confirmed' OR m.report!='confirmed' OR m.provided!='recorded' "
                          "ORDER BY v.visit_date DESC,v.start_time IS NULL,v.start_time DESC,v.visit_id DESC "
                          "LIMIT ? OFFSET ?", (*args, limit, offset))
        items = []
        for row in rows:
            item = visits.visit_row(row)
            item["marks"] = {key: item.pop(key) for key in ("record", "report", "provided")}
            items.append(item)
        return items

    result = history.page(db, ctx.registry, patient, params, fetch)
    versions = db.execute("SELECT (SELECT SUM(version) FROM pharmacy_visit_records WHERE patient_id=?),"
                          f"(SELECT SUM(version) FROM {visit_report.report_rows(db)} WHERE patient_id=?),"
                          "(SELECT MAX(p.provision_id) FROM document_provisions p JOIN documents d USING(document_id) "
                          "WHERE d.patient_id=?)", (patient, patient, patient)).fetchone()
    result["history_revision"] += f"/{versions[0]}/{versions[1]}/{versions[2]}"
    return result
