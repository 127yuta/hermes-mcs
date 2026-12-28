"""合成の主台帳・在宅台帳で所属の初回登録、再照合、旧環境の確認を検証する。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from threading import Barrier

import pytest

import history_retention
import homecare_modules
import homecare_settings
import homecare_store
import ledger
import ledger_schema
import tenant_database as tenant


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
        tenant.bind(db, kind, FIRST)
    assert db.total_changes == before


def test_binding_is_private_and_cannot_be_replaced(store):
    db, kind = store
    table, column, key, payload = STORES[kind]
    assert tenant.read(db, kind) is None
    assert not tenant.verify(db, kind, FIRST)
    assert tenant.check_legacy(db, kind, None)
    tenant.bind(db, kind, FIRST)
    assert not db.in_transaction
    rows = db.execute(f"SELECT {payload} FROM {table} WHERE {column}=?", (key,)).fetchall()
    assert len(rows) == 1 and json.loads(rows[0][0]) == {"industry": "pharmacy", "tenant_id": FIRST}
    db.row_factory = sqlite3.Row
    assert tenant.read(db, kind) == FIRST
    assert tenant.verify(db, kind, FIRST) and not tenant.verify(db, kind, OTHER)
    assert not tenant.check_legacy(db, kind, None)
    changes = db.total_changes
    db.execute("PRAGMA query_only=ON")
    tenant.bind(db, kind, FIRST)
    with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
        tenant.bind(db, kind, OTHER)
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
            tenant.bind(restored, kind, OTHER)
        assert tenant.read(restored, kind) == FIRST


def test_binding_respects_the_callers_transaction_and_invalid_input(store):
    db, kind = store
    for invalid in (None, True, 1, "", FIRST[:-1], FIRST + "0", FIRST.upper(), "０" * 32, "x" * 32):
        assert not tenant.verify(db, kind, invalid)
        with pytest.raises(ValueError, match="^tenant_database_mismatch$"):
            tenant.bind(db, kind, invalid)
    assert tenant.read(db, kind) is None
    db.execute("BEGIN")
    tenant.bind(db, kind, FIRST)
    assert tenant.read(db, kind) == FIRST and db.in_transaction
    with pytest.raises(ValueError):
        tenant.bind(db, kind, OTHER)
    assert db.in_transaction and tenant.read(db, kind) == FIRST
    db.rollback()
    assert tenant.read(db, kind) is None
    tenant.bind(db, kind, OTHER)
    assert tenant.read(db, kind) == OTHER


def test_malformed_marks_and_unknown_kinds_are_never_legacy(store):
    db, kind = store
    table, column, key, payload = STORES[kind]
    _closed(db, "unknown")
    _closed(db, "ledger" if kind == "homecare" else "homecare")
    tenant.bind(db, kind, FIRST)
    original = db.execute(f"SELECT {payload} FROM {table} WHERE {column}=?", (key,)).fetchone()[0]
    for damaged in ("not-json", "[]", "{}", original.encode(), original.replace("pharmacy", "other"),
                    original.replace(FIRST, FIRST.upper()), original[:-1] + ',"industry":"pharmacy"}',
                    original[:-1] + ',"account_id":123}'):
        db.execute(f"UPDATE {table} SET {payload}=? WHERE {column}=?", (damaged, key))
        _closed(db, kind)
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
                tenant.bind(db, kind, tenant_id)
            except ValueError:
                return None
            return tenant_id

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(register, (FIRST, OTHER)))
    with closing(sqlite3.connect(path)) as db:
        assert results.count(None) == 1
        assert tenant.read(db, kind) == next(value for value in results if value is not None)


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
        assert tenant.check_legacy(db, "ledger", 123)
        for invalid in (None, False, 0, 456, "123", 2**63):
            assert not tenant.check_legacy(db, "ledger", invalid)
        profile(456)
        profile(123)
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
            tenant.bind(db, "ledger", FIRST)
        assert db.in_transaction
        assert db.execute("SELECT kind FROM artifacts").fetchall() == [("synthetic",)]
