"""Validate the durable snapshot of the supplemental summaries one source scan was born with."""
import json
import re

from inference_version import CURRENT_VERSION, current_meta_pred
from mcs_util import strict_json, valid_hash

SNAPSHOT_VERSION = 1
SUMMARY_LIMIT = 64
SUMMARY_CHARS_LIMIT = 2**63 - 1
BODY_CHARS_LIMIT = 2**63 - 1
_KIND = re.compile(r"[a-z][a-z0-9_]{2,80}\Z")
_FIELDS = {"version", "source_binding", "source_sig", "occurrence_sig", "summary_sig", "summary_chars", "summaries", "body_chars"}


def valid_snapshot(value):
    """Return a normalized scan-input snapshot, or raise when its stored shape is not exact.

    The snapshot carries hashes and immutable artifact references only. Summary text itself
    is restored from the referenced artifact when a hydrated scan input is read."""
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise ValueError("patient_context_scan_snapshot_invalid")
    if (type(value["version"]) is not int or value["version"] != SNAPSHOT_VERSION
            or not valid_hash(value["source_binding"])
            or not valid_hash(value["source_sig"]) or not valid_hash(value["occurrence_sig"])
            or not valid_hash(value["summary_sig"])):
        raise ValueError("patient_context_scan_snapshot_invalid")
    chars = value["summary_chars"]
    body_chars = value["body_chars"]
    if (type(chars) is not int or not 0 <= chars <= SUMMARY_CHARS_LIMIT
            or type(body_chars) is not int or not 0 <= body_chars <= BODY_CHARS_LIMIT):
        raise ValueError("patient_context_scan_snapshot_invalid")
    entries = value["summaries"]
    if not isinstance(entries, list) or len(entries) > SUMMARY_LIMIT:
        raise ValueError("patient_context_scan_snapshot_invalid")
    summaries = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"kind", "artifact_id"}:
            raise ValueError("patient_context_scan_snapshot_invalid")
        kind, artifact_id = entry["kind"], entry["artifact_id"]
        if (not isinstance(kind, str) or _KIND.fullmatch(kind) is None
                or type(artifact_id) is not int or not 0 < artifact_id < 2**63):
            raise ValueError("patient_context_scan_snapshot_invalid")
        summaries.append({"kind": kind, "artifact_id": artifact_id})
    return {"version": SNAPSHOT_VERSION, "source_binding": value["source_binding"],
            "source_sig": value["source_sig"], "occurrence_sig": value["occurrence_sig"],
            "summary_sig": value["summary_sig"], "summary_chars": chars, "summaries": summaries,
            "body_chars": body_chars}


def referenced_artifacts_present(db, snapshot):
    """Whether every artifact a valid snapshot references still exists with its expected kind."""
    try:
        snapshot = valid_snapshot(snapshot)
    except (TypeError, ValueError):
        return False
    for entry in snapshot["summaries"]:
        label = entry["kind"]
        expected = ("attachment_extract_v1" if label.startswith("attachment_extract_")
                    else "semantic_summary" if label == "semantic_summary" else label)
        row = db.execute("SELECT kind FROM artifacts WHERE artifact_id=?",
                         (entry["artifact_id"],)).fetchone()
        if row is None or row[0] != expected:
            return False
    return True


def snapshot_units_complete(db, pid, source_key, snapshot):
    """Whether self-consistent stored units cover the snapshot input's whole body."""
    try:
        snapshot = valid_snapshot(snapshot)
    except (TypeError, ValueError):
        return False
    import patient_context_artifacts
    import patient_context_plan
    size = snapshot["body_chars"]
    if size <= 0:
        return False
    rows = db.execute(
        "SELECT content,meta FROM artifacts WHERE kind='patient_context_scan_chunk_v1' AND project_id=? AND "
        + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.invalidated'),0)=0 "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_sig') END=? "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') IS ? END",
        (pid, snapshot["source_sig"], source_key)).fetchall()
    units = {}
    for raw_content, raw_meta in rows:
        try:
            content, meta = strict_json(raw_content), strict_json(raw_meta)
            if not isinstance(content, dict) or not isinstance(meta, dict):
                continue
            occurrence = meta.get("source_occurrence")
            span = content.get("chunk_span")
            part, parts = content.get("part"), content.get("parts")
            provenance = meta.get("provenance")
            local_model = (None if meta.get("provider") else
                           provenance.get("model") if isinstance(provenance, dict) else None)
            if (meta.get("source_sig") != snapshot["source_sig"]
                    or not isinstance(occurrence, dict)
                    or patient_context_plan.source_digest(occurrence) != snapshot["occurrence_sig"]
                    or not isinstance(meta.get("contract"), dict) or not valid_hash(meta.get("unit_key"))
                    or type(part) is not int or type(parts) is not int or not 0 <= part < parts <= 64
                    or meta["unit_key"] != patient_context_plan.source_digest([
                        meta["source_sig"], span, meta["contract"],
                        meta.get("provider") or meta.get("route_provider"), local_model, occurrence])):
                continue
        except (TypeError, ValueError, KeyError, RecursionError, OverflowError):
            continue
        unit_key = meta["unit_key"]
        binding_sig = patient_context_plan.source_digest(patient_context_artifacts.backend_binding(meta))
        unit = units.setdefault(unit_key, {"binding": binding_sig,
                                           "span": span, "parts": parts, "shards": set(), "duplicate": False})
        if unit["span"] != span or unit["parts"] != parts or unit["binding"] != binding_sig:
            unit["duplicate"] = True
        elif part in unit["shards"]:
            unit["duplicate"] = True
        else:
            unit["shards"].add(part)
    spans_by_binding = {}
    for unit in units.values():
        if not unit["duplicate"] and unit["shards"] == set(range(unit["parts"])):
            spans_by_binding.setdefault(unit["binding"], []).append(unit["span"])
    return any(patient_context_plan.ranges_complete(spans, size) for spans in spans_by_binding.values())


def reservation_may_hold_paid_work(db, row):
    """Whether a reservation is not proven to have left no paid work with the provider."""
    from types import SimpleNamespace
    import cloud_request_guard
    import cloud_usage_record
    ledger = SimpleNamespace(db=db)
    if (cloud_request_guard._proven_unsent(ledger, row)
            or cloud_request_guard._proven_unpaid_rejection(ledger, row)):
        return False
    try:
        meta = strict_json(row["meta"])
    except (TypeError, ValueError, RecursionError, OverflowError):
        return True
    return not (isinstance(meta, dict) and cloud_usage_record._superseded_local_ended(db, meta, row))


def active_summary_artifact_ids(db, pid, source_key):
    """Artifact ids still needed by an unfinished scan snapshot, or None when that evidence is unreadable.

    A completed scan ends its snapshot's protection. Until then replacement writers must
    invalidate rather than destroy the referenced extraction rows, because the cloud
    reservation can restore the exact input only while those rows remain physically present."""
    unit_key = "scan:" + str(source_key)
    rows = db.execute(
        "SELECT artifact_id,kind,project_id,message_id,model,meta,created_at FROM artifacts "
        "WHERE kind='cloud_usage_reserve' AND project_id=? "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.unit_key') END=? "
        "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.route') END='patient_context'",
        (pid, unit_key)).fetchall()
    if not rows:
        return set()
    complete = db.execute(
        "SELECT meta FROM artifacts WHERE kind='patient_context_scan_v1' AND project_id=? AND "
        + current_meta_pred("meta", target=CURRENT_VERSION)
        + " AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.source_key') IS ? END "
        "AND COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.invalidated'),0)=0 "
        "AND CASE WHEN json_valid(content) THEN json_extract(content,'$.complete')=1 ELSE 0 END",
        (pid, source_key)).fetchall()
    complete_sigs = set()
    for raw, in complete:
        try:
            meta = strict_json(raw)
        except (TypeError, ValueError, RecursionError, OverflowError):
            return None
        if not isinstance(meta, dict):
            return None
        if valid_hash(meta.get("source_sig")):
            import patient_context_plan
            occurrence = meta.get("source_occurrence")
            occurrence_sig = (patient_context_plan.source_digest(occurrence)
                              if isinstance(occurrence, dict) else None)
            complete_sigs.add((meta["source_sig"], occurrence_sig))
    refs = set()
    for row in rows:
        if not reservation_may_hold_paid_work(db, row):
            continue
        try:
            meta = strict_json(row["meta"])
        except (TypeError, ValueError, RecursionError, OverflowError):
            return None
        if not isinstance(meta, dict) or "scan_snapshot" not in meta:
            continue
        try:
            snapshot = valid_snapshot(meta["scan_snapshot"])
        except (TypeError, ValueError):
            return None
        if ((snapshot["source_sig"], snapshot["occurrence_sig"]) not in complete_sigs
                and not snapshot_units_complete(db, pid, source_key, snapshot)):
            refs.update(entry["artifact_id"] for entry in snapshot["summaries"])
    return refs


def preserved_artifact_ids(db, pid, source_key, artifact_ids):
    """The subset of ``artifact_ids`` a replacement must invalidate rather than delete.

    Unreadable snapshot evidence preserves every candidate: retention is cheaper than
    destroying the only proof that a paid cloud input can still be reconstructed."""
    refs = active_summary_artifact_ids(db, pid, source_key)
    candidates = {value for value in artifact_ids if type(value) is int}
    return candidates if refs is None else candidates & refs


def invalidate_preserved_tx(db, kind, pid, mid, artifact_ids):
    """Invalidate preserved replacement rows of one message inside the caller's transaction."""
    if not db.in_transaction:
        raise ValueError("patient_context_scan_snapshot_transaction_required")
    ids = sorted(value for value in artifact_ids if type(value) is int)
    if not ids:
        return
    db.execute(
        "UPDATE artifacts SET meta=json_set(meta,'$.invalidated',json('true'),"
        "'$.invalidated_reason','scan_snapshot_hold') "
        "WHERE kind=? AND message_id=? AND (project_id IS NULL OR project_id=?) "
        "AND artifact_id IN (SELECT value FROM json_each(?))",
        (kind, mid, pid, json.dumps(ids)))
