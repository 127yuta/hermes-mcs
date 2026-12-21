"""health.json の semantic_jobs が、試行に数えない保留の連続回数を件数だけで示す（判定には使わない）。

Synthetic jobs and temp DB only."""
import json

import health_report
from test_health_observation_budget import _semantic_job, stored as stored


def test_semantic_jobs_reports_unsent_defer_runs_beside_the_verdict(stored):
    _semantic_job(stored, 1, json.dumps({"eligible": True, "unsent_defers": {"key": "s", "count": 5}}))
    _semantic_job(stored, 2, json.dumps({"eligible": True, "unsent_defers": {"key": "s", "count": 2}}))
    _semantic_job(stored, 3, json.dumps({"eligible": True}))
    _semantic_job(stored, 4, "not json")
    jobs = health_report.build_health(stored, {"errors": [], "notify": {}}, "ok", cfg={})["semantic_jobs"]
    assert jobs["pending"] == 4
    assert (jobs["unsent_defer_pending"], jobs["unsent_defer_max"]) == (2, 5)
    assert jobs["unsent_defer_limit"] > 0


def test_semantic_jobs_counts_jobs_whose_local_handover_is_refused(stored):
    _semantic_job(stored, 1, json.dumps({"eligible": True}))
    _semantic_job(stored, 2, json.dumps({"eligible": True}))
    stored.execute("UPDATE fetch_jobs SET reason_code='cloud_handover_refused' WHERE message_id=1")
    stored.commit()
    jobs = health_report.build_health(stored, {"errors": [], "notify": {}}, "ok", cfg={})["semantic_jobs"]
    assert jobs["handover_refused_pending"] == 1
