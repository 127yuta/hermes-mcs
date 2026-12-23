"""Executed work that exceeds its deadline must consume the retry budget."""
import semantic_summary_stages
import semantic_audit
import semantic_drain
import semantic_runtime
import json
import time

import pytest

import cloud_inference
import semantic
from semantic_testkit import _FakeJev, _cfg, _ledger, _llm, _message, _patient, _seeded


def test_revive_failed_does_not_requeue_without_a_result_reader(tmp_path):
    db = _seeded(tmp_path)
    try:
        db.job_add("semantic", 1, 999, payload={"generation": "synthetic"})
        job_id = db.db.execute(
            "SELECT job_id FROM fetch_jobs WHERE kind='semantic' AND project_id=1 "
            "AND message_id=999").fetchone()[0]
        now = time.time()
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET state='failed',attempts=5,updated_at=? WHERE job_id=?",
                          (now - semantic_drain.REVIVE_COOLDOWN_S - 1, job_id))
        before = tuple(db.db.execute(
            "SELECT state,attempts,payload,next_try,updated_at FROM fetch_jobs WHERE job_id=?",
            (job_id,)).fetchone())
        out = semantic_drain.revive_failed(
            db, now, cfg=_cfg("assist", summary_mode="off", loop_mode="off"))
        after = tuple(db.db.execute(
            "SELECT state,attempts,payload,next_try,updated_at FROM fetch_jobs WHERE job_id=?",
            (job_id,)).fetchone())
        assert out["revived"] == 0 and out["skipped_no_result_reader"]
        assert after == before
    finally:
        db.close()


@pytest.mark.parametrize('case', ['legacy', 'canonical', 'canonical_empty'])
def test_summary_qc_repair_replays_bound_answer_and_rejects_tampering(tmp_path, monkeypatch, case):
    import copy
    import hashlib
    import mcs_util
    import semantic_llm
    import semantic_projection
    import semantic_render
    import semantic_store
    from inference_dependency_loss import source_binding
    from inference_version import CURRENT_VERSION, VERSION_KEY
    from semantic_testkit import v2_doc, v2_fact

    db = _seeded(tmp_path)
    try:
        bundle = semantic_store.thread_bundle(db.db, 1, 1)
        member = next(m for m in bundle['members'] if m['message_id'] == 1)
        fp, policy, revision = bundle['source_fingerprint'], 'synthetic-policy', member['revision']
        common = {VERSION_KEY: CURRENT_VERSION, 'fingerprint': fp, 'policy_fingerprint': policy}
        canonical = case != 'legacy'
        verdicts = {}
        if canonical:
            fact_items = [] if case == 'canonical_empty' else [v2_fact('synthetic-fact', statement='完全合成の事実')]
            obligations = [] if case == 'canonical_empty' else [
                {'obligation_id': 'synthetic-open', 'owner_id': 'synthetic-chunk',
                              'category': 'medication', 'source': 'deterministic', 'importance': 'unknown',
                              'status': 'open', 'fact_ids': []}]
            fact_doc = v2_doc(fact_items, obligations=obligations,
                source={'message_id': '1', 'revision': member['revision'], 'source_fingerprint': fp})
            fact_kind = 'semantic_facts_v2'
            facts = semantic_projection.project_v2_facts(fact_doc)
        else:
            facts, fact_kind = [], 'semantic_facts'
            fact_doc = {'facts': facts}
        fact_id = db.artifact_add(fact_kind, json.dumps(fact_doc), project_id=1, message_id=1,
                                  meta=common)
        assessment_id = db.artifact_add('semantic_assess', json.dumps({'target_message_id': 1,
            'verdicts': verdicts}), project_id=1, message_id=1, meta=common)
        answer_text = json.dumps({'claims': [{'text': '完全合成の要約', 'section': 'other',
                                             'fact_refs': []}], 'limitations': []}, ensure_ascii=False)
        original = semantic_llm.summarize(lambda _: answer_text, bundle, 1, facts, verdicts)
        original['audit_status'] = 'PENDING'
        summary_id = db.artifact_add('semantic_summary', json.dumps(original), project_id=1, message_id=1,
                                     meta={**common, 'target_revision': revision})
        claim_id = original['claims'][0]['claim_id']
        findings = [{'code': 'claim_not_supported', 'claim': claim_id, 'confidence': 0.9}]
        audit = {'status': 'PENDING', 'findings': findings, 'target_message_id': 1}
        audit_id = db.artifact_add('semantic_audit', json.dumps(audit), project_id=1, message_id=1,
            meta={**common, 'repair_count': 1, 'summary_artifact_id': summary_id,
                  'summary_hash': mcs_util.payload_hash(original), 'audit_content_hash': mcs_util.payload_hash(audit),
                  'claim_input_binding': semantic_drain._claim_input_binding(1, 1, fp, policy, revision, original, facts),
                  'claim_audit': {claim_id: {'choice': 'not_supported', 'confidence': 0.9}}})
        repair_id = db.artifact_add('semantic_repair', json.dumps({'target_message_id': 1}),
                                    project_id=1, message_id=1, meta={**common, 'repair_count': 1})
        rid = 'a' * 32
        reserve_id = db.artifact_add('cloud_usage_reserve', '{}', project_id=1, message_id=1,
                                     meta={'reservation_id': rid})
        prompts = []

        def answer(prompt):
            prompts.append(prompt)
            return answer_text

        result = semantic_llm.summarize(answer, bundle, 1, facts, verdicts,
                                        feedback=['claim_not_supported ' + claim_id])
        occurrences = [(r['message_id'], source_binding(db.db, 1, r['message_id']))
                       for r in db.db.execute('SELECT message_id FROM messages WHERE project_id=1 '
                                              'AND (message_id=1 OR parent_id=1) ORDER BY message_id')]
        owner = {'semantic_target_id': 1, 'semantic_thread_root': 1, 'semantic_phase': 'summary',
                 'semantic_generation': 'synthetic', 'semantic_source': mcs_util.payload_hash(occurrences)}
        evidence = {'version': 1, 'project_id': 1, 'message_id': 1, 'fact_kind': fact_kind,
                    'facts_id': fact_id, 'assessment_id': assessment_id, 'original_summary_id': summary_id,
                    'audit_id': audit_id, 'repair_id': repair_id,
                    'answer': {'text': answer_text, 'prompt_sha256': hashlib.sha256(prompts[0].encode()).hexdigest(),
                               'reservation_id': rid, 'unit_key': 'semantic:synthetic', 'owner': owner,
                               'contract': {'backend': 'openai', 'model': 'synthetic-sol', 'prompt': 'synthetic'}}}
        allowed = [True]

        def verify(_db, **kw):
            if (not allowed[0] or kw['reservation_artifact_id'] != reserve_id or kw['prompt'] != prompts[0]
                    or kw['answer_text'] != answer_text or kw['owner'] != owner):
                raise ValueError('synthetic-receipt-invalid')
            return {}

        monkeypatch.setattr(cloud_inference, 'verify_cloud_repair_evidence', verify)
        assert semantic_drain._summary_repair_evidence(
            db.db, bundle, result, evidence, fp, policy, revision, render_phase='pre_render')
        rendered = copy.deepcopy(result)
        if canonical:
            if case == 'canonical':
                assert not semantic_drain._summary_repair_evidence(db.db, bundle, result, evidence, fp, policy, revision)
            rendered['audit_status'] = semantic_render.apply_mandatory_render(rendered, [], 'PASS', fact_doc)
            if case == 'canonical':
                assert rendered['mandatory_facts'] and rendered['mandatory_fact_ids'] and rendered['mandatory_pages']
                assert rendered['mandatory_overview'] and rendered['limitations'] and rendered['code_limitations']
            assert semantic_drain._summary_repair_evidence(db.db, bundle, rendered, evidence, fp, policy, revision)
            if case == 'canonical':
                for field in ('mandatory_facts', 'mandatory_fact_ids', 'mandatory_pages', 'mandatory_overview',
                              'limitations', 'code_limitations'):
                    changed = copy.deepcopy(rendered)
                    changed[field] = [] if isinstance(changed[field], list) else '改変'
                    assert not semantic_drain._summary_repair_evidence(db.db, bundle, changed, evidence, fp, policy, revision)
        else:
            assert semantic_drain._summary_repair_evidence(db.db, bundle, rendered, evidence, fp, policy, revision)
        proof_id = db.artifact_add('semantic_repair', json.dumps({'target_message_id': 1,
            '__mcs_internal_proof_v1': evidence}), project_id=1, message_id=1,
            meta={**common, 'repair_count': 1})
        reference = {'artifact_id': proof_id, 'hash': mcs_util.payload_hash(evidence)}
        producer = {'providers': ['openai'], 'complete': True, 'repair_evidence': reference}
        if canonical:
            producer['repair_render_phase'] = 'rendered'
        proof = semantic_drain._summary_provenance(producer, fp, policy, revision, rendered)
        assert answer_text not in json.dumps(proof, ensure_ascii=False)
        assert semantic_drain._summary_producer({'content': rendered, 'meta': {'provider_provenance': proof}},
                                                fp, policy, revision, db=db.db, bundle=bundle) == producer
        if canonical:
            pending = {**result, 'audit_status': 'PENDING'}
            pending_producer = {**producer, 'repair_render_phase': 'pending'}
            pending_result = {'summary': pending, 'findings': [{'code': 'support_unevaluated'}],
                'repaired': True, 'producer': pending_producer,
                'claim_input_binding': semantic_drain._claim_input_binding(1, 1, fp, policy, revision, pending, facts)}
            with db.db:
                semantic_drain._write_result(db, 1, 1, pending_result, fp, {1: member}, 'PENDING', policy, 'shadow')
            retained = semantic_store.current_artifact(db.db, 'semantic_summary', 1, fp, policy)
            assert semantic_drain._summary_producer(retained, fp, policy, revision, db=db.db, bundle=bundle) == pending_producer
            wrong_phase = copy.deepcopy(retained)
            wrong_phase['content']['audit_status'] = 'PASS'
            wrong_phase['meta']['provider_provenance']['result_hash'] = mcs_util.payload_hash(wrong_phase['content'])
            assert not semantic_drain._summary_producer(wrong_phase, fp, policy, revision, db=db.db, bundle=bundle)['complete']
            audit_row = db.db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind='semantic_audit' "
                                      "ORDER BY artifact_id DESC LIMIT 1").fetchone()
            altered = json.loads(audit_row['meta'])
            altered['claim_input_binding'] = 'invalid'
            db.db.execute('UPDATE artifacts SET meta=? WHERE artifact_id=?', (json.dumps(altered), audit_row['artifact_id']))
            assert not semantic_drain._summary_producer(retained, fp, policy, revision, db=db.db, bundle=bundle)['complete']
            db.db.execute('UPDATE artifacts SET meta=? WHERE artifact_id=?', (audit_row['meta'], audit_row['artifact_id']))
            if case == 'canonical_empty':
                summary_row = db.db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind='semantic_summary' "
                                            "ORDER BY artifact_id DESC LIMIT 1").fetchone()
                old_meta = json.loads(summary_row['meta'])
                old_meta['provider_provenance'].pop('repair_render_phase')
                db.db.execute('UPDATE artifacts SET meta=? WHERE artifact_id=?', (json.dumps(old_meta), summary_row['artifact_id']))
                old_pending = semantic_store.current_artifact(db.db, 'semantic_summary', 1, fp, policy)
                assert semantic_drain._summary_producer(old_pending, fp, policy, revision, db=db.db, bundle=bundle)['complete']
                altered = json.loads(audit_row['meta'])
                altered.pop('claim_input_binding')
                db.db.execute('UPDATE artifacts SET meta=? WHERE artifact_id=?', (json.dumps(altered), audit_row['artifact_id']))
                assert not semantic_drain._summary_producer(old_pending, fp, policy, revision, db=db.db, bundle=bundle)['complete']
                db.db.execute('UPDATE artifacts SET meta=? WHERE artifact_id=?', (audit_row['meta'], audit_row['artifact_id']))
            resumed_producer = {**pending_producer, 'repair_render_phase': 'rendered'}
            final_result = {'summary': rendered, 'findings': [], 'repaired': True, 'producer': resumed_producer,
                'claim_input_binding': semantic_drain._claim_input_binding(1, 1, fp, policy, revision, rendered, facts)}
            with db.db:
                semantic_drain._write_result(db, 1, 1, final_result, fp, {1: member}, 'PASS', policy, 'shadow')
            retained_final = semantic_store.current_artifact(db.db, 'semantic_summary', 1, fp, policy)
            assert semantic_drain._summary_producer(retained_final, fp, policy, revision, db=db.db, bundle=bundle) == resumed_producer
            tampered_doc = copy.deepcopy(fact_doc)
            if tampered_doc['facts']:
                tampered_doc['facts'][0]['statement'] = '完全合成の変更'
            else:
                tampered_doc['obligations'].append({'obligation_id': 'tampered', 'category': 'medication', 'status': 'open'})
            db.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(tampered_doc), fact_id))
            assert not semantic_drain._summary_producer(retained_final, fp, policy, revision, db=db.db, bundle=bundle)['complete']
            db.db.execute('UPDATE artifacts SET content=? WHERE artifact_id=?', (json.dumps(fact_doc), fact_id))
        allowed[0] = False
        assert not semantic_drain._summary_repair_evidence(db.db, bundle, rendered, evidence, fp, policy, revision)
        allowed[0] = True
        for key, value in [('audit_id', summary_id), ('original_summary_id', assessment_id),
                           ('message_id', 2), ('facts_id', repair_id)]:
            changed = copy.deepcopy(evidence)
            changed[key] = value
            assert not semantic_drain._summary_repair_evidence(db.db, bundle, rendered, changed, fp, policy, revision)
        changed = copy.deepcopy(evidence)
        changed['answer']['text'] += 'changed'
        assert not semantic_drain._summary_repair_evidence(db.db, bundle, rendered, changed, fp, policy, revision)
    finally:
        db.close()


@pytest.mark.parametrize('slow_stage', ['jev', 'llm'])
def test_post_call_deadline_is_bounded(tmp_path, monkeypatch, slow_stage):
    clock = [100.0]
    monkeypatch.setattr(semantic.time, 'monotonic', lambda: clock[0])
    calls = []

    class Client(_FakeJev):
        def evaluate(self, *args, **kwargs):
            result = super().evaluate(*args, **kwargs)
            if slow_stage == 'jev':
                calls.append('jev')
                clock[0] += 46
            return result

    def llm(prompt, timeout=None):
        if slow_stage == 'llm':
            calls.append('llm')
            clock[0] += 46
        return _llm(prompt)

    db = _seeded(tmp_path)
    try:
        for expected in range(1, 7):
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
            semantic_drain.run_due(db, _cfg('shadow'), {'errors': []}, clock[0] + 300,
                             jev_client=Client(), llm_fn=llm)
            row = db.db.execute("SELECT state,attempts,next_try FROM fetch_jobs WHERE kind='semantic'").fetchone()
            assert row['attempts'] == expected
            assert row['next_try'] > time.time()
        assert row['state'] == 'failed' and len(calls) == 6
        semantic_drain.run_due(db, _cfg('shadow'), {'errors': []}, clock[0] + 300,
                         jev_client=Client(), llm_fn=llm)
        assert len(calls) == 6
    finally:
        db.close()


def test_budget_before_dispatch_defers_without_attempt(tmp_path, monkeypatch):
    db = _seeded(tmp_path)
    monkeypatch.setattr(semantic_runtime, 'job_deadline', lambda *args: 0)
    client = _FakeJev()
    try:
        semantic_drain.run_due(db, _cfg('shadow'), {'errors': []}, time.monotonic() + 300,
                         jev_client=client, llm_fn=_llm)
        row = db.db.execute("SELECT state,attempts,next_try FROM fetch_jobs WHERE kind='semantic'").fetchone()
        assert tuple(row[:2]) == ('pending', 0)
        assert row['next_try'] > time.time()
        assert not client.calls
    finally:
        db.close()


def test_next_call_short_of_reserve_defers_without_attempt(tmp_path, monkeypatch):
    """Each pass dispatches one long model call, persists its stage,
    and defers (attempts untouched) when the next call cannot start
    within LLM_CALL_RESERVE_S; the job completes over several runs
    from the durable stages (2026-09-30: multi-call jobs burned all
    six attempts on deadline overruns while progressing)."""
    clock = [100.0]
    monkeypatch.setattr(semantic.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_runtime.time, 'monotonic', lambda: clock[0])
    calls = []

    def llm(prompt, timeout=None):
        calls.append(prompt[:6])
        clock[0] += 200          # one long generation, inside the deadline
        return _llm(prompt)

    db = _seeded(tmp_path)
    try:
        cfg = _cfg('shadow', job_budget_seconds=450.0)
        runs = 0
        while runs < 6:
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
            before = len(calls)
            out = semantic_drain.run_due(db, cfg, {'errors': []}, clock[0] + 450,
                                   jev_client=_FakeJev(), llm_fn=llm)
            runs += 1
            row = db.db.execute("SELECT state,attempts,next_try FROM fetch_jobs WHERE kind='semantic'").fetchone()
            assert row['attempts'] == 0
            assert len(calls) - before <= 1          # at most one long call per pass
            assert out['progressed'] == 1
            if row['state'] == 'done':
                break
            assert tuple(row[:2]) == ('pending', 0)
            assert row['next_try'] > time.time()
            assert out['deferred'] == 1 and out['done'] == 0
        assert row['state'] == 'done' and 2 <= runs <= 6
        # cached stages are never regenerated: one facts artifact per target
        facts = db.db.execute("SELECT COUNT(*), COUNT(DISTINCT message_id) "
                              "FROM artifacts WHERE kind='semantic_facts'").fetchone()
        assert facts[0] == facts[1] >= 1
    finally:
        db.close()


def test_budget_short_stops_the_pass_before_the_next_job(tmp_path, monkeypatch):
    """After one job yields on the call reserve, the pass ends: the next
    due job's FIRST call is exempt from the reserve gate and would be
    dispatched into a budget that cannot fit a long generation (a
    guaranteed timeout at the lane deadline, wasted model time)."""
    clock = [100.0]
    monkeypatch.setattr(semantic.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(semantic_runtime.time, 'monotonic', lambda: clock[0])
    calls = []

    def llm(prompt, timeout=None):
        calls.append(prompt[:6])
        clock[0] += 200
        return _llm(prompt)

    from semantic_testkit import _ledger, _message, _patient
    db = _ledger(tmp_path)
    try:
        p = _patient(db)
        p.messages = [_message(1), _message(3, body='別の投稿です。')]
        p.messages[0].replies = [_message(2, parent=1)]
        p.messages[1].replies = [_message(4, parent=3)]
        db.save_patient(p, notify={'source': 'unread'}, semantic=True)
        assert db.db.execute("SELECT COUNT(*) FROM fetch_jobs WHERE kind='semantic'").fetchone()[0] == 2
        out = semantic_drain.run_due(db, _cfg('shadow', job_budget_seconds=450.0),
                               {'errors': []}, clock[0] + 450,
                               jev_client=_FakeJev(), llm_fn=llm)
        # one long call, then the reserve is short: no second job starts
        assert len(calls) == 1
        assert out['deferred'] == 1 and out['done'] == 0 and out['failed'] == 0
        assert [m['status'] for m in out['job_metrics']] == ['deferred_short']
        rows = db.db.execute("SELECT state,attempts FROM fetch_jobs WHERE kind='semantic'").fetchall()
        assert [tuple(r) for r in rows] == [('pending', 0), ('pending', 0)]
    finally:
        db.close()


def test_short_defer_without_progress_charges_an_attempt(tmp_path, monkeypatch):
    """2026-09-30: a job whose passes persisted nothing looped as a free
    deferred_short (19 passes, attempts frozen, Jev spent each time).
    With no stage artifact written for its project, the pass is charged
    like any other overrun and the job fails after the bounded attempts."""
    import semantic_drain
    db = _seeded(tmp_path)
    monkeypatch.setattr(semantic_drain, "_process_job",
                        lambda *a, **k: "deferred_short")
    monkeypatch.setattr(semantic_drain, '_process_job',
                        lambda *a, **k: "deferred_short")
    try:
        for _ in range(8):
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
            semantic_drain.run_due(db, _cfg('shadow'), {'errors': []},
                             time.monotonic() + 300, jev_client=_FakeJev(), llm_fn=_llm)
        row = db.db.execute("SELECT state,attempts FROM fetch_jobs WHERE kind='semantic'").fetchone()
        assert row['state'] == 'failed' and row['attempts'] >= 1
    finally:
        db.close()


def test_foreign_artifacts_do_not_count_as_progress(tmp_path):
    """An extract_llm row from a drainer, or another project's semantic
    row, never reads as this job's progress."""
    import semantic_drain
    db = _seeded(tmp_path)
    try:
        base = semantic_drain._last_stage_artifact(db, 1)
        db.artifact_add("extract_llm", "{}", project_id=1, message_id=1)
        db.save_messages([_message(9, pid=2, body="synthetic other project")], project_id=2)
        db.artifact_add("semantic_facts", "{}", project_id=2, message_id=9)
        assert semantic_drain._last_stage_artifact(db, 1) == base
        db.artifact_add("semantic_facts", "{}", project_id=1, message_id=1)
        assert semantic_drain._last_stage_artifact(db, 1) > base
    finally:
        db.close()


def test_periodic_revive_gives_failed_jobs_one_bounded_attempt(tmp_path):
    """Exhausted failed jobs get one more attempt after the cooldown, at most
    REVIVE_PER_INPUT times for the same input, only after the
    cooldown; the revived job is picked up by run_due."""
    import semantic_drain
    db = _seeded(tmp_path)
    try:
        now = time.time()
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET state='failed',attempts=6,"
                          "updated_at=? WHERE kind='semantic'", (now - 10,))
        assert semantic_drain.revive_failed(db, now)["revived"] == 0   # cooldown
        later = now + semantic_drain.REVIVE_COOLDOWN_S
        for revival in range(1, semantic_drain.REVIVE_PER_INPUT + 1):
            assert semantic_drain.revive_failed(db, later)["revived"] == 1
            row = db.db.execute("SELECT state,attempts,payload FROM fetch_jobs "
                                "WHERE kind='semantic'").fetchone()
            pl = json.loads(row["payload"])
            assert row["state"] == "pending" and pl["auto_retry"] == revival
            assert semantic_runtime.attempt_limit(pl) == row["attempts"] + 1
            with db.db:     # the extra attempt is used up and fails again
                db.db.execute("UPDATE fetch_jobs SET state='failed',"
                              "attempts=attempts+1,updated_at=? "
                              "WHERE kind='semantic'", (now - 10,))
        out = semantic_drain.revive_failed(db, later)
        assert out == {"revived": 0, "skipped_cap": 1}
    finally:
        db.close()


@pytest.mark.parametrize("sent", [False, True])
def test_format_repair_deadline_preserves_only_dispatched_reservation(tmp_path, monkeypatch, sent):
    import semantic_job_summary as job
    import semantic_llm

    def observe(fn, *args, **kwargs):
        if "format_repair" not in kwargs:
            kwargs["error_out"]["code"] = "invalid"
            return (None, "model"), {}
        if sent:
            fn()  # An earlier part already received an answer.
        return semantic_llm.summarize(fn, *args, **kwargs), {}

    monkeypatch.setattr(job, "_summarize_observed", observe)
    monkeypatch.setattr(job.semantic_transport, "llm_model", lambda: "stub")
    bundle = {"members": [{"message_id": 1, "revision": 1, "body_original": "stub",
                           "posted_at": 1, "sender": "stub"}]}
    db = _seeded(tmp_path)
    try:
        result = job._obtain_summary(
            db, {"summary_mode": "assist"}, bundle, lambda: "stub", lambda *_: None,
            1, 1, "fp", "policy", [], {}, None, -1, diagnostics={})
        assert result[1] == "deadline" and result[3] is None
        assert len(db.artifacts(job.KIND_SUMMARY_FORMAT_REPAIR, message_id=1)) == int(sent)
    finally:
        db.close()


@pytest.mark.parametrize("failure", ["budget_short", "not_sent", "partial", "post_dispatch"])
def test_summary_repair_reservation_tracks_actual_dispatch(tmp_path, monkeypatch, failure):
    import semantic_drain
    import semantic_runtime as runtime
    db = _ledger(tmp_path)
    patient = _patient(db)
    patient.messages = [_message(1)]
    db.save_patient(patient, notify={"source": "unread"}, semantic=True)
    calls = []
    spent = failure in ("partial", "post_dispatch")
    failure_type = {"partial": runtime.RuntimeBudgetShort,
                    "budget_short": runtime.RuntimeBudgetShort,
                    "not_sent": runtime.LLMNotSent,
                    "post_dispatch": runtime.RuntimeBudget}[failure]
    real_summarize = semantic_drain.summarize
    blocked = [True]

    def summarize(*args, **kwargs):
        if kwargs.get("feedback"):
            import semantic_transport
            assert semantic_transport._inference_purpose.get() == 'quality_repair'
            assert db.artifacts('semantic_repair', message_id=1)
            calls.append("repair")
            if blocked[0]:
                if failure == "partial":
                    llm, bundle, mid, facts, verdicts = args
                    responses = []

                    def part(prompt):
                        if responses:
                            raise failure_type("llm_next_call")
                        responses.append(llm(prompt))
                        return responses[0]

                    return real_summarize(part, bundle, mid, facts * 15, verdicts, **kwargs)
                raise failure_type("llm_result" if failure == "post_dispatch" else "llm_next_call")
        return real_summarize(*args, **kwargs)

    monkeypatch.setattr(semantic_drain, "summarize", summarize)
    monkeypatch.setattr(semantic_summary_stages, 'summarize', semantic_drain.summarize)
    monkeypatch.setattr(semantic_audit, 'audit_claims',
                        lambda *a, **k: ([{"code": "claim_not_supported", "claim": "synthetic"}], True))
    try:
        out = semantic_drain.run_due(db, _cfg("shadow"), {"errors": []},
                               time.monotonic() + 300, jev_client=_FakeJev(), llm_fn=_llm)
        assert calls == ["repair"]
        assert out["deferred"] == 1 and not out["done"]
        reservations = db.artifacts("semantic_repair", message_id=1)
        assert bool(reservations) == spent
        pending = db.artifacts("semantic_audit", message_id=1)[-1]
        assert json.loads(pending["content"])["status"] == "PENDING"
        assert "claim_not_supported" in {f["code"] for f in json.loads(pending["content"])["findings"]}
        assert json.loads(pending["meta"])["repair_count"] == spent
        blocked[0] = False
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
        resumed = semantic_drain.run_due(db, _cfg("shadow"), {"errors": []},
                                   time.monotonic() + 300, jev_client=_FakeJev(), llm_fn=_llm)
        assert resumed["done"] == 1
        assert calls == ["repair"] * (1 if spent else 2)
        assert len(db.artifacts("semantic_repair", message_id=1)) == 1
    finally:
        db.close()


@pytest.mark.parametrize('interruption,long_answer', [('budget', False), ('not_sent', False), ('budget', True)])
def test_canonical_summary_repair_survives_interrupted_reaudit(tmp_path, monkeypatch, interruption, long_answer):
    """The repair answer stays provable up to its reservation's read bound (over 256KiB too)."""
    import bounded_http
    import cloud_policy
    import cloud_profile_contract
    import cloud_usage_record
    import hashlib
    import openai_client
    import inference_dependency_loss
    import mcs_util
    import semantic_policy
    import semantic_store
    import semantic_transport
    from semantic_testkit import _PassJev, _canonical_cfg, _llm_v2

    db = _ledger(tmp_path)
    patient = _patient(db)
    patient.messages = [_message(1, body='アムロジピン5mgを継続します。')]
    db.save_patient(patient, notify={'source': 'unread'}, semantic=True)
    state = {'audits': 0, 'repairs': 0, 'requests': [], 'receipt': None}
    cloud_cfg = {"cloud_llm": {
        "mode": "on", "project_ids": [1], "provider": "openai",
        "provider_budgets": {"openai": {"daily_cost_limit_usd": 25, "monthly_cost_limit_usd": 75}},
        "semantic_backlog_until": "2999-01-01T00:00:00+09:00"}}
    selection, errors = cloud_profile_contract.profile_for_settings(
        cloud_cfg, cloud_cfg["cloud_llm"], route="semantic_backlog", purpose="quality_repair")
    assert not errors
    contract = cloud_inference.cloud_provider_contract(selection=selection)
    provider = openai_client.OpenAIClient("synthetic", model=selection["model"], effort=selection["effort"])

    def llm(prompt, **_kwargs):
        value = _llm_v2(prompt)
        if semantic_transport._inference_purpose.get() == 'quality_repair':
            state['repairs'] += 1
            if long_answer:
                value += ' ' * bounded_http.MAX_RESPONSE_BYTES
            mids = db.db.execute('SELECT message_id FROM messages WHERE project_id=1 '
                                 'AND (message_id=1 OR parent_id=1) ORDER BY message_id').fetchall()
            occurrences = [(row[0], inference_dependency_loss.source_binding(db.db, 1, row[0])) for row in mids]
            # The verification matches production rows: the owner carries the execution
            # generation of this configuration, the reservation names its route, and a
            # settled result row proves the send.
            generation = semantic_runtime.execution_generation(
                semantic_policy.runtime_config(cfg)[0])
            owner = {'semantic_target_id': 1, 'semantic_thread_root': 1, 'semantic_phase': 'summary',
                     'semantic_generation': generation, 'semantic_source': mcs_util.payload_hash(occurrences)}
            reserve = cloud_policy.usage_reserver(
                db, cloud_cfg, route="semantic_backlog", project_id=1, message_id=1,
                unit_key="semantic:synthetic", owner=owner, selection=selection)
            receipt = reserve(provider.body(prompt, selection["max_tokens"], None), 2)
            cloud_usage_record.record_result(db, receipt, {
                "model": selection["model"], "request_fp": receipt["request_fp"], "http_class": "http_200",
                "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12,
                          "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                          "output_tokens_details": {"reasoning_tokens": 0}},
                "error_kind": None, "answer_text_sha256_v1": hashlib.sha256(value.encode()).hexdigest(),
                "answer_finish_reason_v1": "stop"})
            state["receipt"] = receipt
            state["requests"].append(receipt["reservation_id"])
            semantic_transport._record_inference('openai')
        else:
            semantic_transport._record_inference('local')
        return value

    def audit(_client, _bundle, summary, *_args, **_kwargs):
        state['audits'] += 1
        claim_id = summary['claims'][0]['claim_id']
        if state['audits'] == 2:
            error = semantic_runtime.RuntimeBudget if interruption == 'budget' else semantic_runtime.LLMNotSent
            raise error('synthetic_reaudit')
        choice = 'not_supported' if state['audits'] == 1 else 'supports'
        client.requests_made += 1
        summary['_claim_audit'] = {claim_id: {'choice': choice, 'confidence': 0.95}}
        return ([{'code': 'claim_not_supported', 'claim': claim_id, 'confidence': 0.95}]
                if choice == 'not_supported' else []), True

    monkeypatch.setattr(semantic_audit, 'audit_claims', audit)
    monkeypatch.setattr(semantic_transport, 'inference_requests', lambda: list(state['requests']))
    monkeypatch.setattr(semantic_transport, 'inference_receipt', lambda: state['receipt'])
    monkeypatch.setattr(semantic_transport, 'inference_contract', lambda: (
        contract if semantic_transport._inference_purpose.get() == 'quality_repair' else None))
    cfg = _canonical_cfg()
    client = _PassJev()
    try:
        diagnostics = {'errors': []}
        first = semantic_drain.run_due(db, cfg, diagnostics, time.monotonic() + 600,
                                      jev_client=client, llm_fn=llm)
        assert not first['done'] and state['repairs'] == 1 and state['audits'] == 2, (
            first, diagnostics, {k: state[k] for k in ('repairs', 'audits')})
        bundle = semantic_store.thread_bundle(db.db, 1, 1)
        fp = bundle['source_fingerprint']
        policy = semantic_policy.policy_fingerprint(semantic_policy.runtime_config(cfg)[0])
        revision = next(m['revision'] for m in bundle['members'] if m['message_id'] == 1)
        pending = semantic_store.current_artifact(db.db, 'semantic_summary', 1, fp, policy)
        audit_row = semantic_store.current_artifact(db.db, 'semantic_audit', 1, fp, policy)
        assert pending['content']['audit_status'] == 'PENDING'
        assert audit_row['meta']['repair_count'] == 1 and audit_row['meta']['claim_input_binding']
        generation = semantic_runtime.execution_generation(semantic_policy.runtime_config(cfg)[0])
        pending_producer = semantic_drain._summary_producer(pending, fp, policy, revision, db=db.db, bundle=bundle,
                                                            project_id=1, message_id=1, generation=generation)
        assert pending_producer['complete'] is True and pending_producer['repair_render_phase'] == 'pending'
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic'")
        second = semantic_drain.run_due(db, cfg, {'errors': []}, time.monotonic() + 600,
                                       jev_client=client, llm_fn=llm)
        assert second['done'] == 1 and state['repairs'] == 1
        final = semantic_store.current_artifact(db.db, 'semantic_summary', 1, fp, policy)
        # Verify with the full identity the production passes use: the settled
        # reservation rows written at repair time must match the cloud verification.
        generation = semantic_runtime.execution_generation(semantic_policy.runtime_config(cfg)[0])
        producer = semantic_drain._summary_producer(final, fp, policy, revision, db=db.db, bundle=bundle,
                                                    project_id=1, message_id=1, generation=generation)
        assert producer['complete'] is True and producer['repair_render_phase'] == 'rendered'
        assert final['meta']['provider_provenance']['jev'] == 'done'
        assert final['content']['mandatory_facts'] and state['requests'] == [state['receipt']['reservation_id']]
    finally:
        db.close()


def test_source_edit_resets_the_automatic_revival_count(tmp_path):
    """A capped revival count belongs to one source input: re-seeding the same
    input keeps it (the job stays failed), a source edit drops the count and
    its recorded execution generation so the new input can be revived again."""
    import ledger
    import semantic_drain
    db = _seeded(tmp_path)
    try:
        cap = semantic_drain.REVIVE_PER_INPUT
        now = time.time()
        later = now + semantic_drain.REVIVE_COOLDOWN_S + 1
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET state='failed',attempts=6,updated_at=?,"
                          "payload=json_set(payload,'$.auto_retry',?,'$.auto_retry_execution',?) "
                          "WHERE kind='semantic'", (now, cap, "synthetic-generation"))
        assert semantic_drain.revive_failed(db, later) == {"revived": 0, "skipped_cap": 1}

        db.close()
        db = ledger.Ledger(str(tmp_path / "ledger.db"))
        db.semantic_seed(1, [1], {"source": "replay"})
        row = db.db.execute("SELECT state,payload FROM fetch_jobs WHERE kind='semantic'").fetchone()
        assert row["state"] == "failed" and json.loads(row["payload"])["auto_retry"] == cap

        db.save_messages([_message(1, body="合成の編集後の本文")], project_id=1, semantic=True)
        row = db.db.execute("SELECT state,attempts,payload FROM fetch_jobs "
                            "WHERE kind='semantic'").fetchone()
        pl = json.loads(row["payload"])
        assert row["state"] == "pending" and row["attempts"] == 0
        assert "auto_retry" not in pl and "auto_retry_execution" not in pl

        with db.db:
            db.db.execute("UPDATE fetch_jobs SET state='failed',attempts=6,updated_at=? "
                          "WHERE kind='semantic'", (now,))
        assert semantic_drain.revive_failed(db, later)["revived"] == 1
        pl = json.loads(db.db.execute("SELECT payload FROM fetch_jobs "
                                      "WHERE kind='semantic'").fetchone()[0])
        assert pl["auto_retry"] == 1
    finally:
        db.close()


@pytest.mark.parametrize("remove,revived", [
    ((), True),                                                  # current version
    (("$.inference_engine_version",), True),                     # legacy arrival: still selected
    (("$.inference_engine_version", "$.eligible"), False)])      # legacy, never selected
def test_revive_leaves_a_job_the_drain_never_selects_failed_with_its_reason(
        tmp_path, remove, revived):
    import semantic_drain
    db = _seeded(tmp_path)
    try:
        now = time.time()
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET state='failed',attempts=6,updated_at=?,"
                          "reason_code='fact_extract_model' WHERE kind='semantic'",
                          (now - semantic_drain.REVIVE_COOLDOWN_S - 1,))
            for path in remove:
                db.db.execute("UPDATE fetch_jobs SET payload=json_remove(payload,?) "
                              "WHERE kind='semantic'", (path,))
        before = dict(db.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone())
        assert before["state"] == "failed"
        assert semantic_drain.revive_failed(db, now) == {"revived": int(revived), "skipped_cap": 0}
        after = dict(db.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone())
        if revived:
            assert (after["state"], after["reason_code"]) == ("pending", None)
            assert json.loads(after["payload"])["auto_retry"] == 1
        else:
            assert after == before
    finally:
        db.close()


_OLD_POST = "2020-01-01T09:00:00+09:00"


def _failed_qc_job(db, failed_at, mid=1, attempts=6, **payload):
    from inference_version import CURRENT_VERSION, VERSION_KEY
    with db.db:
        return db.db.execute(
            "INSERT INTO fetch_jobs(kind,project_id,message_id,payload,state,attempts,"
            "next_try,created_at,updated_at,reason_code) "
            "VALUES('extract_qc',1,?,?,'failed',?,0,?,?,'attempt_limit')",
            (mid, json.dumps({VERSION_KEY: CURRENT_VERSION, "hash": "synthetic-hash", "ver": 4,
                              "source_artifact_id": 1, **payload}),
             attempts, failed_at, failed_at)).lastrowid


def _fail_semantic(db, failed_at, **payload):
    with db.db:
        db.db.execute("UPDATE fetch_jobs SET state='failed',attempts=6,updated_at=?,"
                      "payload=json_patch(payload,?) WHERE kind='semantic'",
                      (failed_at, json.dumps(payload)))


def _revival(db, kind):
    row = db.db.execute("SELECT state,attempts,payload FROM fetch_jobs WHERE kind=?",
                        (kind,)).fetchone()
    return row["state"], json.loads(row["payload"])


_QC_ONLY = dict(summary_mode="off", loop_mode="off")


def test_revive_follows_the_drain_kinds_for_extract_qc(tmp_path):
    """A failed extract_qc job is revived like a semantic one while the drain
    runs QC, and left alone while it does not. A revival grants one attempt."""
    import semantic_drain
    db = _seeded(tmp_path)
    try:
        now = time.time()
        job_id = _failed_qc_job(db, now, attempts=1)
        later = now + semantic_drain.REVIVE_COOLDOWN_S + 1
        out = semantic_drain.revive_failed(db, later, cfg=_cfg("assist", **_QC_ONLY))
        assert out["revived"] == 0 and out["skipped_no_result_reader"]
        assert _revival(db, "extract_qc")[0] == "failed"
        # without a configuration the maintenance keeps its semantic-only scope
        assert semantic_drain.revive_failed(db, later)["revived"] == 0

        out = semantic_drain.revive_failed(
            db, later, cfg=_cfg("assist", extract_qc="annotate", **_QC_ONLY))
        assert out["revived"] == 1
        row = db.db.execute("SELECT state,attempts,reason_code,payload FROM fetch_jobs "
                            "WHERE job_id=?", (job_id,)).fetchone()
        pl = json.loads(row["payload"])
        assert row["state"] == "pending" and row["reason_code"] is None
        assert pl["auto_retry"] == 1 and pl["manual_attempt_limit"] == row["attempts"] + 1 == 2
        assert pl["retry_command_id"].startswith("auto-")
        assert "auto_retry_execution" not in pl
        # the semantic job of the same thread is pending and untouched
        assert _revival(db, "semantic")[0] == "pending"
    finally:
        db.close()


def test_revive_slots_are_per_kind_and_qc_stays_in_its_age_scope(tmp_path, monkeypatch):
    """Each kind has its own REVIVE_MAX slots, and an aged-out QC failure
    neither takes a slot nor counts as capped."""
    import semantic_drain
    db = _seeded(tmp_path)
    try:
        monkeypatch.setattr(semantic_drain, "REVIVE_MAX", 1)
        now = time.time()
        later = now + semantic_drain.REVIVE_COOLDOWN_S + 1
        db.save_messages([_message(3, posted_at=_OLD_POST)], project_id=1)
        # the aged-out failure is older, so oldest-first it would take the one slot
        aged = _failed_qc_job(db, now - 10, mid=3)
        current = _failed_qc_job(db, now)
        _fail_semantic(db, now)
        cfg = _cfg("shadow", extract_qc="annotate")
        out = semantic_drain.revive_failed(db, later, cfg=cfg)
        assert out["revived"] == 2 and out["skipped_cap"] == 0
        states = dict(db.db.execute("SELECT job_id,state FROM fetch_jobs WHERE kind='extract_qc'"))
        assert states == {aged: "failed", current: "pending"}
        assert _revival(db, "semantic")[0] == "pending"
    finally:
        db.close()


def test_capped_semantic_revival_returns_once_per_execution_generation(tmp_path, monkeypatch):
    """At the per-input cap a semantic job gets one more revival only after the
    execution generation changed, one per change; a capped job that recorded
    no generation gets exactly one. QC rows have no generation renewal."""
    import semantic_drain
    db = _seeded(tmp_path)
    try:
        cap = semantic_drain.REVIVE_PER_INPUT
        now = time.time()
        later = now + semantic_drain.REVIVE_COOLDOWN_S + 1
        cfg = _cfg("shadow", extract_qc="annotate")
        generation = ["synthetic-generation-a"]
        monkeypatch.setattr(semantic_drain.runtime, "execution_generation",
                            lambda scfg, **kw: generation[0])
        qc = _failed_qc_job(db, now, auto_retry=cap)
        _fail_semantic(db, now, auto_retry=cap)   # legacy: no generation recorded

        def revive():
            out = semantic_drain.revive_failed(db, later, cfg=cfg)
            return out["revived"], out["skipped_cap"]

        def fail_again():
            with db.db:
                db.db.execute("UPDATE fetch_jobs SET state='failed',attempts=attempts+1,"
                              "updated_at=? WHERE kind='semantic'", (now,))

        assert revive() == (1, 1)              # the legacy semantic job, once; QC stays capped
        state, pl = _revival(db, "semantic")
        assert state == "pending" and pl["auto_retry"] == cap + 1
        assert pl["auto_retry_execution"] == "synthetic-generation-a"
        fail_again()
        assert revive() == (0, 2)
        generation[0] = "synthetic-generation-b"
        assert revive() == (1, 1)
        assert _revival(db, "semantic")[1]["auto_retry_execution"] == "synthetic-generation-b"
        fail_again()
        assert revive() == (0, 2)
        assert db.db.execute("SELECT state FROM fetch_jobs WHERE job_id=?", (qc,)).fetchone()[0] == "failed"
    finally:
        db.close()


@pytest.mark.parametrize("rejected", [False, True])
def test_repair_admission_after_format_refusal(monkeypatch, rejected):
    import semantic_transport as transport

    attempts = []

    def send(*args, **kwargs):
        attempts.append(kwargs["response_format"])
        if rejected and len(attempts) == 1:
            return {"status": 400}
        return {"admission": "hold"}

    monkeypatch.setattr(transport, "llm_conf", lambda: ("synthetic", "model"))
    monkeypatch.setattr(transport, "_summary_target", lambda: True)
    monkeypatch.setattr(transport, "_SUMMARY_FMT_CACHE", {})
    monkeypatch.setattr(transport, "_long_marks", lambda: {})
    monkeypatch.setattr(transport.local_llm, "admission_enabled", lambda: True)
    monkeypatch.setattr(transport.local_llm, "admitted_chat", send)
    monkeypatch.setattr(transport.local_llm, "request_slot", lambda: 0)
    dispatch = semantic_runtime.RepairDispatch(transport.llm_chat)
    with pytest.raises(semantic_runtime.LLMNotSent) as stopped:
        dispatch("synthetic", timeout=60)
    assert len(attempts) == 1 + rejected
    assert stopped.value.stage == "llm_admission:hold"
    assert not semantic_runtime.llm_request_was_dispatched(stopped.value)
    assert dispatch.sent is rejected
    assert dispatch.refundable(stopped.value) is (not rejected)
