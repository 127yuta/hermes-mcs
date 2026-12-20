"""Notification health indexes preserve results and bound history scans."""
from types import SimpleNamespace

import notify_recovery
import notify_recovery_guidance
import notify_delivery_health
import pytest
from common_testkit import make_ledger


INDEXES = ('idx_nparts_state_delivery', 'idx_nattempts_unsettled_created')
TABLES = ('notification_cards', 'notification_renders', 'notification_render_parts',
          'notification_delivery_attempts')


def _seed(db):
    cards, renders, parts, attempts = [], [], [], []
    for card in range(1, 161):
        cards.append((card, f'synthetic-card-{card}', 'thread', 'synthetic-anchor',
                      'delivered', float(card), float(card)))
        for rev in range(1, 9):
            seq = (card - 1) * 8 + rev
            delivery = f'synthetic-delivery-{seq}'
            renders.append((delivery, card, 'update', rev, 1, f'hash-{seq}',
                            f'correlation-{seq}', 'delivered', float(seq), float(seq)))
            state = 'unknown' if seq % 43 == 0 else 'granted' if seq % 47 == 0 else 'delivered'
            attempts.append((f'attempt-{seq}', delivery, f'command-{seq}', state, float(seq)))
            for part in range(10):
                part_state = ('unknown' if seq % 41 == 0 and part == 1 else
                              'not_sent' if seq % 37 == 0 and part == 2 else 'delivered')
                parts.append((delivery, f'part-{part}', 'body_part', part, part_state,
                              f'synthetic-part-{part}', float(seq * 10 + part)))
    with db:
        db.executemany(
            'INSERT INTO notification_cards(card_id,card_key,kind,anchor_key,delivery_state,'
            'created_at,updated_at) VALUES(?,?,?,?,?,?,?)', cards)
        db.executemany(
            'INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,'
            'payload_hash,correlation,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)', renders)
        db.executemany(
            'INSERT INTO notification_render_parts(delivery_id,part_id,kind,idx,state,name,updated_at) '
            'VALUES(?,?,?,?,?,?,?)', parts)
        db.executemany(
            'INSERT INTO notification_delivery_attempts(attempt_id,delivery_id,begin_command_id,'
            'state,created_at) VALUES(?,?,?,?,?)', attempts)


def _rows(db):
    return {name: sorted((tuple(row) for row in db.execute(f'SELECT * FROM {name}')), key=repr)
            for name in TABLES}


def _observe(db):
    return (notify_delivery_health.layout_migration_counts(db),
            notify_delivery_health.incomplete_parts_health(db, 100_000),
            notify_recovery_guidance.part_hold_report(db), notify_delivery_health.health_cards(db))


def _operations(db, query):
    steps = 0

    def progress():
        nonlocal steps
        steps += 1
        return 0

    db.set_progress_handler(progress, 100)
    try:
        result = query(db)
    finally:
        db.set_progress_handler(None, 0)
    return result, steps


def test_reopen_adds_indexes_without_changing_health_or_history(tmp_path, monkeypatch):
    monkeypatch.setattr(notify_delivery_health, 'time', SimpleNamespace(time=lambda: 100_000.0))
    monkeypatch.setattr(notify_recovery, 'time', SimpleNamespace(time=lambda: 100_000.0))
    store = make_ledger(tmp_path)
    try:
        _seed(store.db)
        for name in INDEXES:
            store.db.execute(f'DROP INDEX {name}')
        store.db.commit()
        version = store.db.execute('PRAGMA user_version').fetchone()[0]
        original_rows = _rows(store.db)
        original, old_ops = _operations(store.db, _observe)
        original_layout, old_layout_ops = _operations(store.db, notify_delivery_health.layout_migration_counts)
        store.close()

        store = make_ledger(tmp_path)
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == version
        assert _rows(store.db) == original_rows
        indexes = {row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert set(INDEXES) <= indexes
        assert [row[2] for row in store.db.execute(f'PRAGMA index_info({INDEXES[0]})')] == [
            'state', 'delivery_id']
        assert [row[2] for row in store.db.execute(f'PRAGMA index_info({INDEXES[1]})')] == [
            'created_at', 'delivery_id']
        updated, new_ops = _operations(store.db, _observe)
        updated_layout, new_layout_ops = _operations(store.db, notify_delivery_health.layout_migration_counts)
        assert updated == original
        assert updated_layout == original_layout
        assert new_layout_ops < old_layout_ops
        assert new_ops < old_ops
        store.close()

        store = make_ledger(tmp_path)
        assert _rows(store.db) == original_rows
        assert _observe(store.db) == original
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == version
    finally:
        store.close()


def _seed_scope_history(db, mixed):
    cards, renders, parts = [], [], []
    for card in range(1, 33):
        cards.append((card, f'synthetic-card-{card}', 'thread', 'synthetic-anchor',
                      'slack', 'delivered', 1.0, 1.0))
        for rev in range(1, 49):
            delivery = f'synthetic-delivery-{card}-{rev}'
            profile = f'profile-{rev % 8}' if mixed and rev > 3 else 'profile-0'
            renders.append((delivery, card, rev, profile, 'synthetic-app', 'synthetic-team',
                            'synthetic-channel', delivery, float(rev), float(rev)))
            for part in range(3):
                state = 'unknown' if rev <= 3 and part == 0 else 'delivered'
                digest = ('a' if state == 'unknown' or (card == 1 and rev == 48 and part == 0)
                          else 'b') * 64
                parts.append((delivery, f'part-{part}', 'body_part', part, state,
                              f'body-{part}', digest,
                              'synthetic-remote' if state == 'delivered' else None, float(rev)))
    with db:
        db.executemany(
            'INSERT INTO notification_cards(card_id,card_key,kind,anchor_key,transport,'
            'delivery_state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)', cards)
        db.executemany(
            'INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,'
            'transport,profile,application_id,team_id,channel_id,payload_hash,correlation,'
            "state,created_at,updated_at) VALUES(?,?,'update',?,1,'slack',?,?,?,?,'h',?,"
            "'delivered',?,?)", renders)
        db.executemany(
            'INSERT INTO notification_render_parts(delivery_id,part_id,kind,idx,state,name,'
            'payload_sha256,remote_id,updated_at) VALUES(?,?,?,?,?,?,?,?,?)', parts)


def test_incomplete_parts_share_the_later_history_of_one_destination(tmp_path):
    store = make_ledger(tmp_path)
    try:
        db = store.db
        _seed_scope_history(db, mixed=False)

        def observe(db):
            return notify_delivery_health.incomplete_parts_health(db, 100_000)

        sparse, sparse_ops = _operations(db, observe)
        assert sparse['total'] == 31 * 3
        # The same 48 revisions now have six times as many unfinished parts. Only
        # the first card has a matching receipt, and only in its last revision.
        with db:
            db.execute("UPDATE notification_render_parts SET state='unknown',payload_sha256=?,remote_id=NULL "
                       "WHERE idx=0 AND delivery_id IN (SELECT delivery_id FROM notification_renders "
                       "WHERE render_rev BETWEEN 4 AND 18)", ('a' * 64,))
        before = db.total_changes
        crowded, crowded_ops = _operations(db, observe)
        assert crowded['by_state']['unknown'] == crowded['total'] == 31 * 18
        assert crowded['cards'] == sparse['cards'] == 31
        assert db.total_changes == before
        assert crowded_ops < 4 * sparse_ops
    finally:
        store.close()


@pytest.mark.parametrize('mixed', [False, True], ids=['same-scope', 'mixed-scopes'])
def test_delivered_scope_index_preserves_results_and_reduces_vm_work(tmp_path, mixed):
    index = 'idx_nrenders_delivered_scope_rev'
    store = make_ledger(tmp_path)
    try:
        _seed_scope_history(store.db, mixed)
        store.db.execute(f'DROP INDEX {index}')
        store.db.commit()
        version = store.db.execute('PRAGMA user_version').fetchone()[0]
        original_rows = _rows(store.db)
        original, old_ops = _operations(
            store.db, lambda db: notify_delivery_health.incomplete_parts_health(db, 100_000))
        assert original['total'] == 93
        assert original['by_state']['unknown'] == 93
        store.close()

        store = make_ledger(tmp_path)
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == version
        assert _rows(store.db) == original_rows
        assert [row[2] for row in store.db.execute(f'PRAGMA index_info({index})')] == [
            'card_id', 'transport', 'profile', 'application_id', 'guild_id', 'team_id',
            'channel_id', 'render_rev']
        sql = store.db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (index,)).fetchone()[0]
        assert "WHERE state='delivered'" in sql
        updated, new_ops = _operations(
            store.db, lambda db: notify_delivery_health.incomplete_parts_health(db, 100_000))
        assert updated == original
        assert new_ops < old_ops
        store.close()

        store = make_ledger(tmp_path)
        assert _rows(store.db) == original_rows
        assert notify_delivery_health.incomplete_parts_health(store.db, 100_000) == original
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == version
        assert store.db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name=?", (index,)).fetchone()[0] == 1
    finally:
        store.close()


def _seed_cancelled_backlog(db):
    """Delivered cards with a few unfinished parts, plus many cancelled renders whose parts stay unfinished."""
    _seed_scope_history(db, mixed=False)
    renders, parts = [], []
    for seq in range(1, 401):
        delivery = f'synthetic-cancelled-{seq}'
        renders.append((delivery, (seq % 32) + 1, 100 + seq, delivery, float(seq), float(seq)))
        for part in range(4):
            parts.append((delivery, f'part-{part}', 'body_part', part,
                          ('pending', 'held', 'not_sent', 'pending')[part], f'body-{part}', float(seq)))
    with db:
        db.executemany(
            'INSERT INTO notification_renders(delivery_id,card_id,op,render_rev,route_epoch,'
            "transport,payload_hash,correlation,state,created_at,updated_at) "
            "VALUES(?,?,'update',?,1,'slack','h',?,'cancelled',?,?)", renders)
        db.executemany(
            'INSERT INTO notification_render_parts(delivery_id,part_id,kind,idx,state,name,updated_at) '
            'VALUES(?,?,?,?,?,?,?)', parts)


def _part_scan_plan(db):
    captured = []

    class Capture:
        def execute(self, sql, params=()):
            if 'WITH pending' in sql:
                captured.append((sql, params))
            return db.execute(sql, params)

    list(notify_delivery_health._incomplete_part_rows(Capture()))
    sql, params = captured[0]
    return [row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + sql, params)]


def test_cancelled_render_parts_are_rejected_by_the_render_state_index(tmp_path):
    index = 'idx_nrenders_state_delivery'
    store = make_ledger(tmp_path)
    try:
        _seed_cancelled_backlog(store.db)
        store.db.execute(f'DROP INDEX {index}')
        store.db.commit()
        version = store.db.execute('PRAGMA user_version').fetchone()[0]
        original_rows = _rows(store.db)
        original = notify_delivery_health.incomplete_parts_health(store.db, 100_000)
        # parts under cancelled renders never count as unfinished delivered work
        assert original['total'] == 93
        store.close()

        store = make_ledger(tmp_path)
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == version
        assert _rows(store.db) == original_rows
        assert [row[2] for row in store.db.execute(f'PRAGMA index_info({index})')] == [
            'state', 'delivery_id']
        plan = _part_scan_plan(store.db)
        assert any(index in step and 'delivery_id=?' in step for step in plan), plan
        assert notify_delivery_health.incomplete_parts_health(store.db, 100_000) == original
    finally:
        store.close()


def test_delivery_time_and_card_sweep_stay_on_their_own_indexes(tmp_path):
    """The state/delivery-id index must not turn a card lookup into a full history walk."""
    import notify_card_state

    store = make_ledger(tmp_path)
    try:
        db = store.db
        assert notify_delivery_health.last_delivered_at(db) is None
        _seed(db)
        with db:
            db.execute("UPDATE notification_renders SET state='cancelled' WHERE updated_at=1280")
            db.execute("UPDATE notification_renders SET transport='slack' WHERE updated_at=1279")
        missing, steps = _operations(
            db, lambda db: notify_delivery_health.last_delivered_at(db, transport='lineworks', since=1278))
        assert missing is None and steps < 5
        assert notify_delivery_health.last_delivered_at(db, transport='discord', since=1278) == 1278
        assert notify_delivery_health.last_delivered_at(db, transport='discord', since=1279) is None
        statements = []
        db.set_trace_callback(statements.append)
        try:
            assert notify_delivery_health.last_delivered_at(db) == 1279
            assert notify_delivery_health.last_delivered_at(db, transport='discord') == 1278
            assert notify_delivery_health.last_delivered_at(db, transport='lineworks') is None
            assert not notify_card_state._card_parts_in_flight(db, 1)
            assert notify_card_state._card_parts_in_flight(db, 6)  # rev 1 has unknown part 41
        finally:
            db.set_trace_callback(None)
        plans = [[step[3] for step in db.execute("EXPLAIN QUERY PLAN " + sql)] for sql in statements]
        assert len(plans) == 5
        for plan in plans[:3]:
            assert any("idx_nrenders_state_updated" in step for step in plan), plan
        for plan in plans[3:]:
            assert any("idx_nrenders_card" in step and "card_id=?" in step for step in plan), plan
    finally:
        store.close()
