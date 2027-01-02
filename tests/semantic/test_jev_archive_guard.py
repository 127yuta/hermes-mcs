"""Archived posts remain eligible for analysis without gaining notification rights."""
from contextlib import closing
import json
import time

import pytest

from extract_testkit import _hash, _v2_artifact
from patient_read_scope import patient_scope_valid
import semantic_drain
from semantic_testkit import _FakeJev, _cfg, _ledger, _message, _patient
from test_local_jev import _local_judge_llm


def _seed_archive(ledger):
    _patient(ledger)
    with ledger.db:
        ledger.db.execute("UPDATE patients SET is_archived=1 WHERE project_id=1")
    ledger.save_messages([_message()], project_id=1, semantic=True, notify={"source": "unread"})
    _v2_artifact(ledger, 1, _hash(ledger))


def _drain(ledger, llm):
    external = _FakeJev()
    result = {"errors": []}
    out = semantic_drain.run_due(
        ledger, _cfg("enforce", budget=0, extract_qc="annotate"), result,
        time.monotonic() + 300, jev_client=external, llm_fn=llm)
    assert not result["errors"] and not out["failed"]
    assert not external.requests_made and not ledger.artifacts("semantic_usage")
    assert not ledger.db.execute("SELECT 1 FROM notify_outbox").fetchone()
    return out["done"]


def test_readable_archive_finishes_automatic_analysis_and_qc_without_notification(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        _seed_archive(ledger)
        assert not patient_scope_valid(ledger.db, 1)
        assert _drain(ledger, _local_judge_llm) == 2
        for kind in ("semantic_assess", "extract_qc"):
            rows = ledger.artifacts(kind)
            assert rows and all(json.loads(row["meta"])["judge"] == "local" for row in rows)
        assert not ledger.artifacts("extract_qc_skipped")


@pytest.mark.parametrize("change", [
    "UPDATE patients SET fetch_state='forbidden',fetch_reason=NULL",
    "UPDATE patients SET fetch_reason='forbidden'",
    "UPDATE patients SET fetch_reason='access_revoked'",
    "UPDATE patients SET fetch_reason='permission_denied'",
    "UPDATE patients SET is_archived=2",
    "UPDATE patients SET fetch_reason=zeroblob(1)",
    "UPDATE patients SET fetch_state=printf('%1025s','')",
    "DELETE FROM patients",
])
def test_archive_does_not_bypass_patient_checks_for_automatic_judgments(tmp_path, change):
    with closing(_ledger(tmp_path)) as ledger:
        _seed_archive(ledger)
        with ledger.db:
            assert ledger.db.execute(change).rowcount == 1
        assert _drain(ledger, lambda *a, **kw: pytest.fail("unreadable patient")) == 0
        assert not ledger.artifacts("semantic_bundle") and not ledger.artifacts("extract_qc_wait")
        assert not ledger.artifacts("extract_qc")


@pytest.mark.parametrize("archived", [False, True])
def test_external_qc_still_requires_an_active_patient(tmp_path, monkeypatch, archived):
    import bounded_http
    import semantic_jev as jev

    sent = []

    def post(url, method, body, timeout, **kwargs):
        sent.append(method)
        answers = {}
        for qid, question in body["questions"].items():
            answers[qid] = {"type": "choice", "choice": "routine", "confidence": 1.0,
                            "probabilities": {k: float(k == "routine") for k in question["criteria"]}}
        return 200, {}, json.dumps({"model": body["model"], "answers": answers}).encode()

    monkeypatch.setattr(jev, "quality_api_key", lambda: "synthetic")
    monkeypatch.setattr(jev, "quality_key_current", lambda *args: True)
    monkeypatch.setattr(bounded_http, "bounded_http_request", post)
    with closing(_ledger(tmp_path)) as ledger:
        _patient(ledger)
        with ledger.db:
            ledger.db.execute("UPDATE patients SET is_archived=?", (archived,))
        ledger.save_messages([_message()])
        _v2_artifact(ledger, 1, _hash(ledger), content={"urgency": "routine"})
        cfg = _cfg("assist", judge="jev", extract_qc="annotate")
        result = {"errors": []}
        semantic_drain.run_due(ledger, cfg, result, time.monotonic() + 300, llm_fn=_local_judge_llm)
        assert not result["errors"]
        assert sent == ([] if archived else ["POST"])
        assert len(ledger.artifacts("semantic_usage")) == len(sent)
        assert len(ledger.artifacts("extract_qc")) == len(sent)
