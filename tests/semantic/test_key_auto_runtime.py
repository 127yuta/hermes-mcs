"""Automatic provider selection preserves explicit rollout and durable request caps."""
from contextlib import closing
from functools import partial
import json
import time

import pytest

import ledger
import mcs_view
import run_check
import semantic
import semantic_drain
import semantic_jev as jev
import semantic_policy
import semantic_render
import semantic_runtime as runtime
import semantic_store
from semantic_testkit import BODY, _FakeJev, _llm, _message, _seeded


@pytest.mark.parametrize("mode", ["off", "shadow", "assist"])
def test_explicit_mode_without_budget_keeps_zero_requests(mode):
    resolved, errors = semantic_policy.semantic_config(
        {"semantic": {"mode": mode, "project_ids": [1]}}, key_present=True)
    assert not errors
    assert resolved["mode"] == mode
    assert resolved["daily_request_budget"] == 0


def _local_or_summary_llm(prompt, timeout=None, max_tokens=None, *, medication_status=None):
    if "Answer every question independently" not in prompt:
        return _llm(prompt)
    questions = json.loads(prompt.rsplit("\nquestions:\n", 1)[1])
    answers = {}
    for qid, question in questions.items():
        if question.get("type") == "choice":
            options = list(question.get("criteria") or {})
            pick = ("complete" if qid == "source_fact_coverage"
                    else ("present" if qid == "has_medication" else "absent") if qid.startswith("has_")
                    else "supports" if "supports" in options else options[0])
            if qid == "status" and medication_status is not None:
                pick = medication_status
            answers[qid] = {"type": "choice", "choice": pick, "confidence": 0.9,
                            "probabilities": {opt: (0.9 if opt == pick else 0.1 / max(1, len(options) - 1))
                                              for opt in options}}
        else:
            answers[qid] = {"type": "noul", "noul": 0.9}
    return json.dumps({"answers": answers}, ensure_ascii=False)


def test_standing_stop_after_a_scheduled_reservation_defers_without_post(tmp_path, monkeypatch):
    monkeypatch.setattr(jev, "api_key", lambda root=None: "synthetic")
    db = _seeded(tmp_path)
    original = runtime.usage_reserver

    def reserve_then_stop(*args, **kwargs):
        reserve = original(*args, **kwargs)

        def after(*params):
            receipt = reserve(*params)
            db.artifact_add("cloud_control", "paused")
            return receipt
        return after

    def refused(*args, **kwargs):
        pytest.fail("the scheduled POST must not start after an installation-wide stop")

    monkeypatch.setattr(runtime, "usage_reserver", reserve_then_stop)
    try:
        client = jev.JevClient(api_key="synthetic", post_fn=refused, max_attempts=1)
        out = semantic_drain.run_due(db, {}, {"errors": []}, time.monotonic() + 300,
                                     jev_client=client, llm_fn=_llm)
        assert client.requests_made == 0 and len(db.artifacts("semantic_usage")) == 1
        assert out["defer_reasons"] == {"paused": 1}
        assert client.last_error.detail == "cloud_stopped"
        job = db.db.execute("SELECT state,attempts FROM fetch_jobs WHERE kind='semantic'").fetchone()
        assert tuple(job) == ("pending", 0)
    finally:
        db.close()


def test_standing_stop_defers_a_jev_job_without_spending_an_attempt(tmp_path, monkeypatch):
    monkeypatch.setattr(jev, "api_key", lambda root=None: "synthetic")
    db = _seeded(tmp_path)
    try:
        db.artifact_add("cloud_control", "paused")
        client = _FakeJev()
        client.api_key = "synthetic"
        out = semantic_drain.run_due(db, {}, {"errors": []}, time.monotonic() + 300,
                                     jev_client=client, llm_fn=_llm)
        assert client.requests_made == 0 and not db.artifacts("semantic_usage")
        assert out["defer_reasons"] == {"paused": 1}
        job = db.db.execute("SELECT state,attempts FROM fetch_jobs WHERE kind='semantic'").fetchone()
        assert tuple(job) == ("pending", 0)
    finally:
        db.close()


@pytest.mark.parametrize("key", [None, "synthetic-unused-key"])
def test_default_runs_assist_summary_and_loops_without_notification_promotion(tmp_path, monkeypatch, key):
    monkeypatch.setattr(jev, "api_key", lambda root=None: key)
    db = _seeded(tmp_path)
    client = _FakeJev() if key is not None else None
    if client is not None:
        client.api_key = key
    try:
        result = {"errors": []}
        assert run_check._semantic_enabled(db, {}, result)
        out = semantic_drain.run_due(
            db, {}, result, time.monotonic() + 300, jev_client=client,
            llm_fn=_local_or_summary_llm if key is None else _llm)
        # Semantic is local-first (LP6): without a Jev key it defaults to the
        # local judge; with a Jev key it uses external Jev, and assist output is
        # never promoted to notices.
        assert out["mode"] == "assist" and out["done"] >= 1
        if client is not None:
            assert client.requests_made >= 1
        assert run_check._semantic_seeding({})
        assert db.artifacts("semantic_assess", message_id=1)
        assert db.artifacts("semantic_summary", message_id=1)
        if key is None:
            assess_rows = db.artifacts("semantic_assess", message_id=1)
            assert all(row["model"].startswith("local-jev/") for row in assess_rows)
            primary_metas = [json.loads(row["meta"]) for row in assess_rows
                             if json.loads(row["meta"]).get("fact_id") is None]
            assert any(meta.get("technical_status") == "complete" and meta.get("judge") == "local"
                       for meta in primary_metas)
            assert db.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind='semantic_usage'").fetchone()[0] == 0
        assert not db.db.execute("SELECT 1 FROM notify_outbox WHERE kind='semantic_notice'").fetchone()
        assert run_check._semantic_skipped({}, "background_worker")["mode"] == "assist"
    finally:
        db.close()


@pytest.mark.parametrize("key", [None, "synthetic"], ids=["local", "jev"])
@pytest.mark.parametrize("assessment,expected", [("planned", "PASS"), ("cancelled", "NEEDS_REVIEW")])
def test_same_patient_evidence_review_retry_and_expiry(tmp_path, monkeypatch, key, assessment, expected):
    """Compare the same source and verdicts, independent of the order of each judge's choices."""
    monkeypatch.setattr(jev, "api_key", lambda root=None: key)
    client = _FakeJev(choice_map={"status": assessment}) if key else None
    if client:
        client.api_key = key
    llm = _llm if key else partial(_local_or_summary_llm, medication_status=assessment)
    evaluate = jev.evaluate_once_more

    def interrupted(judge, state, questions, deadline, **kwargs):
        if all(qid.startswith("claim_") for qid in questions):
            raise jev.JevError("http_500", retryable=True)
        return evaluate(judge, state, questions, deadline, **kwargs)

    def snapshot():
        path = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots"))
        with closing(mcs_view.View(path)) as view:
            return view.read("semantic", project=1, message_id=1)["semantic"]

    with closing(_seeded(tmp_path)) as db:
        def drain():
            return semantic_drain.run_due(db, {}, {"errors": []}, time.monotonic() + 300,
                                          jev_client=client, llm_fn=llm)

        with monkeypatch.context() as outage:
            outage.setattr(jev, "evaluate_once_more", interrupted)
            first = drain()
        assert first["done"] == 0 and first["deferred"] == 1
        pending = snapshot()
        summary = pending["semantic_summary"][0]
        assert summary["effective_status"] == pending["semantic_audit"][0]["effective_status"] == "PENDING"
        notice = semantic_render.render_notice(db.db, 1, 1, summary["content"], summary["effective_status"],
                                               quality="full")
        assert "要約：要確認" in notice and "原文確認" in notice and "自動検査完了" not in notice
        with db.db:
            db.db.execute("UPDATE fetch_jobs SET next_try=0 WHERE kind='semantic' AND state='pending'")
        assert drain()["done"] == 1
        retried = snapshot()
        audit = retried["semantic_audit"][0]
        assert audit["effective_status"] == expected
        assert ("medication_detail_mismatch" in {f["code"] for f in audit["content"]["findings"]}) == (
            assessment == "cancelled")
        facts = retried["semantic_facts"][0]
        assert facts["current"] and facts["artifact_id"] == pending["semantic_facts"][0]["artifact_id"]
        claim = retried["semantic_summary"][0]["content"]["claims"][0]
        assert claim["evidence_refs"] == summary["content"]["claims"][0]["evidence_refs"]
        ref, = claim["evidence_refs"]
        evidence = facts["content"]["evidence"][ref]
        assert evidence["message_id"] == 1
        assert BODY[evidence["start_codepoint"]:evidence["end_codepoint"]] == evidence["quote"] == "カロナール300mgを1日3回に変更"
        if client:
            assert client.requests_made > 0
        else:
            assert not db.artifacts("semantic_usage")
            assert all(row["model"].startswith("local-jev/") for row in retried["semantic_assess"])
        assert not db.db.execute("SELECT 1 FROM notify_outbox WHERE kind='semantic_notice'").fetchone()
        db.save_messages([_message(2, parent=1, body="先ほどの依頼を訂正します。")])
        expired = snapshot()
        for kind in ("semantic_facts", "semantic_summary", "semantic_audit"):
            row = expired[kind][0]
            assert row["artifact_id"] == retried[kind][0]["artifact_id"]
            assert not row["current"] and row["effective_status"] == "STALE"


@pytest.mark.parametrize("block", [{"mode": "off"}, {"project_ids": []}])
def test_explicit_disable_or_empty_scope_prevents_auto_replay(tmp_path, monkeypatch, block):
    monkeypatch.setattr(jev, "api_key", lambda root=None: "synthetic-unused-key")
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"semantic": block}))
    db = _seeded(tmp_path)
    try:
        before = db.db.execute("SELECT COUNT(*) FROM fetch_jobs").fetchone()[0]
        assert semantic.seed(db, 1, cfg_path=str(path)) is None
        assert db.db.execute("SELECT COUNT(*) FROM fetch_jobs").fetchone()[0] == before
    finally:
        db.close()


def test_removed_key_leaves_local_semantic_open_at_side_effect_guard(tmp_path, monkeypatch):
    key = ["synthetic-unused-key"]
    monkeypatch.setattr(jev, "api_key", lambda root=None: key[0])
    db = _seeded(tmp_path)
    try:
        row = db.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone()
        args = dict(deadline=time.monotonic() + 30, expected_config_generation=None,
                    expected_mode="assist", cfg_path="synthetic-config.json",
                    load_cfg=lambda _: {}, parse_cfg=semantic_policy.runtime_config)
        runtime.guard(db, runtime.JobToken.from_row(row), **args)
        key[0] = None
        runtime.guard(db, runtime.JobToken.from_row(row), **args)
    finally:
        db.close()


def test_retry_cannot_exceed_hard_daily_10000_cap(tmp_path, monkeypatch):
    db = _seeded(tmp_path)
    posts = []
    monkeypatch.setattr(jev.time, "sleep", lambda _: None)
    try:
        db.artifact_add("semantic_usage", "{}", model=jev.default_model(),
                        meta={"jev_requests": jev.DAILY_REQUEST_LIMIT - 1})
        row = db.db.execute("SELECT * FROM fetch_jobs WHERE kind='semantic'").fetchone()
        reserve = runtime.usage_reserver(
            db, runtime.JobToken.from_row(row), kind="semantic_usage", model=jev.default_model(),
            project_id=1, message_id=1, daily_request_budget=jev.DAILY_REQUEST_LIMIT + 1)
        def post(body, timeout):
            posts.append(body)
            return 429, {"Retry-After": "0"}, b"{}"
        client = jev.JevClient(api_key="synthetic-unused-key", post_fn=post)
        question = {"q": jev.noul_question("Synthetic", "yes", "no")}
        with pytest.raises(jev.JevError) as failure:
            runtime.bind_jev(client, lambda _: None, reserve).evaluate(
                {"target": {"text": "synthetic"}}, question, time.monotonic() + 30)
        assert failure.value.kind == "budget_exceeded"
        assert len(posts) == 1
        assert semantic_store.jev_usage_today(db) == jev.DAILY_REQUEST_LIMIT
    finally:
        db.close()
