"""発言の登録元の版に戻り、同じ訪問の記録や報告に残る文の範囲を特定する。"""
import hashlib
import json

from mcs_util import fold_map
from pharmacy_memo_draft import sentences
from pharmacy_record_fields import TEXT_LIMITS
from snapshot_access import table_exists


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def matches(fact, body):
    return fact["source_digest"] == digest([fact["source_kind"], fact["source_id"], fact["source_version"],
                                           fact["field"], body])


def classified(db, keys, *, memos_only=False):
    """One lookup per batch. Keep the original selection after a correction or withdrawal."""
    if not keys or not table_exists(db, "pharmacy_hearing_facts"):
        return []
    where = "f.source_kind='memo'"
    if not memos_only:
        where += " OR (f.source_kind='record' AND f.source_id=r.record_id)"
    return db.execute(
        "SELECT r.record_id,r.patient_id,f.fact_id,f.version AS fact_version,f.visit_id,f.visit_date,f.source_kind,f.source_id,"
        "f.source_version,f.source_digest,f.field,f.start,f.end,CASE WHEN f.source_kind='memo' THEN m.body ELSE "
        "(SELECT json_extract(v.snapshot_json,'$.'||f.field) FROM pharmacy_visit_record_revisions v "
        "WHERE v.record_id=r.record_id AND v.version>=f.source_version ORDER BY v.version LIMIT 1) END AS archived "
        "FROM pharmacy_visit_records r JOIN pharmacy_hearing_facts f "
        "ON r.patient_id=f.patient_id AND r.visit_id=f.visit_id "
        "LEFT JOIN visit_memos m ON f.source_kind='memo' AND m.memo_id=f.source_id AND m.memo_id=f.source_version "
        "AND m.visit_id=f.visit_id AND m.patient_id=f.patient_id "
        f"WHERE r.record_id IN (SELECT value FROM json_each(?)) AND f.withdrawn=0 AND ({where}) "
        "ORDER BY f.fact_id", (json.dumps(sorted(keys)),)).fetchall()


def _quotes(fact):
    original = fact["archived"]
    if not original or not matches(fact, original) or fact["end"] > len(original):
        return ()
    parts = []
    for part in sentences(original):
        a, b = max(fact["start"], part["start"]), min(fact["end"], part["end"])
        if a >= b:
            continue
        fragment = original[a:b].strip("。、，．！？!? ")
        # A punctuation-only selection still identifies its original sentence.
        quote = fold_map(fragment or part["text"])[0]
        if quote:
            parts.append(quote)
    return parts


def _overlaps(folded, quotes):
    body, starts, ends = folded
    for quote in quotes:
        pos = body.find(quote)
        while pos >= 0:
            yield starts[pos], ends[pos + len(quote) - 1]
            pos = body.find(quote, pos + 1)


def _sentences(text, ranges):
    for part in sentences(text):
        if any(part["start"] < end and part["end"] > start for start, end in ranges):
            yield [part["start"], part["end"]]


def protected(facts, source, *, excerpts=False):
    """Match verbatim memo placements, not the request flags from an editor. Never grant use by text match."""
    fields = set(source.keys())
    folded = {}
    for fact in facts:
        memo = fact["source_kind"] == "memo"
        targets = TEXT_LIMITS if memo else (fact["field"],)
        quotes = None
        for field in targets:
            for name in (field, field + "_excerpt") if excerpts else (field,):
                if name not in fields or not (text := source[name]):
                    continue
                if not memo and matches(fact, text):
                    ranges = [(fact["start"], fact["end"])]
                else:
                    # Unverifiable original versions cannot establish that a quote was removed.
                    if quotes is None:
                        quotes = _quotes(fact)
                    if not quotes:
                        yield fact, field, [[0, len(text)]], True
                        continue
                    if name not in folded:
                        folded[name] = fold_map(text)
                    ranges = list(_overlaps(folded[name], quotes))
                if ranges:
                    yield fact, field, list(_sentences(text, ranges)), False
