"""Verified local fallback covers original input without redundant cloud replay."""
import hashlib
import json

import pytest

import cloud_policy
import mcs_queries
from inference_version import CURRENT_VERSION, VERSION_KEY
import patient_context_plan as plan
import patient_context_quality_receipts as quality
import patient_context_refresh_readiness as readiness
import patient_context_refresh_sources as sources
import patient_context_refresh_state as state
import scan_wire_testkit
import semantic_policy
from test_context_cloud_update_identity import cloud, real_cloud, receipts, runtime
from test_patient_context_refresh import seed, step

# These tests follow one source through scan, audit and overview in that order.
pytestmark = pytest.mark.usefixtures('audit_before_overview', 'memoized_source_scope')

__all__ = ['runtime', 'cloud', 'real_cloud']


def _published_basis(db, cfg):
    """Check the real publication and its audit against one consistent read."""
    doc, meta = state._latest(db, state.KIND, 1)
    keys = meta['source_scope']
    assert keys == [1]
    policy, errors = semantic_policy.semantic_config(cfg, key_present=True)
    assert not errors
    route = readiness._publication_route(cfg, meta) or state._route(cfg)
    with sources._scan_read_owner(db, 1) as proof_for:
        snap = sources._snapshot(db, 1, cfg, hydrate=True, route=route)
        coverage = readiness._inference_coverage(db, 1, cfg, snap, read_proof=proof_for(snap, cfg))
        assert coverage['complete']
        scoped = sources._snapshot(db, 1, cfg, hydrate=True, route=route, source_keys=keys)
        captured = sources._quality_capture(
            db, 1, cfg, meta.get('workday_id'), doc.get('summary'), state._quality_assessment(policy),
            doc.get('temporal_view'), route=route, read_proof=proof_for(scoped, cfg), source_keys=keys)
        identity = captured['identity']
        assert identity['audit_key'] == meta.get('quality_audit_key')
        assert quality._quality_passed(db, 1, identity)
        raw = [(plan.source_key(s), plan.source_signature(s), s.get('body_text'), s.get('derived_summaries'))
               for s in snap['sources']]
        digest = hashlib.sha256(json.dumps(raw, sort_keys=True, default=str).encode()).hexdigest()
        failures = {row[0] for row in db.execute(
            "SELECT artifact_id FROM artifacts WHERE project_id=1 AND instr(kind, 'quality_fail') > 0")}
    return (digest, snap['source_sig'], route), identity, failures


def test_verified_local_context_covers_every_input_without_cloud_replay_after_recovery(runtime, real_cloud, monkeypatch):
    ledger, _, local_calls = runtime
    cfg, posts = real_cloud
    body = '本人は合成の自宅で生活しています。' * 170 + '\n\n' + '合成の通院記録です。' * 170
    seed(ledger, body=body)
    summary = '完全合成の補助要約。' * 1500
    # Proof-bound extract_llm summaries cap at 60 chars; large ones arrive via extract_v1.
    body_hash = ledger.db.execute("SELECT content_hash FROM messages WHERE message_id=1").fetchone()[0]
    ledger.artifact_add("extract_v1", json.dumps({"summary": summary}, ensure_ascii=False),
        project_id=1, message_id=1, model="synthetic-rules",
        meta={VERSION_KEY: CURRENT_VERSION, "hash": body_hash})
    expected = next(mcs_queries.patient_context_sources(ledger.db, 1, cfg=cfg))
    assert expected['body_text'] == body
    assert any(item['text'] == summary for item in expected['derived_summaries'])
    publications = []

    def advance(**kwargs):
        outcome = step(runtime, cfg=cfg, **kwargs)
        assert not posts
        if readiness.context_view_input(ledger.db, 1, cfg=cfg):
            current = _published_basis(ledger.db, cfg)
            if publications:
                basis, identity, _ = publications[0]
                assert current[0] == basis, len(publications)
                assert quality._quality_passed(ledger.db, 1, identity)
            publications.append(current)
        else:
            assert not publications, 'verified context disappeared during recovery'
        return outcome

    with monkeypatch.context() as blocked:
        # The owner's stop is definitive; a cooling-down circuit would make the unit wait.
        blocked.setattr(cloud_policy, 'block_reason', lambda *args, **kwargs: 'paused')
        for _ in range(60):
            advance()
            if publications:
                break
        else:
            raise AssertionError('verified local context never became usable')
        assert local_calls and not posts and not receipts(ledger)
        assert readiness.inference_coverage(ledger.db, 1, cfg)['complete']
        assert readiness.pending_estimate(ledger.db, 1, cfg)['scan_sources'] == 0
        before = len(local_calls)
        for _ in range(3):
            assert advance()['status'] == 'complete'
        assert len(local_calls) == before and not posts and not receipts(ledger)
    old_local = [tuple(row) for row in ledger.db.execute(
        'SELECT * FROM artifacts WHERE kind=? ORDER BY artifact_id', (state.CHUNK,))]
    outcomes = []
    for _ in range(60):
        outcome = advance(local_admit=lambda: False)
        outcomes.append(outcome)
        if outcome['status'] == 'complete':
            break
    else:
        raise AssertionError(repr((outcomes[-10:], len(posts), readiness.inference_coverage(ledger.db, 1, cfg)['status'])))
    observed = [payload for payload in local_calls if scan_wire_testkit.is_scan(payload)]
    # The local path must cover the same original spans and supplemental pages.
    spans = {tuple(payload['source_identity']['span']): scan_wire_testkit.scan_text(payload) for payload in observed}
    assert ''.join(spans[span] for span in sorted(spans)) == body
    pages = {tuple(page['span']): page['text'] for payload in observed
             for page in payload.get('derived_summaries', []) if page['kind'] == 'extract_v1'}
    assert ''.join(pages[span] for span in sorted(pages)) == summary
    assert all(payload['source_identity']['signature'] == plan.source_signature(expected) for payload in observed)
    assert readiness.inference_coverage(ledger.db, 1, cfg)['complete']
    assert readiness.context_view_input(ledger.db, 1, cfg=cfg)
    assert len(ledger.artifacts('cloud_usage_reserve')) == len(ledger.artifacts('cloud_usage_result')) == len(posts)
    saved, count = receipts(ledger), len(posts)
    assert not saved and count == 0
    for _ in range(3):
        assert advance()['status'] == 'complete'
    assert len(posts) == count and receipts(ledger) == saved
    assert len(publications) > 1
    _, original_identity, original_failures = publications[0]
    _, final_identity, final_failures = publications[-1]
    assert final_identity == original_identity
    assert final_failures <= original_failures
    for row in old_local:
        assert tuple(ledger.db.execute('SELECT * FROM artifacts WHERE artifact_id=?', (row[0],)).fetchone()) == row
