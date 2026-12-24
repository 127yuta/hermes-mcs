"""Extract one source into validated structured clinical data."""
import contextlib
import sqlite3
import functools
import json
import time
import cloud_profile_contract
import cloud_inference
import local_llm
import extract_validation
import extract_quality
from extract_evidence_checks import DROP_COUNTERS, LOSS_COUNTERS
from extraction_provenance import (
    provider_evidence as _provider_evidence,
    EvidenceLeaf as _EvidenceLeaf,
    EvidenceSplit as _EvidenceSplit,
    leaf_evidence as _leaf_evidence,
)
from clinical_chunking import plan_chunks
import extraction_medications
from mcs_util import HOME

import extract_llm_provider
from extract_llm_call_context import (
    _CALL_NOTES,
    wire_request,
)
from extract_llm_prompts import (
    _HINT_HEAD,
    _HINT_TAIL,
    _PROMPT_TAIL,
    _extract_prompt_context,
    _hint_block,
    _hint_coverage,
    _piece_reference,
    _prompt_head,
    _repair_followup,
    _repair_prompt,
    _response_has_required_fields,
    _target_head,
)
from extract_llm_proofs import (
    _chunk_span,
    _quality_record_consistent,
)
from extract_llm_provider import (
    _cloud_origin_for_checkpoint,
    _integrity_summary,
    _llm_call,
    _note_list,
    _resolved_llm,
    pin_target,
)
from extract_llm_source_contract import (
    _CHUNK_SIZE,
    _DEFERRED,
    _MIN_CALL_S,
    _MIN_REPAIR_S,
    _rule_hints,
)


def _piece_hints(piece, body, hints, posted_at):
    if piece == body and isinstance(hints, dict):
        return hints
    return _rule_hints({"body_text": piece, "posted_at": posted_at})


def _call_prompt(prompt, thead, piece, start, body, piece_hints,
                 medication_hints, *, private, reference=None):
    """Compose one piece's dispatch prompt — the single source both the
    engine call and the migration's financial guard must share."""
    hint = _hint_block(piece_hints, body=piece) if piece_hints else ""
    if reference is None:
        reference = _piece_reference(body, start, len(piece))
    scoped = prompt + reference + (_HINT_HEAD + hint + _HINT_TAIL if hint else "")
    scoped += extraction_medications.block(
        medication_hints, body, start, piece, private=private)
    return scoped + thead + piece + _PROMPT_TAIL


def first_request_prompt(body, *, context, hints, medication_hints, references,
                         feedback, posted_at, example_ids=None):
    """The exact first-call prompt of a single-piece local request.

    llm_extract resolves piece hints per piece; for the one-piece case the
    migration guards this is `hints` verbatim (or the rule fallback when
    absent), composed through the same _call_prompt the dispatch uses, so
    the guarded request and the sent request cannot diverge."""
    prompt, _ = _extract_prompt_context(context, references, feedback, example_ids=example_ids)
    piece_hints = _piece_hints(body, body, hints, posted_at)
    return _call_prompt(prompt, _target_head(posted_at), body, 0, body,
                        piece_hints, medication_hints, private=True)


def first_request_prompts(body, *, context, hints, medication_hints, references,
                          feedback, posted_at, chunk_size=_CHUNK_SIZE, example_ids=None):
    """The exact first-call prompts of a local request's root plan, one per piece.

    A one-piece body is first_request_prompt itself; a longer body composes
    each root piece the way llm_extract dispatches it (piece offset, the
    piece's own rule hints), so the migration guards every request it sends."""
    pieces = plan_chunks(body, chunk_size)
    if len(pieces) <= 1:
        return [first_request_prompt(body, context=context, hints=hints,
                                     medication_hints=medication_hints, references=references,
                                     feedback=feedback, posted_at=posted_at, example_ids=example_ids)]
    prompt, _ = _extract_prompt_context(context, references, feedback, example_ids=example_ids)
    thead = _target_head(posted_at)
    prompts, start = [], 0
    for piece in pieces:
        piece_hints = _piece_hints(piece, body, hints, posted_at)
        prompts.append(_call_prompt(prompt, thead, piece, start, body, piece_hints,
                                    medication_hints, private=True))
        start += len(piece)
    return prompts


def _checkpoint_result(leaf):
    """Compare the same extracted fields at resume admission and during replay."""
    return {k: value for k, value in leaf.items()
            if k not in ("_quality_result", "_provider_leaf",
                         "_resume_refused", "_resume_promote_conflict")}


def _resume_promotion_refusal(saved, *, body, chunk_size, splits, hints,
                              posted_at):
    """First plain leaf whose hint coverage would promote it under a
    refused resume basis; None when no promote candidate stays unresolved.

    Shared by the engine preflight and the runner's pre/post-claim
    admission so a known mismatch stops before claim, provider creation
    or any checkpoint write rather than only inside extraction."""
    for key, leaf in saved.items():
        if not isinstance(leaf, dict) or not leaf.get("_resume_promote_conflict"):
            continue
        found = _chunk_span(body, chunk_size, key, splits)
        if found is None:
            continue
        piece, _start = found
        piece_hints = _piece_hints(piece, body, hints, posted_at)
        result = _checkpoint_result(leaf)
        if _hint_coverage(result, piece_hints, piece)["state"] == "unresolved":
            return leaf["_resume_promote_conflict"]
    return None


def _piece_plan(parts, saved, splits, *, parent=None, start=0, remaining=0):
    """Yield each span with the mandatory first calls still due after it.

    Only the active subtree can acquire new splits. Count each later sibling's
    existing layout once, including saved candidates that need no first call.
    A repair may spend only the time left after this reserve.
    """
    def mandatory_calls(key, piece):
        if key in saved:
            return 0
        if key not in splits:
            return 1
        return sum(mandatory_calls(f"{key}:{i}", part)
                   for i, part in enumerate(plan_chunks(piece, splits[key])))

    def part_key(index):
        return index if parent is None else f"{parent}:{index}"

    reserves = [remaining] * len(parts)
    for i in range(len(parts) - 1, 0, -1):
        reserves[i - 1] = reserves[i] + mandatory_calls(part_key(i), parts[i])
    for i, part in enumerate(parts):
        yield part_key(i), part, start, reserves[i]
        start += len(part)


def _repair_plan(chunks, saved, splits, first):
    """Rotate only a fully checkpointed layout, preserving first-call reserves otherwise."""
    roots = list(_piece_plan(chunks, saved, splits))
    if type(first) not in (int, str):
        return roots
    target = saved.get(first)
    if not isinstance(target, dict) or target.get("_quality_status") != "pending":
        return roots

    leaves = []

    def collect(plan):
        for span in plan:
            key, piece, start, remaining = span
            if key in splits:
                parts = plan_chunks(piece, splits[key])
                if key in saved or len(parts) < 2 or "".join(parts) != piece:
                    return False
                if not collect(_piece_plan(parts, saved, splits, parent=key,
                                           start=start, remaining=remaining)):
                    return False
            elif isinstance(saved.get(key), dict):
                leaves.append(span)
            else:
                return False
        return True

    if collect(roots):
        for index, span in enumerate(leaves):
            if span[0] == first:
                return leaves[index:] + leaves[:index]
    return roots


def _leaf_parts(value):
    evidence = _leaf_evidence(value)
    if evidence is None:
        return None
    return evidence["providers"] + ([] if evidence["complete"] else [None])


def _with_leaf(value, providers, origin=None, origin_id=None, repair=None):
    if providers is None:
        return value
    leaf = _EvidenceLeaf(value, _provider_evidence(
        providers, bool(providers) and all(providers)))
    leaf.quality_origin = origin
    leaf.quality_origin_id = origin_id
    if repair is not None:
        leaf.repair_proof = repair
    return leaf


def _replay_record(result, record, piece_hints, piece):
    """Return a terminal record, None for a repairable gap, or refuse an inconsistent replay."""
    expected = _hint_coverage(result, piece_hints, piece)
    if not isinstance(record, dict):
        return None if expected["state"] == "unresolved" else expected
    if record.get("state") == "hint_gaps_resolved" and any(result.get(field) for field in LOSS_COUNTERS):
        record = {**record, "state": "unresolved"}
    # Terminal history cannot prove an unused repair. Only an explicitly
    # pending candidate may enter the repair path after a recorded attempt.
    return record if _quality_record_consistent(record, expected) else _DEFERRED


def _needs_split(notes, begin):
    """A new output limit, context rejection or malformed completion permits a smaller retry."""
    if len(notes) <= begin:
        return False
    final = notes[-1]
    reason = final.get("finish_reason")
    return (reason == "length" or final.get("rejection") == "context_overflow"
            or (final.get("status") == 200 and reason == "stop"))


def _failed_reservations(*reservations):
    return [res for res in reservations if isinstance(res, dict)]


def _repair_scope(head, prompt, answer, issues, piece_prior, slot):
    """Continue a local request on its slot with the exact first exchange."""
    return wire_request(
        system=head,
        history=[
            {"role": "user", "content": prompt.removeprefix(head)},
            {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)},
        ],
        user_prompt=_repair_followup(issues, protected_prior=piece_prior or None),
        slot=slot)


def _repair_issues(drops, candidate, completeness, protected_loss, thin):
    """Build feedback for the one permitted follow-up."""
    issues = extract_quality.repair_issues(drops, candidate)
    issues.extend(completeness)
    if protected_loss:
        issues.append("保存済みの保護対象にある主体・否定・状態が欠落しています。対象本文の根拠を再確認してください")
    if thin:
        issues.append(
            "本文の情報量に対し抽出項目が少なすぎます — 対象本文を"
            "再読し、症状・薬剤・依頼・バイタル・検査・今後の予定を"
            "全て抽出してください")
    return issues


def _distinct_repair_profile(provider):
    """Return None when unavailable. A pinned unit always uses its own contract."""
    base_selection = getattr(provider, "selection", None)
    profile_cfg = getattr(provider, "_profile_cfg", None)
    unit_pin = getattr(provider, "pin", None)
    if base_selection is None or profile_cfg is None:
        return False
    if unit_pin is not None:
        selected = cloud_profile_contract.resolve_contract(
            profile_cfg, unit_pin, route="reextract", purpose="quality_repair",
            root=HOME, wait=False).selection
    else:
        selected, errors = cloud_profile_contract.resolve_runtime_profile(
            profile_cfg, route="reextract", purpose="quality_repair",
            root=HOME, fallback_on_ordered_block=True)
        if errors:
            return None
    return None if selected is None else dict(selected) != dict(base_selection)


def _checkpoint_response(response, **bindings):
    """Bind a cloud answer to its settled reservation, or decline to use the evidence."""
    try:
        client, prompt, text, finish = response
        proof = _cloud_origin_for_checkpoint(client, prompt, text, finish_reason=finish)
        return {**proof, **bindings} if bindings else proof
    except (ValueError, TypeError, KeyError, cloud_inference.CloudFallback, sqlite3.Error):
        return None


def _repair_budget_spent(deadline):
    return deadline is not None and deadline - time.monotonic() < _MIN_REPAIR_S


def _repair_proof(started_id, response, piece_prior, protected_prior_ref):
    """Use the same evidence for a repair that replaces a leaf or requires a split."""
    proof = _checkpoint_response(response)
    if proof is None:
        return None
    if not piece_prior:
        return {"version": 1, "started_artifact_id": started_id, "response": proof}
    if protected_prior_ref is None:
        return None
    return {"version": 2, "started_artifact_id": started_id,
            "response": proof, "protected_prior_ref": protected_prior_ref}


def llm_extract(body: str, *, context: str | None = None,
                hints: dict | None = None,
                deadline: float | None = None,
                meta_out: dict | None = None,
                posted_at: str | None = None,
                chunks_in: dict | None = None,
                chunks_out: dict | None = None,
                feedback: list | None = None,
                on_chunk=None, on_chunk_replay=None,
                vital_policy: dict | None = None,
                chunk_size: int | None = None, on_split=None, splits_in: dict | None = None,
                references: dict | None = None, provider=None, quality_qc_src=None,
                medication_hints=None, medication_guard=None, request_guard=None,
                protected_prior=None, protected_prior_ref=None, resume_refused=None,
                example_ids=None, local_repair_first=None) -> dict | None | object:
    """One message -> validated structured dict, None on failure, or
    _DEFERRED when `deadline` (time.monotonic()) ran out mid-chunk.
    Other safe deferrals, including source/currentness, provider and checkpoint
    refusals, also yield _DEFERRED without a completed result.

    `context` is an optional thread-context block (already formatted);
    it is reference-only and never becomes evidence. `hints` is the
    deterministic rule-parser output for the SAME body — injected as
    confirmable candidates so the v3 pass folds the v1/v2 (rules) work
    into one call instead of a second pipeline. `feedback` carries Jev
    QC findings on the current extraction — unsupported items to drop
    or re-anchor, applied as a one-shot repair steer.
    `example_ids` is the frame's optional few-shot selection (None keeps
    every example).

    Long bodies are covered in full via plan_chunks; each piece's output
    validates against the piece first and then the WHOLE body so evidence
    stays anchored to the real source, then merges deterministically.
    Actual output length stops, server context-overflow rejections and malformed
    completions halve the source-bound layout and checkpoint it;
    completed smaller chunks remain reusable across a later interruption.
    A failed chunk fails the WHOLE message (returns None) — a partial
    artifact would gate re-extraction permanently while looking
    complete, which is exactly the silent-coverage-loss failure mode
    the error+backoff path exists to avoid."""
    call = _llm_call if provider is None else functools.partial(_llm_call, provider=provider)
    has_ctx = bool(context)   # thread and/or summary: lift guard on
    head = _prompt_head(example_ids)
    prompt, context = _extract_prompt_context(context, references, feedback, example_ids=example_ids)
    thead = _target_head(posted_at)
    notes = _note_list()
    notes.clear()

    def bump(key, n=1):
        if meta_out is not None:
            meta_out[key] = meta_out.get(key, 0) + n
    chunk_size = _CHUNK_SIZE if chunk_size is None else chunk_size
    if type(chunk_size) is not int or not 1 <= chunk_size <= _CHUNK_SIZE:
        raise ValueError("extract_chunk_size_invalid")

    protected_prior = extract_quality.protected_assertions(protected_prior, body)
    saved = chunks_in or {}
    splits = dict(splits_in or {})
    sizes = []
    pending_quality = set()
    accepted_providers = []

    def evidenced_call(*args, provider_override=None, **kwargs):
        # A rejected dispatch cannot inherit an earlier provider marker.
        _CALL_NOTES.provider_response = None
        _CALL_NOTES.cloud_response = None
        _CALL_NOTES.last_answered_reservation = None
        _CALL_NOTES.defer_reason = None
        if (medication_hints is not None
                and provider is None and provider_override is None
                and (medication_guard is None or not medication_guard())):
            _CALL_NOTES.defer_reason = "currentness_unverified"
            return _DEFERRED, None
        if request_guard is not None:
            # The migration entry binds its financial guard to this exact
            # prompt (first piece calls and repairs alike): a hold verdict
            # defers before any local dispatch.
            held = request_guard(args[0], kind=kwargs.get("kind", "first"))
            if held is not None:
                _CALL_NOTES.defer_reason = held
                return _DEFERRED, None
        active_call = call if provider_override is None else functools.partial(_llm_call, provider=provider_override)
        previous = getattr(_CALL_NOTES, "medication_guard", None)
        previous_changed = getattr(_CALL_NOTES, "medication_source_changed", False)
        _CALL_NOTES.medication_source_changed = False
        _CALL_NOTES.medication_guard = (medication_guard if provider is None and provider_override is None
            and medication_hints is not None else None)
        try:
            route = "extract.repair" if kwargs.get("kind") == "repair" else "extract"
            with local_llm.call_route(route, inherit=True):
                result = active_call(*args, **kwargs)
        finally:
            _CALL_NOTES.medication_guard = previous
            _CALL_NOTES.medication_source_changed = previous_changed
        return result, getattr(_CALL_NOTES, "provider_response", None)

    if meta_out is not None:
        meta_out["completeness"] = {}
        meta_out.pop("completeness_chunks", None)
        meta_out.pop("_local_rejected_pair", None)

    def children(key, piece, start, remaining):
        parts = plan_chunks(piece, splits[key])
        if len(parts) < 2 or "".join(parts) != piece:
            return None
        out = []
        for child in _piece_plan(parts, saved, splits, parent=key, start=start, remaining=remaining):
            result = infer_piece(*child)
            if result is None or result is _DEFERRED:
                return result
            out.extend(result)
        return out

    def split_piece(key, piece, start, remaining, repair=None, failed_reservations=()):
        if len(piece) <= 1:
            if meta_out is not None:
                meta_out.update(
                    failed_chunk=str(key),
                    failure_reason="split_exhausted",
                    _failed_reservations=_failed_reservations(*failed_reservations),
                )
            return None
        smaller = max(1, len(piece) // 2)
        if repair is not None:
            smaller = _EvidenceSplit(smaller, repair)
        splits[key] = int(smaller)
        bump("length_resplits")
        if on_split is not None:
            if on_split(key, smaller) is False:
                _CALL_NOTES.defer_reason = "checkpoint_unverified"
                return _DEFERRED
        if meta_out is not None:
            meta_out.get("completeness", {}).pop(str(key), None)
        pending_quality.discard(key)
        result = children(key, piece, start, remaining)
        if result is None and meta_out is not None and "_failed_reservations" not in meta_out:
            meta_out["_failed_reservations"] = _failed_reservations(*failed_reservations)
        return result

    def hold_quality():
        _CALL_NOTES.defer_reason = "quality_checkpoint_unverified"
        if meta_out is not None:
            meta_out.update(failure_reason="quality_checkpoint_unverified", _quality_hold=True)
        return _DEFERRED

    def validate_candidate(document, piece, start, piece_context, *, drops=None, cached=None):
        if document is None or (cached is None and not _response_has_required_fields(document)):
            return None
        value = extract_validation.validate_piece(
            document, piece, body, drops, piece_context, references, source_offset=start)
        if value is None:
            return None
        if cached is not None:
            # Revalidating a checkpoint cannot erase a previous validation loss.
            for counter in DROP_COUNTERS:
                if type(cached.get(counter)) is int and cached[counter] >= 0:
                    value[counter] = max(value.get(counter, 0), cached[counter])
        if not context:
            # Discard guessed replies before comparing protected assertions.
            value.pop("reply", None)
        return value

    def infer_piece(key, piece, start, remaining):
        if deadline is not None and time.monotonic() > deadline:
            _CALL_NOTES.defer_reason = "deadline"
            return _DEFERRED
        cached = saved.get(key)
        origin = getattr(cached, "quality_origin", None)
        origin_id = getattr(cached, "quality_origin_id", None)
        if key in saved:
            bump("checkpoint_reuses")
        quality_status = cached.get("_quality_status") if isinstance(cached, dict) else None
        piece_hints = _piece_hints(piece, body, hints, posted_at)
        if key in saved and quality_status is None:
            result = _checkpoint_result(cached)
            stored = cached.get("_quality_result")
            record = _replay_record(result, stored, piece_hints, piece)
            if record is _DEFERRED:
                return hold_quality()
            if record is not None:
                sizes.append(len(piece))
                return finish_piece(key, result, record, replayed=record is stored,
                                    providers=_leaf_parts(cached))
            quality_status = "pending"  # paid first candidate, repair newly checked gaps
        if key in splits:
            return children(key, piece, start, remaining)
        sizes.append(len(piece))
        reference = _piece_reference(body, start, len(piece))
        piece_context = has_ctx or bool(reference)
        call_start = len(notes)
        first_answered = None
        repair_answered = None
        piece_slot = extract_llm_provider._choose_slot() if provider is None else None
        first_prompt = _call_prompt(prompt, thead, piece, start, body, piece_hints,
                                    medication_hints, private=provider is None, reference=reference)
        if quality_status:
            document = {k: value for k, value in cached.items()
                        if k not in ("_quality_status", "_provider_leaf")}
            piece_providers = _leaf_parts(cached) or [None]
            first_response = None
        else:
            first_scope = (wire_request(system=head, slot=piece_slot)
                           if provider is None else contextlib.nullcontext())
            with first_scope:
                document, first_provider = evidenced_call(first_prompt, deadline=deadline, need_s=_MIN_CALL_S)
            first_answered = getattr(_CALL_NOTES, "last_answered_reservation", None)
            first_response = getattr(_CALL_NOTES, "cloud_response", None)
            piece_providers = [first_provider] if isinstance(document, dict) else []
        if deadline is not None and time.monotonic() > deadline:
            # A dispatched failure still consumes its attempt after the deadline.
            if document is None:
                if meta_out is not None:
                    meta_out["_failed_reservations"] = _failed_reservations(first_answered)
                return None
            _CALL_NOTES.defer_reason = "deadline"
            return _DEFERRED
        if document is _DEFERRED:
            return _DEFERRED
        if document is None and _needs_split(notes, call_start):
            return split_piece(key, piece, start, remaining, failed_reservations=(first_answered,))
        drops: dict = {}
        candidate = validate_candidate(document, piece, start, piece_context, drops=drops,
                                       cached=cached if quality_status else None)
        # A small piece can legitimately be sparse. Only ask for more
        # details if the model saw the entire message.
        thin = piece == body and extract_quality.is_thin(candidate, body)
        completeness = extract_quality.completeness_issues(candidate, piece_hints, piece)
        piece_prior = extract_quality.protected_assertions(protected_prior, piece)
        protected_loss = extract_quality.protected_lost(piece_prior, candidate, body) if piece_prior else {}
        quality_repair_needed = bool(completeness or protected_loss)
        # An unconfirmed attribute alone stays unverified; a re-ask cannot fix it.
        has_rejected_fields = extract_quality.repair_drops(drops)

        needs_repair = candidate is None or has_rejected_fields or thin or quality_repair_needed
        if not quality_status and any(
                note.get('finish_reason') == 'stop' and note.get('reused_response') is not True
                for note in notes[call_start:]):
            bump('first_pass_evaluated_chunks')
            bump('first_pass_accepted_chunks', int(not needs_repair))

        def quality_note(state):
            record = _hint_coverage(candidate, piece_hints, piece, state=state)
            if meta_out is not None:
                meta_out.setdefault("completeness", {})[str(key)] = record
            return record

        def finish(record, repair=None):
            if candidate is not None:
                return finish_piece(key, candidate, record, providers=piece_providers, repair=repair)
            if meta_out is not None:
                meta_out.update(failed_chunk=str(key),
                                failure_reason="response_or_transport" if document is None else "validation",
                                _failed_reservations=_failed_reservations(first_answered, repair_answered))
            return None

        record = quality_note("dispatch_unknown" if quality_status == "started" or not isinstance(piece_hints, dict)
                              else "pending" if completeness else "hint_gaps_resolved")
        if document is None or quality_status == "started":
            return finish(record)
        # Attribute uncertainty remains observable even when it warrants no second call.
        if meta_out is not None and (needs_repair or (not quality_status and drops.get("attr"))):
            extract_quality.record_validation_issues(meta_out, drops, invalid=candidate is None,
                                                     missing=len(completeness), thin=thin)
        if not needs_repair:
            return finish(record)

        issues = _repair_issues(drops, candidate, completeness, protected_loss, thin)
        repair_deadline = deadline - remaining * _MIN_CALL_S if deadline is not None else None

        def checkpoint(status):
            return _with_leaf({**candidate, "_quality_status": status}, piece_providers,
                              origin=origin, origin_id=origin_id)

        def finish_without_budget():
            # A paid, pending final candidate may close with a skipped repair.
            # Leave all other quality gaps pending for the next run.
            saved_record = record
            if quality_status == "pending" and not remaining:
                saved_record = quality_note("skipped_budget")
            else:
                pending_quality.add(key)
            return finish_piece(key, candidate, saved_record,
                                pending=key in pending_quality, providers=piece_providers,
                                origin=origin, origin_id=origin_id)

        checkpoint_quality = quality_repair_needed and candidate is not None
        if checkpoint_quality:
            if (origin is None and on_chunk is not None and first_response is not None
                    and (not feedback or quality_qc_src is not None)):
                origin = _checkpoint_response(first_response, qc_src=quality_qc_src)
            pending = checkpoint("pending")
            if chunks_out is not None:
                chunks_out[key] = pending
            if on_chunk is not None:
                if on_chunk(key, pending) is False:
                    _CALL_NOTES.defer_reason = "checkpoint_unverified"
                    return _DEFERRED
                origin_id = (pending.quality_origin_id or pending.quality_started_id) if origin is not None else None
            if _repair_budget_spent(repair_deadline):
                return finish_without_budget()
        if not issues:
            return finish(record)
        in_time = repair_deadline is None or time.monotonic() < repair_deadline
        if not in_time:
            return finish(quality_note("skipped_budget"))

        repair_client = None
        started_id = None
        if checkpoint_quality and on_chunk is not None and (not piece_prior or protected_prior_ref is not None):
            distinct_profile = _distinct_repair_profile(provider)
            if distinct_profile is None or (distinct_profile and (origin is None or origin_id is None)):
                _CALL_NOTES.defer_reason = "repair_unavailable"
                return _DEFERRED
            started = checkpoint("started")
            started.quality_prior_kind = "cached" if quality_status else "raw"
            accepted = on_chunk(key, started)
            if accepted is False or _repair_budget_spent(repair_deadline):
                # Only an unsent start can be released. The save itself may have
                # consumed the reserve or committed before reporting failure.
                on_chunk(key, checkpoint("pending"))
                if accepted is False:
                    _CALL_NOTES.defer_reason = "checkpoint_unverified"
                    return _DEFERRED
                return finish_without_budget()
            if distinct_profile:
                started_id = started.quality_started_id
                if type(started_id) is not int:
                    _CALL_NOTES.defer_reason = "repair_unavailable"
                    return _DEFERRED
                repair_client = provider.spawn_quality_repair()

        repair_start = len(notes)
        local = provider is None and repair_client is None
        medication_reference = extraction_medications.block(medication_hints, body, start, piece, private=local)
        repair_prompt = _repair_prompt(
            posted_at, issues, document, piece_hints, reference, medication_reference, body=piece,
            **({"protected_prior": piece_prior} if piece_prior else {})) + piece + _PROMPT_TAIL
        scope = (_repair_scope(head, first_prompt, document, issues, piece_prior, piece_slot)
                 if local else contextlib.nullcontext())
        try:
            with scope:
                repair_document, repair_provider = evidenced_call(
                    repair_prompt, deadline=repair_deadline, need_s=_MIN_REPAIR_S,
                    kind="repair", provider_override=repair_client)
        except cloud_inference.CloudFallback as err:
            if candidate is None and isinstance(first_answered, dict):
                existing = getattr(err, "failed_reservations", None)
                err.failed_reservations = [first_answered, *(existing if isinstance(existing, list) else [])]
            raise
        repair_answered = getattr(_CALL_NOTES, "last_answered_reservation", None)
        repair_response = getattr(_CALL_NOTES, "cloud_response", None)
        bump("repairs")
        if repair_deadline is not None and time.monotonic() > repair_deadline:
            _CALL_NOTES.defer_reason = "deadline"
            repair_document = _DEFERRED
        if repair_document is _DEFERRED and candidate is None:
            return _DEFERRED

        split = repair_document is None and _needs_split(notes, repair_start)
        improved = False
        replacement = None
        if repair_document is not None and repair_document is not _DEFERRED:
            replacement = validate_candidate(repair_document, piece, start, piece_context)
            # Only a whole-body call can be compared against all message hints.
            whole_hints = piece_hints if piece == body else None
            improved = (extract_quality.quality_improves(replacement, candidate, body, whole_hints)
                        if quality_repair_needed else extract_quality.improves(replacement, candidate))
            if improved and piece_prior and extract_quality.protected_lost(piece_prior, replacement, body):
                improved = False

        proof = None
        if started_id is not None and (split or improved):
            proof = _repair_proof(started_id, repair_response, piece_prior, protected_prior_ref)
            if proof is None:
                _CALL_NOTES.defer_reason = "repair_unavailable"
                return _DEFERRED
        if split:
            failed = (first_answered, repair_answered) if candidate is None else (repair_answered,)
            return split_piece(key, piece, start, remaining, repair=proof, failed_reservations=failed)
        if improved:
            candidate = replacement
            piece_providers.append(repair_provider)
            bump("repair_wins")
        elif (meta_out is not None and candidate is None and replacement is None
                and local and not quality_status and piece_providers == ["local"] and repair_provider == "local"
                and _response_has_required_fields(document) and _response_has_required_fields(repair_document)):
            # Both local answers arrived and failed validation. Neither is a candidate we can
            # checkpoint. Distinguish this from a missing reply or an interrupted follow-up.
            meta_out["_local_rejected_pair"] = "page" if piece == body else "piece"
        if repair_document is None or repair_document is _DEFERRED:
            state = "dispatch_unknown"
        elif replacement is None or extract_quality.completeness_issues(candidate, piece_hints, piece):
            state = "unresolved"
        else:
            state = "hint_gaps_resolved"
        return finish(quality_note(state), proof)

    def finish_piece(key, candidate, quality_record, *, pending=False, replayed=False,
                     providers=None, origin=None, origin_id=None, repair=None):
        accepted_providers.extend(providers if providers else [None])
        if meta_out is not None:
            meta_out.setdefault("completeness", {})[str(key)] = quality_record
        checkpoint = {**candidate, "_quality_status": "pending"} if pending else (
            {**candidate, "_quality_result": quality_record} if quality_record is not None else candidate)
        checkpoint = _with_leaf(checkpoint, providers, origin=origin, origin_id=origin_id, repair=repair)
        if chunks_out is not None:
            chunks_out[key] = checkpoint
        callback = on_chunk_replay if replayed and on_chunk_replay is not None else on_chunk
        if callback is not None:
            accepted = callback(key, checkpoint)
            if accepted is False:
                _CALL_NOTES.defer_reason = "checkpoint_unverified"
                if meta_out is not None:
                    meta_out["_quality_hold"] = True
                return _DEFERRED
        return [candidate]

    def _resume_preflight_refusal():
        """Job-wide live-resume admission before the first side effect.

        A refused pending/started leaf or a plain leaf whose hint coverage
        would promote it under an unproven/conflicting basis stops the whole
        job — earlier chunks must not dispatch ahead of a later refusal."""
        for leaf in saved.values():
            if isinstance(leaf, dict) and leaf.get("_resume_refused"):
                return leaf["_resume_refused"]
        return _resume_promotion_refusal(
            saved, body=body, chunk_size=chunk_size, splits=splits,
            hints=hints, posted_at=posted_at)

    resume_refusal = _resume_preflight_refusal()
    if resume_refused is True or resume_refusal is not None:
        return hold_quality()

    with pin_target(_resolved_llm()):
        groups = []
        chunks = plan_chunks(body, chunk_size)
        plan = (_repair_plan(chunks, saved, splits, local_repair_first)
                if provider is None and local_repair_first is not None
                else _piece_plan(chunks, saved, splits))
        for i, piece, offset, remaining in plan:
            result = infer_piece(i, piece, offset, remaining)
            if result is None or result is _DEFERRED:
                if meta_out is not None:
                    meta_out.update(_integrity_summary(notes))
                    meta_out["chunk_size"] = min(sizes) if sizes else chunk_size
                    meta_out.setdefault("failed_chunk", str(i))
                    meta_out.setdefault("failure_reason", "deferred" if result is _DEFERRED else "inference")
                return result
            groups.append((offset, result))
        groups.sort(key=lambda group: group[0])
        outs = [item for _, group in groups for item in group]
        if not outs:
            if meta_out is not None:
                meta_out.setdefault("_failed_reservations", [])
            return None
        if pending_quality:
            _CALL_NOTES.defer_reason = "deadline"
            return _DEFERRED
        out = outs[0] if len(outs) == 1 else extract_validation.merge(outs)
        if vital_policy:
            extract_validation.apply_vital_policy(out, body, vital_policy)
        if not context:
            out.pop("reply", None)
        if len(outs) > 1:
            out["_chunks_total"] = len(outs)
        if meta_out is not None:
            meta_out.update(_integrity_summary(notes))
            meta_out["_provider_evidence"] = _provider_evidence(
                accepted_providers, bool(accepted_providers) and all(accepted_providers))
            meta_out["chunk_size"] = min(sizes) if sizes else chunk_size
            meta_out["completeness_chunks"] = len(outs)
            if extract_quality.is_thin(out, body):
                meta_out["thin"] = True
        return out
