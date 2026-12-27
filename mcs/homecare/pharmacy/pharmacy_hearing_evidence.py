"""聞き取りを記録に採った範囲と、宛先別に採り直した根拠を照合する。"""
import hashlib
import json
from collections import defaultdict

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


def require_record_current(db, record):
    """Recheck at the write boundary, even if the screen was opened before a withdrawal."""
    uses = record_uses(db, record["record_id"])
    if not uses:
        return
    patient = record["patient_id"]
    facts = {f["fact_id"]: f for f in hearings.adopted_facts(db, patient, {u["fact_id"] for u in uses})}
    permits = wishes.permissions(db, patient, "record", facts.values())
    for use in uses:
        fact = facts.get(use["fact_id"])
        if (not fact or use["patient_id"] != patient or use["visit_id"] != record["visit_id"]
                or fact["visit_id"] != record["visit_id"] or fact["version"] != use["fact_version"]
                or not applicable(fact, fact["visit_date"]) or permits.get(use["fact_id"]) != use["wish_id"]
                or not adopted(use, record[use["field"]] or "")):
            raise Conflict("version_conflict")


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


def confirmed_ranges(db, fact, record, *, uses=None):
    """A memo can supply only the unchanged portion a pharmacist confirmed in the visit record."""
    if not record or record["status"] != "confirmed":
        return []
    if fact["confirmed"] and fact["source_id"] == record["record_id"] and fact["source_version"] == record["version"]:
        return [[0, len(fact["quote"])]]
    if uses is None:
        uses = record_uses(db, record["record_id"])
    return [[use["start"], use["end"]] for use in uses
            if use["fact_id"] == fact["fact_id"] and use["fact_version"] == fact["version"]
            and adopted(use, record[use["field"]] or "")]


def applicable(fact, day):
    return (not fact["starts_on"] or fact["starts_on"] <= day) and (not fact["ends_on"] or day <= fact["ends_on"])


class HearingEvidence(EvidenceReader):
    """A receipt pins an exact source range, purpose, wish and recipient. It contains no copy of the words."""
    code = "pharmacy.hearing"

    def __init__(self, observations=None):
        self.observations = observations

    def observe(self, db, row_id, *, allowed=None):
        if self.observations is not None:
            return self.observations.get(row_id)
        use = db.execute("SELECT * FROM pharmacy_hearing_uses WHERE use_id=? AND status='saved'", (row_id,)).fetchone()
        if not use or use["purpose"] not in RELATIONS.values():
            return None
        source = self.batch(db, use["patient_id"], [use], allowed=allowed)
        return source.observations.get(row_id)

    def batch(self, db, patient, uses, *, allowed):
        """A snapshot-local reader for edition comparisons. It cannot outlive the calling read transaction."""
        homecare_links.require_patient_scope(db, patient, allowed)
        uses = [use for use in uses if use["purpose"] in RELATIONS.values() and use["patient_id"] == patient]
        facts = {f["fact_id"]: f for f in hearings.adopted_facts(db, patient, {u["fact_id"] for u in uses})}
        if not facts:
            return HearingEvidence({})
        permits = {p: wishes.permissions(db, patient, p, facts.values()) for p in {u["purpose"] for u in uses}}
        visits = json.dumps(sorted({f["visit_id"] for f in facts.values()}))
        records = {r["visit_id"]: r for r in db.execute(
            "SELECT * FROM pharmacy_visit_records WHERE patient_id=? AND status='confirmed' "
            "AND visit_id IN (SELECT value FROM json_each(?))", (patient, visits))}
        evidence = defaultdict(list)
        for row in db.execute(
                "SELECT * FROM pharmacy_hearing_uses WHERE patient_id=? AND purpose='record' AND status='saved' "
                "AND visit_id IN (SELECT value FROM json_each(?))", (patient, visits)):
            evidence[row["target_id"], row["fact_id"]].append(row)
        observations = {}
        for use in uses:
            fact, record = facts.get(use["fact_id"]), records.get(use["visit_id"])
            if (not fact or not record or fact["version"] != use["fact_version"] or fact["visit_id"] != use["visit_id"]
                    or not applicable(fact, fact["visit_date"])
                    or permits[use["purpose"]].get(use["fact_id"]) != use["wish_id"]):
                continue
            ranges = confirmed_ranges(db, fact, record, uses=evidence[record["record_id"], use["fact_id"]])
            if any(a <= use["start"] < use["end"] <= b for a, b in ranges):
                observations[use["use_id"]] = Observation(patient, use["fact_version"], "confirmed", fact["visit_date"])
        return HearingEvidence(observations)


HEARING = HearingEvidence()
