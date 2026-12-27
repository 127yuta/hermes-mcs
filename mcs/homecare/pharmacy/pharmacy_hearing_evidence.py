"""聞き取りを記録に採った範囲と、宛先別に採り直した根拠を照合する。"""
import hashlib

import homecare_links
import pharmacy_hearings as hearings
import pharmacy_wishes as wishes
from homecare_document_context import EvidenceReader, Observation
from homecare_store import Conflict
from snapshot_access import table_exists

RELATIONS = {"physician": "doctor", "caremanager": "care_manager"}


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def adopted(row, text):
    """Only accept unchanged spans at the exact offset reviewed. Never search for a similar sentence."""
    start = row["offset"]
    return digest(text[start:start + row["length"]]) == row["inserted_digest"]


def record_uses(db, key):
    if not table_exists(db, "pharmacy_hearing_uses"):
        return []
    return db.execute("SELECT * FROM pharmacy_hearing_uses WHERE purpose='record' AND target_id=? AND status='saved' "
                      "ORDER BY offset DESC", (key,)).fetchall()


def report_fields(db, key, source):
    """Remove internal adoptions before either rule-based copying or shortening. Ambiguous edits stay internal."""
    result = dict(source)
    for use in record_uses(db, key):
        field = use["field"]
        if field not in result or not result[field]:
            continue
        value = result[field]
        if not adopted(use, value):
            result[field] = ""
            continue
        start = use["offset"]
        result[field] = (value[:start] + value[start + use["length"]:]).rstrip()
    return result


def confirmed_ranges(db, fact, record):
    """A memo can supply only the unchanged portion a pharmacist confirmed in the visit record."""
    if not record or record["status"] != "confirmed":
        return []
    if fact["confirmed"] and fact["source_id"] == record["record_id"] and fact["source_version"] == record["version"]:
        return [[0, len(fact["quote"])]]
    return [[use["start"], use["end"]] for use in record_uses(db, record["record_id"])
            if use["fact_id"] == fact["fact_id"] and use["fact_version"] == fact["version"]
            and adopted(use, record[use["field"]] or "")]


def applicable(fact, day):
    return (not fact["starts_on"] or fact["starts_on"] <= day) and (not fact["ends_on"] or day <= fact["ends_on"])


class HearingEvidence(EvidenceReader):
    """A receipt pins an exact source range, purpose, wish and recipient. It contains no copy of the words."""
    code = "pharmacy.hearing"

    def observe(self, db, row_id, *, allowed=None):
        use = db.execute("SELECT * FROM pharmacy_hearing_uses WHERE use_id=? AND status='saved'", (row_id,)).fetchone()
        if not use or use["purpose"] not in RELATIONS.values():
            return None
        patient = use["patient_id"]
        homecare_links.require_patient_scope(db, patient, allowed)
        try:
            fact = hearings.current(db, patient, use["fact_id"], use["fact_version"], use["purpose"])
        except Conflict:
            return None
        if (fact["visit_id"] != use["visit_id"] or not applicable(fact, fact["visit_date"])
                or wishes.permissions(db, patient, use["purpose"], [fact]).get(use["fact_id"]) != use["wish_id"]):
            return None
        record = db.execute("SELECT * FROM pharmacy_visit_records WHERE patient_id=? AND visit_id=?",
                            (patient, use["visit_id"])).fetchone()
        if not any(a <= use["start"] < use["end"] <= b for a, b in confirmed_ranges(db, fact, record)):
            return None
        return Observation(patient, use["fact_version"], "confirmed", fact["visit_date"])


HEARING = HearingEvidence()
