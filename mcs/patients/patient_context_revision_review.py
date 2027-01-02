"""Review a single retained chat occurrence locally, off the current source and generation ledgers."""
import time

import chat_revision_evidence as evidence
import chat_revision_receipts as receipts
import inference_dependency_loss as dependency
from mcs_values import payload_hash, valid_hash
import patient_context_plan as plan
import patient_context_projection as projection
import patient_context_refresh_state as state


def available(db, pid):
    """Only opaque identities enter planning. Unavailable or expired originals remain blocking gaps."""
    return {payload_hash([pid, mid, digest, revision, binding])
            for mid, revision, digest, binding in evidence.pending(db, pid, now=time.time())}


def _contract(cfg):
    return payload_hash([receipts.KIND, state._contract(), state.local_llm.resolve(cfg)])


def _live_contract(cfg, expected):
    import extract_llm
    live = extract_llm.load_config()
    return (state.options(live)["enabled"] and state.options(cfg)["enabled"]
            and _contract(live) == expected == _contract(cfg))


def _ready_fronts(db, pid, cfg, dependencies, now):
    """Do not skip a held version to process a later one of the same message."""
    now = time.time() if now is None else now
    seen = set()
    for origin, gaps in dependencies.get("chat_reviews", ()):
        mid = origin["message_id"]
        if mid in seen:
            continue
        seen.add(mid)
        saved = evidence.read(db, pid, origin, now=now)
        if saved is None:
            continue
        progress = saved["progress"]
        if progress:
            if not valid_hash(progress.get("contract")):
                continue
            if progress["contract"] == _contract(cfg):
                if progress.get("next_try", 0) > now:
                    continue
                if progress.get("held"):
                    previous = progress.get("target_signature")
                    if (not valid_hash(previous) or not origin.get("review_targets")
                            or previous == dependency.target_signature(db, pid, origin["review_targets"])):
                        continue
        yield origin, gaps


def due(db, pid, cfg, dependencies, now):
    return next(_ready_fronts(db, pid, cfg, dependencies, now), None)


def held_sources(db, pid, cfg, dependencies):
    """Keep an incomplete message out of the current scan when its oldest review must wait."""
    pending = {origin["message_id"] for origin, _ in dependencies.get("chat_reviews", ())}
    if pending:
        pending.difference_update(origin["message_id"] for origin, _ in
                                  _ready_fronts(db, pid, cfg, dependencies, time.time()))
    return pending


def _source(record):
    source = record["source"]
    return {**source, "body_length": len(source["body_text"]), "source": "chat", "items": []}


def _checkpoint(source, saved, result):
    """Keep only a contiguous, quote-checked prefix, inside the expiring private record."""
    chunks, cursor, selected, _ = plan.scan_plan(source, saved)
    if selected is not saved or any(result.get("dropped", {}).values()) or result.get("detail_cut"):
        raise ValueError("patient_context_invalid_items")
    split = result.get("split", 0)
    previous = saved.get("facts", [])
    if split != saved.get("split", 0):
        finer = plan.split_scan(source, saved, cursor)
        if not finer or any(result.get(k) != v for k, v in finer.items()) or result.get("complete"):
            raise ValueError("patient_context_invalid_items")
        return {**finer, "facts": previous}
    start = sum(map(len, chunks[:cursor]))
    end = start + len(chunks[cursor])
    if (result.get("chunk_span") != [start, end] or result.get("chunks") != len(chunks)
            or result.get("cursor") != cursor + 1 or result.get("complete") is not (cursor + 1 == len(chunks))):
        raise ValueError("patient_context_invalid_items")
    facts = previous + result["facts"]
    if (plan.validated_source_facts(source, facts) != facts
            or any(f["evidence_span"][1] > start for f in previous)
            or any(not start <= f["evidence_span"][0] < f["evidence_span"][1] <= end for f in result["facts"])):
        raise ValueError("patient_context_invalid_items")
    return {"cursor": cursor + 1, "split": split, "facts": facts, "complete": result["complete"]}


def work(u, scan):
    """Use the regular local B admission and exact quote contract, with no cloud request or derived hint."""
    origin, _ = u.snapshot["_chat_review"]
    db = u.ledger.db
    if u.mode != "off" or u.provider is not None or db.in_transaction:
        return {"status": "deferred", "done": 0}
    record = evidence.read(db, u.pid, origin, now=time.time())
    if record is None:
        return {"status": "source_changed", "done": 0}
    u.review_contract = _contract(u.cfg)
    u.review_previous = record["progress"]
    saved = u.review_previous if u.review_previous.get("contract") == u.review_contract else {}
    u.review_base = saved
    source = _source(record)
    if saved.get("complete") is True:
        # Only a verified prefix that reached the end can be reused after a late target arrives.
        if plan.validated_source_facts(source, saved["facts"]) != saved["facts"]:
            raise ValueError("patient_context_invalid_items")
        u.result = saved
        return None

    def guard(_prompt=None):
        if (not u.current() or not u.local_admit() or not _live_contract(u.cfg, u.review_contract)
                or evidence.read(db, u.pid, origin, now=time.time()) != record):
            raise state.Deferred("patient_context_readiness_unverified")

    part = scan(u.cfg, source, dict(saved), u.workday_id, u.deadline, u.local_admit,
                local_guard=guard, comparison=True, before_send=guard)
    u.result = _checkpoint(source, saved, part)
    return None


def _wait(u, now):
    old = u.review_base
    reason = getattr(u, "scan_failure_reason", None) or u.failure or u.deferred_reason
    attempts = old.get("attempts", 0) + int(bool(u.failure))
    streak = old.get("streak", 0) + 1 if reason == old.get("reason") else 1
    delay = (86400 if attempts >= 5 else 300 * 2 ** attempts) if u.failure else min(10800, 60 * 2 ** min(streak - 1, 8))
    return {**old, "contract": u.review_contract, "reason": reason, "attempts": attempts, "streak": streak,
            "next_try": max(u.now, now) + delay, "held": bool(u.failure and streak >= 5)}


def _dependency_facts(facts, body):
    """Apply the same quoted event to both uses of a named drug or symptom, for invalidation only."""
    for fact in facts:
        checked = projection.with_temporal(fact, body)
        yield checked
        names = {d["key"] for d in fact.get("details", ())}
        if "drug_name" in names or fact["category"] == "medication_management":
            category = "medications"
        elif "symptom" in names:
            category = "symptoms"
        else:
            continue
        # The clinical rollup keys these separately from the category in the overview.
        # This transient view is never eligible for display or as a positive fact.
        clinical = {**fact, "category": category, "id": payload_hash([fact["id"], category])}
        yield projection.with_temporal(clinical, body)


def save_tx(u):
    """The ordinary patient lock and precommit guards have already rechecked live sources and selection."""
    db, pid = u.ledger.db, u.pid
    origin, gaps = u.snapshot["_chat_review"]
    now = time.time()
    record = evidence.read(db, pid, origin, now=now)
    if (record is None or not _live_contract(u.cfg, u.review_contract)
            or record["progress"] != u.review_previous):
        db.rollback()
        return {"status": "source_changed", "done": 0}
    barriers = None
    if u.failure or u.deferred_reason:
        progress = _wait(u, now)
    elif not u.result.get("complete"):
        progress = {**u.result, "contract": u.review_contract}
    else:
        body = record["source"]["body_text"]
        facts = list(_dependency_facts(u.result["facts"], body))
        barriers = dependency.review_barriers_tx(db, pid, origin, facts, body)
        progress = None
        if barriers is None:
            progress = {"contract": u.review_contract, "held": True, "reason": "chat_revision_target_unverified"}
            targets = origin.get("review_targets")
            if targets and any(ref["affirmed"] and ref["message_id"] in targets
                               for fact in facts for ref in fact["temporal"]["corrections"]):
                progress.update({key: u.result[key] for key in ("cursor", "split", "facts", "complete")})
                progress["target_signature"] = dependency.target_signature(db, pid, targets)
    if not evidence.update_tx(db, pid, origin, now=now, previous=u.review_previous, progress=progress):
        db.rollback()
        return {"status": "source_changed", "done": 0}
    if barriers is not None:
        dependency.commit_review_tx(db, pid, origin, gaps, barriers, u.review_contract)
    u.stats["revision_checked"] = int(barriers is not None)
    return None
