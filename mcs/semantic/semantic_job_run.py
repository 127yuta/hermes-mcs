"""意味解析ジョブ1回分の入力・世代確認・推論経路と、各段が共有する状態を持つ。"""
from __future__ import annotations
import json
import sqlite3
from mcs_util import load_config, loads_dict, payload_hash, strict_json
from inference_version import (CURRENT_VERSION, VERSION_KEY, is_current)
import semantic_jev as jev
import semantic_runtime as runtime
import semantic_jev_window
import semantic_loops
import semantic_conversion as cohort
import semantic_store
import semantic_policy
import semantic_transport
from semantic_policy import (KIND_AUDIT, KIND_BUNDLE, KIND_FACTS, KIND_FACTS_V2, SCHEMA_VERSION,
                             policy_fingerprint, runtime_config, local_judge)
from semantic_store import current_artifact
from semantic_due_selection import _backlog_commit_reserve

# Step results that end a per-target step early: stop the pass's target loop,
# or go on with the next target.
STOP = "stop"
NEXT = "next"


def _fixed_stop_reason(reason, fallback):
    import cloud_backlog_codes
    return (reason if isinstance(reason, str) and reason in cloud_backlog_codes._SEMANTIC_STOP_REASONS
            else fallback)


def _fact_kind(scfg) -> str:
    return KIND_FACTS_V2 if scfg.get("fact_source", "legacy") == "canonical" else KIND_FACTS


def has_judge_usage(db, token, payload, *, after_bundle=None, closed_by=None):
    """Require no outstanding send for this work, including across re-seeds."""
    usage = _judge_usage_id(db, token, payload, after_bundle=after_bundle, closed_by=closed_by)
    if usage is None:
        return False
    if token.kind != semantic_policy.JOB_KIND or (after_bundle is not None and usage > after_bundle):
        return True
    return not _settled_previous_registry(db, token, payload, usage)


def _judge_usage_id(db, token, payload, *, after_bundle=None, reservations_only=False, closed_by=None):
    """Latest relevant reservation, including an unreadable one that cannot be ruled out.

    ``closed_by`` is the terminal QC skip of this extraction. Sends reserved
    before it ended with it: they stay counted and no longer hold the job.
    """
    # A reservation can survive an interrupted send with no answers and zero
    # attempts. A different job (QC vs semantic) may own the same message.
    for row in db.execute("SELECT artifact_id,content,meta FROM artifacts WHERE kind=? AND project_id=? AND message_id=? "
                          "ORDER BY artifact_id DESC",
                          (semantic_policy.KIND_USAGE, token.project_id, token.message_id)):
        meta, content = strict_json(row["meta"]), strict_json(row["content"])
        if not isinstance(meta, dict) or not isinstance(content, dict):
            return row["artifact_id"]
        owner = meta.get("job_id", content.get("job_id"))
        if type(owner) is not int or content.get("job_id", owner) != owner:
            return row["artifact_id"]
        if owner == token.job_id:
            # Clients without attempt hooks write an aggregate *after* the job.
            # It is neither a pre-send reservation nor proof of settlement.
            if (reservations_only and content == {"job_id": owner} and meta.keys() == {"jev_requests"}
                    and type(meta["jev_requests"]) is int and meta["jev_requests"] > 0):
                continue
            # A metadata-only re-seed changes the job generation without
            # changing the request. It cannot release an intervening reservation.
            if after_bundle is not None and row["artifact_id"] > after_bundle:
                return row["artifact_id"]
            generation = meta.get("generation")
            if (closed_by is not None and row["artifact_id"] < closed_by and generation == token.generation
                    and type(meta.get("job_id")) is int and type(content.get("job_id")) is int
                    and content.keys() == {"job_id", "reserved"} and content.get("reserved") is True
                    and meta.get("reserved") is True and type(meta.get("jev_requests")) is int
                    and meta["jev_requests"] == 1):
                continue
            if (not isinstance(generation, str) or not generation or generation == token.generation
                    or "stale_execution_generation" in payload.get("reprocess_reasons", ())):
                return row["artifact_id"]
    return None


def _completion_kind(db, saved, mid, fp, prior, row, targets, *, after=0, skipped=None):
    """The last receipt under the old policy decides, even if the reader modes changed."""
    pid = saved["project_id"]
    for receipt in db.execute(
            "SELECT kind,model,meta,content FROM artifacts WHERE project_id=? AND message_id=? "
            "AND kind IN (?,?) AND artifact_id>? ORDER BY artifact_id DESC",
            (pid, mid, KIND_AUDIT, semantic_store.KIND_LOOP_COMPLETION, max(after, row["artifact_id"]))):
        proof = strict_json(receipt["meta"])
        if not isinstance(proof, dict):
            return None
        if proof.get("fingerprint") != fp or proof.get("policy_fingerprint") != prior:
            continue
        content = strict_json(receipt["content"])
        if (not isinstance(content, dict) or receipt["model"] != row["model"] or not is_current(proof)
                or proof.get("invalidated") or proof.get("stale") or proof.get("schema") != SCHEMA_VERSION):
            return None
        if receipt["kind"] == KIND_AUDIT:
            if skipped and (content.get("status") != "SKIPPED" or proof.get("jev_skip_reason") != skipped
                            or proof.get("registry") != saved["registry_version"]
                            or proof.get("jev_evaluated") is not False or proof.get("code_checks") != "passed"
                            or type(proof.get("jev_requests")) is not int or proof["jev_requests"] != 0):
                return None
            if (content.get("status") not in ("PASS", "NEEDS_REVIEW", "SKIPPED")
                    or proof.get("audit_status") != content["status"] or type(content.get("target_message_id")) is not int
                    or content["target_message_id"] != mid or proof.get("audit_content_hash") != payload_hash(content)):
                return None
        else:
            expected = "SKIPPED" if skipped else "DONE"
            if (content.get("status") != expected or proof.get("loop_status") != expected
                    or proof.get("content_hash") != payload_hash(content) or content.get("target_ids") != sorted(targets)):
                return None
            if skipped:
                ref = semantic_store._loop_skip_ref(db, pid, saved["root_id"], fp, prior, skipped)
                if (ref is None or content.get("skip_ref") != ref or proof.get("skip_reason") != skipped
                        or content.get("skip_reason") != skipped):
                    return None
        return receipt["kind"]
    return None


def _reusable_primary(db, bundle, mid, fp, policy, scfg, history, primary):
    """The writer must find this same answer, or verify the prefilter without a call."""
    if primary is None or primary["meta"].get("technical_status") != "complete":
        return False
    request = semantic_store.assessment_input(bundle, mid, scfg)
    meta = primary["meta"]
    if meta.get("skipped") == "prefilter_no_signal":
        return (request is not None and meta.get("jev_input") == request
                and primary["content"].get("verdicts") == {}
                and semantic_store._verified_prefilter_db(db, bundle["project_id"], mid)
                and semantic_store._valid_primary_assessment(
                    primary["content"], meta, primary["model"], mid, fp, policy, scfg, prefiltered=True))
    carried = semantic_store._carried_primary_assessment(history, mid, policy, scfg, request)
    return carried is not None and carried["meta"] == meta


def _completed_local_policy(db, row, meta, bundle, candidate, *, carry=False):
    """Verify a complete automatic owner before changing policy or carrying its answers."""
    prior = meta.get("policy_fingerprint")
    source = meta.get("fallback_from_policy")
    model = meta.get("judge_model")
    if carry:
        if prior != policy_fingerprint(candidate) or not semantic_store.fallback_judge_matches(candidate, row["model"], meta):
            return False
    elif model == candidate["_judge_model"] and source == candidate["_fallback_from_policy"]:
        return False  # A different policy hash alone cannot prove a settings change.
    if not semantic_store.valid_fingerprint(source) or not isinstance(model, str):
        return False
    owner = {**candidate, "_judge_model": model, "_fallback_from_policy": source}
    if not semantic_store.fallback_judge_matches(owner, row["model"], meta):
        return False
    return _completed_policy(db, row, meta, bundle, owner, carry=carry)


def _saved_targets(row, meta, bundle, *, same_targets, registry=None):
    """Validate the saved thread itself before using any of its judgments."""
    if (not semantic_store.valid_fingerprint(meta.get("policy_fingerprint")) or not is_current(meta)
            or meta.get("schema") != SCHEMA_VERSION or meta.get("invalidated") or meta.get("stale")):
        return None
    saved = strict_json(row["content"])
    fp = meta["fingerprint"]
    if (not isinstance(saved, dict) or saved.get("source_fingerprint") != fp
            or type(saved.get("project_id")) is not int or type(saved.get("root_id")) is not int
            or saved["project_id"] != bundle["project_id"] or saved["root_id"] != bundle["root_id"]
            or (registry is not None and saved.get("registry_version") != registry)
            or semantic_store.bundle_fingerprint(saved["members"], registry=registry) != fp):
        return None
    targets = [m["message_id"] for m in saved["members"] if m.get("role") == "target"]
    if (not targets or any(type(mid) is not int for mid in targets)
            or same_targets and sorted(targets) != sorted(m["message_id"] for m in bundle["members"]
                                                          if m["role"] == "target")):
        return None
    return saved, targets


def _completed_policy(db, row, meta, bundle, owner, *, carry=False, after=0, registry=None):
    """Prove all targets finished under their own policy, after any outstanding reservation."""
    saved = _saved_targets(row, meta, bundle, same_targets=carry or after or registry is not None, registry=registry)
    if not saved:
        return False
    original, targets = saved
    fp, prior = meta["fingerprint"], meta["policy_fingerprint"]
    kind = None
    rows = semantic_store._assessment_history_rows(db, bundle["project_id"], targets)
    for mid in targets:
        history = rows.get(mid, ())
        primary, _ = semantic_store._primary_assessment_history(db, bundle["project_id"], mid, fp, prior, rows=history)
        if (primary is None
                or primary["model"] != row["model"]
                or (registry is not None and primary["meta"].get("registry") != registry)
                or not is_current(primary["meta"]) or primary["meta"].get("invalidated")
                or primary["meta"].get("stale") or type(primary["content"].get("target_message_id")) is not int
                or primary["content"]["target_message_id"] != mid):
            return False
        skipped = None
        if primary["meta"].get("technical_status") != "complete":
            # A documented no-send skip closes an old registry only. Never
            # reuse its verdicts or let it settle an outstanding reservation.
            proof = primary["meta"]
            skipped = proof.get("jev_skip_reason")
            if (not registry or registry == jev.REGISTRY_VERSION or after or carry or local_judge(owner)
                    or proof.get("technical_status") != "skipped" or not isinstance(skipped, str)
                    or skipped not in jev.SKIP_REASONS
                    or proof.get("model") != row["model"] or proof.get("schema") != SCHEMA_VERSION
                    or not semantic_store.valid_fingerprint(proof.get("jev_input"))
                    or primary["content"].get("verdicts") != {}):
                return False
        if local_judge(owner) and not semantic_store.fallback_judge_matches(owner, primary["model"], primary["meta"]):
            return False
        if carry and not _reusable_primary(db, bundle, mid, fp, prior, owner, history, primary):
            return False
        receipt_kind = _completion_kind(db, original, mid, fp, prior, row, targets,
                                        after=after, skipped=skipped)
        if receipt_kind is None or (kind is not None and kind != receipt_kind):
            return False
        kind = receipt_kind
    return bool(targets)


def _reserved_request(db, token, usage):
    """Read the original request owner, including across a metadata-only re-seed."""
    reservation = db.execute("SELECT model,meta,content FROM artifacts WHERE artifact_id=?", (usage,)).fetchone()
    if reservation is None:
        return None
    proof, body = strict_json(reservation["meta"]), strict_json(reservation["content"])
    if (not isinstance(proof, dict) or not isinstance(body, dict)
            or proof.get("reserved") is not True or body.get("reserved") is not True
            or type(proof.get("job_id")) is not int or type(body.get("job_id")) is not int
            or proof.get("job_id") != token.job_id or body.get("job_id") != token.job_id
            or not isinstance(proof.get("generation"), str) or not proof["generation"]
            or not semantic_store.valid_fingerprint(proof.get("request_fp"))):
        return None
    return reservation["model"], proof


def _settled_previous_registry(db, token, payload, usage):
    """Only the bundle immediately preceding the latest reservation may settle it."""
    reservation = _reserved_request(db, token, usage)
    if reservation is None:
        return False
    model, _ = reservation
    pid, root = token.project_id, token.message_id
    row = db.execute("SELECT artifact_id,model,meta,content FROM artifacts WHERE kind=? "
                     "AND project_id=? AND message_id=? AND artifact_id<? ORDER BY artifact_id DESC LIMIT 1",
                     (KIND_BUNDLE, pid, root, usage)).fetchone()
    owner = {"judge": "jev", "model": model}
    if not row or row["model"] != model or row["model"] != jev.model_in_use(owner):
        return False
    meta, saved = strict_json(row["meta"]), strict_json(row["content"])
    registry = saved.get("registry_version") if isinstance(saved, dict) else None
    if (not isinstance(registry, str) or not registry or registry == jev.REGISTRY_VERSION
            or not isinstance(meta, dict) or "fallback_from_policy" in meta):
        return False
    bundle = semantic_store.thread_bundle(db, pid, root, payload.get("targets", [root]))
    return bool(bundle and _completed_policy(db, row, meta, bundle, owner, after=usage, registry=registry))


def _extends_local_page(primary, prior, previous, mid, fp, policy, owner):
    """A return to an older fingerprint must preserve every answer already bound to it."""
    content, proof = prior["content"], prior["meta"]
    if (proof.get("technical_status") not in ("pending", "retry_wait")
            or proof.get("jev_input") != primary["meta"].get("jev_input")
            or not semantic_store.fallback_judge_matches(owner, prior["model"], proof)
            or not semantic_store._valid_primary_assessment(content, proof, prior["model"], mid, fp, policy, owner)
            or not semantic_store._valid_primary_history(content, proof, previous, mid, fp, policy, owner)):
        return False
    answers = primary["content"]["verdicts"]
    return all(answers.get(key) == value for key, value in content["verdicts"].items())


def _local_progress(db, row, meta, bundle, owner, *, returning=False):
    """Verify an interrupted local request. Never promote progress to completion."""
    if not isinstance(meta, dict) or not semantic_store.valid_fingerprint(meta.get("fingerprint")):
        return None
    policy, fp = policy_fingerprint(owner), meta["fingerprint"]
    if meta.get("policy_fingerprint") != policy or row["model"] != jev.model_in_use(owner):
        return None
    automatic = "_fallback_from_policy" in owner
    if automatic:
        if not semantic_store.fallback_judge_matches(owner, row["model"], meta):
            return None
    elif any(key in meta for key in ("judge", "judge_model", "judge_prompt", "fallback_from_policy")):
        # Before automatic fallback only the assessment, not the bundle,
        # recorded these fields. A damaged automatic record is not a legacy one.
        return None
    verified = _saved_targets(row, meta, bundle, same_targets=True)
    if not verified:
        return None
    old, targets = verified
    pid = bundle["project_id"]
    by_target = semantic_store._assessment_history_rows(db, pid, targets)
    pages = {}
    for mid in targets:
        request = semantic_store.assessment_input(bundle, mid, owner)
        if not request or request != semantic_store.assessment_input(old, mid, owner):
            return None
        history = by_target.get(mid, ())
        primary, previous = semantic_store._primary_assessment_history(db, pid, mid, fp, policy, rows=history)
        if primary is None:
            continue  # The worker may have stopped before reaching this target.
        proof, content = primary["meta"], primary["content"]
        if (proof.get("jev_input") != request or ("fallback_from_policy" in proof) != automatic
                or any(proof.get(key) != value for key, value in semantic_policy.judge_meta(owner).items())
                or not semantic_store._valid_primary_history(content, proof, previous, mid, fp, policy, owner)):
            return None
        complete = proof.get("technical_status") == "complete"
        if complete:
            if not _reusable_primary(db, bundle, mid, fp, policy, owner, history, primary):
                return None
        elif (proof.get("technical_status") not in ("pending", "retry_wait")
              or not semantic_store._valid_primary_assessment(content, proof, primary["model"], mid, fp, policy, owner)
              or len(content["verdicts"]) >= len(jev.active_propositions(owner))):
            return None
        prior = None
        if returning:
            current_fp = bundle["source_fingerprint"]
            prior, previous = semantic_store._primary_assessment_history(db, pid, mid, current_fp, policy, rows=history)
            if prior is not None:
                if prior["meta"].get("technical_status") == "complete":
                    continue  # A finished target always keeps its own primary judgment.
                if not _extends_local_page(primary, prior, previous, mid, current_fp, policy, owner):
                    return None
        if complete and prior is None:
            continue  # The normal complete-answer path can carry this target.
        if content["verdicts"]:
            pages[mid] = primary
    return pages


def _summary_answer_recorded(db, pid, item, proof, reserved):
    """A repair can persist PENDING after a cutoff, without a verdict for its new text."""
    summary_id = proof.get("summary_artifact_id")
    if type(summary_id) is not int or not reserved < summary_id < item["artifact_id"]:
        return False
    summary = db.execute(
        "SELECT meta FROM artifacts WHERE artifact_id=? AND project_id=? AND message_id=? AND kind=?",
        (summary_id, pid, item["message_id"], semantic_policy.KIND_SUMMARY)).fetchone()
    meta = strict_json(summary["meta"]) if summary else None
    if not isinstance(meta, dict) or not is_current(meta) or meta.get("invalidated") or meta.get("stale"):
        return False
    origin = meta.get("provider_provenance")
    return (isinstance(origin, dict) and origin.get("stage") == "summary" and origin.get("jev") == "done"
            and semantic_store.valid_fingerprint(proof.get("summary_hash"))
            and origin.get("result_hash") == proof.get("summary_hash")
            and origin.get("source_fingerprint") == meta.get("fingerprint") == proof["fingerprint"]
            and origin.get("policy_fingerprint") == meta.get("policy_fingerprint") == proof["policy_fingerprint"]
            and origin.get("target_revision") == meta.get("target_revision") == proof.get("target_revision"))


def _external_progress_recorded(db, token, payload, row, fp, policy, targets):
    """A delayed write for a sibling or earlier stage cannot settle this request."""
    reserved = _judge_usage_id(db, token, payload, after_bundle=row["artifact_id"], reservations_only=True)
    if reserved is None or reserved <= row["artifact_id"]:
        return True
    reservation = _reserved_request(db, token, reserved)
    if reservation is None or reservation[0] != row["model"]:
        return False
    _, meta = reservation
    # This lookup describes storage order only. It is not a judge setting
    # or part of the interpretation constants used for facility approval.
    progress_kinds = {
        "facts": (semantic_policy.KIND_ASSESS, semantic_policy.KIND_COVERAGE, semantic_policy.KIND_FACT_AUDIT),
        "summary": (KIND_AUDIT,),
        "relation": (semantic_policy.KIND_LOOP_EVENT, semantic_loops.KIND_LOOP_REJECTED),
    }
    if "semantic_target" in meta:
        target = meta["semantic_target"]
        if (not isinstance(target, list) or len(target) != 2 or type(target[0]) is not int
                or target[0] not in targets or not isinstance(target[1], str) or target[1] not in progress_kinds):
            return False
        targets, kinds = (target[0],), progress_kinds[target[1]]
    else:
        # Old reservations do not name the target. Only synchronous writes
        # can prove progress when several posts share the same job.
        kinds = progress_kinds["facts"] + progress_kinds["relation"]
        if len(targets) == 1:
            kinds += progress_kinds["summary"]
    for item in db.execute(
            "SELECT artifact_id,kind,message_id,meta,content FROM artifacts WHERE artifact_id>? AND project_id=? AND model=? "
            f"AND kind IN ({','.join('?' * len(kinds))}) AND message_id IN ({','.join('?' * len(targets))}) "
            "ORDER BY artifact_id DESC",
            (reserved, token.project_id, row["model"], *kinds, *targets)):
        proof = strict_json(item["meta"])
        if (not isinstance(proof, dict) or proof.get("fingerprint") != fp or proof.get("policy_fingerprint") != policy
                or proof.get("invalidated") or proof.get("stale")):
            continue
        if item["kind"] == semantic_policy.KIND_ASSESS and proof.get("fact_id") is not None:
            # Per-medication answers have their own schema, not the primary assessment's version.
            content = strict_json(item["content"])
            if (isinstance(content, dict) and proof.get("source_fingerprint") == fp
                    and (VERSION_KEY not in proof or is_current(proof))
                    and semantic_store._valid_detail_assessment(content, proof, item["message_id"])
                    and proof["dimension"] in jev.MED_DETAIL_QUESTIONS
                    and content["choice"] in jev.MED_DETAIL_QUESTIONS[proof["dimension"]][1]):
                return True
            continue
        if not is_current(proof):
            continue
        if item["kind"] == KIND_AUDIT and not _summary_answer_recorded(db, token.project_id, item, proof, reserved):
            continue
        return True  # The stage validates its own answer before reuse or continuation.
    return False


def automatic_judge(db, token, payload, scfg, candidate, *, unavailable, implicit_local=None):
    """Choose a judge only for an untouched input, or resume its proven local bundle."""
    import cloud_request_guard
    pid, root = token.project_id, token.message_id
    targets = payload.get("targets", [root])
    if not unavailable and not db.execute(
            "SELECT 1 FROM artifacts WHERE kind IN (?,?) AND project_id=? AND message_id=? "
            "AND (kind=? OR model=? OR instr(meta,'fallback_from_policy')) LIMIT 1",
            (KIND_BUNDLE, semantic_policy.KIND_USAGE, pid, root, semantic_policy.KIND_USAGE,
             jev.model_in_use(candidate))).fetchone():
        return scfg
    bundle = semantic_store.thread_bundle(db, pid, root, targets)
    if bundle is None:
        return scfg
    fp = bundle["source_fingerprint"]
    # Never treat an unverified local start as permission to try Jev. The
    # bundle is committed before the first evaluation, even on a free defer.
    completed = set()
    retired = None
    carry = None
    reserved_fp = None
    external_policy = policy_fingerprint(scfg)
    local_policy = policy_fingerprint(candidate)
    for row in db.execute("SELECT artifact_id,model,meta,content FROM artifacts "
                          "WHERE kind=? AND project_id=? AND message_id=? ORDER BY artifact_id DESC",
                          (KIND_BUNDLE, pid, root)):
        meta = strict_json(row["meta"])
        if not isinstance(meta, dict) or not semantic_store.valid_fingerprint(meta.get("fingerprint")):
            return None
        prior = meta.get("policy_fingerprint")
        external = row["model"] == jev.model_in_use(scfg)
        if meta["fingerprint"] != fp or (external and prior != external_policy):
            if carry is not None:
                continue
            # Only the state sent to the judge matters here. Neither the
            # reply count nor the verdict thresholds are part of that state.
            saved = strict_json(row["content"])
            if semantic_store.jev_state(saved, targets[0]) != semantic_store.jev_state(bundle, targets[0]):
                continue
            registry = saved.get("registry_version")
            if registry != jev.REGISTRY_VERSION:
                # Neither answers nor partial pages cross a registry boundary.
                # Verify the old job, then let the ordinary new-job guards run.
                if not isinstance(registry, str) or not registry:
                    return None
                if "fallback_from_policy" in meta:
                    if prior != local_policy or not semantic_store.fallback_judge_matches(candidate, row["model"], meta):
                        return None
                    owner = candidate
                elif external:
                    owner = scfg
                else:
                    return None
                reservation = _judge_usage_id(db, token, payload, after_bundle=row["artifact_id"])
                if not _completed_policy(db, row, meta, bundle, owner, after=reservation or 0, registry=registry):
                    return None
                retired = meta["fingerprint"], prior, registry
                break
            if prior == local_policy or semantic_store.fallback_judge_matches(candidate, row["model"], meta):
                carry = row, meta
            elif "fallback_from_policy" in meta:
                if not _completed_local_policy(db, row, meta, bundle, candidate):
                    return None
                completed.add(prior)
            elif external or prior == external_policy:
                reservation = _judge_usage_id(db, token, payload, after_bundle=row["artifact_id"])
                if reservation is not None:
                    if prior != external_policy:
                        return scfg if _completed_policy(
                            db, row, meta, bundle, scfg, after=reservation, registry=registry) else None
                    if not _external_progress_recorded(db, token, payload, row, meta["fingerprint"], prior, targets):
                        return None
                    reserved_fp = meta["fingerprint"]
                    break  # An older bundle cannot release this reservation.
            continue
        if "fallback_from_policy" in meta:
            if meta.get("policy_fingerprint") != local_policy:
                if not _completed_local_policy(db, row, meta, bundle, candidate):
                    return None
                completed.add(meta["policy_fingerprint"])
                continue
            if not semantic_store.fallback_judge_matches(candidate, row["model"], meta):
                return None
            selected = semantic_store.bundle_policy(db, bundle, scfg, policy=local_policy)
            if selected is None or carry is None:
                return selected
            # A reply count can go back to its original value. Its existing
            # bundle proves the policy, but a later one may have more answers.
            if (has_judge_usage(db, token, payload, after_bundle=carry[0]["artifact_id"])
                    or cloud_request_guard.owns_any_request(db, route="semantic_backlog", project_id=pid,
                                                           message_ids=targets)):
                return None
            pages = _local_progress(db, *carry, bundle, selected, returning=True)
            if pages is None:
                return None
            if pages:
                return {**selected, "_resume_local_bundle": (carry[0]["artifact_id"], row["artifact_id"])}
            return selected
        if row["model"] == jev.model_in_use(candidate):
            # An old local job may continue under the very same local default.
            # Do not relabel it as an automatic switch or send it to Jev.
            if (implicit_local is None or has_judge_usage(db, token, payload, after_bundle=row["artifact_id"])
                    or cloud_request_guard.owns_any_request(db, route="semantic_backlog", project_id=pid,
                                                           message_ids=targets)
                    or _local_progress(db, row, meta, bundle, implicit_local) is None):
                return None
            return implicit_local
        if not external or not _external_progress_recorded(db, token, payload, row, fp, external_policy, targets):
            return None
        return scfg
    if reserved_fp is not None:
        # Re-registration changed the generation, not the request. An external
        # reservation without a stored answer cannot be replayed by either judge.
        rows = semantic_store._assessment_history_rows(db, pid, targets)
        for mid in targets:
            history = rows.get(mid, ())
            primary, _ = semantic_store._primary_assessment_history(
                db, pid, mid, reserved_fp, external_policy, rows=history)
            if not _reusable_primary(db, bundle, mid, reserved_fp, external_policy, scfg, history, primary):
                return None
        return scfg
    if carry is not None:
        if has_judge_usage(db, token, payload, after_bundle=carry[0]["artifact_id"]):
            return None
        if not _completed_local_policy(db, *carry, bundle, candidate, carry=True):
            if not _local_progress(db, *carry, bundle, candidate):
                return None
            candidate = {**candidate, "_resume_local_bundle": (carry[0]["artifact_id"], None)}
    elif not unavailable and not completed and not retired:
        return scfg
    if (completed or retired) and not unavailable and has_judge_usage(db, token, payload):
        return None
    # A failed rebind is still a continuation of the proven local job.
    # The queue already enforces the retry limit before selecting a judge.
    if (token.attempts and "_resume_local_bundle" not in candidate) or "retry_command_id" in payload:
        return None
    if cloud_request_guard.owns_any_request(db, route="semantic_backlog", project_id=pid,
                                           message_ids=targets):
        return None
    # Do not spend a second judgment on a request still usable after a
    # metadata-only change, or replace stages left without their bundle.
    kinds = semantic_policy.RETIRE_PROGRESS_KINDS
    for row in db.execute(
            f"SELECT kind,message_id,meta FROM artifacts WHERE project_id=? AND kind IN ({','.join('?' * len(kinds))}) "
            f"AND message_id IN ({','.join('?' * len(targets))})", (pid, *kinds, *targets)):
        meta = strict_json(row["meta"])
        if isinstance(meta, dict) and meta.get("fingerprint") == fp and meta.get("policy_fingerprint") in completed:
            continue
        if not isinstance(meta, dict) or meta.get("fingerprint") == fp:
            return None
        if retired == (meta.get("fingerprint"), meta.get("policy_fingerprint"), meta.get("registry")):
            continue
        if (row["kind"] == semantic_policy.KIND_ASSESS and meta.get("jev_input")
                and meta["jev_input"] == semantic_store.assessment_input(bundle, row["message_id"], scfg)):
            return None if carry else scfg
    return candidate if unavailable or carry else scfg


def job_execution_generation(scfg):
    """A per-job judge changes evidence, never the queue's execution contract."""
    return scfg.get("_fallback_execution_generation") or runtime.execution_generation(scfg)


def judgment_stage(ledger, scfg, stage, cfg_path):
    """A local attempt sends nothing to Jev, but cannot bypass a standing stop or expiry."""
    if semantic_policy.automatic_local_job(scfg) and stage in runtime.JEV_SEND_STAGES:
        try:
            semantic_jev_window.check_standing_stop(ledger)
            semantic_jev_window._jev_window_check(config_path=cfg_path)
        except jev.JevError:
            raise runtime.RuntimeOff(stage + ":jev_unverified") from None
        return "local_judge"
    return stage


class JobRun:
    """One semantic job pass: its bound inputs, guarded transports and the outcome flags its steps share."""

    def __init__(self, ledger, scfg, job, jev_client, llm_fn, deadline, *,
                 cfg_path, config_generation, reserve_fn, lane,
                 jev_transport, jev_timing, diagnostics, shadow_stats, jev_skip):
        self.ledger = ledger
        self.scfg = scfg
        self.job = job
        self.jev_client = jev_client
        self.llm_fn = llm_fn
        self.cfg_path = cfg_path
        self.config_generation = config_generation
        self.reserve_fn = reserve_fn
        self.lane = lane
        self.jev_transport = jev_transport
        self.jev_timing = jev_timing
        self.diagnostics = diagnostics
        self.shadow_stats = shadow_stats
        self.jev_skip = jev_skip
        self.pid, self.root = job["project_id"], job["message_id"]
        if jev_skip is not None:
            diagnostics["jev_skip_reason"] = jev_skip
        self.token = runtime.JobToken.from_row(job)
        self.deadline = runtime.job_deadline(scfg, deadline)
        # Stages and their result guards keep the job deadline. In the backlog
        # lane every unlocked transport (local model and Jev) must end a commit
        # reserve earlier, so its result can wait out a tick's hold on the run
        # lock and still be written in time.
        self.transport_deadline = self.deadline - (_backlog_commit_reserve(scfg)
                                                   if lane == "backlog" else 0.0)
        self.pl = None
        self.targets = None
        self.bundle = None
        self.fp = None
        self.policy = None
        self.all_targets = []
        self.members = {}
        self.fact_source = "legacy"
        self.facts_by_target: dict[int, list] = {}
        self.v2_docs_by_target: dict[int, dict] = {}
        self.coverage_by_target: dict[int, list] = {}
        self.detail_findings: dict[int, list] = {}
        self.verdicts: dict[int, dict] = {}
        self.incomplete = False
        self.hard_fail = False   # non-retryable Jev error — bound the retries
        self.not_sent = None     # a summary/repair could not dispatch
        self.retryable_failure = False
        self.resource_wait = False
        self.results = {}
        self.held_empty_targets = set()
        self.held_member_targets = {}    # target -> the member-bound refusal that held it

    def open(self):
        """Load the payload and the thread bundle; returns the outcome when the job cannot run."""
        pl = self.pl = loads_dict(self.job["payload"])
        if pl is None or not is_current(pl):
            return "failed"
        targets = self.targets = pl.get("targets", [self.root])
        if targets is None:
            return "failed"
        try:
            self.bundle = semantic_store.thread_bundle(self.ledger.db, self.pid, self.root, targets)
        except ValueError:
            return "failed"
        if self.bundle is None:
            # source vanished — nothing to preserve for it; mark done so
            # the row does not re-run as a no-op on every drain
            return "done" if runtime.transition(self.ledger, self.token, "done") \
                else "stale"
        self.fp = self.bundle["source_fingerprint"]
        self.policy = policy_fingerprint(self.scfg)
        return None

    def current_source_fp(self):
        fresh = semantic_store.thread_bundle(self.ledger.db, self.pid, self.root,
                                             self.targets or [self.root])
        return fresh["source_fingerprint"] if fresh else None

    def guard(self, stage):
        ledger, scfg, fp = self.ledger, self.scfg, self.fp
        try:
            if self.jev_skip is not None and not local_judge(scfg):
                # Even a skipped external call must not bypass a malformed/expired
                # authorization window or an unreadable usage ledger. A local
                # judgment has neither an external window nor external spend to verify.
                try:
                    semantic_jev_window.verify_jev_skip(ledger, self.jev_skip, scfg, lane=self.lane,
                                                        cfg_path=self.cfg_path)
                except (jev.JevError, ValueError, sqlite3.Error):
                    raise runtime.RuntimeOff(stage + ':jev_unverified') from None
            runtime.guard(
                ledger, self.token, deadline=self.deadline,
                expected_config_generation=self.config_generation,
                expected_execution_generation=job_execution_generation(scfg),
                require_patient=semantic_policy.automatic_local_job(scfg),
                expected_mode=scfg["mode"], cfg_path=self.cfg_path,
                load_cfg=load_config, parse_cfg=runtime_config,
                source_fingerprint=fp, current_source=self.current_source_fp,
                stage=judgment_stage(ledger, scfg, stage, self.cfg_path))
        except runtime.RuntimeStale as error:
            # Keep the stale marker bound to the worker's original
            # fingerprint.  A fresh bundle must never be used to label an
            # old worker's result.
            if error.stage.endswith(":source"):
                ledger.artifact_add(
                    KIND_AUDIT,
                    json.dumps({"status": "STALE", "findings": [],
                                "target_message_id": self.root},
                               ensure_ascii=False),
                    project_id=self.pid, message_id=self.root, model=jev.model_in_use(scfg),
                    meta={VERSION_KEY: CURRENT_VERSION, "inference_requests": semantic_transport.inference_requests(), "fingerprint": fp, "policy_fingerprint": self.policy, "schema": SCHEMA_VERSION,
                          "registry": jev.REGISTRY_VERSION, "audit_status": "STALE",
                          "technical_status": "stale"})
            raise

    def owner_guard(self, stage):
        runtime.owner_guard(self.ledger, self.token, source_fingerprint=self.fp,
                            current_source=self.current_source_fp, stage=stage)

    def admit(self):
        """Admission guard and the unbounded-job hold; returns the outcome when held."""
        self.guard("admission")
        if cohort.hold_unbounded_job(self.ledger, self.job):
            return "failed"
        return None

    def bind_transports(self):
        """Route every actual Jev/local-model boundary through the same identity check."""
        # A real Jev client additionally gets a hook before each internal
        # retry attempt and a durable reservation immediately before the POST.
        scfg = self.scfg
        raw_jev_client = self.jev_client
        self.llm_fn = runtime.guarded_llm(
            # a backlog worker owns its slot: one long-output call may use the
            # transport deadline instead of burning 600 s per attempt (2026-10-10)
            self.llm_fn, self.guard, self.transport_deadline,
            timeout_cap=None if self.lane == "backlog" else semantic_transport.LLM_TIMEOUT,
            # the shared follow-up reserve or two thirds of the per-job budget,
            # whichever is smaller — a call that cannot fit defers the pass
            # instead of overrunning it
            call_reserve=min(runtime.LLM_CALL_RESERVE_S,
                             float(scfg["job_budget_seconds"]) * 2 / 3))
        local_judge_transport = None
        if getattr(raw_jev_client, "uses_jev_window", True) is False:
            # The local judge is another use of this job's guarded local-model
            # path, never an external transport with a Jev timing/lock lane.
            # Keep the shared client unmutated: another job binds its own guard.
            def local_judge_transport(_generate, prompt, timeout):
                kwargs = {"timeout": timeout}
                max_tokens = getattr(raw_jev_client, "max_tokens", None)
                if max_tokens is not None:
                    kwargs["max_tokens"] = max_tokens
                return self.llm_fn(prompt, **kwargs)
        self.jev_client = runtime.bind_jev(
            raw_jev_client, self.guard, self.reserve_fn,
            cutoff=self.transport_deadline if self.lane == "backlog" else None,
            transport=(local_judge_transport if local_judge_transport is not None else self.jev_transport),
            timing=self.jev_timing, config_path=self.cfg_path,
            check_stop=lambda: semantic_jev_window.check_standing_stop(self.ledger, retryable=True))

    def _rebind_pages_tx(self, artifact_id, return_id):
        """Re-read progress and attach it atomically to the new source identity."""
        import cloud_request_guard
        db = self.ledger.db
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        self.guard("assessment_carry")
        row = db.execute("SELECT artifact_id,model,meta,content FROM artifacts WHERE kind=? "
                         "AND project_id=? AND message_id=? ORDER BY artifact_id DESC LIMIT 1",
                         (KIND_BUNDLE, self.pid, self.root)).fetchone()
        if (row is None or row["artifact_id"] != artifact_id
                or has_judge_usage(db, self.token, self.pl, after_bundle=artifact_id)
                or cloud_request_guard.owns_any_request(db, route="semantic_backlog", project_id=self.pid,
                                                       message_ids=self.targets)):
            raise runtime.RuntimeStale("assessment_carry")
        if return_id is not None:
            # A revoked destination must never become a first-time carry.
            target = db.execute("SELECT model,meta,content FROM artifacts WHERE artifact_id=? AND kind=? "
                                "AND project_id=? AND message_id=?", (return_id, KIND_BUNDLE, self.pid, self.root)).fetchone()
            proof = strict_json(target["meta"]) if target else None
            if (not isinstance(proof, dict) or proof.get("fingerprint") != self.fp
                    or proof.get("policy_fingerprint") != self.policy
                    or not semantic_store.fallback_judge_matches(self.scfg, target["model"], proof)
                    or not _saved_targets(target, proof, self.bundle, same_targets=True)):
                raise runtime.RuntimeStale("assessment_carry")
        pages = _local_progress(db, row, strict_json(row["meta"]), self.bundle, self.scfg, returning=return_id is not None)
        if not pages:
            raise runtime.RuntimeStale("assessment_carry")
        for mid, page in pages.items():
            meta = page["meta"]
            self.ledger.artifact_add_tx(
                semantic_policy.KIND_ASSESS, json.dumps(page["content"], ensure_ascii=False),
                project_id=self.pid, message_id=mid, model=page["model"],
                meta={**meta, "fingerprint": self.fp, "carried_fingerprint": meta["fingerprint"], "jev_requests": 0})

    def record_bundle(self):
        """Record a new input or checkpoint transfer and select the targets with a full body."""
        pl, bundle, scfg = self.pl, self.bundle, self.scfg
        root, fp, policy = self.root, self.fp, self.policy
        # provenance on the recorded bundle (spec §12.1): which stored
        # origin event / capture path this evaluation descends from
        origin = pl.get("origin") if isinstance(pl.get("origin"), dict) \
            else {}
        bundle["origin_event_id"] = origin.get("event_id")
        bundle["capture_origin"] = origin.get("source")
        if "_resume_local_bundle" in scfg or current_artifact(self.ledger.db, KIND_BUNDLE, root, fp, policy) is None:
            with self.ledger.db:
                if "_resume_local_bundle" in scfg:
                    self._rebind_pages_tx(*scfg["_resume_local_bundle"])
                # Record the new owner of the checkpoint even when this fingerprint
                # occurred before, so another interruption resumes the latest page.
                self.ledger.artifact_add_tx(
                    KIND_BUNDLE, json.dumps(bundle, ensure_ascii=False, separators=(',', ':')),
                    project_id=self.pid, message_id=root, model=jev.model_in_use(scfg),
                    meta={VERSION_KEY: CURRENT_VERSION, "inference_requests": semantic_transport.inference_requests(),
                          "fingerprint": fp, "policy_fingerprint": policy, "schema": SCHEMA_VERSION,
                          **(semantic_policy.judge_meta(scfg) if "_fallback_from_policy" in scfg else {})})
        self.all_targets = [t for t in (self.targets or [root])
                            if any(m["message_id"] == t
                                   and m['body_state'] == 'full' and m['body_original']
                                   for m in bundle["members"])]
        self.members = {m["message_id"]: m for m in bundle["members"]}
        self.fact_source = scfg.get("fact_source", "legacy")

    def activate_skip(self, reason):
        self.jev_skip = reason
        self.jev_client = None
        self.diagnostics["jev_skip_reason"] = reason
        self.guard("jev_skip")

    def skip_jev(self, reason, stage):
        """Continue the pass without Jev for the given reason, guarded at ``stage``."""
        self.jev_skip = reason
        self.diagnostics["jev_skip_reason"] = reason
        self.jev_client = None
        self.guard(stage)

    def assessment_outcome(self):
        """Outcome of a pass that stopped before any summary was attempted."""
        if (self.held_member_targets and set(self.held_member_targets) == set(self.all_targets)
                and not self.hard_fail and not self.retryable_failure and self.not_sent is None):
            # Every target met its own member-bound refusal before any summary:
            # the drain can judge the hold of a multi-target job from them.
            self.diagnostics["held_target_codes"] = dict(self.held_member_targets)
        if self.hard_fail:
            return "failed"
        if self.retryable_failure:
            # deterministic failure (e.g. protocol_error, oversized
            # payload) — deferring forever would burn a Jev call every
            # tick on an input that can never pass; bounded retry ends
            # 'failed' where status_report can surface it
            return "retry"
        return "deferred"
