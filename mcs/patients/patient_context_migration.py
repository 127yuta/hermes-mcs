"""Version a publication separately from the model, the evidence and the QA contracts.

The live overview and the existing patient's progress are the only inputs to
scheduling. An archived row is never a source or an authorization to publish.
"""
import math

METHOD = "pc154.r1"
RETRY = "publication_migration"
BINDING = "publication_binding"
STAGES = ("pending", "running", "waiting", "current", "unverified", "unpublished")
OPERATIONS = ("reproject", "regenerate")
_WAIT_REASONS = ("processing", "generation_unverified", "readiness_unverified", "migration_evidence_lost",
                 "invalid_response", "incomplete_response", "invalid_items", "endpoint_unavailable",
                 "endpoint_unsent", "turn_busy", "admission_deferred", "local_capacity", "length_stop")
_DISCOVERY = ("found_at", "found_workday_id", "found_night_id", "discovery")
_DERIVED = ("temporal", "view_bucket", "relations")


class EvidenceLost(Exception):
    """The transfer cannot account for evidence in the previous publication."""


def empty_counts():
    """One stage per active publication. The operations are subsets of current, not extra patients."""
    return dict.fromkeys((*STAGES, *OPERATIONS), 0)


def recorded_counts(value, patients):
    """Old counts omit migration entirely. Never infer zero from a missing or partial observation."""
    if (not isinstance(value, dict) or value.keys() != empty_counts().keys()
            or any(type(v) is not int or v < 0 for v in value.values())
            or sum(value[k] for k in STAGES) > patients
            or sum(value[k] for k in OPERATIONS) > value["current"]):
        return None
    return value


def binding(pid, snapshot, previous_id, now):
    """Attach the source versions to this publication, leaving inference dates and receipts intact."""
    return {"method": METHOD, "project_id": pid, "karte_id": snapshot["scope"].get("karte_id"),
            "previous_id": previous_id, "published_at": now, "summary_contract": snapshot["summary_contract"],
            "sources": [list(entry) for entry in snapshot["_signed"]]}


def phase(doc, meta, progress, *, now, previous_id=None):
    """Recognize the checked v1 shape as well as a known prior publication method.

    An unrecognized version is neither an instruction to downgrade nor proof of a migration.
    A paused attempt is local to one publication, input and target method.
    """
    if meta.get("published") is not True or meta.get("invalidated"):
        return {"state": "unpublished"}
    marker = meta.get(BINDING)
    if BINDING in meta:
        method = marker.get("method") if isinstance(marker, dict) else None
        if method == METHOD:
            operation = marker.get("operation")
            return ({"state": "current", "operation": operation} if operation in OPERATIONS
                    else {"state": "current"})
        if method != "pc154.r0":
            return {"state": "unverified"}
    if (meta.get("summary_checked") is not True or type(doc.get("version")) is not int
            or doc["version"] != 1 or not isinstance(doc.get("facts"), list)
            or not isinstance(meta.get("contract"), dict) or not meta.get("provenance")
            or not meta.get("source_sig") or doc.get("source_sig") != meta["source_sig"]
            or not (meta.get("scan_facts_sig") or meta.get("scan_sig"))):
        return {"state": "unverified"}
    retry = progress.get(RETRY)
    if (isinstance(retry, dict) and retry.get("target") == METHOD
            and retry.get("source_sig") == meta["source_sig"]
            and (previous_id is None or type(retry.get("previous_id")) is int and previous_id == retry["previous_id"])):
        until = retry.get("next_try")
        if type(until) not in (int, float) or not 0 <= until < 253402268400 or not math.isfinite(until):
            return {"state": "unverified"}
        if until > now:
            reason = retry.get("reason")
            return {"state": "running" if reason == "processing" else "waiting",
                    "reason": reason if reason in _WAIT_REASONS else "retry_scheduled", "next_try": until}
    return {"state": "pending"}


def retry(plan, reason, next_try, *, attempts=0):
    """A failed migration never sets the ordinary publication's failure flag."""
    return {"target": METHOD, "previous_id": plan["previous_id"], "source_sig": plan["previous_sig"],
            "input_key": plan["input_key"], "reason": reason, "next_try": next_try, "attempts": attempts}


def projected_facts(previous, current):
    """Rebind every retained fact to a freshly verified original. Only projection may change.

    The old discovery time is bookkeeping, not new clinical input. Never replace
    a missing fact with another source's identical quote.
    """
    by_id = {fact["id"]: fact for fact in current}
    projected = []
    for saved in previous:
        fact = by_id.get(saved["id"])
        if fact is None or _evidence(fact) != _evidence(saved):
            raise EvidenceLost
        projected.append({**{k: v for k, v in fact.items() if k not in _DISCOVERY},
                          **{k: saved[k] for k in _DISCOVERY if k in saved}})
    return projected


def _evidence(fact):
    return {k: v for k, v in fact.items() if k not in _DISCOVERY and k not in _DERIVED}


def retains_citations(previous, candidate):
    """A new selection on the same originals may add citations, but cannot silently drop any."""
    return {s["fact_ids"][0] for s in previous} <= {s["fact_ids"][0] for s in candidate}
