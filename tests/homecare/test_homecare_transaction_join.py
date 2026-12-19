"""The nested-join contract of homecare_store.transaction: outermost commits or rolls back the whole."""
import sqlite3

import pytest

import homecare_catalog
import homecare_store
from homecare_store import transaction

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _insert_staff(db, name):
    db.execute("INSERT INTO staff(name,version,created_at,updated_at) VALUES(?,1,0.0,0.0)", (name,))


def _write_staff(db, name):
    """Write the way a `_tx` callee does: through transaction(), which joins any open outer transaction."""
    with transaction(db):
        _insert_staff(db, name)


def _staff_count(db):
    return db.execute("SELECT COUNT(*) FROM staff").fetchone()[0]


def test_a_single_transaction_commits_and_an_error_rolls_it_back(db):
    with transaction(db):
        _insert_staff(db, "合成 一人目")
    assert _staff_count(db) == 1
    with pytest.raises(ValueError):
        with transaction(db):
            _insert_staff(db, "合成 取り消し")
            raise ValueError("合成の失敗")
    assert _staff_count(db) == 1


def test_inner_block_joins_without_closing_the_outer_transaction(db):
    with transaction(db):
        assert db.in_transaction
        with transaction(db):
            pass
        assert db.in_transaction, "inner block must not commit nor close the outer transaction"
    assert not db.in_transaction


def test_failed_commit_releases_writer_and_discards_all_nested_writes(db):
    db.execute("CREATE TEMP TABLE parent(id INTEGER PRIMARY KEY)")
    db.execute("CREATE TEMP TABLE child(ref INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        with transaction(db):
            _write_staff(db, "合成 取り消し")
            db.execute("INSERT INTO child VALUES(1)")
            assert _staff_count(db) == 1
    assert not db.in_transaction and _staff_count(db) == 0
    assert not db.execute("SELECT 1 FROM child").fetchone()
    _write_staff(db, "合成 次の更新")
    assert not db.in_transaction and _staff_count(db) == 1


@pytest.mark.parametrize("scope", [transaction, homecare_store.read_snapshot])
def test_automatic_rollback_keeps_the_original_database_error(db, scope):
    db.execute("CREATE TEMP TABLE evidence(id INTEGER UNIQUE ON CONFLICT ROLLBACK)")
    db.execute("INSERT INTO evidence VALUES(1)")
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        with scope(db):
            db.execute("INSERT INTO evidence VALUES(1)")
    assert not db.in_transaction


def test_inner_writes_are_rolled_back_when_the_outer_fails_after_them(db):
    """An inner block that already finished must not have committed on its own."""
    with pytest.raises(ValueError):
        with transaction(db):
            _write_staff(db, "合成 内側")
            raise ValueError("合成の外側の失敗")
    assert _staff_count(db) == 0


def test_an_inner_failure_rolls_back_writes_made_by_the_outer(db):
    with pytest.raises(sqlite3.IntegrityError):
        with transaction(db):
            _insert_staff(db, "合成 外側")
            with transaction(db):
                _insert_staff(db, "合成 内側")
                raise sqlite3.IntegrityError("合成の内側の失敗")
    assert _staff_count(db) == 0


def test_nested_writes_commit_atomically_when_the_outermost_completes(db):
    """The batching case the join exists for: a caller and its operations land as one commit."""
    with transaction(db):
        _insert_staff(db, "合成 外側")
        _write_staff(db, "合成 内側")
    assert _staff_count(db) == 2
    assert not db.in_transaction


def test_a_joining_write_alone_still_commits_on_its_own(db):
    """Without an outer transaction the same callee is the outermost and commits normally."""
    _write_staff(db, "合成 単独")
    assert _staff_count(db) == 1


def test_per_row_writes_split_failures_from_successes_when_the_caller_separates_transactions(db):
    """The no-SAVEPOINT contract: a per-row ingest opens one transaction per row, so a bad row
    rolls back alone and the rows before and after it still commit."""
    written = []
    for index, fail in enumerate((False, True, False)):
        try:
            with transaction(db):
                _insert_staff(db, f"合成 行{index}")
                if fail:
                    raise ValueError("合成の行の失敗")
            written.append(index)
        except ValueError:
            pass
    assert written == [0, 2]
    assert _staff_count(db) == 2
