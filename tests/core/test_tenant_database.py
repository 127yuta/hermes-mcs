"""合成の主台帳・在宅台帳で所属の初回登録、再照合、旧環境の確認を検証する。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier
import time
from types import SimpleNamespace

import pytest

import collection_diagnostics
import history_retention
import homecare_modules
import homecare_settings
import homecare_store
import job_ops
import ledger
import ledger_schema
import mcs_adapter
import mcs_contract
import mcs_tenant
import run_check
import tenant_database as tenant
import tenant_enrollment
import tenant_record


FIRST = "ab" * 16
OTHER = "cd" * 16
STORES = {
    "ledger": ("artifacts", "kind", "tenant_binding_v1", "content"),
    "homecare": ("homecare_settings", "key", "internal.tenant_binding_v1", "value_json"),
}


def _initialize(db, kind):
    db.row_factory = sqlite3.Row
    if kind == "ledger":
        ledger_schema.initialize(db, schema_version=ledger.SCHEMA_VERSION)
    else:
        homecare_store._migrate(db, homecare_store._migration_plan([homecare_modules.CORE]))
    db.row_factory = None


@pytest.fixture(params=STORES)
def store(request):
    kind = request.param
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        _initialize(db, kind)
        yield db, kind


def _closed(db, kind):
    before = db.total_changes
    assert not tenant.verify(db, kind, FIRST)
    assert not tenant.check_legacy(db, kind, 123)
    with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
        tenant.read(db, kind)
    with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
        tenant.bind(db, kind, FIRST, "pharmacy")
    assert db.total_changes == before


def test_binding_is_private_and_cannot_be_replaced(store):
    db, kind = store
    table, column, key, payload = STORES[kind]
    assert tenant.read(db, kind) is None
    assert not tenant.verify(db, kind, FIRST)
    assert tenant.check_legacy(db, kind, None)
    tenant.bind(db, kind, FIRST, "pharmacy")
    assert not db.in_transaction
    rows = db.execute(f"SELECT {payload} FROM {table} WHERE {column}=?", (key,)).fetchall()
    assert len(rows) == 1 and json.loads(rows[0][0]) == {"industry": "pharmacy", "tenant_id": FIRST}
    db.row_factory = sqlite3.Row
    assert tenant.read(db, kind) == FIRST
    assert tenant.verify(db, kind, FIRST) and not tenant.verify(db, kind, OTHER)
    assert not tenant.check_legacy(db, kind, None)
    changes = db.total_changes
    db.execute("PRAGMA query_only=ON")
    tenant.bind(db, kind, FIRST, "pharmacy")
    with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
        tenant.bind(db, kind, OTHER, "pharmacy")
    assert db.total_changes == changes and not db.in_transaction
    db.execute("PRAGMA query_only=OFF")
    if kind == "homecare":
        registry = homecare_modules.Registry([])
        assert key not in homecare_settings.read(db, registry)["settings"]
        with pytest.raises(ValueError, match="unknown_setting"), homecare_store.transaction(db):
            homecare_settings.update_tx(db, registry, None, [{"key": key, "value": OTHER, "expected_version": 1}],
                                        reason="合成", admin=True, resident=True)
    else:
        db.execute("UPDATE artifacts SET created_at=1 WHERE kind=?", (key,))
        history_retention.prune_history(db)
    assert tenant.read(db, kind) == FIRST
    with closing(sqlite3.connect(":memory:")) as restored:
        db.backup(restored)
        assert tenant.verify(restored, kind, FIRST)
        with pytest.raises(ValueError):
            tenant.bind(restored, kind, OTHER, "pharmacy")
        assert tenant.read(restored, kind) == FIRST


def test_binding_respects_the_callers_transaction_and_invalid_input(store):
    db, kind = store
    for invalid in (None, True, 1, "", FIRST[:-1], FIRST + "0", FIRST.upper(), "０" * 32, "x" * 32):
        assert not tenant.verify(db, kind, invalid)
        with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
            tenant.bind(db, kind, invalid, "pharmacy")
    assert tenant.read(db, kind) is None
    db.execute("BEGIN")
    tenant.bind(db, kind, FIRST, "pharmacy")
    assert tenant.read(db, kind) == FIRST and db.in_transaction
    with pytest.raises(ValueError):
        tenant.bind(db, kind, OTHER, "pharmacy")
    assert db.in_transaction and tenant.read(db, kind) == FIRST
    db.rollback()
    assert tenant.read(db, kind) is None
    tenant.bind(db, kind, OTHER, "pharmacy")
    assert tenant.read(db, kind) == OTHER


def test_malformed_marks_and_unknown_kinds_are_never_legacy(store):
    db, kind = store
    table, column, key, payload = STORES[kind]
    _closed(db, "unknown")
    _closed(db, "ledger" if kind == "homecare" else "homecare")
    tenant.bind(db, kind, FIRST, "pharmacy")
    original = db.execute(f"SELECT {payload} FROM {table} WHERE {column}=?", (key,)).fetchone()[0]
    # Another well-formed occupation identifier is a valid mark: it mismatches the office record
    # at comparison time, never at read time. Malformed shapes stay unreadable.
    for damaged in ("not-json", "[]", "{}", original.encode(), original.replace("pharmacy", "Other"),
                    original.replace("pharmacy", "p"), original.replace("pharmacy", "1pharmacy"),
                    original.replace("pharmacy", "pharmacy extra"),
                    original.replace(FIRST, FIRST.upper()), original[:-1] + ',"industry":"pharmacy"}',
                    original[:-1] + ',"account_id":123}'):
        db.execute(f"UPDATE {table} SET {payload}=? WHERE {column}=?", (damaged, key))
        _closed(db, kind)
    db.execute(f"UPDATE {table} SET {payload}=? WHERE {column}=?",
               (original.replace("pharmacy", "midwifery"), key))
    assert tenant.read(db, kind) == FIRST
    assert tenant.verify(db, kind, FIRST)
    assert not tenant.verify(db, kind, FIRST, "pharmacy")
    assert tenant.verify(db, kind, FIRST, "midwifery")
    db.execute(f"UPDATE {table} SET {payload}=? WHERE {column}=?", (original, key))
    if kind == "ledger":
        db.execute("INSERT INTO artifacts(kind,content,created_at) VALUES (?,?,1)", (key, original))
    else:
        db.execute("UPDATE homecare_settings SET version=version+1 WHERE key=?", (key,))
    _closed(db, kind)


def test_a_view_or_two_store_types_cannot_be_adopted():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIEW artifacts AS SELECT 'other' AS kind")
        _closed(db, "ledger")
        db.executescript("DROP VIEW artifacts; CREATE TABLE artifacts(kind); CREATE TABLE homecare_settings(key)")
        for kind in STORES:
            _closed(db, kind)


@pytest.mark.parametrize("kind", STORES)
def test_parallel_first_bind_preserves_one_winner(tmp_path, kind):
    path = tmp_path / f"{kind}.db"
    with closing(sqlite3.connect(path)) as db:
        _initialize(db, kind)
    ready = Barrier(2)

    def register(tenant_id):
        with closing(sqlite3.connect(path)) as db:
            ready.wait(timeout=5)
            try:
                tenant.bind(db, kind, tenant_id, "pharmacy")
            except ValueError:
                return None
            return tenant_id

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(register, (FIRST, OTHER)))
    with closing(sqlite3.connect(path)) as db:
        assert results.count(None) == 1
        assert tenant.read(db, kind) == next(value for value in results if value is not None)


def _unavailable(request, **kwargs):
    assert request["operation"] == "cdp_json"
    raise TimeoutError


@pytest.fixture
def first_tick(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(tenant_record, "device_directory", lambda root: tmp_path / "device")
    monkeypatch.setattr(run_check, "HOME", str(tmp_path))
    adapter = mcs_adapter.MCSAdapter(worker=_unavailable)
    with closing(ledger.Ledger(str(data / "ledger.db"))) as log:
        run_id = log.begin_run(None)
        with pytest.raises(mcs_contract.BootstrapError) as failure:
            adapter.bootstrap_token()
        error = failure.value
        collection_diagnostics.mark_stage(error, "unread")
        run_check._fail_run(log, SimpleNamespace(no_notify=True), {"errors": []}, run_id,
                            "failed", error, mcs_contract.describe_error(error), time.monotonic() + 90,
                            alert="run_failed")
        assert log.db.execute("SELECT kind FROM notify_outbox").fetchone()[0] == "run_failed"
        yield log


def test_install_before_login_can_resume_with_unsent_system_alert(first_tick, tmp_path):
    db = first_tick.db
    before = db.total_changes
    assert tenant.check_legacy(db, "ledger", None)
    assert not tenant.has_collection(db, None)
    assert mcs_tenant.should_enroll(tmp_path, {}, {"mcs_login_id": "synthetic"})
    assert not tenant.check_legacy(db, "ledger", 123, require_profile=True)
    mcs_tenant.preflight(tmp_path, {}, {"mcs_login_id": "synthetic", "homecare": {"modules": ["pharmacy"]}})
    assert db.total_changes == before
    # A throttled tick has no alert of its own. The first one is suppressed without a target.
    run_id = first_tick.begin_run(None)
    first_tick.finish_run(run_id, "failed", "bootstrap_error: token bootstrap failed: BootstrapError")
    db.execute("UPDATE notify_outbox SET state='suppressed',next_try=NULL")
    assert tenant.check_legacy(db, "ledger", None)
    db.execute("UPDATE runs SET status='ok' WHERE run_id=?", (run_id,))
    assert not tenant.check_legacy(db, "ledger", None)


def _reject_startup_mutations(db, *mutations):
    assert tenant.check_legacy(db, "ledger", None)
    for mutation in mutations:
        db.execute("SAVEPOINT mutation")
        assert db.execute(mutation).rowcount == 1
        assert not tenant.check_legacy(db, "ledger", None), mutation
        db.execute("ROLLBACK TO mutation")
        db.execute("RELEASE mutation")


def test_initial_failure_never_exempts_acquisition_or_unverified_notifications(first_tick):
    _reject_startup_mutations(
        first_tick.db,
        "UPDATE runs SET status='ok'", "UPDATE runs SET status='running'",
        "UPDATE runs SET snapshot_ts=1", "UPDATE runs SET error='network_error'",
        "INSERT INTO patients(project_id) VALUES(1)",
        "INSERT INTO message_acquisition(message_id) VALUES(1)",
        "INSERT INTO artifacts(kind,content) VALUES('self_profile_v1','{}')",
        "INSERT INTO fetch_jobs(kind,project_id) VALUES('history',1)",
        "UPDATE notify_outbox SET kind='new_messages'", "UPDATE notify_outbox SET project_id=1",
        "UPDATE notify_outbox SET state='accepted'", "UPDATE notify_outbox SET progress='{}'",
        "UPDATE notify_outbox SET payload='not-json'",
        "UPDATE notify_outbox SET payload=json_set(payload,'$.run_id',99)",
        "UPDATE notify_outbox SET payload=json_set(payload,'$.run_id',json('true'))",
        "UPDATE notify_outbox SET payload=json_set(payload,'$.detail','other')",
        "UPDATE notify_outbox SET payload=json_set(payload,'$.stop.stage','history')",
        "UPDATE notify_outbox SET payload=json_set(payload,'$.message_ids',json('[1]'))",
        "DELETE FROM runs",
    )


def test_initial_account_wait_requires_only_proven_precollection_runs():
    with closing(sqlite3.connect(":memory:")) as db:
        _initialize(db, "ledger")
        db.executemany("INSERT INTO runs(kind,status,error,started_at,finished_at) VALUES(?,'failed',?,1,2)",
                       [(kind, tenant.INITIAL_ACCOUNT_WAIT) for kind in ("tick", "deep", "tick")])
        assert not tenant.has_collection(db, None)
        assert not tenant.check_legacy(db, "ledger", 123, require_profile=True)
        _reject_startup_mutations(
            db,
            "UPDATE runs SET error='account_unverified' WHERE run_id=2",
            "UPDATE runs SET error='account_mismatch' WHERE run_id=1",
            "UPDATE runs SET kind='other' WHERE run_id=1",
            "UPDATE runs SET status='partial' WHERE run_id=2",
            "UPDATE runs SET status='ok' WHERE run_id=3",
            "UPDATE runs SET snapshot_ts=1 WHERE run_id=1",
            "UPDATE runs SET finished_at=NULL WHERE run_id=2",
            "UPDATE runs SET finished_at=1e999 WHERE run_id=3",
            "INSERT INTO patients(project_id) VALUES(1)",
            "INSERT INTO messages(message_id) VALUES(1)",
            "INSERT INTO message_acquisition(message_id) VALUES(1)",
            "INSERT INTO fetch_jobs(kind,project_id) VALUES('discovery',0)",
            "INSERT INTO notify_outbox(kind,route,payload) VALUES('run_failed','text',"
            "json_object('run_id',1,'detail',(SELECT error FROM runs WHERE run_id=1),"
            "'stop',json_object('stage','account','category','login')))",
        )


def test_request_without_its_patient_or_post_blocks_registration(first_tick, tmp_path):
    db = first_tick.db
    with db:
        db.execute("INSERT INTO requests(project_id,source_message_id,source_hash,title,assignee,status,"
                   "revision,created_at,updated_at) VALUES(1,2,'hash','synthetic task','synthetic owner','open',1,1,1)")
    cfg = {"mcs_login_id": "synthetic-login", "mcs_account_user_id": 123}
    assert not tenant.check_legacy(db, "ledger", 123)
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.should_enroll(tmp_path, {}, cfg)
    with pytest.raises(mcs_tenant.TenantError):
        mcs_tenant.preflight(tmp_path, {}, cfg)
    with pytest.raises(mcs_tenant.TenantError):
        tenant_enrollment.enroll(tmp_path, cfg)
    assert not mcs_tenant.registration_started(tmp_path) and not (tmp_path / "device").exists()
    assert tenant.read(db, "ledger") is None
    assert db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 1


def test_startup_metadata_does_not_exempt_business_rows_or_unknown_tables():
    with closing(sqlite3.connect(":memory:")) as db:
        _initialize(db, "ledger")
        db.execute("INSERT INTO notify_recovery_state VALUES(1,1)")
        db.execute("INSERT INTO notification_meta VALUES(1,1)")
        db.execute("INSERT INTO member_directory_state(project_id,digest) VALUES(-2,?)", ("a" * 32,))
        db.execute("INSERT INTO notification_task_reminders VALUES(0,'baseline','2026-01-01',NULL,1)")
        db.execute('CREATE TABLE "legacy""contacts"(project_id)')
        db.execute("ANALYZE")
        _reject_startup_mutations(
            db,
            "INSERT INTO command_receipts VALUES('cmd','hash',1,NULL,'applied','{}',1)",
            "INSERT INTO followup_items(item_id,source_key,kind,project_id,priority,first_seen_at,last_seen_at) "
            "VALUES(printf('%032d',1),'key','mention',1,1,1,1)",
            "INSERT INTO notification_cards(card_key,kind,anchor_key,created_at,updated_at) "
            "VALUES('card','thread','anchor',1,1)",
            "INSERT INTO notification_task_reminders VALUES(1,'due','2026-01-01',NULL,1)",
            "INSERT INTO patient_notify_levels(project_id,level,actor,reason,changed_at) VALUES(1,'all','a','b',1)",
            "INSERT INTO patient_day_marks VALUES(1,'2026-01-01','task',1,'[]',1)",
            "INSERT INTO round_confirmations(message_id,project_id,actor,state,command_id,at) "
            "VALUES(1,1,'owner','assigned','cmd',1)",
            "INSERT INTO member_directory_missing VALUES(1,1,x'00','hash')",
            "UPDATE member_directory_state SET project_id=1",
            "UPDATE member_directory_state SET content=x'00'",
            "UPDATE member_directory_state SET digest=digest||char(0)||'extra'",
            "UPDATE message_acquisition_state SET boundary_message_id=1",
            "UPDATE notification_outbox_idempotency_scan SET last_event_id=1",
            'INSERT INTO "legacy""contacts" VALUES(1)',
        )


def test_jobs_only_before_login_requires_a_matching_empty_discovery_retry(tmp_path):
    adapter = mcs_adapter.MCSAdapter(worker=_unavailable)
    with closing(ledger.Ledger(str(tmp_path / "ledger.db"))) as log:
        for _ in range(2):
            run_id = log.begin_run(None, kind="deep")
            job_ops.seed_discovery(log)
            result = {"errors": []}
            job_ops.run_discovery(adapter, log, result, time.monotonic() + 120)
            with pytest.raises(mcs_contract.MCSError) as failure:
                adapter.self_profile()
            result["errors"].append(f"self_profile: {type(failure.value).__name__}")
            log.finish_run(run_id, "partial", "; ".join(result["errors"]))
            assert tenant.check_legacy(log.db, "ledger", None)
            assert not tenant.has_collection(log.db, None)
        for mutation in ("UPDATE fetch_jobs SET payload='{\"patient\":1}'",
                         "UPDATE fetch_jobs SET updated_at=1", "UPDATE fetch_jobs SET next_try=1",
                         "UPDATE fetch_jobs SET next_try=1e999", "UPDATE fetch_jobs SET next_try=updated_at+1801",
                         "DELETE FROM fetch_jobs", "DELETE FROM runs WHERE run_id=1"):
            log.db.execute(mutation)
            assert not tenant.check_legacy(log.db, "ledger", None), mutation
            log.db.rollback()


def test_legacy_requires_the_configured_direct_account_across_all_profiles():
    with closing(sqlite3.connect(":memory:")) as db:
        assert tenant.read(db, "ledger") is None
        assert tenant.check_legacy(db, "ledger", None)
        db.executescript("CREATE TABLE artifacts(kind TEXT, content TEXT); CREATE TABLE messages(message_id INTEGER)")
        assert tenant.read(db, "ledger") is None
        db.execute("INSERT INTO messages VALUES(1)")
        assert not tenant.check_legacy(db, "ledger", 123)

        def profile(sender, source="users/self"):
            db.execute("INSERT INTO artifacts VALUES('self_profile_v1',?)",
                       (json.dumps({"sender_id": sender, "sender_id_source": source}),))

        profile(456, "station")
        assert not tenant.check_legacy(db, "ledger", 456)
        profile(123)
        profile("123")
        assert tenant.has_collection(db, None)
        assert tenant.has_collection(db, 123)
        with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
            tenant.has_collection(db, 456)
        assert tenant.check_legacy(db, "ledger", 123)
        for invalid in (None, False, 0, 456, "123", 2**63):
            assert not tenant.check_legacy(db, "ledger", invalid)
        profile(456)
        profile(123)
        with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
            tenant.has_collection(db, None)
        assert not tenant.check_legacy(db, "ledger", 123)
        db.execute("INSERT INTO artifacts VALUES('tenant_binding_v1','{}')")
        _closed(db, "ledger")


@pytest.mark.parametrize("raw", [
    "not-json", "[]", '{"sender_id_source":"users/self","sender_id":true}',
    '{"sender_id_source":"users/self","sender_id":2,"sender_id":1}',
])
def test_legacy_does_not_guess_from_a_broken_profile(raw):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE artifacts(kind,content)")
        db.execute("INSERT INTO artifacts VALUES('self_profile_v1',?)", (raw,))
        assert not tenant.check_legacy(db, "ledger", 1)


def test_a_failed_insert_only_rolls_back_its_own_savepoint():
    with closing(sqlite3.connect(":memory:")) as db:
        _initialize(db, "ledger")
        db.execute("CREATE TRIGGER corrupt AFTER INSERT ON artifacts WHEN NEW.kind='tenant_binding_v1' "
                   "BEGIN UPDATE artifacts SET model='other' WHERE artifact_id=NEW.artifact_id; END")
        db.execute("INSERT INTO artifacts(kind) VALUES('synthetic')")
        with pytest.raises(ValueError):
            tenant.bind(db, "ledger", FIRST, "pharmacy")
        assert db.in_transaction
        assert db.execute("SELECT kind FROM artifacts").fetchall() == [("synthetic",)]
