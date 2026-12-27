"""Read searchable originals from the current pharmacy ledger, one patient and source at a time."""
from datetime import datetime

from homecare_records import calendar_date
import pharmacy_copy
import pharmacy_drug_timeline
import pharmacy_prescriptions
from pharmacy_record_fields import LABELS, TEXT_LIMITS
from site_time import JST

# Do not search linked source snapshots, which have independent permissions.
_PROBLEM_FIELDS = {"title": "薬学的課題", "assessment": "評価"}


def window(params):
    """Require two explicit dates and apply the drug timeline's inclusive two-year limit."""
    if not all(calendar_date(params.get(key)) for key in ("from", "to")):
        raise ValueError("bad_search_filter")
    return pharmacy_drug_timeline.window(params, None)


def timestamps(start, end):
    """Half-open JST bounds, including the last calendar day."""
    return tuple(datetime.fromisoformat(day).replace(tzinfo=JST).timestamp() + offset
                 for day, offset in ((start, 0), (end, 86400)))


def rows(db, patient, source, start, end, position, *, detail):
    """Return rows in a total order. A continuation skips the full key, including the drug line."""
    where = ""
    if position:
        where = "AND (at_key,evidence_id,line_no) " + ("=" if detail else "<") + " (?,?,?)"
    if source == "records":
        labels = {field: LABELS[field] for field in TEXT_LIMITS}
        sql = f"""
            SELECT v.visit_date at_key,r.record_id evidence_id,0 line_no,r.version||':'||v.version version,
                   v.actual_start_time,r.updated_at,
                   {','.join('r.' + field for field in labels)}
            FROM pharmacy_visit_records r JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id
            WHERE r.patient_id=? AND r.status='confirmed' AND v.status='done' AND v.visit_date BETWEEN ? AND ?"""
    elif source == "prescriptions":
        labels = {"comment": "行の備考"}
        sql = f"""
            SELECT p.issued_on at_key,p.prescription_id evidence_id,l.position line_no,p.version,p.updated_at,
                   l.*
            FROM pharmacy_prescriptions p JOIN pharmacy_prescription_lines l USING(prescription_id)
            WHERE p.patient_id=? AND p.{pharmacy_prescriptions.EFFECTIVE} AND p.issued_on BETWEEN ? AND ?"""
    elif source == "problems":
        # A month or an unknown start date must not turn into an invented event on the first.
        labels = _PROBLEM_FIELDS
        start, end = timestamps(start, end)
        sql = """
            SELECT created_at at_key,problem_id evidence_id,0 line_no,version,updated_at,title,assessment
            FROM pharmacy_problems WHERE patient_id=? AND created_at>=? AND created_at<?"""
    else:
        raise ValueError("bad_search_filter")
    sql += f" {where} ORDER BY at_key DESC,evidence_id DESC,line_no DESC"
    for row in db.execute(sql, (patient, start, end, *position)):
        fields = [(label, row[key]) for key, label in labels.items() if row[key]]
        if source == "prescriptions":
            # Use the same dose, decimal, unit and usage rendering as the single-line copy.
            line = pharmacy_prescriptions._line(row)
            fields.insert(0, ("処方行", pharmacy_copy.line_text({"lines": [line], "voided_at": None}, 1)))
        meta = {"version": row["version"], "recorded_at": row["updated_at"]}
        if source == "records":
            meta["actual_start_time"] = row["actual_start_time"]
        yield (row["at_key"], row["evidence_id"], row["line_no"]), meta, fields
