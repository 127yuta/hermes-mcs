"""Acquisition-order bookkeeping for messages inserted out of message-id order."""
from common_testkit import make_ledger


def _insert(store, message_id, first_seen):
    store.db.execute("INSERT INTO messages(message_id,project_id,first_seen) VALUES(?,?,?)",
                     (message_id, 1, first_seen))


def test_message_acquisition_preserves_insertion_order_not_message_id_order(tmp_path):
    store = make_ledger(tmp_path)
    with store.db:
        _insert(store, 100, 10.0)
        _insert(store, 50, 20.0)
        store.db.execute(
            "INSERT INTO messages(message_id,project_id,first_seen) VALUES(?,?,?) "
            "ON CONFLICT(message_id) DO UPDATE SET project_id=excluded.project_id",
            (100, 1, 30.0))
    assert [row[0] for row in store.db.execute(
            "SELECT message_id FROM message_acquisition ORDER BY seq")] == [100, 50]
    assert store.db.execute("SELECT COUNT(*) FROM message_acquisition WHERE message_id=100").fetchone()[0] == 1
    store.close()


def test_message_acquisition_marks_the_existing_rows_as_a_legacy_boundary(tmp_path):
    store = make_ledger(tmp_path)
    store.db.execute("DROP TRIGGER message_acquisition_insert")
    store.db.execute("DROP TABLE message_acquisition")
    store.db.execute("DROP TABLE message_acquisition_state")
    with store.db:
        _insert(store, 100, 10.0)
        _insert(store, 50, 20.0)
    store.close()

    reopened = make_ledger(tmp_path)
    assert reopened.db.execute("SELECT COUNT(*) FROM message_acquisition").fetchone()[0] == 0
    assert reopened.db.execute(
        "SELECT boundary_message_id FROM message_acquisition_state WHERE state_id=1").fetchone()[0] == 100
    with reopened.db:
        _insert(reopened, 75, 40.0)
    assert [row[0] for row in reopened.db.execute(
            "SELECT message_id FROM message_acquisition ORDER BY seq")] == [75]
    reopened.close()
