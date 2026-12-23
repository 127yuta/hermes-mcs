#!/usr/bin/env python3
"""Compare published extraction results offline and emit only aggregate, fixed-vocabulary counts."""
import argparse
from collections import Counter
from contextlib import closing
from itertools import groupby
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import _mcs_path  # noqa: F401,E402
from clinical_reconciliation import compare  # noqa: E402
from extraction_predicates import ELIGIBLE_MESSAGE, FACT_KINDS_SQL, current_fact_pred  # noqa: E402
import extraction_provenance as provenance  # noqa: E402
import inference_baseline  # noqa: E402
import inference_dependency_loss as source  # noqa: E402
import inference_version  # noqa: E402
from mcs_util import valid_hash  # noqa: E402
from mcs_view import View  # noqa: E402
from patient_read_scope import patient_available_sql  # noqa: E402
from pharmacy_cues import CUE_CLASSES  # noqa: E402
import stats_contract  # noqa: E402


_MALFORMED = (TypeError, ValueError, KeyError, RecursionError, OverflowError)


def _rows(db, scope):
    """Use the public reader precedence. Never reach behind a projection to a different result."""
    where, params = stats_contract.message_scope_sql(scope)
    query = f"""
        SELECT m.message_id,m.project_id,{source.SOURCE_BINDING_COLUMNS},
               live.kind,live.artifact_id,live.content,live.model,live.meta,
               b.artifact_id AS old_id,b.content AS old_content,b.model AS old_model,b.meta AS old_envelope
        FROM messages m JOIN patients p ON p.project_id=m.project_id
        LEFT JOIN artifacts live ON live.artifact_id=(
            SELECT a.artifact_id FROM artifacts a WHERE a.message_id=m.message_id
            AND a.kind IN ({FACT_KINDS_SQL}) {current_fact_pred()} ORDER BY a.artifact_id DESC LIMIT 1)
        LEFT JOIN artifacts b ON b.kind=? AND b.project_id=m.project_id AND b.message_id=m.message_id
        WHERE {ELIGIBLE_MESSAGE} AND {patient_available_sql('p')} {where}
        ORDER BY m.message_id"""
    with closing(db.execute(query, (inference_baseline.EXTRACTION, *params))) as rows:
        for _, group in groupby(rows, key=lambda row: row["message_id"]):
            row = next(group)
            yield row, next(group, None) is not None


def _document(row, binding, *, prior=False):
    if prior:
        saved = provenance.provider_strict_dict(row["old_envelope"])
        if (not saved or saved.get("kind") != "extract_llm" or saved.get("slot") != ""
                or "project_id" not in saved or saved["project_id"] is not None and (
                    type(saved["project_id"]) is not int or saved["project_id"] != row["project_id"])
                or type(saved.get("artifact_id")) is not int or not 0 < saved["artifact_id"] < row["artifact_id"]):
            return None
        item = {"meta": saved.get("meta"), "content": row["old_content"], "model": row["old_model"]}
    else:
        item = row
    if any(not isinstance(item[k], str) or len(item[k].encode()) > 1_000_000 for k in ("meta", "content")):
        return None
    meta = provenance.provider_strict_dict(item["meta"])
    doc = provenance.provider_strict_dict(item["content"])
    if (not meta or not inference_version.is_current(meta) or doc is None or "_error" in doc
            or meta.get("hash") != row["content_hash"] or meta.get("source_binding") != binding
            or meta.get("error") or meta.get("invalidated")):
        return None
    # Never attribute an incomplete legacy record to a provider based on its model's name.
    route = "unknown"
    if "provider_provenance" in meta:
        proof = meta["provider_provenance"]
        if (not isinstance(proof, dict) or proof.get("source_binding") != binding
                or not valid_hash(proof.get("result_hash"))
                or proof["result_hash"] != provenance.provider_result_hash(item["content"])):
            return None
        evidence = provenance.prior_provider_evidence(item, item["content"], binding)
        if evidence["complete"]:
            route, = evidence["providers"]
        elif proof.get("complete") is not False:
            return None
    return doc, route


def _tally(report, route, review):
    counts = report["coverage"]
    counts["reviewed"] += 1
    counts["paired"] += int(review.differences is not None)
    has_stored = (any(item.decision != "missing" for item in review.vitals)
                  or any(item.index is not None for item in review.assertions))
    counts["no_assessable_claims"] += int(not has_stored)
    stats = report["routes"].setdefault(route, Counter())
    stats["messages"] += 1
    for result in review.vitals:
        stats[f"vitals.{result.key}.{result.decision}"] += 1
        report["reasons"][f"vitals.{result.reason}"] += 1
    for result in review.assertions:
        stats[f"{result.section}.{result.decision}"] += 1
        for code in result.reasons:
            report["reasons"][f"{result.section}.{code}"] += 1
    confirmed = False
    for change in review.differences or ():
        report["differences"][f"{change.section}.{change.decision}"] += 1
        # Keep unbound and ambiguous findings visible without inferring a change.
        if change.decision not in ("changed", "missing", "unretained", "weakened"):
            continue
        confirmed = True
        for code in change.reasons:
            report["changed_attributes"][f"{change.section}.{code}"] += 1
    if confirmed:
        counts["messages_with_differences"] += 1


def _uncovered_cues(body, doc):
    """Count a missing vocabulary class once, without rescanning a result for repeated terms."""
    for code, cue in CUE_CLASSES.items():
        spans = {body[a:b]: (a, b) for a, b in cue.matches(body)}
        if spans and not any(cue.captured(doc, body, span) for span in spans.values()):
            yield code


def _review(row, duplicate, binding, current):
    """A malformed older result must not hide an independently verifiable current one."""
    if row["old_id"] is not None:
        if not duplicate:
            try:
                prior = _document(row, binding, prior=True)
                if prior is not None:
                    return compare(row["body_text"], current, prior=prior[0])
            except _MALFORMED:
                pass
    return compare(row["body_text"], current)


def evaluate(snapshot, *, since=None, until=None):
    """Read one published generation, with no live-ledger fallback, writes or provider calls."""
    report = {"schema": "clinical-comparison/v1", "routes": {}, "reasons": Counter(),
              "uncovered_cues": Counter(),
              "differences": Counter(), "changed_attributes": Counter(),
              "coverage": Counter(eligible=0, reviewed=0, paired=0)}
    counts = report["coverage"]
    path = Path(snapshot).resolve(strict=True)
    if not path.is_file():
        raise ValueError("snapshot_required")
    # Refuse WAL files before even opening SQLite, which might create shared-memory sidecars.
    with path.open("rb") as handle:
        header = handle.read(20)
        if not header.startswith(b"SQLite format 3\0") or header[18:] != b"\x01\x01":
            raise ValueError("published_snapshot_required")
    with closing(View(path)) as view:
        view.db.execute("PRAGMA query_only=ON")
        scope = stats_contract.resolve_scope({"since": since, "until": until}, view.meta["generated_at"])
        for row, duplicate in _rows(view.db, scope):
            counts["eligible"] += 1
            if row["kind"] != "extract_llm":
                counts["no_output" if row["kind"] is None else "projection"] += 1
                continue
            try:
                binding = source.source_binding_from_row(row)
                live = _document(row, binding) if valid_hash(binding) and valid_hash(row["content_hash"]) else None
                if live is None:
                    counts["unverified_current"] += 1
                    continue
                review = _review(row, duplicate, binding, live[0])
                uncovered = list(_uncovered_cues(row["body_text"], live[0]))
                _tally(report, live[1], review)
                if review.differences is None:
                    counts["no_baseline" if row["old_id"] is None else "unverified_baseline"] += 1
                report["uncovered_cues"].update(uncovered)
            except _MALFORMED:
                counts["unreadable"] += 1
    return report


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("arguments")


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--since")
    parser.add_argument("--until")
    try:
        args = parser.parse_args(argv)
        result = evaluate(args.snapshot, since=args.since, until=args.until)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError, OverflowError):
        print("clinical_comparison_failed", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=True, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
