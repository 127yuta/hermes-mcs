"""Verify summaries and repair evidence before guarded stage persistence."""
from __future__ import annotations
import artifact_content
import mcs_util
import semantic_audit
import semantic_render
import semantic_store
import semantic_summary_chunks
import semantic_transport
import provider_registry
import itertools
import json
import hashlib
import sqlite3
from mcs_util import strict_json
from inference_version import (CURRENT_VERSION, VERSION_KEY, is_current)
import semantic_jev as jev
import semantic_runtime as runtime
from semantic_audit import audit_code
from semantic_llm import summarize
from semantic_policy import (KIND_ASSESS, KIND_AUDIT,
                             KIND_CANDIDATE, KIND_FACTS, KIND_FACTS_V2,
                             KIND_REPAIR,
                             KIND_SHADOW_V2, KIND_SUMMARY,
                             SCHEMA_VERSION)
from semantic_store import current_artifact


def _shadow_v2_generation() -> str:
    from semantic_extraction import v2_generation
    generation = v2_generation()
    contract = semantic_transport.inference_contract()
    return generation if contract is None else generation + '|producer:' + mcs_util.payload_hash(contract)


def _shadow_v2_tried(ledger, mid: int, fp: str, policy: str) -> bool:
    """This source + policy already ran the current v2 extraction in shadow
    and it stayed incomplete — a receipt, never a completed document."""
    row = current_artifact(ledger.db, KIND_SHADOW_V2, mid, fp, policy)
    return (row is not None and row["content"].get("status") == "incomplete"
            and row["meta"].get("generation") == _shadow_v2_generation())


def _jev_fail_flag(error) -> str | None:
    """Map a Jev failure onto this pass's accounting flags —
    'resource' waits (never counted against the input), 'retryable'
    retried, 'hard' stops the generation.  None when no error."""
    if error is None:
        return None
    return {"resource": "resource",
            "retry": "retryable"}.get(jev.failure_class(error), "hard")


def _job_diagnostics() -> dict:
    """Allocate code-only diagnostics owned by one served job, including QC."""
    return {"code": None, "summary_validation_error": None,
            "loops_rejected": None, "not_sent": None}


def _why(diagnostics: dict, code: str) -> bool:
    """Record ``code`` unless an earlier cause already did; returns True
    so a flag assignment can carry its reason. While a target is being
    served (``diagnostics["target"]``), its own first cause is kept too."""
    if diagnostics["code"] is None:
        diagnostics["code"] = code
    target = diagnostics.get("target")
    if target is not None:
        diagnostics.setdefault("target_codes", {}).setdefault(target, code)
    return True


def _summary_provenance(producer, fp, policy, revision, summary, jev="unknown"):
    proof = {"version": 1, "stage": "summary", "providers": producer["providers"],
            "complete": producer["complete"], "result_hash": mcs_util.payload_hash(summary),
            "source_fingerprint": fp, "policy_fingerprint": policy,
            "target_revision": revision, "jev": jev}
    if 'repair_evidence' in producer:
        proof['repair_evidence'] = producer['repair_evidence']
        if 'repair_render_phase' in producer:
            proof['repair_render_phase'] = producer['repair_render_phase']
    return proof


def _summary_cloud_producer_verified(db, bundle, pid, mid, generation, meta) -> bool:
    """Match a cloud-only summary producer to its settled semantic reservation."""
    requests = meta.get("inference_requests")
    members = bundle.get("members") if isinstance(bundle, dict) else None
    if (not isinstance(requests, list) or not all(isinstance(item, str) for item in requests)
            or not isinstance(members, list) or not members or not isinstance(generation, str)):
        return False
    # The root is structural, not the selection role: a bundle built with target
    # ids masks the root member's role to "target", so role cannot find it and
    # every cross-pass verification of a cloud-produced summary would fail.
    roots = [m.get("message_id") for m in members if isinstance(m, dict) and m.get("parent_id") is None]
    if len(roots) != 1:
        return False
    from inference_dependency_loss import source_binding
    occurrences = []
    for member in sorted((m for m in members if isinstance(m, dict)), key=lambda m: m.get("message_id")):
        member_id = member.get("message_id")
        if type(member_id) is not int:
            return False
        binding = source_binding(db, pid, member_id)
        if binding is None:
            return False
        occurrences.append((member_id, binding))
    expected_owner = {"semantic_target_id": mid, "semantic_thread_root": roots[0],
                      "semantic_source": mcs_util.payload_hash(occurrences),
                      "semantic_generation": generation, "semantic_phase": "summary"}
    import cloud_policy
    proof = meta.get("provider_provenance")
    providers = proof.get("providers") if isinstance(proof, dict) else None
    if not isinstance(providers, list) or len(providers) != 1:
        return False
    try:
        rows = db.execute(
            "SELECT artifact_id FROM artifacts WHERE kind='cloud_usage_reserve' "
            "AND project_id=? AND message_id=? AND CASE WHEN json_valid(meta) THEN "
            "json_extract(meta,'$.reservation_id') END IN (SELECT value FROM json_each(?)) "
            "ORDER BY artifact_id", (pid, mid, json.dumps(requests)))
        for row in rows:
            try:
                reservation = cloud_policy.reservation_evidence(db, row["artifact_id"])["reservation"]
            except ValueError:
                continue
            provider = cloud_policy._price_definition(
                reservation["model"], reservation["price_version"])["provider"]
            if (reservation["route"] == "semantic_backlog" and reservation.get("owner") == expected_owner
                    and providers == [provider]):
                return True
    except sqlite3.Error:
        return False
    return False


def _summary_producer(artifact, fp, policy, revision, *, db=None, bundle=None,
                      project_id=None, message_id=None, generation=None):
    unknown = {"providers": [], "complete": False}
    if not artifact:
        return unknown
    proof = artifact["meta"].get("provider_provenance")
    if (not isinstance(proof, dict) or type(proof.get("version")) is not int or proof["version"] != 1
            or proof.get("stage") != "summary" or proof.get("source_fingerprint") != fp
            or proof.get("policy_fingerprint") != policy or proof.get("target_revision") != revision
            or proof.get("result_hash") != mcs_util.payload_hash(artifact["content"])
            or type(proof.get("complete")) is not bool or not isinstance(proof.get("providers"), list)
            or any(not isinstance(p, str) or p not in provider_registry.INFERENCE_PROVIDERS
                   for p in proof["providers"])
            or len(set(proof["providers"])) != len(proof["providers"])
            or (proof["complete"] and not proof["providers"])):
        return unknown
    import extraction_provenance
    producer = {"providers": proof["providers"], "complete": proof["complete"]}
    if (db is not None and bundle is not None and project_id is not None and message_id is not None
            and extraction_provenance.cloud_produced(proof) and 'repair_evidence' not in proof):
        # The accounting writer used the local model configured at dispatch.
        # Reconstruct this generation from the original artifact on a later pass.
        row_model = artifact.get("model")
        if row_model is not None and (not isinstance(row_model, str) or not row_model):
            return unknown
        receipt_generation = generation(local_model=row_model) if callable(generation) else generation
        if not _summary_cloud_producer_verified(db, bundle, project_id, message_id,
                                                receipt_generation, artifact["meta"]):
            return unknown
        if callable(generation):
            producer["source_receipt"] = {"model": row_model or semantic_transport.llm_model(),
                                          "requests": artifact["meta"]["inference_requests"]}
    if 'repair_evidence' in proof:
        reference = proof['repair_evidence']
        if (not isinstance(reference, dict) or set(reference) != {'artifact_id', 'hash'}
                or type(reference.get('artifact_id')) is not int or db is None or bundle is None):
            return unknown
        try:
            row = db.execute('SELECT content,meta,project_id,message_id FROM artifacts WHERE artifact_id=? AND kind=?',
                             (reference['artifact_id'], KIND_REPAIR)).fetchone()
            content, meta = (strict_json(row['content']), strict_json(row['meta'])) if row else (None, None)
            evidence = content.get('__mcs_internal_proof_v1') if isinstance(content, dict) else None
            phase = proof.get('repair_render_phase')
            if phase not in (None, 'pending', 'rendered'):
                return unknown
            if phase is not None and isinstance(evidence, dict) and evidence.get('fact_kind') != KIND_FACTS_V2:
                return unknown
            if phase is None and isinstance(evidence, dict) and evidence.get('fact_kind') == KIND_FACTS_V2:
                if artifact['content'].get('audit_status') == 'PENDING':
                    if not _summary_repair_pending(db, bundle, artifact['content'], evidence,
                                                   fp, policy, revision, completed_id=reference['artifact_id']):
                        return unknown
                    phase = 'pending'
                else:
                    phase = 'rendered'
            answers = _repair_evidence_answers(evidence)
            if (answers is None
                    or any(not isinstance(ans.get('contract'), dict) for ans in answers)
                    or row['project_id'] != evidence.get('project_id') or row['message_id'] != evidence.get('message_id')
                    or not isinstance(meta, dict) or not is_current(meta) or meta.get('invalidated')
                    or meta.get('fingerprint') != fp or meta.get('policy_fingerprint') != policy
                    or mcs_util.payload_hash(evidence) != reference['hash']
                    or proof['complete'] is not True
                    or proof['providers'] != list(dict.fromkeys(ans['contract'].get('backend') for ans in answers))
                    or not _summary_repair_evidence(db, bundle, artifact['content'], evidence, fp, policy, revision,
                                                    completed_id=reference['artifact_id'], render_phase=phase)):
                return unknown
        except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            return unknown
        producer['repair_evidence'] = reference
        if proof.get('repair_render_phase') is not None:
            producer['repair_render_phase'] = proof['repair_render_phase']
    return producer


def _summary_row_receipt(producer):
    """Keep the generating attempt's accounting references on every copy of its summary."""
    if "source_receipt" in producer:
        return producer["source_receipt"]
    return {"model": semantic_transport.llm_model(), "requests": semantic_transport.inference_requests()}


def _summarize_observed(*args, **kwargs):
    with semantic_transport.trace_inference() as observed, \
            semantic_transport.trace_inference_requests() as restored:
        value = summarize(*args, **kwargs)
    result = value[0] if isinstance(value, tuple) else value
    # A summary written in parts names every producer of its parts (stored
    # parts included); a single receipt is kept only for a one-call answer,
    # and restored part receipts preserve paid reservations across passes.
    produced = bool(observed and isinstance(result, dict) and not result.get("_input_oversize")
                    and not result.get("_output_overlong"))
    producer = {"providers": list(dict.fromkeys(observed)) if produced else [],
                "complete": produced}
    if (producer["complete"]
            and any(p in provider_registry.CLOUD_PROVIDERS for p in producer["providers"])):
        if len(observed) == 1 and not restored["requests"]:
            receipt = semantic_transport.inference_receipt()
            if receipt is not None:
                producer["source_receipt"] = {"model": semantic_transport.llm_model(),
                                              "requests": [receipt["reservation_id"]]}
        elif restored["requests"]:
            current_requests = semantic_transport.inference_requests()
            merged_requests = list(dict.fromkeys([*restored["requests"], *current_requests]))
            row_model = (restored["models"][0]
                         if not current_requests and len(restored["models"]) == 1
                         else semantic_transport.llm_model())
            producer["source_receipt"] = {"model": row_model, "requests": merged_requests}
    return value, producer


def _claim_input_binding(pid, mid, fp, policy, revision, summary, facts):
    """Bind the exact claims and evidence supplied to the claim audit."""
    return semantic_store.claim_input_binding(pid, mid, fp, policy, revision, summary, facts)


def _summary_repair_pending(db, bundle, summary, evidence, fp, policy, revision, *, completed_id):
    """Accept an unrendered result only when its interrupted audit is retained."""
    try:
        pid, mid = evidence['project_id'], evidence['message_id']
        facts_id = evidence.get('facts_id')
        if (type(completed_id) is not int or completed_id <= 0
                or type(facts_id) is not int or facts_id <= 0
                or summary.get('audit_status') != 'PENDING' or bundle.get('source_fingerprint') != fp
                or next(m for m in bundle['members'] if m['message_id'] == mid)['revision'] != revision):
            return False
        prior = semantic_store.latest_artifact_row(db, KIND_SUMMARY, pid, mid)
        audit = db.execute('SELECT content,meta FROM artifacts WHERE kind=? AND project_id=? '
                           'AND message_id=? ORDER BY artifact_id DESC LIMIT 1', (KIND_AUDIT, pid, mid)).fetchone()
        if prior is None or audit is None:
            return False
        stored, smeta = strict_json(artifact_content.json_text(prior['content'])), strict_json(prior['meta'])
        result, ameta = strict_json(audit['content']), strict_json(audit['meta'])
        fact_kind = evidence.get('fact_kind')
        if fact_kind not in (KIND_FACTS, KIND_FACTS_V2):
            return False
        fact_row = db.execute('SELECT content,meta FROM artifacts WHERE artifact_id=? AND kind=? '
                              'AND project_id=? AND message_id=?',
                              (facts_id, fact_kind, pid, mid)).fetchone()
        if fact_row is None:
            return False
        fact_doc, fact_meta = strict_json(artifact_content.json_text(fact_row['content'])), strict_json(fact_row['meta'])
        if (not isinstance(fact_doc, dict) or not isinstance(fact_meta, dict) or not is_current(fact_meta)
                or fact_meta.get('invalidated') or fact_meta.get('stale')
                or fact_meta.get('fingerprint') != fp or fact_meta.get('policy_fingerprint') != policy):
            return False
        if fact_kind == KIND_FACTS_V2:
            import semantic_projection
            facts = semantic_projection.project_v2_facts(fact_doc)
        else:
            facts = fact_doc.get('facts')
        if not isinstance(facts, list):
            return False
        findings = result.get('findings') if isinstance(result, dict) else None
        return (stored == summary and isinstance(smeta, dict) and isinstance(ameta, dict)
                and is_current(smeta) and is_current(ameta)
                and not smeta.get('invalidated') and not ameta.get('invalidated')
                and not smeta.get('stale') and not ameta.get('stale')
                and smeta.get('fingerprint') == ameta.get('fingerprint') == fp
                and smeta.get('policy_fingerprint') == ameta.get('policy_fingerprint') == policy
                and smeta.get('target_revision') == ameta.get('target_revision') == revision
                and isinstance(smeta.get('provider_provenance'), dict)
                and smeta['provider_provenance'].get('repair_evidence') == {
                    'artifact_id': completed_id, 'hash': mcs_util.payload_hash(evidence)}
                and smeta['provider_provenance'].get('repair_render_phase') in (None, 'pending')
                and smeta.get('publication_mode') == ameta.get('publication_mode')
                and smeta.get('audit_status') == ameta.get('audit_status') == 'PENDING'
                and result.get('status') == 'PENDING' and result.get('target_message_id') == mid
                and type(ameta.get('repair_count')) is int and ameta['repair_count'] == 1
                and type(ameta.get('summary_artifact_id')) is int
                and ameta['summary_artifact_id'] == prior['artifact_id']
                and ameta.get('summary_hash') == mcs_util.payload_hash(stored)
                and ameta.get('audit_content_hash') == mcs_util.payload_hash(result)
                and ameta.get('claim_input_binding') == _claim_input_binding(pid, mid, fp, policy, revision, stored, facts)
                and isinstance(findings, list)
                and any(isinstance(item, dict) and item.get('code') == 'support_unevaluated' for item in findings))
    except (StopIteration, KeyError, TypeError, ValueError, AttributeError, RecursionError,
            OverflowError, sqlite3.Error):
        return False


def _repair_evidence_answers(evidence):
    """Extract the non-empty answer list from single-part or multipart summary repair evidence."""
    if not isinstance(evidence, dict):
        return None
    if 'answer' in evidence and 'answers' not in evidence and 'parts' not in evidence:
        ans = evidence['answer']
        return [ans] if isinstance(ans, dict) else None
    if 'answers' in evidence and 'parts' in evidence and 'answer' not in evidence:
        answers = evidence['answers']
        if isinstance(answers, list) and answers and all(isinstance(a, dict) for a in answers):
            return answers
    return None


def _valid_repair_parts(parts, fact_count):
    """Verify that multipart repair parts form an exact partition of ``range(fact_count)``."""
    if not isinstance(parts, list) or not parts:
        return False
    if fact_count == 0:
        return parts == [[]]
    # Drug grouping can put nonadjacent facts together. Replay must keep the prompt order.
    seen = set()
    for part in parts:
        if not isinstance(part, list) or not part:
            return False
        for index in part:
            if type(index) is not int or not 0 <= index < fact_count or index in seen:
                return False
            seen.add(index)
    return len(seen) == fact_count


def _summary_repair_evidence(db, bundle, summary, evidence, fp, policy, revision, *,
                             completed_id=None, render_phase=None):
    """Replay a QC summary repair against its retained inputs and settled answer."""
    import bounded_http
    import cloud_inference
    import semantic_llm
    import semantic_projection
    from inference_dependency_loss import source_binding

    try:
        if (not isinstance(evidence, dict) or type(evidence.get('version')) is not int
                or evidence['version'] != 1 or not isinstance(bundle, dict)
                or bundle.get('source_fingerprint') != fp):
            return False
        pid, mid = evidence['project_id'], evidence['message_id']
        if type(pid) is not int or type(mid) is not int or pid <= 0 or mid <= 0:
            return False
        member = next(m for m in bundle['members'] if m['message_id'] == mid)
        if member['revision'] != revision or summary.get('target_message_id') != mid:
            return False

        def row(key, kind):
            artifact_id = evidence[key]
            if type(artifact_id) is not int or artifact_id <= 0:
                raise ValueError('summary_repair_reference_invalid')
            result = db.execute('SELECT content,meta FROM artifacts WHERE artifact_id=? AND kind=? '
                                'AND project_id=? AND message_id=?', (artifact_id, kind, pid, mid)).fetchone()
            if result is None:
                raise ValueError('summary_repair_reference_missing')
            content, meta = strict_json(artifact_content.json_text(result['content'])), strict_json(result['meta'])
            if (not isinstance(content, dict) or not isinstance(meta, dict) or not is_current(meta)
                    or meta.get('invalidated') or meta.get('stale') or meta.get('fingerprint') != fp
                    or meta.get('policy_fingerprint') != policy):
                raise ValueError('summary_repair_reference_stale')
            return content, meta

        kind = evidence['fact_kind']
        if kind not in (KIND_FACTS, KIND_FACTS_V2):
            return False
        fact_content, _ = row('facts_id', kind)
        facts = (semantic_projection.project_v2_facts(fact_content) if kind == KIND_FACTS_V2
                 else fact_content.get('facts'))
        assessment, assessment_meta = row('assessment_id', KIND_ASSESS)
        original, original_meta = row('original_summary_id', KIND_SUMMARY)
        audit, audit_meta = row('audit_id', KIND_AUDIT)
        marker, marker_meta = row('repair_id', KIND_REPAIR)
        if (not isinstance(facts, list) or assessment_meta.get('fact_id') is not None
                or assessment.get('target_message_id') != mid or not isinstance(assessment.get('verdicts'), dict)
                or original.get('target_message_id') != mid or original_meta.get('target_revision') != revision
                or audit.get('target_message_id') != mid or audit.get('status') != 'PENDING'
                or audit_meta.get('summary_artifact_id') != evidence['original_summary_id']
                or audit_meta.get('summary_hash') != mcs_util.payload_hash(original)
                or audit_meta.get('audit_content_hash') != mcs_util.payload_hash(audit)
                or audit_meta.get('claim_input_binding') != _claim_input_binding(pid, mid, fp, policy, revision, original, facts)
                or audit_meta.get('repair_count') != 1 or marker != {'target_message_id': mid}
                or marker_meta.get('empty_repair') is True or marker_meta.get('repair_count') != 1
                or not (evidence['facts_id'] < evidence['repair_id'] and evidence['assessment_id'] < evidence['repair_id']
                        and evidence['original_summary_id'] < evidence['audit_id'] < evidence['repair_id'])):
            return False
        findings = audit.get('findings')
        if (not isinstance(findings, list) or not findings
                or semantic_audit.audit_status_for(findings, [], True, False) != 'REPAIR_REQUIRED'):
            return False
        checked = audit_code(bundle, facts, original)
        raw_audit = audit_meta.get('claim_audit')
        raw_audit = raw_audit if isinstance(raw_audit, dict) else {}
        verified_finding = any(
            finding in checked or (
                finding.get('code') == 'claim_not_supported'
                and isinstance(raw_audit.get(finding.get('claim')), dict)
                and raw_audit[finding['claim']].get('choice') == 'not_supported'
                and raw_audit[finding['claim']].get('confidence') == finding.get('confidence')
                and semantic_audit._probability(finding.get('confidence'))
                and any(claim.get('claim_id') == finding['claim'] for claim in original.get('claims', [])
                        if isinstance(claim, dict))) for finding in findings if isinstance(finding, dict))
        if not verified_finding:
            return False
        feedback = [f.get('code', '') + ' ' + f.get('statement', f.get('claim', '')) for f in findings]
        answers = _repair_evidence_answers(evidence)
        if answers is None:
            return False
        multipart = 'answers' in evidence
        parts = evidence.get('parts') if multipart else None
        if multipart and (not isinstance(parts, list) or len(parts) != len(answers)
                          or not _valid_repair_parts(parts, len(facts))):
            return False
        root = db.execute('SELECT COALESCE(parent_id,message_id) FROM messages WHERE project_id=? '
                          'AND message_id=?', (pid, mid)).fetchone()
        if root is None:
            return False
        members = db.execute('SELECT message_id FROM messages WHERE project_id=? AND (message_id=? OR parent_id=?) '
                             'ORDER BY message_id', (pid, root[0], root[0])).fetchall()
        occurrences = [(r[0], source_binding(db, pid, r[0])) for r in members]
        if not occurrences or any(binding is None for _, binding in occurrences):
            return False
        expected_source = mcs_util.payload_hash(occurrences)
        reservation_ids = []
        # The absolute read ceiling here; verify_cloud_repair_evidence in
        # reply() checks the exact bound of each answer's own reservation.
        for answer in answers:
            if (set(answer) != {'text', 'prompt_sha256', 'reservation_id', 'contract', 'unit_key', 'owner'}
                    or not isinstance(answer['text'], str)
                    or len(answer['text'].encode('utf-8')) > bounded_http.MAX_RESPONSE_BYTES_CEILING
                    or not isinstance(answer['reservation_id'], str) or not isinstance(answer['owner'], dict)):
                return False
            reservations = db.execute("SELECT artifact_id FROM artifacts WHERE kind='cloud_usage_reserve' "
                "AND project_id=? AND message_id=? AND CASE WHEN json_valid(meta) "
                "THEN json_extract(meta,'$.reservation_id')=? ELSE 0 END LIMIT 2",
                (pid, mid, answer['reservation_id'])).fetchall()
            if len(reservations) != 1 or reservations[0]['artifact_id'] <= evidence['repair_id']:
                return False
            if completed_id is not None and (type(completed_id) is not int
                                             or reservations[0]['artifact_id'] >= completed_id):
                return False
            owner = answer['owner']
            if (owner.get('semantic_target_id') != mid or owner.get('semantic_thread_root') != root[0]
                    or owner.get('semantic_phase') != 'summary'
                    or owner.get('semantic_source') != expected_source
                    or not isinstance(owner.get('semantic_generation'), str) or not owner['semantic_generation']
                    or not isinstance(answer['unit_key'], str) or not answer['unit_key'].startswith('semantic:')):
                return False
            reservation_ids.append(reservations[0]['artifact_id'])
        called = []

        def reply(prompt):
            idx = len(called)
            if idx >= len(answers):
                raise runtime.RuntimeStale('summary_repair_prompt_invalid')
            answer = answers[idx]
            if answer['prompt_sha256'] != hashlib.sha256(prompt.encode('utf-8')).hexdigest():
                raise runtime.RuntimeStale('summary_repair_prompt_invalid')
            called.append(True)
            try:
                cloud_inference.verify_cloud_repair_evidence(
                    db, reservation_artifact_id=reservation_ids[idx], reservation_id=answer['reservation_id'],
                    route='semantic_backlog', project_id=pid, message_id=mid, unit_key=answer['unit_key'],
                    owner=answer['owner'], prompt=prompt, answer_text=answer['text'], contract=answer['contract'])
            except ValueError:
                raise runtime.RuntimeStale('summary_repair_receipt_invalid') from None
            return answer['text']

        replay_kwargs = {'parts': parts} if multipart else {'single_part': True}
        replay = semantic_llm.summarize(reply, bundle, mid, facts, assessment['verdicts'],
                                        feedback=feedback, **replay_kwargs)
        if len(called) != len(answers) or not isinstance(replay, dict):
            return False
        if kind == KIND_FACTS_V2:
            if render_phase == 'pending':
                if not _summary_repair_pending(db, bundle, summary, evidence, fp, policy, revision,
                                               completed_id=completed_id):
                    return False
            elif render_phase != 'pre_render':
                if render_phase not in (None, 'rendered'):
                    return False
                status = summary.get('audit_status')
                if status not in ('PASS', 'PENDING', 'NEEDS_REVIEW', 'SKIPPED'):
                    return False
                if semantic_render.apply_mandatory_render(replay, [], status, fact_content) != status:
                    return False
        return ({k: v for k, v in replay.items() if k != 'audit_status'}
                == {k: v for k, v in summary.items() if k != 'audit_status' and not k.startswith('_')})
    except (StopIteration, KeyError, TypeError, ValueError, AttributeError, RecursionError,
            OverflowError, UnicodeError, sqlite3.Error, runtime.RuntimeGuardError):
        return False


def _empty_repair_prior(db, pid, mid):
    """Identify the latest summary and audit without replacing either."""
    refs = []
    for kind in (KIND_SUMMARY, KIND_AUDIT):
        row = semantic_store.latest_artifact_row(db, kind, pid, mid)
        if row is None:
            refs.append(None)
            continue
        content, meta = strict_json(artifact_content.json_text(row['content'])), strict_json(row['meta'])
        if not isinstance(content, dict) or not isinstance(meta, dict):
            raise ValueError('empty_repair_prior_invalid')
        refs.append({'id': row['artifact_id'], 'hash': mcs_util.payload_hash([content, meta])})
    return refs


def _empty_repair_prior_superseded(db, recorded, current) -> bool:
    """Whether the pair a repair was reserved over stopped being current, not changed in place.

    A newer summary or audit row, or a recorded row now marked invalidated or
    stale, supersedes it. A recorded row that is gone, older, or otherwise
    altered is not proof of anything and keeps the reservation held."""
    if not isinstance(recorded, list) or len(recorded) != 2:
        return False
    superseded = False
    for kind, old, new in zip((KIND_SUMMARY, KIND_AUDIT), recorded, current):
        if old == new:
            continue
        if new is None or old is not None and (not isinstance(old, dict) or type(old.get('id')) is not int):
            return False
        if old is None or new['id'] > old['id']:
            superseded = True
            continue
        if new['id'] != old['id']:
            return False
        row = db.execute('SELECT meta FROM artifacts WHERE artifact_id=? AND kind=?', (new['id'], kind)).fetchone()
        meta = strict_json(row['meta']) if row is not None else None
        if not isinstance(meta, dict) or not (meta.get('invalidated') is True or meta.get('stale') is True):
            return False
        superseded = True
    return superseded


def _empty_repair_consumed(db, pid, mid, fp, policy, candidate_id, content) -> bool:
    """Whether a final result of this empty-repair candidate was committed after it.

    Proof is a PASS/NEEDS_REVIEW audit written after the candidate, counting
    the one repair, for this input and policy, paired (by id and hash) with a
    summary written after the candidate that has the candidate's claims."""
    for audit in db.execute('SELECT content,meta FROM artifacts WHERE kind=? AND project_id=? '
                            'AND message_id=? AND artifact_id>? ORDER BY artifact_id DESC',
                            (KIND_AUDIT, pid, mid, candidate_id)):
        audit_content, meta = strict_json(audit['content']), strict_json(audit['meta'])
        if (not isinstance(audit_content, dict) or not isinstance(meta, dict) or not is_current(meta)
                or meta.get('fingerprint') != fp or meta.get('policy_fingerprint') != policy
                or meta.get('repair_count') != 1 or audit_content.get('status') not in ('PASS', 'NEEDS_REVIEW')
                or meta.get('audit_status') != audit_content['status']
                or type(meta.get('summary_artifact_id')) is not int or meta['summary_artifact_id'] <= candidate_id):
            continue
        summary = db.execute('SELECT content FROM artifacts WHERE artifact_id=? AND kind=? AND project_id=? '
                             'AND message_id=?', (meta['summary_artifact_id'], KIND_SUMMARY, pid, mid)).fetchone()
        summary = strict_json(artifact_content.json_text(summary['content'])) if summary is not None else None
        if (isinstance(summary, dict) and meta.get('summary_hash') == mcs_util.payload_hash(summary)
                and summary.get('claims') == content.get('claims')):
            return True
    return False


_NEGATIVE_CLAIM_FINDINGS = ('claim_contradicts', 'claim_not_supported', 'claim_ambiguous',
                            'claim_low_confidence')


def _recorded_claim_audit(meta, content):
    """The claim answers and negative findings recorded on a held candidate, or None.

    The answers are valid and cover some of the candidate's claims (all of
    them when the record is an evaluated verdict), and at least one negative
    claim finding names an answered claim; anything else (unknown codes,
    another shape) is None and keeps the candidate held."""
    record = meta.get('partial_answers')
    if (meta.get('audit_state') != 'held' or not isinstance(record, dict)
            or set(record) - {'evaluated'} != {'answers', 'findings'}
            or record.get('evaluated', True) is not True):
        return None
    answers, findings = record['answers'], record['findings']
    claim_ids = [claim.get('claim_id') if isinstance(claim, dict) else None
                 for claim in content.get('claims') or []]
    if (not isinstance(answers, dict) or not answers or not claim_ids or None in claim_ids
            or not set(answers) <= set(claim_ids) or len(claim_ids) != len(set(claim_ids))
            or 'evaluated' in record and set(answers) != set(claim_ids)
            or any(not isinstance(ans, dict) or set(ans) != {'choice', 'confidence'} for ans in answers.values())
            or any(f.get('code') == 'claim_answer_invalid'
                   for f in semantic_audit.claim_answers_findings(answers, jev.MATCH_THRESHOLD))
            or not isinstance(findings, list) or not findings
            or any(not isinstance(item, dict) or item.get('code') not in _NEGATIVE_CLAIM_FINDINGS
                   or item.get('claim') not in answers for item in findings)):
        return None
    return {'answers': answers, 'findings': findings}


def _empty_repair_policy_changed(meta, policy, mode):
    """True when an empty-repair candidate was made under another policy, summary mode or schema."""
    return (meta.get('policy_fingerprint') != policy or meta.get('publication_mode') != mode
            or meta.get('schema') != SCHEMA_VERSION)


def _empty_repair_candidate(db, pid, mid, fp, policy, revision, mode, facts, *, reason_out=None,
                            fact_kind=None, bundle=None, generation=None, min_repair_id=None):
    """Recover only the latest source-bound, reserved empty repair candidate.

    A reservation reserves nothing once its result was committed (the
    summary is later dropped, e.g. over another fact document or a redone
    local model) and, with ``fact_kind``, when it was made before the
    current facts were written (a local model change redid them) and its
    candidate is not bound to them, when its candidate was made under
    another policy, summary mode or schema with nothing recorded on it,
    when the repair left no candidate linked to its marker,
    or when the summary/audit pair it was
    reserved over was superseded without its result. The target then takes
    the ordinary path; the spent repair stays recorded on its marker, so it is neither
    refunded nor repeated and nothing is published without a new audit."""
    def held(reason, reserved=True):
        if reason_out is not None:
            reason_out['code'] = reason
        return None, reserved

    try:
        rows = db.execute('SELECT * FROM artifacts WHERE kind=? AND project_id=? '
                          'AND message_id=? ORDER BY artifact_id DESC', (KIND_CANDIDATE, pid, mid))
        row = next(rows, None)
        content, meta = (strict_json(artifact_content.json_text(row['content'])), strict_json(row['meta'])) if row else (None, None)
        candidate_bound = (isinstance(meta, dict) and meta.get('stage') == 'empty_repair'
                           and meta.get('fingerprint') == fp)
        marker = semantic_store.latest_artifact_row(db, KIND_REPAIR, pid, mid)
        if marker is None:
            return held('empty_repair_marker_missing', candidate_bound)
        if min_repair_id is not None and marker['artifact_id'] <= min_repair_id:
            return None, False
        marker_content, marker_meta = strict_json(marker['content']), strict_json(marker['meta'])
        if not isinstance(marker_content, dict) or not isinstance(marker_meta, dict):
            return held('empty_repair_marker_invalid')
        if not isinstance(marker_meta.get('fingerprint'), str):
            return held('empty_repair_marker_invalid')
        if marker_meta.get('fingerprint') != fp or marker_meta.get('empty_repair') is not True:
            return held('empty_repair_marker_binding', candidate_bound)
        if not is_current(marker_meta) or marker_meta.get('invalidated') or marker_meta.get('stale'):
            return held('empty_repair_marker_currentness')
        def _validate_candidate(cand_content, cand_meta, candidate_row):
            if not isinstance(cand_content, dict) or not isinstance(cand_meta, dict):
                return None, 'empty_repair_candidate_invalid'
            proof = cand_meta.get('provider_provenance')
            import extraction_provenance
            cloud_proof = extraction_provenance.cloud_produced(proof)
            if cloud_proof and (bundle is None or generation is None):
                producer = {'providers': [], 'complete': False}
            elif bundle is not None or generation is not None:
                model = candidate_row['model'] if 'model' in candidate_row.keys() else None
                producer = _summary_producer({'content': cand_content, 'meta': cand_meta, 'model': model}, fp, policy, revision,
                                             db=db, bundle=bundle, project_id=pid, message_id=mid,
                                             generation=generation)
            else:
                producer = _summary_producer({'content': cand_content, 'meta': cand_meta}, fp, policy, revision)
            # Keep the original predicate order and short-circuiting; these labels
            # only describe the first failed gate, never weaken a recovery gate.
            if not is_current(cand_meta) or cand_meta.get('invalidated') or cand_meta.get('stale'):
                return None, 'empty_repair_candidate_currentness'
            if (cand_meta.get('schema') != SCHEMA_VERSION or cand_meta.get('stage') != 'empty_repair'
                    or cand_meta.get('fingerprint') != fp or cand_meta.get('policy_fingerprint') != policy
                    or cand_meta.get('publication_mode') != mode or cand_meta.get('target_revision') != revision):
                return None, 'empty_repair_candidate_binding'
            if (type(cand_meta.get('repair_artifact_id')) is not int
                    or cand_meta['repair_artifact_id'] != marker['artifact_id']
                    or marker_content != {'target_message_id': mid}
                    or marker_meta.get('policy_fingerprint') != policy
                    or type(marker_meta.get('repair_count')) is not int or marker_meta['repair_count'] != 1):
                return None, 'empty_repair_marker_link'
            if (type(cand_content.get('target_message_id')) is not int or cand_content['target_message_id'] != mid
                    or not isinstance(cand_content.get('claims'), list) or not cand_content['claims']):
                return None, 'empty_repair_claims_invalid'
            if cand_meta.get('claim_input_binding') != _claim_input_binding(
                    pid, mid, fp, policy, revision, cand_content, facts):
                return None, 'empty_repair_claim_binding'
            prior = _empty_repair_prior(db, pid, mid)
            superseded = cand_meta.get('prior') != prior
            if superseded and not _empty_repair_prior_superseded(db, cand_meta.get('prior'), prior):
                return None, 'empty_repair_prior_unverified'
            if proof != _summary_provenance(producer, fp, policy, revision, cand_content):
                return None, 'empty_repair_provenance_unverified'
            # 'inflight' with no recorded answer: the pass stopped (a crash or
            # any other stop before the answers were recorded) while the
            # repaired text was audited. Like a stored PENDING summary (AT-058)
            # it is audited again; only a recorded negative answer or finding
            # holds it. Recorded negative answers are recovered with the
            # candidate, only to finish that audit over the claims not yet
            # answered and commit it (NEEDS_REVIEW, never a PASS).
            recorded = _recorded_claim_audit(cand_meta, cand_content)
            if recorded is None and (cand_meta.get('audit_state') not in ('ready', 'inflight')
                                    or cand_meta.get('partial_answers') != {}):
                return None, 'empty_repair_audit_not_ready'
            return ({'content': cand_content, 'meta': cand_meta, 'producer': producer,
                     'recorded_audit': recorded, 'superseded': superseded}, None)

        # The consumed result, the producer and every recovery gate belong to
        # this marker's own empty-repair candidate, which a later (redone)
        # pre-audit candidate may follow. A row that cannot be parsed fails
        # closed (validation_unavailable); a row made after the marker whose
        # meta is not an object is never skipped (judged below).
        bound = unreadable = None
        repair_checked = None
        for repair_row in itertools.chain([row] if row is not None else [], rows):
            repair_content, repair_meta = strict_json(artifact_content.json_text(repair_row['content'])), strict_json(repair_row['meta'])
            if not isinstance(repair_meta, dict):
                if unreadable is None and repair_row['artifact_id'] > marker['artifact_id']:
                    unreadable = (repair_content, repair_meta, repair_row)
                continue
            if (repair_meta.get('stage') == 'empty_repair'
                    and repair_meta.get('fingerprint') == fp
                    and type(repair_meta.get('repair_artifact_id')) is int
                    and repair_meta['repair_artifact_id'] == marker['artifact_id']):
                if unreadable is not None:
                    break
                # Only a matching older pair belongs wholly to an earlier
                # budget. Leave its answers intact and start a fresh audit.
                key = semantic_summary_chunks.META_KEY
                reserved = marker_meta.get(key, 1)
                produced = repair_meta.get(key, 1)
                if (type(reserved) is not int or type(produced) is not int
                        or reserved != produced or reserved < 1):
                    return held('empty_repair_marker_link')
                if reserved < semantic_summary_chunks.summary_meaning_generation():
                    return held('empty_repair_candidate_binding', False)
                if not semantic_summary_chunks.row_current(repair_meta):
                    return held('empty_repair_candidate_binding')
                bound = (repair_content, repair_meta, repair_row)
                if (isinstance(repair_content, dict)
                        and _empty_repair_consumed(db, pid, mid, fp, policy, repair_row['artifact_id'],
                                                   repair_content)):
                    return held('empty_repair_consumed', False)
                # A candidate made under another policy, summary mode or schema
                # can never pass the recovery gates again; with nothing recorded
                # on it, it releases the marker like a superseded producer.
                if (_empty_repair_policy_changed(repair_meta, policy, mode)
                        and repair_meta.get('audit_state') in ('ready', 'inflight')
                        and repair_meta.get('partial_answers') == {}):
                    return held('empty_repair_candidate_policy', False)
                # A candidate written by an earlier local model is never
                # recovered; it releases the marker only when every ordinary
                # recovery gate passes with nothing recorded.
                if not semantic_store.producer_current(
                        KIND_CANDIDATE, repair_row['model'] if 'model' in repair_row.keys() else None,
                        repair_meta):
                    validated, fail_reason = _validate_candidate(repair_content, repair_meta, repair_row)
                    if validated is not None and validated['recorded_audit'] is None:
                        return held('empty_repair_candidate_producer', False)
                    repair_checked = fail_reason or 'empty_repair_audit_not_ready'
                break
        if unreadable is not None:
            # An unreadable record made after the marker and newer than the
            # linked candidate (or with none linked) holds on its own first
            # failed gate (fail closed).
            bound = unreadable
        elif bound is None and candidate_bound:
            # The latest candidate is of this stage and input but not linked
            # to the marker: it is judged on its own first failed gate.
            bound = (content, meta, row)
        if (fact_kind is not None
                and semantic_store.facts_rewritten_after(db, fact_kind, mid, fp, marker['artifact_id'])
                and not (bound is not None and isinstance(bound[0], dict) and isinstance(bound[1], dict)
                         and bound[1].get('claim_input_binding') == _claim_input_binding(
                    pid, mid, fp, policy, revision, bound[0], facts))):
            return held('empty_repair_over_earlier_facts', False)
        if bound is None:
            # The repair left no candidate (an empty or missing result, or a
            # stop after dispatch): nothing is reserved. The spent repair
            # stays recorded on its marker, so the summarizer runs once
            # without a repair and an empty result again is NEEDS_REVIEW.
            return held('empty_repair_result_missing', False)
        if repair_checked is not None:
            return held(repair_checked)
        validated, fail_reason = _validate_candidate(*bound)
        if fail_reason is not None:
            return held(fail_reason)
        # A superseded prior pair frees only a candidate the gates above
        # would recover with nothing recorded: it reserves nothing, and the
        # ordinary path audits it.
        if validated['superseded']:
            if validated['recorded_audit'] is not None:
                return held('empty_repair_audit_not_ready')
            return held('empty_repair_prior_superseded', False)
        return {k: v for k, v in validated.items() if k != 'superseded'}, True
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return held('empty_repair_validation_unavailable')


def _store_empty_repair(ledger, pid, mid, fp, policy, revision, mode, facts,
                        summary, producer, repair_id, prior, guard, *, partial_answers=None, audit_state='ready'):
    """Persist a bounded repair result without modifying the previous audit."""
    content = {key: value for key, value in summary.items() if not key.startswith('_')}
    source_receipt = _summary_row_receipt(producer)
    guard('empty_repair_candidate')
    with ledger.db:
        if not ledger.db.in_transaction:
            ledger.db.execute('BEGIN IMMEDIATE')
        guard('empty_repair_candidate_tx')
        if _empty_repair_prior(ledger.db, pid, mid) != prior:
            raise runtime.RuntimeStale('empty_repair_prior')
        ledger.artifact_add_tx(
            KIND_CANDIDATE, json.dumps(content, ensure_ascii=False), project_id=pid, message_id=mid,
            model=source_receipt['model'],
            meta={VERSION_KEY: CURRENT_VERSION, 'inference_requests': source_receipt['requests'],
                  'fingerprint': fp, 'policy_fingerprint': policy,
                  'schema': SCHEMA_VERSION, 'stage': 'empty_repair', 'publication_mode': mode,
                  'target_revision': revision, 'repair_artifact_id': repair_id, 'prior': prior,
                  'claim_input_binding': _claim_input_binding(pid, mid, fp, policy, revision, content, facts),
                  'provider_provenance': _summary_provenance(producer, fp, policy, revision, content),
                  'partial_answers': partial_answers or {}, 'audit_state': audit_state,
                  **semantic_summary_chunks.generation_meta()})


def _reused_pass_current(db, pid, mid, fp, policy, revision, mode, result, facts):
    """Allow a reused PASS notice only while its latest paired receipts agree."""
    rows = []
    for kind in (KIND_SUMMARY, KIND_AUDIT):
        row = semantic_store.latest_artifact_row(db, kind, pid, mid)
        if row is None:
            return False
        try:
            content, meta = mcs_util.strict_json(artifact_content.json_text(row["content"])), mcs_util.strict_json(row["meta"])
            if (not isinstance(content, dict) or not isinstance(meta, dict) or not is_current(meta)
                    or meta.get("invalidated") or meta.get("stale") or meta.get("audit_status") != "PASS"
                    or meta.get("fingerprint") != fp or meta.get("policy_fingerprint") != policy
                    or meta.get("publication_mode") != mode or meta.get("target_revision") != revision):
                return False
            rows.append((row["artifact_id"], content, meta))
        except (ValueError, TypeError, RecursionError):
            return False
    (summary_id, summary, _), (_, audit, ameta) = rows
    return (summary == result["summary"] and summary.get("audit_status") == "PASS"
            and audit.get("target_message_id") == mid and audit.get("status") == "PASS"
            and audit.get("findings") == result["findings"]
            and ameta.get("summary_artifact_id") == summary_id
            and ameta.get("summary_hash") == mcs_util.payload_hash(summary)
            and ameta.get("audit_content_hash") == mcs_util.payload_hash(audit)
            and ameta.get("claim_input_binding") == _claim_input_binding(
                pid, mid, fp, policy, revision, summary, facts))


def _prior_pending_findings(db, pid, mid, fp, policy, revision, mode, repaired, previous, summary, binding):
    """Keep known negative findings only when the prior pair is bound to this audit input."""
    if previous is None:
        rows = db.execute("SELECT meta FROM artifacts WHERE kind=? AND project_id=? AND message_id=? "
                          "ORDER BY artifact_id DESC LIMIT 1025", (KIND_AUDIT, pid, mid))
        for index, row in enumerate(rows):
            if index == 1024:
                return [], True
            try:
                meta = mcs_util.strict_json(row["meta"])
                if (not isinstance(meta, dict) or not isinstance(meta.get("fingerprint"), str)
                        or not isinstance(meta.get("policy_fingerprint"), str)):
                    return [], True
                if meta["fingerprint"] == fp and meta["policy_fingerprint"] == policy:
                    return [], True
            except (ValueError, TypeError, RecursionError):
                return [], True
        return [], False
    if previous["meta"].get("audit_status") != "PENDING":
        return [], False
    findings = previous["content"].get("findings")
    if not isinstance(findings, list) or any(not isinstance(f, dict) or not isinstance(f.get("code"), str)
                                              for f in findings):
        return [], True
    known = [f for f in findings if f["code"] != "support_unevaluated"]
    audit = semantic_store.latest_artifact_row(db, KIND_AUDIT, pid, mid)
    prior_sum = semantic_store.latest_artifact_row(db, KIND_SUMMARY, pid, mid)
    try:
        ameta = mcs_util.strict_json(audit["meta"])
        content = mcs_util.strict_json(audit["content"])
        smeta = mcs_util.strict_json(prior_sum["meta"])
        stored = mcs_util.strict_json(artifact_content.json_text(prior_sum["content"]))
        bound = (is_current(ameta) and is_current(smeta)
                 and ameta == previous["meta"] and content == previous["content"]
                 and ameta.get("audit_content_hash") == mcs_util.payload_hash(content)
                 and ameta.get("summary_artifact_id") == prior_sum["artifact_id"]
                 and ameta.get("summary_hash") == mcs_util.payload_hash(stored)
                 and ameta.get("claim_input_binding") == binding
                 and smeta.get("fingerprint") == ameta.get("fingerprint")
                 and smeta.get("policy_fingerprint") == ameta.get("policy_fingerprint")
                 and smeta.get("target_revision") == ameta.get("target_revision")
                 and all(summary.get(k) == stored.get(k) for k in ("claims",)))
        # Old PENDING pairs predate the hash/ID receipt. Permit only the
        # strictly identifiable no-answer case, never an old repair or any
        # partial finding/verdict whose source cannot be proven.
        legacy_empty = (not known and bool(findings) and not repaired and is_current(ameta) and is_current(smeta)
                        and not any(key in ameta for key in ("summary_artifact_id", "claim_input_binding", "audit_content_hash"))
                        and ameta == previous["meta"] and content == previous["content"]
                        and content.get("status") == "PENDING" and content.get("target_message_id") == mid
                        and ameta.get("audit_status") == smeta.get("audit_status") == "PENDING"
                        and ameta.get("fingerprint") == smeta.get("fingerprint") == fp
                        and ameta.get("policy_fingerprint") == smeta.get("policy_fingerprint") == policy
                        and ameta.get("publication_mode") == smeta.get("publication_mode") == mode
                        and smeta.get("target_revision") == revision
                        and type(ameta.get("repair_count")) is int and ameta["repair_count"] == 0
                        and ameta.get("claim_audit") == {}
                        and not any(meta.get(key) for meta in (ameta, smeta) for key in ("invalidated", "stale"))
                        and summary.get("claims") == stored.get("claims"))
        bound = bound or legacy_empty
    except (TypeError, KeyError, ValueError, AttributeError, RecursionError):
        bound = False
    return (known, False) if bound else ([], True)


def _current_pair_newest(db, pid, mid, fp, policy, audit) -> bool:
    """Whether the current summary and its audit are the newest rows of their kinds, paired."""
    newest = [db.execute('SELECT MAX(artifact_id) FROM artifacts WHERE kind=? AND project_id=? AND message_id=?',
                         (kind, pid, mid)).fetchone()[0] for kind in (KIND_SUMMARY, KIND_AUDIT)]
    return (newest == [semantic_store.current_row_id(db, KIND_SUMMARY, mid, fp, policy),
                       semantic_store.current_row_id(db, KIND_AUDIT, mid, fp, policy)]
            and audit['meta'].get('summary_artifact_id') == newest[0])


def _set_pending_repair(db, pid, mid, audit_id, *, reserved):
    """Change only the repair budget of the identified pending audit, or abort the transaction."""
    changed = db.execute(
        "UPDATE artifacts SET meta=json_set(meta,'$.repair_count',?) "
        "WHERE artifact_id=? AND kind=? AND project_id=? AND message_id=? "
        "AND json_extract(meta,'$.audit_status')='PENDING' "
        "AND json_type(meta,'$.repair_count')='integer' AND json_extract(meta,'$.repair_count')=?",
        (int(reserved), audit_id, KIND_AUDIT, pid, mid, int(not reserved)))
    if changed.rowcount != 1:
        raise RuntimeError("pending_repair_reservation_changed")


def _write_result(ledger, pid: int, mid: int, r: dict, fp: str,
                  members: dict, final_status: str, policy: str, publication_mode: str,
                  *, model=None, reserve_repair=False) -> int | None:
    """Summary + audit artifact pair for one evaluated target — the
    durable record of this generation's outcome. The repair_count meta
    is the INV-10 budget: it survives restarts AND mid-job deferrals
    because it lives on this artifact, not in process memory."""
    summary = {k: v for k, v in r["summary"].items()
               if not k.startswith("_")}
    provenance = _summary_provenance(r.get("producer", {"providers": [], "complete": False}),
                                     fp, policy, members[mid]["revision"], summary,
                                     r.get("jev_outcome", "unknown"))
    skip_meta = {}
    if final_status == "SKIPPED":
        reason = r.get("jev_skip_reason")
        if reason not in jev.SKIP_REASONS:
            raise ValueError("semantic_skip_reason_invalid")
        skip_meta = {"jev_skip_reason": reason, "jev_evaluated": False,
                     "code_checks": "passed", "summary_hash": mcs_util.payload_hash(summary)}
    source_receipt = _summary_row_receipt(r.get("producer", {}))
    summary_meta = {VERSION_KEY: CURRENT_VERSION, "inference_requests": source_receipt["requests"], "fingerprint": fp, "policy_fingerprint": policy, "schema": SCHEMA_VERSION,
                    "audit_status": final_status, "publication_mode": publication_mode,
                    "stale": final_status == "STALE",
                    "target_revision": members[mid]["revision"],
                    "provider_provenance": provenance,
                    # the stored content drops _-keys — the oversize marker
                    # must survive storage so a later re-audit of the stub
                    # keeps its blocking finding
                    "input_oversize": bool(r["summary"].get("_input_oversize")),
                    "output_overlong": bool(r["summary"].get("_output_overlong")), **skip_meta,
                    # every summary written now is of this generation: older
                    # ones are regenerated, never re-audited or reused
                    **semantic_summary_chunks.generation_meta()}
    audit_content = {"status": final_status, "findings": r["findings"], "target_message_id": mid}
    audit_meta = {VERSION_KEY: CURRENT_VERSION, "inference_requests": semantic_transport.inference_requests(), "fingerprint": fp, "policy_fingerprint": policy, "schema": SCHEMA_VERSION,
                  "registry": jev.REGISTRY_VERSION,
                  "audit_status": final_status, "publication_mode": publication_mode,
                  "repair_count": 1 if r["repaired"] else 0,
                  "summary_hash": mcs_util.payload_hash(summary),
                  "audit_content_hash": mcs_util.payload_hash(audit_content),
                  "claim_input_binding": r.get("claim_input_binding"),
                  "target_revision": members[mid]["revision"],
                  "jev_requests": r.get("jev_requests", 0),
                  # raw Jev claim verdicts — the calibration corpus for
                  # match_threshold tuning (summary content strips _-keys,
                  # so this private channel is the only place they persist)
                  "claim_audit": r["summary"].get("_claim_audit") or {}, **skip_meta}
    # A deferred/pending job re-derives the same outcome on every pass.
    # Without this guard, unreachable Jev can produce byte-identical
    # summary+audit pairs repeatedly. The durable store records an outcome
    # once, not once per attempt (FIX-SD1) — only while the stored pair is
    # the one readers see and holds every receipt field this write would
    # (hashes, binding, revision, mode, schema; the summary id is checked
    # above), so a pair the send gate
    # cannot verify is written again, never kept as a duplicate.
    prev_sum = current_artifact(ledger.db, KIND_SUMMARY, mid, fp, policy, include_model=True)
    prev_aud = current_artifact(ledger.db, KIND_AUDIT, mid, fp, policy)
    if (final_status == "PENDING" and not r["repaired"] and prev_sum is not None
            and not semantic_summary_chunks.row_current(prev_sum["meta"]) and prev_aud is not None
            and prev_aud["content"].get("status") in ("PASS", "NEEDS_REVIEW", "SKIPPED")):
        # A summary of an earlier meaning generation with a finished audit
        # stays the shown result until its replacement finishes too: an
        # unfinished one is not recorded over it (its parts are stored, so
        # the next pass rebuilds it without another model call).
        return
    if (prev_sum is not None and prev_sum["content"] == summary
            and isinstance(provenance, dict) and not provenance.get("providers")):
        stored_proof = prev_sum["meta"].get("provider_provenance")
        if (isinstance(stored_proof, dict) and stored_proof.get("providers")
                and stored_proof.get("result_hash") == provenance.get("result_hash")):
            # A byte-identical re-derivation whose own provenance chain could
            # not be re-verified (a legacy receipt without its document hash)
            # keeps the stored row's lineage: copying bytes does not change
            # how they were produced, and the empty proof would otherwise
            # rewrite the pair into a verification-exempt copy (FIX-SD1).
            summary_meta["provider_provenance"] = stored_proof
            summary_meta["inference_requests"] = prev_sum["meta"].get("inference_requests", [])
            source_receipt = {**source_receipt, "model": prev_sum["model"]}
    if (prev_sum is not None and prev_aud is not None
            and _current_pair_newest(ledger.db, pid, mid, fp, policy, prev_aud)
            and prev_sum["content"] == summary and prev_aud["content"] == audit_content
            and _receipt_matches(prev_sum["meta"], summary_meta)):
        stored = prev_aud["meta"]
        if not reserve_repair and _receipt_matches(stored, audit_meta):
            return None
        # A pre-dispatch refusal leaves the original audit intact. Reuse
        # its ID only for the exact same verdict and bound input.
        if (reserve_repair and final_status == "PENDING" and r["repaired"]
                and audit_meta["claim_input_binding"] and not stored.get("stale")
                and stored.get("claim_audit") == audit_meta["claim_audit"]
                and type(stored.get("repair_count")) is int
                and _receipt_matches(stored, {**audit_meta, "repair_count": 0})):
            audit_id = semantic_store.current_row_id(ledger.db, KIND_AUDIT, mid, fp, policy)
            _set_pending_repair(ledger.db, pid, mid, audit_id, reserved=True)
            return audit_id
    summary_id = ledger.artifact_add_tx(
        KIND_SUMMARY,
        json.dumps(summary, ensure_ascii=False),
        project_id=pid, message_id=mid, model=source_receipt["model"],
        meta=summary_meta)
    audit_id = ledger.artifact_add_tx(
        KIND_AUDIT,
        json.dumps(audit_content, ensure_ascii=False),
        project_id=pid, message_id=mid, model=model or jev.default_model(),
        meta={**audit_meta, "summary_artifact_id": summary_id})
    return audit_id if reserve_repair else None


# Receipt fields that vary per attempt without changing the recorded outcome.
_ATTEMPT_FIELDS = (VERSION_KEY, "inference_requests", "jev_requests", "claim_audit")


def _receipt_matches(stored: dict, written: dict) -> bool:
    """Whether a stored receipt's meta already holds every outcome field of this write."""
    return all(stored.get(key) == value for key, value in written.items() if key not in _ATTEMPT_FIELDS)


def _park_needs_review(ledger, pid, mid, fp, policy, v2_doc,
                       findings: list | None = None) -> dict:
    """Terminal NEEDS_REVIEW for a canonical generation: a durable audit
    receipt carrying the (code-only) findings, then ``hard_fail`` so the
    job stops for human review instead of deferring or publishing.
    Findings default to incomplete canonical coverage."""
    if findings is None:
        findings = [{"code": "canonical_coverage_incomplete"}]
    ledger.artifact_add(
        KIND_AUDIT,
        json.dumps({"status": "NEEDS_REVIEW", "findings": findings,
                    "target_message_id": mid}, ensure_ascii=False),
        project_id=pid, message_id=mid,
        meta={VERSION_KEY: CURRENT_VERSION, "inference_requests": semantic_transport.inference_requests(), "fingerprint": fp, "policy_fingerprint": policy,
              "audit_status": "NEEDS_REVIEW",
              "technical_status": "needs_review"})
    return {"outcome": "hard_fail", "v2_doc": v2_doc,
            "findings": findings}
