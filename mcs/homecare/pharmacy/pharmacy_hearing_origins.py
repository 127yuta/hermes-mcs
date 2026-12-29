"""発言の登録元の版に戻り、同じ訪問の記録や報告に残る文の範囲を特定する。"""
import hashlib
import json

from mcs_util import fold_map
from pharmacy_hearing_spans import digest as text_digest
from pharmacy_memo_draft import sentences
from pharmacy_record_fields import TEXT_LIMITS
from snapshot_access import table_exists


# Earlier draft signatures could include punctuation that disappears on correction.
_DRAFT_SPANS_VERSION = 2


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
    # A selection can postdate the report being checked. No revision exists yet for
    # the current edition. Verify its own field against the fact before using it.
    cols = {row[1] for row in db.execute("PRAGMA table_info(pharmacy_visit_records)")}
    if "visit_id" not in cols:
        return []
    clauses = [f"WHEN '{k}' THEN r.{k}" for k in TEXT_LIMITS if k in cols]
    current = f"CASE f.field {' '.join(clauses)} END" if clauses else "NULL"
    rows = list(db.execute(
        "SELECT r.record_id,r.patient_id,f.fact_id,f.version AS fact_version,f.visit_id,f.visit_date,f.source_kind,f.source_id,"
        "f.source_version,f.source_digest,f.field,f.start,f.end,"
        f"CASE WHEN json_extract(a.after_json,'$.draft_spans_version')={_DRAFT_SPANS_VERSION} "
        "THEN json_extract(a.after_json,'$.draft_spans') END AS draft_spans,"
        "CASE WHEN f.source_kind='memo' THEN m.body ELSE coalesce("
        "(SELECT json_extract(v.snapshot_json,'$.'||f.field) FROM pharmacy_visit_record_revisions v "
        f"WHERE v.record_id=r.record_id AND v.version>=f.source_version ORDER BY v.version LIMIT 1),{current}) END AS archived "
        "FROM pharmacy_visit_records r JOIN pharmacy_hearing_facts f "
        "ON r.patient_id=f.patient_id AND r.visit_id=f.visit_id "
        "LEFT JOIN visit_memos m ON f.source_kind='memo' AND m.memo_id=f.source_id AND m.memo_id=f.source_version "
        "AND m.visit_id=f.visit_id AND m.patient_id=f.patient_id "
        "LEFT JOIN audit_events a ON f.source_kind='record' AND a.kind='pharmacy.hearing.save' AND a.entity_id=f.fact_id "
        f"WHERE r.record_id IN (SELECT value FROM json_each(?)) AND f.withdrawn=0 AND ({where}) "
        "ORDER BY f.fact_id", (json.dumps(sorted(keys)),)).fetchall())
    if not memos_only:
        import pharmacy_transcript_sources as transcript_sources

        rows.extend(transcript_sources.transcript_hearing_origins(db, keys))
    return rows


def _quote_text(text):
    return fold_map(text)[0].strip("。、,.!?")


def _quotes(fact, original):
    parts = []
    for part in sentences(original):
        a, b = max(fact["start"], part["start"]), min(fact["end"], part["end"])
        if a >= b:
            continue
        # A punctuation-only selection still identifies its original sentence.
        quote = _quote_text(original[a:b]) or _quote_text(part["text"])
        if quote:
            parts.append(quote)
    return parts


def draft_spans(fact, source):
    """A draft can change before its first confirmed revision. Keep no copy of the draft or the quote."""
    if fact["source_kind"] != "record" or source["confirmed"]:
        return {}
    quotes = _quotes(fact, source["body"])
    return {"draft_spans_version": _DRAFT_SPANS_VERSION,
            "draft_spans": [[len(q), text_digest(q)] for q in sorted(set(quotes))]}


def _draft_overlaps(folded, markers):
    # A match only withholds a sentence. It never restores a reference or authorizes its adoption.
    body, starts, ends = folded
    by_width = {}
    for width, expected in markers:
        by_width.setdefault(width, set()).add(expected)
    for width, signatures in by_width.items():
        for start in range(len(body) - width + 1):
            if text_digest(body[start:start + width]) in signatures:
                yield starts[start], ends[start + width - 1]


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
    """Protect original selections and verbatim placements. Never grant use by text match."""
    fields = set(source.keys())
    folded = {}
    for fact in facts:
        memo = fact["source_kind"] in ("memo", "transcript")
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
                        raw = fact["archived"]
                        quotes = _quotes(fact, raw) if raw and matches(fact, raw) and fact["end"] <= len(raw) else ()
                    markers = not quotes and fact["draft_spans"] and json.loads(fact["draft_spans"])
                    if not quotes and not markers:
                        yield fact, field, [[0, len(text)]], True
                        continue
                    if name not in folded:
                        folded[name] = fold_map(text)
                    ranges = list(_overlaps(folded[name], quotes) if quotes else _draft_overlaps(folded[name], markers))
                if ranges:
                    yield fact, field, list(_sentences(text, ranges)), False
