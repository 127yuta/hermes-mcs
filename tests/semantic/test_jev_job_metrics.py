"""Jev request observations must never change reservations, retry limits or circuit inputs."""
import json
from contextlib import closing
from types import SimpleNamespace

import pytest

import artifact_content
import bounded_http
import semantic_drain
import semantic_drain_accounting as accounting
import semantic_evaluation
import semantic_jev as jev
from semantic_testkit import _seeded


@pytest.fixture
def metrics(tmp_path, monkeypatch):
    """Record each synthetic job through the same accounting and persistence as a drain."""
    monkeypatch.setattr(jev, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None))
    circuit = []
    monkeypatch.setattr(accounting.cloud_circuit, "record_jev_attempt", lambda _, error: circuit.append(error))
    with closing(_seeded(tmp_path)) as ledger:
        def begin(client, status="retry"):
            job = dict(job_id=1, project_id=1, message_id=1, created_at=0, kind=accounting.QC_JOB_KIND)
            token = SimpleNamespace(generation=1, payload_raw="{}", attempts=0)
            out = dict(job_metrics=[], done_by_kind={}, done=int(status == "done"), failed=0,
                       deferred=int(status == "deferred"), budget_exhausted=False, left=0,
                       elapsed_s=1, oldest_pending_job_age_s=0, lanes={})
            account = accounting._JobAccounting(ledger, job, client, lambda _: None, out)
            before = client.requests_made
            calls = len(circuit)

            def finish():
                account.stop(status)
                scfg = {"mode": "assist"}
                used = account.record(token, "qc", status, scfg, reserve_fn=lambda *_: None)
                assert used == client.requests_made - before
                assert circuit[calls:] == ([client.last_error] if used else [])
                result = {"errors": []}
                accounting._persist_drain_accounting(
                    ledger, scfg, out, result, {"arrival": 0, "backfill": 0, "qc": 1}, True, {})
                assert not result["errors"]
                stored = ledger.db.execute(
                    "SELECT content FROM artifacts WHERE kind=? ORDER BY artifact_id DESC LIMIT 1",
                    (accounting.KIND_DRAIN_RUN,)).fetchone()
                assert json.loads(artifact_content.json_text(stored[0]))["job_metrics"] == out["job_metrics"]
                return out["job_metrics"][0]

            return finish

        yield begin


def test_only_proven_unsent_is_discounted_and_old_rows_still_evaluate(metrics):
    events = iter((bounded_http.NotSentTimeout, TimeoutError, OSError))
    reserved = []

    def post(*_):
        raise next(events)("synthetic")

    client = jev.JevClient("synthetic", max_attempts=3, post_fn=post)
    finish = metrics(client)
    with pytest.raises(jev.JevError, match="transport"):
        client.evaluate({}, {}, 60, reserve_fn=lambda *_: reserved.append(1))
    row = finish()
    assert len(reserved) == client.requests_made == 3
    assert row["jev_requests"] == row["usage"]["unreported_requests"] == 2
    assert row["usage"]["reported_requests"] == 0
    old = dict(job_id=2, project_id=1, elapsed_s=1, jev_requests=1)
    report = semantic_evaluation.evaluate_runs([{"account_id": "synthetic", "result": {
        "run_id": 1, "semantic": {"mode": "assist", "job_metrics": [row, old]}}}])
    assert report["metrics"]["run_jev_requests"]["total"] == 3
    assert report["jev_usage"]["run"]["missing_jobs"] == 1


@pytest.mark.parametrize("stop", ["qc", "cap", "unsent", "late"])
def test_rate_limit_survives_only_in_this_jobs_diagnostics(metrics, stop):
    client = jev.JevClient("synthetic", max_attempts=1 if stop == "qc" else 2)
    if stop == "cap":
        client.request_cap = 1

    def request(*args, **kwargs):
        if client.requests_made == 1:
            return 429, {}, b""
        raise bounded_http.NotSentTimeout("synthetic")

    def transport(call, *args, **kwargs):
        response = call(*args, **kwargs)
        if stop == "late":
            raise semantic_drain._LateLockRetake("jev")
        return response

    client.request = request
    finish = metrics(client, "done" if stop == "qc" else "deferred")
    with pytest.raises(semantic_drain._LateLockRetake if stop == "late" else jev.JevError):
        client.evaluate({}, {}, 60, transport=transport)
    row = finish()
    assert row["jev_requests"] == row["usage"]["unreported_requests"] == 1
    assert row["jev_error"] == {"kind": "rate_limited", "detail": "http_429", "status": 429, "class": "retry"}
    assert getattr(client.last_error, "kind", None) == {
        "qc": "rate_limited", "late": None, "cap": "budget_exceeded", "unsent": "timeout"}[stop]
    assert metrics(client)()["jev_error"] is None


@pytest.mark.parametrize("later", [200, 402, 503])
def test_newer_response_supersedes_rate_limit(metrics, later):
    def post(body, _timeout):
        if client.requests_made == 1:
            return 429, {}, b""
        return later, {}, json.dumps({"model": body["model"], "answers": {},
                                      "usage": {"input_tokens": 1, "output_tokens": 2}}).encode()

    client = jev.JevClient("synthetic", max_attempts=2, post_fn=post)
    finish = metrics(client)
    if later == 200:
        client.evaluate({}, {}, 60)
    else:
        with pytest.raises(jev.JevError):
            client.evaluate({}, {}, 60)
    row = finish()
    assert row["jev_requests"] == 2
    assert row["usage"]["reported_requests"] == int(later == 200)
    assert (row["jev_error"] or {}).get("status") == (None if later == 200 else later)


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("refusal", ["key", "day"])
def test_rejected_second_send_is_excluded_once_even_if_retake_masks_it(metrics, late, refusal):
    client = jev.JevClient("synthetic", max_attempts=2)
    reserved = []

    def request(*args, **kwargs):
        if len(reserved) == 1:
            return 429, {}, b""
        if refusal == "day":
            raise bounded_http.ReservationDayChanged()
        raise jev.JevError("no_api_key", "jev_key_changed")

    def transport(call, *args, **kwargs):
        try:
            return call(*args, **kwargs)
        finally:
            if late and len(reserved) == 2:
                raise semantic_drain._LateLockRetake("jev")

    client.request = request
    finish = metrics(client, "deferred")
    with pytest.raises(semantic_drain._LateLockRetake if late else jev.JevError):
        client.evaluate({}, {}, 60, reserve_fn=lambda *_: reserved.append(1), transport=transport)
    row = finish()
    assert len(reserved) == 2
    assert client.requests_made == (2 if late else 1)
    assert row["jev_requests"] == row["usage"]["unreported_requests"] == 1
    assert row["jev_error"]["status"] == 429


@pytest.mark.parametrize("extra", [0, 1])
def test_oversized_rate_limit_response_keeps_protocol_error(metrics, extra):
    def post(*_):
        return 429, {}, b"x" * (jev.MAX_RESPONSE_BYTES + extra)

    client = jev.JevClient("synthetic", max_attempts=1, post_fn=post)
    finish = metrics(client)
    with pytest.raises(jev.JevError):
        client.evaluate({}, {}, 60)
    row = finish()
    assert row["jev_requests"] == 1
    assert row["jev_error"]["kind"] == ("protocol_error" if extra else "rate_limited")
    assert row["jev_error"]["detail"] == ("response_too_large" if extra else "http_429")


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("stage", ["spawn", "communicate", "refused"])
def test_only_worker_start_failure_proves_no_send(metrics, monkeypatch, stage, late):
    client = jev.JevClient("synthetic", max_attempts=2)
    reserved = []
    failure = FileNotFoundError("synthetic")

    class Worker:
        returncode = 0

        def poll(self):
            return self.returncode

        def communicate(self, **kwargs):
            if len(reserved) == 1:
                return b'{"ok":true,"status":429,"headers":{},"body":""}', b""
            if stage == "communicate":
                raise failure
            return b'{"ok":false,"error":"connection_refused"}', b""

    def start(*args, **kwargs):
        if len(reserved) == 2 and stage == "spawn":
            raise failure
        return Worker()

    def transport(call, *args, **kwargs):
        try:
            return call(*args, **kwargs)
        except OSError as error:
            if stage == "refused":
                assert type(error) is ConnectionRefusedError
                assert str(error) == "http worker connection refused"
            else:
                assert error is failure and str(error) == "synthetic"
            if late:
                raise semantic_drain._LateLockRetake("jev") from None
            raise

    monkeypatch.setattr(bounded_http, "time", jev.time)
    monkeypatch.setattr(bounded_http.subprocess, "Popen", start)
    finish = metrics(client, "deferred" if late else "done")
    with pytest.raises(semantic_drain._LateLockRetake if late else jev.JevError):
        client.evaluate({}, {}, 60, reserve_fn=lambda *_: reserved.append(1), transport=transport)
    row = finish()
    assert client.requests_made == len(reserved) == 2
    assert row["jev_requests"] == row["usage"]["unreported_requests"] == (1 if stage == "spawn" else 2)
    assert (row["jev_error"] or {}).get("status") == (429 if stage == "spawn" else None)
