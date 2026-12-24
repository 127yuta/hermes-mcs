"""Read verified extraction completion and bounded per-message progress."""
import json
import sqlite3
import cloud_inference
import provider_registry
import inference_version as inference
import extract_validation
import extract_quality
from extract_evidence_checks import DROP_COUNTERS
from extraction_provenance import (
    provider_strict_dict as _provider_strict_dict,
    provider_result_hash as _provider_result_hash,
    internal_proof_hash as _internal_proof_hash,
    prior_provider_evidence as _prior_provider_evidence,
)
from clinical_chunking import PLAN_VERSION, plan_chunks
import inference_dependency_loss
import mcs_util
import extraction_context
import extract_llm_historical
from mcs_queries import json_or_null
from mcs_util import loads_dict

from extract_llm_context import (
    _chunk_context,
    _frame_meta,
    _frame_references_current,
    _frame_refs,
    _medication_reference_current,
    _thread_context,
)
from extract_llm_proofs import (
    _saved_chunk_size,
    _saved_chunk_state,
    _verify_completeness_claim,
    _verify_inline_extract_proof,
)
from extract_llm_qc import (
    _hold_sql,
    _human_flagged_sql,
    _prior_extract,
    _qc_flagged_sql,
    _retry_budget_sql,
    _thin_pending_sql,
    pending_pred,
)
from extract_llm_source_contract import (
    EXTRACT_VERSION,
    KIND,
    _INFERENCE_VERSION,
    _INTERNAL_LEAF_CLAIMS,
    _INTERNAL_REPAIR_PROOF,
    _PROGRESS_MAX_NODES,
)

def cloud_completion_any(db, row):
    """Cloud completion under whichever supported provider contract produced it.

    The producing provider is evidence, not the inference generation: a stored
    result satisfies the check under its own contract no matter which provider
    is selected now. Returns ``(state, contract)`` so callers that need the
    producing backend can still record it."""
    return _cloud_completion(db, row, required=None)


def cloud_completion(db, row, contract):
    """Read a source-bound cloud execution separately from clinical completeness."""
    if not isinstance(contract, dict) or set(contract) != {"backend", "model", "prompt"}:
        return None
    return _cloud_completion(db, row, required=contract)[0]


def _cloud_completion(db, row, *, required):
    """One prior can carry only one contract. Check that exact triple once, without
    searching older results or trusting the provider currently configured for new work."""
    binding = inference_dependency_loss.source_binding(db, row["project_id"], row["message_id"])
    if not mcs_util.valid_hash(binding):
        return None, None
    prior = _prior_extract(db, row)
    meta = _provider_strict_dict(prior["meta"]) if prior is not None else None
    if meta is None or meta.get("source_binding") != binding:
        return None, None
    contract = {key: meta.get(key) for key in ("backend", "model", "prompt")}
    if (any(type(v) is not str for v in contract.values())
            or (required is not None and contract != required) or prior["model"] != contract["model"]
            or not cloud_inference.is_supported_cloud_contract(contract)):
        return None, None
    evidence = _prior_provider_evidence(prior, prior["content"], binding)
    if not evidence["complete"] or evidence["providers"] != [contract["backend"]]:
        return None, None
    source = {**dict(row), "_provider_contract": contract}
    result = _finish_progress(db, _progress_steps(db, source, model=contract["model"],
        expected_artifact_id=prior["artifact_id"], required_contract=contract))
    return (result["state"], contract) if result.get("execution_verified") is True else (None, None)


def stored_provider_contract(meta):
    """Return the provider contract a final bound into context_binding, None for none, False when corrupt."""
    contract = {key: meta.get(key) for key in ("backend", "model", "prompt")}
    if "internal_proof_version" in meta or "internal_proof_hash" in meta:
        return contract
    # An unmarked final keeps the provider contract its writer bound into
    # context_binding; restore it only from the explicitly stored,
    # currently supported triple — never guessed from the model column.
    # backend/prompt are cloud-contract markers a legitimate writer stores
    # only inside that triple, so markers without a supported triple are
    # corrupt and fail closed; a lone model stays a valid legacy field.
    if cloud_inference.is_supported_cloud_contract(contract):
        return contract
    return False if "backend" in meta or "prompt" in meta else None


def _load_frame(db, source, frame_id, *, check_references, published_v12=False):
    """Bind exactly the saved frame before comparing the extraction context."""
    frame = extraction_context.load(db, frame_id, source)
    if frame is None:
        return False
    source["_frame"] = frame
    if not check_references:
        return True
    if not _frame_references_current(db, source, frame, published_v12=published_v12):
        return False
    if published_v12 and frame["refs"]:
        # A source may have been withdrawn after publication. Check the original
        # generation as well as the latest one, without following reference chains.
        ids = {ref["message_id"] for ref in frame["refs"].values()}
        flags = " OR ".join(f"({_qc_flagged_sql(version=v)}) IS NOT NULL OR "
                            f"({_human_flagged_sql(version=v)}) IS NOT NULL" for v in (12, EXTRACT_VERSION))
        if db.execute("SELECT 1 FROM messages m WHERE m.project_id=? AND m.message_id IN ("
                      + ",".join("?" for _ in ids) + f") AND ({flags}) LIMIT 1",
                      (source["project_id"], *ids)).fetchone():
            return False
    return _medication_reference_current(db, source)


def _leaf_claims_valid(raw, meta, leaf_claims, binding):
    """Bind the final document and its completeness to the same provider record.

    This mirrors the prior's provenance shape without requiring a known provider.
    A sealed answer edited under unchanged completeness claims must fail both readers.
    """
    integrity = meta.get("integrity")
    if (not isinstance(integrity, dict) or not isinstance(leaf_claims, dict)
            or integrity.get("completeness") != leaf_claims
            or integrity.get("completeness_chunks") != len(leaf_claims)):
        return False
    proof = meta.get("provider_provenance")
    digest = _provider_result_hash(raw)
    return (isinstance(proof, dict) and digest is not None
            and meta.get("source_binding") == binding
            and type(proof.get("version")) is int and proof["version"] == 1
            and proof.get("stage") == "extract" and proof.get("source_binding") == binding
            and proof.get("result_hash") == digest
            and type(proof.get("complete")) is bool and isinstance(proof.get("providers"), list)
            and all(isinstance(name, str) and name in provider_registry.INFERENCE_PROVIDERS for name in proof["providers"])
            and len(set(proof["providers"])) == len(proof["providers"])
            and (not proof["complete"] or bool(proof["providers"])))


def _validation_counts_valid(integrity):
    if not isinstance(integrity, dict) or "validation" not in integrity:
        return True
    validation = integrity["validation"]
    return isinstance(validation, dict) and all(
        type(validation.get(key)) is int and validation[key] >= 0 for key in ("items_dropped", "evidence_dropped"))


def retained_scan_input_matches(db, pid, mid, row, content, meta):
    """Verify the retained input solely for display of an older published overview.

    This does not adopt the extraction or mark work complete. The caller also
    requires the original scan and the whole publication to match independently.
    """
    version = meta.get("extract_version")
    if (type(version) is not int or not 0 <= version < EXTRACT_VERSION
            or not row["model"] or row["model"] != meta.get("actual_model")
            or meta.get("plan_version") != PLAN_VERSION or _fix_failed(meta) or meta.get("error")
            or not _validation_counts_valid(meta.get("integrity"))):
        return False
    # A v12 scan could use verified items after the bounded repair ended.
    # Require the writer's sealed claims even for a single local answer.
    partial = not extract_quality.completeness_resolved(meta)
    if partial and (version != 12 or _INTERNAL_LEAF_CLAIMS not in content
                    or extract_quality.completeness_repair_exhausted(meta) is None):
        return False
    binding = inference_dependency_loss.source_binding(db, pid, mid)
    if not mcs_util.valid_hash(binding) or meta.get("source_binding") != binding:
        return False
    inline = content.get(_INTERNAL_REPAIR_PROOF)
    if (_INTERNAL_REPAIR_PROOF in content or "internal_proof_version" in meta or "internal_proof_hash" in meta):
        if (not isinstance(inline, dict) or type(meta.get("internal_proof_version")) is not int
                or meta["internal_proof_version"] != 1 or meta.get("internal_proof_hash") != _internal_proof_hash(inline)):
            return False
    # The aggregate selects successful extractions. A later failed attempt on this same
    # original must still prevent the display reader from reviving an older success.
    source = db.execute(f"SELECT m.*, {extraction_context.later_attempt_sql('?')} "
                        f"OR ({_qc_flagged_sql(version=version)}) IS NOT NULL "
                        f"OR ({_human_flagged_sql(version=version)}) IS NOT NULL AS flagged "
                        "FROM messages m WHERE m.project_id=? AND m.message_id=?", (row["artifact_id"], pid, mid)).fetchone()
    if source is None or source["flagged"] or source["body_state"] not in (None, "full") or not source["body_text"]:
        return False
    r = {**dict(source), "_source_binding": binding, "_target": ("", row["model"])}
    if "backend" in meta or "prompt" in meta:
        provider = stored_provider_contract(meta)
        if not provider or not cloud_inference.is_supported_cloud_contract(provider):
            return False
        r["_provider_contract"] = provider
    if "context_snapshot" in meta:
        if (not _load_frame(db, r, meta["context_snapshot"], check_references=True, published_v12=version == 12)
                or _frame_meta(r) != {key: meta.get(key) for key in _frame_meta(r)}):
            return False
        context = r["_frame"]["text"]
    else:
        context = _thread_context(db, r)
    recorded = meta.get("context_binding")
    if _INTERNAL_LEAF_CLAIMS in content and not _leaf_claims_valid(
            row["content"], meta, content[_INTERNAL_LEAF_CLAIMS], binding):
        return False
    # A version-only bump and a real prompt/schema migration have different bindings.
    # Never add a display contract to the current material or paid-request allowlist.
    head, schema = None, None
    if version == 12:
        try:
            head, schema = extract_llm_historical.published_scan_input_v12()
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return False
    if _chunk_context(r, context, prompt_head=head, schema=schema) != recorded:
        return (version != 12 and inline is None and _INTERNAL_LEAF_CLAIMS in content
                and _material_retired_binding(r, context, recorded))
    if partial:
        valid = extract_validation.validate(content, r["body_text"], references=_frame_refs(r), published_v12=True)
        if valid is None or not _reread_lossless(content, valid):
            return False
    if inline is None:
        return True
    document = {k: v for k, v in content.items() if k not in (_INTERNAL_REPAIR_PROOF, _INTERNAL_LEAF_CLAIMS)}
    checkpoint = _chunk_context(r, context, checkpoint=True, prompt_head=head, schema=schema)
    return _verify_inline_extract_proof(db, r, context, document, inline, retained=(version, checkpoint))


def _progress_steps(db, row, *, model: str | None, expected_artifact_id=None, required_contract=None,
                    material=False, adverse_review=True, allow_partial=False):
    """Apply the shared progress decision, yielding only independent SQL probes.

    ``material`` verifies the exact selected final artifact for adoption:
    queued/held scheduling probes and the thin-retry clause of the review
    probe are skipped, so a merely scheduled thin or upgrade retry never
    reads as invalid material. Adverse evidence — actionable QC flags and
    human reports — still blocks through ``review_material``. A leaf-sealed
    final bound under exactly one owner-approved retired generation
    (``extract_llm_historical.material_contracts``) also satisfies the
    context binding for patient material only. The authenticity check for an
    adopted rebuild still requires its current binding.

    ``adverse_review=False`` (material only) asks whether the selected final is still the
    authentic adoption it was, not whether it may be published now: the adverse review, the
    completeness resolution, validation drops and applied=False markers are quality and are
    not required; every binding, provenance, seal, the completeness evidence's shape
    (completeness_shaped) and its claim proof still are.
    Publication readers never pass it."""
    out = {"state": "attention", "completed": 0, "total": 0, "backend": "legacy"}
    if not row:
        return out
    # Material adoption shares ELIGIBLE_MESSAGE's legacy contract: a NULL
    # body_state is a full body, never a deletion.
    full_body = row["body_state"] == "full" or (material and row["body_state"] is None)
    if not isinstance(model, str) or not model or not full_body:
        return out
    r = dict(row)
    r["_source_binding"] = yield ("binding", r["project_id"], r["message_id"])
    if not isinstance(r.get("body_text"), str) or not r["body_text"]:
        return out
    r["_target"] = ("", model)
    final = db.execute("SELECT artifact_id,content,meta,model FROM artifacts WHERE kind=? AND message_id=? "
                       "AND (project_id IS NULL OR project_id=?) AND "
                       + inference.current_meta_pred("meta", target=_INFERENCE_VERSION)
                       + " AND COALESCE(json_extract(" + json_or_null("meta") + ",'$.invalidated'),0)=0 ORDER BY artifact_id DESC LIMIT 1",
                       (KIND, r["message_id"], r["project_id"])).fetchone()
    if expected_artifact_id is not None and (final is None or final["artifact_id"] != expected_artifact_id):
        return out
    final_meta = (loads_dict(final["meta"]) or {}) if final else {}
    provider_contract = stored_provider_contract(final_meta) if final else None
    if provider_contract is False:
        return out
    if provider_contract is not None:
        r["_provider_contract"] = provider_contract
    settled = (final is not None and not final_meta.get("error")
               and final_meta.get("invalidated") in (None, False, 0)
               and final_meta.get("hash") == r["content_hash"]
               and inference.is_current(final_meta, target=_INFERENCE_VERSION)
               and final_meta.get("extract_version") == EXTRACT_VERSION
               and final_meta.get("actual_model") == model and final["model"] == model)
    # A retained result owns its original frame, even after a newer attempt.
    if settled:
        snapshot = (final_meta["context_snapshot"],) if "context_snapshot" in final_meta else None
    else:
        snapshot = db.execute("SELECT artifact_id FROM artifacts WHERE kind=? AND project_id=? AND message_id=? "
                              "AND model=? AND json_extract(" + json_or_null("meta") + ",'$.hash')=? "
                              "ORDER BY artifact_id DESC LIMIT 1",
                              (extraction_context.KIND, r["project_id"], r["message_id"], model, r["content_hash"])).fetchone()
    if snapshot is not None:
        if not _load_frame(db, r, snapshot[0], check_references=required_contract is not None or material):
            return out
        context = r["_frame"]["text"]
    else:
        context = _thread_context(db, r)
    size = _saved_chunk_size(db, r, context)
    splits, saved = _saved_chunk_state(db, r, context, chunk_size=size)
    roots = plan_chunks(r["body_text"], size)

    if len(roots) > _PROGRESS_MAX_NODES:
        return out
    stack = list(reversed(list(enumerate(roots))))
    completed = total = visited = 0
    while stack:
        key, piece = stack.pop()
        visited += 1
        if key in saved:
            completed += int("_quality_status" not in saved[key])
            total += 1
        elif key in splits:
            parts = plan_chunks(piece, splits[key])
            if visited + len(stack) + len(parts) > _PROGRESS_MAX_NODES:
                # Partial traversal cannot establish a final result or counts.
                return out
            stack.extend((f"{key}:{index}", part) for index, part in reversed(list(enumerate(parts))))
        else:
            total += 1
    out.update(completed=completed, total=total)
    queued = False
    if not material:
        queued = yield ("queued", r["project_id"], r["message_id"])
        if not queued:
            held = yield ("held", r["project_id"], r["message_id"])
            if held:
                return out
    if final:
        binding = _chunk_context(r, context)
        try:
            meta, document = json.loads(final["meta"]), json.loads(final["content"])
        except (ValueError, TypeError, RecursionError):
            return out
        if not isinstance(meta, dict) or not isinstance(document, dict):
            return out
        marked = (_INTERNAL_REPAIR_PROOF in document or "internal_proof_version" in meta
                  or "internal_proof_hash" in meta)
        inline = document.pop(_INTERNAL_REPAIR_PROOF, None)
        leaf_claims = document.pop(_INTERNAL_LEAF_CLAIMS, None)
        if leaf_claims is not None and not isinstance(leaf_claims, dict):
            return out
        if marked and (
                type(meta.get("internal_proof_version")) is not int or meta["internal_proof_version"] != 1
                or not isinstance(inline, dict)
                or not mcs_util.valid_hash(meta.get("internal_proof_hash"))
                or meta.get("internal_proof_hash") != _internal_proof_hash(inline)
                or not _verify_inline_extract_proof(db, r, context, document, inline)):
            return out
        versioned = (meta.get("hash") == r["content_hash"]
                     and inference.is_current(meta, target=_INFERENCE_VERSION)
                     and meta.get("extract_version") == EXTRACT_VERSION
                     and meta.get("actual_model") == model and final["model"] == model
                     and meta.get("plan_version") == PLAN_VERSION)
        binding_matches = meta.get("context_binding") == binding
        superseded = not versioned or not binding_matches
        bound = (versioned
                 and (binding_matches
                      or (material and adverse_review and leaf_claims is not None
                          and _material_retired_binding(r, context, meta.get("context_binding")))))
        if "context_snapshot" in meta and _frame_meta(r) != {
                key: meta.get(key) for key in ("context_snapshot", "context_digest", "patient_state_context")}:
            return out
        valid = extract_validation.validate(document, r["body_text"], references=_frame_refs(r)) if isinstance(document, dict) else None
        review = (yield (("review_material" if material else "review"), r["project_id"], r["message_id"])) \
            if adverse_review or not material else False
        if (bound and (adverse_review or not material) and (review or _fix_failed(meta))):
            return out
        integrity = meta.get("integrity") if isinstance(meta, dict) else None
        if bound and not _validation_counts_valid(integrity):
            return out
        authentic_only = material and not adverse_review
        # The authenticity reader keeps the completeness evidence's shape and claim checks and
        # waives only its resolution, which is quality.
        evidenced = extract_quality.completeness_shaped if authentic_only else extract_quality.completeness_resolved
        if (bound and required_contract is None and not evidenced(meta)
                and not (allow_partial and extract_quality.completeness_shaped(meta))):
            if (valid is not None and not any(valid.get(counter) for counter in DROP_COUNTERS)
                    and extract_quality.completeness_hint_candidates(meta)
                    and not _fix_failed(meta)):
                out["attention_reason"] = "completeness_unconfirmed"
            return out
        if bound and authentic_only and leaf_claims is None:
            return out   # every local-rebuild final is sealed: an unsealed one is not its authentic adoption
        if (bound and isinstance(integrity, dict)
                and ("completeness" in integrity or "completeness_chunks" in integrity)):
            # The completeness claim is mutable metadata: the durable copy
            # committed inside the content — or the same replayed-leaf proof
            # the commit required — keeps a tampered final meta from
            # promoting progress on its own.
            completeness = integrity.get("completeness")
            if leaf_claims is not None:
                if not _leaf_claims_valid(final["content"], meta, leaf_claims, r["_source_binding"]):
                    return out
            else:
                proof_state = None
                if marked and isinstance(inline, dict):
                    # Checkpoints may already be cleaned: the protected proof
                    # rows replay the adopted leaves they recorded.
                    proof_state = _saved_chunk_state(
                        db, r, context, chunk_size=inline["chunk_size"],
                        proof_rows=inline["rows"])
                ps, sv = proof_state if proof_state is not None else (splits, saved)
                used = (tuple(int(k) if type(k) is str and k.isdigit() else k
                              for k in completeness)
                        if isinstance(completeness, dict) and (sv or ps) else ())
                if not _verify_completeness_claim(
                        db, r, context, document, integrity, used,
                        chunk_size=size, saved_state=(ps, sv)):
                    return out
        if required_contract is not None and bound and not meta.get("error") and valid is not None:
            out["execution_verified"] = True
        # Reading the stored final again must remove nothing, a descriptive attribute included.
        quality_clean = (not any(valid.get(counter) for counter in DROP_COUNTERS)
                         and not _fix_failed(meta)) if valid is not None else False
        if (bound and not meta.get("error") and valid is not None
                and (authentic_only or (extract_quality.completeness_resolved(meta) and quality_clean))):
            out.update(state="complete", completed=out["total"])
            return out
        # Partial material alone accepts a loss the stored final already counted (see
        # _reread_lossless); a complete result still requires a read that counts nothing.
        if (allow_partial and bound and not meta.get("error") and valid is not None
                and not _fix_failed(meta) and _reread_lossless(document, valid)):
            partial = extract_quality.completeness_repair_exhausted(meta)
            if partial is not None:
                out["partial"] = partial
                out["partial_verified"] = True
        if not bound or meta.get("error"):
            if queued:
                out["state"] = "processing"  # backoff and another worker's lease still mean queued
            elif superseded and not meta.get("error"):
                out["attention_reason"] = "extraction_pending"
            return out
    elif queued:
        out["state"] = "processing"
    elif not material:
        out["attention_reason"] = "extraction_pending"
    return out


def _material_retired_binding(r, context, recorded):
    """True only when exactly one owner-approved retired generation reproduces the binding."""
    try:
        retired = extract_llm_historical.material_contracts()
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return False
    return sum(_chunk_context(r, context, prompt_head=head, schema=schema) == recorded
               for _gen_id, head, schema in retired) == 1


def _content(document) -> dict:
    """A result's content as validate() reads it when it decides whether anything survived:
    the keys without a leading underscore that hold a non-empty list, mapping or text."""
    return {key: value for key, value in document.items() if not key.startswith("_") and (
        isinstance(value, list | dict) and value or isinstance(value, str) and value.strip())}


def _reread_lossless(document, valid) -> bool:
    """True when reading a stored final again loses nothing it had not already lost.

    The validator supplies the default polarity of a medicine or symptom whose polarity an
    earlier read removed, and removes it again: such a final counts the same loss at every
    read. That is the known loss only while the final carries at least the count and its
    content reproduces exactly. A lower, missing or malformed count and any changed content
    are a new loss."""
    counted = {key: valid.get(key, 0) for key in DROP_COUNTERS}
    if not any(counted.values()):
        return True
    try:
        return (all(type(document.get(key)) is int and document[key] >= count
                    for key, count in counted.items() if count)
                and mcs_util.canonical(_content(valid)) == mcs_util.canonical(_content(document)))
    except (TypeError, ValueError, OverflowError, RecursionError):
        return False


def _fix_failed(meta) -> bool:
    """True when a recorded QC or human fix of the final was not applied."""
    return any(isinstance(meta.get(key), dict) and meta[key].get("applied") is False
               for key in ("qc_fix", "human_fix"))


def _probe_condition(db, kind) -> str:
    """The per-message predicate of a queued or review probe, shared by single and batch reads."""
    if kind == "queued":
        return f"({pending_pred(db)}) AND ({_retry_budget_sql()})"
    if kind == "review":
        return f"({_thin_pending_sql(db)}) OR ({_qc_flagged_sql()}) OR ({_human_flagged_sql()})"
    return f"({_qc_flagged_sql()}) OR ({_human_flagged_sql()})"

def _progress_probe(db, probe):
    """Evaluate one original predicate without changing its query boundary."""
    kind, project_id, message_id = probe
    if kind == "binding":
        return inference_dependency_loss.source_binding(db, project_id, message_id)
    if kind == "queued":
        row = db.execute("SELECT 1 FROM messages m WHERE m.message_id=? AND m.project_id=? "
                         "AND " + _probe_condition(db, kind),
                         (message_id, project_id)).fetchone()
        return bool(row)
    if kind == "held":
        row = db.execute(f"SELECT 1 FROM messages m WHERE m.message_id=? AND EXISTS ({_hold_sql()})",
                         (message_id,)).fetchone()
        return bool(row)
    if kind in ("review", "review_material"):
        row = db.execute("SELECT " + _probe_condition(db, kind) + " "
                         "FROM messages m WHERE m.message_id=? AND m.project_id=?",
                         (message_id, project_id)).fetchone()
        return bool(row and row[0])
    raise ValueError("invalid_progress_probe")


def _finish_progress(db, iterator, probe=None):
    """Drive one decision, preserving the original probe order and errors."""
    try:
        probe = next(iterator) if probe is None else probe
        while True:
            probe = iterator.send(_progress_probe(db, probe))
    except StopIteration as done:
        return done.value


def progress_for_message(db, row, *, model: str | None, expected_artifact_id=None,
                         allow_partial=False) -> dict:
    """Read current bound leaf counts; no source text or payload leaves."""
    return _finish_progress(db, _progress_steps(db, row, model=model,
        expected_artifact_id=expected_artifact_id, allow_partial=allow_partial))


def material_proof_for_message(db, row, *, model: str | None, expected_artifact_id=None,
                               adverse_review=True, allow_partial=False) -> dict:
    """Exact-final material validity for adoption: the selected artifact's own
    source binding, frame references, clinical validation and marked inline
    proof — with thin or upgrade scheduling separated out. ``state`` reaches
    ``'complete'`` under the same bound/valid/completeness contract as
    progress, minus the scheduling probes that never invalidate material."""
    return _finish_progress(db, _progress_steps(db, row, model=model,
        expected_artifact_id=expected_artifact_id, material=True, adverse_review=adverse_review,
        allow_partial=allow_partial))


def _batch_progress_probes(db, probes):
    """Evaluate one shared probe stage for at most one bounded input page."""
    kind = probes[0][0]
    # Non-integer/oversize SQLite parameters retain the original single-query
    # behavior (including binding errors), not JSON's coercion semantics.
    if any(type(value) is not int or not -(2**63) <= value < 2**63
           for _, project_id, message_id in probes for value in (project_id, message_id)):
        return [_progress_probe(db, probe) for probe in probes]
    if kind == "binding":
        return inference_dependency_loss.source_bindings(
            db, [(project_id, message_id) for _, project_id, message_id in probes])
    pairs = sorted({(project_id, message_id) for _, project_id, message_id in probes})
    requested = json.dumps(pairs, separators=(",", ":"))
    join = ("JOIN json_each(?) j ON m.project_id=json_extract(j.value,'$[0]') "
            "AND m.message_id=json_extract(j.value,'$[1]') ")
    if kind == "held":
        mids = json.dumps(sorted({message_id for _, _, message_id in probes}), separators=(",", ":"))
        matches = {row[0] for row in db.execute(
            "SELECT m.message_id FROM messages m JOIN json_each(?) j ON m.message_id=j.value "
            f"WHERE EXISTS ({_hold_sql()})", (mids,))}
        return [message_id in matches for _, _, message_id in probes]
    if kind in ("queued", "review", "review_material"):
        matches = {(row[0], row[1]) for row in db.execute(
            "SELECT m.project_id,m.message_id FROM messages m " + join + "WHERE " + _probe_condition(db, kind),
            (requested,))}
        return [(project_id, message_id) in matches for _, project_id, message_id in probes]
    raise ValueError("invalid_progress_probe")


def _progress_interrupted(error):
    """Do not replay a cancelled, failed or unclassified SQLite operation."""
    return inference_dependency_loss.fatal_read_error(error)


def _progress_page(db, rows, model):
    """Advance each decision only to its next probe; never prefetch later stages."""
    iterators, pending, result = [], {}, [None] * len(rows)

    def finish_earlier(index):
        # If a later preparation fails, preserve an earlier row's exception
        # precedence by finishing its pending decision in original order.
        for earlier in sorted(i for i in pending if i < index):
            _finish_progress(db, iterators[earlier], pending.pop(earlier))

    for index, row in enumerate(rows):
        iterator = _progress_steps(db, row, model=model)
        iterators.append(iterator)
        try:
            pending[index] = next(iterator)
        except StopIteration as done:
            result[index] = done.value
        except Exception as error:
            if _progress_interrupted(error):
                raise
            finish_earlier(index)
            raise
    while pending:
        first = min(pending)
        kind = pending[first][0]
        indexes = [index for index in sorted(pending) if pending[index][0] == kind]
        probes = [pending[index] for index in indexes]
        try:
            answers = _batch_progress_probes(db, probes)
        except Exception as error:
            # Never retry a cancelled/interrupted or lock-waiting read. For a
            # deterministic batch failure, replay only the unfinished decisions
            # in input order so an earlier single-row failure takes precedence.
            if _progress_interrupted(error):
                raise
            for index in sorted(pending):
                _finish_progress(db, iterators[index], pending[index])
            raise
        for index, answer in zip(indexes, answers):
            pending.pop(index)
            try:
                pending[index] = iterators[index].send(answer)
            except StopIteration as done:
                result[index] = done.value
            except Exception as error:
                if _progress_interrupted(error):
                    raise
                finish_earlier(index)
                raise
    return result


def _copy_progress_value(value, depth=0):
    """Freeze ordinary SQLite/JSON values without invoking caller callbacks."""
    if depth > 16:
        raise TypeError("progress_batch_row_invalid")
    if value is None or type(value) in (str, int, float, bool, bytes):
        return value
    if type(value) is dict and all(type(key) is str for key in value):
        return {key: _copy_progress_value(item, depth + 1) for key, item in value.items()}
    if type(value) in (list, tuple):
        copied = [_copy_progress_value(item, depth + 1) for item in value]
        return copied if type(value) is list else tuple(copied)
    raise TypeError("progress_batch_row_invalid")


def progress_for_messages(db, rows, *, model: str | None):
    """Read ordered, pre-materialized SQLite rows on one borrowed snapshot.

    Only built-in lists or tuples of at most 64 sqlite3.Row or plain dict
    values are accepted. Model must be an exact string or None. All input is
    validated before any SQL; unsupported values and callbacks are rejected
    before opening a savepoint. Valid rows retain their order and decisions.
    """
    if model is not None and type(model) is not str:
        raise TypeError("progress_batch_model_invalid")
    if type(rows) not in (list, tuple):
        raise TypeError("progress_batch_rows_invalid")
    if len(rows) > 64:
        raise ValueError("progress_batch_limit")
    prepared = []
    for row in rows:
        if type(row) is sqlite3.Row:
            row = dict(row)
        if type(row) is not dict:
            raise TypeError("progress_batch_row_invalid")
        prepared.append(_copy_progress_value(row))
    if not prepared:
        return []
    result = []
    db.execute("SAVEPOINT extract_progress_batch")
    try:
        for offset in range(0, len(prepared), 64):
            result.extend(_progress_page(db, prepared[offset:offset + 64], model))
    except BaseException:
        try:
            db.execute("RELEASE extract_progress_batch")
        except sqlite3.Error:
            pass  # SQLite may already have rolled back the savepoint.
        raise
    else:
        db.execute("RELEASE extract_progress_batch")
    return result
