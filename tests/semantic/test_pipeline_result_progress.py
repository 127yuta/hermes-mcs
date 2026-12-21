"""Processing freshness keeps acquisition, job completion and validated audit coverage distinct."""
from contextlib import closing
import json

import pytest

from ledger import Ledger
from operational_progress import pipeline_progress
from semantic_runtime import config_generation
from semantic_testkit import _cfg, _message, _patient

NOW = 2_000_000_000.0


def _job(ledger, mid, *, state='done', generation='synthetic-generation'):
    jid = ledger.job_add('semantic', 1, mid, payload={'generation': generation})
    ledger.db.execute('UPDATE fetch_jobs SET state=?,created_at=?,updated_at=?,next_try=0 WHERE job_id=?',
                      (state, NOW - 20, NOW - 10, jid))
    return {'job_id': jid, 'generation': generation, 'status': 'done', 'kind': 'semantic',
            'project_id': 1, 'cohort': 'backfill', 'completed_at': NOW - 10}


def _record(ledger, metrics, *, cfg=None, complete=True):
    observation = {'version': 1, 'started_at': NOW - 200, 'finished_at': NOW - 1,
                   'complete': complete, 'config_generation': config_generation(cfg or _cfg())}
    ledger.artifact_add('semantic_drain_run', json.dumps({
        'observation': observation, 'job_metrics': metrics}))
    ledger.db.execute("UPDATE artifacts SET created_at=? WHERE kind='semantic_drain_run'", (NOW - 1,))


def test_pending_ages_use_first_seen_and_enqueue_time_instead_of_post_time(tmp_path):
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _patient(ledger)
        ledger.save_messages([_message(1)], project_id=1)
        _job(ledger, 1, state='pending')
        ledger.db.execute('UPDATE messages SET first_seen=?,posted_at_ts=?', (NOW - 40, NOW - 100000))
        before = ledger.db.total_changes
        report = pipeline_progress(ledger.db, _cfg(), now=NOW)
        slot = report['queues']['backfill']
        assert slot['oldest_enqueued_at'] == NOW - 20 and slot['oldest_age_s'] == 20
        assert slot['oldest_acquired_at'] == NOW - 40 and slot['oldest_acquired_age_s'] == 40
        assert slot['acquisition_time_unknown'] == 0
        assert report['queue_age_basis'] == 'fetch_jobs.created_at'
        assert report['acquisition_age_basis'] == 'messages.first_seen_not_posted_at'
        assert report['slo'] == {'status': 'target_not_defined', 'target_s': None}
        assert ledger.db.total_changes == before


def test_retired_semantic_jobs_are_counted_apart_from_other_failures(tmp_path):
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _patient(ledger)
        ledger.save_messages([_message(1), _message(2)], project_id=1)
        retired = _job(ledger, 1, state='failed')['job_id']
        _job(ledger, 2, state='failed')
        ledger.db.execute("UPDATE fetch_jobs SET reason_code='semantic_retired' WHERE job_id=?", (retired,))
        slot = pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']
        assert slot['failed'] == 2 and slot['retired'] == 1


def test_reprocess_jobs_are_counted_apart_from_unanalysed_posts(tmp_path):
    """A notification-free reprocess keeps its months-old post: counted apart, out of the new-post age."""
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _patient(ledger)
        ledger.save_messages([_message(1), _message(2), _message(3)], project_id=1)
        _job(ledger, 1, state='pending')
        flags = {'generation': 'synthetic-generation', 'reprocess_only': True, 'notification_free': True}
        old = ledger.job_add('semantic', 1, 2, payload={**flags, 'targets': [2]})
        # A first adoption of a never-analysed post carries the same flags but stays in the backlog.
        first = ledger.job_add('semantic', 1, 3, payload={**flags, 'targets': [3]})
        ledger.db.execute('UPDATE fetch_jobs SET created_at=?,updated_at=?,next_try=0 WHERE job_id=?',
                          (NOW - 20, NOW - 10, first))
        from semantic_policy import KIND_BUNDLE, KIND_SUMMARY
        ledger.artifact_add(KIND_SUMMARY, '{}', project_id=1, message_id=2)
        # A preparation record alone (the thread bundle on its parent) is no result the reader has.
        ledger.artifact_add(KIND_BUNDLE, '{}', project_id=1, message_id=3)
        ledger.db.execute('UPDATE fetch_jobs SET created_at=?,updated_at=?,next_try=0 WHERE job_id=?',
                          (NOW - 20, NOW - 10, old))
        ledger.db.execute('UPDATE messages SET first_seen=? WHERE message_id=1', (NOW - 40,))
        ledger.db.execute('UPDATE messages SET first_seen=? WHERE message_id IN (2,3)', (NOW - 90 * 86400,))
        slot = pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']
        assert slot['pending'] == 3 and slot['reprocess'] == 1
        assert slot['oldest_acquired_age_s'] == 90 * 86400
        # The never-analysed adoption keeps the backlog's age; only the analysed reprocess is set apart.
        assert slot['oldest_new_acquired_age_s'] == 90 * 86400
        ledger.db.execute('DELETE FROM fetch_jobs WHERE job_id=?', (first,))
        slot = pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']
        assert slot['reprocess'] == 1 and slot['oldest_new_acquired_age_s'] == 40
        # A reprocess keyed by its analysed parent (2) that also carries a fresh unanalysed reply (3):
        # the backlog's age is the reply's, not the parent's.
        ledger.db.execute('UPDATE fetch_jobs SET payload=? WHERE job_id=?',
                          (json.dumps({**flags, 'targets': [2, 3]}), old))
        ledger.db.execute('UPDATE messages SET first_seen=? WHERE message_id=3', (NOW - 300,))
        ledger.db.execute('UPDATE messages SET first_seen=? WHERE message_id=1', (NOW - 200,))
        slot = pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']
        assert slot['reprocess'] == 0 and slot['oldest_new_acquired_age_s'] == 300
        # A size-failure stub is no summary the reader has: its replay stays in the backlog.
        ledger.db.execute('UPDATE fetch_jobs SET payload=? WHERE job_id=?',
                          (json.dumps({**flags, 'targets': [2]}), old))
        assert pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']['reprocess'] == 1
        ledger.db.execute("DELETE FROM artifacts WHERE kind=? AND message_id=2", (KIND_SUMMARY,))
        ledger.artifact_add(KIND_SUMMARY, '{}', project_id=1, message_id=2, meta={'output_overlong': True})
        assert pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']['reprocess'] == 0


@pytest.mark.parametrize("flag", ["input_oversize", "output_overlong"])
def test_latest_summary_failure_is_not_hidden_by_an_older_summary(tmp_path, flag):
    from semantic_policy import KIND_SUMMARY
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _patient(ledger)
        ledger.save_messages([_message(1)], project_id=1)
        ledger.db.execute("UPDATE messages SET first_seen=?", (NOW - 9000,))
        ledger.job_add("semantic", 1, 1, payload={"generation": "synthetic", "reprocess_only": True,
                                                "notification_free": True, "targets": [1]})
        for meta, expected in (({}, 1), ({flag: True}, 0), ({}, 1)):
            ledger.artifact_add(KIND_SUMMARY, "{}", project_id=1, message_id=1, meta=meta)
            slot = pipeline_progress(ledger.db, _cfg(), now=NOW)["queues"]["backfill"]
            assert slot["reprocess"] == expected
            assert slot["oldest_new_acquired_age_s"] == (None if expected else 9000)


def test_a_snapshot_without_reason_codes_still_counts_its_queues(tmp_path):
    """A supported older snapshot has no reason_code column: retired counts 0 and the queue read stays."""
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _patient(ledger)
        ledger.save_messages([_message(1)], project_id=1)
        _job(ledger, 1, state='failed')
        ledger.db.execute('ALTER TABLE fetch_jobs DROP COLUMN reason_code')
        slot = pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']
        assert slot['failed'] == 1 and slot['retired'] == 0


@pytest.mark.parametrize('first_seen', [None, 'invalid', -1, NOW + 1, float('inf')])
def test_missing_or_invalid_acquisition_is_unknown_without_post_time_fallback(tmp_path, first_seen):
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _patient(ledger)
        ledger.save_messages([_message(1)], project_id=1)
        _job(ledger, 1, state='pending')
        ledger.db.execute('UPDATE messages SET first_seen=?,posted_at_ts=?', (first_seen, NOW - 100000))
        slot = pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']
        assert slot['oldest_acquired_at'] is None and slot['oldest_acquired_age_s'] is None
        assert slot['acquisition_time_unknown'] == 1


def test_last_completion_requires_live_job_generation_and_config(tmp_path):
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        valid = _job(ledger, 1)
        obsolete = _job(ledger, 2)
        ledger.db.execute('UPDATE fetch_jobs SET payload=? WHERE job_id=?',
                          (json.dumps({'generation': 'replaced'}), obsolete['job_id']))
        _record(ledger, [{**valid, 'completed_at': NOW - 60}, {**obsolete, 'completed_at': NOW - 2}])
        report = pipeline_progress(ledger.db, _cfg(), now=NOW)
        assert report['queues']['backfill']['throughput']['latest_completed_at'] == NOW - 60
        assert report['last_scheduler_at'] == NOW - 1
        assert report['completion_observation_window_s'] == 3600
        assert report['completion_basis'] == 'recorded_current_job_completion_not_clinical_or_delivery'
        assert report['result_validity']['status'] == 'not_evaluated'
        changed = pipeline_progress(ledger.db, _cfg('off'), now=NOW)
        assert changed['queues']['backfill']['throughput']['latest_completed_at'] is None
        assert changed['last_scheduler_at'] is None


def test_partial_scheduler_pass_does_not_assert_job_completion(tmp_path):
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _record(ledger, [_job(ledger, 1)], complete=False)
        report = pipeline_progress(ledger.db, _cfg(), now=NOW)
        assert report['last_scheduler_at'] == NOW - 1
        assert report['queues']['backfill']['throughput']['latest_completed_at'] is None
        assert report['scheduler_basis'] == 'recorded_current_config_drain_pass_not_completion'


def test_observer_reuses_existing_bounded_quality_scan(tmp_path, monkeypatch):
    import semantic_metrics
    import semantic_observe

    path = str(tmp_path / 'synthetic.db')
    Ledger(path).close()
    calls = []

    def quality(ledger, cfg, *, checkpoint):
        calls.append(True)
        checkpoint()
        return {'available': True, 'denominator': 4, 'complete': 3, 'incomplete': 1,
                'audit_statuses': {'PASS': 2, 'NEEDS_REVIEW': 1}}

    monkeypatch.setattr(semantic_metrics, 'current_quality', quality)
    result = semantic_observe.observe(path, _cfg())
    validity = result['pipeline_progress']['result_validity']
    assert calls == [True]
    assert validity == {'status': 'recorded', 'reason': None,
        'basis': 'current_terminal_summary_audit_pair_not_clinical_accuracy',
        'denominator': 4, 'complete': 3, 'incomplete': 1,
        'audit_statuses': {'PASS': 2, 'NEEDS_REVIEW': 1}}


def test_oldest_queue_and_acquisition_can_belong_to_different_jobs(tmp_path):
    with closing(Ledger(str(tmp_path / 'synthetic.db'))) as ledger:
        _patient(ledger)
        ledger.save_messages([_message(1), _message(2)], project_id=1)
        first = _job(ledger, 1, state='pending')
        second = _job(ledger, 2, state='pending')
        ledger.db.execute('UPDATE fetch_jobs SET created_at=? WHERE job_id=?', (NOW - 1000, first['job_id']))
        ledger.db.execute('UPDATE fetch_jobs SET created_at=? WHERE job_id=?', (NOW - 10, second['job_id']))
        ledger.db.execute('UPDATE messages SET first_seen=? WHERE message_id=1', (NOW - 1100,))
        ledger.db.execute('UPDATE messages SET first_seen=? WHERE message_id=2', (NOW - 100000,))
        slot = pipeline_progress(ledger.db, _cfg(), now=NOW)['queues']['backfill']
        assert slot['oldest_age_s'] == 1000
        assert slot['oldest_acquired_age_s'] == 100000
        assert slot['acquisition_time_unknown'] == 0
