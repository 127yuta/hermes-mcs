"""1.0.13 #3: reconcile and history-deepen failures keep stable reason codes."""
import mcs_contract
import json
import time

import collection_diagnostics
import collection_stages
import job_ops
import command_drain
from ingest_testkit import _ledger, _message


def _row(db, kind, pid=1):
    return db.db.execute(
        "SELECT state,attempts,reason_code,payload FROM fetch_jobs"
        " WHERE kind=? AND project_id=?", (kind, pid)).fetchone()


def test_reconcile_failures_record_code_without_losing_progress(tmp_path):
    db = _ledger(tmp_path)
    try:
        db.ensure_patient(1)
        db.job_add("reconcile", 1, payload={"page": 4, "passes": 2,
                                            "last_pass_at": 123.0})
        err = mcs_contract.MCSError("http", status=404)

        class Raises:
            def fetch_history(self, pid, since, **kw):
                raise err

        job_ops.run_reconcile_jobs(Raises(), db, {"errors": []},
                                   time.monotonic() + 100)
        row = _row(db, "reconcile")
        # code recorded, but a 4xx does not permanently fail the rotation
        assert (row["state"], row["attempts"], row["reason_code"]) == \
            ("pending", 1, "http_404")
        assert json.loads(row["payload"])["passes"] == 2

        class Partial:
            def fetch_history(self, pid, since, **kw):
                return mcs_contract.MessageBatch(
                    [_message(mid=50)], pages=1,
                    error=mcs_contract.MCSError("schema_error"))

        db.db.execute("UPDATE fetch_jobs SET next_try=0")
        job_ops.run_reconcile_jobs(Partial(), db, {"errors": []},
                                   time.monotonic() + 100)
        row = _row(db, "reconcile")
        assert (row["state"], row["attempts"], row["reason_code"]) == \
            ("pending", 2, "schema_error")
        pl = json.loads(row["payload"])
        assert (pl["page"], pl["passes"], pl["last_pass_at"]) == (5, 2, 123.0)
    finally:
        db.close()


def test_history_diagnostics_keep_status_without_request_details(tmp_path):
    db = _ledger(tmp_path)
    try:
        db.ensure_patient(1)
        db.save_messages([_message(mid=50, project_id=1)], project_id=1)
        db.job_add("history", 1, payload={"since": 1, "page": 2})
        db.job_add("reconcile", 1, payload={"page": 2, "passes": 1})
        coverage = db.coverage_ts(1)

        class Adapter:
            def fetch_latest(self, pid):
                raise mcs_contract.MCSError("http_error", "GET /synthetic", status=404)

            def fetch_history(self, pid, since, **kw):
                if "start_page" not in kw:
                    raise mcs_contract.MCSError("http_error", "GET /synthetic", status=404)
                return mcs_contract.MessageBatch([], pages=1, error=mcs_contract.MCSError(
                    "http_error", "GET /synthetic", status=429))

        result = {"errors": []}
        adapter, until = Adapter(), time.monotonic() + 150
        order = collection_stages.stage_self_probe(adapter, db, result, until, 1)
        collection_stages.stage_backfill(adapter, db, result, until, 1, order=order)
        job_ops.run_history_jobs(adapter, db, result, until)
        job_ops.run_reconcile_jobs(adapter, db, result, until)
        assert result["errors"] == [
            "probe 1: http_error(status=404)", "backfill 1: http_error(status=404)",
            "import 1: http_error(status=429)", "reconcile 1: http_error(status=429)"]
        assert [collection_diagnostics.classify(e) for e in result["errors"]] == [
            "server", "server", "rate_limit", "rate_limit"]
        assert db.coverage_ts(1) == coverage and not db.probe_marker(1)
        for kind in ("history", "reconcile"):
            row = _row(db, kind)
            assert (row["state"], row["attempts"], row["reason_code"]) == ("pending", 1, "http_429")
    finally:
        db.close()


def test_reconcile_invalid_payload_records_code(tmp_path):
    db = _ledger(tmp_path)
    try:
        db.ensure_patient(1)
        db.job_add("reconcile", 1, payload={"page": 0})
        job_ops.run_reconcile_jobs(object(), db, {"errors": []},
                                   time.monotonic() + 100)
        row = _row(db, "reconcile")
        assert (row["state"], row["reason_code"]) == ("failed", "invalid_payload")
    finally:
        db.close()


def test_import_deepen_fails_corrupt_job_with_invalid_payload(tmp_path, monkeypatch):
    db = _ledger(tmp_path)
    fails = []
    real_fail = db.job_fail
    # the import immediately revives the same row, so observe the call
    monkeypatch.setattr(db, "job_fail", lambda job_id, **kw: (
        fails.append(kw), real_fail(job_id, **kw)))
    try:
        db.ensure_patient(1)
        db.job_add("history", 1, payload={"since": 0, "page": 7})
        db.db.execute("UPDATE fetch_jobs SET payload='[]' WHERE project_id=1")
        db.db.commit()
        cmd_dir = tmp_path / "cmd"
        cmd_dir.mkdir()
        (cmd_dir / "synthetic.json").write_text(
            json.dumps({"cmd": "import", "project_id": 1}))
        command_drain.drain_commands(db, {"errors": []}, str(cmd_dir))
        assert fails == [{"reason_code": "invalid_payload"}]
    finally:
        db.close()
