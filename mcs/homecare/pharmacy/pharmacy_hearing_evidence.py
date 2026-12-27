"""聞き取りを記録に採った範囲と、宛先別に採り直した根拠を照合する。"""
import json
from collections import defaultdict

import homecare_links
import pharmacy_hearing_spans as spans
from pharmacy_hearing_spans import adopted, digest as digest
import pharmacy_hearings as hearings
import pharmacy_wishes as wishes
from homecare_document_context import EvidenceReader, Observation
from homecare_store import Conflict
from mcs_util import fold_map
from snapshot_access import table_exists

RELATIONS = {"physician": "doctor", "caremanager": "care_manager"}


def record_uses(db, key):
    return spans.record_uses(db, [key])


def review_record(db, row, values, removed):
    return spans.review(record_uses(db, row["record_id"]), dict(row), values, removed)


def require_record_current(db, record):
    """Recheck at the write boundary, even if the screen was opened before a withdrawal."""
    uses = [u for u in record_uses(db, record["record_id"]) if not u.get("removed")]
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


def _direct(db, key):
    # Corrections and withdrawals must never release the original text to automatic copying.
    if not table_exists(db, "pharmacy_hearing_facts"):
        return []
    return db.execute(
        "SELECT f.fact_id,f.version AS fact_version,f.visit_id,f.visit_date,f.source_id,f.source_version,"
        "f.source_digest,f.field,f.start,f.end,"
        "(SELECT json_extract(v.snapshot_json,'$.'||f.field) FROM pharmacy_visit_record_revisions v "
        "WHERE v.record_id=f.source_id AND v.version>=f.source_version ORDER BY v.version LIMIT 1) AS archived "
        "FROM pharmacy_hearing_facts f JOIN pharmacy_visit_records r ON r.record_id=f.source_id "
        "AND r.patient_id=f.patient_id AND r.visit_id=f.visit_id "
        "WHERE f.source_kind='record' AND f.source_id=? AND f.withdrawn=0", (key,)).fetchall()


def _protected_parts(fact, value):
    """Remove the whole sentence, including any negation, never an isolated fragment of a statement."""
    if hearings.record_matches(fact, value):
        ranges = [(fact["start"], fact["end"])]
    else:
        # A reasoned correction keeps the preceding edition. A draft edit alone is no proof
        # that a reference has disappeared. Never release words from an unverified version.
        original = fact["archived"]
        if not original or not hearings.record_matches(fact, original):
            yield 0, len(value)
            return
        ranges = []
        body, starts, ends = fold_map(value)
        for part in hearings.sentences(original):
            a, b = max(fact["start"], part["start"]), min(fact["end"], part["end"])
            if a >= b:
                continue
            quote = fold_map(original[a:b].strip("。、，．！？!? "))[0]
            if not quote:
                yield 0, len(value)
                return
            # Protect every occurrence, even when the writer moved the quote or split it over lines.
            pos = body.find(quote)
            while pos >= 0:
                ranges.append((starts[pos], ends[pos + len(quote) - 1]))
                pos = body.find(quote, pos + 1)
    for part in hearings.sentences(value):
        if any(part["start"] < end and part["end"] > start for start, end in ranges):
            yield spans.cut(value, part["start"], part["end"])


def _filtered(source, facts, uses):
    result = dict(source)
    hidden = defaultdict(list)
    for fact in facts:
        field = fact["field"]
        value = result.get(field)
        if not value:
            continue
        hidden[field].extend(_protected_parts(fact, value))
    for use in uses:
        field = use["field"]
        value = result.get(field)
        if not use["length"] or not value:
            continue
        if not adopted(use, value):
            result[field] = ""
            continue
        hidden[field].append(spans.cut(value, use["offset"], use["offset"] + use["length"]))
    for field, ranges in hidden.items():
        text, offset, kept = result[field], 0, []
        for start, stop in sorted(ranges):
            kept.append(text[offset:start])
            offset = max(offset, stop)
        result[field] = "".join(kept) + text[offset:]
    return result


def report_fields(db, key, source):
    """Exclude internal adoptions and direct statements from every automatic copy and shortening input."""
    return _filtered(source, _direct(db, key), record_uses(db, key))


def _safe_excerpt(value, safe):
    # Shortening copies complete sentences in their original order.
    parts = (part["text"] for part in hearings.sentences(safe))
    return value == safe or all(line in parts for line in value.split("\n"))


def _exposed(source, facts, uses, values):
    safe = _filtered(source, facts, uses)
    for field in {f["field"] for f in facts}:
        value = values.get(field)
        if field == "leftover" and source["leftover_none"] and value:
            value = value.removeprefix("残薬なし").removeprefix("　")
        if any(text and not _safe_excerpt(text, safe[field] or "")
               for text in (value, values.get(field + "_excerpt"))):
            yield field


def _disclosed_source(db, key, patient, source_version, saved):
    if "source" not in saved:
        row = db.execute("SELECT * FROM pharmacy_visit_records WHERE record_id=? AND patient_id=?",
                         (key, patient)).fetchone()
        if not row:
            raise Conflict("version_conflict")
        saved["source"] = dict(row)
        saved["uses"] = record_uses(db, key)
    source = saved["source"]
    if source_version is None or source_version == source["version"]:
        return source
    if source_version not in saved:
        row = db.execute("SELECT snapshot_json FROM pharmacy_visit_record_revisions WHERE record_id=? AND version=?",
                         (key, source_version)).fetchone()
        if not row:
            raise Conflict("version_conflict")
        saved[source_version] = json.loads(row["snapshot_json"])
    return saved[source_version]


def disclosure_impacts(db, key, patient, relation, values, *, cache=None, source_version=None):
    """Locate automatic copies without returning any words. A supplied cache lives for one read snapshot only."""
    saved = {} if cache is None else cache.setdefault((patient, key), {})
    if "facts" not in saved:
        saved["facts"] = _direct(db, key)
    facts = [f for f in saved["facts"] if values.get(f["field"]) or values.get(f["field"] + "_excerpt")]
    if not facts:
        return []
    source = _disclosed_source(db, key, patient, source_version, saved)
    uses = saved["uses"]
    fields = set(_exposed(source, facts, uses, values))
    if not fields:
        return []
    purpose = RELATIONS.get(relation)
    if purpose and purpose not in saved:
        current = hearings.available(db, patient, purpose, ids=[f["fact_id"] for f in saved["facts"]])
        valid = [f for f in current if f["confirmed"] and applicable(f, f["visit_date"])]
        saved[purpose] = wishes.allowed_facts(db, patient, purpose, valid)
    allowed = saved.get(purpose, set())
    impacts = []
    for fact in facts:
        if fact["field"] not in fields or not any(_exposed(source, [fact], uses, values)):
            continue
        item = {k: fact[k] for k in ("fact_id", "fact_version", "visit_id", "visit_date", "source_id", "source_version",
                                     "field", "start", "end")}
        item.update(source_kind="record", source_field=fact["field"],
                    uncertain=not hearings.record_matches(fact, source[fact["field"]] or ""),
                    restricted=fact["fact_id"] not in allowed)
        impacts.append(item)
    return impacts


def shareable(db, key, patient, relation, values, *, generating=False, source_version=None):
    """Check a frozen report against restrictions added after its record was copied."""
    impacts = disclosure_impacts(db, key, patient, relation, values, source_version=source_version)
    return not any(generating or item["restricted"] for item in impacts)


def permitted_ranges(confirmed, portions, purpose, key):
    """A citation must fit both the confirmed text and its recipient's current permission."""
    return [[max(a, c), min(b, d)] for a, b in confirmed for c, d in portions.get((purpose, key), ())
            if max(a, c) < min(b, d)]


def confirmed_ranges(db, fact, record, *, uses=None, permits=None):
    """A memo can supply only the unchanged portion a pharmacist confirmed in the visit record."""
    if not record or record["status"] != "confirmed":
        return []
    if fact["confirmed"] and fact["source_id"] == record["record_id"] and fact["source_version"] == record["version"]:
        return [[0, len(fact["quote"])]]
    if uses is None:
        uses = record_uses(db, record["record_id"])
    if permits is None:
        permits = wishes.permissions(db, fact["patient_id"], "record", [fact])
    return [[use["start"], use["end"]] for use in uses
            if not use.get("removed") and use["fact_id"] == fact["fact_id"] and use["fact_version"] == fact["version"]
            and permits.get(use["fact_id"]) == use["wish_id"] and adopted(use, record[use["field"]] or "")]


def applicable(fact, day):
    return (not fact["starts_on"] or fact["starts_on"] <= day) and (not fact["ends_on"] or day <= fact["ends_on"])


class HearingEvidence(EvidenceReader):
    """A receipt pins an exact source range, purpose, wish and recipient. It contains no copy of the words."""
    code = "pharmacy.hearing"
    requires_current_permission = True

    def __init__(self, observations=None):
        self.observations = observations

    def _adoptions(self, db, held, refs):
        ids = [key for items in refs.values() for code, key in items if code == self.code]
        rows = db.execute("SELECT * FROM pharmacy_hearing_uses WHERE patient_id=? AND target_id=? "
                          "AND purpose IN ('doctor','care_manager') AND status='saved' "
                          "AND use_id IN (SELECT value FROM json_each(?))",
                          (held["patient_id"], held["document_id"], json.dumps(ids))).fetchall()
        if len(rows) != len(ids):
            raise Conflict("version_conflict")
        return spans.current(db, rows, document=True)

    def review_adoptions(self, db, held, refs, before, after, removed, submitted):
        return spans.review(self._adoptions(db, held, refs), before, after, removed, submitted=submitted)

    def unresolved_adoptions(self, db, held, refs, values):
        return [[self.code, u["use_id"]] for u in self._adoptions(db, held, refs)
                if not adopted(u, values.get(u["field"]) or "")]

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
        portions = {}
        permits = {p: wishes.permissions(db, patient, p, facts.values(), portions=portions)
                   for p in {u["purpose"] for u in uses}}
        internal_permits = wishes.permissions(db, patient, "record", facts.values())
        visits = json.dumps(sorted({f["visit_id"] for f in facts.values()}))
        records = {r["visit_id"]: r for r in db.execute(
            "SELECT * FROM pharmacy_visit_records WHERE patient_id=? AND status='confirmed' "
            "AND visit_id IN (SELECT value FROM json_each(?))", (patient, visits))}
        evidence = defaultdict(list)
        internal = db.execute(
                "SELECT * FROM pharmacy_hearing_uses WHERE patient_id=? AND purpose='record' AND status='saved' "
                "AND visit_id IN (SELECT value FROM json_each(?))", (patient, visits))
        for row in spans.current(db, internal):
            evidence[row["target_id"], row["fact_id"]].append(row)
        observations = {}
        for use in uses:
            fact, record = facts.get(use["fact_id"]), records.get(use["visit_id"])
            if (not fact or not record or fact["version"] != use["fact_version"] or fact["visit_id"] != use["visit_id"]
                    or not applicable(fact, fact["visit_date"])
                    or permits[use["purpose"]].get(use["fact_id"]) != use["wish_id"]):
                continue
            ranges = confirmed_ranges(db, fact, record, uses=evidence[record["record_id"], use["fact_id"]],
                                      permits=internal_permits)
            ranges = permitted_ranges(ranges, portions, use["purpose"], use["fact_id"])
            if any(a <= use["start"] < use["end"] <= b for a, b in ranges):
                observations[use["use_id"]] = Observation(patient, use["fact_version"], "confirmed", fact["visit_date"])
        return HearingEvidence(observations)


HEARING = HearingEvidence()
