"""初回登録前の空の抽出・意味解析を、取得済みの台帳と区別する。"""
from contextlib import closing
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

import collection_diagnostics
import extract_llm
import extract_llm_runner
import extract_llm_selection
import job_ops
import ledger
import llm_availability
import mcs_adapter
import mcs_contract
import mcs_tenant
import run_check
import semantic_drain
import semantic_policy
import tenant_database
import tenant_enrollment
import tenant_record


CONFIG = {"mcs_login_id": "synthetic", "homecare": {"modules": ["pharmacy"]}}


@pytest.fixture
def startup(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(tenant_record, "device_directory", lambda root: tmp_path / "device")
    monkeypatch.setattr(run_check, "HOME", str(tmp_path))
    monkeypatch.setattr(extract_llm_runner, "load_config", lambda: {})
    monkeypatch.setattr(extract_llm_selection, "_stale_gc_at", 0)
    monkeypatch.setattr(extract_llm_selection, "_STALE_GC_BUDGET_S", 60)
    monkeypatch.setattr(llm_availability, "disk_free_mb", lambda db: 1000000)
    monkeypatch.setattr(semantic_policy, "runtime_key_present", lambda cfg, root: False)
    monkeypatch.setattr(semantic_drain, "_invalidated_at", None)
    with closing(ledger.Ledger(str(data / "ledger.db"))) as log:
        yield log


def _fail_before_login(log):
    error = mcs_contract.BootstrapError("token bootstrap failed: MCSError")
    collection_diagnostics.mark_stage(error, "unread")
    run_check._fail_run(log, SimpleNamespace(no_notify=True), {"errors": []}, log.begin_run(None),
                        "failed", error, mcs_contract.describe_error(error), time.monotonic() + 90,
                        alert="run_failed")
    assert log.db.execute("SELECT kind FROM notify_outbox").fetchone()[0] == "run_failed"

    def unavailable(request, **kwargs):
        assert request["operation"] == "cdp_json"
        raise TimeoutError

    adapter = mcs_adapter.MCSAdapter(worker=unavailable)
    run_id = log.begin_run(None, kind="deep")
    job_ops.seed_discovery(log)
    result = {"errors": []}
    job_ops.run_discovery(adapter, log, result, time.monotonic() + 120)
    with pytest.raises(mcs_contract.MCSError) as failure:
        adapter.self_profile()
    result["errors"].append(f"self_profile: {type(failure.value).__name__}")
    log.finish_run(run_id, "partial", "; ".join(result["errors"]))


def _extract(log):
    out = extract_llm.run_pending(log, allow_cloud=False, limit=1, budget_s=60)
    assert out["done"] == out["failed"] == 0 and not out.get("gc_error") and not out.get("updated")
    assert log.db.execute("SELECT state FROM fetch_jobs WHERE kind='extract_stale_gc'").fetchone()[0] == "done"


def _drain(log, *, lane="realtime"):
    result = {"errors": []}
    out = semantic_drain.run_due(log, {}, result, time.monotonic() + 120, lane=lane,
                                 llm_fn=lambda *a, **kw: pytest.fail("unexpected inference"))
    assert out["done"] == out["failed"] == 0 and not result["errors"]
    assert log.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind='semantic_policy'").fetchone()[0] == 1
    return json.loads(log.db.execute("SELECT payload FROM fetch_jobs WHERE kind='semantic_sched'").fetchone()[0])


@pytest.mark.parametrize("extract,passes,failures", [
    (True, 0, False), (False, 1, False), (True, 1, True), (True, 2, True), (True, 3, True)])
def test_empty_real_passes_can_enroll_without_proving_a_previous_account(
        startup, tmp_path, extract, passes, failures):
    if failures:
        _fail_before_login(startup)
    if extract:
        _extract(startup)
    for phase in ("verify", "verify_patients", "waiting")[:passes]:
        assert _drain(startup)["inference_reprocess"]["phase"] == phase
    db = startup.db
    before = db.total_changes
    assert not tenant_database.has_collection(db, None)
    assert not tenant_database.check_legacy(db, "ledger", 123, require_profile=True)
    mcs_tenant.preflight(tmp_path, {}, CONFIG)
    assert db.total_changes == before
    tenant_enrollment.enroll(tmp_path, CONFIG)
    assert tenant_database.verify(db, "ledger", mcs_tenant.tenant_id(tmp_path))


def test_backlog_can_select_a_turn_before_the_next_scan(startup, tmp_path, monkeypatch):
    monkeypatch.setattr(semantic_drain, "_invalidated_at", time.monotonic())
    assert _drain(startup, lane="backlog") == {"reprocess_archive_turn": True}
    mcs_tenant.preflight(tmp_path, {}, CONFIG)
    tenant_enrollment.enroll(tmp_path, CONFIG)
    assert tenant_database.verify(startup.db, "ledger", mcs_tenant.tenant_id(tmp_path))


def test_any_unproven_history_still_prevents_registration(startup, tmp_path):
    _fail_before_login(startup)
    _extract(startup)
    for phase in ("verify", "verify_patients", "waiting"):
        assert _drain(startup)["inference_reprocess"]["phase"] == phase
    db = startup.db
    assert tenant_database.check_legacy(db, "ledger", None)
    for mutation in (
            "UPDATE runs SET status='crashed'",
            "UPDATE notify_outbox SET kind='health_watch_stalled'",
            "UPDATE fetch_jobs SET next_try=0 WHERE kind='discovery'",
            "UPDATE fetch_jobs SET state='pending' WHERE kind='semantic_sched'",
            "UPDATE fetch_jobs SET project_id=1 WHERE kind='semantic_sched'",
            "UPDATE fetch_jobs SET message_id=1 WHERE kind='extract_stale_gc'",
            "UPDATE fetch_jobs SET payload=json_set(payload,'$.highwater',1) WHERE kind='extract_stale_gc'",
            "UPDATE fetch_jobs SET payload=json_set(payload,'$.inference_reprocess.upper',1) WHERE kind='semantic_sched'",
            "UPDATE fetch_jobs SET payload=json_set(payload,'$.inference_reprocess.patient_upper',1) "
            "WHERE kind='semantic_sched'",
            "UPDATE fetch_jobs SET payload=json_set(payload,'$.inference_reprocess.cap_day','2026-02-31') "
            "WHERE kind='semantic_sched'",
            "UPDATE fetch_jobs SET payload=json_set(payload,'$.inference_reprocess.waiting_reasons.patients.1',1) "
            "WHERE kind='semantic_sched'",
            "UPDATE fetch_jobs SET payload=json_set(payload,'$.inference_reprocess.cap_patients.1',1) "
            "WHERE kind='semantic_sched'",
            "UPDATE fetch_jobs SET payload=json_set(payload,'$.new_field',0) WHERE kind='semantic_sched'",
            "UPDATE artifacts SET project_id=1",
            "UPDATE artifacts SET model='other'",
            "UPDATE artifacts SET meta='{\"patient\":1}'",
            "UPDATE artifacts SET content='invalid'",
            "INSERT INTO artifacts(kind,content) VALUES('other','{}')",
            "INSERT INTO patients(project_id) VALUES(1)"):
        db.execute("SAVEPOINT mutation")
        assert db.execute(mutation).rowcount
        assert not tenant_database.check_legacy(db, "ledger", None), mutation
        db.execute("ROLLBACK TO mutation")
        db.execute("RELEASE mutation")

    with db:
        db.execute("UPDATE fetch_jobs SET payload=json_set(payload,'$.input_holds.1',1) WHERE kind='semantic_sched'")
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.preflight(tmp_path, {}, CONFIG)
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(tmp_path, CONFIG)
    assert tenant_database.read(db, "ledger") is None
    assert not mcs_tenant.registration_started(tmp_path)


def test_old_ledger_without_message_relation_trigger_rejects_scoped_policy():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE artifacts(artifact_id,kind,project_id,message_id,model,meta,created_at,content)")
        db.execute("INSERT INTO artifacts VALUES(1,'semantic_policy',NULL,NULL,'','{}',1,?)", ("a" * 64,))
        assert tenant_database.check_legacy(db, "ledger", None)
        db.execute("UPDATE artifacts SET message_id=1")
        assert not tenant_database.check_legacy(db, "ledger", None)
