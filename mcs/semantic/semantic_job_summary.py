"""意味解析ジョブの要約段: 確定済み監査の再利用、要約の取得、監査前の候補保存を対象ごとに行う。"""
from __future__ import annotations
import functools
import json
import time
from inference_version import CURRENT_VERSION, VERSION_KEY
import mcs_util
import semantic_facts
import semantic_publication as v4
import semantic_runtime as runtime
import semantic_store
import semantic_summary_chunks
import semantic_transport
from semantic_policy import (KIND_AUDIT, KIND_CANDIDATE, KIND_REPAIR, KIND_SUMMARY,
                             KIND_SUMMARY_FORMAT_REPAIR, SCHEMA_VERSION)
from semantic_store import current_artifact
from semantic_summary_stages import (
    _claim_input_binding,
    _current_pair_newest,
    _empty_repair_candidate,
    _summarize_observed,
    _summary_producer,
    _summary_provenance,
    _summary_row_receipt,
    _why,
)
from semantic_job_run import NEXT, STOP, _fact_kind, _fixed_stop_reason
from semantic_job_audit import TargetAudit, audit_target


def _bound_candidate(db, scfg, pid, mid, fp, policy, revision, facts):
    """The current candidate when it was written from the facts current now and
    not rejected by its audit, else None.

    A repair reserved after the candidate means its audit rejected it (the
    repaired text is not a candidate); an empty-repair candidate is written
    after its own reservation and stays usable."""
    candidate = current_artifact(db, KIND_CANDIDATE, mid, fp, policy, include_model=True)
    repair = semantic_store.current_row_id(db, KIND_REPAIR, mid, fp)
    if candidate is None or not semantic_summary_chunks.row_current(candidate["meta"]) or (repair is not None and repair > semantic_store.current_row_id(
            db, KIND_CANDIDATE, mid, fp, policy)) or not semantic_store.built_over_current_facts(
            db, KIND_CANDIDATE, mid, fp, policy, candidate["meta"].get("claim_input_binding"),
            _claim_input_binding(pid, mid, fp, policy, revision, candidate["content"], facts),
            _fact_kind(scfg)):
        return None
    return candidate


def _summary_built_over_current(db, scfg, pid, mid, fp, policy, revision, summary, facts, doc, *,
                                keep_pair=False):
    """Whether the current stored summary was built over the inputs current now.

    Judged on every attempt from durable state. Its claims must be bound to
    the current facts by the audit written with it (a later PENDING stub
    cannot erase that record). A summary reused as is (including a kept SKIPPED pair)
    was also rendered and published with a fact document, which must be the
    current one; any other summary is re-rendered from the current document
    when it is re-audited."""
    audit = semantic_store.paired_audit(db, mid, fp, policy)
    if not semantic_store.built_over_current_facts(
            db, KIND_SUMMARY, mid, fp, policy, audit["meta"].get("claim_input_binding") if audit else None,
            _claim_input_binding(pid, mid, fp, policy, revision, summary["content"], facts),
            _fact_kind(scfg)):
        return False
    if doc is None or (not keep_pair and summary["meta"].get("audit_status") not in ("PASS", "NEEDS_REVIEW")):
        return True
    found, published = v4.published_doc_hash(db, mid, fp, policy)
    if found:
        return published == semantic_facts.doc_hash(doc)
    return not semantic_store.facts_rewritten_after(
        db, _fact_kind(scfg), mid, fp, semantic_store.current_row_id(db, KIND_SUMMARY, mid, fp, policy))


# Failures a format repair cannot help: a length stop has its own bounded retry, and a
# cloud request that failed returned no answer whose format could be repaired; another
# paid send of the same summary would only fail the same way.
_NO_FORMAT_REPAIR_FAILURES = frozenset({"length_stop", "long_ceiling", "cloud_failed"})


def _format_repair_spent(db, mid, fp, policy) -> bool:
    """Whether this summary meaning generation already reserved its one format repair."""
    reserved = current_artifact(db, KIND_SUMMARY_FORMAT_REPAIR, mid, fp, policy)
    return reserved is not None and semantic_summary_chunks.row_current(reserved["meta"])


def _generation_repair_spent(db, mid, fp, policy, prev_audit) -> bool:
    """Whether the summary of this meaning generation already spent its one audit repair.

    A repair marker or audit written before this generation's first candidate
    snapshot repaired a summary of an earlier generation, not this one."""
    floor = _generation_floor(db, mid, fp, policy)
    marker = semantic_store.current_row_id(db, KIND_REPAIR, mid, fp)
    audit_id = semantic_store.current_row_id(db, KIND_AUDIT, mid, fp, policy)
    return bool((marker is not None and (floor is None or marker > floor))
                or (prev_audit and prev_audit["meta"].get("repair_count", 0) >= 1
                    and (floor is None or (audit_id is not None and audit_id > floor))))


def _generation_floor(db, mid, fp, policy):
    """Row id that starts this summary meaning generation for one input.

    None in generation 1 (every row counts, as before). From generation 2 on,
    the first candidate snapshot of this generation; before it exists every
    row belongs to an earlier generation (an id above all rows)."""
    if semantic_summary_chunks.summary_meaning_generation() == 1:
        return None
    from inference_version import is_current
    from mcs_util import loads_dict
    for row in db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind=? AND message_id=? "
                          "ORDER BY artifact_id", (KIND_CANDIDATE, mid)):
        meta = loads_dict(row["meta"])
        if (meta is not None and is_current(meta) and meta.get("fingerprint") == fp
                and meta.get("policy_fingerprint") == policy
                and semantic_summary_chunks.row_current(meta)):
            return row["artifact_id"]
    found = db.execute("SELECT MAX(artifact_id) FROM artifacts").fetchone()[0]
    return (found or 0) + 1


def _output_overlong_failure(error: dict) -> bool:
    """Whether this length failure already exhausted the backend's bounded output retry."""
    failure = error.get("llm_failure")
    if failure == "long_ceiling":
        return True
    if failure != "length_stop":
        return False
    detail = error.get("llm_failure_detail") or {}
    return detail.get("backend") == "cloud" \
        or detail.get("backend") == "local" and detail.get("length_level", 0) >= 2


def _refund_format_repair(db, reservation_id):
    """Release only this attempt's unsent format repair."""
    with db:
        db.execute("DELETE FROM artifacts WHERE artifact_id=?", (reservation_id,))


def _obtain_summary(ledger, scfg, bundle, llm_fn, guard, pid, mid, fp, policy,
                    facts, verdicts, existing, deadline, *, diagnostics: dict):
    """Stored, candidate, or freshly generated summary for one target, with
    the one reserved format repair.

    Returns (summary, summary_reason, summary_error, sent_error, producer): sent_error
    is the LLMNotSent/RuntimeBudget stop that left no summary, else None;
    any other runtime guard error propagates."""
    sent_error = None
    summary_reason = None
    summary_error = {}
    revision = next(m["revision"] for m in bundle["members"] if m["message_id"] == mid)
    producer = {"providers": [], "complete": False}
    if existing is not None:
        summary = existing["content"]
        producer = _summary_producer(existing, fp, policy, revision, db=ledger.db, bundle=bundle,
                                     project_id=pid, message_id=mid,
                                     generation=functools.partial(runtime.execution_generation, scfg))
        if existing["meta"].get("input_oversize"):
            summary["_input_oversize"] = True
        if existing["meta"].get("output_overlong"):
            summary["_output_overlong"] = True
    else:
        candidate = _bound_candidate(ledger.db, scfg, pid, mid, fp, policy, revision, facts)
        if candidate and candidate["meta"].get("publication_mode") == scfg["summary_mode"]:
            summary = candidate["content"]
            producer = _summary_producer(candidate, fp, policy, revision, db=ledger.db, bundle=bundle,
                                         project_id=pid, message_id=mid,
                                         generation=functools.partial(runtime.execution_generation, scfg))
        else:
            format_repair_id = None
            try:
                part_store = semantic_summary_chunks.PartStore(
                    ledger, pid, mid, fp, policy, revision, guard,
                    publication_mode=scfg["summary_mode"])
                (summary, summary_reason), producer = _summarize_observed(
                    llm_fn, bundle, mid, facts, verdicts.get(mid, {}),
                    deadline=deadline, return_reason=True,
                    error_out=summary_error, part_store=part_store)
                first_error_code = summary_error.get("code")
                if summary is None and summary_reason == "model" \
                        and first_error_code \
                        and summary_error.get("llm_failure") not in _NO_FORMAT_REPAIR_FAILURES \
                        and not _format_repair_spent(ledger.db, mid, fp, policy):
                    if diagnostics.get("summary_validation_error") is None:
                        diagnostics["summary_validation_error"] = summary_error["code"]
                    guard("summary_format_repair_reservation")
                    format_repair_id = ledger.artifact_add(
                        KIND_SUMMARY_FORMAT_REPAIR,
                        json.dumps({"target_message_id": mid}),
                        project_id=pid, message_id=mid,
                        model=semantic_transport.llm_model(),
                        meta={VERSION_KEY: CURRENT_VERSION, "inference_requests": semantic_transport.inference_requests(), "fingerprint": fp, "policy_fingerprint": policy,
                              "repair_count": 1, **semantic_summary_chunks.generation_meta()})
                    format_dispatch = runtime.RepairDispatch(llm_fn)
                    (summary, summary_reason), producer = _summarize_observed(
                        format_dispatch, bundle, mid, facts, verdicts.get(mid, {}),
                        format_repair=first_error_code,
                        deadline=deadline, return_reason=True,
                        error_out=summary_error, part_store=part_store)
                    if summary is None and summary_reason == "deadline" and not format_dispatch.sent:
                        _refund_format_repair(ledger.db, format_repair_id)
                if summary is None and summary_reason == "model" \
                        and _output_overlong_failure(summary_error):
                    import semantic_llm
                    summary = semantic_llm._output_overlong_stub(bundle, mid)
            except runtime.RuntimeGuardError as e:
                if format_repair_id is not None and format_dispatch.refundable(e):
                    _refund_format_repair(ledger.db, format_repair_id)
                if not isinstance(e, (runtime.LLMNotSent, runtime.RuntimeBudget)):
                    raise
                # the local model never got (or ran out of budget
                # for) this target's request: stop here like any
                # incomplete pass, so targets already audited are
                # still committed below; re-raised for _process_job
                sent_error = e
                summary, summary_reason = None, "not_sent"
    return summary, summary_reason, summary_error, sent_error, producer



def summarize_targets(run):
    """Summarize and audit every target whose facts are ready, in order.

    A TERMINAL audit (PASS/NEEDS_REVIEW) for THIS fingerprint is reused — its
    notification intent was already committed atomically. A PENDING one is
    NOT final: the stored summary is re-audited so a mid-audit outage can
    never wedge the thread on a stale PENDING marker (AT-058)."""
    for mid, facts in run.facts_by_target.items():
        semantic_transport.set_inference_target(mid, "summary")
        run.diagnostics["target"] = mid
        if run.scfg["summary_mode"] == "off":
            continue
        control, target = _prepare_target(run, mid, facts)
        if control == STOP:
            break
        if control == NEXT:
            continue
        if audit_target(run, target) == STOP:
            break
    run.diagnostics.pop("target", None)


def _verified_size_stub(run, mid, revision, facts, old, audit):
    """Replay the exact no-claims size failure and verify its durable audit receipt."""
    import semantic_llm
    import semantic_render
    from semantic_audit_rules import audit_code

    db, pid, fp, policy = run.ledger.db, run.pid, run.fp, run.policy
    sm, am = old["meta"], audit["meta"]
    generation = sm.get(semantic_summary_chunks.META_KEY, 1)
    if type(generation) is not int or not 1 <= generation < semantic_summary_chunks.summary_meaning_generation():
        return False
    for meta in (sm, am):
        if (meta.get("audit_status") != "NEEDS_REVIEW" or meta.get("target_revision") != revision
                or meta.get("publication_mode") != run.scfg["summary_mode"] or meta.get("schema") != SCHEMA_VERSION
                or meta.get("stale") or meta.get("invalidated")):
            return False
    if (not _current_pair_newest(db, pid, mid, fp, policy, audit)
            or semantic_store.paired_audit(db, mid, fp, policy) != audit
            or type(am.get("summary_artifact_id")) is not int
            or any(type(am.get(k)) is not int or am[k] != 0 for k in ("repair_count", "jev_requests"))
            or am.get("claim_audit") != {} or am.get("claim_input_binding", False) is not None):
        return False
    if sm.get("input_oversize") is True and sm.get("output_overlong") is False:
        stub = semantic_llm._oversize_stub(run.bundle, mid)
    elif sm.get("output_overlong") is True and sm.get("input_oversize") is False:
        stub = semantic_llm._output_overlong_stub(run.bundle, mid)
    else:
        return False
    findings = audit_code(run.bundle, facts, stub)
    doc = None
    if run.fact_source == "canonical":
        doc = v4.target_doc(db, mid, fp, run.v2_docs_by_target)
        if doc is None:
            return False
        semantic_render.apply_mandatory_render(stub, findings, "NEEDS_REVIEW", doc)
    if any(f["code"] not in ("input_oversize", "output_overlong", "fact_dropped") for f in findings):
        return False
    stub["audit_status"] = "NEEDS_REVIEW"
    expected = {k: v for k, v in stub.items() if not k.startswith("_")}
    receipt = {"status": "NEEDS_REVIEW", "findings": findings, "target_message_id": mid}
    return (old["content"] == expected and audit["content"] == receipt
            and am.get("summary_hash") == mcs_util.payload_hash(expected)
            and am.get("audit_content_hash") == mcs_util.payload_hash(receipt)
            and _summary_built_over_current(db, run.scfg, pid, mid, fp, policy, revision, old, facts, doc))


def _summary_redo_targets(pl):
    """Targets a generation-only replay redoes (payload summary_redo_targets), or None for all.

    Only a reprocess-only payload carries the list (the seed drops it for any
    other input); an unreadable list redoes every target."""
    redo = pl.get("summary_redo_targets") if isinstance(pl, dict) and pl.get("reprocess_only") is True else None
    if not isinstance(redo, list) or any(type(mid) is not int or mid < 1 for mid in redo):
        return None
    return frozenset(redo)


def _kept_earlier_pair(run, mid, existing, prev_audit, facts) -> bool:
    """Whether an earlier-generation pair is kept as is by a generation-only replay.

    The post is not one the replay redoes, the summary is no size stub, and
    the pair was built over the current facts. PASS and SKIPPED must also
    pass their own send-gate checks. Never audit an old summary again."""
    redo = _summary_redo_targets(run.pl)
    if (redo is None or mid in redo or prev_audit is None
            or existing["meta"].get("input_oversize") or existing["meta"].get("output_overlong")):
        return False
    status = prev_audit["meta"].get("audit_status")
    if status not in ("PASS", "NEEDS_REVIEW", "SKIPPED"):
        return False
    revision = run.members[mid]["revision"]
    doc = v4.target_doc(run.ledger.db, mid, run.fp, run.v2_docs_by_target) if run.fact_source == "canonical" else None
    if run.fact_source == "canonical" and doc is None:
        return False
    if not _summary_built_over_current(
            run.ledger.db, run.scfg, run.pid, mid, run.fp, run.policy, revision, existing, facts,
            doc, keep_pair=True):
        return False
    if status == "NEEDS_REVIEW":
        return True
    import semantic_send_gate
    verify = (semantic_send_gate.verified_skipped_summary_current if status == "SKIPPED"
              else semantic_send_gate.passed_summary_current)
    return verify(
        run.ledger.db, run.pid, mid, run.fp, run.policy, revision, run.scfg["summary_mode"],
        bundle=run.bundle, fact_source=run.fact_source)


def _reuse_pair(run, mid, summary, audit):
    """Keep the stored status and findings for publication without writing another pair."""
    run.results[mid] = {"summary": summary["content"],
                        "status": audit["meta"]["audit_status"],
                        "findings": list(audit["content"].get("findings") or []),
                        "repaired": False, "fresh": False}
    return NEXT, None


def _prepare_target(run, mid, facts):
    """Reuse a terminal audit, or obtain the summary to audit and keep its pre-audit snapshot.

    Returns (control, target): target is the TargetAudit to audit when control is None."""
    ledger, scfg, pid, fp, policy = run.ledger, run.scfg, run.pid, run.fp, run.policy
    members = run.members
    existing = current_artifact(ledger.db, KIND_SUMMARY, mid, fp, policy, include_model=True)
    raw_prev_audit = current_artifact(ledger.db, KIND_AUDIT, mid, fp, policy)
    prev_audit = raw_prev_audit
    if existing and existing["meta"].get("publication_mode") != scfg["summary_mode"]:
        existing = None
        prev_audit = None
    superseded = False
    superseded_summary_id = None
    if existing is not None and not semantic_summary_chunks.row_current(existing["meta"]):
        if _kept_earlier_pair(run, mid, existing, prev_audit, facts):
            return _reuse_pair(run, mid, existing, prev_audit)
        # A summary of an earlier meaning generation stays the current, shown
        # result until its replacement is written. It is regenerated, never
        # re-audited, and its audit and spent repairs belong to it. Only a
        # generation-only replay reuses one as is, for a post it does not
        # redo (_kept_earlier_pair); every other replay regenerates them all.
        superseded = True
        old_summary = existing
        superseded_summary_id = semantic_store.current_row_id(ledger.db, KIND_SUMMARY, mid, fp, policy)
        existing = None
        prev_audit = None
    revision = members[mid]["revision"]
    if existing is not None and not _summary_built_over_current(
            ledger.db, scfg, pid, mid, fp, policy, revision, existing, facts,
            v4.target_doc(ledger.db, mid, fp, run.v2_docs_by_target) if run.fact_source == "canonical" else None):
        # A summary of earlier facts or of an earlier fact document (a
        # cloud one over redone local facts) is regenerated, never
        # re-verified, re-audited or deferred; its spent repair stays
        # recorded on prev_audit.
        existing = None
    prev_status = (prev_audit["meta"].get("audit_status")
                   if prev_audit else None)
    pass_unverified = (superseded and raw_prev_audit is None) or (
        existing is None and prev_status == "NEEDS_REVIEW")
    if existing is not None and prev_status == "PASS":
        import semantic_send_gate
        if not semantic_send_gate.passed_summary_current(
                ledger.db, pid, mid, fp, policy, members[mid]["revision"],
                scfg["summary_mode"], bundle=run.bundle, fact_source=run.fact_source):
            # A PASS whose pair cannot be verified (e.g. an audit stored
            # without its summary id or claim binding) is not reused: like
            # a PENDING one, the stored summary is audited again over the
            # facts current now, and only that new pair can publish it; a
            # skipped re-audit cannot clear it (as for an unbound PENDING).
            prev_status = None
            pass_unverified = True
    if existing is not None and prev_status in ("PASS", "NEEDS_REVIEW"):
        return _reuse_pair(run, mid, existing, prev_audit)
    if time.monotonic() > run.deadline - 5:
        run.incomplete = True
        return STOP, None
    empty_reason = {}
    recovered, empty_reserved = _empty_repair_candidate(
        ledger.db, pid, mid, fp, policy, members[mid]['revision'], scfg['summary_mode'], facts,
        reason_out=empty_reason, fact_kind=_fact_kind(scfg), bundle=run.bundle,
        generation=functools.partial(runtime.execution_generation, scfg),
        min_repair_id=superseded_summary_id)
    if empty_reserved and recovered is None:
        _why(run.diagnostics, _fixed_stop_reason(empty_reason.get('code'), 'empty_repair_unverified'))
        run.held_empty_targets.add(mid)
        run.incomplete = run.resource_wait = True
        return NEXT, None
    if recovered is not None:
        summary, producer = recovered['content'], recovered['producer']
        summary_reason, summary_error, sent_error = None, {}, None
    else:
        summary, summary_reason, summary_error, sent_error, producer = _obtain_summary(
            ledger, scfg, run.bundle, run.llm_fn, run.guard, pid, mid, fp, policy,
            facts, run.verdicts, existing, run.deadline, diagnostics=run.diagnostics)
    if sent_error is not None:
        if getattr(sent_error, "stage", None) in semantic_transport.MEMBER_HOLD_STAGES:
            # member-bound hold (own paid unit/provenance): this target
            # waits without a summary or PENDING write — later targets run
            _why(run.diagnostics, sent_error.stage)
            run.held_member_targets[mid] = sent_error.stage
            run.incomplete = run.resource_wait = True
            return NEXT, None
        run.not_sent = sent_error
    if summary is None:
        _record_summary_unavailable(run, mid, summary_reason, summary_error,
                                    keep_shown=superseded)
        run.incomplete = True
        if run.not_sent is not None:
            return STOP, None         # the model is held — later targets too
        return NEXT, None
    if run.fact_source == "canonical":
        v4.record_stage(ledger, pid, mid, fp, policy, "s6_summary",
                        "reused" if existing is not None
                        else "done")
    # Preserve the pre-audit output for the fixed-bundle comparison (§24.1).
    # It is never eligible for publication or automatic adoption.
    if existing is None and _bound_candidate(ledger.db, scfg, pid, mid, fp, policy, revision, facts) is None:
        run.guard("candidate_snapshot")
        source_receipt = _summary_row_receipt(producer)
        ledger.artifact_add(
            KIND_CANDIDATE, json.dumps(summary, ensure_ascii=False),
            project_id=pid, message_id=mid, model=source_receipt["model"],
            meta={VERSION_KEY: CURRENT_VERSION, "inference_requests": source_receipt["requests"], "fingerprint": fp, "policy_fingerprint": policy,
                  "schema": SCHEMA_VERSION, "stage": "pre_audit",
                  "publication_mode": scfg["summary_mode"],
                  "target_revision": members[mid]["revision"],
                  "claim_input_binding": _claim_input_binding(pid, mid, fp, policy, revision, summary, facts),
                  "provider_provenance": _summary_provenance(producer, fp, policy,
                                                              members[mid]["revision"], summary),
                  **semantic_summary_chunks.generation_meta()})
    # Reserve before dispatch: a crash cannot refund the repair (INV-10).
    repaired = _generation_repair_spent(ledger.db, mid, fp, policy, prev_audit)
    # Only a verified skip or a replayed size-only stub can discharge the prior check.
    # Its repair budget and summary still belong to the superseded generation.
    # A claim request may be the first operation to hit the service limit.
    if (superseded and raw_prev_audit
            and raw_prev_audit["meta"].get("audit_status") == "SKIPPED"):
        import semantic_send_gate
        if semantic_send_gate.verified_skipped_summary_current(
                ledger.db, pid, mid, fp, policy, revision, scfg["summary_mode"],
                bundle=run.bundle, fact_source=run.fact_source):
            prev_audit = raw_prev_audit
    elif (superseded and raw_prev_audit and not repaired
          and _verified_size_stub(run, mid, revision, facts, old_summary, raw_prev_audit)):
        prev_audit = raw_prev_audit
    summary["_facts"] = facts   # evidence context for the Jev audit
    return None, TargetAudit(run, mid, facts, revision, summary, producer, repaired,
                             prev_audit=prev_audit, prior_audit=raw_prev_audit,
                             pass_unverified=pass_unverified, recovered=recovered)


def _record_summary_unavailable(run, mid, summary_reason, summary_error, *, keep_shown=False):
    """Note why no summary arrived and record one PENDING audit for it.

    ``keep_shown``: the current summary is of an earlier meaning generation
    and stays shown; no PENDING audit is recorded over it."""
    ledger, fp, policy = run.ledger, run.fp, run.policy
    _why(run.diagnostics, f"summary_{summary_reason}")
    if run.diagnostics.get("summary_validation_error") is None:
        run.diagnostics["summary_validation_error"] = summary_error.get("code")
    # same dedup as the assess wait-state above: a persistent
    # local-LLM outage defers without stacking identical
    # PENDING rows on every drain
    if summary_reason == "model":
        run.retryable_failure = True
    if keep_shown:
        return
    prev_a = current_artifact(ledger.db, KIND_AUDIT, mid, fp, policy)
    if not (prev_a
            and prev_a["meta"].get("technical_status")
            == "pending"
            and prev_a["content"].get("status") == "PENDING"):
        ledger.artifact_add(
            KIND_AUDIT,
            json.dumps({"status": "PENDING",
                        "findings":
                            [{"code": "summary_unavailable"}],
                        "target_message_id": mid},
                       ensure_ascii=False),
            project_id=run.pid, message_id=mid, model=semantic_transport.llm_model(),
            meta={VERSION_KEY: CURRENT_VERSION, "inference_requests": semantic_transport.inference_requests(), "fingerprint": fp, "policy_fingerprint": policy, "schema": SCHEMA_VERSION,
                  "technical_status": "pending"})
